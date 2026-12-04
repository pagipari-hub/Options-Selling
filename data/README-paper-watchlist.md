# Weekly RSI paper-watchlist input files

The screener deliberately fails closed when point-in-time inputs are missing.
It does not scrape unverified financial data or infer zero debt from missing values.

Required CSV schemas:

## adjusted_daily_ohlc.csv
`date,symbol,open,high,low,close`
- Adjusted daily OHLC from an auditable source.
- Include enough history to warm up weekly RSI(14) and its 9-week average.
- Include the full signal week through the Friday/as-of date.

## fno_universe.csv
`symbol,snapshot_date`
- One row per current stock F&O constituent.
- `snapshot_date` is the date the membership snapshot was valid.
- Snapshot must be no more than 7 calendar days before --as-of.

## fundamentals.csv
`symbol,available_date,total_borrowings,source`
- One row per company filing/snapshot.
- `available_date` is when the information became public, not the accounting period end.
- `total_borrowings` must be numeric and exactly 0 for this strict debt-free screen.
- Missing/unknown values are excluded, never treated as zero.
- Keep a source/document reference for auditability.

Run:
`python paper_watchlist.py --ohlc data/adjusted_daily_ohlc.csv --fno data/fno_universe.csv --fundamentals data/fundamentals.csv --as-of YYYY-MM-DD --out paper-watchlist`

Selection is highest weekly RSI first, maximum 10. If fewer than 7 qualify, the script reports fewer than 7; it never pads the batch. Output includes selected_watchlist.csv and a full signal_universe_audit.csv.
