"""Read Gateway-validated JWT claims and overwrite caller-supplied identity.

JWT signature, expiry, issuer and audience validation belongs to Gateway's
CUSTOM_JWT authorizer. This decoder is not a standalone JWT authenticator.
Only the Gateway role and trusted deployment operators may invoke this Lambda.
"""
import base64
import binascii
import copy
import json
import logging

logger = logging.getLogger(__name__)


def deny(body):
    logger.warning("Tool call denied: authenticated customer identity unavailable")
    return {
        "interceptorOutputVersion": "1.0",
        "mcp": {"transformedGatewayResponse": {
            "statusCode": 403,
            "body": {"jsonrpc": "2.0", "id": body.get("id"),
                     "error": {"code": -32001, "message": "Authenticated customer identity is required."}},
        }},
    }


def lambda_handler(event, context):
    request = event.get("mcp", {}).get("gatewayRequest", {})
    body = copy.deepcopy(request.get("body", {}))
    if not isinstance(body, dict):
        return deny({})
    params = body.get("params")
    arguments = params.get("arguments", {}) if isinstance(params, dict) else None
    if isinstance(arguments, dict):
        arguments.pop("_authenticated_customer_id", None)
    if body.get("method") == "tools/call":
        if not isinstance(arguments, dict):
            return deny(body)
        headers = {k.lower(): v for k, v in (request.get("headers") or {}).items()}
        auth = headers.get("authorization", "")
        try:
            scheme, token = auth.split()
            if scheme.lower() != "bearer" or len(token.split(".")) != 3:
                return deny(body)
            encoded = token.split(".")[1]
            claims = json.loads(base64.b64decode(
                encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True,
            ))
            customer_id = claims.get("custom:customer_id")
            if (not isinstance(customer_id, str) or not customer_id.strip()
                    or customer_id != customer_id.strip() or len(customer_id) > 256):
                return deny(body)
        except (ValueError, TypeError, AttributeError, binascii.Error):
            return deny(body)
        arguments["_authenticated_customer_id"] = customer_id
        params["arguments"] = arguments
    return {
        "interceptorOutputVersion": "1.0",
        "mcp": {"transformedGatewayRequest": {"body": body}},
    }
