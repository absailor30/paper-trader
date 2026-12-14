"""Crypto FUNDING CARRY (market-neutral): buy the coin on spot and short the same amount on the USD-M perpetual. Price moves cancel; the short
receives the funding rate whenever it is positive (and pays when negative). Real Binance history from data.binance.vision.
Daily simulation: return = (spot daily return - perp daily return) + funding paid to the short that day; notional rebalanced daily (cost of the
small rebalance ignored). Capital = 2 x notional (spot paid in full + 1x margin for the short) -> account return = position return / 2.
Strategies: ALWAYS on (fees once), and SWITCH on only while the trailing 7-day average funding is above the cost of getting in and out (re-checked
daily; every switch pays taker fees on both legs: spot 0.1% + perp 0.05% per side). Scored on 3 periods + worst month + share of profitable days.
Our code only; run via the funding-carry-test workflow."""
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.binance_vision import get_zip_csv, months  # noqa: E402

SYMS = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT")
FEE_SPOT, FEE_PERP = 0.001, 0.0005       # taker, per side


def _ms(x):
    """Binance timestamps are ms (newer files can be us) -> pandas datetime."""
    x = pd.to_numeric(x)
    return pd.to_datetime(np.where(x > 1e14, x // 1000, x), unit="ms")


def load_symbol(sym, mlist):
    with ThreadPoolExecutor(8) as ex:
        fr = list(ex.map(lambda m: get_zip_csv(f"futures/um/monthly/fundingRate/{sym}/{sym}-fundingRate-{m}.zip"), mlist))
        sk = list(ex.map(lambda m: get_zip_csv(f"spot/monthly/klines/{sym}/1d/{sym}-1d-{m}.zip"), mlist))
        pk = list(ex.map(lambda m: get_zip_csv(f"futures/um/monthly/klines/{sym}/1d/{sym}-1d-{m}.zip"), mlist))
    fr = pd.concat([f for f in fr if f is not None]) if any(f is not None for f in fr) else None
    if fr is None:
        return None

    def kl(parts):
        parts = [p for p in parts if p is not None]
        if not parts:
            return None
        k = pd.concat([p.iloc[:, :5].set_axis(["t", "o", "h", "l", "c"], axis=1) for p in parts])
        s = pd.Series(k["c"].astype(float).values, index=_ms(k["t"]).normalize())
        return s[~s.index.duplicated()].sort_index()

    spot, perp = kl(sk), kl(pk)
    if spot is None or perp is None:
        return None
    f = pd.Series(fr["last_funding_rate"].astype(float).values, index=_ms(fr["calc_time"]).normalize()).groupby(level=0).sum()
    df = pd.DataFrame({"spot": spot, "perp": perp, "fund": f}).dropna(subset=["spot", "perp"]).fillna({"fund": 0.0})
    return df


def simulate(df, mode="always", look=7):
    """-> daily account returns (capital = 2 x notional) and number of switches."""
    rs, rp = df["spot"].pct_change().fillna(0), df["perp"].pct_change().fillna(0)
    pos_ret = (rs - rp) + df["fund"]                     # per unit notional: short perp earns +funding
    round_trip = 2 * (FEE_SPOT + FEE_PERP)
    if mode == "always":
        on = pd.Series(True, index=df.index)
    else:
        avg = df["fund"].rolling(look).mean()
        need = round_trip / 30 / 1.0                     # funding per day that repays a round trip within ~30 days
        on = (avg.shift(1) > need).fillna(False)         # decided on yesterday's data
    on_prev = on.shift(1, fill_value=False)
    switches = int((on != on_prev).sum())
    r = pos_ret.where(on, 0.0) - (on != on_prev).astype(float) * (FEE_SPOT + FEE_PERP)
    if mode == "always":
        r.iloc[0] -= 0                                   # entry fee already counted by the switch on day 1
    return r / 2.0, switches


def stats(r: pd.Series):
    eq = (1 + r).cumprod()
    yrs = max((r.index[-1] - r.index[0]).days / 365.25, 1e-9)
    monthly = (1 + r).groupby(r.index.to_period("M")).prod() - 1
    active = r[r != 0]
    return {"cagr": (eq.iloc[-1] ** (1 / yrs) - 1) * 100, "dd": float((eq / eq.cummax() - 1).min() * 100),
            "worst_month": float(monthly.min() * 100), "pos_months": float((monthly > 0).mean() * 100),
            "pos_days": float((active > 0).mean() * 100) if len(active) else 0.0, "total": (eq.iloc[-1] - 1) * 100}


def thirds_ret(r: pd.Series):
    n = len(r)
    return [((1 + r.iloc[i * n // 3:(i + 1) * n // 3]).prod() - 1) * 100 for i in range(3)]


def main():
    mlist = months("2020-01")
    allr = {}
    for sym in SYMS:
        df = load_symbol(sym, mlist)
        if df is None or len(df) < 200:
            print(f"{sym}: no data")
            continue
        fy = df["fund"].groupby(df.index.year).sum() * 100
        print(f"\n=== {sym} {df.index[0].date()} -> {df.index[-1].date()} | funding paid to shorts per year (% of notional): " +
              " ".join(f"{y}:{v:+.1f}%" for y, v in fy.items()) + f" | days with negative funding {100 * (df['fund'] < 0).mean():.0f}%")
        for mode in ("always", "switch"):
            r, sw = simulate(df, mode)
            s, p = stats(r), thirds_ret(r)
            allr[(sym, mode)] = r
            ok = all(x > 0 for x in p) and s["dd"] > -10
            print(f"  {mode:6s}: account CAGR {s['cagr']:+5.1f}% | periods " + " ".join(f"{x:+5.1f}%" for x in p) +
                  f" | max DD {s['dd']:5.1f}% worst month {s['worst_month']:+5.1f}% | profitable months {s['pos_months']:3.0f}% "
                  f"days {s['pos_days']:3.0f}% | switches {sw} | {'PASS' if ok else 'no'}")
    for mode in ("always", "switch"):
        rr = [v for (s, m), v in allr.items() if m == mode]
        if rr:
            port = pd.concat(rr, axis=1).fillna(0).mean(axis=1)
            s, p = stats(port), thirds_ret(port)
            print(f"\nEQUAL-WEIGHT BASKET of {len(rr)} coins, {mode}: CAGR {s['cagr']:+.1f}% | periods " + " ".join(f"{x:+.1f}%" for x in p) +
                  f" | max DD {s['dd']:.1f}% worst month {s['worst_month']:+.1f}% | profitable months {s['pos_months']:.0f}% days {s['pos_days']:.0f}%")
            yr = (1 + port).groupby(port.index.year).prod() - 1
            print("  yearly: " + " ".join(f"{y}:{v * 100:+.1f}%" for y, v in yr.items()))
    print("\nCaveats: daily closes (intraday basis spikes and liquidation risk on the 1x short are not modelled), taker fees, "
          "exchange/counterparty risk not modelled, funding history is real.")


if __name__ == "__main__":
    main()
