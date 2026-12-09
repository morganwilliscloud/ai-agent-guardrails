"""Return order details only to the customer identified by the trusted Gateway."""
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
        return response(200, {
            "found": True,
            "orderId": order_id,
            "purchaseDate": record["purchaseDate"],
            "product": record["product"],
            "customer": record["customerName"],
            "email": record["email"],
            "shippingStatus": record["shippingStatus"],
            "deliveryDate": record.get("deliveryDate"),
            "total": float(record["total"]),
            "message": "Order retrieved successfully.",
        })
    except Exception as exc:
        return failure(exc)
