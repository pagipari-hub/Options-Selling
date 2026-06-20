"""
Shoonya (Finvasia) API client wrapper for the NIFTY weekly options forward-test bot.

Handles:
- Login via TOTP
- Resolving NIFTY weekly option strikes -> Shoonya trading symbol & token
- Fetching 5-min OHLC candles for a given option
- (Paper mode) simulating order fills -- no real place_order call yet

Credentials are read from environment variables (set as GitHub Secrets):
  SHOONYA_USERID
  SHOONYA_PASSWORD
  SHOONYA_TOTP_SECRET   (the base32 secret used to GENERATE the TOTP code,
                          NOT a fixed 6-digit code)
  SHOONYA_VENDOR_CODE
  SHOONYA_API_SECRET    (app_key)
  SHOONYA_IMEI           (any fixed string is fine, e.g. "abc123")
"""

import os
import sys
import datetime as dt
import pyotp
from NorenRestApiPy.NorenApi import NorenApi


class ShoonyaApiPy(NorenApi):
    def __init__(self):
        NorenApi.__init__(
            self,
            host="https://api.shoonya.com/NorenWClientTP/",
            websocket="wss://api.shoonya.com/NorenWSTP/",
            eodhost="https://api.shoonya.com/chartApi/getdata/",
        )


def login():
    """Logs into Shoonya using TOTP and returns an authenticated api object."""
    userid = os.environ["SHOONYA_USERID"]
    password = os.environ["SHOONYA_PASSWORD"]
    totp_secret = os.environ["SHOONYA_TOTP_SECRET"]
    vendor_code = os.environ["SHOONYA_VENDOR_CODE"]
    api_secret = os.environ["SHOONYA_API_SECRET"]
    imei = os.environ.get("SHOONYA_IMEI", "abc123")

    twofa = pyotp.TOTP(totp_secret).now()

    api = ShoonyaApiPy()
    ret = api.login(
        userid=userid,
        password=password,
        twoFA=twofa,
        vendor_code=vendor_code,
        api_secret=api_secret,
        imei=imei,
    )

    if ret is None or ret.get("stat") != "Ok":
        print(f"LOGIN FAILED: {ret}", file=sys.stderr)
        sys.exit(1)

    print("Shoonya login OK.")
    return api


def resolve_option_token(api, expiry_date, strike, option_type):
    """
    Resolves a NIFTY weekly option (e.g. 24400 CE, expiry 2026-06-25) to its
    Shoonya trading symbol and token via searchscrip.

    expiry_date: datetime.date of the weekly expiry
    strike: int, e.g. 24400
    option_type: "CE" or "PE"

    Returns dict: {"tsym": "...", "token": "..."} or None if not found.
    """
    # Shoonya NFO tradingsymbol format: NIFTY<DDMMMYY><STRIKE><CE/PE>
    # e.g. NIFTY25JUN2624400CE  -- exact format confirmed via searchscrip below,
    # since broker symbol formats are a known failure point (do not hand-guess).
    search_text = f"NIFTY {strike} {option_type}"
    result = api.searchscrip(exchange="NFO", searchtext=search_text)

    if not result or "values" not in result:
        print(f"No symbols found for {search_text}", file=sys.stderr)
        return None

    expiry_str = expiry_date.strftime("%d%b%y").upper()  # e.g. 25JUN26

    for item in result["values"]:
        tsym = item.get("tsym", "")
        if expiry_str in tsym and str(strike) in tsym and tsym.endswith(option_type):
            return {"tsym": tsym, "token": item.get("token")}

    print(f"No exact match for {search_text} expiry {expiry_str}. "
          f"Candidates were: {[i.get('tsym') for i in result['values']]}",
          file=sys.stderr)
    return None


def fetch_5min_candles(api, token, lookback_minutes=180):
    """
    Fetches 5-min OHLC candles for the given NFO token.
    Returns a list of dicts (oldest first): time, open, high, low, close, volume.
    """
    now = dt.datetime.now()
    start = now - dt.timedelta(minutes=lookback_minutes)

    starttime_epoch = int(start.timestamp())
    endtime_epoch = int(now.timestamp())

    data = api.get_time_price_series(
        exchange="NFO",
        token=token,
        starttime=starttime_epoch,
        endtime=endtime_epoch,
        interval=5,  # 5-minute candles
    )

    if not data:
        print(f"No candle data returned for token {token}", file=sys.stderr)
        return []

    candles = []
    for row in data:
        candles.append({
            "time": row.get("time"),
            "open": float(row.get("into", 0)),
            "high": float(row.get("inth", 0)),
            "low": float(row.get("intl", 0)),
            "close": float(row.get("intc", 0)),
            "volume": float(row.get("intv", 0)),
        })

    candles.sort(key=lambda c: c["time"])
    return candles
