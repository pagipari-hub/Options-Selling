import pandas as pd
import pytest

from paper_watchlist import build_watchlist


def make_inputs(symbol="ABC", rsi_setup=True):
    dates = pd.bdate_range("2025-01-06", periods=180)
    # A smooth rising series followed by a final acceleration creates a
    # deterministic high weekly RSI; test focuses on universe/filter mechanics.
    close = [100 + i * 0.15 for i in range(len(dates))]
    if rsi_setup:
        close[-10:] = [close[-11] - 1, close[-10] - 2, close[-9] - 3,
                       close[-8] - 2, close[-7] - 1, close[-6] + 1,
                       close[-5] + 3, close[-4] + 5, close[-3] + 8,
                       close[-2] + 12]
    ohlc = pd.DataFrame({
        "date": dates, "symbol": symbol,
        "open": close, "high": [x + 1 for x in close],
        "low": [x - 1 for x in close], "close": close,
    })
    fno = pd.DataFrame({"symbol": [symbol], "snapshot_date": ["2025-09-05"]})
    fundamentals = pd.DataFrame({
        "symbol": [symbol], "available_date": ["2025-08-15"],
        "total_borrowings": [0], "company_type": ["NON_BANK"],
    })
    return ohlc, fno, fundamentals


def test_rejects_non_fno_and_nonzero_borrowings():
    ohlc, fno, fundamentals = make_inputs()
    fno.loc[0, "symbol"] = "OTHER"
    selected, audit, universe = build_watchlist(ohlc, fno, fundamentals, "2025-09-05")
    assert selected.empty
    assert len(universe) == 1


def test_rejects_nonzero_borrowings():
    ohlc, fno, fundamentals = make_inputs()
    fundamentals.loc[0, "total_borrowings"] = 1
    selected, audit, universe = build_watchlist(ohlc, fno, fundamentals, "2025-09-05")
    assert selected.empty
    assert universe.iloc[0].universe_status == "has_borrowings"


def test_rejects_future_fundamental_information():
    ohlc, fno, fundamentals = make_inputs()
    fundamentals.loc[0, "available_date"] = "2025-09-06"
    selected, audit, universe = build_watchlist(ohlc, fno, fundamentals, "2025-09-05")
    assert selected.empty
    assert universe.iloc[0].universe_status == "unknown_company_type"


def test_rejects_stale_fno_snapshot():
    ohlc, fno, fundamentals = make_inputs()
    with pytest.raises(ValueError, match="stale"):
        build_watchlist(ohlc, fno, fundamentals, "2025-09-20")


def test_maximum_batch_is_ten_and_does_not_pad():
    ohlc, fno, fundamentals = make_inputs()
    selected, _, _ = build_watchlist(ohlc, fno, fundamentals, "2025-09-05", limit=10, min_batch=7)
    assert len(selected) <= 10
    assert selected.empty or selected["rank"].tolist() == list(range(1, len(selected) + 1))



def test_banks_are_retained_even_with_borrowings():
    ohlc, fno, fundamentals = make_inputs()
    fundamentals.loc[0, "total_borrowings"] = 500
    fundamentals.loc[0, "company_type"] = "BANK"
    selected, audit, universe = build_watchlist(ohlc, fno, fundamentals, "2025-09-05")
    assert universe.iloc[0].universe_status == "eligible_bank_exempt"
    assert universe.iloc[0].debt_filter_status == "bank_exempt"
    assert bool(universe.iloc[0].is_bank)


def test_bank_does_not_require_zero_borrowings_value():
    ohlc, fno, fundamentals = make_inputs()
    fundamentals.loc[0, "total_borrowings"] = float("nan")
    fundamentals.loc[0, "company_type"] = "BANK"
    selected, audit, universe = build_watchlist(ohlc, fno, fundamentals, "2025-09-05")
    assert universe.iloc[0].universe_status == "eligible_bank_exempt"



def test_stop_uses_previous_completed_week_low(monkeypatch):
    ohlc, fno, fundamentals = make_inputs()
    def forced_rsi(close, period=14):
        values = pd.Series(50.0, index=close.index)
        values.iloc[-1] = 70.0
        return values
    monkeypatch.setattr("paper_watchlist.rsi_wilder", forced_rsi)

    selected, audit, universe = build_watchlist(
        ohlc, fno, fundamentals, "2025-09-05"
    )

    assert len(selected) == 1
    signal_week = ohlc.loc[ohlc.date.le(pd.Timestamp("2025-09-05")), "date"].dt.to_period("W-FRI").max()
    previous_week = signal_week - 1
    expected_low = ohlc.loc[
        ohlc["date"].dt.to_period("W-FRI").eq(previous_week), "low"
    ].min()
    assert selected.iloc[0]["stop_week_low"] == pytest.approx(expected_low)
    assert selected.iloc[0]["stop_loss_reference"] == "previous_completed_week_low"
    assert selected.iloc[0]["stop_week_end"] < selected.iloc[0]["signal_week_end"]


def test_rejects_symbol_without_as_of_session_bar(monkeypatch):
    ohlc, fno, fundamentals = make_inputs()
    # Retain another symbol with a current-session bar so the market-wide
    # dataset is fresh, while ABC itself is stale.
    stale = ohlc.loc[ohlc.date.lt(pd.Timestamp("2025-09-05"))].copy()
    current = ohlc.copy()
    current["symbol"] = "XYZ"
    prices = pd.concat([stale, current], ignore_index=True)
    fno = pd.DataFrame({
        "symbol": ["ABC", "XYZ"],
        "snapshot_date": ["2025-09-05", "2025-09-05"],
    })
    fundamentals = pd.concat([
        fundamentals,
        fundamentals.assign(symbol="XYZ"),
    ], ignore_index=True)
    def forced_rsi(close, period=14):
        values = pd.Series(50.0, index=close.index)
        values.iloc[-1] = 70.0
        return values
    monkeypatch.setattr("paper_watchlist.rsi_wilder", forced_rsi)

    selected, audit, universe = build_watchlist(
        prices, fno, fundamentals, "2025-09-05"
    )

    assert "XYZ" in set(selected["symbol"])
    assert "ABC" not in set(selected["symbol"])



def test_unknown_company_type_is_not_assumed_non_bank_even_if_borrowings_zero():
    ohlc, fno, fundamentals = make_inputs()
    fundamentals.loc[0, "company_type"] = "UNKNOWN"
    selected, audit, universe = build_watchlist(
        ohlc, fno, fundamentals, "2025-09-05"
    )
    assert selected.empty
    assert universe.iloc[0].universe_status == "unknown_company_type"

def test_logs_rsi_cross_below_60_with_explicit_rejection(monkeypatch):
    ohlc, fno, fundamentals = make_inputs()

    def forced_rsi(close, period=14):
        values = pd.Series(50.0, index=close.index)
        values.iloc[-1] = 55.0
        return values

    monkeypatch.setattr("paper_watchlist.rsi_wilder", forced_rsi)
    selected, audit, _ = build_watchlist(ohlc, fno, fundamentals, "2025-09-05")

    assert selected.empty
    assert len(audit) == 1
    row = audit.iloc[0]
    assert row["symbol"] == "ABC"
    assert row["rsi_above_60"] == False
    assert row["rsi_rule_status"] == "reject_rsi_not_above_60"
    assert row["selection_status"] == "rejected_rsi_threshold"
    assert "not strictly greater than 60" in row["rejection_reason"]

