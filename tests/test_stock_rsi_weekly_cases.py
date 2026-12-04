import pandas as pd

from backtest.stock_rsi_weekly_cases import (
    make_weekly_bars, run_fixed_target, run_weekly_trail, prepare_daily
)


def _daily(rows):
    frame = pd.DataFrame(rows, columns=["date", "symbol", "open", "high", "low", "close"])
    frame["date"] = pd.to_datetime(frame["date"])
    return prepare_daily(frame)


def test_weekly_bars_use_first_open_last_close_and_extreme_high_low():
    daily = _daily([
        ("2024-01-01", "ABC", 100, 105, 98, 103),
        ("2024-01-02", "ABC", 103, 110, 101, 108),
        ("2024-01-05", "ABC", 108, 112, 106, 111),
    ])
    weekly = make_weekly_bars(daily)
    assert len(weekly) == 1
    assert weekly.iloc[0].open == 100
    assert weekly.iloc[0].high == 112
    assert weekly.iloc[0].low == 98
    assert weekly.iloc[0].close == 111
    assert weekly.iloc[0].first_date == pd.Timestamp("2024-01-01")
    assert weekly.iloc[0].last_date == pd.Timestamp("2024-01-05")


def test_fixed_target_gap_up_fills_at_open_and_does_not_reenter_same_week():
    daily = _daily([
        ("2024-01-01", "ABC", 100, 101, 99, 100),
        ("2024-01-08", "ABC", 100, 101, 99, 100),
        ("2024-01-09", "ABC", 106, 108, 105, 107),
        ("2024-01-15", "ABC", 108, 109, 107, 108),
    ])
    weekly = make_weekly_bars(daily)
    # Inject a confirmed signal on the first week.
    weekly.loc[0, "entry_signal"] = True
    eligible = {("ABC", "2024-01-08"), ("ABC", "2024-01-15")}
    trades = run_fixed_target(daily, weekly, eligible, 5.0)
    assert len(trades) == 1
    assert trades.iloc[0].exit_reason == "TARGET_GAP"
    assert trades.iloc[0].exit_price == 106


def test_trailing_case_uses_prior_week_low_and_activates_after_two_percent():
    daily = _daily([
        ("2024-01-01", "ABC", 100, 103, 95, 101),
        ("2024-01-08", "ABC", 100, 103, 99, 102),
        ("2024-01-09", "ABC", 102, 104, 101, 103),
        ("2024-01-15", "ABC", 104, 105, 102, 103),
        ("2024-01-16", "ABC", 103, 104, 100, 101),
    ])
    weekly = make_weekly_bars(daily)
    weekly.loc[0, "entry_signal"] = True
    eligible = {("ABC", "2024-01-08")}
    trades = run_weekly_trail(daily, weekly, eligible)
    assert len(trades) == 1
    assert trades.iloc[0].initial_stop == 95
    assert bool(trades.iloc[0].trail_activated)
    assert trades.iloc[0].trail_activation_date == "2024-01-08"


def test_no_weekly_signal_means_no_trades():
    daily = _daily([
        ("2024-01-01", "ABC", 100, 101, 99, 100),
        ("2024-01-08", "ABC", 100, 101, 99, 100),
    ])
    weekly = make_weekly_bars(daily)
    trades = run_fixed_target(daily, weekly, {("ABC", "2024-01-08")}, 5.0)
    assert trades.empty



def test_fresh_signal_on_exit_week_can_enter_following_week():
    daily = _daily([
        ("2024-01-01", "ABC", 100, 101, 99, 100),
        ("2024-01-08", "ABC", 100, 101, 99, 100),
        ("2024-01-09", "ABC", 106, 108, 105, 107),
        ("2024-01-15", "ABC", 108, 109, 107, 108),
    ])
    weekly = make_weekly_bars(daily)
    weekly.loc[0, "entry_signal"] = True
    weekly.loc[1, "entry_signal"] = True
    eligible = {("ABC", "2024-01-08"), ("ABC", "2024-01-15")}
    trades = run_fixed_target(daily, weekly, eligible, 5.0)
    assert len(trades) == 2
    assert trades.iloc[0].exit_date == "2024-01-09"
    assert trades.iloc[1].entry_date == "2024-01-15"
    assert trades.iloc[1].status == "open_at_end_of_data"


def test_trailing_case_can_reenter_after_exit_week_signal():
    daily = _daily([
        ("2024-01-01", "ABC", 100, 101, 95, 100),
        ("2024-01-08", "ABC", 100, 101, 99, 100),
        ("2024-01-09", "ABC", 94, 96, 93, 95),
        ("2024-01-15", "ABC", 97, 99, 96, 98),
    ])
    weekly = make_weekly_bars(daily)
    weekly.loc[0, "entry_signal"] = True
    weekly.loc[1, "entry_signal"] = True
    eligible = {("ABC", "2024-01-08"), ("ABC", "2024-01-15")}
    trades = run_weekly_trail(daily, weekly, eligible)
    assert len(trades) == 2
    assert trades.iloc[0].exit_reason == "INITIAL_PREVIOUS_WEEK_LOW"
    assert trades.iloc[0].exit_date == "2024-01-09"
    assert trades.iloc[1].entry_date == "2024-01-15"


def test_fixed_target_hit_rate_uses_all_eligible_trades_including_open_positions():
    from backtest.stock_rsi_weekly_cases import summarize_case

    trades = pd.DataFrame([
        {"status": "closed", "return_pct": 5.0, "holding_sessions": 10,
         "entry_date": "2024-01-01", "exit_reason": "TARGET", "target_pct": 5.0,
         "eligible_for_summary": True},
        {"status": "open_at_end_of_data", "return_pct": None, "holding_sessions": 20,
         "entry_date": "2024-02-01", "exit_reason": "OPEN_AT_END", "target_pct": 5.0,
         "eligible_for_summary": True},
        {"status": "closed", "return_pct": 5.0, "holding_sessions": 10,
         "entry_date": "2024-03-01", "exit_reason": "TARGET", "target_pct": 5.0,
         "eligible_for_summary": False},
    ])
    summary = summarize_case(trades, "fixed_5pct")
    assert summary["eligible_trades_including_open"] == 2
    assert summary["target_hits"] == 1
    assert summary["target_hit_rate_pct_of_eligible_trades"] == 50.0


def test_trailing_case_skips_entry_when_initial_stop_was_already_breached():
    daily = _daily([
        ("2024-01-01", "ABC", 100, 101, 95, 100),
        ("2024-01-08", "ABC", 94, 96, 93, 95),
        ("2024-01-15", "ABC", 97, 99, 96, 98),
    ])
    weekly = make_weekly_bars(daily)
    weekly.loc[0, "entry_signal"] = True
    eligible = {("ABC", "2024-01-08")}
    trades = run_weekly_trail(daily, weekly, eligible)
    assert len(trades) == 1
    assert trades.iloc[0].status == "skipped_at_entry_stop_breached"
    assert trades.iloc[0].exit_reason == "STOP_ALREADY_BREACHED_AT_ENTRY"
