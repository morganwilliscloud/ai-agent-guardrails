import os
import boto3
from customer_service import customer_identity, order_identifier, owned_order, response, failure

dynamodb = boto3.resource("dynamodb")
table = dynamodb.Table(os.environ.get("ORDERS_TABLE_NAME", "Orders"))


def lambda_handler(event, context):
    try:
        customer_id = customer_identity(event)
        order_id = order_identifier(event.get("orderId"))
        record = owned_order(table, order_id, customer_id)
        eligible = record.get("warrantyEligible", False) is True
        return response(200, {
            "eligible": eligible, "product": record["product"],
            "purchaseDate": record["purchaseDate"],
            "message": "Product is under warranty." if eligible else "Warranty period has expired.",
        })
    except Exception as exc:
        return failure(exc)
