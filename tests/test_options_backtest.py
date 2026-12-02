import pandas as pd
import pytest
from backtest.options_backtest import indicators, slip, monthly_expiry, spread_mark, exit_decision, prepare_options

def test_slippage_floor_and_percentage():
    assert slip(2.0) == 0.20
    assert slip(10.0) == 0.30

def test_prior_20_day_high_excludes_current_bar():
    dates = pd.date_range("2024-01-01", periods=22, freq="B")
    frame = pd.DataFrame({"date": dates, "high": range(100,122),
                          "low": range(80,102), "close": range(90,112)})
    result = indicators(frame)
    assert result.iloc[20].prior20high == 119
    assert result.iloc[20].prior20low == 80

def test_monthly_expiry_chooses_last_expiry_of_month():
    d = pd.Timestamp("2024-01-02")
    options = pd.DataFrame({
        "symbol":["ABC"]*3, "date":[d]*3,
        "expiry":pd.to_datetime(["2024-01-11","2024-01-18","2024-01-25"]),
    })
    indexed=prepare_options(options.assign(option_type="C",strike=100,open=1,high=1,low=1,close=1))
    assert monthly_expiry(indexed,d) == pd.Timestamp("2024-01-25")

def test_spread_mark_is_long_minus_short_and_slippage_per_leg():
    options = pd.DataFrame([
        {"symbol":"ABC","date":pd.Timestamp("2024-01-02"),"expiry":pd.Timestamp("2024-01-25"),
         "option_type":"C","strike":100,"close":5.0},
        {"symbol":"ABC","date":pd.Timestamp("2024-01-02"),"expiry":pd.Timestamp("2024-01-25"),
         "option_type":"C","strike":110,"close":2.0},
    ])
    indexed=prepare_options(options)
    mark, costs = spread_mark(indexed,pd.Timestamp("2024-01-02"),
                              pd.Timestamp("2024-01-25"),"C",100,110)
    assert mark == 3.0
    assert costs == pytest.approx(0.4)


def test_rsi_is_100_for_uninterrupted_rise():
    dates = pd.date_range("2024-01-01", periods=30, freq="B")
    values = list(range(100,130))
    frame = pd.DataFrame({"date":dates,"high":values,"low":values,"close":values})
    assert indicators(frame).iloc[-1].rsi14 == 100

def test_credit_level_break_has_priority_over_profit_target():
    trade = {"kind":"credit","entry_mark":10.0,"credit":10.0,"max_loss":90.0,
             "bull":True,"level":100.0}
    reason, _ = exit_decision(trade, 9.0, 0.0, 99.0, 15, 1)
    assert reason == "level_break"

def test_credit_stop_has_priority_over_level_break():
    trade = {"kind":"credit","entry_mark":10.0,"credit":10.0,"max_loss":90.0,
             "bull":True,"level":100.0}
    reason, _ = exit_decision(trade, -25.0, 0.0, 99.0, 15, 1)
    assert reason == "stop_loss"
