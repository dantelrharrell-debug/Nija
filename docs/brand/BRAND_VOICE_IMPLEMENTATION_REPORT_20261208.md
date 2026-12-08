# NIJA Brand Voice Standard v1.0 — Implementation and Evidence Report

**Branch:** `feature/brand-voice-standard-20261207` (base `origin/main` `eed5d12ca3029bc5004df4821ce93cc08fc25954`)
**Standard:** NIJA AI Trading — Master Brand Voice and Marketing Standard, Version 1.0, December 7, 2026
**Status:** IMPLEMENTED — REVIEW REQUIRED. Nothing was published, sent, deployed, charged or traded.
`allow_new_orders=false` is unchanged. No trading code was touched.

## 1. Status summary

| Item | Status |
|---|---|
| Standard stored in version control | IMPLEMENTED — REVIEW REQUIRED |
| Brand checks in the existing compliance guard (no new system) | IMPLEMENTED — REVIEW REQUIRED |
| Prohibited phrases added to the existing CI phrase scan | IMPLEMENTED — REVIEW REQUIRED |
| Brand-review and funnel metrics in the existing weekly profit review | IMPLEMENTED — REVIEW REQUIRED |
| Five examples retrieved and assessed from live sources | IMPLEMENTED — REVIEW REQUIRED |
| Owner approval of any example as a training example | NOT STARTED (owner decision) |
| Dot distribution to existing agents (ChatGPT, Apollo, Resend, Metricool, IONOS, Shopify) | NOT STARTED (no Dot channel available to Devin; handoff in section 8) |
| Claude Code independent review | NOT STARTED (package in section 9) |
| Live channel changes (website, email, social) | NOT STARTED — require approval |

## 2. Configuration locations

| Path | Role |
|---|---|
| `docs/brand/NIJA_AI_Trading_Master_Brand_Voice_and_Marketing_Standard_v1.0.txt` | Canonical text. Attachment SHA-256 `5b6faba7f1a039b18b062bd9bac6390425b3b28f30a632be64ce353ce9542c4d`; the repo copy is the same text normalized to UTF-8 without BOM, LF line endings and a final newline (SHA-256 `84f5948195b8bff587ad14b15c30ccc8304f99fca2adb08cb8239c3986a0c0f2`) so the repository whitespace hooks do not rewrite it. |
| `bot/compliance_language_guard.py` | Existing firewall. Adds `BRAND_STANDARD`, the channel tone map, and `review_brand_copy()`. |
| `scripts/compliance_scan.py` | Existing CI phrase scan (preflight via `scripts/prebuild-check.sh`). |
| `website_profit_weekly.py` | Existing weekly review. Adds `weekly_marketing_review()`. |
| `docs/brand/brand_training_examples_v1.0.json` | The five examples with source, version, audience, approval, results and recorded review. |
| `.github/copilot-instructions.md`, `docs/CONTENT_CREATION_GUIDE.md` | Existing AI and content instructions now point to the standard. |

## 3. Changes

1. **Guard gap fixed.** The existing pattern missed plural promises, so "guaranteed" + "profits" passed. Plurals now match. Negated disclaimers such as "NIJA does not guarantee profits" stay compliant through fixed-width lookbehinds limited to explicit negations ("does not", "cannot", "is not", "won't", "never", "no", ...); a bare "not" does not count, so "Why not guarantee profit?" is blocked. Contracted no-loss promises ("you can't lose") are now blocked, and "not (personalized) investment advice" disclaimers are no longer flagged. Known limit: a later sentence can still invert a disclaimer (sarcasm such as "…? Think again."); exact-text human approval stays mandatory. All five prohibited phrases in the standard are now blocked (four were already covered; the plural one was not).
2. **`review_brand_copy(text, channel, ctas, approval)`** returns `BLOCKED` for forbidden financial language, unsupported claims (live-trading availability, regulator or "certified" claims, product-market-fit claims, dollar or win-rate testimonials), pressure language and disrespectful language. It returns `NEEDS_REVISION` for missing risk context, sentences over 30 words, the wrong CTA count, or channel length limits (email 100–180 words, social 3–5 sentences). Otherwise `READY_FOR_APPROVAL`. `publishable` is true only with an approval record bound to the SHA-256 of the exact text plus its CTA labels and the standard version, and never for blocked text. CTA labels are scanned with the same checks as the body, each field separately. Channels: website, email, social, product, education, support, review_response, influencer.
3. **Phrase scan** now also bans the two remaining prohibited phrases from the standard (see `BANNED`). Five legacy rule documents that list prohibited phrases verbatim, plus the standard itself, are excluded by exact path, matching the existing rule-definition exclusions.
4. **Weekly review.** `weekly_marketing_review()` reuses `summarize_week()` and adds the $1 target (`MET`, `NOT_MET` or `UNVERIFIED`; never met without verified evidence), assessment completion rate, paid conversion rate (`course_purchases / qualified_leads`) and weekly brand-review counts, including `published_without_valid_approval`. Missing evidence stays `None`, not zero. Collected revenue, refunds and retention remain in the PMF reconciliation work and are not duplicated here.

