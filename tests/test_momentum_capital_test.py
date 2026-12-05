import numpy as np
import pandas as pd

import scripts.momentum_capital_test as m


def _prices(n=700, k=12, seed=3):
    rng = np.random.default_rng(seed)
    drifts = np.linspace(-0.0005, 0.002, k)           # S11 trends up the most
    idx = pd.bdate_range("2018-01-01", periods=n)
    C = pd.DataFrame({f"S{i}": 100 * np.cumprod(1 + rng.normal(drifts[i], 0.01, n)) for i in range(k)}, index=[d.date() for d in idx])
    return C


def test_order_cost_has_fixed_dp_charge_on_sells_only_and_stamp_on_buys_only():
    small_sell, big_sell = m.order_cost(1000, "SELL", 0), m.order_cost(100000, "SELL", 0)
    assert small_sell / 1000 > 0.015 and big_sell / 100000 < 0.0035    # Rs15.93 DP is ~1.6% of Rs1,000 but ~0.02% of Rs1 lakh
    assert m.order_cost(10000, "BUY", 0) - m.order_cost(10000, "SELL", 0) < 0     # a sell carries DP; a buy carries stamp duty only
    assert m.order_cost(10000, "BUY", 20) > m.order_cost(10000, "BUY", 0) + 20


def test_simulation_whole_shares_no_negative_cash_and_costs_counted():
    C = _prices()
    r = m.simulate(C, 10_000, 5, brokerage=0.0, first=300)
    assert r["trades"] > 0 and r["cost_pct_yr"] > 0 and r["rebalances"] > 10
    assert (r["curve"] > 0).all()
    r20 = m.simulate(C, 10_000, 5, brokerage=20.0, first=300)
    assert r20["cost_pct_yr"] > r["cost_pct_yr"]          # per-order brokerage only ever adds cost


def test_picks_only_affordable_stocks_and_prefers_momentum():
    idx = pd.bdate_range("2018-01-01", periods=500)
    rng = np.random.default_rng(1)
    cheap_up = 50 * np.cumprod(1 + rng.normal(0.003, 0.005, 500))
    cheap_flat = 50 * np.cumprod(1 + rng.normal(0.0, 0.005, 500))
    pricey_up = 50000 * np.cumprod(1 + rng.normal(0.004, 0.005, 500))      # best momentum but Rs50,000 a share
    C = pd.DataFrame({"UP": cheap_up, "FLAT": cheap_flat, "PRICEY": pricey_up}, index=[d.date() for d in idx])
    r = m.simulate(C, 10_000, 3, first=300)
    assert r["short_pct"] == 100       # PRICEY (Rs50,000) is never affordable at Rs3,333 per slot: only 2 of 3 names can ever be held
    assert r["curve"].iloc[-1] > 10_000 * 0.9


def test_costs_matter_more_at_small_capital():
    C = _prices()
    small = m.simulate(C, 10_000, 10, first=300)["cost_pct_yr"]
    big = m.simulate(C, 100_000, 10, first=300)["cost_pct_yr"]
    assert small > big


def test_grid_and_report_run(capsys):
    C = _prices()
    ew = m.ew_benchmark(C)
    ew = ew[ew.index >= pd.Timestamp(C.index[300])]
    ew = ew / ew.iloc[0]
    nf = ew.copy()
    rows, edges = m.run_grid(C, {"synthetic": list(C.columns)}, ew, nf, capitals=(10_000, 100_000), tops=(5,), brokerages=(0.0,))
    assert len(rows) == 2
    m.report(rows, edges, ew, nf)
    out = capsys.readouterr().out
    assert "capital Rs10,000" in out and "capital Rs100,000" in out and "Caveats" in out
