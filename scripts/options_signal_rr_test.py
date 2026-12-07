"""Chart-signal option BUYING with fixed reward:risk exits, on REAL NSE prices (data/index_opts.csv.gz from scripts/nse_options_data.py).
Signals on the index's daily close: EMA 20/50 cross, MACD(12,26,9) cross, 20-day close breakout, RSI(14) pullback with the 200-SMA trend, and RANDOM
entries (the control: a signal that cannot beat random entries with the same exits has no edge). Bullish -> buy a call, bearish -> buy a put,
~30-day expiry, ATM or ~2% in the money, entered at the NEXT day's settlement price. Exit at the first daily close where the premium is down R (stop)
or up ratio x R (target), or 7 days before expiry. One trade at a time; risk 2% of the account per trade (premium spent = 2% / R). Fills at daily
settlement +- slippage points; real Indian option charges. 3 consecutive periods; PASS = positive in all three, no drawdown beyond -30%, at both
slippage levels. Our code only; run via the options-signal-rr-test workflow."""
import gzip
import itertools
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.marketlab_momentum_test import period_stats, thirds  # noqa: E402
from scripts.nifty_options_backtest import build, leg_cost, STT_EXER  # noqa: E402

LOT = {"NIFTY": 65, "BANKNIFTY": 30}


def _cross(a, b):
    up = (a > b) & (a.shift(1) <= b.shift(1))
    dn = (a < b) & (a.shift(1) >= b.shift(1))
    return up.astype(int) - dn.astype(int)


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def signals(close: pd.Series, seed: int = 0) -> dict:
    """Each value: +1 bullish, -1 bearish, 0 nothing, on the day the condition FIRST appears."""
    ema = lambda n: close.ewm(span=n, adjust=False).mean()  # noqa: E731
    macd = ema(12) - ema(26)
    hi, lo = close.rolling(20).max().shift(1), close.rolling(20).min().shift(1)
    br = (close > hi).astype(int) - (close < lo).astype(int)
    br = br.where(br != br.shift(1), 0)
    r, s200 = rsi(close), close.rolling(200).mean()
    rp = (((r > 35) & (r.shift(1) <= 35) & (close > s200)).astype(int) - ((r < 65) & (r.shift(1) >= 65) & (close < s200)).astype(int))
    out = {"ema20_50": _cross(ema(20), ema(50)), "macd": _cross(macd, macd.ewm(span=9, adjust=False).mean()), "breakout20": br, "rsi_pullback": rp}
    freq = float(np.mean([(v != 0).mean() for v in out.values()]))
    rng = np.random.default_rng(seed)
    out[f"random{seed}"] = pd.Series(np.where(rng.random(len(close)) < freq, rng.choice([1, -1], len(close)), 0), index=close.index)
    return out


def simulate(D, sig: pd.Series, R=0.25, ratio=3.0, itm=0.0, slip=1.0, risk=0.02, dte=30, time_exit=7, capital=100_000.0):
    days, chain, spot = D["days"], D["chain"], D["spot"]
    cash, tr, eq, trades, rmult = float(capital), None, [], [], []
    for i, d in enumerate(days):
        ch, sp = chain[d], spot[d]
        if tr:
            px = ch.get(tr["e"], {}).get((tr["k"], tr["t"]))
            if px is None:
                if d >= tr["e"]:
                    px = 0.0 if tr["e"] in ch else (max(sp - tr["k"], 0) if tr["t"] == "CE" else max(tr["k"] - sp, 0))
                else:
                    px = tr["last"]
            tr["last"] = px
            g = px / tr["fill"] - 1
            if g <= -R or g >= ratio * R or (tr["e"] - d).days <= time_exit:
                if d >= tr["e"]:
                    out, c = px, STT_EXER * px * tr["q"]
                else:
                    out = max(px - slip, 0.05)
                    c = leg_cost(tr["q"] * out, "SELL")
                cash += tr["q"] * out - c
                trades.append((cash - tr["c0"]) / tr["c0"])
                rmult.append((out / tr["fill"] - 1) / R)
                tr = None
        if tr is None and i > 0 and d != days[-1] and cash > 0.2 * capital:
            s = sig.get(days[i - 1], 0)                                   # signal at yesterday's close, trade at today's settlement
            if s:
                cands = [(e, (e - d).days) for e in ch if 20 <= (e - d).days <= 50]
                if cands:
                    e = min(cands, key=lambda x: abs(x[1] - dte))[0]
                    t = "CE" if s > 0 else "PE"
                    want = sp * (1 - itm) if s > 0 else sp * (1 + itm)
                    ks = [k for (k, tt) in ch[e] if tt == t]
                    if ks:
                        k = min(ks, key=lambda x: abs(x - want))
                        p = ch[e][(k, t)]
                        if p >= 5:
                            fill = p + slip
                            q = cash * risk / (fill * R)
                            c = leg_cost(q * fill, "BUY")
                            cash -= q * fill + c
                            tr = {"e": e, "k": k, "t": t, "fill": fill, "q": q, "c0": cash + q * fill + c, "last": p}
        eq.append(cash + (tr["q"] * tr["last"] if tr else 0.0))
    return {"curve": pd.Series(eq, index=days), "trades": trades, "r": rmult}


