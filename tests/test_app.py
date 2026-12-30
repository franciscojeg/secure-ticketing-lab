"""Offline tests of the real Lambda handler with an in-memory fake table.

They prove the central lesson without AWS: an authenticated caller that goes
straight to /purchase or /reserve is rejected and nothing is written.
Requires boto3 (scripts/requirements.txt); no network calls and no real
credentials are used, whatever AWS profile is active in your shell.
"""
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("TABLE_NAME", "offline-test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.pop("ORIGIN_VERIFY_SECRET", None)

# Isolate the import from your real AWS setup. src/app.py creates its boto3
# clients at import time (a Lambda best practice), which resolves credentials.
# With `aws login` profiles that needs botocore[crt]; with nothing configured it
# can fail in other ways. These tests never call AWS, so they use fake values.
_NO_FILE = str(Path(tempfile.gettempdir()) / "securetickets-offline-no-aws-config")
for _var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
    os.environ.pop(_var, None)
os.environ.update({"AWS_ACCESS_KEY_ID": "offline-test", "AWS_SECRET_ACCESS_KEY": "offline-test",
                   "AWS_CONFIG_FILE": _NO_FILE, "AWS_SHARED_CREDENTIALS_FILE": _NO_FILE,
                   "AWS_EC2_METADATA_DISABLED": "true"})

try:
    import app
    from botocore.exceptions import ClientError
except ImportError:  # pragma: no cover
    app = None


class FakeTable:
    def __init__(self, items=None):
        self.items = dict(items or {})
        self.writes = 0

    def get_item(self, Key, ConsistentRead=False):
        item = self.items.get(Key["pk"])
        return {"Item": dict(item)} if item else {}

    def put_item(self, Item, ConditionExpression=None):
        self.writes += 1
        self.items[Item["pk"]] = dict(Item)


class FakeClient:
    def __init__(self, reasons=None):
        self.reasons = reasons
        self.calls = 0

    def transact_write_items(self, TransactItems):
        self.calls += 1
        if self.reasons is not None:
            raise ClientError({"Error": {"Code": "TransactionCanceledException",
                                         "Message": "Transaction cancelled"},
                               "CancellationReasons": [{"Code": c} for c in self.reasons]},
                              "TransactWriteItems")


def event(path, method="POST", body=None, sub="user-1", headers=None):
    claims = {"sub": sub} if sub else {}
    return {"resource": path, "httpMethod": method, "headers": headers or {},
            "requestContext": {"authorizer": {"claims": claims}},
            "body": json.dumps(body) if body is not None else None}


@unittest.skipIf(app is None, "Install scripts/requirements.txt (boto3) for handler tests")
class HandlerTests(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.table, self.db = FakeTable(), FakeClient()
        app.table, app.db, app.ORIGIN_SECRET = self.table, self.db, ""

    def tearDown(self):
        logging.disable(logging.NOTSET)

    def call(self, ev):
        res = app.handler(ev, None)
        return res["statusCode"], json.loads(res["body"])

    def test_direct_purchase_is_rejected_and_writes_nothing(self):
        status, body = self.call(event("/purchase", body={"seat": "A01"}))
        self.assertEqual((status, body), (409, {"error": "NO_VALID_RESERVATION"}))
        self.assertEqual((self.db.calls, self.table.writes), (0, 0))

    def test_direct_reserve_without_admission(self):
        self.assertEqual(self.call(event("/reserve", body={"seat": "A01"})),
                         (409, {"error": "QUEUE_NOT_ADMITTED"}))
        self.table.items["Q#user-1"] = {"pk": "Q#user-1", "state": "PENDING", "expires": 10**10}
        self.assertEqual(self.call(event("/reserve", body={"seat": "A01"})),
                         (409, {"error": "QUEUE_NOT_ADMITTED"}))
        self.assertEqual(self.db.calls, 0)

    def test_client_cannot_choose_price_or_state(self):
        ev = event("/purchase", body={"seat": "A01", "price_cents": 1, "payment": "PAID"})
        self.assertEqual(self.call(ev), (400, {"error": "INVALID_BODY"}))

    def test_missing_identity(self):
        self.assertEqual(self.call(event("/seats", "GET", sub=None)), (401, {"error": "UNAUTHENTICATED"}))

    def admitted(self, reasons):
        self.db.reasons = reasons
        self.table.items["Q#user-1"] = {"pk": "Q#user-1", "state": "ADMITTED",
                                        "expires": int(time.time()) + 600}
        return self.call(event("/reserve", body={"seat": "A01"}))

    def test_reserve_succeeds_when_transaction_commits(self):
        status, body = self.admitted(None)
        self.assertEqual((status, body["seat"]), (200, "A01"))

    def test_condition_failure_is_a_business_conflict(self):
        self.assertEqual(self.admitted(["None", "ConditionalCheckFailed"]), (409, {"error": "STATE_CONFLICT"}))

    def test_transaction_conflict_is_retryable(self):
        self.assertEqual(self.admitted(["TransactionConflict", "None"]),
                         (409, {"error": "TRANSACTION_CONFLICT"}))

    def test_expression_bug_surfaces_as_500(self):
        self.assertEqual(self.admitted(["ValidationError", "None"]), (500, {"error": "INTERNAL_ERROR"}))

    def test_origin_header_required_when_configured(self):
        app.ORIGIN_SECRET = "x" * 40
        self.assertEqual(self.call(event("/seats", "GET")), (403, {"error": "ORIGIN_NOT_ALLOWED"}))
        ok = event("/seats", "GET", headers={"X-Origin-Verify": "x" * 40})
        self.assertEqual(self.call(ok)[0], 200)


if __name__ == "__main__":
    unittest.main()
