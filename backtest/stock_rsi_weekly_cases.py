#!/usr/bin/env python3
"""Four independent weekly-RSI stock experiments on archived NSE OHLC data.

Cases 1-3: exit only at the fixed 5%, 10%, or 20% target.
Case 4: initial stop at the preceding completed week's low; after +2% is
reached, trail using completed weekly lows (stop can only move upward).

Signals are confirmed at the weekly close and entries occur at the next
week's first available daily open. No same-week look-ahead is permitted.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from backtest.stock_rsi_backtest import (
    load_fno_eligibility,
    rsi_wilder,
    flag_trades_crossing_unresolved_actions,
)
from backtest.nse_corporate_actions import apply_price_adjustments, fetch_actions


def prepare_daily(frame: pd.DataFrame) -> pd.DataFrame:
    data = frame.copy()
    data["date"] = pd.to_datetime(data["date"], errors="coerce")
    data["symbol"] = data["symbol"].astype(str).str.strip().str.upper()
    for col in ("open", "high", "low", "close"):
        source = f"adj_{col}" if f"adj_{col}" in data.columns else col
        data[col] = pd.to_numeric(data[source], errors="coerce")
    data = data.dropna(subset=["date", "symbol", "open", "high", "low", "close"])
    data = data[(data[["open", "high", "low", "close"]] > 0).all(axis=1)]
    return data.drop_duplicates(["symbol", "date"]).sort_values(["symbol", "date"])


def make_weekly_bars(daily: pd.DataFrame) -> pd.DataFrame:
    """Vectorize Monday-Friday weekly OHLC aggregation and weekly RSI signals."""
    data = daily.sort_values(["symbol", "date"]).copy()
    data["week"] = data["date"].dt.to_period("W-FRI")
    weekly = (
        data.groupby(["symbol", "week"], sort=False, observed=True)
        .agg(
            first_date=("date", "first"),
            last_date=("date", "last"),
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
        )
        .reset_index()
        .sort_values(["symbol", "week"])
        .reset_index(drop=True)
    )
    grouped = weekly.groupby("symbol", sort=False)
    weekly["rsi14"] = grouped["close"].transform(lambda values: rsi_wilder(values, 14))
    weekly["rsi_sma9"] = weekly.groupby("symbol", sort=False)["rsi14"].transform(
        lambda values: values.rolling(9, min_periods=9).mean()
    )
    previous_rsi = weekly.groupby("symbol", sort=False)["rsi14"].shift(1)
    previous_average = weekly.groupby("symbol", sort=False)["rsi_sma9"].shift(1)
    weekly["entry_signal"] = (
        (weekly["rsi14"] > weekly["rsi_sma9"])
        & (previous_rsi <= previous_average)
        & (weekly["rsi14"] > 60)
    )
    return weekly


def _stop_fill(day: pd.Series, stop: float) -> float | None:
    """Conservative daily OHLC stop fill: gap-through gets the opening price."""
    op, low = float(day.open), float(day.low)
    if op <= stop:
        return op
    if low <= stop:
        return stop
    return None


def run_fixed_target(
    daily: pd.DataFrame,
    weekly: pd.DataFrame,
    eligible: set[tuple[str, str]],
    target_pct: float,
    daily_by_symbol: dict[str, pd.DataFrame] | None = None,
) -> pd.DataFrame:
    rows: list[dict] = []
    target_fraction = target_pct / 100.0
    if daily_by_symbol is None:
        daily_by_symbol = {
            symbol: group.reset_index(drop=True)
            for symbol, group in daily.groupby("symbol", sort=False)
        }
    for symbol, wg in weekly.groupby("symbol", sort=False):
        wg = wg.sort_values("week").reset_index(drop=True)
        dg = daily_by_symbol.get(symbol)
        if dg is None:
            continue
        date_to_daily = {pd.Timestamp(d): i for i, d in enumerate(dg.date)}
        i = 0
        while i < len(wg) - 1:
            signal = wg.iloc[i]
            if not bool(signal.entry_signal):
                i += 1
                continue
            entry_week_idx = i + 1
            entry_week = wg.iloc[entry_week_idx]
            entry_date = pd.Timestamp(entry_week.first_date)
            entry_key = (symbol, entry_date.strftime("%Y-%m-%d"))
            if entry_key not in eligible or entry_date not in date_to_daily:
                i += 1
                continue
            entry_daily_idx = date_to_daily[entry_date]
            entry_price = float(dg.iloc[entry_daily_idx].open)
            if entry_price <= 0:
                i += 1
                continue
            target_price = entry_price * (1.0 + target_fraction)
            exit_idx = None
            exit_price = None
            exit_reason = "OPEN_AT_END"
            # Daily bars from entry week onward; target may be hit intraday.
            for k in range(entry_daily_idx, len(dg)):
                day = dg.iloc[k]
                op, high = float(day.open), float(day.high)
                if op >= target_price:
                    exit_idx, exit_price, exit_reason = k, op, "TARGET_GAP"
                    break
                if high >= target_price:
                    exit_idx, exit_price, exit_reason = k, target_price, "TARGET"
                    break
            if exit_idx is None:
                exit_date = None
                holding_sessions = len(dg) - entry_daily_idx
                status = "open_at_end_of_data"
                ret = None
                # An unclosed position blocks further entries in this symbol.
                next_week_idx = len(wg)
            else:
                exit_date = pd.Timestamp(dg.iloc[exit_idx].date)
                holding_sessions = exit_idx - entry_daily_idx + 1
                status = "closed"
                ret = (exit_price / entry_price - 1.0) * 100.0
                exit_week = dg.iloc[exit_idx].date.to_period("W-FRI")
                # The exit week's completed weekly close may itself form a
                # fresh signal for entry next week, so revisit that week.
                same_week = wg.index[wg.week.eq(exit_week)]
                next_week_idx = int(same_week[0]) if len(same_week) else len(wg)
            rows.append({
                "case": f"FIXED_{int(target_pct)}_PCT",
                "symbol": symbol,
                "signal_week_end": pd.Timestamp(signal.last_date).date().isoformat(),
                "entry_date": entry_date.date().isoformat(),
                "entry_price": entry_price,
                "target_pct": target_pct,
                "target_price": target_price,
                "exit_date": exit_date.date().isoformat() if exit_date is not None else None,
                "exit_price": exit_price,
                "exit_reason": exit_reason,
                "holding_sessions": int(holding_sessions),
                "return_pct": ret,
                "status": status,
            })
            i = next_week_idx
    return pd.DataFrame(rows)


def run_weekly_trail(
    daily: pd.DataFrame,
    weekly: pd.DataFrame,
    eligible: set[tuple[str, str]],
    daily_by_symbol: dict[str, pd.DataFrame] | None = None,
) -> pd.DataFrame:
    rows: list[dict] = []
    if daily_by_symbol is None:
        daily_by_symbol = {
            symbol: group.reset_index(drop=True)
            for symbol, group in daily.groupby("symbol", sort=False)
        }
    for symbol, wg in weekly.groupby("symbol", sort=False):
        wg = wg.sort_values("week").reset_index(drop=True)
        dg = daily_by_symbol.get(symbol)
        if dg is None:
            continue
        date_to_daily = {pd.Timestamp(d): i for i, d in enumerate(dg.date)}
        weekly_lows = dict(zip(wg.week, wg.low))
        i = 1
        while i < len(wg):
            signal = wg.iloc[i - 1]
            entry_week = wg.iloc[i]
            if not bool(signal.entry_signal):
                i += 1
                continue
            entry_date = pd.Timestamp(entry_week.first_date)
            if (symbol, entry_date.strftime("%Y-%m-%d")) not in eligible or entry_date not in date_to_daily:
                i += 1
                continue
            entry_idx = date_to_daily[entry_date]
            entry_price = float(dg.iloc[entry_idx].open)
            initial_stop = float(signal.low)
            if entry_price <= initial_stop:
                # The protective stop was already breached before the next-week
                # entry could occur; record the skipped signal, not a zero-return trade.
                rows.append({
                    "case": "WEEKLY_LOW_TRAIL_AFTER_2_PCT",
                    "symbol": symbol,
                    "signal_week_end": pd.Timestamp(signal.last_date).date().isoformat(),
                    "entry_date": entry_date.date().isoformat(),
                    "entry_price": entry_price,
                    "initial_stop": initial_stop,
                    "trail_activated": False,
                    "trail_activation_date": None,
                    "exit_date": entry_date.date().isoformat(),
                    "exit_price": None,
                    "exit_reason": "STOP_ALREADY_BREACHED_AT_ENTRY",
                    "holding_sessions": 0,
                    "return_pct": None,
                    "status": "skipped_at_entry_stop_breached",
                })
                i += 1
                continue
            stop = initial_stop
            activated = False
            exit_idx = None
            exit_price = None
            exit_reason = "OPEN_AT_END"
            activation_date = None
            # Process from entry day, using only stops known before each day.
            for k in range(entry_idx, len(dg)):
                day = dg.iloc[k]
                week_key = day.date.to_period("W-FRI")
                # At the first session of a new week, raise stop to the
                # preceding completed week's low if +2% was activated earlier.
                if k > entry_idx and day.date.weekday() <= 4:
                    prev_date = pd.Timestamp(dg.iloc[k - 1].date)
                    if prev_date.to_period("W-FRI") != week_key and activated:
                        prev_week = prev_date.to_period("W-FRI")
                        prev_low = float(weekly_lows[prev_week])
                        stop = max(stop, prev_low)
                fill = _stop_fill(day, stop)
                if fill is not None:
                    exit_idx, exit_price = k, fill
                    exit_reason = "TRAILING_WEEKLY_LOW" if activated else "INITIAL_PREVIOUS_WEEK_LOW"
                    break
                if not activated and float(day.high) >= entry_price * 1.02:
                    activated = True
                    activation_date = pd.Timestamp(day.date)
            if exit_idx is None:
                exit_date = None
                holding_sessions = len(dg) - entry_idx
                status = "open_at_end_of_data"
                ret = None
                next_week_idx = len(wg)
            else:
                exit_date = pd.Timestamp(dg.iloc[exit_idx].date)
                holding_sessions = exit_idx - entry_idx + 1
                status = "closed"
                ret = (exit_price / entry_price - 1.0) * 100.0
                exit_week = dg.iloc[exit_idx].date.to_period("W-FRI")
                # Revisit the exit week: its close can generate the next entry.
                same_week = wg.index[wg.week.eq(exit_week)]
                # Here i tracks the entry-week row, so the next entry week
                # is one row after the exit week's close.
                next_week_idx = int(same_week[0]) + 1 if len(same_week) else len(wg)
            rows.append({
                "case": "WEEKLY_LOW_TRAIL_AFTER_2_PCT",
                "symbol": symbol,
                "signal_week_end": pd.Timestamp(signal.last_date).date().isoformat(),
                "entry_date": entry_date.date().isoformat(),
                "entry_price": entry_price,
                "initial_stop": initial_stop,
                "trail_activated": activated,
                "trail_activation_date": activation_date.date().isoformat() if activation_date is not None else None,
                "exit_date": exit_date.date().isoformat() if exit_date is not None else None,
                "exit_price": exit_price,
                "exit_reason": exit_reason,
                "holding_sessions": int(holding_sessions),
                "return_pct": ret,
                "status": status,
            })
            i = next_week_idx
    return pd.DataFrame(rows)


def summarize_case(trades: pd.DataFrame, case_name: str) -> dict:
    skipped = trades[trades.status.eq("skipped_at_entry_stop_breached")] if not trades.empty else trades
    taken_trades = trades[~trades.status.eq("skipped_at_entry_stop_breached")] if not trades.empty else trades
    closed = taken_trades[taken_trades.status.eq("closed")] if not taken_trades.empty else taken_trades
    eligible_trades = taken_trades[taken_trades.eligible_for_summary.astype(bool)] if (
        not taken_trades.empty and "eligible_for_summary" in taken_trades.columns
    ) else taken_trades
    clean = closed[closed.eligible_for_summary.astype(bool)] if (
        not closed.empty and "eligible_for_summary" in closed.columns
    ) else closed
    returns = clean.return_pct.dropna() if not clean.empty else pd.Series(dtype=float)
    wins, losses = returns[returns > 0], returns[returns < 0]
    summary = {
        "case": case_name,
        "total_trades": int(len(taken_trades)),
        "signals_skipped_initial_stop_breached_at_entry": int(len(skipped)),
        "eligible_trades_including_open": int(len(eligible_trades)),
        "closed_trades": int(len(closed)),
        "closed_excluded_corporate_action_review": int(len(closed) - len(clean)),
        "open_at_end": int((taken_trades.status == "open_at_end_of_data").sum()) if not taken_trades.empty else 0,
        "open_at_end_eligible": int((eligible_trades.status == "open_at_end_of_data").sum()) if not eligible_trades.empty else 0,
        "win_rate_pct": round(float((returns > 0).mean() * 100), 2) if len(returns) else None,
        "average_return_pct": round(float(returns.mean()), 4) if len(returns) else None,
        "median_return_pct": round(float(returns.median()), 4) if len(returns) else None,
        "profit_factor": round(float(wins.sum() / abs(losses.sum())), 4) if len(losses) and losses.sum() else None,
        "average_holding_sessions": round(float(clean.holding_sessions.mean()), 2) if len(clean) else None,
        "median_holding_sessions": round(float(clean.holding_sessions.median()), 2) if len(clean) else None,
        "non_compounded_sum_of_trade_returns_pct": round(float(returns.sum()), 4) if len(returns) else None,
    }
    if "target_pct" in trades.columns and not trades.empty:
        summary["target_hits"] = int(eligible_trades.exit_reason.isin(["TARGET", "TARGET_GAP"]).sum()) if not eligible_trades.empty else 0
        summary["target_hit_rate_pct_of_eligible_trades"] = round(
            summary["target_hits"] / len(eligible_trades) * 100, 2
        ) if len(eligible_trades) else None
        summary["target_hit_rate_pct_of_closed_eligible_trades"] = round(
            summary["target_hits"] / len(clean) * 100, 2
        ) if len(clean) else None
    if "trail_activated" in trades.columns and not trades.empty:
        summary["trail_activations"] = int(eligible_trades.trail_activated.fillna(False).astype(bool).sum()) if not eligible_trades.empty else 0
        summary["initial_stop_exits"] = int((clean.exit_reason == "INITIAL_PREVIOUS_WEEK_LOW").sum()) if not clean.empty else 0
        summary["trailing_stop_exits"] = int((clean.exit_reason == "TRAILING_WEEKLY_LOW").sum()) if not clean.empty else 0
    if not clean.empty:
        annual = clean.assign(entry_year=pd.to_datetime(clean.entry_date).dt.year).groupby("entry_year").return_pct
        summary["by_entry_year"] = {
            str(year): {
                "trades": int(vals.count()),
                "win_rate_pct": round(float((vals > 0).mean() * 100), 2),
                "average_return_pct": round(float(vals.mean()), 4),
                "sum_trade_returns_pct_non_compounded": round(float(vals.sum()), 4),
            }
            for year, vals in annual
        }
    else:
        summary["by_entry_year"] = {}
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--underlying", required=True)
    parser.add_argument("--options", required=True)
    parser.add_argument("--out", default="weekly-rsi-four-cases")
    parser.add_argument("--actions")
    args = parser.parse_args()

    eligible = load_fno_eligibility(args.options)
    raw = pd.read_csv(args.underlying, parse_dates=["date"])
    if args.actions:
        actions = pd.read_csv(args.actions)
        actions["ex_date"] = pd.to_datetime(actions["ex_date"], errors="coerce")
    else:
        actions = fetch_actions(
            pd.to_datetime(raw.date).min().date(),
            pd.to_datetime(raw.date).max().date(),
            symbols=sorted({s for s, _ in eligible}),
        )
    adjusted, audit = apply_price_adjustments(raw, actions)
    daily = prepare_daily(adjusted)
    weekly = make_weekly_bars(daily)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    all_cases: list[dict] = []
    daily_by_symbol = {
        symbol: group.reset_index(drop=True)
        for symbol, group in daily.groupby("symbol", sort=False)
    }
    scenarios = [
        ("fixed_5pct", run_fixed_target(daily, weekly, eligible, 5.0, daily_by_symbol)),
        ("fixed_10pct", run_fixed_target(daily, weekly, eligible, 10.0, daily_by_symbol)),
        ("fixed_20pct", run_fixed_target(daily, weekly, eligible, 20.0, daily_by_symbol)),
        ("weekly_low_trail_after_2pct", run_weekly_trail(daily, weekly, eligible, daily_by_symbol)),
    ]
    data_end = daily.date.max()
    for name, trades in scenarios:
        if trades.empty:
            trades = pd.DataFrame(columns=["status", "return_pct", "holding_sessions", "entry_date", "exit_date"])
        trades = flag_trades_crossing_unresolved_actions(trades, audit, pd.Timestamp(data_end))
        trades.to_csv(out / f"{name}_trades.csv", index=False)
        all_cases.append(summarize_case(trades, name))

    audit.to_csv(out / "corporate_actions_audit.csv", index=False)
    result = {
        "strategy": "Weekly RSI(14) crosses above its 9-week simple moving average from below, with RSI strictly >60; enter next week's first available session open.",
        "weekly_construction": "NSE sessions grouped by W-FRI; weekly open=first session open, high=max high, low=min low, close=last session close.",
        "cases": [
            {"name": "fixed_5pct", "exit": "Exit at +5% target only; no stop-loss or RSI fallback."},
            {"name": "fixed_10pct", "exit": "Exit at +10% target only; no stop-loss or RSI fallback."},
            {"name": "fixed_20pct", "exit": "Exit at +20% target only; no stop-loss or RSI fallback."},
            {"name": "weekly_low_trail_after_2pct", "exit": "Initial stop is the prior completed signal week's low. After +2% is first reached, raise the stop at each new week to the previous completed week's low; never lower it. No fixed profit target."},
        ],
        "execution_assumptions": {
            "target_fill": "If daily open is at/above target, fill at open; otherwise if daily high touches target, fill at target.",
            "stop_fill": "If daily open is below stop, fill at open; otherwise if daily low touches stop, fill at stop.",
            "same_day_target_and_stop_ambiguity": "In the trailing case, an already-active stop is checked before the +2% activation threshold on each daily bar; daily OHLC cannot reveal intraday ordering.",
            "trailing_update": "Weekly low becomes an active stop only from the next week's first session, avoiding use of an unfinished week's low.",
            "reentry": "A symbol may re-enter only on a new weekly signal after its previous trade has exited.",
        },
        "data": {
            "source": "Archived NSE historical underlying and stock-options data",
            "universe": "Date-aware stocks with at least one listed stock-option record on entry date.",
            "corporate_actions": "Split/bonus/consolidation adjusted OHLC; trades spanning unresolved rights/merger/demerger/other events excluded from headline statistics.",
            "dividends_adjusted": False,
            "costs": "Gross returns; brokerage, taxes, slippage and dividends excluded.",
            "return_basis": "Unweighted trade-level returns; sum is non-compounded and not portfolio return.",
            "data_start": str(daily.date.min().date()),
            "data_end": str(daily.date.max().date()),
            "underlying_rows": int(len(daily)),
            "weekly_bars": int(len(weekly)),
        },
        "results": all_cases,
    }
    (out / "weekly_rsi_four_case_summary.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
