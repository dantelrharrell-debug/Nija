"""Synthetic provider contract tests, with no credentials or network calls."""
from copy import deepcopy
from datetime import datetime, timezone
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
import unittest
from unittest.mock import patch

from website_profit_sources import PRODUCTION_HOSTS, collect_ga4, collect_stripe
from scripts.collect_website_profit_sources import main, _NoRedirect

WINDOW = dict(start="2026-10-01", end="2026-10-31", reporting_timezone="America/Los_Angeles")


class SourceCollectionTests(unittest.TestCase):
    def setUp(self):
        self.ga4 = {
            "metadata": {"timeZone": WINDOW["reporting_timezone"]},
            "metricHeaders": [{"name": "totalUsers", "type": "TYPE_INTEGER"}],
            "rows": [{"metricValues": [{"value": "181"}]}], "rowCount": 1,
        }
        self.transaction = {
            "id": "txn_fixture1", "created": int(datetime(2026, 10, 15, tzinfo=timezone.utc).timestamp()),
            "amount": 9900, "fee": 317, "net": 9583, "currency": "usd",
            "source": "ch_fixture", "type": "charge", "reporting_category": "charge",
            "description": "PRIVATE DESCRIPTION", "email": "PRIVATE EMAIL",
        }

    def ga(self, response=None):
        return collect_ga4(lambda *_: deepcopy(self.ga4 if response is None else response), property_id="123", **WINDOW)

    def stripe(self, pages, **kwargs):
        calls = []

        def get(path, query):
            calls.append((path, dict(query)))
            return {"id": "acct_fixture"} if path == "/v1/account" else pages.pop(0)

        result = collect_stripe(get, expected_account_id="acct_fixture", **WINDOW, **kwargs)
        return result, calls

    def page(self, *items, more=False):
        return {"object": "list", "data": list(items), "has_more": more}

    def test_ga4_requests_ungrouped_production_total(self):
        calls = []
        def report(path, body):
            calls.append((path, body))
            return self.ga4
        result = collect_ga4(report, property_id="123", **WINDOW)
        body = calls[0][1]
        self.assertNotIn("dimensions", body)
        self.assertEqual(body["metrics"], [{"name": "totalUsers"}])
        self.assertEqual(body["dimensionFilter"]["filter"]["inListFilter"]["values"], list(PRODUCTION_HOSTS))
        self.assertFalse(any("preview" in h for h in PRODUCTION_HOSTS))
        self.assertEqual(result["observed_total_users"], 181)
        self.assertFalse(result["visitor_counts_verified"])

    def test_ga4_does_not_sum_grouped_or_partial_rows(self):
        for changes in ({"dimensionHeaders": [{"name": "hostName"}]}, {"dimensionHeaders": {}},
                        {"dimensionHeaders": None}, {"rowCount": 2}, {"rowCount": True}, {"rowCount": 1.0},
                        {"rows": [], "rowCount": False},
                        {"rows": [{"dimensionValues": [{"value": "example"}],
                                   "metricValues": [{"value": "181"}]}]},
                        {"metricHeaders": [{"name": "activeUsers", "type": "TYPE_INTEGER"}]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.ga({**self.ga4, **changes})

    def test_ga4_accepts_explicit_empty_dimension_arrays(self):
        response = {**self.ga4, "dimensionHeaders": [],
                    "rows": [{"dimensionValues": [], "metricValues": [{"value": "181"}]}]}
        result = self.ga(response)
        self.assertEqual(result["observed_total_users"], 181)
        self.assertEqual(result["verification_status"], "PROVISIONAL")
        self.assertFalse(result["visitor_counts_verified"])

    def test_ga4_requires_matching_timezone_and_quality(self):
        for metadata in ({}, {"timeZone": "UTC"},
                         {"timeZone": WINDOW["reporting_timezone"], "subjectToThresholding": True},
                         {"timeZone": WINDOW["reporting_timezone"], "dataLossFromOtherRow": True},
                         {"timeZone": WINDOW["reporting_timezone"], "samplingMetadatas": [{}]}):
            with self.subTest(metadata=metadata), self.assertRaises(ValueError):
                self.ga({**self.ga4, "metadata": metadata})

    def test_ga4_zero_is_observation_only(self):
        for response in ({**self.ga4, "rows": [], "rowCount": 0},
                         {key: value for key, value in self.ga4.items() if key not in ("rows", "rowCount")}):
            with self.subTest(response=response):
                result = self.ga(response)
                self.assertEqual(result["observed_total_users"], 0)
                self.assertEqual(result["verification_status"], "PROVISIONAL")
                self.assertFalse(result["visitor_counts_verified"])

    def test_ga4_rejects_malformed_values(self):
        for value in ("-1", "1.1", "NaN", None, 181):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.ga({**self.ga4, "rows": [{"metricValues": [{"value": value}]}]})

    def test_stripe_paginates_and_removes_private_fields(self):
        other = {**self.transaction, "id": "txn_fixture2", "type": "payout", "reporting_category": "payout"}
        result, calls = self.stripe([self.page(self.transaction, more=True), self.page(other)])
        self.assertEqual(len(result["transactions"]), 2)
        self.assertEqual(calls[2][1]["starting_after"], "txn_fixture1")
        self.assertNotIn("currency", calls[1][1])
        self.assertNotIn("type", calls[1][1])
        self.assertNotIn("PRIVATE", repr(result))
        self.assertIsNone(result["net_profit_per_visitor_usd"])
        self.assertFalse(result["revenue_complete"])
        self.assertFalse(result["livemode_verified"])

    def test_stripe_empty_is_not_certified_zero_revenue(self):
        result, _ = self.stripe([self.page()])
        self.assertEqual(result["transactions"], [])
        self.assertTrue(result["pagination_complete"])
        self.assertFalse(result["provider_revenue_verified"])
        self.assertIsNone(result["net_profit_usd"])

    def test_stripe_identity_mismatch_stops_before_transactions(self):
        calls = []
        def wrong(path, query):
            calls.append(path)
            return {"id": "acct_wrong"}
        with self.assertRaises(ValueError):
            collect_stripe(wrong, expected_account_id="acct_fixture", **WINDOW)
        self.assertEqual(calls, ["/v1/account"])

    def test_stripe_rejects_repeated_and_incomplete_pages(self):
        for pages in ([self.page(more=True)], [self.page(self.transaction, more=True), self.page(self.transaction)],
                      [{"object": "list", "data": [], "has_more": "false"}]):
            with self.subTest(pages=pages), self.assertRaises(ValueError):
                self.stripe(deepcopy(pages))
        with self.assertRaises(ValueError):
            self.stripe([self.page(self.transaction, more=True)], max_pages=1)

    def test_stripe_rejects_bad_amounts_timestamps_and_expanded_sources(self):
        for change in ({"amount": True}, {"amount": 99.0}, {"net": 1}, {"created": 0},
                       {"currency": "USD"}, {"source": {"email": "PRIVATE"}}, {"type": ""}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.stripe([self.page({**self.transaction, **change})])

    def test_window_uses_local_midnights_across_daylight_saving(self):
        result, calls = self.stripe([self.page()])
        query = calls[1][1]
        self.assertEqual(query["created[gte]"], int(datetime(2026, 10, 1, 7, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(query["created[lt]"], int(datetime(2026, 11, 1, 7, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(result["timezone"], WINDOW["reporting_timezone"])

    def test_invalid_windows_never_call_provider(self):
        for window in ({**WINDOW, "start": "2026-11-01"}, {**WINDOW, "end": "9999-01-01"}):
            with self.subTest(window=window), self.assertRaises(ValueError):
                collect_ga4(lambda *_: self.fail("provider called"), property_id="123", **window)

    def test_transport_errors_do_not_become_empty_data(self):
        def fail(*_):
            raise ConnectionError("provider unavailable")
        with self.assertRaises(ConnectionError):
            collect_ga4(fail, property_id="123", **WINDOW)
        with self.assertRaises(ConnectionError):
            collect_stripe(fail, expected_account_id="acct_fixture", **WINDOW)

    def test_cli_fails_without_secure_credentials_and_prints_no_candidate(self):
        output, errors = io.StringIO(), io.StringIO()
        argv = ["--property-id", "123", "--account-id", "acct_fixture", "--start", WINDOW["start"],
                "--end", WINDOW["end"], "--timezone", WINDOW["reporting_timezone"]]
        with patch.dict(os.environ, {}, clear=True), redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(main(argv), 2)
        self.assertEqual(output.getvalue(), "")

    def test_cli_uses_only_provider_reads_and_emits_unsigned_provisional_data(self):
        argv = ["--property-id", "123", "--account-id", "acct_fixture", "--start", WINDOW["start"],
                "--end", WINDOW["end"], "--timezone", WINDOW["reporting_timezone"]]
        env = {"NIJA_PROFIT_GA4_ACCESS_TOKEN": "synthetic-only", "NIJA_PROFIT_STRIPE_READ_KEY": "rk_live_" + "fixture"}
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=True), redirect_stdout(output), patch(
            "scripts.collect_website_profit_sources._request",
            side_effect=[self.ga4, {"id": "acct_fixture"}, self.page()],
        ) as request:
            self.assertEqual(main(argv), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["verification_status"], "PROVISIONAL")
        self.assertNotIn("signature", result)
        self.assertIsNone(result["net_profit_per_visitor_usd"])
        self.assertEqual(len(request.call_args_list), 3)
        self.assertEqual(len(request.call_args_list[0].args), 3)  # read-only GA4 POST report
        self.assertTrue(all(len(call.args) == 2 for call in request.call_args_list[1:]))  # Stripe GETs
        self.assertNotIn("synthetic-only", output.getvalue())

    def test_cli_provider_failure_leaks_neither_partial_data_nor_error_body(self):
        argv = ["--property-id", "123", "--account-id", "acct_fixture", "--start", WINDOW["start"],
                "--end", WINDOW["end"], "--timezone", WINDOW["reporting_timezone"]]
        env = {"NIJA_PROFIT_GA4_ACCESS_TOKEN": "synthetic-only", "NIJA_PROFIT_STRIPE_READ_KEY": "rk_live_" + "fixture"}
        output, errors = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=True), redirect_stdout(output), redirect_stderr(errors), patch(
            "scripts.collect_website_profit_sources._request", side_effect=[self.ga4, ValueError("PRIVATE")],
        ):
            self.assertEqual(main(argv), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertNotIn("PRIVATE", errors.getvalue())

    def test_credentials_never_follow_redirects(self):
        self.assertIsNone(_NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://example.com"))


class TradingIQStripeAttributionTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.ledger = {"pagination_complete": True, "transactions": [
            {"id": "txn_Sale", "source": "ch_Sale", "type": "charge", "amount": 100, "currency": "usd"},
            {"id": "txn_Refund", "source": "re_Refund", "type": "refund", "amount": -25, "currency": "usd"},
        ]}
        self.price = {"id": "price_IQ", "product": "prod_IQ", "currency": "usd",
                      "unit_amount": 100, "livemode": True}

    def get(self, path, query):
        self.calls.append((path, query))
        if path == "/v1/charges/ch_Sale":
            return {"object": "charge", "id": "ch_Sale", "balance_transaction": "txn_Sale",
                    "currency": "usd", "livemode": True, "paid": True, "captured": True,
                    "amount_captured": 100, "payment_intent": "pi_Sale", "billing_details": {"email": "omit"}}
        if path == "/v1/refunds/re_Refund":
            return {"object": "refund", "id": "re_Refund", "balance_transaction": "txn_Refund",
                    "charge": "ch_Sale", "currency": "usd", "livemode": True,
                    "status": "succeeded", "amount": 25}
        if path == "/v1/checkout/sessions":
            self.assertEqual(query["payment_intent"], "pi_Sale")
            rows = [{"object": "checkout.session", "id": "cs_live_Sale", "livemode": True,
                     "payment_intent": "pi_Sale", "payment_status": "paid", "status": "complete",
                     "mode": "payment", "currency": "usd", "amount_total": 100}]
        elif path == "/v1/checkout/sessions/cs_live_Sale/line_items":
            rows = [{"quantity": 1, "amount_total": 100, "price": self.price}]
        else:
            raise AssertionError("Unexpected Stripe read")
        return {"object": "list", "has_more": False, "data": rows}

    def collect(self, get=None, **kwargs):
        from website_profit_sources import collect_trading_iq_candidates
        return collect_trading_iq_candidates(get or self.get, self.ledger, price_id="price_IQ",
                                             product_id="prod_IQ", **kwargs)

    def test_charge_and_refund_match_existing_balance_rows_without_personal_data(self):
        evidence = self.collect()
        self.assertEqual([(row["provider_transaction_id"], row["type"])
                          for row in evidence["checkout_matches"]],
                         [("ch_Sale", "revenue"), ("re_Refund", "refund")])
        self.assertNotIn("omit", str(evidence))
        self.assertFalse(evidence["trading_iq_product_coverage_verified"])

    def test_one_dollar_alone_cannot_classify_the_sale(self):
        self.price["id"] = "price_Different"
        self.assertEqual(self.collect()["checkout_matches"], [])

    def test_budget_and_ambiguous_results_do_not_return_partial_evidence(self):
        with self.assertRaisesRegex(ValueError, "budget"):
            self.collect(max_reads=1)
        def incomplete(path, query):
            page = self.get(path, query)
            if path.endswith("/line_items"):
                page["has_more"] = True
            return page
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.collect(incomplete)

    def test_test_charge_and_wrong_refund_balance_reference_are_rejected(self):
        for target, overrides in (
            ("/v1/charges/ch_Sale", {"livemode": False}),
            ("/v1/refunds/re_Refund", {"balance_transaction": "txn_Wrong"}),
        ):
            def changed(path, query):
                obj = self.get(path, query)
                if path == target:
                    obj.update(overrides)
                return obj
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "live balance"):
                self.collect(changed)


class InvoiceObservationTests(unittest.TestCase):
    @staticmethod
    def invoice(**changes):
        return {"vendor": "hosting", "invoice_id": "EXAMPLE-1", "currency": "USD", "amount_minor": 1200,
                "service_start": "2026-10-01", "service_end": "2026-10-31", "issued_on": "2026-11-04",
                **changes}

    def test_invoice_receipt_and_late_payments_use_separate_views(self):
        from website_profit_sources import reconcile_invoice_observations
        records = [self.invoice(), self.invoice(invoice_id="example-1", paid_on="2026-11-11"),
                   self.invoice(invoice_id="example-2", amount_minor=100, service_start="2025-10-01",
                                service_end="2025-10-31", paid_on="2026-11-11")]
        october = reconcile_invoice_observations(records, start="2026-10-01", end="2026-10-31")
        self.assertEqual(october["in_window_service_observed_minor"], {"USD": 1200})
        self.assertEqual(october["in_window_cash_observed_minor"], {})
        november = reconcile_invoice_observations(records, start="2026-11-01", end="2026-11-30")
        self.assertEqual(november["in_window_service_observed_minor"], {})
        self.assertEqual(november["in_window_cash_observed_minor"], {"USD": 1300})
        self.assertFalse(november["costs_complete"])
        self.assertEqual(len(november["invoices"]), 2)

    def test_partial_period_remains_unallocated(self):
        from website_profit_sources import reconcile_invoice_observations
        result = reconcile_invoice_observations(
            [self.invoice(service_start="2026-10-23", service_end="2026-11-22")],
            start="2026-10-01", end="2026-10-31",
        )
        self.assertEqual(result["in_window_service_observed_minor"], {})
        self.assertEqual(result["unallocated_overlap"], [{"vendor": "hosting", "invoice_id": "example-1"}])

    def test_inconsistent_duplicate_and_unknown_metadata_fail_closed(self):
        from website_profit_sources import reconcile_invoice_observations
        for changes in ({"amount_minor": 900}, {"currency": "EUR"}, {"amount_minor": True},
                        {"email": "NOT ACCEPTED"}, {"paid_on": "20261111"}):
            with self.subTest(fields=tuple(changes)), self.assertRaises(ValueError):
                reconcile_invoice_observations([self.invoice(), self.invoice(**changes)], start="2026-10-01",
                                               end="2026-10-31")

    def test_invoice_only_mode_has_no_provider_calls_or_profit(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        output = io.StringIO()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "invoices.json"
            path.write_text(json.dumps([self.invoice()]), encoding="utf-8")
            with patch("scripts.collect_website_profit_sources._request") as request, redirect_stdout(output):
                code = main(["--expense-invoices", str(path), "--expenses-only", "--start", "2026-10-01",
                             "--end", "2026-10-31", "--timezone", "UTC"])
            request.assert_not_called()
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())
        self.assertFalse(result["costs_complete"])
        self.assertIsNone(result["ga4"])
        self.assertIsNone(result["stripe"])
        self.assertIsNone(result["net_profit_per_visitor_usd"])
        self.assertEqual(result["invoice_observations"]["in_window_service_observed_minor"], {"USD": 1200})


class GoogleAdsSourceTests(unittest.TestCase):
    customer_id = "1234567890"

    def account(self, **overrides):
        account = {"id": self.customer_id, "currencyCode": "USD", "timeZone": WINDOW["reporting_timezone"]}
        return {"results": [{"customer": {**account, **overrides}}]}

    def row(self, day="2026-10-01", micros="1234567"):
        return {"customer": {"id": self.customer_id}, "segments": {"date": day},
                "metrics": {"costMicros": micros}}

    def collect(self, *responses):
        from website_profit_sources import collect_google_ads

        pages = iter([self.account(), *responses])
        return collect_google_ads(lambda body: next(pages), customer_id=self.customer_id, **WINDOW)

    def test_reads_daily_spend_without_counting_repeated_provider_rows(self):
        result = self.collect(
            {"results": [self.row()], "nextPageToken": "next"},
            {"results": [self.row(), self.row("2026-10-02", "0")]},
        )
        self.assertEqual(result["observed_cost_micros"], 1234567)
        self.assertEqual(result["days_with_evidence"], 2)
        self.assertEqual(result["days_without_rows"], 29)
        self.assertEqual(result["basis"], "serving_cost_not_settled_invoice")
        self.assertFalse(result["costs_complete"])
        self.assertNotIn("signature", result)

    def test_empty_report_is_unavailable_not_zero(self):
        result = self.collect({})
        self.assertIsNone(result["observed_cost_micros"])
        self.assertEqual(result["days_without_rows"], 31)

    def test_account_scope_mismatch_does_not_read_daily_data(self):
        from website_profit_sources import collect_google_ads

        for bad in (self.account(id="0123456789"), self.account(timeZone="UTC"),
                    self.account(manager=True), self.account(currencyCode="")):
            calls = []
            def search(body):
                calls.append(body)
                return bad

            with self.assertRaises(ValueError):
                collect_google_ads(search, customer_id=self.customer_id, **WINDOW)
            self.assertEqual(len(calls), 1)

    def test_conflicting_or_malformed_rows_never_return_partial_amounts(self):
        for rows in ([self.row(), self.row(micros="7654321")],
                     [self.row(day="2026-11-01")],
                     [self.row(micros="9.5")],
                     [self.row(micros="9223372036854775808")],
                     [self.row(micros=True)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.collect({"results": rows})

    def test_repeated_page_token_fails_closed(self):
        with self.assertRaises(ValueError):
            self.collect({"nextPageToken": "repeat"}, {"nextPageToken": "repeat"})

    def test_ads_only_uses_only_google_search_and_keeps_credentials_out_of_output(self):
        args = ["--google-ads-only", "--google-ads-customer-id", self.customer_id,
                "--start", WINDOW["start"], "--end", WINDOW["end"],
                "--timezone", WINDOW["reporting_timezone"]]
        fixtures = {
            "NIJA_PROFIT_GOOGLE_ADS_API_VERSION": "v26",
            "NIJA_PROFIT_GOOGLE_ADS_ACCESS_TOKEN": "fixture-oauth",
            "NIJA_PROFIT_GOOGLE_ADS_DEVELOPER_TOKEN": "fixture-developer",
            "NIJA_PROFIT_GOOGLE_ADS_LOGIN_CUSTOMER_ID": "0123456789",
        }
        output = io.StringIO()
        with patch.dict(os.environ, fixtures, clear=True), redirect_stdout(output), patch(
            "scripts.collect_website_profit_sources._request",
            side_effect=[self.account(), {"results": [self.row()]}],
        ) as request:
            self.assertEqual(main(args), 0)
        self.assertEqual(request.call_count, 2)
        for read in request.call_args_list:
            self.assertEqual(read.args[0], "https://googleads.googleapis.com/v26/customers/1234567890/googleAds:search")
            self.assertEqual(read.kwargs["provider_headers"]["login-customer-id"], "0123456789")
            self.assertTrue(read.args[2]["query"].startswith("SELECT "))
        data = json.loads(output.getvalue())
        self.assertIsNone(data["ga4"])
        self.assertIsNone(data["stripe"])
        self.assertIsNone(data["net_profit_per_visitor_usd"])
        self.assertFalse(data["costs_complete"])
        self.assertEqual(data["google_ads_observations"]["observed_cost_micros"], 1234567)
        self.assertNotIn("fixture-oauth", output.getvalue())
        self.assertNotIn("fixture-developer", output.getvalue())

    def test_missing_credentials_fail_before_reading_any_provider(self):
        output, errors = io.StringIO(), io.StringIO()
        args = ["--google-ads-only", "--google-ads-customer-id", self.customer_id,
                "--start", WINDOW["start"], "--end", WINDOW["end"],
                "--timezone", WINDOW["reporting_timezone"]]
        with patch.dict(os.environ, {}, clear=True), redirect_stdout(output), redirect_stderr(errors), patch(
            "scripts.collect_website_profit_sources._request",
        ) as request:
            self.assertEqual(main(args), 2)
        request.assert_not_called()
        self.assertEqual(output.getvalue(), "")
