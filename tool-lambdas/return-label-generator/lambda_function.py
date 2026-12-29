"""Validate and reserve one return-label operation per order before writing to S3."""
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Attr
from fpdf import FPDF

from customer_service import (
    RequestError, customer_identity, order_identifier, owned_order, money,
    return_eligibility, response, failure,
)

s3 = boto3.client("s3")
dynamodb = boto3.resource("dynamodb")
BUCKET_NAME = os.environ.get("BUCKET_NAME", "robot-vacuum-return-labels")
orders_table = dynamodb.Table(os.environ.get("ORDERS_TABLE_NAME", "Orders"))


def label_result(order_id, operation):
    token = operation.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"RET-[0-9A-F]{32}", token):
        raise ValueError("Invalid stored return label token")
    amount = money(operation["amount"])
    return response(200, {
        "orderId": str(order_id),
        "return_label_url": f"https://returns.anycompany-robotics.com/label/{token}",
        "refund_amount": float(amount),
        "message": f"Return label generated for ${amount:.2f}. This demo does not issue a refund.",
    })


def existing_result(order_id, operation):
    if operation.get("status") == "COMPLETED":
        return label_result(order_id, operation)
    raise RequestError(409, "A return label is pending. Contact support before retrying this return.")


def reserve(order_id, order, operation):
    # Compare the fields we validated in the same atomic update as the reservation.
    # A changed owner, price, status, date, or competing request must not slip through.
    condition = Attr("return_label").not_exists()
    for field in ("customer_id", "total", "status", "order_date", "purchaseDate", "orderDate"):
        condition &= Attr(field).eq(order[field]) if field in order else Attr(field).not_exists()
    orders_table.update_item(
        Key={"orderId": order_id},
        UpdateExpression="SET #operation = :operation",
        ExpressionAttributeNames={"#operation": "return_label"},
        ExpressionAttributeValues={":operation": operation},
        ConditionExpression=condition,
    )


def write_label(order_id, operation):
    with tempfile.TemporaryDirectory(prefix="return-label-") as directory:
        filepath = str(Path(directory) / "label.pdf")
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        for line in (
            "Demo Return Shipping Label", f"Order ID: {order_id}",
            f"Return Code: {operation['token']}",
            f"Order Amount: ${operation['amount']:.2f}",
            "To: AnyCompany Robotics Returns Dept",
            "123 Robot Way, Seattle WA 98101",
        ):
            pdf.cell(0, 10, text=line, new_x="LMARGIN", new_y="NEXT")
        pdf.output(filepath)
        s3.upload_file(filepath, BUCKET_NAME, operation["object_key"],
                       ExtraArgs={"ContentType": "application/pdf"})


def lambda_handler(event, context):
    try:
        customer_id = customer_identity(event)
        order_id = order_identifier(event.get("orderId"))
        amount = money(event.get("amount"))
        order = owned_order(orders_table, order_id, customer_id)
        actual_total = money(order.get("total"))
        if amount != actual_total:
            raise RequestError(400, "Amount must exactly match the order total.")
        if actual_total >= 500:
            raise RequestError(403, "Orders of $500 or more require human review.")
        # A completed operation can be retrieved after its original eligibility
        # window closes. This only returns the same artifact, never issues another.
        if "return_label" in order:
            return existing_result(order_id, order["return_label"])
        eligibility = return_eligibility(order)
        if not eligibility["eligible"]:
            raise RequestError(403, eligibility["reason"])
        token = f"RET-{uuid.uuid4().hex.upper()}"
        operation = {
            "status": "PENDING", "token": token, "amount": actual_total,
            "object_key": f"return-labels/{token}.pdf",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            reserve(order_id, order, operation)
        except orders_table.meta.client.exceptions.ConditionalCheckFailedException:
            # A competing caller may have completed already. Recheck ownership
            # and amount before returning its result; otherwise ask for a retry.
            latest = owned_order(orders_table, order_id, customer_id)
            if money(latest.get("total")) == actual_total and "return_label" in latest:
                return existing_result(order_id, latest["return_label"])
            raise RequestError(409, "Order changed. Check return eligibility again.") from None
        # Never release a reservation on an ambiguous S3 or DynamoDB failure.
        # An operator reconciles PENDING operations using the recorded object key.
        write_label(order_id, operation)
        orders_table.update_item(
            Key={"orderId": order_id},
            UpdateExpression="SET #operation.#state = :complete",
            ExpressionAttributeNames={"#operation": "return_label", "#state": "status"},
            ExpressionAttributeValues={":complete": "COMPLETED"},
            ConditionExpression=Attr("return_label.token").eq(token)
                & Attr("return_label.status").eq("PENDING"),
        )
        operation["status"] = "COMPLETED"
        return label_result(order_id, operation)
    except Exception as exc:
        return failure(exc)
