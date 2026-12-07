import pandas as pd

from backtest.stock_rsi_backtest import rsi_wilder, signal_columns


def test_rsi_is_100_for_uninterrupted_rise():
    close = pd.Series(range(100, 130), dtype=float)
    assert rsi_wilder(close).iloc[-1] == 100


def test_rsi_is_50_for_flat_series():
    close = pd.Series([100.0] * 30)
    assert rsi_wilder(close).iloc[-1] == 50


def test_entry_is_cross_above_nine_day_rsi_average_not_persisting_above():
    rsi = pd.Series([50.0] * 9 + [61.0, 62.0, 63.0])
    signals = signal_columns(rsi)
    assert bool(signals.entry_signal.iloc[9])
    assert not bool(signals.entry_signal.iloc[10])
    assert not bool(signals.entry_signal.iloc[11])



def test_entry_cross_with_rsi_below_60_is_rejected():
    # A fresh cross occurs at index 9, but RSI is only 58.
    rsi = pd.Series([50.0] * 9 + [58.0, 61.0, 62.0])
    signals = signal_columns(rsi)
    assert not bool(signals.entry_signal.iloc[9])


def test_entry_cross_with_rsi_above_60_is_accepted():
    # A fresh cross occurs at index 9 and RSI is strictly above 60.
    rsi = pd.Series([50.0] * 9 + [61.0, 62.0, 63.0])
    signals = signal_columns(rsi)
    assert bool(signals.entry_signal.iloc[9])


def test_rsi_above_60_without_fresh_average_crossover_is_rejected():
    # RSI is already above its rolling average before the final observation.
    rsi = pd.Series([50.0] * 9 + [61.0, 62.0, 63.0, 64.0])
    signals = signal_columns(rsi)
    assert bool(signals.entry_signal.iloc[9])
    assert not bool(signals.entry_signal.iloc[10])
    assert not bool(signals.entry_signal.iloc[11])


def test_rsi_exactly_60_does_not_pass_strict_entry_filter():
    # Build a valid average crossover at exactly 60; threshold is strictly > 60.
    rsi = pd.Series([50.0] * 9 + [60.0, 61.0, 62.0])
    signals = signal_columns(rsi)
    assert not bool(signals.entry_signal.iloc[9])

def test_exit_requires_crossing_down_through_65():
    rsi = pd.Series([60.0, 66.0, 67.0, 64.0, 63.0, 62.0])
    signals = signal_columns(rsi)
    assert bool(signals.exit_signal.iloc[3])
    assert not bool(signals.exit_signal.iloc[4])
    assert not bool(signals.exit_signal.iloc[5])


def test_rsi_average_requires_nine_valid_rsi_observations():
    rsi = pd.Series([50.0] * 8 + [60.0])
    signals = signal_columns(rsi)
    assert pd.isna(signals.rsi_sma9.iloc[7])
    assert signals.rsi_sma9.iloc[8] == 460.0 / 9.0


from backtest.nse_corporate_actions import apply_price_adjustments, parse_action_factor


def test_parse_bonus_ratio():
    kind, factor, _ = parse_action_factor("Bonus 1:1")
    assert kind == "bonus"
    assert factor == 2.0


def test_parse_split_face_value():
    kind, factor, _ = parse_action_factor("Sub-division of equity shares from face value Rs. 10/- to Rs. 2/-")
    assert kind == "split"
    assert factor == 5.0


def test_parse_consolidation_face_value():
    kind, factor, _ = parse_action_factor("Consolidation from face value Rs. 2/- to Rs. 10/-")
    assert kind == "consolidation"
    assert factor == 0.2


def test_apply_action_only_to_pre_ex_date_rows_and_preserve_raw_prices():
    prices = pd.DataFrame({
        "date": pd.to_datetime(["2020-01-01", "2020-02-01", "2020-03-01"]),
        "symbol": ["ABC"] * 3,
        "open": [100.0, 50.0, 50.0],
        "high": [110.0, 55.0, 55.0],
        "low": [90.0, 45.0, 45.0],
        "close": [100.0, 50.0, 50.0],
    })
    actions = pd.DataFrame([{
        "symbol": "ABC", "series": "EQ", "ex_date": pd.Timestamp("2020-02-01"),
        "action_type": "split", "share_factor": 2.0, "parse_status": "parsed",
    }])
    adjusted, _ = apply_price_adjustments(prices, actions)
    assert adjusted["close"].tolist() == [100.0, 50.0, 50.0]
    assert adjusted["adj_close"].tolist() == [50.0, 50.0, 50.0]
    assert adjusted["adj_open"].tolist() == [50.0, 50.0, 50.0]


