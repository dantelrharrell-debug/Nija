"""Regression tests for the read-only weekly profit aggregation contract."""
import unittest
from datetime import date, timedelta

from website_profit_weekly import compare_weeks, summarize_week, weekly_marketing_review


def fixtures(end, count=14):
    return [
        {"date": (end - timedelta(days=i)).isoformat(), "certified": True,
         "source_reconciled": True, "analytics_consent_verified": True,
         "unique_visitors": 10, "qualified_leads": 2, "waitlist_signups": 1,
         "course_purchases": 1, "attributable_revenue_usd": "20.00",
         "attributable_costs_usd": "5.00"}
        for i in range(count)
    ]


def weekly_counts(end):
    return {"period_start": (end - timedelta(days=6)).isoformat(), "period_end": end.isoformat(),
            "certified": True, "source_reconciled": True,
            "unique_visitors": 70, "qualified_leads": 14, "waitlist_signups": 7}


class WeeklyEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.end = date(2026, 11, 12)

    def test_two_complete_weeks(self):
        result = compare_weeks(fixtures(self.end), self.end, [weekly_counts(self.end), weekly_counts(self.end - timedelta(days=7))])
        for week in result.values():
            self.assertEqual(week["verification_status"], "VERIFIED")
            self.assertEqual(week["unique_visitors"], 70)
            self.assertEqual(week["net_profit_usd"], "105.00")
            self.assertEqual(week["net_profit_per_visitor_usd"], "1.50")
            self.assertTrue(week["target_met"])

    def test_missing_day_is_not_zero(self):
        result = summarize_week(fixtures(self.end, 6), self.end)
        self.assertEqual(result["verification_status"], "UNVERIFIED")
        self.assertIsNone(result["unique_visitors"])

    def test_duplicate_date_is_not_accepted(self):
        rows = fixtures(self.end, 7)
        rows[6] = dict(rows[0])
        self.assertEqual(summarize_week(rows, self.end)["verification_status"], "UNVERIFIED")

    def test_unreconciled_source_fails_closed(self):
        rows = fixtures(self.end, 7)
        rows[0]["source_reconciled"] = False
        self.assertIsNone(summarize_week(rows, self.end)["net_profit_usd"])

    def test_missing_cost_cannot_produce_profit(self):
        rows = fixtures(self.end, 7)
        rows[0]["attributable_costs_usd"] = None
        result = summarize_week(rows, self.end, weekly_counts(self.end))
        self.assertEqual(result["verification_status"], "PARTIAL")
        self.assertIsNone(result["net_profit_per_visitor_usd"])

    def test_zero_visitors_no_division(self):
        rows = fixtures(self.end, 7)
        for row in rows:
            row["unique_visitors"] = 0
        evidence = weekly_counts(self.end)
        evidence["unique_visitors"] = 0
        result = summarize_week(rows, self.end, evidence)
        self.assertIsNone(result["net_profit_per_visitor_usd"])
        self.assertIsNone(result["target_met"])

    def test_daily_unique_counts_are_not_summed(self):
        result = summarize_week(fixtures(self.end, 7), self.end)
        self.assertIsNone(result["unique_visitors"])
        self.assertIsNone(result["net_profit_per_visitor_usd"])

    def test_negative_or_fractional_counts_rejected(self):
        rows = fixtures(self.end, 7)
        rows[0]["qualified_leads"] = "-1"
        self.assertEqual(summarize_week(rows, self.end, weekly_counts(self.end))["verification_status"], "PARTIAL")
        rows[0]["qualified_leads"] = "1.5"
        self.assertEqual(summarize_week(rows, self.end)["verification_status"], "PARTIAL")


    def test_two_weeks_require_all_fourteen_dates(self):
        rows = fixtures(self.end, 13)
        result = compare_weeks(rows, self.end, [weekly_counts(self.end), weekly_counts(self.end - timedelta(days=7))])
        self.assertEqual(result["current"]["verification_status"], "UNVERIFIED")
        self.assertEqual(result["previous"]["verification_status"], "UNVERIFIED")

    def test_cross_day_repeat_visitors_are_deduplicated(self):
        evidence = weekly_counts(self.end)
        evidence["unique_visitors"] = 10
        result = summarize_week(fixtures(self.end, 7), self.end, evidence)
        self.assertEqual(result["unique_visitors"], 10)
        self.assertEqual(result["net_profit_per_visitor_usd"], "10.50")

    def test_weekly_union_must_agree_with_certified_daily_counts(self):
        for field, below_daily_max, above_daily_sum in (
            ("unique_visitors", 1, 71),
            ("qualified_leads", 1, 15),
            ("waitlist_signups", 0, 8),
        ):
            for value in (below_daily_max, above_daily_sum):
                with self.subTest(field=field, value=value):
                    evidence = weekly_counts(self.end)
                    evidence[field] = value
                    current = summarize_week(fixtures(self.end, 7), self.end, evidence)
                    self.assertEqual(current["verification_status"], "PARTIAL")
                    self.assertIsNone(current[field])
                    self.assertIsNone(current["net_profit_usd"])
                    self.assertIsNone(current["net_profit_per_visitor_usd"])
                    self.assertIsNone(current["target_met"])

    def test_one_conflicting_window_does_not_invalidate_its_neighbor(self):
        evidence = weekly_counts(self.end)
        evidence["unique_visitors"] = 1
        results = compare_weeks(
            fixtures(self.end), self.end,
            [evidence, weekly_counts(self.end - timedelta(days=7))],
        )
        self.assertEqual(results["current"]["verification_status"], "PARTIAL")
        self.assertEqual(results["previous"]["verification_status"], "VERIFIED")

    def test_missing_weekly_evidence_cannot_verify(self):
        result = compare_weeks(fixtures(self.end), self.end)
        self.assertEqual(result["current"]["verification_status"], "PARTIAL")
        self.assertIsNone(result["current"]["target_met"])

    def test_duplicate_weekly_attestation_rejected(self):
        counts = [weekly_counts(self.end), weekly_counts(self.end),
                  weekly_counts(self.end - timedelta(days=7))]
        result = compare_weeks(fixtures(self.end), self.end, counts)
        self.assertEqual(result["current"]["verification_status"], "PARTIAL")
        self.assertEqual(result["previous"]["verification_status"], "VERIFIED")

    def test_invalid_financial_values_fail_closed(self):
        for invalid in ("NaN", "Infinity", "-1", None, True, "oops", "1e1000000", "1e-1000000"):
            with self.subTest(invalid=invalid):
                rows = fixtures(self.end, 7)
                rows[0]["attributable_costs_usd"] = invalid
                result = summarize_week(rows, self.end, weekly_counts(self.end))
                self.assertEqual(result["verification_status"], "PARTIAL")
                self.assertIsNone(result["net_profit_usd"])

    def test_malformed_dates_return_unverified(self):
        rows = fixtures(self.end)
        rows[2]["date"] = []
        self.assertEqual(summarize_week(rows[:7], self.end)["verification_status"], "UNVERIFIED")
        self.assertEqual(compare_weeks(rows, self.end)["current"]["verification_status"], "UNVERIFIED")

    def test_invalid_input_types_rejected(self):
        with self.assertRaises(ValueError):
            compare_weeks(None, self.end)
        with self.assertRaises(ValueError):
            compare_weeks(fixtures(self.end), "2026-11-12")
        with self.assertRaises(ValueError):
            compare_weeks(fixtures(self.end), self.end, {"bad": "type"})

    def test_unverified_daily_attestation_fails_closed(self):
        rows = fixtures(self.end, 7)
        rows[0]["analytics_consent_verified"] = False
        result = summarize_week(rows, self.end, weekly_counts(self.end))
        self.assertEqual(result["verification_status"], "UNVERIFIED")
        self.assertIsNone(result["net_profit_usd"])


