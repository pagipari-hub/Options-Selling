#!/usr/bin/env python3
"""Create an Excel paper-trade journal from the weekly RSI watchlist.

The workbook is generated as a workflow artifact and is intended for paper trades.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests
from openpyxl import Workbook, load_workbook
from openpyxl.formula.translate import Translator
from copy import copy
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo

CAPITAL_PER_TRADE = 25000
HEADERS = [
    "Trade ID", "Trade Status", "Stock Name", "Ticker", "Sector",
    "Signal Date", "Weekly RSI(14)", "RSI 9W SMA", "Week-1 Low",
    "Planned Entry Date", "Actual Buy Date", "Buy Price (₹)",
    "Capital Budget (₹)", "Shares", "Capital Deployed (₹)",
    "Unused Cash (₹)", "Target Price +7% (₹)", "Exit Date",
    "Exit Price (₹)", "Exit Reason", "Holding Days",
    "Gross P&L (₹)", "Trading Costs (₹)", "Net P&L (₹)",
    "Net Return %", "Nifty Return %", "Relative Return %",
    "Max Adverse Move %", "Max Favourable Move %", "Entry Check",
    "Notes", "Sector Lookup Status", "Company Type", "Total Borrowings (₹)", "Next Session Open (₹)",
]


def next_weekday(signal_date: pd.Timestamp) -> date:
    d = signal_date.date() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def lookup_nse_sectors(symbols: list[str]) -> tuple[dict[str, dict[str, str]], list[dict[str, str]]]:
    """Best-effort NSE issuer-sector lookup; unavailable values remain explicit."""
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nseindia.com/",
    })
    # Establish NSE cookies before requesting individual quote endpoints.
    try:
        session.get("https://www.nseindia.com/", timeout=20)
    except requests.RequestException:
        pass
    found: dict[str, dict[str, str]] = {}
    audit: list[dict[str, str]] = []
    for symbol in sorted(set(symbols)):
        row = {"symbol": symbol, "sector": "", "industry": "", "basicIndustry": "", "status": ""}
        try:
            response = session.get(
                "https://www.nseindia.com/api/quote-equity",
                params={"symbol": symbol}, timeout=20,
            )
            response.raise_for_status()
            payload = response.json()
            info = payload.get("industryInfo") or {}
            row.update({
                "sector": str(info.get("sector") or ""),
                "industry": str(info.get("industry") or ""),
                "basicIndustry": str(info.get("basicIndustry") or ""),
                "status": "ok" if info.get("sector") or info.get("industry") else "no_industry_info",
            })
        except Exception as exc:
            row["status"] = f"lookup_failed:{type(exc).__name__}"
        found[symbol] = row
        audit.append(row.copy())
    return found, audit


def _build_fresh_workbook(watchlist_path: str, universe_detail_path: str, audit_path: str, output_path: str) -> None:
    watch = pd.read_csv(watchlist_path)
    detail = pd.read_csv(universe_detail_path)
    audit = pd.read_csv(audit_path)

    if not watch.empty:
        if "symbol" not in detail.columns:
            raise ValueError("F&O universe detail must contain symbol")
        watch = watch.merge(detail, on="symbol", how="left", suffixes=("", "_master"))
        sector_map, sector_audit = lookup_nse_sectors(watch.symbol.astype(str).tolist())
        watch["sector"] = watch.symbol.map(lambda s: sector_map.get(str(s), {}).get("sector", ""))
        watch["industry"] = watch.symbol.map(lambda s: sector_map.get(str(s), {}).get("industry", ""))
        watch["basicIndustry"] = watch.symbol.map(lambda s: sector_map.get(str(s), {}).get("basicIndustry", ""))
        watch["sector_source_status"] = watch.symbol.map(lambda s: sector_map.get(str(s), {}).get("status", "unavailable"))
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(sector_audit).to_csv(Path(output_path).parent / "sector_lookup_audit.csv", index=False)
        watch.to_csv(Path(output_path).parent / "watchlist_with_company_metadata.csv", index=False)
    else:
        watch = pd.DataFrame(columns=["symbol"])

    wb = Workbook()
    ledger = wb.active
    ledger.title = "Trade Ledger"
    ledger.append(HEADERS)

    for idx, row in watch.iterrows():
        signal_date = pd.to_datetime(row.get("signal_week_end"), errors="coerce")
        planned_entry = next_weekday(signal_date) if pd.notna(signal_date) else None
        company_name = row.get("company_name", "")
        sector = row.get("sector")
        if pd.isna(sector) or not str(sector).strip():
            sector = row.get("industry")
        if pd.isna(sector) or not str(sector).strip():
            sector = row.get("basicIndustry")
        if pd.isna(company_name):
            company_name = ""
        if pd.isna(sector) or not str(sector).strip():
            sector = "UNVERIFIED - sector source unavailable"
        ticker = str(row.get("symbol", ""))
        trade_id = f"{signal_date.strftime('%Y%m%d') if pd.notna(signal_date) else 'SIGNAL'}-{ticker}"
        ledger.append([
            trade_id, "WATCHLIST", company_name, ticker, sector,
            signal_date.date() if pd.notna(signal_date) else None,
            row.get("weekly_rsi14"), row.get("weekly_rsi_sma9"), row.get("stop_week_low"),
            planned_entry, None, None, CAPITAL_PER_TRADE,
            None, None, None, None, None, None, None, None, None, None, None,
            None, None, None, None, None, None, None,
            row.get("sector_source_status", "not_checked"),
            row.get("company_type", "UNKNOWN"),
            row.get("total_borrowings"), None,
        ])

    # Formula columns are intentionally calculated in Excel so manual entry
    # updates the ledger immediately without running Python again.
    for r in range(2, ledger.max_row + 1):
        ledger[f"N{r}"] = f'=IF(OR(L{r}="",L{r}<=0),"",ROUNDDOWN(M{r}/L{r},0))'
        ledger[f"O{r}"] = f'=IF(N{r}="","",N{r}*L{r})'
        ledger[f"P{r}"] = f'=IF(O{r}="","",M{r}-O{r})'
        ledger[f"Q{r}"] = f'=IF(L{r}="","",L{r}*1.07)'
        ledger[f"U{r}"] = f'=IF(OR(K{r}="",R{r}=""),"",R{r}-K{r})'
        ledger[f"V{r}"] = f'=IF(OR(L{r}="",S{r}="",N{r}=""),"",(S{r}-L{r})*N{r})'
        ledger[f"X{r}"] = f'=IF(V{r}="","",V{r}-IF(W{r}="",0,W{r}))'
        ledger[f"Y{r}"] = f'=IF(OR(X{r}="",O{r}="",O{r}=0),"",X{r}/O{r})'
        ledger[f"AA{r}"] = f'=IF(OR(Y{r}="",Z{r}=""),"",Y{r}-Z{r})'
        ledger[f"AD{r}"] = f'=IF(AI{r}="","PENDING - opening price required",IF(AI{r}<=I{r},"SKIP - open at/below Week-1 low","OK"))'

    signal = wb.create_sheet("Signal Register")
    signal_headers = list(audit.columns)
    signal.append(signal_headers or ["No signals"])
    for row in audit.itertuples(index=False, name=None):
        signal.append(list(row))

    dash = wb.create_sheet("Dashboard")
    dash.append(["Paper Trading Performance Dashboard", "Value"])
    metrics = [
        ("Capital per trade (₹)", CAPITAL_PER_TRADE),
        ("Trades logged", "=COUNTA('Trade Ledger'!A2:A501)"),
        ("Closed trades", '=COUNTIF(\'Trade Ledger\'!B2:B501,"CLOSED")'),
        ("Open / active trades", '=COUNTIF(\'Trade Ledger\'!B2:B501,"OPEN")'),
        ("Winning closed trades", '=COUNTIFS(\'Trade Ledger\'!B2:B501,"CLOSED",\'Trade Ledger\'!X2:X501,">0")'),
        ("Losing closed trades", '=COUNTIFS(\'Trade Ledger\'!B2:B501,"CLOSED",\'Trade Ledger\'!X2:X501,"<0")'),
        ("Win rate", '=IFERROR(B6/B4,0)'),
        ("Total net P&L (₹)", "=SUM('Trade Ledger'!X2:X501)"),
        ("Average net return", '=IFERROR(AVERAGEIF(\'Trade Ledger\'!B2:B501,"CLOSED",\'Trade Ledger\'!Y2:Y501),0)'),
        ("Average holding days", '=IFERROR(AVERAGEIF(\'Trade Ledger\'!B2:B501,"CLOSED",\'Trade Ledger\'!U2:U501),0)'),
        ("Total trading costs (₹)", "=SUM('Trade Ledger'!W2:W501)"),
        ("Profit factor", '=IFERROR(SUMIF(\'Trade Ledger\'!X2:X501,">0",\'Trade Ledger\'!X2:X501)/ABS(SUMIF(\'Trade Ledger\'!X2:X501,"<0",\'Trade Ledger\'!X2:X501)),0)'),
    ]
    for metric in metrics:
        dash.append(list(metric))

    rules = wb.create_sheet("Rules & Methodology")
    methodology = [
        ["Rule", "Definition"],
        ["Universe", "NSE F&O stock-option underlyings only."],
        ["Financial filter", "All banks remain eligible regardless of borrowings. Non-banks including NBFCs require explicitly reported total borrowings = 0. Missing or unknown data is excluded."],
        ["Signal", "Completed weekly Wilder RSI(14) > 60 and crossing above its 9-week simple moving average from below."],
        ["Entry", "Next trading session open. Record actual date and price; do not assume the open before it occurs."],
        ["Capital", "₹25,000 budget per trade. Shares = floor(₹25,000 / actual buy price); never round shares up."],
        ["Target", "Fixed +7% from actual buy price."],
        ["Stop", "Previous completed week's low (Week-1). Skip if entry opens at or below this level."],
        ["Exit", "Record actual exit date, price and reason. Do not backfill assumed fills."],
        ["P&L", "Gross P&L = (exit price - buy price) × shares. Net P&L = gross P&L - all recorded trading costs."],
        ["Return", "Net P&L / actual capital deployed."],
        ["Benchmark", "Record Nifty 50 total/price return over the same holding dates consistently; note chosen series."],
        ["MFE / MAE", "Maximum favourable/adverse price movement during the holding period, measured from entry."],
        ["Data discipline", "Unknown sector remains explicitly unverified. Never infer missing values as zero."],
        ["Purpose", "Paper trading only. This workbook is a research log, not an order-placement system."],
    ]
    for row in methodology:
        rules.append(row)

    # Formatting
    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)
    for ws in wb.worksheets:
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        ws.row_dimensions[1].height = 32

    widths = {
        "A": 22, "B": 14, "C": 30, "D": 14, "E": 28, "F": 14, "G": 14,
        "H": 14, "I": 14, "J": 17, "K": 16, "L": 16, "M": 18, "N": 12,
        "O": 18, "P": 16, "Q": 18, "R": 14, "S": 16, "T": 16, "U": 14,
        "V": 16, "W": 18, "X": 16, "Y": 14, "Z": 14, "AA": 16,
        "AB": 18, "AC": 20, "AD": 34, "AE": 40,
    }
    for col, width in widths.items():
        ledger.column_dimensions[col].width = width
    ledger.column_dimensions["AF"].width = 22
    ledger.column_dimensions["AG"].width = 16
    ledger.column_dimensions["AH"].width = 22
    ledger.column_dimensions["AI"].width = 22
    for col in range(1, signal.max_column + 1):
        signal.column_dimensions[signal.cell(1, col).column_letter].width = 22
    dash.column_dimensions["A"].width = 34
    dash.column_dimensions["B"].width = 22
    rules.column_dimensions["A"].width = 24
    rules.column_dimensions["B"].width = 110
    for row in rules.iter_rows(min_row=2):
        row[1].alignment = Alignment(wrap_text=True, vertical="top")
    rules.freeze_panes = "A2"

    for r in range(2, ledger.max_row + 1):
        for col in ("F", "J", "K", "R"):
            ledger[f"{col}{r}"].number_format = "dd-mmm-yyyy"
        for col in ("L", "M", "O", "P", "Q", "S", "V", "W", "X", "AI"):
            ledger[f"{col}{r}"].number_format = '₹#,##0.00;[Red]-₹#,##0.00'
        for col in ("Y", "Z", "AA", "AB", "AC", "G", "H"):
            ledger[f"{col}{r}"].number_format = "0.00%"
        for col in ("G", "H"):
            ledger[f"{col}{r}"].number_format = "0.00"
        for col in ("I",):
            ledger[f"{col}{r}"].number_format = '₹#,##0.00'
    if ledger.max_row >= 2:
        status_validation = DataValidation(type="list", formula1='"WATCHLIST,OPEN,CLOSED,SKIPPED,CANCELLED"', allow_blank=True)
        exit_validation = DataValidation(type="list", formula1='"TARGET,STOP,TRAILING STOP,MANUAL,OTHER"', allow_blank=True)
        ledger.add_data_validation(status_validation)
        ledger.add_data_validation(exit_validation)
        status_validation.add(f"B2:B{max(501, ledger.max_row)}")
        exit_validation.add(f"T2:T{max(501, ledger.max_row)}")
        ledger.conditional_formatting.add(
            f"X2:X{max(501, ledger.max_row)}",
            CellIsRule(operator="greaterThan", formula=["0"], fill=PatternFill("solid", fgColor="E2F0D9")),
        )
        ledger.conditional_formatting.add(
            f"X2:X{max(501, ledger.max_row)}",
            CellIsRule(operator="lessThan", formula=["0"], fill=PatternFill("solid", fgColor="FCE4D6")),
        )
        table = Table(displayName="TradeLedger", ref=f"A1:AI{max(2, ledger.max_row)}")
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True, showColumnStripes=False)
        ledger.add_table(table)

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--watchlist", required=True)
    parser.add_argument("--universe-detail", required=True)
    parser.add_argument("--audit", required=True)
    parser.add_argument("--out", default="paper-watchlist/paper-trade-journal.xlsx")
    args = parser.parse_args()
    build_workbook(args.watchlist, args.universe_detail, args.audit, args.out)


def _copy_sheet_values(source, target):
    """Replace target contents with source contents, retaining workbook-level sheet identity."""
    for row in target.iter_rows():
        for cell in row:
            cell.value = None
    for row in source.iter_rows():
        for cell in row:
            dest = target.cell(row=cell.row, column=cell.column, value=cell.value)
            if cell.has_style:
                dest._style = copy(cell._style)
            if cell.number_format:
                dest.number_format = cell.number_format
            if cell.alignment:
                dest.alignment = copy(cell.alignment)
            if cell.protection:
                dest.protection = copy(cell.protection)
            if cell.hyperlink:
                dest._hyperlink = copy(cell.hyperlink)
            if cell.comment:
                dest.comment = copy(cell.comment)
    for key, dim in source.column_dimensions.items():
        target.column_dimensions[key].width = dim.width
        target.column_dimensions[key].hidden = dim.hidden
    for key, dim in source.row_dimensions.items():
        target.row_dimensions[key].height = dim.height
    target.freeze_panes = source.freeze_panes
    target.sheet_view.showGridLines = source.sheet_view.showGridLines
    target.auto_filter.ref = source.auto_filter.ref
    for validation in source.data_validations.dataValidation:
        target.add_data_validation(copy(validation))
    for rng in source.merged_cells.ranges:
        target.merge_cells(str(rng))


def _signal_as_of_date(watchlist_path: str, audit_path: str):
    dates = []
    for path in (watchlist_path, audit_path):
        frame = pd.read_csv(path)
        if "signal_week_end" in frame.columns:
            dates.extend(pd.to_datetime(frame["signal_week_end"], errors="coerce").dropna().tolist())
    return max(dates).date() if dates else None


def _make_week_sheet(wb, source_ledger, asof):
    name = f"Week {asof:%Y-%m-%d}"
    if name in wb.sheetnames:
        del wb[name]
    week = wb.create_sheet(name)
    for row in source_ledger.iter_rows(values_only=True):
        week.append(list(row))
    if source_ledger.max_row <= 1:
        week.append(["No eligible trades this week. See Signal Register for signal and filter decisions."])
    for cell in week[1]:
        if cell.column <= source_ledger.max_column:
            cell._style = copy(source_ledger.cell(1, cell.column)._style)
    week.freeze_panes = "A2"
    week.auto_filter.ref = week.dimensions
    return week


def build_workbook(watchlist_path: str, universe_detail_path: str, audit_path: str, output_path: str) -> None:
    """Append this run to the durable journal without overwriting user-entered trade data.

    A date-specific weekly sheet is refreshed idempotently; historical weekly sheets
    and existing Trade Ledger manual fields are retained.
    """
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not out.exists():
        _build_fresh_workbook(watchlist_path, universe_detail_path, audit_path, output_path)
        # First run also gets a dated snapshot tab.
        wb = load_workbook(out)
        ledger = wb["Trade Ledger"]
        asof = _signal_as_of_date(watchlist_path, audit_path)
        if asof:
            _make_week_sheet(wb, ledger, asof)
        wb.save(out)
        return

    # Build a clean staging workbook using the exact same data preparation and formulas.
    staging = out.with_name(out.stem + ".staging.xlsx")
    _build_fresh_workbook(watchlist_path, universe_detail_path, audit_path, str(staging))
    existing = load_workbook(out)
    fresh = load_workbook(staging, data_only=False)

    # Preserve the permanent master ledger and append only previously unseen Trade IDs.
    old_ledger = existing["Trade Ledger"]
    new_ledger = fresh["Trade Ledger"]

    # Add new trailing journal columns without shifting or overwriting user-entered fields.
    for col in range(old_ledger.max_column + 1, new_ledger.max_column + 1):
        source_header = new_ledger.cell(1, col)
        target_header = old_ledger.cell(1, col, source_header.value)
        if source_header.has_style:
            target_header._style = copy(source_header._style)
        target_header.number_format = source_header.number_format
    known_ids = {str(old_ledger.cell(r, 1).value) for r in range(2, old_ledger.max_row + 1) if old_ledger.cell(r, 1).value}
    for source_row in range(2, new_ledger.max_row + 1):
        trade_id = new_ledger.cell(source_row, 1).value
        if not trade_id or str(trade_id) in known_ids:
            continue
        dest_row = old_ledger.max_row + 1
        for col in range(1, new_ledger.max_column + 1):
            source = new_ledger.cell(source_row, col)
            dest = old_ledger.cell(dest_row, col, source.value)
            if isinstance(source.value, str) and source.value.startswith("="):
                dest.value = Translator(source.value, origin=source.coordinate).translate_formula(dest.coordinate)
            if source.has_style:
                dest._style = copy(source._style)
            dest.number_format = source.number_format
        known_ids.add(str(trade_id))

    # Keep the ledger's Excel table and validations covering appended records.
    if "TradeLedger" in old_ledger.tables:
        old_ledger.tables["TradeLedger"].ref = f"A1:AI{max(2, old_ledger.max_row)}"

    # Entry eligibility is determined by the next-session OPEN, not a later manual fill.
    for r in range(2, old_ledger.max_row + 1):
        old_ledger[f"AD{r}"] = (
            f'=IF(AI{r}="","PENDING - opening price required",'
            f'IF(AI{r}<=I{r},"SKIP - open at/below Week-1 low","OK"))'
        )
    for dv in old_ledger.data_validations.dataValidation:
        if str(dv.sqref).startswith("B2:"):
            dv.sqref = f"B2:B{max(501, old_ledger.max_row)}"
        elif str(dv.sqref).startswith("T2:"):
            dv.sqref = f"T2:T{max(501, old_ledger.max_row)}"

    # Append signal-audit rows without duplicating rows already recorded.
    old_signal = existing["Signal Register"]
    new_signal = fresh["Signal Register"]
    old_headers = [c.value for c in old_signal[1]]
    new_headers = [c.value for c in new_signal[1]]
    if old_headers == new_headers:
        seen = {tuple(old_signal.cell(r, c).value for c in range(1, old_signal.max_column + 1)) for r in range(2, old_signal.max_row + 1)}
        for vals in new_signal.iter_rows(min_row=2, values_only=True):
            row_values = tuple(vals)
            if row_values not in seen:
                old_signal.append(list(row_values))
                seen.add(row_values)

    # Create or refresh one date-specific worksheet. Re-running the same date is idempotent.
    asof = _signal_as_of_date(watchlist_path, audit_path)
    if asof:
        _make_week_sheet(existing, new_ledger, asof)

    # Refresh calculated dashboard and methodology, while retaining the user's ledger.
    for sheet_name in ("Dashboard", "Rules & Methodology"):
        if sheet_name in existing.sheetnames and sheet_name in fresh.sheetnames:
            _copy_sheet_values(fresh[sheet_name], existing[sheet_name])
    # Dashboard ranges cover the full practical journal capacity.
    dash = existing["Dashboard"]
    for row in range(1, dash.max_row + 1):
        for col in range(1, dash.max_column + 1):
            cell = dash.cell(row, col)
            if isinstance(cell.value, str) and "Trade Ledger" in cell.value:
                cell.value = cell.value.replace("501", "10001")

    existing.save(out)
    staging.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
