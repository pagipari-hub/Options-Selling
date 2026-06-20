"""
RUN THIS FIRST -- before we build anything else.

This just logs into Shoonya and prints what searchscrip actually returns for
NIFTY weekly options, so we can confirm the real tradingsymbol/token format
BEFORE writing strategy logic on top of a guessed format.

How to run (Google Colab):
1. pip install NorenRestApiPy pyotp websocket-client requests
2. Set the 5 credential variables below directly (just for this one-time test --
   we'll move to GitHub Secrets once this works)
3. Run all cells, paste me the printed output
"""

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


# ---- FILL THESE IN FOR THIS ONE-TIME TEST ----
USERID = "YOUR_USERID"
PASSWORD = "YOUR_PASSWORD"
TOTP_SECRET = "YOUR_TOTP_SECRET"      # the base32 secret, not a 6-digit code
VENDOR_CODE = "YOUR_VENDOR_CODE"
API_SECRET = "YOUR_APP_KEY"
IMEI = "abc123"
# ------------------------------------------------

twofa = pyotp.TOTP(TOTP_SECRET).now()
print(f"Generated TOTP: {twofa}")

api = ShoonyaApiPy()
ret = api.login(
    userid=USERID,
    password=PASSWORD,
    twoFA=twofa,
    vendor_code=VENDOR_CODE,
    api_secret=API_SECRET,
    imei=IMEI,
)
print("LOGIN RESPONSE:", ret)

if ret and ret.get("stat") == "Ok":
    print("\n--- Searching for NIFTY options ---")
    result = api.searchscrip(exchange="NFO", searchtext="NIFTY")
    if result and "values" in result:
        # print first 20 so we can see the actual tsym/token format
        for item in result["values"][:20]:
            print(item)
    else:
        print("searchscrip returned:", result)

    print("\n--- Trying option chain (gives strikes near spot, with exact symbols) ---")
    # NOTE: tradingsymbol param here is just used as a search anchor by Shoonya;
    # exact required format TBD from the output above -- do not assume yet.
    chain = api.get_option_chain(exchange="NFO", tradingsymbol="NIFTY", strikeprice=24000, count=4)
    print(chain)
else:
    print("Login failed -- fix credentials before proceeding.")
