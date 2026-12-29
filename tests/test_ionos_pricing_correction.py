"""Tests for the staged /pricing metadata and wording correction (not deployed)."""

import importlib.util
import json
from pathlib import Path
import re
import unittest

DIR = Path(__file__).resolve().parents[1] / "ops" / "website" / "ionos" / "pricing"
_spec = importlib.util.spec_from_file_location("apply_pricing_correction", DIR / "apply_pricing_correction.py")
pricing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pricing)

DEPLOYED = (DIR / "Pricing-CPMDxzMv.deployed.js").read_text(encoding="utf-8")
CORRECTED = pricing.correct(DEPLOYED)


class PricingCorrectionTests(unittest.TestCase):
    def test_product_schema_replaced_by_webpage(self):
        self.assertNotIn('"@type":"Product"', CORRECTED)
        start = CORRECTED.index('{"@context":"https://schema.org"')
        schema, _ = json.JSONDecoder().raw_decode(CORRECTED, start)
        self.assertEqual(schema["@type"], "WebPage")
        self.assertEqual(schema["url"], "https://nijaaitrading.com/pricing")
        self.assertEqual(schema["isPartOf"]["url"], "https://nijaaitrading.com/")

    def test_no_invented_offer_or_rating_claims(self):
        for key in ("offers", "aggregateRating", "review", "availability", "priceValidUntil"):
            self.assertNotIn(f'"{key}"', CORRECTED)

    def test_wording_changes(self):
        self.assertNotIn("Most Popular", CORRECTED)
        self.assertNotIn("Buy NIJA Lessons", CORRECTED)
        self.assertIn('children:"Planned Founding 100"', CORRECTED)
        self.assertIn('cta:"Explore Trading Foundations",ctaTo:"/trading-foundations"', CORRECTED)

    def test_prices_waitlist_and_trial_terms_unchanged(self):
        for text in pricing.PRESERVED:
            self.assertEqual(DEPLOYED.count(text), CORRECTED.count(text), text)
        self.assertEqual(re.findall(r'price:"[^"]*",period:"[^"]*"', DEPLOYED),
                         re.findall(r'price:"[^"]*",period:"[^"]*"', CORRECTED))
        self.assertEqual(re.findall(r'ctaTo:"[^"]*"', DEPLOYED), re.findall(r'ctaTo:"[^"]*"', CORRECTED))

    def test_only_three_spans_change(self):
        self.assertEqual(len(CORRECTED) - len(DEPLOYED),
                         sum(len(new) - len(old) for old, new in pricing.REPLACEMENTS))

    def test_changed_build_is_refused(self):
        with self.assertRaises(ValueError):
            pricing.correct(DEPLOYED.replace("Most Popular", "Popular"))
        with self.assertRaises(ValueError):
            pricing.correct(CORRECTED)


if __name__ == "__main__":
    unittest.main()
