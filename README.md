# NIJA AI Trading LLC — Platform, Operations & Recovery

Official project documentation. Revised January 2, 2027 (Pacific).

## Current operational status — January 2, 2027 (Pacific)

This checkpoint supersedes earlier open-status descriptions without invalidating historical evidence.

| Workstream | Recorded status and next action |
| --- | --- |
| Academy ($99) | Owner acceptance and synthetic recipient archive integrity reported PASS. Paid activation remains subject to applicable licensing, tax, settlement, channel scope and final release approval. |
| Trading IQ | Security qualification remains held; resolve exact outstanding findings before hosted acceptance. |
| Billing | Isolated candidate regression progress recorded; additional negative cases remain unresolved. Not a production release. |
| Workshop, journal and merchandise | Independent qualification and positive transaction economics required; no new activation certified. |
| Founding 100 | Waitlist; approved qualifying-trade trial trigger unchanged. |
| Website | Private conversion-funnel preview reported tested; visual, navigation and consent QA plus separate publication approval remain. |
| Market Mastery | Planned private educational simulation upgrade: career progression, risk planning, market scenarios, replay and journal; reward decision quality rather than trading frequency or profit. No implementation or public release certified. |
| Trading | READ_ONLY_RECOVERY; allow_new_orders=false. Independent execution certification remains outstanding. |

Keep commercial lanes independent. No genuine customer settlement certified by this checkpoint. Preserve zero additional owner-funded spending, free core educational gameplay, no wagering or paid gameplay advantages, and separate release approvals.

## Commercial verification update — January 1, 2027

Authenticated commerce readback confirms the Academy $99 digital course remains in draft with its course archive attached. Attachment alone did not establish recipient delivery or refund enforcement at that checkpoint; see January 2 status for subsequent acceptance evidence. Complete product-specific acceptance before paid activation.

Prioritize the first independently qualified offer. Reconcile applicable gross-receipts taxes, processor fees, refunds, fulfillment costs and actual bank settlement. Documentation-only changes must not trigger unnecessary deployments or incremental costs; verify CI and deployment triggers before merging.

## Operational checkpoint | January 1, 2027 (Pacific)

NIJA AI Trading LLC is an education-first trading technology business, not an investment advisory service. Commercial qualification and automated-trading recovery are independent release boundaries.

| Workstream | Current recorded status |
| --- | --- |
| Trading platform | Read-only recovery remains in force. Recent reported runtime synchronization is progress, not independent execution certification. New orders remain disabled. |
| Academy and Trading IQ | Engineering qualification continues; hosted payment, delivery, refund, recovery and applicable independent acceptance remain required before paid activation. |
| Educational workshop and journal | Standalone offer qualification authorized; not released by this checkpoint. |
| Merchandise | Existing commerce and fulfillment infrastructure; verify applicable provider eligibility, funding, tax and positive transaction economics independently. |
| Founding 100 | Waitlist; preserve the approved trial trigger and separate billing acceptance. |

Prioritize the first independently qualified offer, without waiting for unrelated products or trading recovery. Verify actual customer receipts, fees, refunds, tax, fulfillment costs and bank settlement before reporting realized cash flow. The target of $1 net operating profit per verified unique visitor is not an achieved result or guarantee.

Preserve `READ_ONLY_RECOVERY`, `allow_new_orders=false`, applicable independent review, separate final release authorization and $0 additional owner-funded spending. No production deployment, live payment, credential change or trading activation is authorized by this documentation. Historical checkpoints below are retained; confidential evidence remains private.


## Operating model

NIJA develops education-first trading technology, simulation, analytics and independently governed brokerage connectivity. NIJA is not an investment advisory service. Product availability, engineering completion, deployment and independent operational acceptance are distinct states.

## Platform and service boundaries

| Boundary | Responsibility |
| --- | --- |
| IONOS | Public website, assessment, customer navigation and approved marketing/support surfaces |
| Render | Python application services, isolated TEST environments and PostgreSQL persistence |
| Stripe | Payment processing, signed webhook events, refunds and settlement evidence |
| Shopify / Printful | Merchandise catalog, checkout and fulfillment; digital delivery contingency where approved |
| GitHub / CI | Versioned source, review, reproducible checks and release evidence |
| Email / CRM / analytics | Consent-based lead management, support, attribution and reporting |
| Brokerage cells | Broker-specific account, order, position, risk and reconciliation authority |

These are documented integration boundaries, not a fresh certification that every connector or service is operational.

## Commercial qualification and cash flow

