"""Synthesize infrastructure with a fixture Runtime asset; no Docker or AWS calls."""
from pathlib import Path
import sys
from unittest.mock import patch

import aws_cdk as cdk
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Match, Template

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cdk"))
from stacks.main_stack import ProductionAgentGuardrailsStack


def test_shared_checks_and_return_reservation_permissions(tmp_path):
    artifact = agentcore.AgentRuntimeArtifact.from_s3(
        s3.Location(bucket_name="test-runtime-artifact", object_key="fixture.zip"),
        agentcore.AgentCoreRuntime.PYTHON_3_12, ["runtime_app.py"],
    )
    app = cdk.App(outdir=str(tmp_path / "cdk.out"))
    with patch.object(agentcore.AgentRuntimeArtifact, "from_code_asset", return_value=artifact):
        stack = ProductionAgentGuardrailsStack(app, "TestStack")
        template = Template.from_stack(stack)
    template.resource_count_is("AWS::Lambda::LayerVersion", 1)
    for name in ("order-lookup-tool", "warranty-lookup-tool", "return-label-generator",
                 "check-return-eligibility-tool", "create-case-tool"):
        template.has_resource_properties("AWS::Lambda::Function", {
            "FunctionName": name, "Layers": Match.array_with([Match.object_like({"Ref": Match.any_value()})]),
        })
    policies = template.find_resources("AWS::IAM::Policy")
    label_policy = next(value for key, value in policies.items() if key.startswith("ReturnLabelServiceRoleDefaultPolicy"))
    statements = label_policy["Properties"]["PolicyDocument"]["Statement"]
    db = [statement for statement in statements if "dynamodb:GetItem" in statement["Action"]]
    assert len(db) == 1
    assert set(db[0]["Action"]) == {"dynamodb:GetItem", "dynamodb:UpdateItem"}
    assert db[0]["Resource"] != "*"
    # Existing storage constructs must keep their logical identities.
    tables = template.find_resources("AWS::DynamoDB::Table")
    assert len(tables) == 3
    assert any(key.startswith("OrdersTable") for key in tables)
    app.synth()
