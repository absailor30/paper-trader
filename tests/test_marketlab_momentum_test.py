import numpy as np
import pandas as pd

import scripts.marketlab_momentum_test as mm


def _curve(daily_ret, n=900, start="2018-01-01"):
    idx = pd.bdate_range(start, periods=n)
    return pd.Series(np.cumprod(np.full(n, 1 + daily_ret)), index=idx)


def test_thirds_and_period_stats():
    c = _curve(0.001)
    edges = mm.thirds(c.index)
    assert len(edges) == 4 and edges[0] == c.index[0] and edges[-1] > c.index[-1]
    s = mm.period_stats(c, edges[0], edges[1])
    assert 30 < s["ret"] < 40 and s["dd"] == 0.0      # steady +0.1%/day over ~300 days, no drawdown
    assert np.isnan(mm.period_stats(c, edges[3], edges[3] + pd.Timedelta(days=1))["ret"])


def test_drawdown_is_measured_inside_the_period():
    r = np.r_[np.full(100, 0.01), np.full(50, -0.02), np.full(150, 0.0)]
    c = pd.Series(np.cumprod(1 + r), index=pd.bdate_range("2018-01-01", periods=300))
    s = mm.period_stats(c, c.index[0], c.index[-1] + pd.Timedelta(days=1))
    assert -66 < s["dd"] < -60


def test_robust_requires_beating_both_benchmarks_in_every_period():
    ew, nf = _curve(0.0005), _curve(0.0004)
    edges = mm.thirds(ew.index)
    good = _curve(0.0015)
    rows = mm.evaluate({"good": good, "bad": _curve(0.0001)}, ew, nf, edges)
    byname = {r["name"]: r for r in rows}
    assert byname["good"]["pass"] and not byname["bad"]["pass"]
    # ahead in two periods but behind the equal-weight benchmark in the third -> not robust
    idx = ew.index
    mixed = pd.Series(np.cumprod(np.r_[np.full(600, 1.0015), np.full(300, 0.9995)]), index=idx)
    assert not mm.evaluate({"m": mixed}, ew, nf, edges)[0]["pass"]


def test_report_lists_every_variant_and_caveats(capsys):
    ew, nf = _curve(0.0005), _curve(0.0004)
    edges = mm.thirds(ew.index)
    rows = mm.evaluate({"top 10, Nifty>200DMA filter": _curve(0.0015), "top 20, no filter": _curve(0.0001)}, ew, nf, edges)
    mm.report(rows, edges)
    out = capsys.readouterr().out
    assert "top 10" in out and "top 20" in out and "ROBUST" in out and "Passing variants: 1 of 2" in out and "Caveats" in out