class WeeklyMarketingReviewTests(unittest.TestCase):
    def setUp(self):
        self.end = date(2026, 11, 12)

    def rows(self, starts=4, completions=3):
        rows = fixtures(self.end, 7)
        for row in rows:
            row.update(assessment_starts=starts, assessment_completions=completions)
        return rows

    def test_verified_week_reports_rates_and_target(self):
        review = weekly_marketing_review(self.rows(), self.end, weekly_counts(self.end))
        self.assertEqual(review["week"]["verification_status"], "VERIFIED")
        self.assertEqual(review["target_net_profit_per_visitor_usd"], "1.00")
        self.assertEqual(review["target_status"], "MET")
        self.assertEqual(review["assessment_completion_rate"], "0.7500")
        self.assertEqual(review["paid_conversion_rate"], "0.5000")

    def test_target_not_met_is_reported_as_not_met(self):
        rows = self.rows()
        for row in rows:
            row["attributable_costs_usd"] = "15.00"
        self.assertEqual(weekly_marketing_review(rows, self.end, weekly_counts(self.end))["target_status"], "NOT_MET")

    def test_missing_evidence_is_unverified_not_zero(self):
        review = weekly_marketing_review(self.rows()[:6], self.end)
        self.assertEqual(review["target_status"], "UNVERIFIED")
        self.assertIsNone(review["assessment_completion_rate"])
        self.assertIsNone(review["paid_conversion_rate"])

    def test_inconsistent_funnel_counts_give_no_rate(self):
        self.assertIsNone(weekly_marketing_review(self.rows(3, 4), self.end, weekly_counts(self.end))
                          ["assessment_completion_rate"])
        rows = self.rows()
        rows[0]["assessment_starts"] = None
        self.assertIsNone(weekly_marketing_review(rows, self.end, weekly_counts(self.end))
                          ["assessment_completion_rate"])

    def test_brand_content_reviews_counted_within_week_only(self):
        reviews = [
            {"reviewed_on": "2026-11-12", "status": "READY_FOR_APPROVAL", "approval_valid": True, "published": True},
            {"reviewed_on": "2026-11-10", "status": "BLOCKED", "approval_valid": False, "published": False},
            {"reviewed_on": "2026-11-09", "status": "NEEDS_REVISION", "published": True},
            {"reviewed_on": "2026-11-08", "status": "UNKNOWN"},
            {"reviewed_on": "2026-11-01", "status": "BLOCKED"},
        ]
        brand = weekly_marketing_review(self.rows(), self.end, weekly_counts(self.end), reviews)["brand_content"]
        self.assertEqual(brand["reviewed"], 4)
        self.assertEqual(brand["by_status"], {"BLOCKED": 1, "NEEDS_REVISION": 1, "READY_FOR_APPROVAL": 1})
        self.assertEqual(brand["invalid_records"], 1)
        self.assertEqual(brand["approved"], 1)
        self.assertEqual(brand["published_without_valid_approval"], 1)


if __name__ == "__main__":
    unittest.main()
