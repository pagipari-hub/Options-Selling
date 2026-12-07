#!/usr/bin/env python3
"""Weekly RSI reversal study on archived NSE OHLC data.

All signals use completed W-FRI weekly bars. Entries are at the first available
daily open of the following week. This is an underlying-stock diagnostic, not
an options P&L backtest.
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


HORIZONS = (1, 2, 4, 8, 12)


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


def make_weekly(daily: pd.DataFrame) -> pd.DataFrame:
    d = daily.sort_values(["symbol", "date"]).copy()
    d["week"] = d["date"].dt.to_period("W-FRI")
    w = (
        d.groupby(["symbol", "week"], sort=False, observed=True)
        .agg(first_date=("date", "first"), last_date=("date", "last"),
             open=("open", "first"), high=("high", "max"),
             low=("low", "min"), close=("close", "last"))
        .reset_index()
        .sort_values(["symbol", "week"])
        .reset_index(drop=True)
    )
    w["rsi14"] = w.groupby("symbol", sort=False)["close"].transform(
        lambda x: rsi_wilder(x, 14)
    )
    w["rsi_sma9"] = w.groupby("symbol", sort=False)["rsi14"].transform(
        lambda x: x.rolling(9, min_periods=9).mean()
    )
    prev_rsi = w.groupby("symbol", sort=False)["rsi14"].shift(1)
    prev_avg = w.groupby("symbol", sort=False)["rsi_sma9"].shift(1)
    w["cross_above_avg"] = (w.rsi14 > w.rsi_sma9) & (prev_rsi <= prev_avg)
    w["cross_below_avg"] = (w.rsi14 < w.rsi_sma9) & (prev_rsi >= prev_avg)
    w["cross_above_40"] = (w.rsi14 > 40) & (prev_rsi <= 40)
    return w


def build_events(weekly: pd.DataFrame, eligible: set[tuple[str, str]]) -> pd.DataFrame:
    rows = []
    for symbol, raw in weekly.groupby("symbol", sort=False):
        g = raw.reset_index(drop=True)
        # Early reversal: RSI is still below 40 on the completed week it crosses
        # above its own 9-week average. Entry is next week's first session open.
        pending = None
        for i in range(1, len(g) - 1):
            r = g.iloc[i]
            next_week = g.iloc[i + 1]
            if bool(r.cross_above_avg) and float(r.rsi14) < 40:
                entry_date = pd.Timestamp(next_week.first_date)
                if (symbol, entry_date.strftime("%Y-%m-%d")) in eligible:
                    rows.append({
                        "case": "early_recovery_below_40",
                        "direction": "long",
                        "symbol": symbol,
                        "signal_week_end": pd.Timestamp(r.last_date).date().isoformat(),
                        "signal_rsi": float(r.rsi14),
                        "signal_rsi_sma9": float(r.rsi_sma9),
                        "entry_week_index": i + 1,
                        "entry_date": entry_date,
                    })
                # Keep only one active early-reversal event until RSI confirms >40.
                pending = i
            # Confirmed reversal: after an early below-40 recovery signal, wait
            # for a later completed weekly RSI cross above 40; enter next week.
            if pending is not None and i > pending and bool(r.cross_above_40):
                entry_date = pd.Timestamp(next_week.first_date)
                if (symbol, entry_date.strftime("%Y-%m-%d")) in eligible:
                    rows.append({
                        "case": "confirmed_recovery_cross_above_40",
                        "direction": "long",
                        "symbol": symbol,
                        "signal_week_end": pd.Timestamp(r.last_date).date().isoformat(),
                        "signal_rsi": float(r.rsi14),
                        "signal_rsi_sma9": float(r.rsi_sma9),
                        "entry_week_index": i + 1,
                        "entry_date": entry_date,
                    })
                pending = None
            # Bearish continuation is a distinct short diagnostic, not a reversal.
            if bool(r.cross_below_avg) and float(r.rsi14) < 40:
                entry_date = pd.Timestamp(next_week.first_date)
                if (symbol, entry_date.strftime("%Y-%m-%d")) in eligible:
                    rows.append({
                        "case": "bearish_momentum_below_40",
                        "direction": "short",
                        "symbol": symbol,
                        "signal_week_end": pd.Timestamp(r.last_date).date().isoformat(),
                        "signal_rsi": float(r.rsi14),
                        "signal_rsi_sma9": float(r.rsi_sma9),
                        "entry_week_index": i + 1,
                        "entry_date": entry_date,
                    })
    return pd.DataFrame(rows)


def evaluate(events: pd.DataFrame, weekly: pd.DataFrame) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()
    grouped = {s: g.reset_index(drop=True) for s, g in weekly.groupby("symbol", sort=False)}
    out = []
    for e in events.itertuples(index=False):
        g = grouped[e.symbol]
        ix = int(e.entry_week_index)
        if ix >= len(g):
            continue
        entry = float(g.iloc[ix].open)
        if entry <= 0:
            continue
        row = {
            "case": e.case, "direction": e.direction, "symbol": e.symbol,
            "signal_week_end": e.signal_week_end, "signal_rsi": e.signal_rsi,
            "signal_rsi_sma9": e.signal_rsi_sma9,
            "entry_date": pd.Timestamp(e.entry_date).date().isoformat(),
            "entry_price": entry,
        }
        for h in HORIZONS:
            end_ix = ix + h - 1
            if end_ix >= len(g):
                row[f"return_{h}w_pct"] = None
                continue
            exit_close = float(g.iloc[end_ix].close)
            raw_ret = (exit_close / entry - 1.0) * 100.0
            row[f"underlying_return_{h}w_pct"] = raw_ret
            row[f"directional_return_{h}w_pct"] = raw_ret if e.direction == "long" else -raw_ret
        out.append(row)
    return pd.DataFrame(out)


def summarize(trades: pd.DataFrame) -> dict:
    result = {"horizons": list(HORIZONS), "cases": {}}
    for case in ("early_recovery_below_40", "confirmed_recovery_cross_above_40",
                 "bearish_momentum_below_40"):
        g = trades[trades.case.eq(case)] if not trades.empty else pd.DataFrame()
        horizons = {}
        for h in HORIZONS:
            col = f"directional_return_{h}w_pct"
            vals = pd.to_numeric(g[col], errors="coerce").dropna() if col in g else pd.Series(dtype=float)
            wins, losses = vals[vals > 0], vals[vals < 0]
            horizons[f"{h}w"] = {
                "observations": int(len(vals)),
                "win_rate_pct": round(float((vals > 0).mean() * 100), 2) if len(vals) else None,
                "average_directional_return_pct": round(float(vals.mean()), 4) if len(vals) else None,
                "median_directional_return_pct": round(float(vals.median()), 4) if len(vals) else None,
                "profit_factor": round(float(wins.sum() / abs(losses.sum())), 4)
                    if len(losses) and losses.sum() else None,
                "positive_5pct_rate_pct": round(float((vals >= 5).mean() * 100), 2) if len(vals) else None,
                "negative_5pct_rate_pct": round(float((vals <= -5).mean() * 100), 2) if len(vals) else None,
            }
        result["cases"][case] = {
            "signals": int(len(g)),
            "horizons": horizons,
        }
    if not trades.empty:
        result["by_entry_year"] = {}
        for (case, year), g in trades.assign(
            entry_year=pd.to_datetime(trades.entry_date).dt.year
        ).groupby(["case", "entry_year"]):
            vals = pd.to_numeric(g["directional_return_4w_pct"], errors="coerce").dropna()
            result["by_entry_year"].setdefault(case, {})[str(year)] = {
                "observations_4w": int(len(vals)),
                "win_rate_4w_pct": round(float((vals > 0).mean() * 100), 2) if len(vals) else None,
                "average_4w_pct": round(float(vals.mean()), 4) if len(vals) else None,
            }
    return result


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--underlying", required=True)
    p.add_argument("--options", required=True)
    p.add_argument("--out", default="weekly-rsi-reversal-results")
    p.add_argument("--actions")
    args = p.parse_args()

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
    weekly = make_weekly(daily)
    events = build_events(weekly, eligible)
    trades = evaluate(events, weekly)
    trades = flag_trades_crossing_unresolved_actions(trades, audit, pd.Timestamp(daily.date.max()))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    trades.to_csv(out / "weekly_rsi_reversal_trades.csv", index=False)
    audit.to_csv(out / "corporate_actions_audit.csv", index=False)
    summary = summarize(trades)
    summary["methodology"] = {
        "rsi": "Wilder RSI(14) on completed W-FRI weekly closes; 9-week simple moving average of weekly RSI.",
        "early_reversal": "Weekly RSI below 40 crosses above its 9-week RSI average; enter at next week's first available daily open.",
        "confirmed_reversal": "After an early below-40 crossover, wait for a later completed weekly RSI cross from <=40 to >40; enter at the following week's first available daily open.",
        "bearish_control": "Weekly RSI crosses below its 9-week RSI average while RSI is below 40; enter next week and score returns short-directionally.",
        "horizons": "1, 2, 4, 8, 12 completed weekly bars, measured from entry-week open to the close of the horizon week.",
        "universe": "Date-aware symbols with at least one listed stock-option record on the entry date.",
        "costs": "Underlying diagnostic returns are gross; no brokerage, taxes, slippage or dividends.",
        "corporate_actions": "Split/bonus adjustments applied; trades spanning unresolved rights/merger/demerger/other actions excluded from headline summaries.",
        "limitations": "OHLC weekly close returns do not model executable options prices, portfolio overlap, or survivorship outside the archived F&O universe.",
        "data_start": str(daily.date.min().date()),
        "data_end": str(daily.date.max().date()),
        "underlying_rows": int(len(daily)),
        "weekly_bars": int(len(weekly)),
        "event_rows": int(len(trades)),
        "excluded_corporate_action_review": int((~trades.eligible_for_summary.astype(bool)).sum())
            if not trades.empty and "eligible_for_summary" in trades else 0,
    }
    # Headline summaries exclude unresolved corporate-action review trades.
    clean = trades[trades.eligible_for_summary.astype(bool)] if (
        not trades.empty and "eligible_for_summary" in trades
    ) else trades
    summary["results"] = summarize(clean)
    (out / "weekly_rsi_reversal_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
