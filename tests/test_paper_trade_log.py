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
    assert wb.sheetnames == ["Trade Ledger", "Signal Register", "Dashboard", "Rules & Methodology"]
    ws = wb["Trade Ledger"]
    assert ws["C2"].value == "Test Company Limited"
    assert ws["D2"].value == "TESTCO"
    assert ws["E2"].value == "Industrials"
    assert ws["M2"].value == 25000
    assert ws["N2"].value == '=IF(OR(L2="",L2<=0),"",ROUNDDOWN(M2/L2,0))'
    assert ws["Q2"].value == '=IF(L2="","",L2*1.07)'
    assert ws["AD2"].value == '=IF(L2="","",IF(L2<=I2,"SKIP - entry at/below Week-1 low","OK"))'