Release each independently qualified offer without waiting for unrelated systems. Verify the actual offer, applicable licensing and tax, provider eligibility, checkout, recipient delivery, refunds, access revocation where applicable, restart recovery and positive transaction economics. Use isolated synthetic tests before any separately authorized live release. Do not count test orders, pending payouts or account capability as revenue.

Reconcile actual customer receipts, refunds, collected sales tax, processor fees, fulfillment and other operating costs with the corresponding bank settlement. Track net operating profit per verified unique visitor using matching reporting periods; the $1 target is not guaranteed. Use existing resources and consent-based organic acquisition.

## Security, privacy and recovery

- Maintain least privilege, separate TEST and production credentials, signed webhook validation, idempotency and restricted customer entitlements.
- Keep credentials, personal information, paid content and private provider evidence out of public source.
- Preserve immutable source pins, artifact hashes, encrypted backups, schema and role manifests, and independently witnessed isolated restoration where applicable.
- Verify recovery against the exact candidate and actual runtime; health checks, local fixtures and author-reported tests are not production acceptance.
- Retain previous verified baselines; rollback must not replay payments, resurrect refunded access or overwrite newer records.

## Release and verification workflow

1. Identify the exact product or broker scope and reconcile existing evidence.
2. Inspect pinned source, required checks, dependencies and applicable provider restrictions.
3. Run authorized isolated acceptance and negative regression checks with verified zero incremental cost.
4. Obtain applicable independent human acceptance and witnessed recovery evidence.
5. Present exact release changes, rollback and remaining risks for separate owner authorization.
6. Verify the authorized deployed artifact and actual operational outcomes; fail closed on missing evidence.

No production deployment, live payment, live order, credential change or transfer is authorized by this README. Preserve `READ_ONLY_RECOVERY`, `allow_new_orders=false` and $0 additional owner-funded spending.

### Broker-cell architecture

The platform is organized as a control plane plus isolated broker cells:

```text
NIJA CONTROL PLANE
│
├── NIJA_KRAKEN_CELL
├── NIJA_COINBASE_CELL
├── NIJA_OKX_CELL
└── NIJA_ALPACA_CELL
```

Each broker cell owns its own mutable trading state and is responsible for its own:

- broker/API adapter,
- account and user membership,
- credentials and access scope,
- strategy configuration,
- risk configuration,
- APEX runtime,
- NijaCoreLoop runtime,
- positions,
- orders and fills,
- realized/unrealized P&L,
- exposure and capital accounting,
- broker-local health state,
- circuit-breaker state,
- broker-local halt/recovery state,
- rate-limit handling,
- reconciliation state,
- runtime telemetry.

The design rule is:

> **Share visibility. Do not share mutable trading state.**

A consolidated NIJA dashboard may aggregate read-only summaries across brokers, but it must not become the shared source of truth for broker execution state.

---

### Isolation Contract

A brokerage must not be able to accidentally execute, halt, mutate, or account for another brokerage's trading state.

Canonical routing hierarchy:

```text
broker_id
  -> account_id
    -> user_id
      -> strategy_id
        -> position/order
```

Every execution path should remain attributable to immutable routing identity such as:

```text
broker_id
account_id
user_id
strategy_id
client_order_id
```

Examples of prohibited cross-cell behavior:

```text
Kraken order -> Coinbase queue
Coinbase balance -> Kraken position sizing
OKX failure -> global broker shutdown
Alpaca circuit breaker -> Kraken execution disable
one broker's P&L -> another broker's capital authority
one broker's position cache -> another broker's reconciliation state
```

Unknown or unregistered brokers fail closed.

---

### Broker-Local Failure Containment

The broker-cell design intentionally minimizes blast radius.

If Kraken loses authoritative position visibility, the expected behavior is:

```text
KRAKEN_CELL -> SAFE / HALTED FOR NEW ENTRIES
COINBASE_CELL -> unaffected
OKX_CELL -> unaffected
ALPACA_CELL -> unaffected
```

Protective exits remain eligible where the runtime has authoritative state and the required safety gates permit them.

A broker-local incident must not automatically become a platform-wide trading stop unless the failure is genuinely platform-wide, for example:

- shared credential compromise,
- confirmed systemic order-generation defect,
- corrupted shared market data affecting every broker,
- invalid global risk authority,
- compromised writer/fencing authority,
- other platform-wide integrity failures.

---

### Hierarchical Kill Switches

NIJA should use the lowest appropriate shutdown scope:

```text
GLOBAL_TRADING_ENABLED
BROKER_TRADING_ENABLED
ACCOUNT_TRADING_ENABLED
USER_TRADING_ENABLED
STRATEGY_TRADING_ENABLED
```

Examples:

