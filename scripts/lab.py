"""Run as the lab operator with your own AWS profile, against your own stack only."""
import argparse
import concurrent.futures
import getpass
import json
import secrets
import time
from pathlib import Path

from common import config, authenticate, api, direct

CONFLICT_ERRORS = ("STATE_CONFLICT", "TRANSACTION_CONFLICT")


def admit_next(session, cfg):
    table = session.resource("dynamodb").Table(cfg["TableName"])
    now = int(time.time())
    candidates = []
    kwargs = {"FilterExpression": "begins_with(pk, :prefix) AND #s=:pending AND expires>:now",
              "ExpressionAttributeNames": {"#s": "state"},
              "ExpressionAttributeValues": {":prefix": "Q#", ":pending": "PENDING", ":now": now},
              "ConsistentRead": True}
    while True:
        page = table.scan(**kwargs)
        candidates += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    if not candidates:
        raise RuntimeError("No pending queue entries. Join first.")
    q = min(candidates, key=lambda x: (x["created"], x["pk"]))
    table.update_item(Key={"pk": q["pk"]}, UpdateExpression="SET #s=:admitted",
                      ConditionExpression="#s=:pending AND expires>:now",
                      ExpressionAttributeNames={"#s": "state"},
                      ExpressionAttributeValues={":admitted": "ADMITTED", ":pending": "PENDING", ":now": now})
    print("Operator admitted one pending entry.")


def admit_owner(session, cfg, sub):
    """Admit one specific queue entry (Q#sub). The demo uses this so a PENDING
    entry left by an earlier run (for example direct-calls, E4) is never
    admitted in place of the demo's own users."""
    now = int(time.time())
    session.resource("dynamodb").Table(cfg["TableName"]).update_item(
        Key={"pk": "Q#" + sub}, UpdateExpression="SET #s=:admitted",
        ConditionExpression="#s=:pending AND expires>:now",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":admitted": "ADMITTED", ":pending": "PENDING", ":now": now})
    print("Operator admitted one demo user.")


def create_user(session, cfg, username, password):
    cognito = session.client("cognito-idp")
    created = cognito.admin_create_user(UserPoolId=cfg["UserPoolId"], Username=username,
                                        MessageAction="SUPPRESS")
    cognito.admin_set_user_password(UserPoolId=cfg["UserPoolId"], Username=username,
                                    Password=password, Permanent=True)
    attrs = {a["Name"]: a["Value"] for a in created["User"].get("Attributes", [])}
    return attrs.get("sub")


def temp_users(session, cfg, count):
    """Create throwaway users with a random password that is never printed."""
    password = "Aa!9" + secrets.token_urlsafe(18)
    users = ["lab-" + secrets.token_hex(5) for _ in range(count)]
    subs = [create_user(session, cfg, user, password) for user in users]
    return [(authenticate(session, cfg, u, password), sub) for u, sub in zip(users, subs)]


def seats_summary(data):
    """Short inventory line, so terminal output stays readable in screenshots."""
    seats = data.get("seats") if isinstance(data, dict) else None
    if not isinstance(seats, list):
        return json.dumps(data)
    return " ".join(f"{s['seat']}:{s['state']}" for s in seats)


def check(label, result, wanted, error=None, evidence=None, brief=None):
    status, data = result
    print(f"{label}: HTTP {status} {(brief or json.dumps)(data)}")
    errors = error if isinstance(error, tuple) else (error,)
    ok = status == wanted and (error is None or data.get("error") in errors)
    if evidence is not None:
        evidence.append({"case": label, "expected": f"{wanted} {error or ''}".strip(),
                         "observed": f"{status} {data.get('error', 'OK')}",
                         "result": "PASS" if ok else "FAIL"})
    if not ok:
        raise AssertionError(f"{label}: expected {wanted} {error or ''}")
    return data


def available_seats(cfg, token):
    inventory = check("Inventory", api(cfg, token, "GET", "/seats"), 200, brief=seats_summary)
    return [s["seat"] for s in inventory["seats"] if s["state"] == "AVAILABLE"]


