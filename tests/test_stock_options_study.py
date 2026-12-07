from datetime import date

import numpy as np
import pandas as pd

import scripts.stock_options_study as m


def _old():
    return pd.DataFrame({"INSTRUMENT": ["OPTSTK", "OPTSTK", "OPTIDX", "FUTSTK"], "SYMBOL": ["ABC", "ABC", "NIFTY", "ABC"],
                         "EXPIRY_DT": ["25-Jan-2023"] * 4, "STRIKE_PR": [100, 100, 18000, 0], "OPTION_TYP": ["CE", "PE", "CE", "XX"],
                         "SETTLE_PR": [7.0, 2.0, 50.0, 105.0], "CONTRACTS": [3, 0, 1, 1], "OPEN_INT": [10, 5, 1, 1]})


def test_normalize_both_formats():
    o = m.normalize(_old())
    assert list(o["sym"]) == ["ABC", "ABC"] and o["lot"].isna().all()
    new = pd.DataFrame({"FinInstrmTp": ["STO", "IDO"], "TckrSymb": ["XYZ", "NIFTY"], "XpryDt": ["2025-01-30"] * 2, "StrkPric": [1000.0, 1.0],
                        "OptnTp": ["PE", "CE"], "SttlmPric": [12.5, 1.0], "TtlTradgVol": [5, 1], "OpnIntrst": [9, 1], "NewBrdLotQty": [500, 75],
                        "UndrlygPric": [1010.0, 1.0]})
    n = m.normalize(new)
    assert len(n) == 1 and n["lot"].iloc[0] == 500 and n["under"].iloc[0] == 1010.0


def test_day_spots_priorities():
    # parity: C - P = 5 at K=100 with ~30 days -> spot ~ 100*exp(-0.07*T)+5
    o = m.normalize(_old())
    s = m.day_spots(o, date(2022, 12, 26))
    assert 104 < s["ABC"] < 105.1
    # expiry day: settle of expiring contracts is the underlying settlement
    e = o.copy()
    e["settle"] = 123.0
    assert m.day_spots(e, date(2023, 1, 25))["ABC"] == 123.0


def test_split_adjustment_and_detection():
    idx = pd.bdate_range("2020-01-01", periods=6)
    s = pd.Series([100, 102, 104, 52, 53, 54.0], index=idx)          # 1:2 split on day 4
    adj, sp = m.adjust_splits(s)
    assert idx[3] in sp and abs(adj.iloc[2] - 52) < 1e-9 and abs(adj.iloc[3] - 52) < 1e-9


def test_outcome_stop_target_time_and_expiry():
    d = pd.bdate_range("2023-01-02", periods=30)
    exp = d[-1]
    path = [(d[1], 9.0), (d[2], 7.4)]                     # entry 10, R 25% -> stop at 7.5
    g, xd = m.outcome(path, 10.0, exp, 0.25, 3.0, 0.0)
    assert xd == d[2] and abs(g - (7.4 / 10 - 1) / 0.25) < 1e-9
    g, xd = m.outcome([(d[1], 18.0)], 10.0, exp, 0.25, 3.0, 0.0)  # +80% >= +75% target
    assert abs(g - 3.2) < 1e-9
    g, xd = m.outcome([(d[1], 10.5), (d[-6], 10.6)], 10.0, exp, 0.25, 3.0, 0.0)   # within 7 days of expiry -> time exit
    assert xd == d[-6]
    g, _ = m.outcome([(d[1], 11.0)], 10.0, exp, 0.25, 3.0, 0.02)
    assert g < (11 / 10 - 1) / 0.25                       # slippage hurts


def test_costs_in_R_are_small_but_positive():
    c = m.cost_R(10.0, 1.0, 0.25, 0.01)
    assert 0.02 < c < 0.2


def test_portfolio_respects_max_open_and_compounds():
    t0 = pd.Timestamp("2023-01-02")
    trs = [(t0 + pd.Timedelta(days=i), t0 + pd.Timedelta(days=i + 40), 1.0) for i in range(15)]
    c = m.portfolio(trs, max_open=10)
    assert len(c) == 10 and abs(c.iloc[-1] - 100_000 * 1.10) < 1          # 10 trades of +1R at 1% risk of the entry equity
