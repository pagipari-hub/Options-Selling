# Weekly RSI paper-watchlist data

The weekly workflow builds the input files from the archived NSE cash history and current NSE files. The files are workflow artifacts; they are not committed to Git.

## Generated inputs

### adjusted_daily_ohlc.csv
`date,symbol,open,high,low,close`
- Starts from the archived NSE daily cash UDiFF data through 1-Dec-2026.
- Appends the official NSE cash bhavcopies for 2, 3 and 4-Dec-2026.
- Applies verified NSE split/bonus share-unit adjustments to all OHLC fields.
- Keeps the signal week complete through the requested as-of session.
- Does not dividend-adjust prices. The corporate-action audit is published separately.

### fno_universe.csv
`symbol,snapshot_date`
- Derived from the NSE daily F&O contract master, restricted to stock-option underlyings that match NSE EQ securities.
- Snapshot date is the as-of date, 4-Dec-2026 for the initial paper watchlist.

### fundamentals.csv
`symbol,available_date,total_borrowings,company_type,source`
- Financial filings are fetched from NSE Integrated Filing - Financials.
- Only consolidated XBRL filings are used; the public broadcast/revision date is the availability date, never the quarter-end date.
- The current balance-sheet context is used for the borrowings fact.
- An explicit `TotalBorrowings` fact is preferred. Otherwise, both current and non-current borrowings components must be present before summing.
- Missing, unrecognised or incomplete borrowings facts remain blank and are excluded for non-banks.
- Company type is derived from the issuer name in the NSE CM security master: names containing “Bank” are classified as BANK; other named issuers are NON_BANK. Blank names remain UNKNOWN and are excluded.
- All BANK rows are exempt regardless of borrowings. NBFCs are NON_BANK and must have exactly zero reported borrowings.
- `fundamentals_audit.csv` preserves the issuer name, classification source, filing date, quarter end, XBRL URL, fact tags and parsing status.

## Screener rules

- NSE F&O stock-option universe only.
- Weekly Wilder RSI(14) strictly greater than 60 and crossing above its 9-week SMA from below.
- Signal is calculated only when the stock has a bar on the as-of market session.
- Stop loss is the **previous completed week's low (Week-1)**, not the signal week's low.
- Entry is the next week's first trading session open.
- Fixed target is +7% from entry.
- Rank by highest weekly RSI, alphabetical symbol tie-break.
- Select up to 10; never pad to 7. Paper trading only.

## Manual run

```bash
python prepare_paper_watchlist_data.py \
  --archive-underlying nse-data/underlying.csv \
  --as-of 2026-12-04 \
  --out data

python paper_watchlist.py \
  --ohlc data/adjusted_daily_ohlc.csv \
  --fno data/fno_universe.csv \
  --fundamentals data/fundamentals.csv \
  --as-of 2026-12-04 \
  --limit 10 \
  --out paper-watchlist
```

The collector fails the workflow if the archived prices, required NSE bhavcopies, contract/security masters or Integrated Filing listing cannot be retrieved. Missing borrowings are not converted to zero. The workflow uploads the raw collection audit, input CSVs and final watchlist as a GitHub Actions artifact.


## Excel paper-trade journal

The workflow maintains a persistent workbook at `journal/paper-trade-journal.xlsx` and uploads a copy with each successful run. It contains:
- **Trade Ledger**: permanent master ledger. New Trade IDs are appended; existing manual buy/sell fields, notes, and status values are not overwritten.
- **Signal Register**: signal/filter audit rows are appended without duplicating identical rows.
- **Dashboard**: performance formulas are refreshed from the master ledger.
- **Rules & Methodology**: strategy definitions and calculation conventions.
- **Week YYYY-MM-DD**: a separate snapshot worksheet for each signal week. Re-running the same as-of date refreshes that week's snapshot rather than creating duplicate tabs.

The workflow commits the updated workbook back to the repository. Do not edit a downloaded artifact expecting the next run to import those edits; edit the committed `journal/paper-trade-journal.xlsx` in the repository (or replace that file with your edited master workbook) so the next run starts from the latest saved copy.

Each trade has a ₹25,000 budget. Shares are rounded down to whole shares using the actual buy price. Charges are entered separately so net P&L is not overstated. NSE sector lookups are best-effort; the sector audit is retained and unavailable sectors are labelled rather than guessed. The workbook is a paper-trading log only.
