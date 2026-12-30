"""Pure business rules; intentionally no AWS dependencies."""
import hmac

SEATS = tuple(f"A{i:02}" for i in range(1, 9))
PRICE_CENTS = 3500
QUEUE_WINDOW = 1200
HOLD_WINDOW = 120

# Header that CloudFront adds to every origin request (optional phase 7).
ORIGIN_HEADER = "x-origin-verify"

# DynamoDB cancellation reasons that mean "the business state did not allow it".
# Anything else (ValidationError, throttling, size limits) is a bug or an
# operational problem and must surface as 500, never as a normal 409.
EXPECTED_REASONS = {"ConditionalCheckFailed", "TransactionConflict"}


class Denied(Exception):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code, self.status = code, status


def validate_seat(seat):
    if not isinstance(seat, str) or seat not in SEATS:
        raise Denied("INVALID_SEAT", 400)


def require_admitted(queue, now):
    if not queue or queue.get("state") != "ADMITTED" or queue.get("expires", 0) <= now:
        raise Denied("QUEUE_NOT_ADMITTED")


def require_reservation(queue, hold, owner, seat, now):
    if (not queue or queue.get("state") != "RESERVED"
            or queue.get("seat") != seat or queue.get("expires", 0) <= now):
        raise Denied("NO_VALID_RESERVATION")
    if (not hold or hold.get("state") != "HELD" or hold.get("owner") != owner
            or hold.get("hold_until", 0) <= now):
        raise Denied("NO_VALID_RESERVATION")


def seat_status(item, now):
    if not item:
        return "AVAILABLE"
    if item["state"] == "SOLD":
        return "SOLD"
    return "HELD" if item.get("hold_until", 0) > now else "AVAILABLE"


def classify_cancellation(codes):
    """Map TransactWriteItems CancellationReasons codes to a business decision.

    Returns "STATE_CONFLICT" when at least one condition failed, or
    "TRANSACTION_CONFLICT" when the only problem was a concurrent transaction
    (the client may retry). Returns None when any other reason is present or
    no reason is known: the caller must treat that as a 500.
    """
    failed = [c for c in codes if c not in (None, "None")]
    if not failed or any(c not in EXPECTED_REASONS for c in failed):
        return None
    if "ConditionalCheckFailed" in failed:
        return "STATE_CONFLICT"
    return "TRANSACTION_CONFLICT"


def origin_allowed(headers, expected):
    """True when origin verification is disabled or the header matches.

    REST API proxy events keep header names as sent, so the lookup is
    case-insensitive. The comparison runs in constant time.
    """
    if not expected:
        return True
    for name, value in (headers or {}).items():
        if isinstance(name, str) and name.lower() == ORIGIN_HEADER and isinstance(value, str):
            return hmac.compare_digest(value.encode(), expected.encode())
    return False
