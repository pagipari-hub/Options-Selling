#!/usr/bin/env python3
"""Daily-close backtest for monthly NSE stock-option vertical spreads.

Input files are normalized CSVs:
underlying: date,symbol,open,high,low,close
options: date,symbol,expiry,option_type,strike,open,high,low,close
Prices are per-share premiums. The engine deliberately refuses incomplete or
ambiguous option marks; it never fabricates premiums.
"""
from __future__ import annotations
import argparse
import calendar
import hashlib
from pathlib import Path
import tempfile
import pandas as pd

SLIPPAGE_RATE = 0.03
MIN_SLIPPAGE = 0.20

def load_data(underlying_path: str, options_path: str):
    u = pd.read_csv(underlying_path, parse_dates=["date"])
    o = pd.read_csv(options_path, parse_dates=["date", "expiry"])
    u.columns = [c.strip().lower() for c in u.columns]
    o.columns = [c.strip().lower() for c in o.columns]
    for c in ("symbol","open","high","low","close"):
        if c not in u: raise ValueError(f"underlying CSV missing {c}")
    for c in ("symbol","expiry","option_type","strike","open","high","low","close"):
        if c not in o: raise ValueError(f"options CSV missing {c}")
    u["symbol"] = u.symbol.astype(str).str.upper()
    o["symbol"] = o.symbol.astype(str).str.upper()
    o["option_type"] = o.option_type.astype(str).str.upper().str[0]
    for df in (u,o):
        df["date"] = pd.to_datetime(df.date).dt.normalize()
    o["expiry"] = pd.to_datetime(o.expiry).dt.normalize()
    for col in ("open","high","low","close"):
        u[col]=pd.to_numeric(u[col],errors="coerce").astype("float32")
        o[col]=pd.to_numeric(o[col],errors="coerce").astype("float32")
    o["strike"]=pd.to_numeric(o["strike"],errors="coerce").astype("float32")
    u = u.sort_values(["symbol","date"]).drop_duplicates(["symbol","date"], keep=False)
    o = o.sort_values(["symbol","date","expiry","option_type","strike"]).drop_duplicates(
        ["symbol","date","expiry","option_type","strike"], keep=False)
    u["symbol"]=u.symbol.astype("category")
    o["symbol"]=o.symbol.astype("category")
    o["option_type"]=o.option_type.astype("category")
    if u.empty or o.empty: raise ValueError("No usable market data after validation")
    return u, o


def load_underlying(underlying_path: str):
    """Load the comparatively small daily underlying file."""
    u = pd.read_csv(underlying_path, parse_dates=["date"])
    u.columns = [c.strip().lower() for c in u.columns]
    for c in ("date", "symbol", "open", "high", "low", "close"):
        if c not in u:
            raise ValueError(f"underlying CSV missing {c}")
    u["symbol"] = u.symbol.astype(str).str.upper()
    u["date"] = pd.to_datetime(u.date).dt.normalize()
    for col in ("open", "high", "low", "close"):
        u[col] = pd.to_numeric(u[col], errors="coerce").astype("float32")
    u = u.sort_values(["symbol", "date"]).drop_duplicates(
        ["symbol", "date"], keep=False
    )
    if u.empty:
        raise ValueError("No usable underlying data after validation")
    u["symbol"] = u.symbol.astype("category")
    return u


