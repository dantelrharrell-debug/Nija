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
| Alpaca | `AlpacaBroker` (1,279 lines); `AlpacaEquityBrokerAdapter` | Present | Present | Present | Present | Adapter only | Present | `active` | simulated; paper key exposed (#4429) |
| OKX | `OKXBroker` (795 lines) | Present | Present | Present | Present | Not in class | Present | `passive` unless an OKX execution flag is set | simulated |
| Binance | `BinanceBroker` (558 lines) | Present | Present | Present | Present | Not in class | Present | `active` | simulated |
| Tradier | `bot/live_broker_adapters.py` `TradierOptionsAdapter` | Token only | Present | Missing | Present | Present | Missing | `passive` | simulated |
| Interactive Brokers | `InteractiveBrokersFuturesAdapter` | Gateway socket | Present | Missing | Present | Present | Missing | `passive` | Owner policy: DISABLED |

No lane has `authentic_production` evidence for any of the 12 requirements
(authentication, market data, balances, orders, positions, execution controls,
risk limits, emergency stop, recovery, monitoring, audit logs, activation
controls). Every enabled lane therefore classifies as `QUALIFICATION_PENDING`
or lower.

## Findings

1. Alpaca and Binance profiles default to `execution_mode=active` with no
   per-lane qualification gate. Today only the account-wide
   `allow_new_orders=false` and recovery gates stop them. Changing profile
   defaults is a trading-configuration change and needs owner review; it is
   not changed here.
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

Every result carries `grants_authority=false`. The module has no I/O and is
not wired into the runtime or any dashboard route yet; wiring it to the
canonical runtime's evidence is a separate reviewed change.
