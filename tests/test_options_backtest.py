import pandas as pd
import pytest
from backtest.options_backtest import indicators, slip, monthly_expiry, spread_mark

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
    assert monthly_expiry(options,"ABC",d) == pd.Timestamp("2024-01-25")

def test_spread_mark_is_long_minus_short_and_slippage_per_leg():
    options = pd.DataFrame([
        {"symbol":"ABC","date":pd.Timestamp("2024-01-02"),"expiry":pd.Timestamp("2024-01-25"),
         "option_type":"C","strike":100,"close":5.0},
        {"symbol":"ABC","date":pd.Timestamp("2024-01-02"),"expiry":pd.Timestamp("2024-01-25"),
         "option_type":"C","strike":110,"close":2.0},
    ])
    mark, costs = spread_mark(options,"ABC",pd.Timestamp("2024-01-02"),
                              pd.Timestamp("2024-01-25"),"C",100,110)
    assert mark == 3.0
    assert costs == pytest.approx(0.4)
