# NIJA Product-Market Fit Engineering Implementation Report — 2026-12-07

Scope: education-first acquisition, conversion, fulfillment and retention infrastructure
(Free Trading Assessment → Starter Kit → Trading IQ → Trading Foundations → Paper Trading →
Founding 100). Isolated from the Kraken recovery work (PR #4394). No deployment, provider
change, charge, payment retry, customer communication, campaign or trading activation occurred.
`allow_new_orders=false` is unchanged.

Repository: `github.com/dantelrharrell-debug/Nija`, branch `devin/1796708220-pmf-engineering`
from `origin/main` (base `eed5d12ca`). The commit hash is recorded on the pull request.

## 1. Executive summary

| Workstream | Status |
|---|---|
| Stripe LIVE customer/payment reconciliation | BLOCKED — read-only tool implemented; Stripe access not authorized in this session |
| Lead attribution (UTM, referral, segment, page) on durable leads | IMPLEMENTED — REVIEW REQUIRED |
| Customer feedback collection (consented, minimized, idempotent) | IMPLEMENTED — REVIEW REQUIRED |
| PMF validation scorecard (unavailable ≠ zero) | IMPLEMENTED — REVIEW REQUIRED |
| Assessment / Starter Kit / private lead delivery (existing) | IN PROGRESS — local tests pass; hosted behavior unverified |
| Trading IQ $1 (existing) | IN PROGRESS — local tests pass; Stripe TEST run not executed |
| Trading Foundations $99 (existing) | IN PROGRESS — local tests pass; Stripe TEST run not executed |
| Founding 100 $50 / 14-day trial after first verified live trade (existing) | IN PROGRESS — local tests pass; terms unchanged |
| GA4 / Zapier / CRM provider verification | BLOCKED — integrations unavailable in this session |
| Profitability per verified visitor | BLOCKED — provider evidence unavailable; reported as unverified |
| Product-Market Fit | NOT ESTABLISHED — no verified demand, payment, retention or profitability evidence |

## 2. Completed engineering work

### 2.1 Durable campaign attribution for private lead intake
- Requirement: campaign UTM attribution, CRM lead-source persistence, influencer referral
  attribution, segment (Learn Before You Trade / Build Financial Confidence / Trade With Discipline).
- Defect / root cause: the IONOS submission stores `utm_*`, `page_source` and `product_interest`
  on the PocketBase record, but `integrations/ionos/private_lead_transport.cjs` forwarded none of
  them, and `private_lead_service.py` rejected any field outside its fixed set. Attribution was
  lost at the authoritative Render store.
- Implementation:
  - Transport forwards an optional `attribution` object containing only values matching the
    server's rules; invalid values are dropped so attribution never blocks lead delivery.
  - Service validates a closed key set, bounded token/path patterns and a closed segment list,
    and writes `website_lead_attribution` in the same SQLite transaction as the lead.
  - A retry of an event accepted before this change may add attribution without a conflict;
    any contact, consent or decision change is still refused (`conflicting_source_id`).
- Files: `integrations/ionos/private_lead_transport.cjs`, `private_lead_service.py`,
  `tests/test_ionos_private_lead_transport.cjs`, `tests/test_private_lead_service.py`.
- Limitations: the IONOS page must place `utm_*`, `referral_code`, `acquisition_segment` in
  `extra`; that page change, the PocketBase hook deployment and the Render deployment are
  not done. CRM (Apollo) payloads are intentionally unchanged.
- Rollback: revert the commit. The new table is additive; old code ignores it.

### 2.2 Consent-based customer feedback (`analytics/customer_feedback.py`)
- Collects goals, experience, satisfaction, educational usefulness, purchase reason, checkout
  abandonment, cancellation reason, continued-use likelihood and the "very disappointed" answer.
- Consent required; pseudonymous `cus_`/`lead_`/`usr_` references only; closed-choice answers;
  optional comment refused if it contains an email, phone number or URL; one answer set per
  customer and survey version (concurrent duplicates idempotent, changes refused); withdrawal
  deletes; aggregates suppressed below 5 responses; very-disappointed share counts actual
  current users only. Sends nothing.
- Rollback: unused by runtime; delete the module.

### 2.3 PMF validation scorecard (`analytics/pmf_scorecard.py`)
- Targets: 100 qualified prospects, 20 interviews, 10 verified paying customers, 70% 30-day
  retention, 40% very disappointed, $1.00 net operating profit per verified visitor.
- Missing or unverified evidence is `unavailable` (value `null`), never zero; small retention
  or survey samples are `insufficient_sample`; PMF is declared only when all six are `met`.
- 30/60/90-day retention excludes customers whose window has not elapsed.

### 2.4 Read-only Stripe customer/payment reconciliation
- Files: `stripe_customer_reconciliation.py`, `scripts/stripe_customer_reconciliation_readonly.py`.
- Reads customers, subscriptions (all statuses), invoices, PaymentIntents, charges, refunds and
  disputes with full pagination; aborts on a wrong account, mixed mode, repeated or foreign
  objects, or truncated pages. Only allowlisted GET paths; restricted key (`rk_live_` for live).
- Separates contracted MRR (active/past_due subscriptions) from collected revenue (succeeded,
  paid, captured charges net of refunds and lost disputes). Reports duplicate-email customer
  groups, active subscriptions without a paid invoice, succeeded PaymentIntents without a
  collected charge, refunds for unlisted charges, product-level invoice revenue and non-invoice
  collections (e.g. $1 Trading IQ, $99 Foundations). Output contains salted hashes only, no
  names, emails or raw IDs. Processor fees remain with the existing balance-transaction collector.

## 3. Verified customer/payment findings
None. Stripe MCP requires OAuth that was not completed; no Stripe, CRM, GA4 or Zapier record was
read. Run: `NIJA_STRIPE_RECON_READ_KEY=<rk_live_…> NIJA_STRIPE_RECON_SALT=<private> python -m
scripts.stripe_customer_reconciliation_readonly --account-id acct_…` from a secure shell.

## 4–7. Product readiness (existing code, local evidence only)
- Lead delivery: durable intake, consent capture, CRM outbox, Resend receipt with Starter Kit
  link, idempotency and fencing tests pass locally. Hosted Render/IONOS/Zapier behavior,
  email delivery and iPad Safari are unverified.
- Trading IQ: Node suites 130 + 144 pass; `$1` price pinned. The live product description refers
  to five rounds (existing `TIQ12_INTEGRATION_HANDOFF.md`) and must be corrected separately.
- Trading Foundations: `$99` sandbox price check, signed webhooks, refund/dispute revocation and
  ledger tests pass locally. Stripe TEST purchase not executed.
- Founding 100: `$50`, 14-day trial from first verified qualifying live trade and `$99`
  post-allocation terms unchanged; trial/onboarding tests pass locally.

## 8–10. Attribution, feedback, profitability
- Attribution: see 2.1. GA4 product-level purchase events still cover only the verified lead and
  the $99 course; Trading IQ and Founding 100 events are not added (delivery disabled by default).
- Feedback: see 2.2. No survey sent.
- Profitability: existing `website_net_profit.py` and collectors remain the source; status
  UNVERIFIED until authenticated GA4, Stripe and expense evidence exist.

## 11. Security / certification
Local only: Python syntax checks pass; detect-secrets passes; Gitleaks on changed files finds no
leaks (the repository-wide hook still reports the existing reviewed findings); Bandit finds no
issues in changed files (an existing B608 in the private-lead test helper was removed).
Independent review: not performed.

## 12–14. Blockers, next actions, owner approvals
1. Authorize Stripe read access (OAuth or a restricted read-only key in a secure shell) and run
   the reconciliation; then reconcile against CRM and entitlement stores.
2. Restore GA4 MCP (`pipx` missing) and Zapier MCP (`ZAPIER_AUTHORIZATION` unresolved).
3. Approve IONOS page/PocketBase hook change to place attribution in `extra`, and Render
   deployment of `private_lead_service.py` (separate approval).
4. Approve Stripe TEST certification runs for Trading IQ and Trading Foundations.
5. Approve any customer survey or interview outreach before use.

## 15. Claude Code review handoff
Review the PR diff with focus on: attribution validation and the legacy-retry digest exception in
`PrivateLeadService.accept`; same-transaction persistence; transport dropping invalid values;
reconciliation classification (subscription vs collected, refunds, disputes, mixed currency);
absence of raw identifiers in reconciliation output; feedback PII refusal and sample suppression.
Tests: `python -m pytest -q tests/test_private_lead_service.py tests/test_customer_feedback.py
tests/test_pmf_scorecard.py tests/test_stripe_customer_reconciliation.py` and
`node --test tests/test_ionos_private_lead_transport.cjs`.

## 16. Dot coordination handoff
No provider, deployment or communication action is pending from engineering. Dot owns:
Stripe access authorization, GA4/Zapier reconnection, IONOS page attribution fields, scheduling
any interviews, and owner approval routing. Do not treat subscriptions, trials or checkout
starts as revenue in any report.
