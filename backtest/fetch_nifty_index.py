#!/usr/bin/env python3
"""Download official NSE daily NIFTY 50 historical index closes."""
from __future__ import annotations
import argparse
from datetime import timedelta
from pathlib import Path
import time
from urllib.parse import urlencode
import pandas as pd
import requests

BASE = "https://www.nseindia.com"
ENDPOINT = BASE + "/api/historical/indicesHistory"

def download_index(start: pd.Timestamp, end: pd.Timestamp, index_name: str = "NIFTY 50") -> pd.DataFrame:
    session = requests.Session()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": BASE + "/",
    }
    home = session.get(BASE + "/", headers=headers, timeout=30)
    home.raise_for_status()
    frames = []
    cursor = pd.Timestamp(start).normalize()
    end = pd.Timestamp(end).normalize()
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=360), end)
        params = {
            "indexType": index_name.replace(" ", "%20"),
            "from": cursor.strftime("%d-%m-%Y"),
            "to": chunk_end.strftime("%d-%m-%Y"),
        }
        response = session.get(ENDPOINT, params=params, headers=headers, timeout=60)
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(
                f"NSE index API returned non-JSON (HTTP {response.status_code}, "
                f"content-type {response.headers.get('Content-Type')}): {response.text[:400]!r}"
            ) from exc
        data = payload.get("data", {})
        records = data.get("indexCloseOnlineRecords", []) if isinstance(data, dict) else []
        if records:
            frame = pd.DataFrame(records)
            date_col = next((c for c in ("EOD_TIMESTAMP", "TIMESTAMP", "HistoricalDate") if c in frame), None)
            close_col = next((c for c in ("EOD_CLOSE_INDEX_VAL", "CLOSE", "CLOSE_INDEX_VAL") if c in frame), None)
            if not date_col or not close_col:
                raise ValueError(f"Unexpected NSE index history fields: {list(frame.columns)}")
            frame["date"] = pd.to_datetime(frame[date_col], dayfirst=True, errors="coerce")
            frame["close"] = pd.to_numeric(frame[close_col], errors="coerce")
            frame["index_name"] = index_name
            frames.append(frame[["date", "index_name", "close"]])
        cursor = chunk_end + timedelta(days=1)
        if cursor <= end:
            time.sleep(0.5)
    if not frames:
        raise RuntimeError(f"No historical data returned for {index_name}")
    result = pd.concat(frames, ignore_index=True).dropna(subset=["date", "close"])
    result = result.drop_duplicates(["date", "index_name"]).sort_values("date")
    if result.empty or result.close.le(0).any():
        raise ValueError("NIFTY 50 history is empty or contains non-positive closes")
    if result.date.min() > start + pd.Timedelta(days=7) or result.date.max() < end - pd.Timedelta(days=7):
        raise ValueError(
            f"Index history coverage mismatch: requested {start.date()}..{end.date()}, "
            f"received {result.date.min().date()}..{result.date.max().date()}"
        )
    return result

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--underlying", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    dates = pd.read_csv(args.underlying, usecols=["date"], parse_dates=["date"])["date"].dropna()
    if dates.empty:
        raise ValueError("Underlying data has no valid dates")
    result = download_index(dates.min(), dates.max())
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(args.out, index=False)
    print(f"Saved {len(result):,} NIFTY 50 daily rows: {result.date.min().date()} to {result.date.max().date()}")

if __name__ == "__main__":
    main()
