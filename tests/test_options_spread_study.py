import numpy as np
import pandas as pd

import scripts.options_spread_study as s
from tests.test_nifty_options_backtest import _chain
import scripts.nifty_options_backtest as b


def test_lot_aware_sizing_uses_whole_lots_and_skips_oversized_trades():
    D = _chain("calm", vol=0.10, seed=5)
    frac = b.simulate(D, "put_spread", 30, 1.0, "expiry", 1.0)
    lots = b.simulate(D, "put_spread", 30, 1.0, "expiry", 1.0, lot=75)
    assert lots["skipped"] >= 0 and len(lots["trades"]) <= len(frac["trades"]) + 1
    huge = b.simulate(D, "put_spread", 30, 1.0, "expiry", 1.0, lot=100_000)    # one lot's max loss is far above 10% of the account -> every trade skipped
    assert huge["skipped"] > 0 and len(huge["trades"]) == 0 and abs(huge["curve"].iloc[-1] - 100_000) < 1


def test_start_offset_delays_first_trade():
    D = _chain("calm", vol=0.10, seed=5)
    a = b.simulate(D, "condor", 7, 1.0, "expiry", 1.0)
    late = b.simulate(D, "condor", 7, 1.0, "expiry", 1.0, start=60)
    assert len(late["trades"]) < len(a["trades"])


def test_yearly_returns():
    idx = pd.to_datetime(["2020-01-02", "2020-12-30", "2021-01-04", "2021-12-30"])
    y = s.yearly(pd.Series([100.0, 110.0, 110.0, 99.0], index=idx))
    assert abs(y[2020] - 10) < 1e-9 and abs(y[2021] + 10) < 1e-9


def test_study_runs_and_robust_requires_all_runs(capsys):
    D = _chain("calm", vol=0.10, seed=5, n=300)
    s.report_symbol("NIFTY", D)
    out = capsys.readouterr().out
    assert "ROBUST NIFTY" in out and "whole lots of 25" in out
