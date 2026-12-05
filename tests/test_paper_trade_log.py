import pandas as pd
from openpyxl import load_workbook

import paper_trade_log


def test_trade_journal_has_formulas_and_four_tabs(tmp_path, monkeypatch):
    watch = pd.DataFrame([{
        "symbol": "TESTCO",
        "signal_week_end": "2026-12-04",
        "weekly_rsi14": 65.5,
        "weekly_rsi_sma9": 61.2,
        "stop_week_low": 100.0,
        "company_type": "NON_BANK",
        "total_borrowings": 0,
    }])
    detail = pd.DataFrame([{
        "symbol": "TESTCO",
        "company_name": "Test Company Limited",
        "company_type": "NON_BANK",
    }])
    audit = pd.DataFrame([{"symbol": "TESTCO", "selection_status": "selected"}])
    watch_path = tmp_path / "watch.csv"
    detail_path = tmp_path / "detail.csv"
    audit_path = tmp_path / "audit.csv"
    output_path = tmp_path / "paper-trade-journal.xlsx"
    watch.to_csv(watch_path, index=False)
    detail.to_csv(detail_path, index=False)
    audit.to_csv(audit_path, index=False)

    monkeypatch.setattr(
        paper_trade_log,
        "lookup_nse_sectors",
        lambda symbols: (
            {"TESTCO": {"sector": "Industrials", "industry": "Test", "basicIndustry": "Test", "status": "ok"}},
            [{"symbol": "TESTCO", "sector": "Industrials", "status": "ok"}],
        ),
    )
    paper_trade_log.build_workbook(
        str(watch_path), str(detail_path), str(audit_path), str(output_path)
    )

    wb = load_workbook(output_path, data_only=False)
    assert wb.sheetnames == ["Trade Ledger", "Signal Register", "Dashboard", "Rules & Methodology", "Week 2026-12-04"]
    ws = wb["Trade Ledger"]
    assert ws["C2"].value == "Test Company Limited"
    assert ws["D2"].value == "TESTCO"
    assert ws["E2"].value == "Industrials"
    assert ws["M2"].value == 25000
    assert ws["N2"].value == '=IF(OR(L2="",L2<=0),"",ROUNDDOWN(M2/L2,0))'
    assert ws["Q2"].value == '=IF(L2="","",L2*1.07)'
    assert ws["AI1"].value == "Next Session Open (₹)"
    assert ws["AD2"].value == '=IF(AI2="","PENDING - opening price required",IF(AI2<=I2,"SKIP - open at/below Week-1 low","OK"))'



def test_journal_appends_new_week_and_preserves_manual_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(
        paper_trade_log,
        "lookup_nse_sectors",
        lambda symbols: (
            {s: {"sector": "Industrials", "industry": "", "basicIndustry": "", "status": "ok"} for s in symbols},
            [{"symbol": s, "sector": "Industrials", "status": "ok"} for s in symbols],
        ),
    )

    def write_run(tag, symbol, signal_date):
        watch = pd.DataFrame([{
            "symbol": symbol, "signal_week_end": signal_date,
            "weekly_rsi14": 66.0, "weekly_rsi_sma9": 62.0,
            "stop_week_low": 100.0, "company_type": "NON_BANK",
            "total_borrowings": 0,
        }])
        detail = pd.DataFrame([{
            "symbol": symbol, "company_name": f"{symbol} Limited",
            "company_type": "NON_BANK",
        }])
        audit = pd.DataFrame([{"symbol": symbol, "selection_status": "selected"}])
        paths = [tmp_path / f"{tag}_{name}.csv" for name in ("watch", "detail", "audit")]
        for frame, path in zip((watch, detail, audit), paths):
            frame.to_csv(path, index=False)
        return paths

    output = tmp_path / "journal.xlsx"
    first = write_run("first", "TESTCO", "2026-12-04")
    paper_trade_log.build_workbook(*(str(p) for p in first), str(output))

    wb = load_workbook(output)
    ledger = wb["Trade Ledger"]
    ledger["B2"] = "OPEN"
    ledger["K2"] = pd.Timestamp("2026-12-07").to_pydatetime()
    ledger["L2"] = 125.50
    ledger["AE2"] = "Manually entered trade note"
    wb.save(output)

    second = write_run("second", "NEXTCO", "2026-12-11")
    paper_trade_log.build_workbook(*(str(p) for p in second), str(output))

    wb = load_workbook(output, data_only=False)
    ledger = wb["Trade Ledger"]
    assert ledger.max_row == 3
    assert ledger["A2"].value == "20261204-TESTCO"
    assert ledger["B2"].value == "OPEN"
    assert ledger["L2"].value == 125.50
    assert ledger["AE2"].value == "Manually entered trade note"
    assert ledger["A3"].value == "20261211-NEXTCO"
    assert ledger["N3"].value.startswith("=IF(")
    assert "Week 2026-12-04" in wb.sheetnames
    assert "Week 2026-12-11" in wb.sheetnames

