#!/usr/bin/env python3
"""Backtest an RSI(14) / RSI-SMA(9) stock swing strategy on historical NSE data."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

try:
    from .nse_corporate_actions import apply_price_adjustments, fetch_actions
except ImportError:  # direct script execution from the backtest directory
    from nse_corporate_actions import apply_price_adjustments, fetch_actions


def rsi_wilder(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    rsi = 100 - 100 / (1 + rs)
    rsi = rsi.mask((avg_loss == 0) & (avg_gain > 0), 100)
    rsi = rsi.mask((avg_gain == 0) & (avg_loss > 0), 0)
    rsi = rsi.mask((avg_gain == 0) & (avg_loss == 0), 50)
    return rsi


def signal_columns(rsi: pd.Series) -> pd.DataFrame:
    average = rsi.rolling(9, min_periods=9).mean()
    entry = (rsi > average) & (rsi.shift(1) <= average.shift(1))
    # "Drops below 65" means a genuine downward cross, not simply being below 65.
    exit_ = (rsi < 65) & (rsi.shift(1) >= 65)
    return pd.DataFrame({"rsi_sma9": average, "entry_signal": entry,
                         "exit_signal": exit_})


def add_signals(frame: pd.DataFrame) -> pd.DataFrame:
    g = frame.sort_values("date").copy()
    g["rsi14"] = rsi_wilder(g["close"].astype(float), 14)
    signals = signal_columns(g["rsi14"])
    g[signals.columns] = signals
    return g.reset_index(drop=True)


def load_fno_eligibility(options_path: str, chunksize: int = 500_000) -> set[tuple[str, str]]:
    """Collect symbol/date pairs with listed stock options, without loading option prices."""
    eligible: set[tuple[str, str]] = set()
    for chunk in pd.read_csv(options_path, usecols=["date", "symbol"], chunksize=chunksize,
                             dtype={"date": "string", "symbol": "string"}):
        chunk = chunk.dropna(subset=["date", "symbol"]).drop_duplicates()
        dates = pd.to_datetime(chunk["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        symbols = chunk["symbol"].str.strip().str.upper()
        eligible.update(zip(symbols[dates.notna()], dates[dates.notna()]))
    return eligible


def run_backtest_from_frame(underlying: pd.DataFrame, eligible: set[tuple[str, str]]) -> pd.DataFrame:
    underlying = underlying.copy()
    required = {"date", "symbol", "open", "high", "low", "close"}
    missing = required.difference(underlying.columns)
    if missing:
        raise ValueError(f"Underlying CSV missing columns: {sorted(missing)}")
    underlying["symbol"] = underlying["symbol"].astype(str).str.strip().str.upper()
    for col in ("open", "high", "low", "close"):
        underlying[col] = pd.to_numeric(underlying[col], errors="coerce")
    underlying = underlying.dropna(subset=["date", "symbol", "open", "close"])
    if "adj_close" in underlying.columns:
        underlying["close"] = pd.to_numeric(underlying["adj_close"], errors="coerce")
    if "adj_open" in underlying.columns:
        underlying["open"] = pd.to_numeric(underlying["adj_open"], errors="coerce")
    underlying = underlying.drop_duplicates(["symbol", "date"]).sort_values(["symbol", "date"])

    trades: list[dict] = []
    for symbol, raw in underlying.groupby("symbol", sort=False):
        g = add_signals(raw)
        i = 0
        while i < len(g) - 1:
            signal = g.iloc[i]
            entry = g.iloc[i + 1]
            entry_date = entry.date.strftime("%Y-%m-%d")
            if not bool(signal.entry_signal) or (symbol, entry_date) not in eligible:
                i += 1
                continue
            entry_price = float(entry.open)
            if entry_price <= 0:
                i += 1
                continue

            exit_found = False
            for k in range(i + 1, len(g) - 1):
                if not bool(g.iloc[k].exit_signal):
                    continue
                exit_row = g.iloc[k + 1]
                exit_price = float(exit_row.open)
                if exit_price <= 0:
                    continue
                ret = (exit_price / entry_price - 1) * 100
                trades.append({
                    "symbol": symbol,
                    "signal_date": signal.date.date().isoformat(),
                    "entry_date": entry.date.date().isoformat(),
                    "entry_price": entry_price,
                    "entry_rsi": float(signal.rsi14),
                    "entry_rsi_sma9": float(signal.rsi_sma9),
                    "exit_signal_date": g.iloc[k].date.date().isoformat(),
                    "exit_date": exit_row.date.date().isoformat(),
                    "exit_price": exit_price,
                    "exit_rsi": float(g.iloc[k].rsi14),
                    "holding_sessions": int(k + 1 - (i + 1)),
                    "return_pct": ret,
                    "status": "closed",
                })
                i = k + 1
                exit_found = True
                break
            if not exit_found:
                trades.append({
                    "symbol": symbol,
                    "signal_date": signal.date.date().isoformat(),
                    "entry_date": entry.date.date().isoformat(),
                    "entry_price": entry_price,
                    "entry_rsi": float(signal.rsi14),
                    "entry_rsi_sma9": float(signal.rsi_sma9),
                    "exit_signal_date": None,
                    "exit_date": None,
                    "exit_price": None,
                    "exit_rsi": None,
                    "holding_sessions": int(len(g) - 1 - (i + 1)),
                    "return_pct": None,
                    "status": "open_at_end_of_data",
                })
                break
    return pd.DataFrame(trades)


def summarize(trades: pd.DataFrame) -> dict:
    closed = trades[trades["status"] == "closed"] if not trades.empty else trades
    returns = closed["return_pct"].dropna() if not closed.empty else pd.Series(dtype=float)
    wins = returns[returns > 0]
    losses = returns[returns < 0]
    result = {
        "strategy": "Long NSE F&O stocks: RSI14 crosses above SMA9(RSI14); exit on RSI14 cross-down below 65",
        "execution": "Signal confirmed at close; entry/exit at next trading session open",
        "universe": "Date-aware symbols with at least one listed stock-option record on entry date",
        "costs": "Gross stock returns; brokerage, taxes, slippage and dividends excluded",
        "trades_total": int(len(trades)),
        "closed_trades": int(len(closed)),
        "open_at_end_of_data": int((trades["status"] == "open_at_end_of_data").sum()) if not trades.empty else 0,
    }
    if len(returns):
        result.update({
            "win_rate_pct": round(float((returns > 0).mean() * 100), 2),
            "average_return_pct": round(float(returns.mean()), 4),
            "median_return_pct": round(float(returns.median()), 4),
            "total_trade_return_pct_non_compounded": round(float(returns.sum()), 4),
            "profit_factor": round(float(wins.sum() / abs(losses.sum())), 4) if len(losses) and losses.sum() else None,
            "average_holding_sessions": round(float(closed["holding_sessions"].mean()), 2),
        })
        annual = closed.assign(entry_year=pd.to_datetime(closed.entry_date).dt.year).groupby("entry_year").return_pct
        result["by_entry_year"] = {
            str(year): {
                "trades": int(values.count()),
                "win_rate_pct": round(float((values > 0).mean() * 100), 2),
                "average_return_pct": round(float(values.mean()), 4),
                "total_return_pct_non_compounded": round(float(values.sum()), 4),
            }
            for year, values in annual
        }
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--underlying", required=True)
    parser.add_argument("--options", required=True)
    parser.add_argument("--out", default="stock-rsi-results")
    parser.add_argument("--options-chunk-size", type=int, default=500_000)
    parser.add_argument("--actions", help="NSE corporate-actions CSV; if omitted, fetch from NSE")
    parser.add_argument("--no-fetch-actions", action="store_true",
                        help="Require --actions and do not call the NSE endpoint")
    args = parser.parse_args()
    if args.options_chunk_size < 1:
        parser.error("--options-chunk-size must be positive")
    eligible = load_fno_eligibility(args.options, args.options_chunk_size)
    print(f"Loaded {len(eligible):,} date-specific F&O symbol memberships", flush=True)
    underlying = pd.read_csv(args.underlying, parse_dates=["date"])
    if args.actions:
        actions = pd.read_csv(args.actions)
        actions["ex_date"] = pd.to_datetime(actions["ex_date"], errors="coerce")
    elif args.no_fetch_actions:
        parser.error("--no-fetch-actions requires --actions")
    else:
        start = pd.to_datetime(underlying["date"]).min().date()
        end = pd.to_datetime(underlying["date"]).max().date()
        print(f"Fetching NSE corporate actions from {start} to {end}", flush=True)
        actions = fetch_actions(start, end, symbols=underlying['symbol'].dropna().astype(str).str.upper().unique().tolist())
    underlying, action_audit = apply_price_adjustments(underlying, actions)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    action_audit.to_csv(out / "corporate_actions_audit.csv", index=False)
    review = action_audit[action_audit["parse_status"].eq("action wording requires manual review")]
    review.to_csv(out / "corporate_actions_manual_review.csv", index=False)
    underlying.to_csv(out / "underlying_adjusted.csv", index=False)
    print(f"Corporate actions fetched: {len(action_audit):,}; manual review: {len(review):,}", flush=True)
    trades = run_backtest_from_frame(underlying, eligible)
    trades.to_csv(out / "trades.csv", index=False)
    summary = summarize(trades)
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
