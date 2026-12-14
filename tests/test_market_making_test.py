import numpy as np
import pandas as pd

import scripts.market_making_test as m


def _tape(n=4000, seed=0, drift=0.0):
    """Alternating sell/buy aggressor trades bouncing between bid 99.9 and ask 100.1, with an optional trend."""
    rng = np.random.default_rng(seed)
    mid = 100 + np.cumsum(rng.normal(drift, 0.0, n))
    mk = rng.random(n) < 0.5
    p = np.where(mk, mid - 0.1, mid + 0.1)
    t = 1_700_000_000_000 + np.arange(n) * 2000
    return pd.DataFrame({"p": p, "q": 10.0, "t": t, "m": mk})


def test_flat_bouncing_market_earns_the_spread_and_fees_cut_it():
    tr = _tape()
    free = m.simulate(tr, 0.0, 0.001)
    paid = m.simulate(tr, 0.001, 0.001)
    assert free["fills"] > 100 and free["net"] > 0
    assert paid["net"] < free["net"]                                  # 10 bps fee > 20 bps spread / 2 per fill would eat most of it
    assert free["spread_bps"] > 19


def test_trending_market_builds_inventory_risk():
    tr = _tape()
    tr["p"] = tr["p"] - np.linspace(0, 5, len(tr))                     # price slides 5% while we keep buying the bid
    r = m.simulate(tr, 0.0, 0.001)
    assert r["net"] < m.simulate(_tape(), 0.0, 0.001)["net"]