```text
single strategy defect -> halt strategy
single user/account risk breach -> halt account/user
Kraken API outage -> halt Kraken cell
platform-wide authority compromise -> global halt
```

Do not escalate a broker-local problem into a global shutdown without evidence that the problem crosses broker boundaries.

---

### Broker-Cell Runtime State

Each broker cell should independently progress through a state machine equivalent to:

```text
STARTING
  -> SYNCING
    -> READY
      -> DEGRADED
        -> SAFE / HALTED
          -> RECOVERING
            -> READY
```

A cell must not report `READY` merely because the process is alive.

Before new entries are permitted, the cell should prove the broker-specific prerequisites required by its execution path, including authoritative state such as:

- broker connection/authentication,
- current balances/capital,
- open orders,
- open positions,
- reconciliation freshness,
- risk readiness,
- strategy readiness,
- execution readiness,
- writer/authority requirements where applicable.

---

### Kraken Safety Requirement

Kraken remains especially sensitive because prior incidents showed that the canonical protection path could fail to surface an actual Kraken margin ETH position even while other readiness signals appeared healthy.

Therefore:

```text
Kraken authoritative position visibility unproven
    -> KRAKEN_CELL remains SAFE/HALTED for new Kraken entries
    -> other broker cells remain independently eligible
```

Do not promote Kraken to `READY` until the required Kraken position/open-order/balance reconciliation path has produced authoritative current evidence.

Kraken margin capabilities may also differ from spot/account-segmentation capabilities, so application-level runtime isolation remains mandatory even when broker-native account separation exists.

---

### Capital, Risk, Strategy, and User Separation

Each broker/account/user runtime maintains its own strategy and mutable risk state.

Do not use a process-global singleton for broker-specific values such as:

```text
current strategy
current broker balance
current broker risk mode
current position cache
current order queue
current circuit breaker
current runtime health
```

Global policy may define maximum ceilings or platform-wide constraints, but evaluation and enforcement must remain broker/account-local before execution.

Capital from one brokerage must not be silently redistributed into another brokerage's sizing calculation.

User capital must not be mixed with platform capital.

---

### Queue and Execution Isolation

The intended logical queue model is broker-scoped:

```text
orders.kraken
orders.coinbase
orders.okx
orders.alpaca
```

Each broker should have its own worker/execution context and dead-letter handling.

Retries must remain idempotent. Broker/client order identifiers must be preserved so a retry cannot silently create an unintended duplicate order.

A broker executor should hold only the credentials required for that brokerage and should use the minimum permissions necessary for execution.

Trading services should not have withdrawal privileges unless a separately reviewed requirement explicitly needs them.

---


## Core safety contracts

Never weaken these contracts to recover faster or increase trade frequency:

- single-writer fencing,
- current writer generation/token,
- nonce protection,
- real broker authentication,
- broker-backed capital authority,
- authoritative position/order reconciliation,
- freshness requirements,
- real execution proof,
- ACK-vs-fill distinction,
- risk governor enforcement,
- broker minimum-order rules,
- kill switches,
- core-thread readiness,
- canonical execution-state transitions,
- authoritative v281 protection coverage with strict boolean readiness,
- fail-closed v347 handling for unavailable, malformed, or unready protection status,
- fail-closed/nonfatal startup convergence without fabricated readiness,
- directional FVG qualification for `BREAK_RETEST` when required,
- protected LIMIT semantics for `LIQUIDITY_FVG_RETRACE` with no silent LIMIT-to-MARKET downgrade,
- canonical `PipelineRequest` resolution for universal exits,
- explicit protected-entry capability before real `BREAK_RETEST` dispatch,
- broker-verified stop-loss and take-profit protection for protected entries,
- fail-closed protected-entry reconciliation when protection cannot be verified,
- broker-backed fill/order state,
- user/platform capital separation,
- broker-cell isolation,
- protective exit eligibility,
- fail-closed unknown broker handling.

---

## Paper evidence review (read only)

The legacy `PaperTradingAccount` writes `paper_trading_data.json`. Review its
recorded closed fills and open-position exposure without contacting a broker:

```bash
python -m scripts.review_paper_trades --input paper_trading_data.json
```

The report distinguishes partial close fills from completed trades, shows
recorded P&L by symbol and a uniform 20% price-drop scenario for open positions,
and flags repeated negative outcomes, missing fees, strategy IDs, and insufficient samples.
For a legacy paper account with valid cash and position marks, it also checks
gross exposure against a 60% paper cap and each symbol against a 25% paper cap.
The paper simulator blocks new entries above these caps and includes allocated
principal in equity. A repeated stop-loss is a review prompt, not proof of a
behavioral mistake. The review command does not modify paper state, select a
strategy, approve a customer, or enable live entry.
The paper account's recorded P&L does not establish net returns after fees and
slippage. Correlation and behavior claims require additional data.