## 4. Five examples

All retrieved read-only on 2026-12-08T06:39Z from `nijaaitrading.com` (IONOS). Version = deployed asset file and SHA-256 (entry bundle `assets/index-Cq8Jarho.js`, `46e045e4…dad2f9`, ETag `3d7e944e…98fb5f`). Full excerpts, hashes and recorded reviews are in the JSON file.

| # | Example | Source | Audience | Guard result | Training use |
|---|---|---|---|---|---|
| 1 | Homepage hero + "Education first" | `/` (`Home-D5pEffKV.js`) | New visitors | READY_FOR_APPROVAL | Candidate, pending approval |
| 2 | Free assessment invitation | `/free` (`FreeAssessment-CnM3ergn.js`) | Visitors new to trading | READY_FOR_APPROVAL | Candidate, pending approval |
| 3 | Starter Kit delivery email (Email 1) | Email sequence preview (`EmailSequencePreview-CWYnTJrY.js`) | All assessment submitters | BLOCKED: quotes a prohibited phrase in negated form | Excluded until revised |
| 4 | Trading Foundations Lesson 02, "Risk Is Not Optional" | `/preview-trading-foundations` | Adults 18+ previewing the $99 course | READY_FOR_APPROVAL | Candidate, pending approval |
| 5 | Founding 100 explanation | `/founding-waitlist` | Prospective founding members | READY_FOR_APPROVAL | Candidate, pending approval |

- **Approval:** none of the five has an approval record. All are recorded `UNVERIFIED`.
- **Results:** none available. No GA4, Resend or Stripe performance data was accessible.
- **Why they fit:** education-first framing, plain language, risk stated next to the CTA, a single non-coercive next step, and transparent terms (details per example in the JSON).

**Accuracy findings needing an owner decision:**
- Assessment length: homepage says about five minutes; `/free` says about three minutes (12 questions).
- Starter Kit contents differ: `/free` lists 8 items, Email 1 lists 6, the Foundations preview lists 8 different assets.
- Email 1 says "No 'get rich' promises". Suggested rewrite: "No hype and no promises of quick wealth."
- Which Starter Kit email is live is unverified: the repository's Resend receipt in `private_lead_service.py` sends a short receipt plus the PDF link, not Email 1.
- Lesson 02 states "Research consistently shows…" without a source.
- Founding 100 copy matches `PRICING.md` (commit `92879603f18b8e016180b913057e3e51a1d8b849`).

Legal and risk disclosures are stored separately in each example's `disclosure` field and are not treated as style examples.

## 5. Tests and checks

```
python -m pytest -q tests/test_brand_voice_review.py tests/test_website_profit_weekly.py
40 passed
python scripts/compliance_scan.py
Compliance phrase scan passed.
python -m py_compile (5 changed .py files)       clean
pre-commit run --files <changed files> (SKIP=trufflehog)
  all hooks pass except gitleaks, which scans the whole repository and reports
  24 existing findings; none are in the changed files.
```

`tests/test_brand_voice_review.py` covers the five prohibited phrases, the plural fix and negated disclaimers, approved phrases, unsupported claims, pressure and disrespectful language, style rules, CTA-label scanning, approval binding to exact text, CTAs and version, the existing Founding 100 Resend template, and re-runs each recorded example review to confirm the JSON matches the code.

## 6. Channel draft samples (drafts only, not approved)

- **Social (energetic and educational):** "Before you place a trade, decide how much you are willing to lose. Many traders risk 1–2% of their trading capital per position. Practice it with paper trading first. Trading involves risk of loss. Take the free readiness assessment: nijaaitrading.com/free"
- **Support (calm, factual):** "Thanks for reaching out about the Founding 100. Paid enrollment is not open yet, and joining the waitlist does not start a trial or a charge. We will email you if enrollment opens and you agreed to updates. If anything still looks wrong, reply here and we will look into it."

## 7. Rollback

Revert the merge commit. No data, schema, deployment or provider configuration was changed.

## 8. Dot handoff

Dot maintains the canonical standard. Requested actions, each needing owner approval first:
1. Confirm the repo copy matches the canonical Google Doc version 1.0.
2. Decide on the accuracy findings in section 4 and approve or reject each candidate example.
3. Distribute the style brief to ChatGPT, Apollo, Resend, Metricool, IONOS and Shopify drafts. This repository does not configure those tools.

## 9. Claude Code review package

Review the diff on this branch and verify:
1. The guard change does not weaken any existing pattern, and the negation lookbehinds cannot hide a real promise.
2. `publishable` cannot be true without an exact-text, exact-version approval, or for blocked text.
3. The phrase-scan exclusions are limited to rule-definition files.
4. `weekly_marketing_review()` never reports the $1 target or any rate from unverified evidence.
5. Each example's excerpt matches the cited live asset (re-fetch and hash) and no approval is claimed.
