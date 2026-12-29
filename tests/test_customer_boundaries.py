"""Exercise trusted boundaries with real boto3 calls against Moto, never live AWS."""
import base64
import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import importlib.util
import io
import json
from pathlib import Path
import sys
import uuid
from unittest.mock import Mock

import boto3
from moto import mock_aws
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tool-lambdas/shared/python"))
from customer_service import return_eligibility


def load(relative):
    spec = importlib.util.spec_from_file_location(uuid.uuid4().hex, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def backend(monkeypatch):
    for key, value in {
        "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1", "BUCKET_NAME": "test-return-labels",
        "ORDERS_TABLE_NAME": "Orders", "CASES_TABLE_NAME": "Cases",
    }.items():
        monkeypatch.setenv(key, value)
    with mock_aws():
        db = boto3.resource("dynamodb", region_name="us-east-1")
        for name, key, kind in [("Orders", "orderId", "N"), ("Cases", "case_id", "S")]:
            db.create_table(TableName=name, KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                            AttributeDefinitions=[{"AttributeName": key, "AttributeType": kind}],
                            BillingMode="PAY_PER_REQUEST")
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="test-return-labels")
        s3.put_bucket_versioning(Bucket="test-return-labels", VersioningConfiguration={"Status": "Enabled"})
        order = {
            "orderId": 123, "customer_id": "customer-a", "total": Decimal("49.99"),
            "purchaseDate": datetime.now(timezone.utc).isoformat(), "status": "delivered",
            "product": "Vacuum", "customerName": "Test Customer", "email": "test@example.com",
            "shippingStatus": "delivered", "warrantyEligible": True,
        }
        table = db.Table("Orders")
        table.put_item(Item=order)
        modules = {name: load(f"tool-lambdas/{name}/lambda_function.py") for name in (
            "order-lookup", "warranty-lookup", "check-return-eligibility", "return-label-generator", "create-case",
        )}
        yield modules, table, order, s3


def request(**extra):
    return {"orderId": "123", "order_id": "123", "amount": 49.99,
            "reason": "Please help", "_authenticated_customer_id": "customer-a", **extra}


@pytest.mark.parametrize("identity", [None, "", " ", 123, [], {}, " customer-a"])
def test_every_customer_tool_rejects_missing_or_invalid_identity(backend, identity):
    modules, table, _, s3 = backend
    for module in modules.values():
        assert module.lambda_handler(request(_authenticated_customer_id=identity), None)["statusCode"] == 403
    assert "return_label" not in table.get_item(Key={"orderId": 123})["Item"]
    assert s3.list_objects_v2(Bucket="test-return-labels")["KeyCount"] == 0


@pytest.mark.parametrize("owner", [None, "", 123, "customer-b"])
def test_missing_or_other_owner_denies_all_order_reads_and_returns(backend, owner):
    modules, table, order, _ = backend
    if owner is None:
        del order["customer_id"]
    else:
        order["customer_id"] = owner
    table.put_item(Item=order)
    for name, module in modules.items():
        if name != "create-case":
            assert module.lambda_handler(request(), None)["statusCode"] == 403


@pytest.mark.parametrize("identifier", [True, 123.0, "0123", "123.0", " 123", "-123", "1e2", None])
def test_noncanonical_order_ids_rejected(backend, identifier):
    modules, *_ = backend
    for name, module in modules.items():
        if name != "create-case":
            assert module.lambda_handler(request(orderId=identifier, order_id=identifier), None)["statusCode"] == 400


@pytest.mark.parametrize("amount", [True, None, "NaN", "Infinity", "-Infinity", -1, 0, 49.991, 49.98, [], {}])
def test_invalid_or_mismatched_money_has_no_side_effects(backend, amount):
    modules, table, _, s3 = backend
    result = modules["return-label-generator"].lambda_handler(request(amount=amount), None)
    assert result["statusCode"] == 400
    assert "return_label" not in table.get_item(Key={"orderId": 123})["Item"]
    assert s3.list_objects_v2(Bucket="test-return-labels")["KeyCount"] == 0


@pytest.mark.parametrize("amount,status", [("499.99", 200), ("500", 403), ("500.01", 403)])
def test_backend_enforces_authoritative_cap(backend, amount, status):
    modules, table, order, _ = backend
    order["total"] = Decimal(amount)
    table.put_item(Item=order)
    assert modules["return-label-generator"].lambda_handler(request(amount=amount), None)["statusCode"] == status


