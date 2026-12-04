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
    session = requests.Session()
    session.headers.update({"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"})
    rows: list[dict] = []
    errors: list[str] = []
    try:
        for index, symbol in enumerate(sorted(set(symbols))):
            try:
                response = session.get(f"https://api.tejhq.dev/v1/actions/{symbol}", timeout=25)
                response.raise_for_status()
                payload = response.json()
                records = payload.get("data", []) if isinstance(payload, dict) else payload
                if not isinstance(records, list):
                    raise ValueError("unexpected actions response shape")
                for row in records:
                    normalized = _normalize_mirror_action(row)
                    ex_date = normalized["ex_date"]
                    if pd.notna(ex_date) and start <= ex_date.date() <= end:
                        rows.append(normalized)
            except (requests.RequestException, ValueError, TypeError) as exc:
                errors.append(f"{symbol}: {exc}")
            if (index + 1) % 50 == 0:
                print(f"Corporate-action mirror: queried {index + 1}/{len(set(symbols))} symbols", flush=True)
            time.sleep(0.05)
    finally:
        session.close()
    if errors:
        raise RuntimeError("TejHQ corporate-action mirror incomplete: " + "; ".join(errors[:20]))
    return pd.DataFrame(rows)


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
    out = underlying.copy()
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    out["symbol"] = out["symbol"].astype(str).str.strip().str.upper()
    for col in ("open", "high", "low", "close"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
        out[f"adj_{col}"] = out[col]
    if actions.empty:
        return out, pd.DataFrame(columns=["symbol", "ex_date", "action_type", "share_factor", "parse_status"])
    usable = actions[
        actions["series"].eq("EQ") & actions["ex_date"].notna()
        & actions["share_factor"].notna() & actions["share_factor"].gt(0)
        & actions["action_type"].isin(["bonus", "split", "consolidation"])
    ].copy()
    for symbol, indexes in out.groupby("symbol").groups.items():
        symbol_actions = usable[usable["symbol"].eq(symbol)]
        if symbol_actions.empty:
            continue
        for action in symbol_actions.itertuples(index=False):
            # A 1:1 bonus doubles shares; prior prices are halved.
            mask = out.index.isin(indexes) & out["date"].lt(action.ex_date)
            out.loc[mask, [f"adj_{c}" for c in ("open", "high", "low", "close")]] /= float(action.share_factor)
    return out, actions.copy()
