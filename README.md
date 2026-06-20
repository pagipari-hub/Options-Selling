# NIFTY Weekly Options — Forward Test (Paper Trading)

## Status: NOT YET LIVE — setup checklist below

This runs your EMA5/VWAP/EMA25 NIFTY weekly options strategy on a schedule via
GitHub Actions, in **paper mode** (no real orders placed yet — just logged to
`trade_log.csv`).

## ⚠️ Known gap — fix before trusting any output

`shoonya_client.py` → `resolve_option_token()` uses a **placeholder** guess at
Shoonya's option trading-symbol format. This has NOT been confirmed against
real API output yet. Run `00_RUN_THIS_FIRST_test_login.py` in Colab first,
send the output back, and get that function corrected before relying on any
signal this produces. This is the same class of bug that caused the
"No matching trading symbols found" error on Angel One — never guess broker
symbol formats.

Also placeholder / not yet wired up:
- `spot_price` in `strategy.py` is hardcoded — needs a real NIFTY index LTP
  fetch via `api.get_quotes()` once token format is confirmed.
- `LOT_SIZE` — confirm NSE's current NIFTY lot size before going live;
  exchanges revise this periodically.
- Expiry-day logic assumes Thursday — confirm NSE's current weekly expiry
  day, this has changed before.

## One-time setup

1. **Create a new GitHub repo** (private recommended, since this contains
   trading logic — though no credentials are ever stored in code).

2. **Upload these files** to the repo root:
   - `strategy.py`
   - `shoonya_client.py`
   - `requirements.txt`
   - `state.json`
   - `.github/workflows/forward_test.yml` ← note: rename
     `.github_workflows_forward_test.yml` to this exact path/name, GitHub only
     reads workflows from `.github/workflows/`.

3. **Add GitHub Secrets** (Settings → Secrets and variables → Actions → New
   repository secret). Add all 6:
   - `SHOONYA_USERID`
   - `SHOONYA_PASSWORD`
   - `SHOONYA_TOTP_SECRET`
   - `SHOONYA_VENDOR_CODE`
   - `SHOONYA_API_SECRET`
   - `SHOONYA_IMEI` (any string, e.g. `abc123`)

4. **Enable Actions** if prompted (Settings → Actions → General → Allow all
   actions).

5. **Test manually first**: go to the Actions tab → "NIFTY Weekly Options
   Forward Test" → "Run workflow" button. Check the logs. Do this BEFORE
   relying on the schedule, so you can see errors directly.

6. Once a manual run succeeds and symbol resolution is confirmed correct,
   the schedule will take over automatically during market hours.

## How to read results

- `trade_log.csv` — every simulated entry/exit, committed back to the repo
  after each run.
- `state.json` — current open paper position (if any) and last run time.

## What's intentionally NOT built yet

- No real order placement (Shoonya `place_order` is not called).
- No webhook service — not needed yet since this is paper-only. We'll add it
  when you're ready to go from paper to live.
