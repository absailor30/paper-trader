"""Independent test of market-lab's cross-sectional MOMENTUM portfolio (lab/swing_pf.py:momentum, MIT, pinned commit): every `every` trading
days hold the top-N stocks by 6-month return (skipping the last week), optionally only while Nifty is above its 200-day average, with
delivery costs on the turnover. Scored with OUR rule on the same data as the swing test:
  3 consecutive periods; a variant PASSES a period if its total return beats BOTH the equal-weight buy-and-hold of the same universe and
  the Nifty 50 in that period and is positive; ROBUST = passes all three. Max drawdown vs the benchmarks is reported (the 200-day filter's job).
Caveats printed: survivorship bias (today's Nifty 500 members; momentum is picked from them), 6 variants tried, equal-weight rebalanced daily
(frictionless, same for the benchmark). Read-only, no secrets: run via the marketlab-momentum-test workflow."""
import sys
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.marketlab_swing_test import ew_benchmark, universe  # noqa: E402

VARIANTS = [(top, regime) for top in (10, 20, 30) for regime in (True, False)]


def period_stats(curve: pd.Series, a, b) -> dict:
    s = curve[(pd.to_datetime(curve.index) >= a) & (pd.to_datetime(curve.index) < b)].dropna()
    if len(s) < 20:
        return {"ret": np.nan, "dd": np.nan}
    return {"ret": (s.iloc[-1] / s.iloc[0] - 1) * 100, "dd": ((s / s.cummax() - 1).min()) * 100}


def thirds(index, k=3):
    ds = pd.to_datetime(pd.Series(list(index))).sort_values().reset_index(drop=True)
    edges = [ds.iloc[int(len(ds) * i / k)] for i in range(k)] + [ds.iloc[-1] + pd.Timedelta(days=1)]
    return edges


def evaluate(curves: dict, bench_ew: pd.Series, bench_nifty: pd.Series, edges) -> list:
    rows = []
    for name, c in curves.items():
        row = {"name": name, "pass": True}
        for p in range(len(edges) - 1):
            a, b = edges[p], edges[p + 1]
            s, e, n = period_stats(c, a, b), period_stats(bench_ew, a, b), period_stats(bench_nifty, a, b)
            row[f"P{p + 1}"] = (s["ret"], e["ret"], n["ret"], s["dd"], e["dd"], n["dd"])
            row["pass"] = bool(row["pass"] and s["ret"] > 0 and s["ret"] > e["ret"] and s["ret"] > n["ret"])
        rows.append(row)
    return rows


def report(rows, edges, log=print):
    log("\n=== market-lab MOMENTUM portfolio on our data (top-N by 6-month return, monthly, delivery costs) ===")
    for r in rows:
        cells = []
        for p in range(len(edges) - 1):
            s, e, n, sd, ed, nd = r[f"P{p + 1}"]
            cells.append(f"P{p + 1} {s:+7.1f}% (EW {e:+6.1f}%, Nifty {n:+6.1f}%; DD {sd:5.1f}/{ed:5.1f}/{nd:5.1f})")
        log(f"{r['name']:34s} " + " | ".join(cells) + f"  {'ROBUST' if r['pass'] else 'no'}")
    log("\nDD = max drawdown of strategy / equal-weight universe / Nifty inside the period. ROBUST = positive and ahead of BOTH benchmarks in all 3 periods.")
    log(f"Passing variants: {sum(r['pass'] for r in rows)} of {len(rows)}.")
    log("Caveats: survivorship bias (momentum chosen among today's Nifty 500 members), variants tried on the same data, daily-rebalanced equal weight "
        "(frictionless; the benchmark is built the same way), returns are price returns.")


def main():
    from loguru import logger
    logger.remove()
    from paper_trader.data.fetcher import DataFetcher
    import lab.bars as B
    import lab.swing as S
    import lab.swing_pf as P
    fx = DataFetcher()
    start = (datetime.now() - timedelta(days=365 * 10 + 30)).strftime("%Y-%m-%d")
    syms, name = universe()
    DATA, t0 = {}, time.time()
    for i, s in enumerate(syms):
        df = fx.fetch(s, start_date=start, india=True)
        if df is not None and len(df) >= 500:
            DATA[s] = df
        if i % 100 == 0:
            print(f"  downloaded {i}/{len(syms)} ({len(DATA)} usable), {time.time() - t0:.0f}s", flush=True)
    nifty = fx.fetch("^NSEI", start_date=start)
    print(f"universe: {name}; usable stocks {len(DATA)}; NIFTY bars {len(nifty)}", flush=True)
    B.load = lambda sym, tf: nifty if sym == "NIFTY" else DATA.get(sym)
    C = pd.DataFrame({s: pd.Series(d.close.values, index=[x.date() for x in d.index]) for s, d in DATA.items()}).sort_index()
    first = C.index[300]                                    # warm-up: 126-day score + 200-day Nifty average
    ew = ew_benchmark(C)
    ew = ew[ew.index >= pd.Timestamp(first)]
    ew = ew / ew.iloc[0]
    nf = pd.Series(nifty.close.values, index=pd.to_datetime([x.date() for x in nifty.index]))
    nf = nf[nf.index >= pd.Timestamp(first)]
    nf = nf / nf.iloc[0]
    curves = {}
    for top, regime in VARIANTS:
        c = P.momentum(C, first, top=top, every=21, regime=regime)
        c.index = pd.to_datetime(c.index)
        curves[f"top {top}, {'Nifty>200DMA filter' if regime else 'no filter'}"] = c / c.iloc[0]
    edges = thirds(ew.index)
    rows = evaluate(curves, ew, nf, edges)
    print(f"periods: " + ", ".join(f"{pd.Timestamp(edges[i]).date()}->{pd.Timestamp(edges[i + 1]).date()}" for i in range(3)))
    # the benchmarks themselves, for context
    for label, c in (("equal-weight universe", ew), ("Nifty 50", nf)):
        print(f"{label:34s} " + " | ".join(f"P{i + 1} {period_stats(c, edges[i], edges[i + 1])['ret']:+7.1f}% (DD {period_stats(c, edges[i], edges[i + 1])['dd']:5.1f})" for i in range(3)))
    report(rows, edges)


if __name__ == "__main__":
    main()