`nija_execution_cli.py backtest` requires an explicit research mode:

```bash
python nija_execution_cli.py backtest --strategy break_retest_replay \
  --symbol BTC-USD --data path/to/verified_ohlcv.csv --output replay.json
```

`break_retest_replay` uses the existing detector on closed historical candles,
enters at the next open, charges configured fees and slippage, and resolves
ambiguous stop/target bars against the trade. It is marked
`detector_replay_only`: it does not model the full NIJA pipeline, broker fills,
or future performance. `sma_demo` remains an explicitly labeled illustration.
The CLI refuses APEX names rather than silently running the SMA example, and
neither research mode can be compared with live trading as strategy evidence.

For a chronological train/holdout report, use verified OHLCV that was not used
to select the detector or its settings, and freeze those decisions before
examining the holdout:

```bash
python nija_execution_cli.py backtest --strategy break_retest_replay \
  --symbol BTC-USD --data path/to/verified_ohlcv.csv \
  --holdout-fraction 0.30 --commission 0.001 --slippage 0.0005 \
  --output heldout-replay.json
```

The first 70% of bars is the training segment. The final 30% is evaluated with
only prior bars available as detector warmup; fees and slippage apply in both
segments. A small held-out trade sample remains inconclusive. This tool does
not tune a strategy, verify the source data, or validate the complete live NIJA
execution path. No real historical dataset is bundled with this repository.

---


## Website disaster recovery runbook (December 14 baseline; not a certified restore)

**Scope:** Recreate https://nijaaitrading.com from an empty hosting environment through the latest independently verified website checkpoint, without depending on continued access to the original IONOS builder. This is a recovery runbook, not evidence that a complete export or restoration exists. The website and trading engine are independent release boundaries. Keep production trading in READ_ONLY_RECOVERY with `allow_new_orders=false`; do not activate live payments or change DNS without separate owner approval.

### 1. Preserve the reconstruction source of truth

- Record exact Git commit/tree, release artifact hashes, deployed version, capture date and owner-approved checkpoint. Keep historical checkpoints; never replace a verified baseline with an untested candidate.
- Export the IONOS AI App & Site Builder project using supported owner-authorized methods: source/build output where available, all page text, route inventory, navigation, styles, responsive screenshots, images, fonts and licenses, forms, redirects, metadata and configuration. If export is unavailable, record missing items and reconstruct from authorized captures; do not bypass access restrictions.
- Capture the complete DNS zone, domain ownership and renewal status, TLS, email authentication records (SPF, DKIM, DMARC), redirects and subdomain mappings. Keep email routing intact.
- Archive private database backups, schema/migrations, consent and suppression records, customer entitlements, payment references, pending outbox records, analytics configuration, and course media in encrypted owner-controlled storage outside the hosting provider. Never commit secrets, personal data, paid media, private exports or account identifiers to this public repository.
- Maintain a private manifest with artifact path, SHA-256, size, source, timestamp, schema version, access requirements, restore instructions and verification result. Keep at least two independent copies and test an isolated restoration. Record missing artifacts as BLOCKED, not complete.

### 2. Rebuild the public website

