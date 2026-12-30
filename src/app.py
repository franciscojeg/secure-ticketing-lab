"""REST Lambda. All privileged state is validated and mutated server-side."""
import json
import logging
import os
import time
import uuid
from decimal import Decimal

import boto3
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

from logic import (SEATS, PRICE_CENTS, QUEUE_WINDOW, HOLD_WINDOW, Denied,
                   validate_seat, require_admitted, require_reservation, seat_status,
                   classify_cancellation, origin_allowed)

TABLE = os.environ["TABLE_NAME"]
# Empty means origin verification is off (phases 1 to 6). Phase 7 sets it so
# only requests that carry the CloudFront origin header reach the business logic.
ORIGIN_SECRET = os.environ.get("ORIGIN_VERIFY_SECRET", "")
db = boto3.client("dynamodb")
table = boto3.resource("dynamodb").Table(TABLE)
serializer = TypeSerializer()
log = logging.getLogger()
log.setLevel(logging.INFO)

def attrs(obj):
    return {k: serializer.serialize(v) for k, v in obj.items()}

def get(pk):
    return table.get_item(Key={"pk": pk}, ConsistentRead=True).get("Item")

def tx_update(pk, update, condition, values):
    names = {"#s": "state"}
    if "#own" in condition:
        names["#own"] = "owner"
    return {"Update": {"TableName": TABLE, "Key": attrs({"pk": pk}),
                       "UpdateExpression": update, "ConditionExpression": condition,
                       "ExpressionAttributeNames": names,
                       "ExpressionAttributeValues": attrs(values)}}

class TransactionFailed(Exception):
    """A cancelled transaction whose reason is not a business conflict."""


def cancellation_codes(response):
    """Reason codes in request order; "None" marks items without error."""
    reasons = response.get("CancellationReasons") or []
    return [r.get("Code") for r in reasons if isinstance(r, dict)]


def transact(items, operation):
    try:
        db.transact_write_items(TransactItems=items)
    except ClientError as exc:
        error = exc.response.get("Error", {}).get("Code")
        if error == "TransactionConflictException":
            raise Denied("TRANSACTION_CONFLICT") from exc
        if error != "TransactionCanceledException":
            raise
        codes = cancellation_codes(exc.response)
        decision = classify_cancellation(codes)
        # Only reason codes are logged: never item values, owners or tokens.
        log.info(json.dumps({"event": "transaction_cancelled", "operation": operation,
                             "reasons": codes, "decision": decision or "UNEXPECTED"}))
        if decision is None:
            raise TransactionFailed(f"{operation}: unexpected cancellation {codes}") from exc
        raise Denied(decision) from exc

def join(owner, now):
    qpk = "Q#" + owner
    item = {"pk": qpk, "state": "PENDING", "created": now, "expires": now + QUEUE_WINDOW}
    try:
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        item = get(qpk)
    return queue_view(item, now)

def queue_view(q, now):
    if not q:
        return {"state": "NOT_JOINED"}
    state = q["state"]
    if state != "CONSUMED" and q["expires"] <= now:
        state = "EXPIRED"
    return {"state": state, "expires": q["expires"]}

def reserve(owner, seat, now):
    validate_seat(seat)
    qpk, spk = "Q#" + owner, "S#" + seat
    q = get(qpk)
    require_admitted(q, now)
    until = min(int(q["expires"]), now + HOLD_WINDOW)
    transact([
        tx_update(qpk, "SET #s=:reserved, seat=:seat",
                  "#s=:admitted AND expires>:now",
                  {":reserved": "RESERVED", ":seat": seat, ":admitted": "ADMITTED", ":now": now}),
        {"Put": {"TableName": TABLE,
                 "Item": attrs({"pk": spk, "state": "HELD", "owner": owner, "hold_until": until}),
                 "ConditionExpression": "attribute_not_exists(pk) OR (#s=:held AND hold_until<=:now)",
                 "ExpressionAttributeNames": {"#s": "state"},
                 "ExpressionAttributeValues": attrs({":held": "HELD", ":now": now})}}
    ], "reserve")
    return {"seat": seat, "hold_until": until, "price_cents": PRICE_CENTS, "currency": "USD"}

