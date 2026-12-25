"""Brand voice standard v1.0: guard coverage, draft-only approval binding and example evidence."""
import hashlib
from urllib.parse import urlparse
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("brand_guard", ROOT / "bot" / "compliance_language_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)  # avoids importing the trading runtime via bot/__init__.py

EXAMPLES = json.loads((ROOT / "docs" / "brand" / "brand_training_examples_v1.0.json").read_text(encoding="utf-8"))
# Prohibited phrases are assembled so the repository phrase scan does not flag this file.
PROHIBITED = ["Guaranteed " + "profits", "Get " + "rich quick", "Risk-" + "free trading",
              "Guaranteed financial " + "freedom", "AI never " + "loses"]
EMAIL_OK = (
    "Thanks for taking the free NIJA Trader Readiness Assessment. Your score shows where your "
    "trading knowledge is strong and where to focus next. This week, try one habit: write down "
    "your stop-loss and position size before every paper trade. It takes two minutes and helps "
    "you understand and manage risk before real money is involved. Trading Foundations covers "
    "this in Lesson 02, which you can preview free. Trading involves risk, including possible "
    "loss of principal, and NIJA does not guarantee profits. This is education, not financial "
    "advice. You can unsubscribe at any time using the link at the bottom of this message."
)


def approval_for(text, ctas=("Preview Lesson 02",), **overrides):
    reviewed = "\n".join([text] + list(ctas))
    record = {"approved": True, "approver": "owner", "approved_at": "2026-12-08",
              "content_sha256": hashlib.sha256(reviewed.encode()).hexdigest(), "standard_version": "1.0"}
    record.update(overrides)
    return record


class BrandStandardTests(unittest.TestCase):
    def test_repo_standard_matches_recorded_hash(self):
        data = (ROOT / guard.BRAND_STANDARD["path"]).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), guard.BRAND_STANDARD["sha256"])
        self.assertTrue(data.startswith(b"NIJA AI Trading"))
        self.assertIn(b"Version 1.0 | December 7, 2026", data)
        self.assertEqual(EXAMPLES["standard"]["version"], guard.BRAND_STANDARD["version"])

    def test_standard_prohibited_phrases_are_blocked(self):
        for phrase in PROHIBITED:
            result = guard.review_brand_copy(phrase + ".", "support")
            self.assertEqual(result["status"], "BLOCKED", phrase)
            self.assertTrue(result["findings"]["forbidden_language"], phrase)

    def test_plural_promises_now_detected_and_disclaimers_allowed(self):
        scan = guard.get_compliance_guard().scan_text
        self.assertTrue(scan("We offer guaranteed " + "returns."))
        self.assertTrue(scan("Profits are guaranteed."))
        self.assertTrue(scan("Why not guarantee profit? That is exactly what NIJA does."))
        for promise in ("With NIJA, you can't lose.", "With NIJA, you can’t lose.", "You cant lose."):
            self.assertTrue(scan(promise), promise)
            self.assertEqual(guard.review_brand_copy(promise + " Trading involves risk.", "product")["status"],
                             "BLOCKED")
        self.assertTrue(scan("A casino guaranteed " + "profits."))
        for disclaimer in ("NIJA does not guarantee profits.", "We cannot guarantee returns.",
                           "NIJA doesn’t guarantee profits.", "We will not guarantee returns.",
                           "Trading is not guaranteed income.", "Gains aren't guaranteed " + "gains.",
                           "There are no guaranteed " + "returns.", "It doesn't guarantee profits."):
            self.assertEqual(scan(disclaimer), [], disclaimer)

    def test_approved_language_passes(self):
        text = ". ".join(guard.BRAND_APPROVED_PHRASES) + ". Trading involves risk of loss."
        self.assertEqual(guard.review_brand_copy(text, "education")["status"], "READY_FOR_APPROVAL")

    def test_unsupported_claims_block(self):
        for claim in ("Live trading is now available for every member.",
                      "Members earned $4,000 in their first month.",
                      "NIJA is a certified trading platform.",
                      "NIJA has product-market fit achieved.",
                      "Our bot has a 92% win rate.",
                      "Connect your exchange today."):
            result = guard.review_brand_copy(claim + " Trading involves risk.", "website", ctas=["Learn more"])
            self.assertEqual(result["status"], "BLOCKED", claim)
            self.assertTrue(result["findings"]["unsupported_claims"], claim)

    def test_pressure_and_disrespectful_language_block(self):
        for text, key in (("Last chance to join. Trading involves risk.", "pressure_language"),
                          ("Only 3 spots left. Trading involves risk.", "pressure_language"),
                          ("Finally, trading for you people. Trading involves risk.", "disrespectful_language")):
            result = guard.review_brand_copy(text, "social", ctas=["Join"])
            self.assertEqual(result["status"], "BLOCKED", text)
            self.assertTrue(result["findings"][key], text)

    def test_style_rules_need_revision(self):
        result = guard.review_brand_copy("Learn about stop-losses before you trade.", "email", ctas=[])
        self.assertEqual(result["status"], "NEEDS_REVISION")
        self.assertIn("missing_risk_context", result["issues"])
        self.assertIn("cta_count", result["issues"])
        self.assertIn("word_count_out_of_range", result["issues"])
        long = "This sentence " + "keeps going " * 20 + "and never stops. Trading involves risk."
        self.assertIn("long_sentence", guard.review_brand_copy(long, "support")["issues"])
        two_ctas = guard.review_brand_copy(EMAIL_OK, "email", ctas=["Preview Lesson 02", "Buy now"])
        self.assertIn("cta_count", two_ctas["issues"])

    def test_compliant_email_is_ready_but_not_publishable_without_approval(self):
        result = guard.review_brand_copy(EMAIL_OK, "email", ctas=["Preview Lesson 02"])
        self.assertEqual(result["status"], "READY_FOR_APPROVAL", result["issues"])
        self.assertFalse(result["publishable"])

    def test_approval_binds_to_exact_text_and_version(self):
        ok = guard.review_brand_copy(EMAIL_OK, "email", ["Preview Lesson 02"], approval_for(EMAIL_OK))
        self.assertTrue(ok["publishable"])
        edited = EMAIL_OK.replace("two minutes", "one minute")
        self.assertFalse(guard.review_brand_copy(edited, "email", ["Preview Lesson 02"],
                                                 approval_for(EMAIL_OK))["publishable"])
        for bad in ({"standard_version": "0.9"}, {"approved": "yes"}, {"approver": " "}, {"approved_at": None}):
            self.assertFalse(guard.review_brand_copy(EMAIL_OK, "email", ["Preview Lesson 02"],
                                                     approval_for(EMAIL_OK, **bad))["publishable"], bad)

    def test_blocked_copy_never_publishable_even_if_approved(self):
        text = "Guaranteed " + "profits with NIJA. Trading involves risk."
        result = guard.review_brand_copy(text, "website", ["Join"], approval_for(text, ["Join"]))
        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse(result["publishable"])

    def test_cta_labels_are_reviewed_and_bound_to_approval(self):
        result = guard.review_brand_copy(EMAIL_OK, "email", ["Last chance to join"])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue(result["findings"]["pressure_language"])
        boundary = guard.review_brand_copy(EMAIL_OK + " Learn about live trading", "email", ["Available courses"])
        self.assertEqual(boundary["findings"]["unsupported_claims"], [])
        swapped = guard.review_brand_copy(EMAIL_OK, "email", ["Start the course"], approval_for(EMAIL_OK))
        self.assertFalse(swapped["publishable"])

    def test_investment_advice_disclaimer_is_not_a_violation(self):
        from education_pilot.provider import MockProvider
        disclaimer = MockProvider().explain("risk", "What is risk?")["disclaimer"]
        scan = guard.get_compliance_guard().scan_text
        self.assertFalse(scan(disclaimer))
        self.assertFalse(scan("This is not investment advice."))
        self.assertTrue(scan("Get our investment advice today."))

    def test_unknown_channel_and_empty_text_rejected(self):
        with self.assertRaises(ValueError):
            guard.review_brand_copy("Hello.", "billboard")
        with self.assertRaises(ValueError):
            guard.review_brand_copy("   ", "support")

    def test_existing_resend_onboarding_template_passes_guard(self):
        spec = importlib.util.spec_from_file_location("onboarding_mail", ROOT / "founding_onboarding_mail.py")
        mail = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mail)
        result = guard.review_brand_copy(mail.invitation_body(), "support")
        self.assertEqual(result["findings"]["forbidden_language"], [])
        self.assertEqual(result["findings"]["unsupported_claims"], [])


