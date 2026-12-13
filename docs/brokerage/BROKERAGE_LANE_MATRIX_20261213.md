# NIJA brokerage lane matrix — 2026-12-13

Base: `origin/main` at `eed5d12ca`. Read-only inventory. No broker was called,
no credential was used, and no runtime setting was changed. Production remains
`READ_ONLY_RECOVERY` with `allow_new_orders=false`.

## Evidence classes

| Class | Meaning |
|---|---|
| simulated | Unit tests with mocks or fixtures |
| isolated | Local or CI run against isolated services (for example real Redis) |
| authentic_brokerage | Sandbox or paper account at the real provider |
| authentic_production | Fresh observation from the deployed production release |

Only `authentic_production` satisfies a requirement in
`bot/broker_operational_status.py`.

## Lane inventory

Static code presence only. "Present" means a method exists, not that it works
against the provider.

| Lane | Implementation | Auth | Market data | Balances | Orders | Cancel | Positions | Profile default (`bot/broker_profiles.py`) | Highest evidence on record |
|---|---|---|---|---|---|---|---|---|---|
| Kraken | `bot/broker_manager.py` `KrakenBroker` (5,387 lines) plus recovery/collector modules | Present | Present | Present | Present | Not in class | Present | `active` unless `KRAKEN_EXECUTION_DISABLED=true` | simulated + isolated ([PR #4394](https://github.com/dantelrharrell-debug/Nija/pull/4394)); 0/13 production observations |
| Coinbase | `CoinbaseBroker` (4,218 lines) | Present | Present | Present | Present | Present | Present | `active` (micro-cap) | simulated |
| Alpaca | `AlpacaBroker` (1,279 lines); `AlpacaEquityBrokerAdapter` | Present | Present | Present | Present | Adapter only | Present | `passive` unless `NIJA_ALPACA_EXECUTION_ENABLED=true` | simulated; paper key exposed (#4429) |
| OKX | `OKXBroker` (795 lines) | Present | Present | Present | Present | Not in class | Present | `passive` unless an OKX execution flag is set | simulated |
| Binance | `BinanceBroker` (558 lines) | Present | Present | Present | Present | Not in class | Present | `passive` unless `NIJA_BINANCE_EXECUTION_ENABLED=true` | simulated |
| Tradier | `bot/live_broker_adapters.py` `TradierOptionsAdapter` | Token only | Present | Missing | Present | Present | Missing | `passive` | simulated |
| Interactive Brokers | `InteractiveBrokersFuturesAdapter` | Gateway socket | Present | Missing | Present | Present | Missing | `passive` | Owner policy: DISABLED |

No lane has `authentic_production` evidence for any of the 12 requirements
(authentication, market data, balances, orders, positions, execution controls,
risk limits, emergency stop, recovery, monitoring, audit logs, activation
controls). Every enabled lane therefore classifies as `QUALIFICATION_PENDING`
or lower.

## Findings

1. Alpaca and Binance profiles defaulted to `execution_mode=active` with no
   per-lane qualification gate. Corrected with owner approval (2026-12-13):
   both now default to `passive`, and no profile setting can submit an order
   without the per-lane gate below.
2. `bot/member_broker_cells.py` models only `kraken` and `alpaca`. It is a
   planning model and not wired into execution.
3. Tradier and Interactive Brokers adapters have no balance or position
   reads, so they cannot meet reconciliation requirements as written.
4. `_stub_fill` helpers in `bot/live_broker_adapters.py` are defined but not
   called; disconnected adapters return hard errors
   (`bot/tests/test_broker_layer_authority_hardening.py`).
5. The treasury sweep in `bot/live_broker_adapters.py` can call Alpaca ACH,
   Stripe or a webhook. Its default backend is `log_only`; it must stay so
   (withdrawals and transfers are not authorized).

## Dashboard states

`bot/broker_operational_status.py` classifies each lane independently into
one of `DISABLED`, `DISCONNECTED`, `READ_ONLY_RECOVERY`, `ISOLATED_TEST`,
`PAPER_TRADING`, `QUALIFICATION_PENDING`, `READY_FOR_OWNER_APPROVAL`,
`LIVE_TRADING_ACTIVE`, `EMERGENCY_STOP`. Precedence, highest first:

1. Interactive Brokers or a lane that is not enabled: `DISABLED`.
2. Global or lane emergency stop: `EMERGENCY_STOP`.
3. Lane recovery active: `READ_ONLY_RECOVERY`.
4. Not connected: `DISCONNECTED`.
5. Isolated test or paper mode: `ISOLATED_TEST` / `PAPER_TRADING`.
6. Live mode while account-wide recovery is set: `READ_ONLY_RECOVERY`.
7. Any requirement without production evidence: `QUALIFICATION_PENDING`.
8. Missing owner authorization bound to the exact release, lane and the
   currently deployed risk-configuration SHA-256, `allow_new_orders` not exactly `True`, or no observed
   live order path: `READY_FOR_OWNER_APPROVAL`.
9. Otherwise: `LIVE_TRADING_ACTIVE` (observational only).

Every result carries `grants_authority=false`. The classifier has no I/O.

## Execution gate (wired into the order path)

`bot/broker_lane_execution_gate.py` makes the classifier enforceable. Every
order submission asks it for a decision for that one lane before the existing
canonical gate (`can_execute()`), and before the startup-probe allowance:

| Surface | Lanes |
|---|---|
| `bot/broker_manager.py` `_reject_if_unauthorized_order_submit` | Coinbase, Alpaca, Binance, Kraken, OKX broker classes |
| `bot/broker_integration.py` `_reject_if_unauthorized_order_submit` | Coinbase, Kraken, OKX adapters |
| `bot/live_broker_adapters.py` `_authority_blocked` | Alpaca equity, Tradier, Interactive Brokers |
| `KrakenBroker._kraken_private_call`, `KrakenBrokerAdapter._kraken_api_call` | Kraken `AddOrder`, `AddOrderBatch`, `EditOrder`, `AmendOrder` (validate-only `AddOrder` excepted) |
| `_OKXRestClient.place_order`, `bot/okx_runtime_patch.py` `place_order` | OKX |
| `bot/multi_asset_executor.py` `CoinbaseBrokerAdapter.place_order` | Coinbase |

A lane is allowed only when all of the following hold; anything else denies:

1. The lane is one of the seven and is not Interactive Brokers (always denied).
2. `NIJA_BROKER_LANE_AUTHORIZATION_PATH` points to a readable JSON envelope
   (at most 256 KiB) signed with Ed25519 by the owner key in
   `NIJA_OWNER_LANE_AUTHORIZATION_PUBLIC_KEY`. Unknown or missing fields deny.
3. The document's `release_commit` equals the running release
   (`NIJA_RELEASE_COMMIT`, else `RENDER_GIT_COMMIT`, 40 hex).
4. Its `risk_configuration_sha256` equals the SHA-256 of the file at
   `NIJA_RISK_CONFIGURATION_PATH`, read at decision time.
5. The current time is inside `issued_at_epoch` .. `expires_at_epoch`.
6. The document's own entry for that lane classifies as
   `LIVE_TRADING_ACTIVE`: enabled, connected, mode `live`, no lane or global
   emergency stop, no recovery, all 12 requirements `authentic_production`,
   a named approver, and `allow_new_orders` exactly `true`.

The decision is recomputed on every order with no cache, so a restart, an
emergency stop or a risk-file change takes effect on the next order. Lane
denials raise `ExecutionBlocked` (or return an error result in the adapter
layer) and are not recorded as exchange rejections. A lane decision never
replaces the canonical gate: both must allow.

No authorization document or owner key exists in this repository or in
production, so every lane is denied today, including exits and paper orders
routed through these surfaces. Kraken validate-only `AddOrder` (startup
preflight) is the only order-shaped call still permitted.

## Source pins updated

`bot/broker_manager.py` is pinned by SHA-256 in the unapproved recovery
template `ops/recovery/render_readonly_baseline.json` and in the reviewed
secret-context manifest. Changing it required re-pinning, with no new
exception: the template digest, its detector identity in `.secrets.baseline`
(same row, same line), the manifest's `files` and
`recovery_digest_replacements` entries, and `CURRENT_REVIEW_SHA256` in
`scripts/check_reviewed_secret_context.py`. The template stays
`operator_approved: false` with no approval, deployment or commit. Any
deployment needs a fresh owner approval for the exact release.
