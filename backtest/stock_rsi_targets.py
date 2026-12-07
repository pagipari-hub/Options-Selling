#!/usr/bin/env python3
"""Fixed-target tests with no RSI fallback and prior-entry-week low stop. NIFTY regime filter included."""
from __future__ import annotations
import argparse, json
from pathlib import Path
import pandas as pd
from backtest.stock_rsi_backtest import (
    load_fno_eligibility, add_signals, flag_trades_crossing_unresolved_actions
)
from backtest.nse_corporate_actions import apply_price_adjustments, fetch_actions

def _price_column(data: pd.DataFrame, name: str) -> pd.Series:
    adjusted = "adj_" + name
    if adjusted in data.columns:
        return pd.to_numeric(data[adjusted], errors="coerce").fillna(
            pd.to_numeric(data[name], errors="coerce")
        )
    return pd.to_numeric(data[name], errors="coerce")

def add_52w_high_zone(frame: pd.DataFrame, lookback: int = 252, proximity: float = 0.10) -> pd.DataFrame:
    """Mark rows whose close is within `proximity` below the trailing high."""
    result = frame.sort_values("date").copy()
    result["high_52w"] = result["high"].rolling(lookback, min_periods=lookback).max()
    result["within_10pct_of_52w_high"] = result["close"] >= ((1.0 - proximity) * result["high_52w"])
    return result


def run_target(frame: pd.DataFrame, eligible: set[tuple[str,str]], target_pct: float, entry_mode: str = "rsi_average_cross", market_filter: str = "none", index_regime: pd.DataFrame | None = None, stock_filter: str = "none"):

    """Run target/stop simulation with optional signal-day index and stock-strength filters."""
    rows=[]
    if market_filter != "none" and index_regime is None:
        raise ValueError("index_regime is required when a market filter is enabled")
    regime = index_regime.set_index("date") if index_regime is not None else None
    data=frame.copy()
    data["symbol"]=data["symbol"].astype(str).str.strip().str.upper()
    for c in ["open","high","low","close"]:
        data[c]=_price_column(data,c)
    data=data.dropna(subset=["date","symbol","open","high","low","close"])
    data=data.drop_duplicates(["symbol","date"]).sort_values(["symbol","date"])
    data["date"]=pd.to_datetime(data["date"])
    if stock_filter not in ("none", "high52_zone_10pct"):
        raise ValueError(f"Unknown stock_filter: {stock_filter}")
    for symbol, raw in data.groupby("symbol", sort=False):
        g=add_signals(raw).reset_index(drop=True)
        # 52-week zone = signal-day close is at least 90% of the highest daily high
        # over the latest 252 trading sessions, including the signal session.
        # Require a complete 252-session lookback; no future bars are used.
        g = add_52w_high_zone(g, lookback=252, proximity=0.10)
        if entry_mode == "fresh_rsi60":
            # First session RSI moves from <=60 to >60; no RSI-average condition.
            g["entry_signal"] = (g["rsi14"] > 60) & (g["rsi14"].shift(1) <= 60)
        elif entry_mode != "rsi_average_cross":
            raise ValueError(f"Unknown entry_mode: {entry_mode}")
        g["week"]=g.date.dt.to_period("W-FRI")
        i=0
        while i < len(g)-1:
            sig=g.iloc[i]
            ent=g.iloc[i+1]
            ed=pd.Timestamp(ent.date).strftime("%Y-%m-%d")
            if not bool(sig.entry_signal) or (symbol,ed) not in eligible or float(ent.open)<=0:
                i+=1; continue
            if stock_filter == "high52_zone_10pct" and not bool(sig.within_10pct_of_52w_high):
                i+=1; continue
            if market_filter != "none":
                signal_date = pd.Timestamp(sig.date)
                if signal_date not in regime.index or not bool(regime.loc[signal_date, market_filter]):
                    i+=1; continue
            entry_week=ent.week
            prior_week=entry_week-1
            prior_week_rows=g[g.week.eq(prior_week)]
            if prior_week_rows.empty:
                i+=1; continue
            stop=float(prior_week_rows.low.min())
            ep=float(ent.open)
            target=ep*(1+target_pct/100)
            # If entry itself gaps below (or opens at) the stop, exit at the open.
            if ep<=stop:
                xp=ep; reason="STOP_GAP_AT_ENTRY"; xd=ent.date; xi=i+1
            else:
                xp=None; reason="OPEN_AT_END"; xd=None; xi=len(g)-1
                for k in range(i+1,len(g)):
                    bar=g.iloc[k]
                    op=float(bar.open); hi=float(bar.high); lo=float(bar.low)
                    # Conservative daily-bar convention: if both levels are touched,
                    # assume the stop happened first because intraday order is unknown.
                    if op<=stop:
                        xp=op; reason="STOP_GAP"; xd=bar.date; xi=k; break
                    if lo<=stop:
                        xp=stop; reason="STOP"; xd=bar.date; xi=k; break
                    if op>=target:
                        xp=op; reason="TARGET_GAP"; xd=bar.date; xi=k; break
                    if hi>=target:
                        xp=target; reason="TARGET"; xd=bar.date; xi=k; break
            if xp is not None:
                ret=(xp/ep-1)*100
                status="closed"
            else:
                ret=None; status="open_at_end_of_data"
            rows.append({
                "symbol":symbol,"signal_date":pd.Timestamp(sig.date).date().isoformat(),
                "entry_date":pd.Timestamp(ent.date).date().isoformat(),"entry_price":ep,
                "entry_week_prior_week_low":stop,"stop_price":stop,
                "entry_mode":entry_mode,"market_filter":market_filter,"stock_filter":stock_filter,"signal_close":float(sig.close),
                "high_52w":float(sig.high_52w) if pd.notna(sig.high_52w) else None,
                "distance_below_52w_high_pct":round((1-float(sig.close)/float(sig.high_52w))*100,4) if pd.notna(sig.high_52w) and float(sig.high_52w)>0 else None,
                "target_pct":target_pct,"target_price":target,
                "exit_date":pd.Timestamp(xd).date().isoformat() if xd is not None else None,
                "exit_price":xp,"exit_reason":reason,
                "holding_sessions":int(xi-(i+1)+1),
                "return_pct":ret,"status":status,
            })
            if status=="closed":
                i=xi
            else:
                break
    return pd.DataFrame(rows)

