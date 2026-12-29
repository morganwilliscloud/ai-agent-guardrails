import os
import boto3
from customer_service import (
    customer_identity, order_identifier, owned_order, return_eligibility, response, failure,
)

dynamodb = boto3.resource("dynamodb")
orders_table = dynamodb.Table(os.environ.get("ORDERS_TABLE_NAME", "Orders"))


def lambda_handler(event, context):
    try:
        customer_id = customer_identity(event)
        order_id = order_identifier(event.get("order_id", event.get("orderId")))
        order = owned_order(orders_table, order_id, customer_id)
        return response(200, return_eligibility(order))
    except Exception as exc:
        return failure(exc)
