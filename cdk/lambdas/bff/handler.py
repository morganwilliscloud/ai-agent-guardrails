"""
BFF Lambda — sits between API Gateway and AgentCore Runtime.
Uses IAM auth (boto3 SDK) to invoke the runtime.
Forwards the Cognito JWT in the payload so the agent code can
pass it to the AgentCore Gateway for interceptor + Cedar evaluation.
"""
import hashlib
import json
import uuid
import logging
import os

import boto3
from botocore.config import Config

logger = logging.getLogger()
logger.setLevel(logging.INFO)

RUNTIME_ARN = os.environ.get("AGENTCORE_RUNTIME_ARN", "")
REGION = os.environ.get("AWS_REGION", "us-east-1")

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type,Authorization,X-Amzn-Bedrock-AgentCore-Runtime-Session-Id",
    "Access-Control-Allow-Methods": "POST,OPTIONS",
}

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = boto3.client(
            "bedrock-agentcore", region_name=REGION,
            config=Config(connect_timeout=5, read_timeout=100, retries={"total_max_attempts": 1}),
        )
    return _client


def _response(status, body):
    return {"statusCode": status, "headers": CORS_HEADERS, "body": json.dumps(body)}


def lambda_handler(event, context):
    # Only API Gateway's verified authorizer claims establish the caller. Never
    # take a subject or customer ID from the message or client session header.
    claims = ((event.get("requestContext") or {}).get("authorizer") or {}).get("claims") or {}
    if not isinstance(claims, dict) or any(
        not isinstance(claims.get(key), str) or not claims[key].strip()
        for key in ("iss", "sub", "custom:customer_id")
    ):
        return _response(401, {"error": "Authentication is required."})
    headers = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
    auth_header = headers.get("authorization", "")
    if not isinstance(auth_header, str) or not auth_header.lower().startswith("bearer ") or not auth_header[7:].strip():
        return _response(401, {"error": "Authentication is required."})
    try:
        body = json.loads(event.get("body") or "{}")
        if not isinstance(body, dict):
            raise ValueError
        message = body.get("message", body.get("prompt"))
        if not isinstance(message, str) or not message.strip() or len(message) > 8000:
            raise ValueError
        conversation = str(uuid.UUID(headers.get("x-amzn-bedrock-agentcore-runtime-session-id", "")))
    except (ValueError, TypeError, AttributeError):
        return _response(400, {"error": "Provide a message of 1-8000 characters and a UUID conversation ID."})
    namespace = json.dumps([claims["iss"], claims["sub"], claims["custom:customer_id"], conversation])
    session_id = "customer-" + hashlib.sha256(namespace.encode()).hexdigest()
    try:
        result = _get_client().invoke_agent_runtime(
            agentRuntimeArn=RUNTIME_ARN,
            qualifier="DEFAULT",
            payload=json.dumps({"prompt": message, "_bearer_token": auth_header}),
            runtimeSessionId=session_id,
        )
        stream = result["response"]
        try:
            response_body = stream.read().decode("utf-8")
        finally:
            stream.close()
        payload = json.loads(response_body)
        if not isinstance(payload, dict) or not isinstance(payload.get("response"), str):
            raise ValueError("Unexpected runtime response")
        agent_response = payload["response"]
        return _response(200, {"response": agent_response})
    except Exception as exc:
        logger.error("Runtime invocation failed: %s", type(exc).__name__)
        return _response(500, {"error": "The agent could not complete this request. Please try again."})
