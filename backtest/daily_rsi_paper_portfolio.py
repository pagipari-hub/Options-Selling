#!/usr/bin/env python3
"""Capitalise daily-RSI stock trades into independent ₹10 lakh paper sleeves.

This is deliberately stock-only. It does not model options, margin, charges,
dividends, or corporate-action cash flows. Those must be added by the covered-
call simulator only after historical contract metadata and quotes are verified.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import pandas as pd


def capitalise_trades(trades: pd.DataFrame, sleeve_capital: float = 1_000_000.0) -> pd.DataFrame:
    """Size each sequential per-symbol trade with whole shares and a cash sleeve."""
    if sleeve_capital <= 0:
        raise ValueError("sleeve_capital must be positive")
    required = {"symbol", "entry_price", "status"}
    missing = required.difference(trades.columns)
    if missing:
        raise ValueError(f"Trades missing columns: {sorted(missing)}")

    result = trades.copy()
    result["entry_price"] = pd.to_numeric(result["entry_price"], errors="coerce")
    if result["entry_price"].isna().any() or (result["entry_price"] <= 0).any():
        raise ValueError("Every trade must have a positive, valid entry_price")

    result["shares"] = result["entry_price"].map(lambda price: math.floor(sleeve_capital / price))
    result["capital_deployed"] = result["shares"] * result["entry_price"]
    result["entry_cash_remaining"] = sleeve_capital - result["capital_deployed"]
    result["gross_pnl"] = pd.NA
    result["gross_return_on_sleeve_pct"] = pd.NA

    closed = result["status"].eq("closed")
    if closed.any():
        if "exit_price" not in result:
            raise ValueError("Closed trades require exit_price")
        exits = pd.to_numeric(result.loc[closed, "exit_price"], errors="coerce")
        if exits.isna().any() or (exits <= 0).any():
            raise ValueError("Closed trades require a positive, valid exit_price")
        pnl = (exits - result.loc[closed, "entry_price"]) * result.loc[closed, "shares"]
        result.loc[closed, "gross_pnl"] = pnl
        result.loc[closed, "gross_return_on_sleeve_pct"] = pnl / sleeve_capital * 100

    result["sleeve_capital"] = sleeve_capital
    result["model_scope"] = "stock_only_gross_no_options_no_costs"
    return result


def summarise(portfolio: pd.DataFrame, sleeve_capital: float) -> dict:
    closed = portfolio[portfolio["status"].eq("closed")]
    pnl = pd.to_numeric(closed["gross_pnl"], errors="coerce").dropna()
    return {
        "sleeve_capital_per_symbol_inr": sleeve_capital,
        "symbols": int(portfolio["symbol"].nunique()) if not portfolio.empty else 0,
        "trade_rows": int(len(portfolio)),
        "closed_trades": int(len(closed)),
        "open_at_end": int(len(portfolio) - len(closed)),
        "gross_realised_pnl_inr_sum_of_sequential_trades": round(float(pnl.sum()), 2),
        "note": "Per-symbol sleeve is reused only after that symbol's prior trade closes; cross-symbol sleeves are independent. This is not a single ₹10 lakh total portfolio.",
        "excluded": ["option premiums", "brokerage and statutory charges", "slippage", "dividends", "corporate-action cash flows"],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trades", required=True, help="CSV produced by stock_rsi_backtest.py")
    parser.add_argument("--out", default="daily-rsi-paper-portfolio")
    parser.add_argument("--sleeve-capital", type=float, default=1_000_000)
    args = parser.parse_args()
    trades = pd.read_csv(args.trades)
    portfolio = capitalise_trades(trades, args.sleeve_capital)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    portfolio.to_csv(out / "stock_paper_ledger.csv", index=False)
    (out / "summary.json").write_text(
        json.dumps(summarise(portfolio, args.sleeve_capital), indent=2), encoding="utf-8"
    )
    print(json.dumps(summarise(portfolio, args.sleeve_capital), indent=2))


if __name__ == "__main__":
    main()