def run_direct_calls(cfg, token, evidence):
    """The core evidence: an authenticated client calls the business endpoints
    directly, skipping queue and seat assignment. Every shortcut must fail."""
    seats = available_seats(cfg, token)
    if not seats:
        raise RuntimeError("No available seats. Use a fresh lab stack.")
    seat = seats[0]
    print(f"\n== Direct calls on seat {seat} (no queue, no reservation) ==")
    check("E1 Purchase directly, never queued", api(cfg, token, "POST", "/purchase", {"seat": seat}),
          409, "NO_VALID_RESERVATION", evidence)
    check("E2 Reserve directly, never queued", api(cfg, token, "POST", "/reserve", {"seat": seat}),
          409, "QUEUE_NOT_ADMITTED", evidence)
    check("E3 Purchase with client-chosen price and state",
          api(cfg, token, "POST", "/purchase", {"seat": seat, "price_cents": 1, "payment": "PAID"}),
          400, "INVALID_BODY", evidence)
    check("E4 Join queue (stays PENDING)", api(cfg, token, "POST", "/queue"), 200, None, evidence)
    check("E5 Purchase while PENDING", api(cfg, token, "POST", "/purchase", {"seat": seat}),
          409, "NO_VALID_RESERVATION", evidence)
    check("E6 Reserve while PENDING", api(cfg, token, "POST", "/reserve", {"seat": seat}),
          409, "QUEUE_NOT_ADMITTED", evidence)
    final = check("E7 Inventory after the shortcuts", api(cfg, token, "GET", "/seats"), 200,
                  brief=seats_summary)
    state = next(s["state"] for s in final["seats"] if s["seat"] == seat)
    evidence.append({"case": "E7 Seat state after the shortcuts", "expected": "AVAILABLE",
                     "observed": state, "result": "PASS" if state == "AVAILABLE" else "FAIL"})
    if state != "AVAILABLE":
        raise AssertionError(f"E7: seat {seat} is {state}, expected AVAILABLE")
    return seat


def concurrent_reserve(cfg, a, b, seats):
    """Two controlled parallel reservations of one seat, retried once.

    DynamoDB may cancel BOTH transactions with TransactionConflict. That is a
    safe outcome (nobody holds the seat) but it does not show a winner, so it is
    reported as INCONCLUSIVE and retried once on another seat. A double 200 is
    the only real failure. If both attempts are inconclusive the demo falls
    back to sequential reservations and says so.
    """
    for attempt, seat in enumerate(seats[:2], start=1):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda t: api(cfg, t, "POST", "/reserve", {"seat": seat}), (a, b)))
        print(f"Concurrent reservation attempt {attempt} on {seat}:", json.dumps(results))
        statuses = [r[0] for r in results]
        if statuses.count(200) > 1:
            raise AssertionError("FAIL: two users hold the same seat")
        for status, data in results:
            if status != 200 and not (status == 409 and data.get("error") in CONFLICT_ERRORS):
                raise AssertionError(f"Unexpected reservation result: {status} {data}")
        if 200 in statuses:
            winner, loser = (a, b) if statuses[0] == 200 else (b, a)
            return seat, winner, loser, "CONCLUSIVE"
        print("INCONCLUSIVE: both reservations were cancelled by a transaction conflict. "
              "No seat was held. Retrying once with another seat.")
    seat = seats[0]
    print("Concurrency still INCONCLUSIVE after one retry. Sequential fallback on", seat)
    check("Sequential reserve (first user)", api(cfg, a, "POST", "/reserve", {"seat": seat}), 200)
    check("Sequential reserve (second user)", api(cfg, b, "POST", "/reserve", {"seat": seat}),
          409, CONFLICT_ERRORS)
    return seat, a, b, "INCONCLUSIVE"


def run_demo(session, cfg):
    # Fresh stack recommended: static inventory has eight seats.
    (a, sub_a), (b, sub_b) = temp_users(session, cfg, 2)
    check("Unauthenticated", api(cfg, None, "GET", "/seats"), 401)
    evidence = []
    run_direct_calls(cfg, a, evidence)
    check("Join queue (second user)", api(cfg, b, "POST", "/queue"), 200)
    # Admit exactly our two users, never "the oldest PENDING entry in the table".
    admit_owner(session, cfg, sub_a)
    admit_owner(session, cfg, sub_b)
    for token in (a, b):
        state = check("Queue status", api(cfg, token, "GET", "/queue"), 200)
        assert state["state"] == "ADMITTED", state
    seats = available_seats(cfg, a)
    if len(seats) < 2:
        raise RuntimeError("Fewer than two seats available. Use a fresh lab stack.")
    seat, winner, loser, concurrency = concurrent_reserve(cfg, a, b, seats)
    check("Other user cannot purchase", api(cfg, loser, "POST", "/purchase", {"seat": seat}), 409)
    first = check("Purchase", api(cfg, winner, "POST", "/purchase", {"seat": seat}), 200)
    retry = check("Retry purchase", api(cfg, winner, "POST", "/purchase", {"seat": seat}), 200)
    assert first["order_id"] == retry["order_id"]
    final = check("Inventory after purchase", api(cfg, winner, "GET", "/seats"), 200,
                  brief=seats_summary)
    assert any(s["seat"] == seat and s["state"] == "SOLD" for s in final["seats"])
    print(f"PASS: direct calls rejected, admission, ownership, one sale, idempotent purchase. "
          f"Concurrency: {concurrency}.")
    print("Temporary users are retained for audit until you delete the stack.")