def public_order(order):
    return {k: order[k] for k in ("order_id", "seat", "price_cents", "currency", "payment")}

def purchase(owner, seat, now):
    validate_seat(seat)
    qpk, spk, opk = "Q#" + owner, "S#" + seat, "O#" + owner
    existing = get(opk)
    if existing:
        if existing["seat"] != seat:
            raise Denied("ORDER_ALREADY_EXISTS")
        return public_order(existing)
    require_reservation(get(qpk), get(spk), owner, seat, now)
    order = {"pk": opk, "order_id": str(uuid.uuid4()), "seat": seat,
             "price_cents": PRICE_CENTS, "currency": "USD", "payment": "SIMULATED"}
    try:
        transact([
            tx_update(qpk, "SET #s=:consumed",
                      "#s=:reserved AND seat=:seat AND expires>:now",
                      {":consumed": "CONSUMED", ":reserved": "RESERVED", ":seat": seat, ":now": now}),
            tx_update(spk, "SET #s=:sold REMOVE hold_until",
                      "#s=:held AND #own=:owner AND hold_until>:now",
                      {":sold": "SOLD", ":held": "HELD", ":owner": owner, ":now": now}),
            {"Put": {"TableName": TABLE, "Item": attrs(order),
                     "ConditionExpression": "attribute_not_exists(pk)"}}
        ], "purchase")
    except Denied:
        # A retry racing a successful transaction returns the existing order.
        existing = get(opk)
        if existing and existing["seat"] == seat:
            return public_order(existing)
        raise
    return public_order(order)

def respond(status, data):
    return {"statusCode": status, "headers": {"Content-Type": "application/json",
            "Cache-Control": "no-store"}, "body": json.dumps(data, default=lambda x: int(x) if isinstance(x, Decimal) else str(x))}

def handler(event, context):
    route = event.get("resource", "")
    method = event.get("httpMethod", "")
    now = int(time.time())
    try:
        # Checked before any business rule: a direct call to the regional
        # endpoint that skips CloudFront never reaches the data layer.
        if not origin_allowed(event.get("headers"), ORIGIN_SECRET):
            raise Denied("ORIGIN_NOT_ALLOWED", 403)
        owner = event.get("requestContext", {}).get("authorizer", {}).get("claims", {}).get("sub")
        if not owner:
            raise Denied("UNAUTHENTICATED", 401)
        if route == "/seats" and method == "GET":
            result = {"seats": [{"seat": s, "state": seat_status(get("S#" + s), now),
                                 "price_cents": PRICE_CENTS, "currency": "USD"} for s in SEATS]}
        elif route == "/queue" and method == "POST":
            result = join(owner, now)
        elif route == "/queue" and method == "GET":
            result = queue_view(get("Q#" + owner), now)
        elif route in ("/reserve", "/purchase") and method == "POST":
            try:
                body = json.loads(event.get("body") or "{}")
                if not isinstance(body, dict) or set(body) != {"seat"}:
                    raise ValueError()
            except (ValueError, TypeError):
                raise Denied("INVALID_BODY", 400)
            result = (reserve if route == "/reserve" else purchase)(owner, body["seat"], now)
        else:
            raise Denied("NOT_FOUND", 404)
        status = 200
    except Denied as exc:
        status, result = exc.status, {"error": exc.code}
    except Exception:
        log.exception("Unexpected service error")
        status, result = 500, {"error": "INTERNAL_ERROR"}
    # Do not log request body, identity, tokens or authorization headers.
    log.info(json.dumps({"route": route, "method": method, "status": status,
                         "decision": result.get("error", "OK")}))
    return respond(status, result)
