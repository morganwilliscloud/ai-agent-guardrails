import os
import uuid
from datetime import datetime, timezone
import boto3
from customer_service import customer_identity, RequestError, response, failure

dynamodb = boto3.resource("dynamodb")
cases_table = dynamodb.Table(os.environ.get("CASES_TABLE_NAME", "Cases"))


def lambda_handler(event, context):
    try:
        customer_id = customer_identity(event)
        reason = event.get("reason")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 4000:
            raise RequestError(400, "reason must be a nonempty string of at most 4000 characters.")
        case_id = f"CASE-{uuid.uuid4().hex.upper()}"
        cases_table.put_item(Item={
            "case_id": case_id, "customer_id": customer_id, "reason": reason,
            "status": "open", "created_at": datetime.now(timezone.utc).isoformat(),
        })
        return response(200, {"case_id": case_id, "status": "open"})
    except Exception as exc:
        return failure(exc)
