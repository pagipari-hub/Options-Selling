import pandas as pd
from backtest.nse_bhavcopy import _normalize_fo, _normalize_cash, _nse_urls
from datetime import date

def test_legacy_fno_normalization():
    frame = pd.DataFrame([{
        "INSTRUMENT":"OPTSTK","SYMBOL":"ABC","EXPIRY_DT":"25-JAN-2024",
        "STRIKE_PR":100,"OPTION_TYP":"CE","OPEN":4,"HIGH":5,"LOW":3,"CLOSE":4.5
    }, {
        "INSTRUMENT":"FUTSTK","SYMBOL":"ABC","EXPIRY_DT":"25-JAN-2024",
        "STRIKE_PR":0,"OPTION_TYP":"XX","OPEN":4,"HIGH":5,"LOW":3,"CLOSE":4.5
    }])
    result = _normalize_fo(frame,date(2024,1,2))
    assert len(result)==1
    assert result.iloc[0].option_type=="C"
    assert result.iloc[0].expiry==pd.Timestamp("2024-01-25")

def test_udiff_fno_normalization():
    frame = pd.DataFrame([{
        "FinInstrmTp":"STO","TckrSymb":"ABC","XpryDt":"2024-07-25",
        "StrkPric":100,"OptnTp":"PE","OpnPric":4,"HghPric":5,"LwPric":3,"ClsPric":4.5
    }, {
        "FinInstrmTp":"STF","TckrSymb":"ABC","XpryDt":"2024-07-25",
        "StrkPric":0,"OptnTp":"XX","OpnPric":4,"HghPric":5,"LwPric":3,"ClsPric":4.5
    }])
    result = _normalize_fo(frame,date(2024,7,8))
    assert len(result)==1
    assert result.iloc[0].option_type=="P"
    assert result.iloc[0].expiry==pd.Timestamp("2024-07-25")

def test_legacy_cash_normalization():
    frame = pd.DataFrame([{"SERIES":"EQ","SYMBOL":"ABC","OPEN":10,"HIGH":11,"LOW":9,"CLOSE":10.5},
                          {"SERIES":"BE","SYMBOL":"XYZ","OPEN":10,"HIGH":11,"LOW":9,"CLOSE":10.5}])
    result = _normalize_cash(frame,date(2024,1,2))
    assert list(result.symbol)==["ABC"]

def test_archive_url_format_switch():
    old_fo,_ = _nse_urls(date(2024,7,5))
    new_fo,_ = _nse_urls(date(2024,7,8))
    assert "/historical/DERIVATIVES/" in old_fo
    assert "BhavCopy_NSE_FO_0_0_0_20240708_F_0000.csv.zip" in new_fo
