import numpy as np
import pandas as pd

import scripts.hedged_pullback_test as m


def test_hedge_cancels_market_move_when_fully_invested_in_the_market():
    idx = pd.bdate_range("2024-01-01", periods=100)
    spy = pd.Series(100 * np.cumprod(1 + np.random.default_rng(0).normal(0, 0.01, 100)), index=idx)
    curve = 1000.0 * spy / spy.iloc[0]                            # long book that IS the market, fully invested
    invested = curve.copy()
    h = m.hedge(curve, invested, spy)
    # hedged equity should be nearly flat (only costs and the compounding mismatch of a fixed-notional hedge)
    assert (h / h.iloc[0] - 1).abs().max() < 0.10
    assert abs(h.pct_change().dropna().corr(spy.pct_change().dropna())) < 0.5


def test_describe_fields():
    idx = pd.bdate_range("2020-01-01", periods=800)
    c = pd.Series(np.linspace(1000, 1500, 800), index=idx)
    d = m.describe(c, c, [idx[0], idx[266], idx[533], idx[-1] + pd.Timedelta(days=1)])
    assert d["cagr"] > 0 and d["pos_months"] > 90 and len(d["per"]) == 3
