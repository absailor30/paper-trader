"""Careful second look at SELLING far-out defined-risk index option spreads (put credit spread, iron condor), on REAL NSE prices, Nifty and Bank Nifty.
Per config we run 3 slippage levels (1/2/3 points per unit per leg-side) x 3 start offsets (0/10/20 trading days, so cycles/entries shift) = 9 runs.
A config is ROBUST only if ALL 9 runs are positive in all three consecutive periods with no drawdown beyond -30% and no ruin. Then yearly returns of the
best configs, and a lot-aware check (whole lots, integer sizing) at several plausible lot sizes. Our code only; run via the options-spread-study workflow."""
import gzip
import itertools
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.marketlab_momentum_test import period_stats, thirds  # noqa: E402
from scripts.nifty_options_backtest import build, simulate  # noqa: E402

SLIPS, OFFSETS = (1.0, 2.0, 3.0), (0, 10, 20)
LOTS = {"NIFTY": (25, 50, 75), "BANKNIFTY": (15, 25, 30)}


def passes(curve, edges):
    stats = [period_stats(curve, edges[p], edges[p + 1]) for p in range(3)]
    return all(s["ret"] > 0 and s["dd"] > -30 for s in stats), stats


def study(D, strats=("put_spread", "condor"), ks=(1.25, 1.5, 2.0), dtes=(30, 45), exits=("expiry", "manage")):
    nf = pd.Series([D["spot"][d] for d in D["days"]], index=D["days"])
    edges = thirds(nf.index)
    out = []
    for st, k, dte, ex in itertools.product(strats, ks, dtes, exits):
        ok, rets, dds, worst, ruin = 0, [[], [], []], [], 0.0, 0.0
        for sl, off in itertools.product(SLIPS, OFFSETS):
            r = simulate(D, st, dte, k, ex, sl, start=off)
            good, stats = passes(r["curve"], edges)
            ok += good
            for p in range(3):
                rets[p].append(stats[p]["ret"])
            dds.append(min(s["dd"] for s in stats))
            worst = min(worst, 100 * min(r["trades"])) if r["trades"] else worst
            ruin = max(ruin, float(r["curve"].min() < 20_000))
        out.append({"cfg": (st, k, dte, ex), "pass": ok, "runs": len(SLIPS) * len(OFFSETS), "min": [min(x) for x in rets], "med": [float(np.median(x)) for x in rets],
                    "dd": min(dds), "worst": worst, "ruin": ruin})
    return out, edges, nf


def yearly(curve):
    y = curve.groupby(curve.index.year).agg(["first", "last"])
    return {int(i): 100 * (r["last"] / r["first"] - 1) for i, r in y.iterrows()}


def report_symbol(sym, D, log=print):
    rows, edges, nf = study(D)
    log(f"\n=== {sym}: {len(D['days'])} days, {D['days'][0].date()} -> {D['days'][-1].date()}; periods " +
        ", ".join(f"{pd.Timestamp(edges[i]).date()}->{pd.Timestamp(edges[i + 1]).date()}" for i in range(3)) +
        f"; index price-only: " + " | ".join(f"{period_stats(nf, edges[p], edges[p + 1])['ret']:+.0f}%" for p in range(3)))
    rows.sort(key=lambda r: (-r["pass"], -min(r["min"])))
    for r in rows:
        st, k, dte, ex = r["cfg"]
        log(f"{st:10s} k {k:.2f} dte {dte} {ex:6s}: pass {r['pass']}/{r['runs']} | worst-run P1..P3 " + " ".join(f"{x:+7.1f}%" for x in r["min"]) +
            f" | median " + " ".join(f"{x:+6.1f}%" for x in r["med"]) + f" | worst DD {r['dd']:6.1f} worst trade {r['worst']:5.1f}%{' RUIN' if r['ruin'] else ''}")
    robust = [r["cfg"] for r in rows if r["pass"] == r["runs"]]
    log(f"ROBUST {sym} (all {len(SLIPS) * len(OFFSETS)} runs pass): {robust if robust else 'none'}")
    for r in rows[:3]:
        st, k, dte, ex = r["cfg"]
        c = simulate(D, st, dte, k, ex, 2.0)
        log(f"  yearly {sym} {r['cfg']}: " + " ".join(f"{y}:{v:+.0f}%" for y, v in yearly(c["curve"]).items()))
        for lot in LOTS.get(sym, ()):
            cl = simulate(D, st, dte, k, ex, 2.0, lot=lot)
            ps = [period_stats(cl["curve"], edges[p], edges[p + 1]) for p in range(3)]
            log(f"    whole lots of {lot}: final Rs{cl['curve'].iloc[-1]:,.0f}, skipped {cl['skipped']} trades, trades {len(cl['trades'])}, " +
                " ".join(f"P{p + 1} {s['ret']:+.0f}% (DD {s['dd']:.0f})" for p, s in enumerate(ps)))
    return rows


def main(path="data/index_opts.csv.gz"):
    with gzip.open(path, "rt") as f:
        df = pd.read_csv(f)
    if "sym" not in df:
        df["sym"] = "NIFTY"
    for sym, g in df.groupby("sym"):
        report_symbol(sym, build(g))
    print("\nCaveats: fractional-lot results are idealised; 2018-2020 includes the Covid crash; 36 configs per index tried on one history; fills at settlement prices.")


if __name__ == "__main__":
    main()
