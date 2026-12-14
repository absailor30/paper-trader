import numpy as np
import pandas as pd

import scripts.funding_carry_test as m


def _df(n=120, fund=0.0003, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2023-01-01", periods=n, freq="D")
    spot = 100 * np.cumprod(1 + rng.normal(0, 0.03, n))
    perp = spot * (1 + rng.normal(0, 0.0005, n))
    return pd.DataFrame({"spot": spot, "perp": perp, "fund": fund}, index=idx)


def test_carry_is_market_neutral_and_earns_funding():
    r, sw = m.simulate(_df(fund=0.0003), "always")
    assert sw == 1
    total = (1 + r).prod() - 1
    assert 0.010 < total < 0.03          # ~0.03%/day x 120 days / 2 capital = ~1.8%, despite 3%/day price swings


def test_negative_funding_loses_and_switch_stays_out():
    d = _df(fund=-0.0003)
    r_always, _ = m.simulate(d, "always")
    r_switch, sw = m.simulate(d, "switch")
    assert (1 + r_always).prod() < 1 and sw == 0 and (r_switch == 0).all()


def test_stats_and_thirds():
    r, _ = m.simulate(_df(), "always")
    s = m.stats(r)
    assert s["cagr"] > 0 and len(m.thirds_ret(r)) == 3
