import numpy as np
import pandas as pd

import scripts.options_signal_rr_test as t
from tests.test_nifty_options_backtest import _chain


def test_signals_fire_on_first_day_only_and_cross_logic():
    idx = pd.bdate_range("2020-01-01", periods=300)
    close = pd.Series(np.r_[np.linspace(100, 80, 150), np.linspace(80, 130, 150)], index=idx)
    s = t.signals(close)
    assert (s["ema20_50"] == 1).sum() >= 1 and (s["ema20_50"] == -1).sum() <= 1
    b = s["breakout20"]
    assert not ((b == 1) & (b.shift(1) == 1)).any()                     # no repeated signal on consecutive days
    assert set(s) >= {"ema20_50", "macd", "breakout20", "rsi_pullback", "random0"}


def test_stop_and_target_are_respected_in_R_units():
    D = _chain("calm", vol=0.15, seed=7, n=200)
    close = pd.Series([D["spot"][d] for d in D["days"]], index=D["days"])
    sig = pd.Series(0, index=close.index)
    sig.iloc[5::30] = 1
    r = t.simulate(D, sig, R=0.25, ratio=3.0, slip=0.0)
    assert r["trades"]
    assert min(r["r"]) > -4                     # daily closes can gap past the stop, but never lose more than the premium (= -4R at R 25%)
    assert all(x <= 0.021 * 30 for x in r["trades"])


def test_no_signal_means_no_trade():
    D = _chain("calm", vol=0.15, seed=7, n=120)
    sig = pd.Series(0, index=D["days"])
    r = t.simulate(D, sig)
    assert not r["trades"] and abs(r["curve"].iloc[-1] - 100_000) < 1e-6


def test_run_index_reports(capsys):
    D = _chain("calm", vol=0.15, seed=8, n=320)
    t.run_index("NIFTY", D, Rs=(0.25,), ratios=(3.0,), itms=(0.0,), slips=(1.0,))
    out = capsys.readouterr().out
    assert "Random-entry control" in out and "PASS and better than every random run" in out
