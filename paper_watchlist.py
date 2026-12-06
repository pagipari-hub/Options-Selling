#!/usr/bin/env python3
"""Build a weekly paper-trading watchlist from point-in-time NSE inputs.

Selection: current F&O membership + (bank exemption OR strictly zero
total borrowings) + a fresh weekly RSI(14)/RSI-SMA(9) bullish cross with RSI > 60.
Banks are included regardless of borrowings; NBFCs remain non-banks.
Ranks qualifying stocks by RSI strength and returns at most 10. It never
pads the list: fewer than 7 valid signals means fewer than 7 selections.
No orders are placed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from backtest.stock_rsi_backtest import rsi_wilder

REQUIRED_OHLC = {"date", "symbol", "open", "high", "low", "close"}
REQUIRED_FNO = {"symbol", "snapshot_date"}
REQUIRED_FUNDAMENTALS = {"symbol", "available_date", "total_borrowings", "company_type"}
BANK_TYPES = {"BANK", "BANKS"}


def _read_csv(path: str, required: set[str]) -> pd.DataFrame:
    frame = pd.read_csv(path)
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{path} missing required columns: {sorted(missing)}")
    return frame


def _normalise_symbols(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    out["symbol"] = out["symbol"].astype(str).str.strip().str.upper()
    return out[out["symbol"].ne("") & out["symbol"].ne("NAN")]


def build_watchlist(
    ohlc: pd.DataFrame,
    fno: pd.DataFrame,
    fundamentals: pd.DataFrame,
    as_of: str,
    limit: int = 10,
    min_batch: int = 7,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Return (selected watchlist, full signal/filter audit)."""
    if not 1 <= min_batch <= limit <= 10:
        raise ValueError("Require 1 <= min_batch <= limit <= 10")

    as_of_date = pd.Timestamp(as_of).normalize()
    prices = _normalise_symbols(ohlc)
    for col in ("date", "open", "high", "low", "close"):
        prices[col] = pd.to_datetime(prices[col], errors="coerce") if col == "date" else pd.to_numeric(prices[col], errors="coerce")
    prices = prices.dropna(subset=["date", "open", "high", "low", "close"])
    prices = prices[(prices.date <= as_of_date) & (prices[["open", "high", "low", "close"]] > 0).all(axis=1)]
    prices = prices.drop_duplicates(["symbol", "date"]).sort_values(["symbol", "date"])
    if prices.empty:
        raise ValueError("No valid OHLC rows on or before --as-of")
    latest_market_date = prices.date.max().normalize()
    if latest_market_date < as_of_date:
        raise ValueError(f"OHLC data is stale: latest session {latest_market_date.date()} for as-of {as_of_date.date()}")

    fno_rows = _normalise_symbols(fno)
    fno_rows["snapshot_date"] = pd.to_datetime(fno_rows["snapshot_date"], errors="coerce")
    fno_rows = fno_rows.dropna(subset=["snapshot_date"])
    fno_rows = fno_rows[fno_rows.snapshot_date <= as_of_date]
    if fno_rows.empty:
        raise ValueError("No point-in-time F&O universe snapshot on or before --as-of")
    latest_fno_date = fno_rows.snapshot_date.max()
    if (as_of_date - latest_fno_date.normalize()).days > 7:
        raise ValueError(f"F&O snapshot is stale: {latest_fno_date.date()} for {as_of_date.date()}")
    fno_symbols = set(fno_rows.loc[fno_rows.snapshot_date.eq(latest_fno_date), "symbol"])

    fin = _normalise_symbols(fundamentals)
    fin["available_date"] = pd.to_datetime(fin["available_date"], errors="coerce")
    fin["total_borrowings"] = pd.to_numeric(fin["total_borrowings"], errors="coerce")
    fin["company_type"] = fin["company_type"].astype(str).str.strip().str.upper()
    fin = fin.dropna(subset=["available_date"])
    fin = fin[fin.available_date <= as_of_date].sort_values("available_date")
    fin = fin.drop_duplicates("symbol", keep="last")
    debt_map = fin.set_index("symbol")["total_borrowings"].to_dict()
    type_map = fin.set_index("symbol")["company_type"].to_dict()
    available_map = fin.set_index("symbol")["available_date"].to_dict()
    universe_rows = []
    for symbol in sorted(fno_symbols):
        borrowings = debt_map.get(symbol)
        company_type = type_map.get(symbol, "UNKNOWN")
        is_bank = company_type in BANK_TYPES
        is_debt_free = pd.notna(borrowings) and borrowings == 0
        universe_rows.append({
            "symbol": symbol,
            "fno_snapshot_date": latest_fno_date.date().isoformat(),
            "fundamentals_available_date": (
                pd.Timestamp(available_map[symbol]).date().isoformat()
                if symbol in available_map else None
            ),
            "company_type": company_type,
            "total_borrowings": borrowings,
            "is_bank": is_bank,
            "debt_free": bool(is_debt_free),
            "debt_filter_status": (
                "bank_exempt" if is_bank
                else "unknown_company_type" if company_type not in {"NON_BANK"}
                else "eligible_zero_borrowings" if is_debt_free
                else "missing_fundamentals" if symbol not in debt_map or pd.isna(borrowings)
                else "has_borrowings"
            ),
            "universe_status": (
                "eligible_bank_exempt" if is_bank
                else "unknown_company_type" if company_type not in {"NON_BANK"}
                else "eligible" if is_debt_free
                else "missing_fundamentals" if symbol not in debt_map or pd.isna(borrowings)
                else "has_borrowings"
            ),
        })
    eligible_universe = pd.DataFrame(universe_rows)

    weekly_parts = []
    for symbol, group in prices.groupby("symbol", sort=True):
        group = group.sort_values("date").copy()
        group["week"] = group.date.dt.to_period("W-FRI")
        weekly = group.groupby("week", sort=True).agg(
            first_date=("date", "first"),
            last_date=("date", "last"),
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
        ).reset_index()
        weekly["rsi14"] = rsi_wilder(weekly.close.astype(float), 14)
        weekly["rsi_sma9"] = weekly.rsi14.rolling(9, min_periods=9).mean()
        weekly["previous_rsi"] = weekly.rsi14.shift(1)
        weekly["previous_rsi_sma9"] = weekly.rsi_sma9.shift(1)
        completed = weekly[weekly.last_date <= as_of_date].copy()
        if completed.empty:
            continue
        last = completed.iloc[-1]
        # A signal is valid only when this symbol has a bar on the market-wide
        # as-of session. Never calculate from a partial/stale current week.
        if pd.Timestamp(last.last_date).normalize() != as_of_date:
            continue
        if len(completed) < 2:
            continue
        previous_week = completed.iloc[-2]
        if int(last.week.ordinal) - int(previous_week.week.ordinal) != 1:
            continue
        crossed = (
            pd.notna(last.rsi14) and pd.notna(last.rsi_sma9)
            and pd.notna(last.previous_rsi) and pd.notna(last.previous_rsi_sma9)
            and last.previous_rsi <= last.previous_rsi_sma9
            and last.rsi14 > last.rsi_sma9
        )
        if crossed:
            rsi_threshold_pass = bool(last.rsi14 > 60)
            weekly_parts.append({
                "symbol": symbol,
                "signal_week_start": pd.Timestamp(last.first_date).date().isoformat(),
                "signal_week_end": pd.Timestamp(last.last_date).date().isoformat(),
                "weekly_rsi14": round(float(last.rsi14), 4),
                "weekly_rsi_sma9": round(float(last.rsi_sma9), 4),
                "rsi_above_60": rsi_threshold_pass,
                "rsi_rule_status": "pass" if rsi_threshold_pass else "reject_rsi_not_above_60",
                "signal_week_low": float(last.low),
                "stop_week_start": pd.Timestamp(previous_week.first_date).date().isoformat(),
                "stop_week_end": pd.Timestamp(previous_week.last_date).date().isoformat(),
                "stop_week_low": float(previous_week.low),
                "fno_eligible": symbol in fno_symbols,
                "company_type": type_map.get(symbol, "UNKNOWN"),
                "is_bank": type_map.get(symbol, "UNKNOWN") in BANK_TYPES,
                "total_borrowings": debt_map.get(symbol),
                "debt_free": pd.notna(debt_map.get(symbol)) and debt_map.get(symbol) == 0,
            })

    columns = [
        "symbol", "signal_week_start", "signal_week_end", "weekly_rsi14",
        "weekly_rsi_sma9", "rsi_above_60", "rsi_rule_status", "signal_week_low", "stop_week_start",
        "stop_week_end", "stop_week_low", "fno_eligible",
        "company_type", "is_bank", "total_borrowings", "debt_free", "selection_status", "rejection_reason", "qualification_reason",
    ]
    audit = pd.DataFrame(weekly_parts)
    if audit.empty:
        audit = pd.DataFrame(columns=columns)
        return audit.copy(), audit, eligible_universe

    audit["selection_status"] = "excluded"
    audit["rejection_reason"] = ""
    audit.loc[~audit.rsi_above_60, "selection_status"] = "rejected_rsi_threshold"
    audit.loc[~audit.rsi_above_60, "rejection_reason"] = "Weekly RSI(14) crossed above 9-week SMA but was not strictly greater than 60"
    audit.loc[audit.rsi_above_60 & ~audit.fno_eligible, "selection_status"] = "not_current_fno"
    audit.loc[audit.rsi_above_60 & ~audit.fno_eligible, "rejection_reason"] = "Not in the latest point-in-time stock F&O universe"
    audit.loc[audit.rsi_above_60 & audit.fno_eligible & ~audit.is_bank & ~audit.company_type.eq("NON_BANK"), "selection_status"] = "unknown_company_type"
    audit.loc[audit.selection_status.eq("unknown_company_type"), "rejection_reason"] = "Company type is unknown or not explicitly classified as BANK/NON_BANK"
    audit.loc[audit.rsi_above_60 & audit.fno_eligible & audit.company_type.eq("NON_BANK") & audit.total_borrowings.isna(), "selection_status"] = "missing_fundamentals"
    audit.loc[audit.selection_status.eq("missing_fundamentals"), "rejection_reason"] = "Latest available total borrowings is missing/unknown"
    audit.loc[audit.rsi_above_60 & audit.fno_eligible & audit.company_type.eq("NON_BANK") & audit.total_borrowings.notna() & ~audit.debt_free, "selection_status"] = "has_borrowings"
    audit.loc[audit.selection_status.eq("has_borrowings"), "rejection_reason"] = "Non-bank has reported total borrowings greater than zero"
    audit.loc[audit.rsi_above_60 & audit.fno_eligible & audit.is_bank, "selection_status"] = "bank_exempt"
    audit.loc[audit.rsi_above_60 & audit.fno_eligible & audit.company_type.eq("NON_BANK") & audit.debt_free, "selection_status"] = "eligible_zero_borrowings"
    valid = audit[audit.rsi_above_60 & audit.fno_eligible & (audit.is_bank | (audit.company_type.eq("NON_BANK") & audit.debt_free))].copy()
    valid = valid.sort_values(["weekly_rsi14", "symbol"], ascending=[False, True])
    selected_symbols = set(valid.head(limit).symbol)
    audit.loc[valid.symbol.isin(selected_symbols) & audit.symbol.isin(selected_symbols), "selection_status"] = "selected"
    audit.loc[audit.symbol.isin(selected_symbols), "rejection_reason"] = "Qualified; selected within top-10 RSI ranking"
    audit.loc[audit.selection_status.eq("eligible_zero_borrowings") | audit.selection_status.eq("bank_exempt"), "rejection_reason"] = "Passed RSI, F&O and financial filters but ranked outside selected batch limit"
    def decision_reasons(row):
        reasons = []
        if not bool(row.rsi_above_60):
            reasons.append("RSI(14) is not strictly greater than 60")
        if not bool(row.fno_eligible):
            reasons.append("Not in current point-in-time stock F&O universe")
        if bool(row.rsi_above_60) and bool(row.fno_eligible):
            if bool(row.is_bank):
                pass
            elif row.company_type != "NON_BANK":
                reasons.append("Company type is unknown or not explicitly classified")
            elif pd.isna(row.total_borrowings):
                reasons.append("Total borrowings data is missing/unknown")
            elif not bool(row.debt_free):
                reasons.append("Non-bank has total borrowings greater than zero")
        if row.selection_status == "eligible_zero_borrowings" or row.selection_status == "bank_exempt":
            reasons.append("Qualified but ranked outside the top-10 batch limit")
        return "; ".join(reasons)

    def qualification_reason(row):
        if not bool(row.rsi_above_60) or not bool(row.fno_eligible):
            return ""
        if bool(row.is_bank):
            return "Weekly RSI(14) crossed above 9-week SMA; RSI >60; current F&O member; bank debt-filter exemption"
        if row.company_type == "NON_BANK" and bool(row.debt_free):
            return "Weekly RSI(14) crossed above 9-week SMA; RSI >60; current F&O member; non-bank total borrowings = 0"
        return ""

    audit["rejection_reason"] = audit.apply(decision_reasons, axis=1)
    audit["qualification_reason"] = audit.apply(qualification_reason, axis=1)
    selected = audit[audit.selection_status.eq("selected")].copy()
    selected.insert(0, "rank", range(1, len(selected) + 1))
    selected["target_pct"] = 7.0
    selected["stop_loss_reference"] = "previous_completed_week_low"
    selected["planned_entry"] = "next_week_first_session_open"
    selected = selected.sort_values("rank").reset_index(drop=True)
    audit = audit.sort_values(["selection_status", "weekly_rsi14"], ascending=[True, False]).reset_index(drop=True)
    return selected, audit, eligible_universe


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ohlc", required=True, help="Adjusted daily OHLC CSV")
    parser.add_argument("--fno", required=True, help="Point-in-time F&O snapshot CSV")
    parser.add_argument("--fundamentals", required=True, help="Point-in-time fundamentals CSV")
    parser.add_argument("--as-of", required=True, help="Last completed signal date, YYYY-MM-DD")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--min-batch", type=int, default=7)
    parser.add_argument("--out", default="paper-watchlist")
    args = parser.parse_args()

    selected, audit, eligible_universe = build_watchlist(
        _read_csv(args.ohlc, REQUIRED_OHLC),
        _read_csv(args.fno, REQUIRED_FNO),
        _read_csv(args.fundamentals, REQUIRED_FUNDAMENTALS),
        args.as_of, args.limit, args.min_batch,
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    selected.to_csv(out / "selected_watchlist.csv", index=False)
    eligible_universe.to_csv(out / "eligible_stock_universe.csv", index=False)
    audit.to_csv(out / "signal_universe_audit.csv", index=False)
    summary = {
        "as_of": args.as_of,
        "strategy": "Weekly Wilder RSI(14) crosses above its 9-week SMA from below; RSI strictly >60.",
        "universe": "Point-in-time F&O members; all banks are exempt from the zero-borrowings filter, while non-banks require exactly zero reported total borrowings. NBFCs are treated as non-banks.",
        "ranking": "Highest weekly RSI first; alphabetical tie-break.",
        "batch_policy": f"Select up to {args.limit}; never pad to {args.min_batch}.",
        "selected_count": int(len(selected)),
        "minimum_batch_reached": bool(len(selected) >= args.min_batch),
        "entry": "Next week's first available session open; paper trading only.",
        "target_pct": 7.0,
        "stop_reference": "Previous completed week's low (Week-1); if next week's entry opens at/below this level, skip the trade.",
        "data_requirements": {
            "OHLC": "Split/bonus-adjusted daily OHLC; every selected symbol must have a bar on the as-of session, and the signal week must be complete.",
            "FNO": "Snapshot date must be no more than 7 calendar days before --as-of.",
            "fundamentals": "available_date is filing/publication availability date, not financial period end; latest available row per symbol is used. company_type must explicitly classify BANK/BANKS; NBFCs must not be labelled as banks.",
        },
        "results": selected.to_dict(orient="records"),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