@pytest.mark.parametrize("change", [
    {"purchaseDate": "invalid"}, {"purchaseDate": ""}, {"status": "returned"}, {"status": "cancelled"},
    {"purchaseDate": (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()},
    {"purchaseDate": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()},
])
def test_read_and_mutation_agree_on_ineligibility(backend, change):
    modules, table, order, _ = backend
    table.put_item(Item={**order, **change})
    result = modules["check-return-eligibility"].lambda_handler(request(), None)
    assert result["statusCode"] == 200
    assert json.loads(result["body"])["eligible"] is False
    assert modules["return-label-generator"].lambda_handler(request(), None)["statusCode"] == 403
    assert "return_label" not in table.get_item(Key={"orderId": 123})["Item"]


def test_exact_return_window():
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    for age, eligible in [(timedelta(days=30), True), (timedelta(days=30, seconds=1), False),
                          (timedelta(seconds=-1), False)]:
        assert return_eligibility({"purchaseDate": (now - age).isoformat()}, now)["eligible"] is eligible


def test_successful_tools_and_duplicate_label(backend):
    modules, table, _, s3 = backend
    for name in ("order-lookup", "warranty-lookup", "check-return-eligibility", "create-case"):
        assert modules[name].lambda_handler(request(), None)["statusCode"] == 200
    label = modules["return-label-generator"]
    first = label.lambda_handler(request(), None)
    second = label.lambda_handler(request(), None)
    assert first["statusCode"] == 200
    assert first == second
    versions = s3.list_object_versions(Bucket="test-return-labels")["Versions"]
    assert len(versions) == 1
    body = s3.get_object(Bucket="test-return-labels", Key=versions[0]["Key"])["Body"].read()
    assert body.startswith(b"%PDF")
    assert table.get_item(Key={"orderId": 123})["Item"]["return_label"]["status"] == "COMPLETED"
    assert label.lambda_handler(request(_authenticated_customer_id="customer-b"), None)["statusCode"] == 403


def test_pending_operation_blocks_competing_request(backend, monkeypatch):
    modules, table, _, _ = backend
    label = modules["return-label-generator"]
    write = label.write_label
    def competing_write(order_id, operation):
        assert label.lambda_handler(request(), None)["statusCode"] == 409
        write(order_id, operation)
    monkeypatch.setattr(label, "write_label", competing_write)
    assert label.lambda_handler(request(), None)["statusCode"] == 200


def test_stale_caller_reuses_concurrent_winners_completed_label(backend, monkeypatch):
    modules, _, _, s3 = backend
    label = modules["return-label-generator"]
    reserve = label.reserve
    winner = []
    def competing_reservation(order_id, order, operation):
        # The outer request has read the order. Let a second request complete
        # before its conditional write, then exercise the conditional-failure path.
        monkeypatch.setattr(label, "reserve", reserve)
        winner.append(label.lambda_handler(request(), None))
        reserve(order_id, order, operation)
    monkeypatch.setattr(label, "reserve", competing_reservation)
    loser = label.lambda_handler(request(), None)
    assert loser["statusCode"] == 200
    assert loser == winner[0]
    assert len(s3.list_object_versions(Bucket="test-return-labels")["Versions"]) == 1


@pytest.mark.parametrize("failure_point", ["upload", "complete"])
def test_ambiguous_failure_keeps_reservation(backend, monkeypatch, caplog, failure_point):
    modules, table, _, _ = backend
    label = modules["return-label-generator"]
    if failure_point == "upload":
        monkeypatch.setattr(label, "write_label", Mock(side_effect=RuntimeError("SECRET customer payload")))
    else:
        update = label.orders_table.update_item
        def fail_complete(**kwargs):
            if ":complete" in kwargs["ExpressionAttributeValues"]:
                raise RuntimeError("SECRET customer payload")
            return update(**kwargs)
        monkeypatch.setattr(label.orders_table, "update_item", fail_complete)
    result = label.lambda_handler(request(), None)
    assert result["statusCode"] == 500
    assert "SECRET" not in result["body"] + caplog.text
    assert table.get_item(Key={"orderId": 123})["Item"]["return_label"]["status"] == "PENDING"
    assert label.lambda_handler(request(), None)["statusCode"] == 409


@pytest.mark.parametrize("field,value", [("customer_id", "customer-b"), ("total", Decimal("500")),
                                        ("status", "returned"), ("purchaseDate", "2000-01-01")])
def test_order_change_between_read_and_reservation_denies(backend, monkeypatch, field, value):
    modules, table, order, s3 = backend
    label = modules["return-label-generator"]
    reserve = label.reserve
    def changed(order_id, snapshot, operation):
        table.put_item(Item={**order, field: value})
        reserve(order_id, snapshot, operation)
    monkeypatch.setattr(label, "reserve", changed)
    assert label.lambda_handler(request(), None)["statusCode"] in (403, 409)
    assert s3.list_objects_v2(Bucket="test-return-labels")["KeyCount"] == 0


def jwt(claims):
    part = base64.urlsafe_b64encode(json.dumps(claims, ensure_ascii=False).encode()).decode().rstrip("=")
    return f"header.{part}.signature"


def interceptor_event(claims):
    return {"mcp": {"gatewayRequest": {"headers": {"AUTHORIZATION": "Bearer " + jwt(claims)},
        "body": {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
            "name": "order-lookup", "arguments": {"_authenticated_customer_id": "spoofed", "orderId": "123"},
        }}}}}


