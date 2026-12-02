# Kraken historical evidence collection through the live client

Status: proposed opt-in recovery integration; human review and green hosted
security/recovery checks are required before deployment. This is not the
account-certification collector or a replacement order-admission controller.

The existing v363 worker can schedule a separate read-only collection thread
using the running multi-account manager's unique connected Kraken object and
canonical monitoring enum. It never constructs credentials or another client.
Pending-fill recovery continues independently of the historical read thread.

After review, set `NIJA_KRAKEN_HISTORY_RECOVERY_DIR` to a canonical absolute
directory owned by the service UID, mode 0700. Leaving it unset disables this
feature. Preserve and review existing production recovery state before any
deployment. Do not deploy merely to make a status display green.

An authorized operator places one mode-0600 `request.json` in that private
directory, with exactly these fields (example metadata only):

```json
{
  "request_id": "0123456789abcdef0123456789abcdef",
  "account_scope": "platform:kraken",
  "created_at": 1,
  "max_pages": 2
}
```

Use a newly generated 32-character lowercase hexadecimal ID and the actual
current epoch time. The example timestamp is deliberately invalid. The request
expires after 300 seconds before collection begins. Verify the account scope
against the operator-approved registry; software routing metadata alone does
not authenticate ownership. This interface does not grant member access.
Never place credentials, API keys or arbitrary endpoints in the request.

The consumer rejects malformed/shared/foreign-owned/symlinked request files,
duplicate JSON keys, out-of-range pages and ambiguous brokers before reads.
The maximum is 100 pages per endpoint per pass, but ONLY when an approved,
explicit one-shot request selects that budget via `max_pages`. An existing
request retains its original budget; the example uses two pages. Missing
client/category leaves
the request pending. A private process lock prevents simultaneous consumers.
A permanent, fsynced `<request_id>.claimed.json` is created before reading.
Interrupted or failed collections are not automatically replayed. Retain claims
and failure evidence for review; do not erase them to get a success result.

The collector reads only Balance, TradesHistory, ClosedOrders, Ledgers and OpenOrders,
through the existing broker's private-call controls. Two complete historical
passes must agree and before/after balances must match. After history collection,
two complete cursor-paginated OpenOrders reads must agree. The operator-selected
`max_pages` also bounds each open-order pass (50 orders per page). No symbol,
client-ID or user-reference filter is applied. A changed row or balance,
unexhausted page chain or API failure produces failure evidence. Output is
atomically committed as mode-0600 `<request_id>.evidence.json`. Error receipts contain exception type and fixed allowlisted failure labels.
Raw history is never emitted to application logs.

These are bounded page reads, not a global hard wall-clock timeout. A currently
running private read retains the broker transport's timeout. Monitoring reads
can still consume shared rate capacity; use this one-shot operation deliberately.
Kraken's current documentation says `count` is not the total matching history.
For offset reads, the collector continues until a page has fewer than 50 records;
50 is the default TradesHistory limit and the page size for ClosedOrders and
Ledgers. A full last page requires another read, including an empty terminal
page when the history length is an exact multiple of 50. If that terminal read
would exceed the explicit budget, collection fails. The collector cannot infer
the total or a sufficient `required_pages` value from `count`, and does not
automatically change pagination mode or increase the budget. These rules follow
the official [TradesHistory](https://docs.kraken.com/api-reference/account-data/get-trades-history),
[ClosedOrders](https://docs.kraken.com/api-reference/account-data/get-closed-orders)
and [Ledgers](https://docs.kraken.com/api-reference/account-data/get-ledgers-info)
contracts. Never treat partial data as complete history or replay a consumed request.
Preserve the failed claim and evidence. A new request ID and separately approved
rate/budget plan are required for a new attempt.

Kraken documents a per-key REST call counter: ledger/trade-history calls cost
two units, most other reads one; decay depends on tier
(https://docs.kraken.com/exchange/guides/rest/ratelimits).
Two passes across three paginated endpoints can take substantial time. Before
approving a request above ten pages, independently verify the broker's
monitoring throttles, rate budget, account scope and production impact.
This opt-in capability does not override broker throttles, safety gates,
backup/restore requirements, historical reconciliation or proof freshness.

No ledger writes, order placement/cancellation, kill-switch changes, execution
marker writes or authority promotion occur. Historical broker timestamps stay
unchanged. Repeat-read agreement is not an atomic broker snapshot, independent
account identity, protective-order coverage or ledger reconciliation.
The output explicitly preserves those unverified states.

After a successful collection, independently reconcile all historical fills
and fees against durable intents and positions. Classify buys/sells as opening
or closing only with proven position/lot links. Verify current protective
orders, all required accounts, complete recovery backups and the reviewed live
admission integration separately. This collector does not clear the unresolved
Kraken records or authorize trading.

Rollback: disable the optional directory setting through the reviewed release
process and revert this code if necessary. Preserve requests, claims and evidence;
do not remove ledger state, recovery queues or historical execution records.

## Current open-order evidence

The evidence envelope now includes `open_orders` keyed by broker order ID and
`open_orders_observations` containing the request-start and response-finish time
of each pass. Both fields participate in the evidence hash. Historical order/fill
timestamps remain untouched. Use the first request-start as the conservative
observation bound; report completion must not refresh it. These sequential reads
are not an atomic account snapshot and cannot exclude intervening changes.

Open-order read errors, malformed pages, duplicate IDs, repeated/invalid cursors,
page-budget exhaustion, clock regression and changes between passes reject the
whole collection. Error receipts keep fixed labels without broker error text.
The existing private request claim prevents automatic retries.

`protective_exit_coverage_verified` remains false: an order being present does
not prove account ownership, position linkage, remaining quantity, correct side
or stop coverage. Those checks and fresh dispatch-time evidence remain mandatory.
This change supplies the missing readback to the existing recovery path; it does
not install the pre-trade certification producer or enable admission.

Endpoint contract: https://docs.kraken.com/api-reference/account-data/get-open-orders

Rollback of this addition: revert the readback change without deleting requests,
claims or evidence; historical receipts remain historical. No schema migration.

### Current inventory request

On a release containing the current inventory reader, the same private request
publisher can select `"mode": "current_inventory"`, `"account_scope": "platform:kraken"`
and `"max_pages": 1` with a fresh request ID and timestamp. Omit `use_cursor`.
The existing worker and lock handle the request. It reads BalanceEx, one unfiltered, unlimited
OpenOrders response and unconsolidated OpenPositions through the selected
direct broker. A pagination marker or an unexpected result shape denies the diagnostic. See the [Kraken OpenOrders contract](https://docs.kraken.com/api-reference/account-data/get-open-orders).
The private result is `<request_id>.inventory.json`. Each observation has its own
start and finish time. Check those times before using the data. This separate
file supplies diagnostic input only. Historical recovery, independent matching
and startup verification retain their existing evidence requirements.
