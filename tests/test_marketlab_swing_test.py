import numpy as np
import pandas as pd

import scripts.marketlab_swing_test as m


def _trades(n_per=60, drift_by_period=(0.5, 0.5, 0.5), bench=0.1):
    """Synthetic trade log over three equal date blocks; every trade nets `drift` % and the benchmark is `bench` % over the same window."""
    rows = []
    start = pd.Timestamp("2018-01-01")
    for p, d in enumerate(drift_by_period):
        for i in range(n_per):
            d_in = start + pd.Timedelta(days=p * 400 + i * 3)
            rows.append({"strat": "A", "exit": "x", "d_in": d_in, "d_out": d_in + pd.Timedelta(days=5), "days": 5, "net": d, "gross": d})
    t = pd.DataFrame(rows)
    ew = pd.Series(np.cumprod(np.full(2500, 1 + bench / 100 / 5)), index=pd.date_range("2017-12-01", periods=2500))
    return t, ew


def test_split_periods_cover_all_dates_in_three_blocks():
    t, _ = _trades()
    edges = m.split_periods(t.d_in)
    assert len(edges) == 4 and edges[0] == t.d_in.min() and edges[-1] > t.d_in.max()
    per = [((t.d_in >= edges[i]) & (t.d_in < edges[i + 1])).sum() for i in range(3)]
    assert sum(per) == len(t) and min(per) >= 55


def test_robust_needs_positive_net_and_positive_excess_in_every_period():
    t, ew = _trades(drift_by_period=(0.8, 0.8, 0.8), bench=0.05)
    S, _ = m.score(m.annotate(t, ew))
    assert bool(S.robust.iloc[0]) and bool(S.pos_all3.iloc[0])
    # positive net everywhere but it LOSES to buy-and-hold in period 3 -> positive-in-all-3 yes, robust no
    t2, ew2 = _trades(drift_by_period=(0.8, 0.8, 0.05), bench=0.3)
    S2, _ = m.score(m.annotate(t2, ew2))
    assert bool(S2.pos_all3.iloc[0]) and not bool(S2.robust.iloc[0])
    # negative net in one period -> neither
    t3, ew3 = _trades(drift_by_period=(0.8, -0.3, 0.8), bench=0.0)
    S3, _ = m.score(m.annotate(t3, ew3))
    assert not bool(S3.pos_all3.iloc[0]) and not bool(S3.robust.iloc[0])


def test_too_few_trades_in_a_period_is_not_robust():
    t, ew = _trades(n_per=10, drift_by_period=(0.8, 0.8, 0.8), bench=0.0)
    S, _ = m.score(m.annotate(t, ew))
    assert not bool(S.robust.iloc[0])


def test_excess_is_net_minus_benchmark_over_the_holding_window():
    t, ew = _trades(drift_by_period=(1.0, 1.0, 1.0), bench=0.5)
    a = m.annotate(t, ew)
    assert abs(a.excess.mean() - (1.0 - a.bench.mean())) < 1e-9 and a.bench.mean() > 0.3


def test_ew_benchmark_ignores_split_like_jumps_and_report_runs(capsys):
    idx = pd.bdate_range("2018-01-01", periods=300)
    C = pd.DataFrame({"A": np.linspace(100, 130, 300), "B": np.linspace(50, 60, 300)}, index=[d.date() for d in idx])
    C.iloc[150, 0] *= 2  # a 100% bad print on one stock: filtered at the 35% cap, must not explode the benchmark
    ew = m.ew_benchmark(C)
    assert ew.iloc[-1] < 1.5
    t, ew2 = _trades()
    S, edges = m.score(m.annotate(t, ew2))
    m.report(S, edges, m.annotate(t, ew2), ew2, "synthetic", 5)
    out = capsys.readouterr().out
    assert "market-lab SWING strategies" in out and "ROBUST" in out and "Caveats" in out
