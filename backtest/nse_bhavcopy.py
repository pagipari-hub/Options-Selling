#!/usr/bin/env python3
"""Download and normalize official NSE daily cash and F&O bhavcopies.

Supports legacy archives through 2024-07-05 and UDiFF archives from 2024-07-08.
Unavailable dates are recorded; the downloader does not silently invent rows.
"""
from __future__ import annotations
import argparse, io, zipfile
from datetime import date, timedelta
from pathlib import Path
import pandas as pd
import requests

CUTOVER = date(2024, 7, 8)
HEADERS = {"User-Agent":"Mozilla/5.0 (compatible; research-backtest/1.0)",
           "Accept":"*/*", "Referer":"https://www.nseindia.com/"}

def _csv_from_zip(content):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        names=[n for n in z.namelist() if n.lower().endswith(".csv")]
        if not names: raise ValueError("ZIP contains no CSV")
        return pd.read_csv(z.open(names[0]))

def _download(session, url):
    r=session.get(url,timeout=30)
    if r.status_code != 200 or not r.content.startswith(b"PK"):
        return None
    return _csv_from_zip(r.content)

def _date_range(start,end):
    d=start
    while d<=end:
        if d.weekday()<5: yield d
        d+=timedelta(days=1)

def _nse_urls(d):
    mon=d.strftime("%b").upper()
    if d>=CUTOVER:
        stamp=d.strftime("%Y%m%d")
        return (f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{stamp}_F_0000.csv.zip",
                f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{stamp}_F_0000.csv.zip")
    ds=d.strftime("%d"); year=d.strftime("%Y")
    return (f"https://archives.nseindia.com/content/historical/DERIVATIVES/{year}/{mon}/fo{ds}{mon}{year}bhav.csv.zip",
            f"https://archives.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{ds}{mon}{year}bhav.csv.zip")

def _normalize_fo(df,d):
    df.columns=[str(c).strip() for c in df.columns]
    if "TckrSymb" in df.columns:
        x=df[df["FinInstrmTp"].astype(str).str.upper().eq("STO")].copy()
        rename={"TckrSymb":"symbol","XpryDt":"expiry","StrkPric":"strike",
                "OptnTp":"option_type","OpnPric":"open","HghPric":"high",
                "LwPric":"low","ClsPric":"close"}
        x=x.rename(columns=rename)
        x["option_type"]=x.option_type.map({"CE":"C","PE":"P"})
    else:
        x=df[df["INSTRUMENT"].astype(str).str.upper().isin(["OPTSTK"])].copy()
        x=x.rename(columns={"SYMBOL":"symbol","EXPIRY_DT":"expiry","STRIKE_PR":"strike",
            "OPTION_TYP":"option_type","OPEN":"open","HIGH":"high","LOW":"low","CLOSE":"close"})
        x["option_type"]=x.option_type.map({"CE":"C","PE":"P"})
    required=["symbol","expiry","strike","option_type","open","high","low","close"]
    if any(c not in x for c in required): raise ValueError("Unrecognized NSE F&O bhavcopy schema")
    x=x[required].copy()
    x["date"]=pd.Timestamp(d)
    x["symbol"]=x.symbol.astype(str).str.strip().str.upper()
    for c in ["strike","open","high","low","close"]: x[c]=pd.to_numeric(x[c],errors="coerce")
    x["expiry"]=pd.to_datetime(x.expiry,errors="coerce",dayfirst=("EXPIRY_DT" in df.columns))
    return x.dropna(subset=required)

def _normalize_cash(df,d):
    df.columns=[str(c).strip() for c in df.columns]
    if "TckrSymb" in df.columns:
        x=df[df["SctySrs"].astype(str).str.upper().eq("EQ")].copy()
        x=x.rename(columns={"TckrSymb":"symbol","OpnPric":"open","HghPric":"high",
                            "LwPric":"low","ClsPric":"close"})
    else:
        x=df[df["SERIES"].astype(str).str.upper().eq("EQ")].copy()
        x=x.rename(columns={"SYMBOL":"symbol","OPEN":"open","HIGH":"high","LOW":"low","CLOSE":"close"})
    required=["symbol","open","high","low","close"]
    if any(c not in x for c in required): raise ValueError("Unrecognized NSE cash bhavcopy schema")
    x=x[required].copy(); x["date"]=pd.Timestamp(d)
    x["symbol"]=x.symbol.astype(str).str.strip().str.upper()
    for c in ["open","high","low","close"]: x[c]=pd.to_numeric(x[c],errors="coerce")
    return x.dropna(subset=required)

def collect(start,end,out):
    out=Path(out); out.mkdir(parents=True,exist_ok=True)
    session=requests.Session(); session.headers.update(HEADERS)
    # Warm NSE session once; archive endpoints may still reject automated requests.
    try: session.get("https://www.nseindia.com",timeout=15)
    except requests.RequestException: pass
    fo_parts=[]; cash_parts=[]; missing=[]
    for d in _date_range(start,end):
        fu,cu=_nse_urls(d)
        try:
            fo=_download(session,fu); cash=_download(session,cu)
            if fo is None or cash is None:
                # Both archives absent normally means a weekend/market holiday;
                # only one side present is a genuine partial-session failure.
                if fo is not None or cash is not None:
                    missing.append({"date":d.isoformat(),"fo":fo is not None,"cash":cash is not None})
                continue
            fo_parts.append(_normalize_fo(fo,d)); cash_parts.append(_normalize_cash(cash,d))
            print(f"{d}: F&O {len(fo_parts[-1])} option rows; cash {len(cash_parts[-1])} EQ rows")
        except Exception as e:
            missing.append({"date":d.isoformat(),"error":str(e)})
            print(f"{d}: ERROR {e}")
    if not fo_parts or not cash_parts: raise RuntimeError("No complete NSE cash + F&O sessions downloaded")
    fo=pd.concat(fo_parts,ignore_index=True).drop_duplicates(
        ["date","symbol","expiry","option_type","strike"],keep=False)
    cash=pd.concat(cash_parts,ignore_index=True).drop_duplicates(["date","symbol"],keep=False)
    fo.to_csv(out/"options.csv",index=False); cash.to_csv(out/"underlying.csv",index=False)
    pd.DataFrame(missing).to_csv(out/"missing_sessions.csv",index=False)
    print(f"Saved {len(cash)} underlying rows, {len(fo)} option rows; {len(missing)} incomplete sessions")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--start",default="2019-01-01"); p.add_argument("--end",required=True)
    p.add_argument("--out",default="nse-data")
    a=p.parse_args()
    collect(date.fromisoformat(a.start),date.fromisoformat(a.end),a.out)
if __name__=="__main__": main()
