#!/usr/bin/env python3
"""Build point-in-time NSE inputs for the weekly RSI paper watchlist.

Market prices, F&O membership and filings are sourced from NSE archives /
NSE Integrated Filing. Missing or unrecognised borrowings facts stay null;
they are never converted to zero. This script does not place orders.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import requests

from backtest.nse_bhavcopy import HEADERS, _download, _normalize_cash, _nse_urls
from backtest.nse_corporate_actions import apply_price_adjustments, fetch_actions

NSE_API = "https://www.nseindia.com/api/integrated-filing-results"
FILING_REFERER = "https://www.nseindia.com/companies-listing/corporate-integrated-filing"
AGGREGATE_BORROWING_TAGS = (
    "TotalBorrowings", "TotalBorrowingsCurrentAndNonCurrent",
)
NONCURRENT_BORROWING_TAGS = (
    "LongTermBorrowings", "BorrowingsNonCurrent", "BorrowingsNoncurrent", "NoncurrentBorrowings",
    "LongTermBorrowingsNoncurrent",
)
CURRENT_BORROWING_TAGS = (
    "ShortTermBorrowings", "BorrowingsCurrent", "CurrentBorrowings",
    "ShortTermBorrowingsCurrent",
)


def _parse_nse_date(value: object) -> pd.Timestamp | None:
    if value is None or pd.isna(value) or not str(value).strip():
        return None
    return pd.to_datetime(str(value).strip(), errors="coerce", dayfirst=True)


def classify_company(company_name: str) -> str:
    """NSE issuer-name classification: bank names contain 'BANK'; NBFCs do not."""
    name = str(company_name or "").strip().upper()
    if not name:
        return "UNKNOWN"
    return "BANK" if "BANK" in name else "NON_BANK"


def extract_total_borrowings(xml_text: str) -> tuple[float | None, str, str]:
    """Extract a non-bank borrowings total from the current balance-sheet context.

    Prefer an explicit aggregate fact. Otherwise require both current and
    non-current components. Unknown borrowings concepts fail closed.
    """
    root = ET.fromstring(xml_text)
    facts: dict[str, float] = {}
    for elem in root.iter():
        context_ref = elem.attrib.get("contextRef")
        if context_ref != "OneI":
            continue
        local = elem.tag.rsplit("}", 1)[-1]
        if "borrow" not in local.lower():
            continue
        raw = (elem.text or "").strip().replace(",", "")
        try:
            value = float(raw)
        except (ValueError, TypeError):
            continue
        facts[local] = value

    for tag in AGGREGATE_BORROWING_TAGS:
        if tag in facts:
            return facts[tag], tag, "aggregate_fact"

    noncurrent = next((facts[t] for t in NONCURRENT_BORROWING_TAGS if t in facts), None)
    current = next((facts[t] for t in CURRENT_BORROWING_TAGS if t in facts), None)
    if noncurrent is not None and current is not None:
        tags = [
            next(t for t in NONCURRENT_BORROWING_TAGS if t in facts),
            next(t for t in CURRENT_BORROWING_TAGS if t in facts),
        ]
        return noncurrent + current, "+".join(tags), "sum_current_noncurrent"

    if facts:
        return None, ",".join(sorted(facts)), "incomplete_or_unmapped_borrowings_facts"
    return None, "", "no_borrowings_fact"


def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        **HEADERS,
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
    })
    # NSE uses session / bot-protection cookies. A normal browser-like session
    # is attempted; if the exchange denies it, fail closed with a clear error.
    for url in ("https://www.nseindia.com", FILING_REFERER):
        try:
            session.get(url, timeout=20)
        except requests.RequestException:
            pass
    return session


def download_market_inputs(as_of: date, archive_underlying: str, out: Path) -> tuple[set[str], pd.DataFrame]:
    """Append official cash bhavcopies and derive the active stock-option universe."""
    session = _session()
    contract_url = (
        "https://nsearchives.nseindia.com/content/fo/"
        f"NSE_FO_contract_{as_of.strftime('%d%m%Y')}.csv.gz"
    )
    security_url = (
        "https://nsearchives.nseindia.com/content/cm/"
        f"NSE_CM_security_{as_of.strftime('%d%m%Y')}.csv.gz"
    )
    contract_response = session.get(contract_url, timeout=60)
    contract_response.raise_for_status()
    security_response = session.get(security_url, timeout=60)
    security_response.raise_for_status()
    contracts = pd.read_csv(io.BytesIO(contract_response.content), compression="gzip", low_memory=False)
    securities = pd.read_csv(io.BytesIO(security_response.content), compression="gzip", low_memory=False)
    contracts.columns = [str(c).strip() for c in contracts.columns]
    securities.columns = [str(c).strip() for c in securities.columns]

    for col in ("TckrSymb", "OptnTp"):
        if col not in contracts.columns:
            raise ValueError(f"NSE F&O contract master missing {col}; columns={list(contracts.columns)}")
    for col in ("TckrSymb", "SctySrs"):
        if col not in securities.columns:
            raise ValueError(f"NSE CM security master missing {col}; columns={list(securities.columns)}")
    name_col = next((c for c in ("FinInstrmNm", "SctyNm", "SecurityName") if c in securities.columns), None)
    if name_col is None:
        raise ValueError(f"NSE CM security master has no recognised issuer-name column; columns={list(securities.columns)}")

    equity = securities[securities.SctySrs.astype(str).str.upper().eq("EQ")].copy()
    equity["symbol"] = equity.TckrSymb.astype(str).str.strip().str.upper()
    equity["company_name"] = equity[name_col].astype(str).str.strip()
    stock_options = contracts[
        contracts.OptnTp.astype(str).str.upper().isin({"CE", "PE"})
    ].copy()
    fno_symbols = set(stock_options.TckrSymb.astype(str).str.strip().str.upper()) & set(equity.symbol)
    if not fno_symbols:
        raise ValueError("No stock-option underlyings matched NSE EQ securities in the contract master")

    company_names = (
        equity[equity.symbol.isin(fno_symbols)][["symbol", "company_name"]]
        .drop_duplicates("symbol")
        .sort_values("symbol")
        .reset_index(drop=True)
    )
    company_names["company_type"] = company_names.company_name.map(classify_company)
    company_names["company_type_source"] = security_url

    raw = pd.read_csv(archive_underlying, parse_dates=["date"])
    required = {"date", "symbol", "open", "high", "low", "close"}
    if not required.issubset(raw.columns):
        raise ValueError(f"Archived underlying file missing columns: {sorted(required - set(raw.columns))}")
    raw["symbol"] = raw.symbol.astype(str).str.strip().str.upper()
    raw = raw[raw.symbol.isin(fno_symbols)].copy()

    recent = []
    # The archive ends 1-Dec-2026. Every weekday 2-4 Dec is required to be
    # present; a missing file is not silently interpreted as a holiday.
    for d in pd.bdate_range("2026-12-02", as_of):
        session_date = d.date()
        _, cash_url = _nse_urls(session_date)
        cash_frame = _download(session, cash_url)
        if cash_frame is None:
            raise RuntimeError(f"Required NSE cash bhavcopy unavailable for {session_date}: {cash_url}")
        normalized = _normalize_cash(cash_frame, session_date)
        recent.append(normalized[normalized.symbol.isin(fno_symbols)])

    combined = pd.concat([raw, *recent], ignore_index=True)
    combined["date"] = pd.to_datetime(combined.date, errors="coerce")
    for col in ("open", "high", "low", "close"):
        combined[col] = pd.to_numeric(combined[col], errors="coerce")
    combined = combined.dropna(subset=["date", "symbol", "open", "high", "low", "close"])
    combined = combined.drop_duplicates(["symbol", "date"], keep="last")
    combined = combined.sort_values(["symbol", "date"]).reset_index(drop=True)
    latest = combined.date.max().normalize()
    if latest != pd.Timestamp(as_of):
        raise ValueError(f"Market data ends {latest.date()}, expected as-of session {as_of}")
    out.mkdir(parents=True, exist_ok=True)
    company_names.assign(snapshot_date=as_of.isoformat()).to_csv(out / "fno_universe_detail.csv", index=False)
    company_names[["symbol"]].assign(snapshot_date=as_of.isoformat()).to_csv(out / "fno_universe.csv", index=False)
    return fno_symbols, combined


def fetch_integrated_filings(
    session: requests.Session, as_of: date, symbols: set[str], company_names: pd.DataFrame
) -> list[dict]:
    """Fetch filings only for the current stock-option universe (not all NSE issuers)."""
    name_map = company_names.set_index("symbol").company_name.to_dict()
    rows: list[dict] = []
    for symbol in sorted(symbols):
        params = {
            "index": "equities",
            "symbol": symbol,
            "issuer": name_map.get(symbol, ""),
            "period_ended": "all",
            "type": "Integrated Filing- Financials",
            "from_date": "01-01-2025",
            "to_date": as_of.strftime("%d-%m-%Y"),
            "page": 1,
            "size": 100,
        }
        page = 1
        symbol_rows = []
        while True:
            params["page"] = page
            response = session.get(
                NSE_API, params=params,
                headers={"Referer": FILING_REFERER}, timeout=60,
            )
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    f"NSE Integrated Filing endpoint returned non-JSON for {symbol} "
                    f"(HTTP {response.status_code})"
                ) from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise RuntimeError(
                    f"Unexpected NSE Integrated Filing response for {symbol}: {str(payload)[:500]}"
                )
            batch = payload["data"]
            symbol_rows.extend(batch)
            total = int(payload.get("totalCount", len(symbol_rows)))
            if not batch or len(symbol_rows) >= total:
                break
            page += 1
            if page > 20:
                raise RuntimeError(f"NSE Integrated Filing pagination exceeded 20 pages for {symbol}")
        rows.extend(symbol_rows)
    if not rows:
        raise RuntimeError("NSE Integrated Filing returned no financial filings for the F&O universe")
    return rows


def build_fundamentals(
    symbols: set[str], company_names: pd.DataFrame, filings: list[dict],
    as_of: date, session: requests.Session, out: Path,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    name_map = company_names.set_index("symbol").company_name.to_dict()
    type_map = company_names.set_index("symbol").company_type.to_dict()
    filing_map: dict[str, dict] = {}
    for row in filings:
        symbol = str(row.get("symbol") or "").strip().upper()
        if symbol not in symbols or str(row.get("consolidated") or "").strip().lower() != "consolidated":
            continue
        broadcast = _parse_nse_date(row.get("broadcast_Date"))
        revised = _parse_nse_date(row.get("revised_Date"))
        available = revised if revised is not None and not pd.isna(revised) else broadcast
        if available is None or pd.isna(available) or available.normalize() > pd.Timestamp(as_of):
            continue
        previous = filing_map.get(symbol)
        if previous is None or available >= previous["_available"]:
            filing_map[symbol] = {**row, "_available": available}

    fundamental_rows = []
    audit_rows = []
    for symbol in sorted(symbols):
        company_name = name_map.get(symbol, "")
        company_type = type_map.get(symbol, "UNKNOWN")
        filing = filing_map.get(symbol)
        borrowings = None
        fact_tags = ""
        parse_status = "no_consolidated_filing"
        available = pd.Timestamp(as_of)
        xbrl_url = ""
        quarter_end = ""
        if filing:
            available = filing["_available"]
            quarter_end = str(filing.get("qe_Date") or "")
            xbrl_url = str(filing.get("xbrl") or "")
            if xbrl_url and company_type != "BANK":
                try:
                    response = session.get(xbrl_url, timeout=60)
                    response.raise_for_status()
                    borrowings, fact_tags, parse_status = extract_total_borrowings(response.text)
                except Exception as exc:
                    parse_status = f"xbrl_download_or_parse_error:{type(exc).__name__}:{exc}"
            else:
                parse_status = "filing_missing_xbrl_url"
        if company_type == "BANK":
            # Borrowings are not a debt-exclusion test for banks.
            parse_status = "bank_exempt"
        source = (
            f"NSE Integrated Filing XBRL: {xbrl_url}"
            if xbrl_url else "NSE CM security master; no consolidated XBRL available"
        )
        fundamental_rows.append({
            "symbol": symbol,
            "available_date": available.date().isoformat(),
            "total_borrowings": borrowings,
            "company_type": company_type,
            "source": source,
        })
        audit_rows.append({
            "symbol": symbol,
            "company_name": company_name,
            "company_type": company_type,
            "company_type_source": str(company_names.loc[company_names.symbol.eq(symbol), "company_type_source"].iloc[0]),
            "filing_available_date": available.date().isoformat() if filing else "",
            "quarter_end": quarter_end,
            "consolidated_filing_found": bool(filing),
            "total_borrowings": borrowings,
            "borrowings_fact_tags": fact_tags,
            "borrowings_status": parse_status,
            "xbrl_url": xbrl_url,
        })
    fundamentals = pd.DataFrame(fundamental_rows)
    audit = pd.DataFrame(audit_rows)
    fundamentals.to_csv(out / "fundamentals.csv", index=False)
    audit.to_csv(out / "fundamentals_audit.csv", index=False)
    return fundamentals, audit


def prepare(archive_underlying: str, as_of: date, out_dir: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    symbols, raw_prices = download_market_inputs(as_of, archive_underlying, out)
    session = _session()
    company_names = pd.read_csv(out / "fno_universe_detail.csv")
    filings = fetch_integrated_filings(session, as_of, symbols, company_names)
    fundamentals, fundamentals_audit = build_fundamentals(
        symbols, company_names, filings, as_of, session, out
    )

    actions = fetch_actions(
        raw_prices.date.min().date(), raw_prices.date.max().date(),
        symbols=sorted(symbols),
    )
    adjusted, action_audit = apply_price_adjustments(raw_prices, actions)
    if not {"adj_open", "adj_high", "adj_low", "adj_close"}.issubset(adjusted.columns):
        raise ValueError("Corporate-action adjustment did not produce adjusted OHLC")
    output = adjusted[["date", "symbol", "adj_open", "adj_high", "adj_low", "adj_close"]].rename(
        columns={"adj_open": "open", "adj_high": "high", "adj_low": "low", "adj_close": "close"}
    )
    output.to_csv(out / "adjusted_daily_ohlc.csv", index=False)
    action_audit.to_csv(out / "corporate_actions_audit.csv", index=False)

    summary = {
        "as_of": as_of.isoformat(),
        "fno_symbols": len(symbols),
        "ohlc_rows": len(output),
        "ohlc_start": output.date.min().date().isoformat(),
        "ohlc_end": output.date.max().date().isoformat(),
        "fundamentals_rows": len(fundamentals),
        "banks": int(fundamentals.company_type.eq("BANK").sum()),
        "non_banks_with_zero_borrowings": int(
            (fundamentals.company_type.ne("BANK") & fundamentals.total_borrowings.eq(0)).sum()
        ),
        "non_banks_missing_borrowings": int(
            (fundamentals.company_type.ne("BANK") & fundamentals.total_borrowings.isna()).sum()
        ),
        "corporate_action_rows": len(action_audit),
        "corporate_action_source": sorted(action_audit.source_provider.dropna().astype(str).unique())
            if not action_audit.empty and "source_provider" in action_audit else [],
        "policy": "All banks exempt; non-banks require explicitly reported zero borrowings; unknown/missing debt excluded.",
    }
    (out / "data_collection_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive-underlying", required=True)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--out", default="data")
    args = parser.parse_args()
    prepare(args.archive_underlying, date.fromisoformat(args.as_of), args.out)


if __name__ == "__main__":
    main()
