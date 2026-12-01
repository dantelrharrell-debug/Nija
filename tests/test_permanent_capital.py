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
        self.assertEqual(result["funding_shortfall_cents"], 49999)
        self.assertEqual(sum(result["allocations_cents"].values()), 0)

    def test_reporting_optional_evidence_and_runway(self):
        result = capital_plan(self.snapshot, evidence_verified=True)
        self.assertIsNone(result["balances_cents"]["restricted_cash"])
        self.assertIsNone(result["operating_runway_days"])
        self.snapshot.update(restricted_cash=900000, monthly_operating_cash_outflow=10000)
        result = capital_plan(self.snapshot, evidence_verified=True)
        self.assertEqual(result["balances_cents"]["tax_obligations"], 10000)
        self.assertEqual(result["balances_cents"]["restricted_cash"], 900000)
        self.assertEqual(result["surplus_cents"], 50001)
        self.assertEqual(result["operating_runway_days"], 210)
        self.snapshot["monthly_operating_cash_outflow"] = 0
        self.assertIsNone(capital_plan(self.snapshot, evidence_verified=True)["operating_runway_days"])
        self.snapshot["restricted_cash"] = True
        self.assertIsNone(capital_plan(self.snapshot, evidence_verified=True)["balances_cents"])

    def test_policy_is_read_only(self):
        from permanent_capital import WEIGHTS

        with self.assertRaises(TypeError):
            WEIGHTS["ai_research"] = 100

    def test_certification_must_be_boolean(self):
        for value in (1, "true", None):
            self.assertIsNone(capital_plan(self.snapshot, evidence_verified=value)["surplus_cents"])

    def test_maximum_and_rounding(self):
        for value in (0, 1, 99, 101, 10**15):
            snapshot = dict.fromkeys(self.snapshot, 0)
            snapshot["unrestricted_cash"] = value
            result = capital_plan(snapshot, evidence_verified=True)
            self.assertEqual(sum(result["allocations_cents"].values()), value)
            self.assertFalse(result["execution_authorized"])
        snapshot["unrestricted_cash"] = 10**15 + 1
        self.assertIsNone(capital_plan(snapshot, evidence_verified=True)["surplus_cents"])

    def test_dict_subclass_rejected(self):
        class UntrustedDict(dict):
            pass

        result = capital_plan(UntrustedDict(self.snapshot), evidence_verified=True)
        self.assertIsNone(result["surplus_cents"])
        self.assertFalse(result["execution_authorized"])
