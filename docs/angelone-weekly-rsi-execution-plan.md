# Angel One execution plan — weekly RSI stock strategy

Status: paper-trading development. Angel One automation and static-IP hosting are deferred; no broker orders are sent by this project at this stage.

## Current delivery decision

- Continue building and validating the weekly RSI paper-trading data pipeline on GitHub Actions.
- Record hypothetical entries, exits, skips, stop levels, targets, costs and performance in the paper journal.
- When the strategy is eventually approved for live use, the user will place orders manually at first. The journal will record the actual manually entered fill details.
- Do not add Angel One order placement, broker credentials, static-IP hosting or automated live execution as a dependency for paper-trading delivery.
- Revisit broker automation only as a separate future milestone after the paper process has demonstrated reliable results and the user explicitly chooses to pursue it.

## Scope

This work applies only to the weekly RSI stock buy-and-hold strategy in this repository. The existing NIFTY weekly options generator is a separate system and must not be repurposed or coupled to this execution path.

The current weekly RSI workflow creates a paper watchlist and journal only. It does not place broker orders. Execution must be added as a separate subsystem while retaining the existing signal calculation as the source of trade candidates.

## Strategy contract to preserve

- Universe: point-in-time NSE F&O stock-option underlyings.
- Signal: completed W-FRI weekly candle; Wilder RSI(14) crosses above its 9-week simple moving average from below; RSI strictly greater than 60.
- Entry intent: next trading session open.
- Capital budget: ₹25,000 per trade; quantity is floor(₹25,000 / actual average fill price).
- Stop reference: low of the previous completed week, not the signal week.
- Skip when the next-session opening price is at or below the Week-1 low.
- Target: +7% from actual average fill price.
- Bank classification exemption; non-banks including NBFCs require confirmed total borrowings exactly zero. Unknown or missing values fail closed.
- No live order is permitted until the user explicitly enables it.

## Target architecture

1. **Signal adapter** — consumes the validated weekly watchlist output and assigns a stable signal ID.
2. **Risk gate** — validates signal age, completed weekly candle, exchange calendar, F&O membership, company type / borrowings status, Week-1 low, price sanity, capital budget and existing exposure.
3. **Angel One SmartAPI adapter** — owns authentication, instrument-token resolution, NSE cash DELIVERY order payloads, order lookup, trade-book reconciliation and cancellation.
4. **Execution state machine** — persists intent before sending an order; records broker order IDs and unique order IDs; handles OPEN, PARTIALLY_FILLED, COMPLETE, CANCELLED, REJECTED and UNKNOWN states. A timeout after submission is UNKNOWN and must be reconciled before any retry.
5. **Position manager** — derives quantity and average entry from actual fills; manages one exit decision at a time; records target / stop / manual exit reason.
6. **Durable journal** — append-only event log plus current position projection; broker reconciliation is authoritative after restart.
7. **Operations** — structured logs, Telegram notifications, health checks, kill switch, daily reconciliation and backup.

## Non-negotiable safety rules

- Paper mode is the default. Live mode must require an explicit environment opt-in and a separate runtime confirmation.
- Never retry a placement request merely because the HTTP request timed out. First search the broker order book / unique order ID / order tag and reconcile.
- Never mark an order filled from the placement response alone. Verify broker order status and filled quantity / average price.
- Partial fills are positions and must be managed; unfilled residual quantity must be explicitly cancelled or left pending according to a tested policy.
- Never place independent stop and target sell orders unless the broker guarantees atomic OCO semantics. Otherwise manage a single exit decision and reconcile before placing the sell.
- Reject unknown symbol-token mappings; do not guess trading symbols or tokens.
- Reject stale, incomplete or inconsistent market/fundamental inputs.
- Never allow an execution workflow to run concurrently with another instance managing the same account state.
- No secrets, access tokens, refresh tokens, TOTP seeds or account identifiers in git, artifacts or logs.

## Hosting / broker compliance blocker

Angel One's SmartAPI documentation states that, effective 1 April 2026, API order placement, modification and cancellation are validated against the registered static IP. GitHub-hosted Actions runners have rotating egress IPs and are therefore not a suitable execution host.

The order-execution process must run on a host whose outbound public IP is stable and registered with Angel One (for example, a properly configured fixed-IP server or a local machine with a registered static IP). GitHub Actions may continue to run tests and generate research artifacts, but must not submit orders from a rotating runner.

Do not copy the legacy data-only client's placeholder 127.0.0.1 IP headers into an order client. The actual network egress IP must satisfy Angel One's registered-IP check.

## Open operational decisions / release gates

1. Confirm the execution host and that its public static IP is registered in the Angel One SmartAPI dashboard.
2. Specify the entry method that can honour the 'next session open' intent without buying when the opening price is at/below Week-1 low. The exact open is not knowable before the opening auction; any post-open order has some execution delay/slippage. Do not silently assume a market or limit order policy.
3. Verify Angel One's supported delivery-order semantics, order-status lifecycle, order-tag limits, rate limits, and any GTT/OCO capabilities against current official documentation and a non-live account test.
4. Verify exchange holidays and next-session calculation using an authoritative NSE calendar, not weekdays alone.
5. Confirm whether the stop is monitored by the service or held broker-side, and define outage behaviour.
6. Run paper/shadow tests and simulated broker contract tests; then perform a user-supervised, non-live broker API validation. No real order before explicit user approval.

## Delivery milestones

- **M1 — design and inventory:** confirm source files, broker API contract, hosting and release blockers.
- **M2 — deterministic execution core:** signal validation, state machine, persistence, idempotency and restart reconciliation with fake broker tests.
- **M3 — Angel One adapter:** authentication, instrument master, delivery order payloads, status/trade-book polling and cancel flow; live placement remains hard-disabled.
- **M4 — operational hardening:** structured logs, alerts, kill switch, daily reconciliation, CI and recovery tests.
- **M5 — paper deployment:** run from the registered static-IP host in paper mode, compare signal / fills / exit behaviour and verify all controls.

A code-complete adapter is not the same as a production deployment. Production readiness requires the host/IP, credentials, broker-side configuration, exchange-calendar source and supervised acceptance tests to be verified.
