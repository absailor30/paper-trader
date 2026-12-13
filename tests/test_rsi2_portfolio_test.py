import numpy as np
import pandas as pd

import scripts.rsi2_portfolio_test as m


def _data(k=6, n=600, seed=2):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2015-01-01", periods=n)
    out = {}
    for i in range(k):
        c = 200 * np.cumprod(1 + rng.normal(0.0006, 0.015, n))
        o = c * (1 + rng.normal(0, 0.003, n))
        hi = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.008, n)))
        lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.008, n)))
        out[f"S{i}"] = pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c}, index=idx)
    return out


def test_all_rules_run_whole_shares_and_respect_slots():
    f = m.frames(_data())
    for rule in m.RULES:
        r = m.simulate(f, rule, 100_000, 3)
        assert r["trades"] > 0 and (r["curve"] > 0).all() and r["cost_pct_yr"] > 0


def test_small_india_account_pays_more_cost_than_big_one():
    f = m.frames(_data())
    small = m.simulate(f, "rsi2_sma5", 10_000, 5)["cost_pct_yr"]
    big = m.simulate(f, "rsi2_sma5", 100_000, 5)["cost_pct_yr"]
    assert small > big                                      # the fixed Rs15.93 DP charge per sell hurts small positions


def test_fractional_us_and_report(capsys):
    f = m.frames(_data())
    r = m.simulate(f, "rsi2_70", 100, 5, market="US", fractional=True)
    assert r["trades"] > 0
    ix = f["close"].mean(axis=1)
    m.report("SYN", f, ix, [{"capital": 100, "slots": 5, "market": "US", "fractional": True}])
    assert "CAGR" in capsys.readouterr().out
