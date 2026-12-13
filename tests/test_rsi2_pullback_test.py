import numpy as np
import pandas as pd

import scripts.rsi2_pullback_test as m


def _df(n=600, seed=1, drift=0.0005):
    rng = np.random.default_rng(seed)
    c = 100 * np.cumprod(1 + rng.normal(drift, 0.012, n))
    idx = pd.bdate_range("2015-01-01", periods=n)
    return pd.DataFrame({"open": c * (1 + rng.normal(0, 0.002, n)), "close": c}, index=idx)


def test_entries_need_uptrend_and_low_rsi_and_fill_next_open():
    d = m.prep(_df())
    e = m.signal_entries(d, 10)
    assert e and all(d["elig"].iloc[i] and d["rsi2"].iloc[i] < 10 for i in e)
    tr = m.run_trades(d, e, "sma5", 0.0)
    i = e[0] + 1
    assert tr[0][0] == d.index[i]                       # bought at the next bar
    assert all(t[1] > t[0] for t in tr)


def test_one_position_at_a_time_and_costs_reduce_returns():
    d = m.prep(_df())
    e = m.signal_entries(d, 10)
    t0, t1 = m.run_trades(d, e, "sma5", 0.0), m.run_trades(d, e, "sma5", 0.002)
    assert len(t0) == len(t1)
    assert all(b[0] >= a[1] for a, b in zip(t0, t0[1:]))   # no overlap
    assert np.mean([x[2] for x in t1]) < np.mean([x[2] for x in t0])


def test_random_control_uses_eligible_days_and_report_runs(capsys):
    d = m.prep(_df())
    rng = np.random.default_rng(0)
    r = m.random_entries(d, 20, rng)
    assert all(d["elig"].iloc[i] for i in r)
    m.report_group("SYN", {"SYN": d}, "US", thrs=(10,), modes=("sma5",), single=True)
    out = capsys.readouterr().out
    assert "beats" in out and "compounded vs buy&hold" in out