def summarize(trades: pd.DataFrame, target: float) -> dict:
    closed=trades[trades.status.eq("closed")] if not trades.empty else trades
    if not closed.empty and "eligible_for_summary" in closed:
        clean=closed[closed.eligible_for_summary.astype(bool)]
    else: clean=closed
    r=clean.return_pct.dropna() if not clean.empty else pd.Series(dtype=float)
    hits=clean[clean.exit_reason.str.startswith("TARGET")] if not clean.empty else clean
    wins=r[r>0]; losses=r[r<0]
    stop_exits=clean[clean.exit_reason.str.startswith("STOP")] if not clean.empty else clean
    return {
        "target_pct":target,"total_trades":int(len(trades)),
        "closed_trades_total":int(len(closed)),"closed_trades_excluded_corporate_action_review":int(len(closed)-len(clean)),
        "eligible_closed_trades":int(len(clean)),
        "target_hits":int(len(hits)),
        "target_hit_rate_pct_of_eligible_closed":round(len(hits)/len(clean)*100,2) if len(clean) else None,
        "stop_exits":int(len(stop_exits)),
        "stop_exit_rate_pct_of_eligible_closed":round(len(stop_exits)/len(clean)*100,2) if len(clean) else None,
        "open_at_end":int((trades.status=="open_at_end_of_data").sum()) if not trades.empty else 0,
        "win_rate_pct":round((r>0).mean()*100,2) if len(r) else None,
        "average_return_pct":round(r.mean(),4) if len(r) else None,
        "median_return_pct":round(r.median(),4) if len(r) else None,
        "average_holding_sessions":round(clean.holding_sessions.mean(),2) if len(clean) else None,
        "profit_factor":round(wins.sum()/abs(losses.sum()),4) if len(losses) and losses.sum()!=0 else None,
        "total_trade_return_pct_non_compounded":round(r.sum(),4) if len(r) else None,
        "by_entry_year": {
            str(year): {
                "trades": int(values.count()),
                "win_rate_pct": round((values > 0).mean()*100, 2),
                "average_return_pct": round(values.mean(), 4),
                "median_return_pct": round(values.median(), 4),
            }
            for year, values in clean.assign(entry_year=pd.to_datetime(clean.entry_date).dt.year).groupby("entry_year").return_pct
        } if not clean.empty else {},
    }

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--underlying",required=True); p.add_argument("--options",required=True)
    p.add_argument("--out",default="target-results"); p.add_argument("--actions"); p.add_argument("--index-data")
    a=p.parse_args()
    elig=load_fno_eligibility(a.options)
    u=pd.read_csv(a.underlying,parse_dates=["date"])
    if a.actions: acts=pd.read_csv(a.actions); acts["ex_date"]=pd.to_datetime(acts.ex_date,errors="coerce")
    else: acts=fetch_actions(pd.to_datetime(u.date).min().date(),pd.to_datetime(u.date).max().date(),symbols=sorted({s for s,d in elig}))
    u, audit=apply_price_adjustments(u,acts)
    end=pd.to_datetime(u.date).max()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    all_summaries=[]
    for mode in ("rsi_average_cross", "fresh_rsi60"):
      for target in (5.0,10.0,20.0):
        t=run_target(u,elig,target,mode)
        t=flag_trades_crossing_unresolved_actions(t,audit,end)
        t.to_csv(out/f"{mode}_target_{int(target)}pct_trades.csv",index=False)
        summary=summarize(t,target); summary["entry_mode"]=mode; summary["market_filter"]="none"
        all_summaries.append(summary)
    filter_summaries=[]
    high52_summaries=[]
    combined_summaries=[]
    # Test the 52-week-high zone independently and alongside NIFTY EMA20.
    for target in (5.0,10.0,20.0):
      t=run_target(u,elig,target,"fresh_rsi60",stock_filter="high52_zone_10pct")
      t=flag_trades_crossing_unresolved_actions(t,audit,end)
      t.to_csv(out/f"fresh_rsi60_high52_zone_10pct_target_{int(target)}pct_trades.csv",index=False)
      summary=summarize(t,target); summary["entry_mode"]="fresh_rsi60"; summary["market_filter"]="none"
      summary["stock_filter"]="high52_zone_10pct"; high52_summaries.append(summary)
    if a.index_data:
      index=pd.read_csv(a.index_data,parse_dates=["date"])
      if not {"date","close"}.issubset(index.columns):
        raise ValueError("--index-data must contain date,close columns")
      index=index.dropna(subset=["date","close"]).drop_duplicates("date").sort_values("date")
      index["ema10"]=index.close.ewm(span=10,adjust=False,min_periods=10).mean()
      index["ema20"]=index.close.ewm(span=20,adjust=False,min_periods=20).mean()
      index["nifty50_ema10"]=index.close.gt(index.ema10)
      index["nifty50_ema20"]=index.close.gt(index.ema20)
      index["nifty50_above_both"]=index.nifty50_ema10 & index.nifty50_ema20
      regimes=index[["date","nifty50_ema10","nifty50_ema20","nifty50_above_both"]]
      for market_filter in ("nifty50_ema10","nifty50_ema20","nifty50_above_both"):
        for target in (5.0,10.0,20.0):
          t=run_target(u,elig,target,"fresh_rsi60",market_filter,regimes)
          t=flag_trades_crossing_unresolved_actions(t,audit,end)
          t.to_csv(out/f"fresh_rsi60_{market_filter}_target_{int(target)}pct_trades.csv",index=False)
          summary=summarize(t,target); summary["entry_mode"]="fresh_rsi60"; summary["market_filter"]=market_filter
          filter_summaries.append(summary)
      for target in (5.0,10.0,20.0):
        t=run_target(u,elig,target,"fresh_rsi60","nifty50_ema20",regimes,stock_filter="high52_zone_10pct")
        t=flag_trades_crossing_unresolved_actions(t,audit,end)
        t.to_csv(out/f"fresh_rsi60_nifty50_ema20_and_high52_zone_10pct_target_{int(target)}pct_trades.csv",index=False)
        summary=summarize(t,target); summary["entry_mode"]="fresh_rsi60"; summary["market_filter"]="nifty50_ema20"
        summary["stock_filter"]="high52_zone_10pct"; combined_summaries.append(summary)
    result={
      "entry_rules":{
        "rsi_average_cross":"RSI(14) crosses above its 9-session RSI average while RSI(14)>60; enter next session open",
        "fresh_rsi60":"RSI(14) moves from <=60 to >60; no RSI-average crossover requirement; enter next session open"
      },
      "exit_rule":"No RSI fallback. Exit only when the fixed profit target or the low of the calendar week immediately before the entry week is reached. Identical exit logic is applied to both entry modes.",
      "stop_rule":"Stop = minimum daily low in the full prior W-FRI calendar week. If session opens at/below stop, fill at open; otherwise stop fill at stop. If both stop and target are touched in one daily bar, conservatively assume stop first.",
      "execution_caveat":"Daily OHLC cannot establish intraday ordering. Stop-first convention is conservative when both stop and target are touched in one session. Adjusted OHLC is used with raw-price fallback when an adjusted value is missing.",
      "returns":"Gross stock returns; no brokerage, taxes, slippage or dividends. Trade-level, unweighted and non-compounded.",
      "universe":"Date-aware symbols with listed stock options on entry date.",
      "corporate_actions":"Split/bonus adjusted OHLC; unresolved rights/merger/demerger/other event-spanning trades excluded from headline metrics.",
      "index_filter_source":"Official NSE Indices NIFTY 50 historical price-index daily closes; EMA calculated on completed daily closes. Filter evaluated on signal-day close; entry remains next session open.",
      "index_filter_scenarios":filter_summaries,
      "stock_filter_definition":"high52_zone_10pct: signal-day close >= 90% of the maximum daily high over the latest 252 trading sessions, including the signal session; require all 252 observations; calculate from adjusted high/close when available; evaluate at signal-day close and enter next session open.",
      "high52_zone_scenarios":high52_summaries,
      "nifty_ema20_plus_high52_zone_scenarios":combined_summaries,
      "results":all_summaries
    }
    (out/"target_comparison.json").write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2))
if __name__=="__main__": main()
