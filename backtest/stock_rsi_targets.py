#!/usr/bin/env python3
"""Independent fixed-profit-target tests for the validated stock RSI entry signal."""
from __future__ import annotations
import argparse, json
from pathlib import Path
import pandas as pd
from backtest.stock_rsi_backtest import (
    load_fno_eligibility, add_signals, flag_trades_crossing_unresolved_actions
)
from backtest.nse_corporate_actions import apply_price_adjustments, fetch_actions

def run_target(frame: pd.DataFrame, eligible: set[tuple[str,str]], target_pct: float) -> pd.DataFrame:
    rows=[]
    data=frame.copy()
    data["symbol"]=data["symbol"].astype(str).str.strip().str.upper()
    for c in ["open","high","low","close"]:
        data[c]=pd.to_numeric(data.get("adj_"+c, data[c]), errors="coerce")
    data=data.dropna(subset=["date","symbol","open","high","close"])
    data=data.drop_duplicates(["symbol","date"]).sort_values(["symbol","date"])
    for symbol, raw in data.groupby("symbol", sort=False):
        g=add_signals(raw).reset_index(drop=True)
        i=0
        while i < len(g)-1:
            sig=g.iloc[i]
            ent=g.iloc[i+1]
            ed=pd.Timestamp(ent.date).strftime("%Y-%m-%d")
            if not bool(sig.entry_signal) or (symbol,ed) not in eligible or float(ent.open)<=0:
                i+=1; continue
            ep=float(ent.open); target=ep*(1+target_pct/100)
            done=False
            # Starting on entry session: target is checked intraday. RSI exit is
            # confirmed at close and executed at the following session open.
            for k in range(i+1,len(g)):
                bar=g.iloc[k]
                if k>i+1 and bool(g.iloc[k-1].exit_signal):
                    xp=float(bar.open); reason="RSI_EXIT"
                    xd=bar.date; xi=k; break
                hi=float(bar.high); op=float(bar.open)
                if hi>=target:
                    xp=max(target,op) if op>=target else target
                    reason="TARGET"; xd=bar.date; xi=k; break
            else:
                xp=None; reason="OPEN_AT_END"; xd=None; xi=len(g)-1
            if xp is not None:
                ret=(xp/ep-1)*100
                status="closed"
            else:
                ret=None; status="open_at_end_of_data"
            rows.append({
                "symbol":symbol,"signal_date":pd.Timestamp(sig.date).date().isoformat(),
                "entry_date":pd.Timestamp(ent.date).date().isoformat(),"entry_price":ep,
                "target_pct":target_pct,"target_price":target,
                "exit_date":pd.Timestamp(xd).date().isoformat() if xd is not None else None,
                "exit_price":xp,"exit_reason":reason,"holding_sessions":int(xi-(i+1)+1),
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
    hits=clean[clean.exit_reason.eq("TARGET")] if not clean.empty else clean
    wins=r[r>0]; losses=r[r<0]
    return {
        "target_pct":target,"total_trades":int(len(trades)),
        "closed_trades_total":int(len(closed)),"closed_trades_excluded_corporate_action_review":int(len(closed)-len(clean)),
        "eligible_closed_trades":int(len(clean)),
        "target_hits":int(len(hits)),
        "target_hit_rate_pct_of_eligible_closed":round(len(hits)/len(clean)*100,2) if len(clean) else None,
        "fallback_rsi_exits":int((clean.exit_reason=="RSI_EXIT").sum()) if not clean.empty else 0,
        "open_at_end":int((trades.status=="open_at_end_of_data").sum()) if not trades.empty else 0,
        "win_rate_pct":round((r>0).mean()*100,2) if len(r) else None,
        "average_return_pct":round(r.mean(),4) if len(r) else None,
        "median_return_pct":round(r.median(),4) if len(r) else None,
        "average_holding_sessions":round(clean.holding_sessions.mean(),2) if len(clean) else None,
        "profit_factor":round(wins.sum()/abs(losses.sum()),4) if len(losses) and losses.sum()!=0 else None,
        "total_trade_return_pct_non_compounded":round(r.sum(),4) if len(r) else None,
    }

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--underlying",required=True); p.add_argument("--options",required=True)
    p.add_argument("--out",default="target-results"); p.add_argument("--actions")
    a=p.parse_args()
    elig=load_fno_eligibility(a.options)
    u=pd.read_csv(a.underlying,parse_dates=["date"])
    if a.actions: acts=pd.read_csv(a.actions); acts["ex_date"]=pd.to_datetime(acts.ex_date,errors="coerce")
    else: acts=fetch_actions(pd.to_datetime(u.date).min().date(),pd.to_datetime(u.date).max().date(),symbols=sorted({s for s,d in elig}))
    u, audit=apply_price_adjustments(u,acts)
    end=pd.to_datetime(u.date).max()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    all_summaries=[]
    for target in (5.0,10.0,20.0):
        t=run_target(u,elig,target)
        t=flag_trades_crossing_unresolved_actions(t,audit,end)
        t.to_csv(out/f"target_{int(target)}pct_trades.csv",index=False)
        all_summaries.append(summarize(t,target))
    result={
      "entry_rule":"RSI(14) crosses above its 9-session RSI average while RSI(14)>60; enter next session open",
      "exit_rule":"Intraday high reaches fixed target: exit at target, or at open if opening above target; otherwise exit next session open after RSI(14) crosses below 65. No stop-loss.",
      "execution_caveat":"Daily OHLC cannot establish intraday path, but only one target threshold is tested and no competing stop is present. Gap-up target fills receive open-price improvement.",
      "returns":"Gross stock returns; no brokerage, taxes, slippage or dividends. Trade-level, unweighted and non-compounded.",
      "universe":"Date-aware symbols with listed stock options on entry date.",
      "corporate_actions":"Split/bonus adjusted OHLC; unresolved rights/merger/demerger/other event-spanning trades excluded from headline metrics.",
      "results":all_summaries
    }
    (out/"target_comparison.json").write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2))
if __name__=="__main__": main()
