#!/usr/bin/env python3
"""Fetch and apply verified NSE bonus/split/consolidation price adjustments.

NSE's public website JSON endpoint is not a formally documented developer API.
Every fetched row is retained in the audit CSV; ambiguous action descriptions
are never applied automatically.
"""
from __future__ import annotations

import re
import time
from datetime import date, timedelta

import pandas as pd
import requests

API = "https://www.nseindia.com/api/corporates-corporateActions"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nseindia.com/",
}

BONUS_RE = re.compile(r"bonus\s+(\d+)\s*:\s*(\d+)", re.I)
FACE_VALUE_RE = re.compile(
    r"face\s+value.*?rs\.?\s*(\d+(?:\.\d+)?)\s*(?:/-)?"
    r".*?(?:to|into).*?rs\.?\s*(\d+(?:\.\d+)?)",
    re.I | re.S,
)


def parse_action_factor(subject: str) -> tuple[str | None, float | None, str]:
    """Return (action_type, share_factor, reason); factor >1 means more shares."""
    text = str(subject or "").strip()
    bonus = BONUS_RE.search(text)
    if bonus:
        new_shares, old_shares = map(int, bonus.groups())
        if old_shares:
            return "bonus", (new_shares + old_shares) / old_shares, "parsed bonus ratio"
    if re.search(r"split|sub-?division|subdivision|consolidat", text, re.I):
        match = FACE_VALUE_RE.search(text)
        if match:
            old_fv, new_fv = map(float, match.groups())
            if old_fv > 0 and new_fv > 0:
                kind = "consolidation" if new_fv > old_fv else "split"
                return kind, old_fv / new_fv, "parsed face-value change"
    if re.search(r"bonus|split|sub-?division|subdivision|consolidat", text, re.I):
        return None, None, "action wording requires manual review"
    return None, None, "not a price-unit action"


def _chunks(start: date, end: date):
    current = start
    while current <= end:
        stop = min(current + timedelta(days=89), end)
        yield current, stop
        current = stop + timedelta(days=1)


def _normalize_mirror_action(row: dict) -> dict:
    symbol = str(row.get("symbol") or "").strip().upper()
    action_type = str(row.get("type") or "").strip().lower()
    factor = None
    status = "not a price-unit action"
    if action_type == "bonus":
        num, den = row.get("ratio_num"), row.get("ratio_den")
        if pd.notna(num) and pd.notna(den) and float(den) > 0:
            factor = (float(num) + float(den)) / float(den)
            status = "TejHQ structured bonus ratio"
    elif action_type in ("split", "consolidation"):
        old_fv, new_fv = row.get("face_value_from"), row.get("face_value_to")
        if pd.notna(old_fv) and pd.notna(new_fv) and float(new_fv) > 0:
            factor = float(old_fv) / float(new_fv)
            status = "TejHQ structured face-value change"
    elif action_type in ("merger", "demerger", "rights", "buyback"):
        status = "excluded: not a simple share-unit adjustment"
    elif action_type == "other":
        status = "unclassified event; manual review"
    return {
        "symbol": symbol, "series": "EQ", "subject": row.get("raw_subject", ""),
        "exDate": row.get("ex_date"), "ex_date": pd.to_datetime(row.get("ex_date"), errors="coerce"),
        "action_type": action_type, "share_factor": factor, "parse_status": status,
        "isin": row.get("isin"), "company": row.get("company"),
        "source_provider": "TejHQ mirror of NSE corporate-action feed",
    }


def _fetch_tejhq_actions(start: date, end: date, symbols: list[str]) -> pd.DataFrame:
    """Bulk-load annual NSE action parquet files mirrored from the exchange feed."""
    from io import BytesIO

    wanted = set(symbols)
    session = requests.Session()
    session.headers.update({"User-Agent": HEADERS["User-Agent"], "Accept": "*/*"})
    rows: list[pd.DataFrame] = []
    try:
        for year in range(start.year, end.year + 1):
            url = f"https://huggingface.co/datasets/tejhq/indian-markets/resolve/main/actions/nse_{year}.parquet"
            response = session.get(url, timeout=60)
            response.raise_for_status()
            frame = pd.read_parquet(BytesIO(response.content))
            required = {"symbol", "ex_date", "type"}
            missing = required.difference(frame.columns)
            if missing:
                raise ValueError(f"TejHQ actions {year} missing columns: {sorted(missing)}")
            frame["symbol"] = frame["symbol"].astype(str).str.strip().str.upper()
            frame["ex_date"] = pd.to_datetime(frame["ex_date"], errors="coerce", utc=True).dt.tz_localize(None)
            frame = frame[
                frame["symbol"].isin(wanted)
                & frame["ex_date"].between(pd.Timestamp(start), pd.Timestamp(end))
            ].copy()
            for col in ("ratio_num", "ratio_den", "face_value_from", "face_value_to",
                        "raw_subject", "isin", "company"):
                if col not in frame:
                    frame[col] = None
            parsed = frame.apply(lambda row: _normalize_mirror_action(row.to_dict()), axis=1)
            normalized = pd.DataFrame(parsed.tolist())
            if not normalized.empty:
                normalized["source_provider"] = "TejHQ Hugging Face mirror of NSE corporate-action feed"
                rows.append(normalized)
            print(f"Corporate-action mirror {year}: {len(frame):,} matching events", flush=True)
    finally:
        session.close()
    if not rows:
        return pd.DataFrame(columns=["symbol", "series", "subject", "exDate", "ex_date",
                                     "action_type", "share_factor", "parse_status", "source_provider"])
    return pd.concat(rows, ignore_index=True)


