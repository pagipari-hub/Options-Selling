import pandas as pd

from backtest.stock_rsi_backtest import rsi_wilder, signal_columns


def test_rsi_is_100_for_uninterrupted_rise():
    close = pd.Series(range(100, 130), dtype=float)
    assert rsi_wilder(close).iloc[-1] == 100


def test_rsi_is_50_for_flat_series():
    close = pd.Series([100.0] * 30)
    assert rsi_wilder(close).iloc[-1] == 50


def test_entry_is_cross_above_nine_day_rsi_average_not_persisting_above():
    rsi = pd.Series([50.0] * 9 + [60.0, 61.0, 62.0])
    signals = signal_columns(rsi)
    assert bool(signals.entry_signal.iloc[9])
    assert not bool(signals.entry_signal.iloc[10])
    assert not bool(signals.entry_signal.iloc[11])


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