1. Create an isolated local or authorized preview environment using existing resources. Inventory the repository's actual website sources and build instructions at the pinned commit; do not assume the trading repository contains the entire IONOS site.
2. Restore brand identity, page layouts, responsive navigation, footer, legal disclosures, accessibility, contact information, images and all approved public routes. Compare desktop and iPad/iPhone Safari screenshots against the captured baseline.
3. Restore the free assessment at /free, its 12-question scoring flow and free Starter Kit. Preserve consent capture, server-first persistence, idempotency, admin queue and suppression. Reconcile actual storage, CRM acknowledgment and email delivery separately. Reference [#4396](https://github.com/dantelrharrell-debug/Nija/pull/4396), [#4410](https://github.com/dantelrharrell-debug/Nija/pull/4410), [#4417](https://github.com/dantelrharrell-debug/Nija/pull/4417) and [#4421](https://github.com/dantelrharrell-debug/Nija/pull/4421). Never replay ambiguous historical dispatches automatically.
4. Restore Trading IQ assessment/game, results and the the approved offer; preserve the canonical twelve-round design baseline ([#3703](https://github.com/dantelrharrell-debug/Nija/issues/3703)). Validate anonymous game completion and private results access.
5. Restore the $99 Trading Foundations offer, private buyer authentication, entitlement checks and protected PDF/audio/video delivery. Verify media playback, seeking, refund revocation and restart recovery. Keep the free Starter Kit public; never expose paid assets as a recovery shortcut.
6. Restore Founding 100 enrollment and the approved $50/month offer: the exact 14-day trial begins only after the first verified qualifying live trade. Do not manufacture trade evidence, start billing prematurely or alter existing customer agreements. Verify in TEST only.
7. Restore storefront links and Shopify/Printful integration without duplicating products, orders or customers. Verify approved catalog, prices, shipping and refund disclosures.
8. Restore SEO metadata, canonical URLs, sitemap, redirects, structured data where applicable and crawler rules. Reconcile against the captured route inventory and [#4259](https://github.com/dantelrharrell-debug/Nija/pull/4259); robots.txt is not access control.

### 3. Reconnect independent services

| Service boundary | Recovery requirement |
| --- | --- |
| IONOS / replacement frontend | Reuse existing domain and authorized hosting; restore verified design and routing. Vercel preview is a candidate, not an automatically approved replacement. |
| Render / PocketBase / CRM / Zapier | Restore compatible schemas and durable records; reconcile counts and consent, retry state and dispatch acknowledgments; prevent duplicate delivery. |
| Stripe | Restore TEST configuration first; verify signed webhooks, idempotency, checkout, entitlement, refund and restart behavior. Never recreate live subscriptions from a backup. |
| Resend / business email | Restore verified sender configuration, templates and suppression; test only authorized recipients and verify actual receipt. |
| Google OAuth / analytics | Reuse authorized project and clients; verify redirect allowlists, consent, event deduplication and purchase attribution without exposing credentials. |
| Shopify / Printful | Reconnect existing accounts and catalog; verify links and fulfillment settings without placing orders. |
| Trading platform | Maintain independent read-only boundary; no website recovery action authorizes brokerage writes, collector installation or live orders. |

Inject credentials through approved secret stores, not source files. Use least privilege and distinct TEST/live configurations. If original credentials are unavailable or compromised, stop that integration and obtain separate owner authorization for recovery or rotation.

### 4. Acceptance, cutover and rollback

- Verify source/build reproducibility, artifact hashes, route-by-route content, responsive design, accessibility, HTTPS, redirects, sitemap and anonymous denial of private resources.
- Restore backups into isolated storage; verify record counts, checksums, schema compatibility, customer entitlement and consent integrity. Test duplicates, interrupted writes, refunds and restart recovery. Measure recovery time and data loss; do not claim zero loss without evidence.
- Verify real hosted TEST workflows for the free assessment, Trading IQ, Foundations and Founding 100. Synthetic fixtures alone do not certify hosted behavior. Reconcile analytics with verified settlements and costs; the approved net operating profit per verified unique visitor remains a target, not a guarantee.
- Before any owner-approved cutover, preserve current DNS, mail configuration, deployed artifact and database backup. Prepare a reversible routing change and rollback plan that does not overwrite newer customer records or replay payments.
- After approved cutover, independently check public TLS, route inventory, forms, mail, access controls and monitoring. Roll back or isolate affected services if mandatory checks fail. Record exact evidence and unresolved exceptions.

### 5. Recovery checkpoint maintenance

After every approved website release, refresh the private manifest, source pin, route/content inventory, screenshots, backup hashes, provider configuration references, test evidence and rollback instructions. Retain previous verified checkpoints. A recovery rehearsal must be repeatable by the owner or an authorized successor without relying on a particular AI assistant.

**Current evidence gap:** the existing README documents repository-level implementation and historical checkpoints, but a complete authenticated IONOS export, full current visual/route inventory, private data/media archive and end-to-end clean-room website restore have not been verified by this documentation update. The December 14 date identifies the runbook revision, not a certified production snapshot. No spending, publication, deployment, credential changes, protected merge, live charges or trading is authorized by this section.

---


## Official NIJA Links

- **Website:** https://nijaaitrading.com
- **Mobile documentation:** `mobile/README.md`
- **Owner:** NIJA AI Trading LLC
- **Business phone:** 425-756-0283

## Disclaimer

NIJA AI Trading is not financial advice. Trading involves risk and may result in financial loss. Users are responsible for their trading decisions. NIJA does not guarantee profits, returns, income, trade frequency, order fills, or trading success.


## Historical evidence and revision archive

[Complete previous README, immutable checkpoint](https://github.com/dantelrharrell-debug/Nija/blob/9d4efc31142741dac16210ec5409b1f77eb76bb9/README.md). All earlier operational checkpoints, exact historical evidence, and prior runbooks remain available at that commit. This consolidated revision does not supersede verified historical facts or certify new runtime behavior.
