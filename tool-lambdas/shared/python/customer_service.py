"""Trusted backend checks, shared by the customer-facing tool Lambdas."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import logging
import re


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def response(status, body):
    return {"statusCode": status, "body": json.dumps(body)}


def failure(exc):
    if isinstance(exc, RequestError):
        return response(exc.status, {"error": str(exc)})
    # SDK exceptions can include customer data, request bodies, and credentials.
    logging.getLogger(__name__).error("Tool operation failed: %s", type(exc).__name__)
    return response(500, {"error": "The operation could not be completed."})


def customer_identity(event):
    value = event.get("_authenticated_customer_id")
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 256:
        raise RequestError(403, "Authenticated customer identity is required.")
    return value


def order_identifier(value):
    # Canonical decimal IDs keep tool authorization and database lookups aligned.
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise RequestError(400, "A canonical positive integer order ID is required.")
    if not re.fullmatch(r"[1-9][0-9]{0,37}", str(value)):
        raise RequestError(400, "A canonical positive integer order ID is required.")
    return int(value)


def money(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise RequestError(400, "Amount must be a positive, finite number in whole cents.")
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 < amount <= Decimal("999999999.99"):
            raise InvalidOperation
        if amount != amount.quantize(Decimal("0.01")):
            raise InvalidOperation
        return amount
    except (InvalidOperation, ValueError):
        raise RequestError(400, "Amount must be a positive, finite number in whole cents.") from None


def owned_order(table, order_id, customer_id):
    order = table.get_item(Key={"orderId": order_id}, ConsistentRead=True).get("Item")
    if order is None:
        raise RequestError(404, "Order not found.")
    # Missing stored ownership is a denial, never a public/unowned record.
    if not isinstance(order.get("customer_id"), str) or order["customer_id"] != customer_id:
        raise RequestError(403, "You do not have access to this order.")
    return order


def return_eligibility(order, now=None):
    raw = order.get("order_date") or order.get("purchaseDate") or order.get("orderDate")
    result = {"eligible": False, "reason": "Order date is missing or invalid.", "order_date": ""}
    if not isinstance(raw, str):
        return result
    try:
        purchased = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if purchased.tzinfo is None:
            purchased = purchased.replace(tzinfo=timezone.utc)
    except ValueError:
        return result
    result["order_date"] = purchased.date().isoformat()
    if str(order.get("status", "")).lower() in {"returned", "cancelled", "canceled"}:
        result["reason"] = "Order has already been returned or cancelled."
        return result
    if now is None:
        now = datetime.now(timezone.utc)
    age = now - purchased
    if age < timedelta(0):
        result["reason"] = "Order date is in the future."
    elif age > timedelta(days=30):
        result["reason"] = "Order is outside the 30-day return window."
    else:
        result.update(eligible=True, reason="Order is within the 30-day return window.")
    return result
