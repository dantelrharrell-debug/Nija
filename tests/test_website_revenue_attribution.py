import unittest
from website_revenue_attribution import summarize

class RevenueAttributionTests(unittest.TestCase):
    def test_verified_revenue_and_deduplication(self):
        events = [
            {"type":"visit","event_id":"v1","visitor_id":"browser-1"},
            {"type":"qualified_lead","event_id":"l1","lead_id":"lead-1","visitor_id":"browser-1"},
            {"type":"revenue","event_id":"pay1","verified":True,"source":"stripe","amount_usd":"50.00"},
            {"type":"revenue","event_id":"pay1","verified":True,"source":"stripe","amount_usd":"50.00"},
            {"type":"refund","event_id":"r1","verified":True,"source":"stripe","amount_usd":"10.00"},
            {"type":"revenue","event_id":"fake","verified":False,"source":"stripe","amount_usd":"900.00"},
        ]
        data = summarize(events)
        self.assertEqual(data["unique_visitors"], 1)
        self.assertEqual(data["unique_qualified_leads"], 1)
        self.assertEqual(data["net_verified_revenue_usd"], "40.00")
        self.assertEqual(data["revenue_per_visitor_usd"], "40.00")
        self.assertEqual(data["rejected_events"], 1)

    def test_shopify_style_test_marker_cannot_count_or_poison_live_payment(self):
        live = {"type": "revenue", "event_id": "settled-sale", "verified": True,
                "source": "stripe", "test": False, "amount_usd": "12.00",
                "canonical_transaction_id": "settled-order"}
        test_sale = dict(live, source="shopify", event_id="test-sale", test=True, amount_usd="99.00")
        test_refund = dict(live, source="shopify", event_id="test-refund", type="refund", test=True,
                           amount_usd="4.00")
        malformed = dict(live, source="shopify", event_id="invalid-test-marker", test=None)
        unverified = dict(live, event_id="unverified", canonical_transaction_id="unverified",
                          verified=False)
        for events in ([live, test_sale, test_refund, malformed, unverified],
                       [test_sale, test_refund, malformed, unverified, live]):
            with self.subTest(events=events):
                data = summarize(events)
                self.assertEqual(data["gross_verified_revenue_usd"], "12.00")
                self.assertEqual(data["verified_refunds_usd"], "0.00")
                self.assertEqual(data["conflicting_events"], 0)
                self.assertEqual(data["rejected_events"], 4)

    def test_lead_reference_does_not_create_a_measured_visitor(self):
        data = summarize([
            {"type": "qualified_lead", "event_id": "l1", "lead_id": "lead-1",
             "visitor_id": "crm-only"},
        ])
        self.assertEqual(data["unique_qualified_leads"], 1)
        self.assertEqual(data["unique_visitors"], 0)
        self.assertIsNone(data["revenue_per_visitor_usd"])

    def test_trading_iq_is_a_live_stripe_subset_and_not_extra_revenue(self):
        capture = {"type": "revenue", "event_id": "sale-iq", "verified": True,
                   "source": "stripe", "amount_usd": "1.00", "livemode": True,
                   "product_stream": "trading_iq", "provider_transaction_id": "ch_Iq1"}
        refund = dict(capture, type="refund", event_id="refund-iq",
                      amount_usd="0.25", provider_transaction_id="re_Iq1")
        other = dict(capture, event_id="other-sale", product_stream=None,
                     provider_transaction_id="ch_Ordinary")
        sandbox = dict(capture, event_id="test-sale", livemode=False,
                       provider_transaction_id="ch_Sandbox")
        unlabelled_test = dict(sandbox, event_id="other-test-sale", product_stream=None)
        data = summarize([capture, dict(capture, event_id="retry"), refund, other, sandbox, unlabelled_test])
        self.assertEqual(data["net_verified_revenue_usd"], "1.75")
        self.assertEqual(data["revenue_by_source_usd"], {"stripe": "1.75"})
        self.assertEqual(data["trading_iq_attributed_net_usd"], "0.75")
        self.assertEqual(data["duplicate_events"], 1)
        self.assertEqual(data["rejected_events"], 2)

    def test_inconsistent_trading_iq_label_on_same_charge_fails_closed(self):
        capture = {"type": "revenue", "event_id": "sale-iq", "verified": True,
                   "source": "stripe", "amount_usd": "1.00", "livemode": True,
                   "product_stream": "trading_iq", "provider_transaction_id": "ch_Iq1"}
        unlabelled = dict(capture, event_id="unlabelled", product_stream=None)
        for rows in ([capture, unlabelled], [unlabelled, capture]):
            with self.subTest(rows=rows):
                data = summarize(rows)
                self.assertEqual(data["net_verified_revenue_usd"], "0.00")
                self.assertEqual(data["trading_iq_attributed_net_usd"], "0.00")
                self.assertEqual(data["conflicting_events"], 2)

    def test_no_synthetic_zero_denominator(self):
        data = summarize([{"type":"revenue","event_id":"a","verified":True,"source":"clickbank","amount_usd":"99.00"}])
        self.assertIsNone(data["revenue_per_visitor_usd"])
        self.assertIsNone(data["revenue_per_qualified_lead_usd"])

    def test_printful_requires_provider_verified_settlement(self):
        events = [
            {"type": "revenue", "event_id": "storefront-order-only",
             "source": "printful_settlement", "verified": False, "amount_usd": "64.00"},
            {"type": "revenue", "event_id": "confirmed-payout",
             "source": "printful_settlement", "verified": True, "amount_usd": "64.00"},
            {"type": "refund", "event_id": "confirmed-return",
             "source": "printful_settlement", "verified": True, "amount_usd": "8.00"},
        ]
        result = summarize(events)
        self.assertEqual(result["revenue_by_source_usd"]["printful_settlement"], "56.00")
        self.assertEqual(result["rejected_events"], 1)

    def test_event_ids_are_scoped_by_event_type_and_provider(self):
        result = summarize([
            {"type": "visit", "event_id": "shared", "visitor_id": "visitor-1"},
            {"type": "revenue", "event_id": "shared", "verified": True,
             "source": "stripe", "amount_usd": "10.00"},
            {"type": "revenue", "event_id": "shared", "verified": True,
             "source": "clickbank", "amount_usd": "7.00"},
            {"type": "refund", "event_id": "shared", "verified": True,
             "source": "stripe", "amount_usd": "2.00"},
        ])
        self.assertEqual(result["unique_visitors"], 1)
        self.assertEqual(result["gross_verified_revenue_usd"], "17.00")
        self.assertEqual(result["verified_refunds_usd"], "2.00")
        self.assertEqual(result["net_verified_revenue_usd"], "15.00")
        self.assertEqual(result["rejected_events"], 0)

    def test_provider_transaction_retries_are_deduplicated(self):
        events = [
            {"type": "revenue", "event_id": "webhook-1", "source": "stripe",
             "provider_transaction_id": "charge-1", "verified": True, "amount_usd": "10.00"},
            {"type": "revenue", "event_id": "import-1", "source": "stripe",
             "provider_transaction_id": "charge-1", "verified": True, "amount_usd": "10.00"},
            {"type": "revenue", "event_id": "other-provider", "source": "clickbank",
             "provider_transaction_id": "charge-1", "verified": True, "amount_usd": "10.00"},
        ]
        result = summarize(events)
        self.assertEqual(result["gross_verified_revenue_usd"], "20.00")
        self.assertEqual(result["duplicate_events"], 1)
        self.assertEqual(result["rejected_events"], 0)

    def test_conflicting_transaction_evidence_is_excluded(self):
        result = summarize([
            {"type": "revenue", "event_id": "webhook-1", "source": "stripe",
             "provider_transaction_id": "charge-1", "verified": True, "amount_usd": "10.00"},
            {"type": "revenue", "event_id": "import-1", "source": "stripe",
             "provider_transaction_id": "charge-1", "verified": True, "amount_usd": "12.00"},
        ])
        self.assertEqual(result["gross_verified_revenue_usd"], "0.00")
        self.assertEqual(result["net_verified_revenue_usd"], "0.00")
        self.assertEqual(result["conflicting_events"], 2)
        self.assertEqual(result["rejected_events"], 2)

    def test_canonical_transaction_identity_deduplicates_across_providers(self):
        result = summarize([
            {"type": "revenue", "event_id": "stripe-1", "source": "stripe",
             "canonical_transaction_id": "sale-1", "verified": True, "amount_usd": "10.00"},
            {"type": "revenue", "event_id": "printful-1", "source": "printful_settlement",
             "canonical_transaction_id": "sale-1", "verified": True, "amount_usd": "10.00"},
            {"type": "revenue", "event_id": "stripe-1", "source": "stripe",
             "canonical_transaction_id": "sale-1", "verified": True, "amount_usd": "10.00"},
        ])
        self.assertEqual(result["gross_verified_revenue_usd"], "10.00")
        self.assertEqual(result["duplicate_events"], 2)
        self.assertEqual(result["rejected_events"], 0)

    def test_untrusted_or_invalid_amount(self):
        data = summarize([
            {"type":"revenue","event_id":"a","verified":True,"source":"browser","amount_usd":"8.00"},
            {"type":"revenue","event_id":"b","verified":True,"source":"stripe","amount_usd":"1.001"},
        ])
        self.assertEqual(data["net_verified_revenue_usd"], "0.00")
        self.assertEqual(data["rejected_events"], 2)

if __name__ == "__main__":
    unittest.main()
