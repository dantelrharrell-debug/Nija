import unittest

from permanent_capital import capital_plan


class PermanentCapitalTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = dict(unrestricted_cash=100001, tax_obligations=10000,
                             other_liabilities=10000, operating_reserve_floor=20000,
                             committed_spending=10000)

    def test_unverified(self):
        self.assertIsNone(capital_plan(self.snapshot)["surplus_cents"])

    def test_missing(self):
        self.snapshot.pop("tax_obligations")
        self.assertIsNone(capital_plan(self.snapshot, evidence_verified=True)["surplus_cents"])

    def test_invalid(self):
        for value in (True, -1, 1.5, "100"):
            self.snapshot["tax_obligations"] = value
            self.assertIsNone(capital_plan(self.snapshot, evidence_verified=True)["surplus_cents"])

    def test_conservation(self):
        result = capital_plan(self.snapshot, evidence_verified=True)
        self.assertEqual(result["surplus_cents"], 50001)
        self.assertEqual(sum(result["allocations_cents"].values()), 50001)
        self.assertFalse(result["execution_authorized"])

    def test_shortfall(self):
        self.snapshot["unrestricted_cash"] = 1
        result = capital_plan(self.snapshot, evidence_verified=True)
        self.assertEqual(result["surplus_cents"], 0)
        self.assertEqual(sum(result["allocations_cents"].values()), 0)
