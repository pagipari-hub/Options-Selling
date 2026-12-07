#!/usr/bin/env python3
"""Download official NSE daily NIFTY 50 closes from the NSE index archive."""
from __future__ import annotations
import argparse
from datetime import timedelta
from pathlib import Path
import io
import time
import pandas as pd
import requests

ARCHIVE = "https://nsearchives.nseindia.com/content/indices/ind_close_all_{date}.csv"

def _fetch_one(session: requests.Session, day: pd.Timestamp) -> dict:
    url = ARCHIVE.format(date=day.strftime("%d%m%Y"))
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/csv,text/plain,*/*",
        "Referer": "https://www.nseindia.com/",
    }
    last_error = None
    for attempt in range(4):
        try:
            response = session.get(url, headers=headers, timeout=30)
            if response.status_code in (404, 410):
                raise RuntimeError(f"No NSE index archive for trading date {day.date()} (HTTP {response.status_code})")
            response.raise_for_status()
            frame = pd.read_csv(io.BytesIO(response.content))
            frame.columns = [str(c).strip().lower() for c in frame.columns]
            name_col = next((c for c in frame.columns if c.replace(" ", "") in ("indexname",)), None)
            close_col = next((c for c in frame.columns if c.replace(" ", "") in ("closing", "close", "closingindexvalue")), None)
            if not name_col or not close_col:
                raise ValueError(f"Unexpected NSE archive columns for {day.date()}: {list(frame.columns)}")
            names = frame[name_col].astype(str).str.strip().str.upper()
            selected = frame.loc[names.eq("NIFTY 50"), close_col]
            if selected.empty:
                raise ValueError(f"NIFTY 50 row missing from NSE archive for {day.date()}")
            close = pd.to_numeric(selected.iloc[0], errors="coerce")
            if pd.isna(close) or close <= 0:
                raise ValueError(f"Invalid NIFTY 50 close for {day.date()}: {selected.iloc[0]!r}")
            return {"date": pd.Timestamp(day), "index_name": "NIFTY 50", "close": float(close)}
        except Exception as exc:
            last_error = exc
            if attempt == 3:
                break
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to retrieve NIFTY 50 archive for {day.date()}: {last_error}") from last_error

def download_index(trading_dates: pd.Series) -> pd.DataFrame:
    dates = pd.to_datetime(trading_dates, errors="coerce").dropna().dt.normalize().drop_duplicates().sort_values()
    if dates.empty:
        raise ValueError("No valid underlying trading dates supplied")
    session = requests.Session()
    rows = []
    total = len(dates)
    for i, day in enumerate(dates, start=1):
        rows.append(_fetch_one(session, day))
        if i % 100 == 0 or i == total:
            print(f"Downloaded NIFTY 50 archive rows: {i:,}/{total:,}", flush=True)
        time.sleep(0.15)
    result = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
    if len(result) != total or result.date.duplicated().any() or result.close.le(0).any():
        raise ValueError("NIFTY 50 index archive coverage or uniqueness validation failed")
    return result

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--underlying", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    dates = pd.read_csv(args.underlying, usecols=["date"], dtype={"date": "string"})["date"]
    result = download_index(dates)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(args.out, index=False)
    print(f"Saved {len(result):,} NIFTY 50 daily rows: {result.date.min().date()} to {result.date.max().date()}")

if __name__ == "__main__":
    main()
