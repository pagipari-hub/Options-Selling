# Weekly RSI: four independent stock-level exit cases

Status: implementation and historical calculation in progress  
Repository branch: `feature/historical-options-backtest`

## Common entry signal

- Use adjusted weekly closing prices.
- Calculate Wilder RSI(14) from weekly closes.
- Calculate a 9-week simple moving average of that RSI.
- A signal occurs only when RSI crosses from at/below its 9-week average to above it, and the signal week's RSI is strictly greater than 60.
- Confirm the signal only after the weekly candle closes.
- Enter at the first available NSE session's open in the following week.
- The eligible universe is date-aware: the stock must have at least one listed stock-option record on the actual entry date.

Weekly candles are formed from NSE daily sessions grouped into Monday-Friday weeks: first session open, maximum high, minimum low, and last session close. This means holiday-shortened weeks use the actual first and last available sessions.

## Four independent exit cases

1. **Fixed 5%** — exit when the daily high reaches entry price × 1.05. If the session opens above the target, use the opening price; otherwise fill at the target. No stop-loss and no RSI fallback.
2. **Fixed 10%** — same execution rule at entry price × 1.10. No stop-loss and no RSI fallback.
3. **Fixed 20%** — same execution rule at entry price × 1.20. No stop-loss and no RSI fallback.
4. **Weekly-low trailing stop** — initial stop is the low of the completed signal week immediately preceding entry (the prior weekly candle). Once a daily high first reaches +2% from entry, activate trailing. At the start of each subsequent week, raise the stop to the prior completed week's low, but never lower it. There is no fixed profit target.

If the next week's entry open is at or below the initial stop, skip the signal because the stop was already breached before an entry could be made. Record it separately from executed trades. For subsequent stop exits, if the session opens below the active stop, fill at the open; otherwise, if the session low touches the stop, fill at the stop. The active stop is checked before the +2% activation condition on each daily bar. Daily OHLC cannot reveal the order of intraday events, so this is the conservative convention when an already-active stop and a threshold occur in the same session.

A weekly low becomes an active trailing stop only from the next week's first session. The current, incomplete week's low is never used as a stop during that same week.

## Re-entry

After an exit, the strategy may act on a fresh signal formed at the exit week's close and enter in the following week. It cannot enter again based on a signal formed before the prior trade exited. If a position remains open at the end of the archive, it is reported as open and blocks another entry in that stock.

## Reporting

Each case has its own trade CSV and summary. Headline statistics exclude trades spanning unresolved rights, merger, demerger, or other corporate-action events; flagged trades remain in the raw trade CSV.

Report trade count, closed/open positions, target hits where applicable, trail activations and stop exits where applicable, win rate, average/median trade return, profit factor, average/median holding sessions, and annual breakdown.

Returns are gross stock returns. Brokerage, taxes, slippage, and dividends are not deducted. The sum of trade returns is unweighted, non-compounded, and is not a portfolio return. No options execution or live orders are part of these four stock-signal experiments.

## Separation from earlier research

The validated daily-RSI crossover baseline and the earlier daily fixed-target experiment remain separate. These four experiments use weekly RSI and must not be compared as if they were the same signal frequency or strategy.
