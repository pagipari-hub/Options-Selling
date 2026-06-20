"""
NIFTY weekly options forward-test (paper trading) strategy runner.

Each run (triggered by GitHub Actions every 5 min during market hours):
1. Logs into Shoonya
2. Resolves ATM +-2 CE/PE strikes for the current weekly expiry
3. Fetches latest 5-min candles for each
4. Computes EMA5, EMA25, VWAP
5. Checks entry condition (EMA5 closes below VWAP, EMA25 above both) on
   whichever of CE/PE fires first
6. Manages any open paper position (SL = close above VWAP, target = 1:2 RR)
7. Logs simulated fills to trade_log.csv and persists state to state.json

NOTE: symbol resolution in shoonya_client.resolve_option_token() uses a
placeholder tradingsymbol format that has NOT yet been verified against real
Shoonya API output. Do not trust signals from this script until that's been
confirmed via 00_RUN_THIS_FIRST_test_login.py.
"""

import json
import os
import csv
import datetime as dt

import pandas as pd

import shoonya_client as sc

STATE_FILE = "state.json"
TRADE_LOG = "trade_log.csv"

LOT_SIZE = 75  # NIFTY lot size -- confirm current value before going live;
                # exchanges periodically revise this.


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {"open_position": None, "last_run": None}


def save_state(state):
    state["last_run"] = dt.datetime.now().isoformat()
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def log_trade(row: dict):
    file_exists = os.path.exists(TRADE_LOG)
    with open(TRADE_LOG, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=row.keys())
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def get_current_weekly_expiry():
    """
    Returns the date of the current weekly NIFTY expiry (Thursday, or
    Wednesday/whatever the exchange currently uses -- VERIFY current expiry
    day before going live, NSE has changed this before).
    """
    today = dt.date.today()
    # Thursday = weekday() 3
    days_ahead = (3 - today.weekday()) % 7
    expiry = today + dt.timedelta(days=days_ahead)
    return expiry


def get_atm_strike(spot_price, step=50):
    return round(spot_price / step) * step


def compute_indicators(candles):
    df = pd.DataFrame(candles)
    if df.empty or len(df) < 25:
        return None

    df["ema5"] = df["close"].ewm(span=5, adjust=False).mean()
    df["ema25"] = df["close"].ewm(span=25, adjust=False).mean()

    typical_price = (df["high"] + df["low"] + df["close"]) / 3
    df["cum_vol"] = df["volume"].cumsum()
    df["cum_tp_vol"] = (typical_price * df["volume"]).cumsum()
    df["vwap"] = df["cum_tp_vol"] / df["cum_vol"]

    return df


def check_entry_signal(df):
    """
    Entry condition: EMA5 closes below VWAP, with EMA25 above both.
    Returns True/False for the most recent closed candle.
    """
    if df is None or len(df) < 2:
        return False
    last = df.iloc[-1]
    return (
        last["ema5"] < last["vwap"]
        and last["ema25"] > last["ema5"]
        and last["ema25"] > last["vwap"]
    )


def compute_entry_price(trigger_candle):
    low = trigger_candle["low"]
    high = trigger_candle["high"]
    return low + 0.40 * (high - low)


def manage_open_position(state, df_for_symbol):
    """
    Checks SL/target for an existing paper position against the latest candle.
    SL: candle close above VWAP. Target: 1:2 RR from entry.
    """
    pos = state["open_position"]
    if pos is None:
        return state

    last = df_for_symbol.iloc[-1]

    sl_hit = last["close"] > last["vwap"]
    target_hit = last["close"] <= pos["target_price"]

    now_str = dt.datetime.now().isoformat()

    if sl_hit:
        log_trade({
            "time": now_str, "symbol": pos["symbol"], "action": "EXIT-SL",
            "price": last["close"], "qty": pos["qty"],
            "pnl": (pos["entry_price"] - last["close"]) * pos["qty"],
        })
        state["open_position"] = None
    elif target_hit:
        log_trade({
            "time": now_str, "symbol": pos["symbol"], "action": "EXIT-TARGET",
            "price": last["close"], "qty": pos["qty"],
            "pnl": (pos["entry_price"] - last["close"]) * pos["qty"],
        })
        state["open_position"] = None

    return state


def is_eod_squareoff_time():
    now = dt.datetime.now().time()
    return now >= dt.time(15, 20)


def main():
    state = load_state()
    api = sc.login()

    expiry = get_current_weekly_expiry()

    # TODO: replace with a real spot LTP fetch (e.g. api.get_quotes on the
    # NIFTY index token) once symbol/token format is confirmed.
    spot_price = 24400  # PLACEHOLDER -- wire up real spot fetch next.
    atm = get_atm_strike(spot_price)
    strikes_to_check = [atm - 100, atm - 50, atm, atm + 50, atm + 100]

    # If a position is already open, manage it first and skip new entries.
    if state["open_position"] is not None:
        pos = state["open_position"]
        token_info = sc.resolve_option_token(api, expiry, pos["strike"], pos["option_type"])
        if token_info:
            candles = sc.fetch_5min_candles(api, token_info["token"])
            df = compute_indicators(candles)
            if df is not None:
                state = manage_open_position(state, df)

        if is_eod_squareoff_time() and state["open_position"] is not None:
            pos = state["open_position"]
            log_trade({
                "time": dt.datetime.now().isoformat(), "symbol": pos["symbol"],
                "action": "EXIT-EOD", "price": None, "qty": pos["qty"], "pnl": None,
            })
            state["open_position"] = None

        save_state(state)
        return

    # No open position -- look for a new entry signal across CE/PE, ATM+-2.
    for strike in strikes_to_check:
        for opt_type in ["CE", "PE"]:
            token_info = sc.resolve_option_token(api, expiry, strike, opt_type)
            if not token_info:
                continue

            candles = sc.fetch_5min_candles(api, token_info["token"])
            df = compute_indicators(candles)
            if df is None:
                continue

            if check_entry_signal(df):
                trigger_candle = df.iloc[-1].to_dict()
                entry_price = compute_entry_price(trigger_candle)

                position = {
                    "symbol": token_info["tsym"],
                    "strike": strike,
                    "option_type": opt_type,
                    "entry_price": entry_price,
                    "qty": LOT_SIZE,
                    "target_price": entry_price - 2 * (trigger_candle["high"] - entry_price),
                    "entry_time": dt.datetime.now().isoformat(),
                }
                state["open_position"] = position

                log_trade({
                    "time": position["entry_time"], "symbol": position["symbol"],
                    "action": "ENTRY-SELL", "price": entry_price,
                    "qty": LOT_SIZE, "pnl": None,
                })

                save_state(state)
                print(f"PAPER ENTRY: SELL {position['symbol']} @ {entry_price}")
                return  # only one position at a time per the strategy

    save_state(state)
    print("No entry signal this run.")


if __name__ == "__main__":
    main()