def print_evidence(evidence, out, via):
    print("\n| Case | Expected | Observed | Result |\n|---|---|---|---|")
    for row in evidence:
        print(f"| {row['case']} | {row['expected']} | {row['observed']} | {row['result']} |")
    if out:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Status codes and decisions only: no tokens, users, account IDs or URLs.
        path.write_text(json.dumps({"date": time.strftime("%Y-%m-%d %H:%M:%S %z"),
                                    "base": via,
                                    "cases": evidence}, indent=2), encoding="utf-8")
        print(f"Evidence saved to {path}")


def run_edge_check(cfg, token):
    """CloudFront plus edge WAF: deterministic checks, no load generated."""
    if "EdgeUrl" not in cfg:
        raise RuntimeError("Edge stack outputs not found. Deploy edge.yaml first (phase 7).")
    check("Edge: normal request", api(cfg, token, "GET", "/seats"), 200, brief=seats_summary)
    check("Edge: WAF proof header", api(cfg, token, "GET", "/seats", proof=True), 403)
    check("Edge: purchase without reservation", api(cfg, token, "POST", "/purchase", {"seat": "A08"}),
          409, "NO_VALID_RESERVATION")
    status, data = direct(cfg, token, "GET", "/seats")
    print(f"Direct to API Gateway, skipping CloudFront: HTTP {status} {json.dumps(data)}")
    if status == 200:
        raise AssertionError("Direct access still works: origin verification is not enabled. "
                             "Redeploy the SAM stack with OriginVerifySecret (phase 7.3).")
    if status != 403 or data.get("error") != "ORIGIN_NOT_ALLOWED":
        raise AssertionError(f"Direct access: expected 403 ORIGIN_NOT_ALLOWED, got {status}")
    print("PASS: edge WAF answers 403, business rules still decide 409, origin bypass blocked.")


def login(session, cfg, username):
    """Ask for the password and sign in; a clear message instead of a traceback."""
    from botocore.exceptions import ClientError
    try:
        return authenticate(session, cfg, username, getpass.getpass("Lab password: "))
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("NotAuthorizedException", "UserNotFoundException"):
            raise SystemExit(f"Sign-in failed for '{username}': wrong password or the user does not exist. "
                             "Check the exact name (no extra dot or space) or create it with create-user.")
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["demo", "direct-calls", "admit", "create-user",
                                            "waf-check", "edge-check"])
    parser.add_argument("--username", default="mcp-lab")
    parser.add_argument("--via", choices=["api", "edge"], default="api",
                        help="api: regional API Gateway URL. edge: CloudFront URL (phase 7).")
    parser.add_argument("--evidence", help="Optional JSON file, for example evidence/direct-calls.json")
    args = parser.parse_args()
    via = "edge" if args.command == "edge-check" else args.via
    session, cfg = config(via)
    if args.command == "demo":
        run_demo(session, cfg)
    elif args.command == "direct-calls":
        ((token, _sub),) = temp_users(session, cfg, 1)
        evidence = []
        run_direct_calls(cfg, token, evidence)
        print_evidence(evidence, args.evidence, via)
        print("PASS: every direct shortcut was rejected by the backend.")
    elif args.command == "admit":
        admit_next(session, cfg)
    elif args.command == "create-user":
        password = getpass.getpass("New lab password (12+ chars, upper/lower/digit/symbol): ")
        create_user(session, cfg, args.username, password)
        print("Created lab user.")
    elif args.command == "edge-check":
        token = login(session, cfg, args.username)
        run_edge_check(cfg, token)
    else:
        token = login(session, cfg, args.username)
        check("Normal request", api(cfg, token, "GET", "/seats"), 200, brief=seats_summary)
        check("WAF proof header", api(cfg, token, "GET", "/seats", proof=True), 403)
        print("PASS: deterministic WAF test; no load generated.")


if __name__ == "__main__":
    main()
