import unittest
from datetime import datetime, timedelta, timezone

from permanent_capital import REQUIRED
from permanent_capital_evidence import plan_from_evidence


class TreasuryEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        self.records = [
            dict(category=category, reference=str(index), owner_id="test-owner",
                 currency="USD", reconciled=True, observed_at=self.now,
                 amount_cents=10000 if index == 0 else 1000)
            for index, category in enumerate(REQUIRED)
        ]

    def plan(self):
        return plan_from_evidence(self.records, now=self.now, owner_id="test-owner")

    def test_valid(self):
        result = self.plan()
        self.assertEqual(result["surplus_cents"], 6000)
        self.assertFalse(result["execution_authorized"])

    def test_invalid_evidence(self):
        for key, value in (
            ("owner_id", "other"), ("currency", "EUR"), ("reconciled", 1),
            ("observed_at", self.now - timedelta(hours=25)),
            ("observed_at", self.now + timedelta(seconds=1)),
            ("observed_at", self.now.replace(tzinfo=None)),
            ("amount_cents", True), ("reference", "1"),
            ("category", REQUIRED[1]),
        ):
            with self.subTest(key=key, value=value):
                original = self.records[0].copy()
                self.records[0][key] = value
                result = self.plan()
                self.assertIsNone(result["surplus_cents"])
                self.assertFalse(result["execution_authorized"])
                self.records[0] = original

    def test_missing(self):
        self.records.pop()
        self.assertIsNone(self.plan()["surplus_cents"])

    def test_optional_records_are_validated_and_not_spendable(self):
        self.records.extend([
            dict(category="restricted_cash", reference="restricted", owner_id="test-owner",
                 currency="USD", reconciled=True, observed_at=self.now, amount_cents=50000),
            dict(category="monthly_operating_cash_outflow", reference="outflow", owner_id="test-owner",
                 currency="USD", reconciled=True, observed_at=self.now, amount_cents=1000, period="2026-10"),
        ])
        result = self.plan()
        self.assertEqual(result["surplus_cents"], 6000)
        self.assertEqual(result["balances_cents"]["restricted_cash"], 50000)
        self.assertEqual(result["operating_runway_days"], 210)
        self.records[-1]["observed_at"] = self.now - timedelta(hours=25)
        self.assertIsNone(self.plan()["surplus_cents"])
        self.records[-1]["observed_at"] = self.now
        self.records[-1]["reference"] = "restricted"
        self.assertIsNone(self.plan()["balances_cents"])

    def test_outflow_requires_most_recent_closed_utc_month(self):
        record = dict(category="monthly_operating_cash_outflow", reference="outflow", owner_id="test-owner",
                      currency="USD", reconciled=True, observed_at=self.now, amount_cents=1000)
        self.records.append(record)
        for period in (None, "2020-01", "2026-11", "2026-10-01", 202610):
            with self.subTest(period=period):
                record["period"] = period
                self.assertIsNone(self.plan()["operating_runway_days"])
                self.assertEqual(self.plan()["status"], "unverified")
        record["period"] = "2026-10"
        self.assertEqual(self.plan()["operating_runway_days"], 210)
        self.now = datetime(2027, 1, 1, tzinfo=timezone.utc)
        for item in self.records:
            item["observed_at"] = self.now
        record["period"] = "2026-12"
        self.assertEqual(self.plan()["operating_runway_days"], 210)

    def test_unrecognized_and_duplicate_optional_categories_are_rejected(self):
        record = dict(category="restricted_cash", reference="extra", owner_id="test-owner",
                      currency="USD", reconciled=True, observed_at=self.now, amount_cents=1000)
        self.records.append(record)
        self.records.append(dict(record, reference="other"))
        self.assertIsNone(self.plan()["surplus_cents"])
        self.records.pop()
        record["category"] = "unknown"
        self.assertIsNone(self.plan()["surplus_cents"])