def test_interceptor_replaces_spoofed_identity_without_logging_tokens(caplog):
    interceptor = load("cdk/lambdas/gateway_interceptor/handler.py")
    event = interceptor_event({"custom:customer_id": "customer-\U0001f63f"})
    result = interceptor.lambda_handler(event, None)
    args = result["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]
    assert args["_authenticated_customer_id"] == "customer-\U0001f63f"
    assert "Bearer" not in caplog.text and "customer-" not in caplog.text


@pytest.mark.parametrize("claims", [{}, {"custom:customer_id": ""}, {"custom:customer_id": 123}, [], None])
def test_interceptor_short_circuits_without_customer(claims):
    interceptor = load("cdk/lambdas/gateway_interceptor/handler.py")
    result = interceptor.lambda_handler(interceptor_event(claims), None)["mcp"]
    assert "transformedGatewayRequest" not in result
    assert result["transformedGatewayResponse"]["statusCode"] == 403


@pytest.mark.parametrize("auth", ["", "Bearer", "Basic token", "Bearer not.a.jwt", "Bearer a.###.c"])
def test_interceptor_short_circuits_malformed_authorization(auth):
    interceptor = load("cdk/lambdas/gateway_interceptor/handler.py")
    event = interceptor_event({})
    event["mcp"]["gatewayRequest"]["headers"]["AUTHORIZATION"] = auth
    assert interceptor.lambda_handler(event, None)["mcp"]["transformedGatewayResponse"]["statusCode"] == 403


def bff_event():
    return {"body": json.dumps({"message": "hello"}), "headers": {
        "Authorization": "Bearer test-token",
        "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": "f175ba4a-6144-4d63-9117-840c1083776c",
    }, "requestContext": {"authorizer": {"claims": {
        "iss": "https://issuer.example", "sub": "user-a", "custom:customer_id": "customer-a",
    }}}}


def test_bff_session_is_bound_to_verified_identity(monkeypatch):
    bff = load("cdk/lambdas/bff/handler.py")
    streams = []
    def invoke(**kwargs):
        stream = io.BytesIO(b'{"response":"ok"}')
        streams.append(stream)
        return {"response": stream}
    client = Mock()
    client.invoke_agent_runtime.side_effect = invoke
    monkeypatch.setattr(bff, "_client", client)
    event = bff_event()
    for _ in range(2):
        assert bff.lambda_handler(event, None)["statusCode"] == 200
    for claim in ("sub", "iss", "custom:customer_id"):
        other = copy.deepcopy(event)
        other["requestContext"]["authorizer"]["claims"][claim] += "-other"
        assert bff.lambda_handler(other, None)["statusCode"] == 200
    calls = client.invoke_agent_runtime.call_args_list
    sessions = [call.kwargs["runtimeSessionId"] for call in calls]
    assert sessions[0] == sessions[1]
    assert len(set(sessions)) == 4
    assert all(len(session) >= 33 for session in sessions)
    assert all(stream.closed for stream in streams)
    assert json.loads(calls[0].kwargs["payload"])["_bearer_token"] == "Bearer test-token"


@pytest.mark.parametrize("case", ["missing-auth", "missing-claims", "missing-customer", "missing-session", "bad-body", "nonstring-message", "long-message"])
def test_bff_rejects_invalid_request_before_runtime(monkeypatch, case):
    bff = load("cdk/lambdas/bff/handler.py")
    client = Mock()
    monkeypatch.setattr(bff, "_client", client)
    event = bff_event()
    if case == "missing-auth":
        del event["headers"]["Authorization"]
    elif case == "missing-claims":
        del event["requestContext"]
    elif case == "missing-customer":
        del event["requestContext"]["authorizer"]["claims"]["custom:customer_id"]
    elif case == "missing-session":
        del event["headers"]["X-Amzn-Bedrock-AgentCore-Runtime-Session-Id"]
    else:
        event["body"] = {"bad-body": "[]", "nonstring-message": '{"message":{}}',
                         "long-message": json.dumps({"message": "x" * 8001})}[case]
    assert bff.lambda_handler(event, None)["statusCode"] in (400, 401)
    client.invoke_agent_runtime.assert_not_called()


def test_bff_does_not_expose_sdk_error(monkeypatch, caplog):
    bff = load("cdk/lambdas/bff/handler.py")
    client = Mock()
    client.invoke_agent_runtime.side_effect = RuntimeError("SECRET token customer")
    monkeypatch.setattr(bff, "_client", client)
    result = bff.lambda_handler(bff_event(), None)
    assert result["statusCode"] == 500
    assert "SECRET" not in result["body"] + caplog.text


@pytest.mark.parametrize("payload", [
    {"detail": "internal diagnostic"}, {"response": {"detail": "internal diagnostic"}},
    ["internal diagnostic"], None,
])
def test_bff_rejects_unexpected_runtime_response(monkeypatch, caplog, payload):
    bff = load("cdk/lambdas/bff/handler.py")
    stream = io.BytesIO(json.dumps(payload).encode())
    client = Mock()
    client.invoke_agent_runtime.return_value = {"response": stream}
    monkeypatch.setattr(bff, "_client", client)
    result = bff.lambda_handler(bff_event(), None)
    assert result["statusCode"] == 500
    assert "error" in json.loads(result["body"])
    assert "internal diagnostic" not in result["body"] + caplog.text
    assert stream.closed


@pytest.mark.parametrize("params,expected", [
    ({"arguments": {"_authenticated_customer_id": "client", "other": 3}}, {"arguments": {"other": 3}}),
    ({"cursor": "next"}, {"cursor": "next"}),
])
def test_non_tool_call_strips_reserved_identity_only(params, expected):
    interceptor = load("cdk/lambdas/gateway_interceptor/handler.py")
    body = {"method": "tools/list", "params": params}
    original = copy.deepcopy(body)
    event = {"mcp": {"gatewayRequest": {"body": body}}}
    result = interceptor.lambda_handler(event, None)["mcp"]["transformedGatewayRequest"]
    assert result["body"] == {"method": "tools/list", "params": expected}
    assert body == original


def test_incomplete_order_returns_support_message(backend, caplog):
    modules, table, order, _ = backend
    del order["product"], order["shippingStatus"]
    table.put_item(Item=order)
    result = modules["order-lookup"].lambda_handler(request(), None)
    assert result["statusCode"] == 500
    assert "contact support" in json.loads(result["body"])["error"]
    assert "missing fields: product, shippingStatus" in caplog.text
    assert order["email"] not in caplog.text + result["body"]


@pytest.mark.parametrize("token", [None, "RET-incomplete", "RET-" + "A" * 32 + "/extra"])
def test_completed_label_requires_valid_stored_token(backend, token):
    modules, table, order, s3 = backend
    order["return_label"] = {"status": "COMPLETED", "token": token, "amount": order["total"]}
    table.put_item(Item=order)
    result = modules["return-label-generator"].lambda_handler(request(), None)
    assert result["statusCode"] == 500
    assert "return_label_url" not in json.loads(result["body"])
    assert s3.list_objects_v2(Bucket="test-return-labels")["KeyCount"] == 0


def test_completed_label_still_requires_current_total_under_cap(backend):
    modules, table, _, s3 = backend
    label = modules["return-label-generator"]
    assert label.lambda_handler(request(), None)["statusCode"] == 200
    table.update_item(Key={"orderId": 123}, UpdateExpression="SET #total = :total",
                      ExpressionAttributeNames={"#total": "total"},
                      ExpressionAttributeValues={":total": Decimal("500.00")})
    result = label.lambda_handler(request(amount="500.00"), None)
    assert result["statusCode"] == 403
    assert "return_label_url" not in json.loads(result["body"])
    assert len(s3.list_object_versions(Bucket="test-return-labels")["Versions"]) == 1
