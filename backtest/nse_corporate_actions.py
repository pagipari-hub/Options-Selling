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


def fetch_actions(start: date, end: date, session: requests.Session | None = None) -> pd.DataFrame:
    own_session = session is None
    session = session or requests.Session()
    session.headers.update(HEADERS)
    if own_session:
        # NSE may deny the landing page to hosted CI IPs while its API endpoint
        # remains reachable; do not abort before trying the actual data request.
        try:
            session.get("https://www.nseindia.com/market-data/corporate-actions", timeout=20)
        except requests.RequestException:
            pass
    rows: list[dict] = []
    try:
        for a, b in _chunks(start, end):
            params = {"index": "equities", "from_date": a.strftime("%d-%m-%Y"),
                      "to_date": b.strftime("%d-%m-%Y")}
            last_error = None
            for attempt in range(4):
                try:
                    response = session.get(API, params=params, timeout=30)
                    response.raise_for_status()
                    payload = response.json()
                    if not isinstance(payload, list):
                        raise ValueError(f"Unexpected NSE corporate-actions payload: {type(payload).__name__}")
                    rows.extend(payload)
                    last_error = None
                    break
                except (requests.RequestException, ValueError) as exc:
                    last_error = exc
                    if attempt < 3:
                        time.sleep(2 ** attempt)
            if last_error:
                raise RuntimeError(f"NSE corporate-actions request failed for {a}..{b}: {last_error}")
            time.sleep(0.35)
    finally:
        if own_session:
            session.close()
    frame = pd.DataFrame(rows)
    if frame.empty:
        return pd.DataFrame(columns=["symbol", "series", "subject", "exDate", "action_type", "share_factor", "parse_status"])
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
