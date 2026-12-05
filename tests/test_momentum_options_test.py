import numpy as np
import pandas as pd

import scripts.momentum_options_test as m


def test_bs_price_parity_and_bounds():
    s, k, t, v, r = 100.0, 100.0, 0.25, 0.3, 0.07
    c, p = m.bs_price(s, k, t, v, True), m.bs_price(s, k, t, v, False)
    assert abs((c - p) - (s - k * np.exp(-r * t))) < 1e-6          # put-call parity
    assert m.bs_price(120, 100, 0, 0.3, True) == 20 and m.bs_price(80, 100, 0, 0.3, True) == 0


def test_costs_flat_fee_and_stt_only_on_sell():
    assert m.opt_cost(1000, "BUY") > 20 and m.opt_cost(1000, "SELL") > m.opt_cost(1000, "BUY")


def _prices(n=700, k=12, seed=3):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2018-01-01", periods=n)
    drifts = np.linspace(-0.0004, 0.0015, k)
    return pd.DataFrame({f"S{i}": 100 * np.cumprod(1 + rng.normal(drifts[i], 0.015, n)) for i in range(k)}, index=[d.date() for d in idx])


def test_simulation_runs_in_all_modes_and_cash_never_negative():
    C = _prices()
    for mode in ("calls", "puts", "both"):
        r = m.simulate(C, 100_000, 3, mode, 0.05, 1.0)
        assert r["n_opt"] > 0 and (r["curve"] > -1).all() and r["cost_pct_yr"] > 0


def test_trending_stocks_make_calls_beat_puts():
    C = _prices()
    calls = m.simulate(C, 100_000, 3, "calls", 0.05, 1.0)["curve"].iloc[-1]
    puts = m.simulate(C, 100_000, 3, "puts", 0.05, 1.0)["curve"].iloc[-1]
    assert calls > puts


def test_grid_and_report(capsys):
    C = _prices()
    nf = pd.Series(np.linspace(1, 2, len(C) - 300), index=pd.to_datetime(list(C.index[300:])))
    rows, edges = m.run_grid(C, nf, nf, tops=(3,), modes=("both",), prems=(0.05,), volxs=(1.0,))
    m.report(rows, edges, nf)
    assert "SYNTHETIC" in capsys.readouterr().out and len(rows) == 1
