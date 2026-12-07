import io
import csv
from datetime import date

import numpy as np
import pandas as pd

import scripts.nifty_options_backtest as b
import scripts.nse_options_data as dl
from scripts.momentum_options_test import bs_price


def test_parse_old_and_new_formats():
    old = [{"INSTRUMENT": "OPTIDX", "SYMBOL": "NIFTY", "EXPIRY_DT": "05-Jan-2023", "STRIKE_PR": "18000", "OPTION_TYP": "CE", "SETTLE_PR": "120.5",
            "OPEN_INT": "100", "CONTRACTS": "7"}, {"INSTRUMENT": "OPTSTK", "SYMBOL": "NIFTY", "EXPIRY_DT": "05-Jan-2023", "STRIKE_PR": "1", "OPTION_TYP": "CE",
            "SETTLE_PR": "1", "OPEN_INT": "1", "CONTRACTS": "1"}]
    new = [{"FinInstrmTp": "IDO", "TckrSymb": "NIFTY", "XpryDt": "2025-01-23", "StrkPric": "24800.00", "OptnTp": "PE", "SttlmPric": "94.95",
            "OpnIntrst": "14400", "TtlTradgVol": "273", "NewBrdLotQty": "75"}, {"FinInstrmTp": "IDO", "TckrSymb": "BANKNIFTY", "XpryDt": "2025-01-23",
            "StrkPric": "1", "OptnTp": "PE", "SttlmPric": "1", "OpnIntrst": "1", "TtlTradgVol": "1", "NewBrdLotQty": "30"}]
    o, n = dl.parse_rows(old, date(2023, 1, 3)), dl.parse_rows(new, date(2025, 1, 2))
    nb = dl.parse_rows(new, date(2025, 1, 2), ("NIFTY", "BANKNIFTY"))
    assert {r["sym"] for r in nb} == {"NIFTY", "BANKNIFTY"}
    assert len(o) == 1 and o[0]["strike"] == 18000 and o[0]["expiry"] == date(2023, 1, 5)
    assert len(n) == 1 and n[0]["typ"] == "PE" and n[0]["lot"] == "75"


def test_url_switches_format_at_cutover():
    assert "historical/DERIVATIVES/2023/JAN/fo03JAN2023bhav" in dl.url_for(date(2023, 1, 3))
    assert "BhavCopy_NSE_FO_0_0_0_20250102_F_0000" in dl.url_for(date(2025, 1, 2))


def test_reduce_day_spot_from_put_call_parity_and_band():
    d = date(2025, 1, 2)
    rows = []
    for k in (23000, 24000, 24200, 25000, 30000):
        rows += [{"expiry": date(2025, 1, 9), "strike": float(k), "typ": "CE", "settle": max(24200 - k, 0) + 50.0, "oi": 1, "vol": 1, "lot": ""},
                 {"expiry": date(2025, 1, 9), "strike": float(k), "typ": "PE", "settle": max(k - 24200, 0) + 50.0, "oi": 1, "vol": 1, "lot": ""}]
    out = dl.reduce_day(rows, d)
    assert abs(out[0]["spot"] - 24200) < 40 and 30000 not in {r["strike"] for r in out}


def _chain(path, vol=0.15, n=140, seed=1, drift=0.0, pvol=None):
    """Synthetic Black-Scholes chain on a random-walk spot, weekly expiries every 7 days."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2023-01-02", periods=n)
    spot = 20000.0
    rows = []
    exps = pd.date_range("2023-01-05", periods=40, freq="7D")
    for d in days:
        spot *= 1 + rng.normal(drift, (pvol or vol) / np.sqrt(252))
        if path == "crash" and d > days[40]:
            spot *= 0.99
        for e in exps:
            dd = (e - d).days
            if dd < 0 or dd > 45:
                continue
            for k in range(int(spot * 0.88 // 100 * 100), int(spot * 1.12 // 100 * 100), 100):
                for t, call in (("CE", True), ("PE", False)):
                    px = bs_price(spot, k, dd / 365, vol, call, rate=0.0)
                    if px > 0.05:
                        rows.append({"date": d, "expiry": e, "strike": k, "typ": t, "settle": round(px, 2), "spot": round(spot, 2), "lot": 75})
    return b.build(pd.DataFrame(rows))


def test_condor_makes_money_when_market_is_calm_and_loss_is_capped_in_a_crash():
    calm = _chain("calm", vol=0.08, seed=2)
    r = b.simulate(calm, "condor", 7, 1.0, "expiry", 0.0)
    assert len(r["trades"]) >= 5 and r["curve"].iloc[-1] > 100_000 * 0.9
    crash = _chain("crash", vol=0.12, seed=3)
    rc = b.simulate(crash, "condor", 7, 1.0, "expiry", 1.0)
    assert min(rc["trades"]) > -0.12            # one trade can lose about the 5% risk budget plus costs, never far more


def test_straddle_control_loses_to_costs_in_a_flat_market_and_grid_report(capsys):
    D = _chain("flat", vol=0.15, pvol=0.03, seed=4)   # options priced at 15% vol, market only moves 3%
    r = b.simulate(D, "straddle_long", 7, 1.0, "expiry", 1.0)
    assert r["curve"].iloc[-1] < 100_000 and r["cost_pct_yr"] > 0
    nf = pd.Series([D["spot"][d] for d in D["days"]], index=D["days"])
    nf = nf / nf.iloc[0]
    rows, edges = b.run_grid(D, nf, strats=("put_spread",), dtes=(7,), ks=(1.0,), exits=("expiry",), slips=(1.0,))
    b.report(rows, edges, nf, D["lot"])
    assert "Passing" in capsys.readouterr().out and len(rows) == 1


def test_expiry_day_uses_final_settlement_price_as_spot_and_intrinsic_values():
    d = date(2025, 1, 9)                     # real NSE files: SETTLE_PR of every expiring contract is the underlying's final settlement price
    rows = []
    for k in (23500, 24000, 24200, 24500):
        for typ in ("CE", "PE"):
            rows.append({"expiry": d, "strike": float(k), "typ": typ, "settle": 24210.0, "oi": 1, "vol": 1, "lot": ""})
    out = dl.reduce_day(rows, d)
    assert all(abs(r["spot"] - 24210) < 1e-6 for r in out)
    ce = {r["strike"]: r["settle"] for r in out if r["typ"] == "CE"}
    pe = {r["strike"]: r["settle"] for r in out if r["typ"] == "PE"}
    assert ce[24000.0] == 210 and 24500.0 not in ce and pe[24500.0] == 290 and 24000.0 not in pe


def test_expired_unlisted_leg_is_worth_zero_on_expiry_day():
    D = _chain("calm", vol=0.08, seed=2)
    r = b.simulate(D, "straddle_long", 7, 1.0, "expiry", 0.0)
    assert 0.2 < np.mean([t > 0 for t in r["trades"]]) < 0.8     # a fair-priced straddle on a random walk is not a 90% winner


def test_expiry_day_with_unlisted_zero_rows_does_not_crash():
    d = date(2025, 1, 9)
    rows = [{"expiry": d, "strike": float(k), "typ": t, "settle": 24210.0 if k == 24200 else 0.0, "oi": 1, "vol": 1, "lot": ""}
            for k in (24000, 24200) for t in ("CE", "PE")]
    out = dl.reduce_day(rows, d)
    assert out and all(abs(r["spot"] - 24210) < 1e-6 for r in out)