def run_index(sym, D, log=print, Rs=(0.20, 0.25, 0.33), ratios=(2.0, 3.0), itms=(0.0, 0.02), slips=(1.0, 2.0)):
    close = pd.Series([D["spot"][d] for d in D["days"]], index=D["days"])
    edges = thirds(close.index)
    sigs = {**signals(close, 0), **{k: v for s in (1, 2) for k, v in signals(close, s).items() if k.startswith("random")}}
    log(f"\n=== {sym} {close.index[0].date()} -> {close.index[-1].date()}; index price-only " +
        " | ".join(f"P{p + 1} {period_stats(close / close.iloc[0], edges[p], edges[p + 1])['ret']:+.0f}%" for p in range(3)))
    rows = []
    for name, sg in sigs.items():
        for R, ratio, itm in itertools.product(Rs, ratios, itms):
            ok, per, info = True, [], None
            for sl in slips:
                r = simulate(D, sg, R, ratio, itm, sl)
                st = [period_stats(r["curve"], edges[p], edges[p + 1]) for p in range(3)]
                ok = ok and len(r["trades"]) >= 20 and all(x["ret"] > 0 and x["dd"] > -30 for x in st)
                per.append(st)
                if sl == slips[-1]:
                    info = r
            rm = np.array(info["r"]) if info["r"] else np.array([0.0])
            rows.append({"sig": name, "R": R, "ratio": ratio, "itm": itm, "pass": ok, "p": [x["ret"] for x in per[-1]], "dd": min(x["dd"] for x in per[-1]),
                         "n": len(info["trades"]), "win": 100 * float((rm > 0).mean()), "expR": float(rm.mean()), "final": info["curve"].iloc[-1]})
    rows.sort(key=lambda x: (x["sig"].startswith("random"), x["sig"], -x["expR"]))
    for x in rows:
        log(f"{x['sig']:12s} stop -{x['R'] * 100:.0f}% target +{x['R'] * x['ratio'] * 100:.0f}% {'ATM' if not x['itm'] else '2%ITM'}: " +
            " ".join(f"P{p + 1} {v:+6.1f}%" for p, v in enumerate(x["p"])) + f" | DD {x['dd']:6.1f} | trades {x['n']:3d} win {x['win']:3.0f}% "
            f"avg {x['expR']:+.2f}R | {'PASS' if x['pass'] else 'no'}")
    rnd = [x for x in rows if x["sig"].startswith("random")]
    best_rand = max(x["expR"] for x in rnd) if rnd else 0
    good = [x for x in rows if x["pass"] and not x["sig"].startswith("random") and x["expR"] > best_rand]
    log(f"Random-entry control: avg {np.mean([x['expR'] for x in rnd]):+.2f}R per trade, best {best_rand:+.2f}R, passes {sum(x['pass'] for x in rnd)}/{len(rnd)}")
    log(f"PASS and better than every random run ({sym}): " + (", ".join(f"{x['sig']} -{x['R'] * 100:.0f}%/+{x['R'] * x['ratio'] * 100:.0f}% "
        f"{'ATM' if not x['itm'] else 'ITM'}" for x in good) if good else "none"))
    return rows


def main(path="data/index_opts.csv.gz"):
    with gzip.open(path, "rt") as f:
        df = pd.read_csv(f)
    for sym, g in df.groupby("sym"):
        run_index(sym, build(g))
    print("\nCaveats: daily settlement prices only (intraday stops/targets would trigger earlier/later), fractional lots "
          f"(one ATM lot ~ premium x {LOT}), 2018-2026 includes Covid, many variants tried on one history.")


if __name__ == "__main__":
    main()
