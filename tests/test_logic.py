import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from logic import (Denied, validate_seat, require_admitted, require_reservation, seat_status,
                   classify_cancellation, origin_allowed)


class RulesTests(unittest.TestCase):
    def test_valid_seats(self):
        validate_seat("A01")
        for bad in ("A00", "A09", None, [], 1):
            with self.assertRaises(Denied):
                validate_seat(bad)

    def test_admission(self):
        require_admitted({"state": "ADMITTED", "expires": 101}, 100)
        for q in (None, {"state": "PENDING", "expires": 101},
                  {"state": "ADMITTED", "expires": 100}):
            with self.assertRaises(Denied):
                require_admitted(q, 100)

    def test_hold(self):
        q = {"state": "RESERVED", "seat": "A01", "expires": 200}
        h = {"state": "HELD", "owner": "u", "hold_until": 101}
        require_reservation(q, h, "u", "A01", 100)
        for owner, seat, now in (("other", "A01", 100), ("u", "A02", 100), ("u", "A01", 101)):
            with self.assertRaises(Denied):
                require_reservation(q, h, owner, seat, now)

    def test_inventory(self):
        self.assertEqual(seat_status(None, 100), "AVAILABLE")
        self.assertEqual(seat_status({"state": "HELD", "hold_until": 101}, 100), "HELD")
        self.assertEqual(seat_status({"state": "HELD", "hold_until": 100}, 100), "AVAILABLE")
        self.assertEqual(seat_status({"state": "SOLD"}, 100), "SOLD")

    def test_cancellation_reasons(self):
        self.assertEqual(classify_cancellation(["None", "ConditionalCheckFailed"]), "STATE_CONFLICT")
        self.assertEqual(classify_cancellation(["TransactionConflict", "ConditionalCheckFailed"]),
                         "STATE_CONFLICT")
        self.assertEqual(classify_cancellation(["TransactionConflict", "None"]), "TRANSACTION_CONFLICT")
        # A bug or an operational problem must never look like a business rejection.
        for codes in (["ValidationError", "None"], ["ConditionalCheckFailed", "ValidationError"],
                      ["ThrottlingError"], ["None", "None"], []):
            self.assertIsNone(classify_cancellation(codes), codes)

    def test_origin_header(self):
        secret = "s" * 40
        self.assertTrue(origin_allowed({}, ""))
        self.assertTrue(origin_allowed(None, ""))
        self.assertTrue(origin_allowed({"X-Origin-Verify": secret}, secret))
        self.assertTrue(origin_allowed({"x-origin-verify": secret}, secret))
        self.assertFalse(origin_allowed({}, secret))
        self.assertFalse(origin_allowed(None, secret))
        self.assertFalse(origin_allowed({"x-origin-verify": "wrong"}, secret))


if __name__ == "__main__":
    unittest.main()