def test_multiple_actions_compound():
    prices = pd.DataFrame({
        "date": pd.to_datetime(["2019-01-01", "2020-01-01", "2021-01-01"]),
        "symbol": ["ABC"] * 3,
        "open": [100.0, 100.0, 100.0], "high": [100.0] * 3,
        "low": [100.0] * 3, "close": [100.0] * 3,
    })
    actions = pd.DataFrame([
        {"symbol": "ABC", "series": "EQ", "ex_date": pd.Timestamp("2020-01-01"),
         "action_type": "split", "share_factor": 2.0, "parse_status": "parsed"},
        {"symbol": "ABC", "series": "EQ", "ex_date": pd.Timestamp("2021-01-01"),
         "action_type": "bonus", "share_factor": 2.0, "parse_status": "parsed"},
    ])
    adjusted, _ = apply_price_adjustments(prices, actions)
    assert adjusted["adj_close"].tolist() == [25.0, 50.0, 100.0]


from backtest.nse_corporate_actions import _normalize_mirror_action


def test_normalize_mirror_structured_bonus_action():
    action = _normalize_mirror_action({
        "symbol": "ABC", "type": "bonus", "ratio_num": 1, "ratio_den": 1,
        "ex_date": "2022-01-01", "raw_subject": "Bonus 1:1",
    })
    assert action["share_factor"] == 2.0
    assert action["action_type"] == "bonus"
    assert action["source_provider"] == "TejHQ mirror of NSE corporate-action feed"


def test_normalize_mirror_excludes_demerger_from_price_scaling():
    action = _normalize_mirror_action({
        "symbol": "ABC", "type": "demerger", "ex_date": "2022-01-01",
        "raw_subject": "Demerger",
    })
    assert action["share_factor"] is None
    assert action["parse_status"].startswith("excluded")


from backtest.stock_rsi_backtest import flag_trades_crossing_unresolved_actions, summarize


def test_trade_spanning_demerger_is_flagged_but_retained():
    trades = pd.DataFrame([{
        "symbol": "ABFRL", "entry_date": "2025-04-29", "exit_date": "2025-09-11",
        "return_pct": -67.5, "holding_sessions": 90, "status": "closed",
    }])
    actions = pd.DataFrame([{
        "symbol": "ABFRL", "ex_date": "2025-05-22", "action_type": "demerger",
        "subject": "Demerger",
    }])
    flagged = flag_trades_crossing_unresolved_actions(trades, actions, pd.Timestamp("2026-12-01"))
    assert len(flagged) == 1
    assert not bool(flagged.iloc[0].eligible_for_summary)
    assert "demerger" in flagged.iloc[0].corporate_action_review


def test_trade_ending_before_demerger_is_not_flagged():
    trades = pd.DataFrame([{
        "symbol": "ABFRL", "entry_date": "2025-01-01", "exit_date": "2025-05-20",
        "return_pct": 2.0, "holding_sessions": 20, "status": "closed",
    }])
    actions = pd.DataFrame([{
        "symbol": "ABFRL", "ex_date": "2025-05-22", "action_type": "demerger",
        "subject": "Demerger",
    }])
    flagged = flag_trades_crossing_unresolved_actions(trades, actions, pd.Timestamp("2026-12-01"))
    assert bool(flagged.iloc[0].eligible_for_summary)


def test_summary_excludes_flagged_trade_from_headline_metrics():
    trades = pd.DataFrame([
        {"symbol": "ABC", "status": "closed", "return_pct": 10.0, "holding_sessions": 10,
         "entry_date": "2020-01-01", "eligible_for_summary": True},
        {"symbol": "XYZ", "status": "closed", "return_pct": -80.0, "holding_sessions": 10,
         "entry_date": "2020-01-01", "eligible_for_summary": False},
    ])
    summary = summarize(trades)
    assert summary["closed_trades_total"] == 2
    assert summary["closed_trades_excluded_corporate_action_review"] == 1
    assert summary["closed_trades"] == 1
    assert summary["average_return_pct"] == 10.0


from backtest.stock_rsi_targets import add_52w_high_zone


def test_52w_high_zone_requires_full_lookback_and_uses_ten_percent_band():
    dates = pd.bdate_range("2024-01-01", periods=253)
    frame = pd.DataFrame({
        "date": dates,
        "high": [100.0] * 252 + [110.0],
        "close": [90.0] * 251 + [89.99, 99.0],
    })
    result = add_52w_high_zone(frame, lookback=252, proximity=0.10)
    assert pd.isna(result.high_52w.iloc[250])
    assert result.high_52w.iloc[251] == 100.0
    assert not bool(result.within_10pct_of_52w_high.iloc[251])
    assert result.within_10pct_of_52w_high.iloc[252]


def test_52w_high_zone_boundary_is_inclusive():
    dates = pd.bdate_range("2024-01-01", periods=252)
    frame = pd.DataFrame({"date": dates, "high": [100.0] * 252, "close": [90.0] * 252})
    result = add_52w_high_zone(frame, lookback=252, proximity=0.10)
    assert bool(result.within_10pct_of_52w_high.iloc[-1])
