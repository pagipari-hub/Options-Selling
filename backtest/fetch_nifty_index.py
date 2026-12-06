#!/usr/bin/env python3
"""Download official NIFTY 50 daily price-index history from NSE Indices."""
from __future__ import annotations
import argparse
import json
from datetime import timedelta
from pathlib import Path
import time
import pandas as pd
import requests

BASE = "https://www.niftyindices.com"
ENDPOINT = BASE + "/Backpage.aspx/getHistoricaldatatabletoString"
PAGE = BASE + "/reports/historical-data"

def download_index(start: pd.Timestamp, end: pd.Timestamp, index_name: str = "NIFTY 50") -> pd.DataFrame:
    session = requests.Session()
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Content-Type": "application/json; charset=UTF-8",
        "Origin": BASE,
        "Referer": PAGE,
        "X-Requested-With": "XMLHttpRequest",
    }
    # Warm the official historical-data page to establish any required session cookies.
    page = session.get(PAGE, headers={"User-Agent": headers["User-Agent"]}, timeout=30)
    page.raise_for_status()
    frames = []
    cursor = pd.Timestamp(start).normalize()
    end = pd.Timestamp(end).normalize()
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=360), end)
        details = {
            "name": index_name,
            "indexName": index_name,
            "startDate": cursor.strftime("%d %b %Y"),
            "endDate": chunk_end.strftime("%d %b %Y"),
        }
        response = session.post(
            ENDPOINT, data=json.dumps({"cinfo": json.dumps(details)}),
            headers=headers, timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
        raw = payload.get("d")
        records = json.loads(raw) if isinstance(raw, str) else raw
        if records:
            frame = pd.DataFrame(records)
            required = {"HistoricalDate", "CLOSE"}
            if not required.issubset(frame.columns):
                raise ValueError(f"Unexpected {index_name} response columns: {list(frame.columns)}")
            frame["date"] = pd.to_datetime(frame["HistoricalDate"], format="%d %b %Y", errors="coerce")
            frame["close"] = pd.to_numeric(frame["CLOSE"], errors="coerce")
            frame["index_name"] = index_name
            frames.append(frame[["date", "index_name", "close"]])
        cursor = chunk_end + timedelta(days=1)
        if cursor <= end:
            time.sleep(0.25)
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
