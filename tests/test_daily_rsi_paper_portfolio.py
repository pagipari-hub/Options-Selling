import pandas as pd
import pytest

from backtest.daily_rsi_paper_portfolio import capitalise_trades, summarise


def test_sizes_whole_shares_and_keeps_unused_cash():
    trades = pd.DataFrame([
        {"symbol": "ABC", "entry_price": 123.0, "exit_price": 130.0, "status": "closed"},
        {"symbol": "XYZ", "entry_price": 2500.0, "exit_price": 2400.0, "status": "closed"},
    ])
    result = capitalise_trades(trades)
    assert result["shares"].tolist() == [8130, 400]
    assert result["capital_deployed"].tolist() == [999990.0, 1_000_000.0]
    assert result["entry_cash_remaining"].tolist() == [10.0, 0.0]
    assert result["gross_pnl"].tolist() == [56910.0, -40000.0]


def test_open_trade_is_not_falsely_marked_to_market():
    trades = pd.DataFrame([
        {"symbol": "ABC", "entry_price": 100.0, "status": "open_at_end_of_data"}
    ])
    result = capitalise_trades(trades)
    assert pd.isna(result.loc[0, "gross_pnl"])
    assert result.loc[0, "shares"] == 10_000


def test_rejects_bad_capital_and_prices():
    with pytest.raises(ValueError):
        capitalise_trades(pd.DataFrame([{"symbol": "ABC", "entry_price": 100, "status": "closed"}]), 0)
    with pytest.raises(ValueError):
        capitalise_trades(pd.DataFrame([{"symbol": "ABC", "entry_price": 0, "status": "closed"}]))


def test_summary_states_independent_sleeves():
    trades = pd.DataFrame([
        {"symbol": "ABC", "entry_price": 100.0, "exit_price": 105.0, "status": "closed"}
    ])
    portfolio = capitalise_trades(trades)
    summary = summarise(portfolio, 1_000_000)
    assert summary["gross_realised_pnl_inr_sum_of_sequential_trades"] == 50_000
    assert "not a single ₹10 lakh total portfolio" in summary["note"]