def fetch_actions(start: date, end: date, symbols: list[str] | None = None,
                  session: requests.Session | None = None) -> pd.DataFrame:
    """Prefer NSE directly; fall back to a provenance-labelled NSE-feed mirror on HTTP denial."""
    own_session = session is None
    session = session or requests.Session()
    session.headers.update(HEADERS)
    symbols = sorted(set(symbols or []))
    try:
        if own_session:
            try:
                session.get("https://www.nseindia.com/market-data/corporate-actions", timeout=15)
            except requests.RequestException:
                pass
        rows: list[dict] = []
        try:
            for a, b in _chunks(start, end):
                params = {"index": "equities", "from_date": a.strftime("%d-%m-%Y"),
                          "to_date": b.strftime("%d-%m-%Y")}
                response = session.get(API, params=params, timeout=30)
                if response.status_code == 403:
                    raise PermissionError("NSE denied the hosted runner (HTTP 403)")
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, list):
                    raise ValueError(f"Unexpected NSE corporate-actions payload: {type(payload).__name__}")
                for row in payload:
                    row = dict(row)
                    row["source_provider"] = "NSE direct"
                    rows.append(row)
                time.sleep(0.35)
            frame = pd.DataFrame(rows)
            if frame.empty:
                return pd.DataFrame(columns=["symbol", "series", "subject", "exDate", "ex_date",
                                             "action_type", "share_factor", "parse_status", "source_provider"])
            for col in ("symbol", "series", "subject", "exDate"):
                if col not in frame:
                    frame[col] = ""
            frame["symbol"] = frame["symbol"].astype(str).str.strip().str.upper()
            frame["series"] = frame["series"].astype(str).str.strip().str.upper()
            frame["ex_date"] = pd.to_datetime(frame["exDate"], errors="coerce", dayfirst=True)
            parsed = frame["subject"].map(parse_action_factor)
            frame["action_type"] = parsed.map(lambda x: x[0])
            frame["share_factor"] = parsed.map(lambda x: x[1])
            frame["parse_status"] = parsed.map(lambda x: x[2])
            return frame
        except (requests.RequestException, ValueError, PermissionError) as exc:
            if not symbols:
                raise RuntimeError(f"NSE direct feed unavailable ({exc}) and no symbols supplied for mirror fallback")
            print(f"NSE direct feed unavailable ({exc}); switching to TejHQ NSE-feed mirror", flush=True)
            return _fetch_tejhq_actions(start, end, symbols)
    finally:
        if own_session:
            session.close()


def apply_price_adjustments(underlying: pd.DataFrame, actions: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Create adj_* OHLC on current share basis; never mutate raw OHLC."""
    import numpy as np

    out = underlying.copy()
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    out["symbol"] = out["symbol"].astype(str).str.strip().str.upper()
    raw_cols = ["open", "high", "low", "close"]
    adj_cols = [f"adj_{col}" for col in raw_cols]
    for col in raw_cols:
        out[col] = pd.to_numeric(out[col], errors="coerce")
        out[f"adj_{col}"] = out[col]
    if actions.empty:
        return out, pd.DataFrame(columns=["symbol", "ex_date", "action_type", "share_factor", "parse_status"])
    usable = actions[
        actions["series"].eq("EQ") & actions["ex_date"].notna()
        & actions["share_factor"].notna() & actions["share_factor"].gt(0)
        & actions["action_type"].isin(["bonus", "split", "consolidation"])
    ].copy()
    # Work inside each symbol's own rows, not the full multi-million-row frame.
    for symbol, indexes in out.groupby("symbol", sort=False).groups.items():
        symbol_actions = usable[usable["symbol"].eq(symbol)]
        if symbol_actions.empty:
            continue
        dates = out.loc[indexes, "date"]
        cumulative_divisor = np.ones(len(indexes), dtype=float)
        for action in symbol_actions.itertuples(index=False):
            before_ex_date = (dates < action.ex_date).to_numpy()
            cumulative_divisor[before_ex_date] *= float(action.share_factor)
        for raw_col, adj_col in zip(raw_cols, adj_cols):
            out.loc[indexes, adj_col] = out.loc[indexes, raw_col].to_numpy(dtype=float) / cumulative_divisor
    return out, actions.copy()