def partition_options_csv(options_path: str, partition_dir: str,
                          chunksize: int = 250_000):
    """Stream the large options CSV into per-symbol files using bounded memory.

    Duplicate option keys are removed later within each symbol partition, so
    duplicates split across input chunks receive the same treatment as the
    former whole-file loader.
    """
    required = {"date", "symbol", "expiry", "option_type", "strike",
                "open", "high", "low", "close"}
    header = pd.read_csv(options_path, nrows=0)
    header.columns = [c.strip().lower() for c in header.columns]
    missing = sorted(required - set(header.columns))
    if missing:
        raise ValueError(f"options CSV missing {', '.join(missing)}")
    out = Path(partition_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    rows_seen = 0
    for chunk in pd.read_csv(options_path, chunksize=chunksize,
                             parse_dates=["date", "expiry"]):
        chunk.columns = [c.strip().lower() for c in chunk.columns]
        chunk["symbol"] = chunk.symbol.astype(str).str.upper()
        chunk["option_type"] = chunk.option_type.astype(str).str.upper().str[0]
        chunk["date"] = pd.to_datetime(chunk.date).dt.normalize()
        chunk["expiry"] = pd.to_datetime(chunk.expiry).dt.normalize()
        for col in ("open", "high", "low", "close", "strike"):
            chunk[col] = pd.to_numeric(chunk[col], errors="coerce").astype("float32")
        for symbol, group in chunk.groupby("symbol", sort=False):
            # Hashing avoids unsafe filenames and collisions from punctuation.
            filename = hashlib.sha256(symbol.encode("utf-8")).hexdigest() + ".csv"
            target = out / filename
            group.to_csv(target, mode="a", header=not target.exists(), index=False)
            paths[symbol] = str(target)
        rows_seen += len(chunk)
        print(f"Partitioned {rows_seen:,} option rows", flush=True)
    if not paths:
        raise ValueError("No option rows found in options CSV")
    return paths


def load_symbol_options(path: str):
    """Load, validate and index only one underlying's option history."""
    o = pd.read_csv(path, parse_dates=["date", "expiry"])
    o.columns = [c.strip().lower() for c in o.columns]
    o["symbol"] = o.symbol.astype(str).str.upper()
    o["option_type"] = o.option_type.astype(str).str.upper().str[0]
    o["date"] = pd.to_datetime(o.date).dt.normalize()
    o["expiry"] = pd.to_datetime(o.expiry).dt.normalize()
    for col in ("open", "high", "low", "close", "strike"):
        o[col] = pd.to_numeric(o[col], errors="coerce").astype("float32")
    o = o.sort_values(["symbol", "date", "expiry", "option_type", "strike"])
    o = o.drop_duplicates(
        ["symbol", "date", "expiry", "option_type", "strike"], keep=False
    )
    if o.empty:
        return o
    o["symbol"] = o.symbol.astype("category")
    o["option_type"] = o.option_type.astype("category")
    return o


def run_backtest_from_csv(underlying_path: str, options_path: str,
                          strategy: str = "both", chunksize: int = 250_000):
    """Run the backtest with bounded option-data memory, one symbol at a time."""
    u = load_underlying(underlying_path)
    all_trades = []
    with tempfile.TemporaryDirectory(prefix="options-backtest-") as temp_dir:
        partitions = partition_options_csv(options_path, temp_dir, chunksize)
        symbols = list(u.symbol.astype(str).unique())
        print(f"Prepared {len(partitions):,} option-symbol partitions; "
              f"{len(symbols):,} underlying symbols to evaluate", flush=True)
        for number, symbol in enumerate(symbols, start=1):
            option_file = partitions.get(symbol)
            if option_file is None:
                continue
            symbol_u = u[u.symbol.astype(str) == symbol].copy()
            symbol_o = load_symbol_options(option_file)
            if symbol_o.empty:
                continue
            trades = run_backtest(symbol_u, symbol_o, strategy)
            if not trades.empty:
                all_trades.append(trades)
            print(f"Backtested {number:,}/{len(symbols):,}: {symbol}",
                  flush=True)
    return pd.concat(all_trades, ignore_index=True) if all_trades else pd.DataFrame()

def indicators(g):
    g = g.sort_values("date").copy()
    g["sma50"] = g.close.rolling(50, min_periods=50).mean()
    delta = g.close.diff()
    gain, loss = delta.clip(lower=0), -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    avg_loss = loss.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    rsi = 100 - 100/(1+rs)
    rsi = rsi.mask((avg_loss==0) & (avg_gain>0),100)
    rsi = rsi.mask((avg_gain==0) & (avg_loss>0),0)
    rsi = rsi.mask((avg_gain==0) & (avg_loss==0),50)
    g["rsi14"] = rsi
    g["prior20high"] = g.high.shift(1).rolling(20, min_periods=20).max()
    g["prior20low"] = g.low.shift(1).rolling(20, min_periods=20).min()
    return g

def slip(price):
    return max(MIN_SLIPPAGE, float(price)*SLIPPAGE_RATE)

def prepare_options(options):
    """Build a per-symbol date/expiry/type/strike index for fast historical lookups."""
    return options.set_index(["date","expiry","option_type","strike"]).sort_index()

def monthly_expiry(options, date):
    try:
        rows=options.xs(date,level="date")
    except KeyError:
        return None
    expiries=sorted(pd.Timestamp(x) for x in rows.index.get_level_values("expiry").unique()
                    if pd.Timestamp(x)>=date+pd.Timedelta(days=7))
    if not expiries: return None
    # Stock options are monthly; choose the final listed expiry in each expiry month.
    final_by_month={}
    for expiry in expiries:
        key=(expiry.year,expiry.month)
        final_by_month[key]=max(final_by_month.get(key,pd.Timestamp.min),expiry)
    return min(final_by_month.values())

def quote(options, date, expiry, typ, strike):
    try:
        return options.loc[(date,expiry,typ,strike)]
    except KeyError:
        return None

def option_chain(options, date, expiry, typ):
    try:
        return options.xs((date,expiry,typ),level=("date","expiry","option_type"))
    except KeyError:
        return None

def spread_mark(options, date, expiry, typ, long_k, short_k):
    a=quote(options,date,expiry,typ,long_k)
    b=quote(options,date,expiry,typ,short_k)
    if a is None or b is None: return None
    if pd.isna(a.close) or pd.isna(b.close) or a.close<=0 or b.close<=0: return None
    return float(a.close-b.close), slip(a.close)+slip(b.close)

def exit_decision(trade, spread_value, exit_cost, underlying_close, days_to_expiry, held_days):
    """Apply the specified ordered exit rules to net spread P&L."""
    if trade["kind"]=="debit":
        pnl=spread_value-exit_cost-trade["entry_mark"]
        if pnl <= -0.50*trade["risk"]: return "stop_loss", pnl
        if pnl >= 0.65*trade["max_profit"]: return "target", pnl
        if days_to_expiry<=3 or held_days>=10: return "time_exit", pnl
    else:
        pnl=trade["entry_mark"]+spread_value-exit_cost
        if pnl <= -min(1.5*trade["credit"],trade["max_loss"]): return "stop_loss", pnl
        if ((trade["bull"] and underlying_close<trade["level"]) or
            (not trade["bull"] and underlying_close>trade["level"])):
            return "level_break", pnl
        if pnl >= 0.70*trade["credit"]: return "target", pnl
        if days_to_expiry<=3 or held_days>=5: return "time_exit", pnl
    return None, pnl

def run_backtest(u, o, strategy="both"):
    all_rows=[]
    open_trade=None
    option_groups=o.groupby("symbol",observed=True)
    for symbol, raw in u.groupby("symbol",observed=True):
        try:
            symbol_options=prepare_options(option_groups.get_group(symbol).drop(columns=["symbol"]))
        except KeyError:
            continue
        g=indicators(raw).reset_index(drop=True)
        open_trade=None
        last_b_entry_week=None
        for i in range(50,len(g)):
            r=g.iloc[i]; d=r.date
            # Manage existing trade first, using daily closing marks.
            if open_trade:
                t=open_trade
                quote_result=spread_mark(symbol_options,d,t["expiry"],t["type"],t["long"],t["short"])
                days=(t["expiry"]-d).days
                held=i-t["entry_i"]
                reason=None; exit_mark=None; exit_cost=None
                if quote_result is not None:
                    mark, exit_cost = quote_result
                    reason, _ = exit_decision(t,mark,exit_cost,float(r.close),days,held)
                    if reason: exit_mark=mark
                elif days<=3:
                    reason="missing_expiry_mark"; exit_mark=None
                if reason:
                    if exit_mark is not None:
                        # Same net P&L used by exit rules; both legs pay slippage.
                        pnl_per_share=(exit_mark-exit_cost-t["entry_mark"] if t["kind"]=="debit"
                                       else t["entry_mark"]+exit_mark-exit_cost)
                    else: pnl_per_share=float("nan")
                    all_rows.append({**{k:v for k,v in t.items() if not k.startswith("_")},
                        "exit_date":d.date().isoformat(),"exit_reason":reason,
                        "exit_spread_mark":exit_mark,"pnl_per_share":pnl_per_share})
                    open_trade=None
            if open_trade: continue
            expiry=monthly_expiry(symbol_options,d)
            if expiry is None: continue
            days=(expiry-d).days
            if days<7: continue
            # Entry A: signal on close, execute next session open.
            if strategy in ("A","both") and i+1<len(g):
                bullish=(r.close>r.prior20high and r.close>r.sma50 and r.rsi14>60)
                bearish=(r.close<r.prior20low and r.close<r.sma50 and r.rsi14<40)
                if bullish or bearish:
                    nr=g.iloc[i+1]; ed=nr.date
                    ee=monthly_expiry(symbol_options,ed)
                    if ee is not None:
                        typ="C" if bullish else "P"
                        chain=option_chain(symbol_options,ed,ee,typ)
                        if chain is not None and not chain.empty:
                            strikes=sorted(chain.index.unique())
                            atm=min(strikes,key=lambda x:abs(x-nr.open))
                            shorts=[x for x in strikes if (x>atm if bullish else x<atm)]
                            short=(min(shorts) if bullish and shorts else max(shorts) if shorts else None)
                            # Select two listed strike intervals from ATM, not an assumed strike grid.
                            if short is not None:
                                candidates=[x for x in strikes if (x>atm if bullish else x<atm)]
                                short=(candidates[1] if len(candidates)>=2 and bullish else
                                       candidates[-2] if len(candidates)>=2 else None)
                            a=quote(symbol_options,ed,ee,typ,atm); b=quote(symbol_options,ed,ee,typ,short) if short is not None else None
                            if a is not None and b is not None and a.open>0 and b.open>0:
                                debit=float(a.open)-float(b.open)+slip(a.open)+slip(b.open)
                                width=abs(float(short)-float(atm))
                                if 0<debit<=0.60*width:
                                    open_trade={"symbol":symbol,"strategy":"A","kind":"debit","type":typ,
                                        "bull":bullish,"expiry":ee,"long":atm,"short":short,
                                        "entry_date":ed.date().isoformat(),"entry_mark":debit,
                                        "risk":debit,"max_profit":width-debit,"entry_i":i+1,
                                        "level":float(r.close)}
                                    continue
            # Entry B: first observed session of each ISO week, based on prior completed week.
            if strategy in ("B","both"):
                wk=d.isocalendar()[:2]
                prior_wk=g.iloc[i-1].date.isocalendar()[:2] if i>0 else None
                if wk!=prior_wk and wk!=last_b_entry_week:
                    last_b_entry_week=wk
                    hist=g.iloc[:i]
                    if len(hist)>=10:
                        hist=hist.copy(); hist["week"]=hist.date.dt.to_period("W-FRI")
                        weekly=hist.groupby("week").agg(close=("close","last"),high=("high","max"),low=("low","min"))
                        if len(weekly)>=10:
                            prev=weekly.iloc[-1]; avg=weekly.close.tail(10).mean()
                            bull=prev.close>avg
                            typ="P" if bull else "C"
                            target=prev.low*0.99 if bull else prev.high*1.01
                            chain=option_chain(symbol_options,d,expiry,typ)
                            if chain is not None and not chain.empty:
                                # Use closest compliant listed short strike and two listed strikes outward.
                                strikes=sorted(chain.index.unique())
                                compliant=[x for x in strikes if (x<target if bull else x>target)]
                                if compliant:
                                    short=max(compliant) if bull else min(compliant)
                                    outward=[x for x in strikes if (x<short if bull else x>short)]
                                    long=(sorted(outward)[-2] if bull and len(outward)>=2 else
                                          sorted(outward)[1] if not bull and len(outward)>=2 else None)
                                    # If the short strike is already beyond spot, skip.
                                    if long is not None and ((bull and short<r.open) or (not bull and short>r.open)):
                                        s=quote(symbol_options,d,expiry,typ,short); l=quote(symbol_options,d,expiry,typ,long)
                                        if s is not None and l is not None and s.open>0 and l.open>0:
                                            credit=float(s.open)-float(l.open)-slip(s.open)-slip(l.open)
                                            width=abs(float(short)-float(long))
                                            if 0 < credit < width and credit>=0.10*width:
                                                open_trade={"symbol":symbol,"strategy":"B","kind":"credit","type":typ,
                                                    "bull":bull,"expiry":expiry,"long":long,"short":short,
                                                    "entry_date":d.date().isoformat(),"entry_mark":credit,
                                                    "credit":credit,"max_loss":width-credit,"entry_i":i,
                                                    "level":float(prev.low if bull else prev.high)}
                                                # B enters at today's open, so today's close is its first exit check.
                                                same_day=spread_mark(symbol_options,d,expiry,typ,long,short)
                                                if same_day is not None:
                                                    mark,cost=same_day
                                                    reason,pnl=exit_decision(open_trade,mark,cost,float(r.close),days,0)
                                                    if reason:
                                                        all_rows.append({**open_trade,"exit_date":d.date().isoformat(),
                                                            "exit_reason":reason,"exit_spread_mark":mark,
                                                            "pnl_per_share":pnl})
                                                        open_trade=None
                                                continue
        # Preserve any position still open at the end of this symbol's sample.
        if open_trade:
            all_rows.append({**open_trade,"exit_date":None,"exit_reason":"open_at_end_of_data",
                             "exit_spread_mark":None,"pnl_per_share":float("nan")})
    return pd.DataFrame(all_rows)

def summarize_trades(trades):
    def stats(frame):
        values=frame.pnl_per_share.dropna() if not frame.empty else pd.Series(dtype=float)
        wins=values[values>0]; losses=values[values<0]
        result={"trades":int(len(frame)),"priced_trades":int(len(values)),
                "unpriced_or_open_trades":int(len(frame)-len(values))}
        if len(values):
            ordered=frame.dropna(subset=["pnl_per_share"]).sort_values("exit_date")
            equity=ordered.pnl_per_share.cumsum()
            drawdown=equity-equity.cummax().clip(lower=0)
            result.update({
                "win_rate_pct":round(float((values>0).mean()*100),2),
                "total_pnl_per_share":round(float(values.sum()),4),
                "avg_pnl_per_share":round(float(values.mean()),4),
                "max_drawdown_per_share":round(float(drawdown.min()),4),
                "profit_factor":round(float(wins.sum()/abs(losses.sum())),4) if len(losses) and losses.sum()!=0 else None
            })
        return result
    output={"pnl_unit":"INR per underlying share; not multiplied by exchange lot size",
            "cost_scope":"3% per option leg, minimum INR 0.20; brokerage, STT, exchange charges and taxes excluded",
            "overall":stats(trades)}
    if not trades.empty:
        output["by_strategy"]={str(name):stats(group) for name,group in trades.groupby("strategy")}
        output["exit_reasons"]={str(name):int(count) for name,count in trades.exit_reason.value_counts().items()}
    return output

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--underlying",required=True); p.add_argument("--options",required=True)
    p.add_argument("--strategy",choices=["A","B","both"],default="both")
    p.add_argument("--out",default="backtest-results")
    p.add_argument("--options-chunk-size", type=int, default=250_000)
    a=p.parse_args()
    if a.options_chunk_size < 1:
        p.error("--options-chunk-size must be positive")
    trades=run_backtest_from_csv(a.underlying,a.options,a.strategy,a.options_chunk_size)
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    trades.to_csv(out/"trades.csv",index=False)
    summary=summarize_trades(trades)
    import json
    (out/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary,indent=2))

if __name__=="__main__": main()
