# NIJA $1 net operating profit per unique visitor — operational activation

## Measurement standard
The goal is **at least $1.00 of net operating profit per distinct website visitor per calendar month**, not $1 of gross revenue and not a guarantee of $1 earned on every individual visit.

Formula: (confirmed recognized/collected revenue - refunds - all attributable operating costs) / deduplicated unique visitors. Report the same net income numerator divided by qualified leads as a *separate* ratio; never add both ratios into revenue.

## Current repository components
- `website_revenue_attribution.py`: count unique visitors and leads, deduplicate provider-confirmed revenue and refunds.
- `website_net_profit.py`: evidence-gated monthly profitability. Call `net_profit_report(revenue_events, cost_events, reporting_period='YYYY-MM', revenue_complete=True, costs_complete=True)` only after server-side reconciliation has certified both streams complete for that month.
- Unit tests: `python -m unittest tests.test_website_revenue_attribution tests.test_website_net_profit`

No public browser form or client code may set `verified` or completeness flags. Revenue and cost evidence require authenticated server-side sources and stable provider event IDs; the module is reporting logic, not itself a scheduled collector or HTTP endpoint.

## Required production data sources (not assumed connected)
- First-party consent-aware website analytics: unique pseudonymous visitor IDs, UTM attribution, qualification state, event timestamps.
- Stripe: settled charges or recognized subscription revenue and refunds; processor fees; trial-only signups are not revenue.
- Printful: recognize only authenticated settled or earned Quick Store merchant proceeds under `printful_settlement`, net of verified refunds, plus separately evidenced `merchandise_fulfillment` costs. An order/shipping email or GA4 checkout event alone is not proof of payment. Do not double-count a Printful payment already represented by the same underlying Stripe transaction.
- ClickBank: settled course sales, refunds, fees, affiliate commissions.
- Affiliate providers: payable or settled commissions **only**, never clicks as earnings.
- Sponsor/ad network: verified payments or earned statements, with corresponding expenses.
- Hosting, software, paid acquisition, personnel/service-delivery cost allocations, processing fees, fulfilment, support, and chargeback costs.

Finance must document whether numbers are on a cash basis or accrual basis and apply the same policy consistently. Do not mix revenue gross of processor fees with net settlement plus a second fee deduction; do not count tax collected on behalf of authorities as revenue. Establish signed-off data completeness for each provider and cost category before marking a reporting month VERIFIED.

## Activation gates
1. Confirm the live IONOS primary CTA points to `/enroll` and the secondary CTA to `/free`. Preserve `/apply` as clearly distinct free pilot enrollment.
2. Verify checkout terms: 14-day trial, $50 recurring after trial; avoid charging any customer during tests.
3. Verify authorized Zapier account, lead deduplication, opt-in disclosures and privacy.
4. Implement an authenticated server-side job to collect visitor/cohort events and financial records into a restricted evidence store; do not send client-provided revenue flags.
5. Verify the actual monthly costs, plus the absence of omissions or duplicate settlement/fee deductions.
6. Expose aggregate-only, authenticated `/admin/revenue` data; show 'Not verified' whenever evidence completeness is false.
7. Compare verified net profit / visitors to $1 and optimize conversion, retention and CAC. Keep paper-trading/live-trading safety and risk controls untouched.
8. Only claim the goal reached when real data proves it; neither this feature nor webpage text makes guaranteed profit.

## Financial-ratio display guard

The reporting API must return `null` for revenue-per-visitor and revenue-per-qualified-lead, in addition to net-profit ratios, when monthly revenue/cost evidence is incomplete. Visitor counts are reportable only when the signed certification explicitly attests both `visitor_counts_verified` and `analytics_consent_verified`; marketing consent alone is not analytics consent. When a reconciled aggregate has been signed off, revenue and profit ratios use the SAME certified visitor/lead denominators, never raw GA4 events from a preview or potentially bot-filled campaign source. This repo is not NIJA's IONOS site builder: deploy and verify a separate privacy-respecting pageview implementation at the published origin before calling the website tracking certified.

## Production evidence blockers

The reporting API reads signed evidence from its configured evidence directory; it is not a provider collector or certification workflow. The Stripe bridge only reconciles an authenticated, already-fetched charge snapshot and a separately verified customer-to-lead mapping. This repository does not provide production collectors for ClickBank, Printful, affiliate settlements, or consent-aware visitor analytics. Do not mark those sources complete based on missing data, estimates, or browser events.

No provider credentials, authorized IONOS site-builder access, durable production evidence location, staging evidence, or deployment approval were available for this change. `/admin/revenue-per-visitor` is a route in the standalone billing service and does not establish that the public IONOS site serves it. Keep the report `UNVERIFIED` until source collectors and source-by-source reconciliation are operational, signed evidence is present, and the actual production deployment and authenticated read-only response have been independently verified.

## Permanent capital: owner review and open gates

This is a review process, not production certification or authorization to transact.
Keep financial evidence, IP registers, contracts, succession details and review
records in a restricted owner-controlled store, not in this repository. Follow
`docs/revenue_command_center_owner_access_gate_20261107.md` before deploying or
storing sensitive information in the command center. Its browser-entered estimates
are not the certified website-profit report.

### Revenue inventory and duplicate work