class TrainingExampleEvidenceTests(unittest.TestCase):
    def test_exactly_the_five_requested_examples(self):
        self.assertEqual([e["id"] for e in EXAMPLES["examples"]],
                         ["homepage", "free_assessment", "starter_kit_email",
                          "trading_foundations_lesson", "founding_100"])

    def test_required_fields_and_no_unverified_approval(self):
        for example in EXAMPLES["examples"]:
            for field in ("source_url", "version", "approval_status", "audience", "brand_alignment",
                          "results", "excerpt", "review", "training_use"):
                self.assertTrue(example.get(field), (example["id"], field))
            source = urlparse(example["source_url"].split()[0])
            self.assertEqual((source.scheme, source.hostname), ("https", "nijaaitrading.com"))
            self.assertRegex(example["version"]["chunk_sha256"], r"^sha256:[0-9a-f]{64}$")
            self.assertIsNone(example["approval_record"])
            self.assertTrue(example["approval_status"].startswith("UNVERIFIED"))
            self.assertFalse(example["training_use"].startswith("APPROVED"))

    def test_recorded_reviews_reproduce(self):
        for example in EXAMPLES["examples"]:
            text = example["excerpt"] + ("\n\n" + example["disclosure"] if example["disclosure"] else "")
            result = guard.review_brand_copy(text, example["channel"], ctas=example["ctas"])
            for key in ("status", "issues", "findings"):
                self.assertEqual(result[key], example["review"][key], (example["id"], key))
            self.assertEqual("sha256:" + result["content_sha256"], example["review"]["content_sha256"])
            if result["status"] != "READY_FOR_APPROVAL":
                self.assertTrue(example["training_use"].startswith("EXCLUDED"), example["id"])


if __name__ == "__main__":
    unittest.main()
