"""Offline tests of the operator script decisions (no AWS, no network)."""
import contextlib
import io
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import lab  # noqa: E402

TC = (409, {"error": "TRANSACTION_CONFLICT"})
SC = (409, {"error": "STATE_CONFLICT"})
OK = (200, {"seat": "A02"})


class ScriptedApi:
    """Returns queued results for /reserve calls, keyed by token."""
    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}

    def __call__(self, cfg, token, method, path, body=None, proof=False):
        return self.script[token].pop(0)


class ConcurrencyTests(unittest.TestCase):
    def run_with(self, script):
        original = lab.api
        lab.api = ScriptedApi(script)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return lab.concurrent_reserve({}, "a", "b", ["A02", "A03"])
        finally:
            lab.api = original

    def test_one_winner(self):
        seat, winner, loser, verdict = self.run_with({"a": [SC], "b": [OK]})
        self.assertEqual((seat, winner, loser, verdict), ("A02", "b", "a", "CONCLUSIVE"))

    def test_double_conflict_is_retried_on_another_seat(self):
        seat, winner, _, verdict = self.run_with({"a": [TC, OK], "b": [TC, SC]})
        self.assertEqual((seat, winner, verdict), ("A03", "a", "CONCLUSIVE"))

    def test_two_inconclusive_attempts_fall_back_to_sequential(self):
        _, winner, _, verdict = self.run_with({"a": [TC, TC, OK], "b": [TC, TC, SC]})
        self.assertEqual((winner, verdict), ("a", "INCONCLUSIVE"))

    def test_double_sale_is_a_failure(self):
        with self.assertRaises(AssertionError):
            self.run_with({"a": [OK], "b": [OK]})

    def test_unexpected_error_is_a_failure(self):
        with self.assertRaises(AssertionError):
            self.run_with({"a": [(500, {"error": "INTERNAL_ERROR"})], "b": [SC]})


class FakeLab:
    """In-memory stand-in for the deployed API and the queue table."""
    def __init__(self, tokens_by_sub):
        self.lock = threading.Lock()
        self.tokens_by_sub = tokens_by_sub
        self.queue, self.holds = {}, {}
        self.sold, self.updates = None, []
        # A stale PENDING entry from an earlier direct-calls run.
        self.stale = {"pk": "Q#stale-user", "state": "PENDING", "created": 1, "expires": 10**10}

    # DynamoDB side used by the operator helpers
    def resource(self, name):
        return self

    def Table(self, name):
        return self

    def scan(self, **kwargs):
        return {"Items": [self.stale]}

    def update_item(self, Key, **kwargs):
        self.updates.append(Key["pk"])
        token = self.tokens_by_sub.get(Key["pk"][2:])
        if token:
            self.queue[token] = "ADMITTED"

    # HTTP side
    def api(self, cfg, token, method, path, body=None, proof=False):
        with self.lock:
            if token is None:
                return 401, {"message": "Unauthorized"}
            if (method, path) == ("GET", "/seats"):
                return 200, {"seats": [{"seat": s, "state": "SOLD" if s == self.sold else
                                        ("HELD" if s in self.holds.values() else "AVAILABLE")}
                                       for s in ("A01", "A02", "A03")]}
            if (method, path) == ("POST", "/queue"):
                self.queue.setdefault(token, "PENDING")
                return 200, {"state": self.queue[token]}
            if (method, path) == ("GET", "/queue"):
                return 200, {"state": self.queue.get(token, "NOT_JOINED")}
            if set(body) != {"seat"}:
                return 400, {"error": "INVALID_BODY"}
            seat = body["seat"]
            if path == "/reserve":
                if self.queue.get(token) != "ADMITTED":
                    return 409, {"error": "QUEUE_NOT_ADMITTED"}
                if seat in self.holds.values():
                    return 409, {"error": "STATE_CONFLICT"}
                self.holds[token] = seat
                return 200, {"seat": seat}
            if self.holds.get(token) != seat:
                return 409, {"error": "NO_VALID_RESERVATION"}
            self.sold = seat
            return 200, {"order_id": "order-1", "seat": seat}


class DemoAdmissionTests(unittest.TestCase):
    def test_demo_admits_its_own_users_not_the_oldest_pending(self):
        fake = FakeLab({"sub-a": "ta", "sub-b": "tb"})
        saved = (lab.api, lab.temp_users, lab.admit_next)
        lab.api = fake.api
        lab.temp_users = lambda session, cfg, count: [("ta", "sub-a"), ("tb", "sub-b")]

        def forbidden(*args, **kwargs):
            raise AssertionError("demo must not admit the oldest PENDING entry")
        lab.admit_next = forbidden
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                lab.run_demo(fake, {"TableName": "t"})
        finally:
            lab.api, lab.temp_users, lab.admit_next = saved
        self.assertEqual(fake.updates, ["Q#sub-a", "Q#sub-b"])
        self.assertNotIn("Q#stale-user", fake.updates)

    def test_admit_owner_targets_one_key(self):
        fake = FakeLab({})
        with contextlib.redirect_stdout(io.StringIO()):
            lab.admit_owner(fake, {"TableName": "t"}, "sub-x")
        self.assertEqual(fake.updates, ["Q#sub-x"])

    def test_inventory_summary_is_short(self):
        line = lab.seats_summary({"seats": [{"seat": "A01", "state": "AVAILABLE"},
                                            {"seat": "A02", "state": "SOLD"}]})
        self.assertEqual(line, "A01:AVAILABLE A02:SOLD")


if __name__ == "__main__":
    unittest.main()