| Stream | Existing work to reuse | Evidence needed before scaling |
| --- | --- | --- |
| Trading IQ | README's Trading IQ recovery checkpoint; [#3774](https://github.com/dantelrharrell-debug/Nija/issues/3774), [#3696](https://github.com/dantelrharrell-debug/Nija/issues/3696) | Exact checkout and product, sandbox payment, delivery/entitlement, retries and refunds; reconciled receipts, fees and support costs. |
| Trading Foundations | README's Foundations checkpoint; [#3696](https://github.com/dantelrharrell-debug/Nija/issues/3696) | Correct checkout and terms, private fulfillment and buyer access, refund/revocation, hosting and delivery costs. |
| Founding 100 | README's Founding 100 checkpoint; `docs/FOUNDING100_READONLY_CERTIFICATION.md` | New enrollment remains waitlist-only; verify any existing agreements, recurring invoices, entitlement, refunds, service costs and actual collections separately. |
| Commerce, affiliates and other proceeds | `docs/WEBSITE_PROFIT_SOURCE_COLLECTION.md` and the existing signed reporting pipeline; [#3537](https://github.com/dantelrharrell-debug/Nija/issues/3537) | Source-by-source settlement, fulfillment, refunds, fees and all allocated costs, with transaction-level deduplication. Unavailable sources are not zero. |

These are inventories of work and blockers, not proof that any checkout is live,
profitable or ready to scale. For every stream, finance should retain evidence of
the reporting window, actual collections and refunds, fulfillment, fees, attributable
costs and resulting unit economics. Do not equate trials, orders, clicks or checkout
starts with collected revenue. Reconcile across providers and to bank records before
making profitability claims. The prior profit-certification work in #3537 is not a
substitute for a current, independently verified close.

### Cash and treasury

The existing owner-authenticated `/api/treasury` is a read-only planning interface.
It accepts only a separately secured, trusted reconciliation file, not browser
certification. `permanent_capital_evidence.py` checks owner binding, unique source
references, USD, reconciliation and a maximum 24-hour age; evidence provenance,
completeness and non-overlap still require independent finance verification.
Missing required balances return an unverified response. Optional `restricted_cash`
and `monthly_operating_cash_outflow` records use the same schema and validation;
if absent, their values and the dependent runway are `null`, not zero. Monthly
outflow must additionally specify `period: YYYY-MM` for the latest completed UTC
calendar month; stale or partial periods make the evidence unverified. Restricted
cash must not be included in `unrestricted_cash`. The latter excludes customer
funds and other funds NIJA cannot freely use.

The report exposes unrestricted cash, taxes, other liabilities, operating reserve
floor, committed spending and optional restricted cash and monthly operating cash
outflow in USD cents. Planning surplus is unrestricted cash less the four required
obligations and reserve amounts, floored at zero; a separate funding shortfall
shows any deficit. It is **not** a legal determination of distributable cash.
Runway is a rough 30-day-month estimate, rounded down to whole days: unrestricted
cash less taxes, other liabilities and committed spending, floored at zero, divided
by the reconciled monthly operating cash outflow. A missing or zero outflow yields
`null`. Finance must assess whether that month is representative and avoid
counting obligations both in that outflow and in the deducted balances; assess
timing and reserves separately. This estimate is not a solvency forecast.

Reconcile opening cash plus actual cash inflows less outflows to closing bank and
provider balances separately from accounting profit; match transfers between accounts
and settlements to avoid counting them as revenue. Account for taxes, liabilities,
restricted/customer funds and essential operating reserves. Unknown or unreconciled
amounts remain unknown; cash balances do not prove accounting profit.

The existing proposed split of planning surplus is 35% AI R&D, 20% expansion,
20% additional reserves, 15% long-term assets and 10% owner distributions; rounding
remainder goes to reserves. It is illustrative only, subject to owner approval,
solvency assessment and CPA review. The endpoint authorizes no transfers, purchases
or distributions, and customer funds and essential reserves must never fund
speculative trading.

### IP, licensing and succession feasibility

- In a private register, identify software, content, trademarks and third-party
  components, the legal owner, creation dates, contributor/employment assignments,
  licenses, restrictions and supporting documents. Terms asserting ownership are
  not proof of chain of title. Record trade secrets by restricted reference, with
  access and retention controls; do not publish algorithms or confidential materials.
- Ask counsel to assess trademark searches/registrations, copyright ownership and
  registrations, and patent eligibility, prior art, timing and disclosure risks.
  Treat all as unverified until counsel reviews evidence; do not make filings here.
- For enterprise licensing, APIs, partnerships and recurring contracts, record
  demand evidence, prospective terms, cost/support economics, data and security
  obligations, and legal/regulatory review before any launch or subscription.
  No customer or partner data belongs in the public repository.
- With an attorney and CPA, compare holding-company and succession options,
  ownership and tax consequences, continuity, access/key custody, successor
  authority and recovery procedures. Document risks and alternatives privately.
  Do not form entities, transfer assets or create trusts without separate approval.

### Weekly owner review

Each week the owner reviews a dated private record with source references, reporting
periods, reconciliation status, responsible parties, blockers and next review dates:

1. Compare the latest **verified closed calendar month** net profit per certified
   unique visitor with the $1 target. If evidence, consent or denominators are
   missing, record UNVERIFIED, not zero or a target achievement. Weekly observations
   do not replace the month-only certified report.
2. Review recurring revenue separately from one-time collections: reconciled paid
   invoices, refunds, cancellations and period/basis; no forecast or trial as cash.
3. Review cash reconciliation, restricted funds, tax/liability obligations, reserve
   floor, shortfall and runway with evidence timestamps and missing inputs.
4. Review stream-level verified margins and unit economics, actual R&D spending and
   proposed R&D funding separately from approved or paid amounts.
5. Review the commercial, IP, regulatory, succession and production-access blockers,
   assigning an owner and due date. Record owner decisions without treating the review
   itself as authorization for transfers, orders, purchases, filings or activation.

No automatic schedule, collector, production deployment, live trading order, change
to protected trading configuration, investment purchase, financial transfer, legal
filing or new paid subscription is authorized by this initiative alone.
