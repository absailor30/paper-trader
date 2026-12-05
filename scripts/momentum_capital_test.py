"""Cross-sectional momentum (top-N stocks by 6-month return skipping the last week, rebalanced every 21 trading days) simulated the way a SMALL
account would trade it: WHOLE shares only, only stocks the account can afford (price <= capital/N), trades one day AFTER the signal, winners are
kept (no daily rebalancing), and real Indian delivery costs including the FIXED Rs15.93 depository charge on every sale and optional per-order
brokerage. Capitals Rs10,000 and Rs1,00,000, universes Nifty 500 and Nifty 100. Scored with our rule: 3 periods; ROBUST = positive and ahead of BOTH
the equal-weight buy&hold of the universe and the Nifty 50 in all three (benchmarks are price-only and cost-free, i.e. generous to them).
Uses only OUR code (no third-party code). Needs real data: run via the momentum-capital-test workflow."""
import csv
import io
import sys
import time
import urllib.request
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.marketlab_momentum_test import period_stats, thirds  # noqa: E402
from scripts.marketlab_swing_test import ew_benchmark, universe  # noqa: E402

EVERY, LOOKBACK, SKIP = 21, 126, 5
SLIP, STT, STAMP_BUY, TXN, SEBI, DP, GST = 0.0005, 0.001, 0.00015, 0.0000297, 0.000001, 15.93, 0.18


def order_cost(value: float, side: str, brokerage: float) -> float:
    """Total charges for one delivery order of `value` rupees."""
    txn, sebi = TXN * value, SEBI * value
    dp = DP if side == "SELL" else 0.0
    stamp = STAMP_BUY * value if side == "BUY" else 0.0
    return STT * value + stamp + txn + sebi + brokerage + dp + GST * (brokerage + txn + sebi + dp) + SLIP * value


def simulate(C: pd.DataFrame, capital: float, top: int, brokerage: float = 0.0, first: int = 300) -> dict:
    """C: close prices (rows = trading days, cols = symbols). Returns the daily equity curve and cost / usage statistics."""
    dates = list(C.index)
    px = C.values.astype(float)
    score = (C.shift(SKIP) / C.shift(LOOKBACK) - 1).values
    cash, hold = float(capital), {}                      # hold: col index -> shares
    eq, costs, n_reb, short, trades = [], 0.0, 0, 0, 0
    last = np.where(np.isfinite(px[0]), px[0], np.nan)
    for i in range(first, len(dates)):
        row = px[i]
        cur = np.where(np.isfinite(row), row, last)
        last = cur
        if (i - first) % EVERY == 0 and i + 1 < len(dates):          # signal on day i's close, trade on day i+1's close
            tr = px[i + 1]
            order = np.argsort(-np.nan_to_num(score[i], nan=-9))
            value = cash + sum(sh * cur[j] for j, sh in hold.items())
            alloc = value / top
            picks = [j for j in order if np.isfinite(score[i][j]) and np.isfinite(tr[j]) and 0 < tr[j] <= alloc][:top]
            n_reb += 1
            short += int(len(picks) < top)
            for j in [j for j in hold if j not in picks]:           # sells first (frees cash)
                if not np.isfinite(tr[j]):
                    continue
                v = hold[j] * tr[j]
                c = order_cost(v, "SELL", brokerage)
                cash += v - c
                costs += c
                trades += 1
                del hold[j]
            for j in picks:
                if j in hold:
                    continue
                budget = min(alloc, cash)
                sh = int(budget // (tr[j] * (1 + SLIP + 0.002)))     # small margin so the charges fit in the cash
                if sh <= 0:
                    continue
                v = sh * tr[j]
                c = order_cost(v, "BUY", brokerage)
                if v + c > cash:
                    continue
                cash -= v + c
                costs += c
                trades += 1
                hold[j] = sh
        eq.append(cash + sum(sh * cur[j] for j, sh in hold.items()))
    years = max((dates[-1] - dates[first]).days / 365.25, 1e-9) if hasattr(dates[-1], "year") else len(eq) / 252
    return {"curve": pd.Series(eq, index=pd.to_datetime(dates[first:])), "cost_pct_yr": costs / capital / years * 100,
            "rebalances": n_reb, "short_pct": short / max(n_reb, 1) * 100, "trades": trades}


def run_grid(C_all: pd.DataFrame, sets: dict, ew: pd.Series, nf: pd.Series, capitals=(10_000, 100_000), tops=(5, 10, 20), brokerages=(0.0, 20.0)):
    edges = thirds(ew.index)
    rows = []
    for uname, cols in sets.items():
        C = C_all[[c for c in cols if c in C_all.columns]]
        for cap in capitals:
            for top in tops:
                for b in brokerages:
                    r = simulate(C, cap, top, b)
                    row = {"universe": uname, "capital": cap, "top": top, "brok": b, "cost_pct_yr": r["cost_pct_yr"], "reb": r["rebalances"],
                           "short": r["short_pct"], "pass": True}
                    for p in range(3):
                        s, e, n = period_stats(r["curve"], edges[p], edges[p + 1]), period_stats(ew, edges[p], edges[p + 1]), period_stats(nf, edges[p], edges[p + 1])
                        row[f"P{p + 1}"] = (s["ret"], s["dd"], e["ret"], n["ret"])
                        row["pass"] = bool(row["pass"] and s["ret"] > 0 and s["ret"] > e["ret"] and s["ret"] > n["ret"])
                    rows.append(row)
    return rows, edges


def report(rows, edges, ew, nf, log=print):
    log("\nBenchmarks (price only, no costs): " + " | ".join(
        f"P{p + 1} EW {period_stats(ew, edges[p], edges[p + 1])['ret']:+.0f}%  Nifty {period_stats(nf, edges[p], edges[p + 1])['ret']:+.0f}%" for p in range(3)))
    log(f"Periods: " + ", ".join(f"{pd.Timestamp(edges[i]).date()}->{pd.Timestamp(edges[i + 1]).date()}" for i in range(3)))
    for uni in dict.fromkeys(r["universe"] for r in rows):
        for cap in dict.fromkeys(r["capital"] for r in rows):
            log(f"\n--- {uni}, capital Rs{cap:,} (whole shares, affordable stocks only, trade next day, real Indian costs) ---")
            for r in [x for x in rows if x["universe"] == uni and x["capital"] == cap]:
                cells = " | ".join(f"P{p + 1} {r[f'P{p + 1}'][0]:+7.1f}% (DD {r[f'P{p + 1}'][1]:5.1f})" for p in range(3))
                log(f"top {r['top']:2d}, brokerage Rs{r['brok']:2.0f}/order: {cells} | costs {r['cost_pct_yr']:4.1f}%/yr, {r['short']:3.0f}% of rebalances short of {r['top']} names | {'ROBUST' if r['pass'] else 'no'}")
    log(f"\nPassing: {sum(r['pass'] for r in rows)} of {len(rows)}. Caveats: survivorship bias (today's index members), "
        f"{len(rows)} variants on one dataset, price returns only, no market impact for small caps, benchmarks cost-free.")


def nifty100(log=print):
    try:
        req = urllib.request.Request("https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv", headers={"User-Agent": "Mozilla/5.0"})
        syms = sorted({r["Symbol"] for r in csv.DictReader(io.StringIO(urllib.request.urlopen(req, timeout=30).read().decode()))})
        if len(syms) >= 90:
            return syms
    except Exception as e:
        log(f"Nifty 100 list unavailable ({type(e).__name__}); skipping that universe")
    return []


def main():
    from loguru import logger
    logger.remove()
    from paper_trader.data.fetcher import DataFetcher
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
    print(f"universe: {name}; usable stocks {len(DATA)}", flush=True)
    C = pd.DataFrame({s: pd.Series(d.close.values, index=[x.date() for x in d.index]) for s, d in DATA.items()}).sort_index()
    first = 300
    ew = ew_benchmark(C)
    ew = ew[ew.index >= pd.Timestamp(C.index[first])]
    ew = ew / ew.iloc[0]
    nf = pd.Series(nifty.close.values, index=pd.to_datetime([x.date() for x in nifty.index]))
    nf = nf[nf.index >= pd.Timestamp(C.index[first])]
    nf = nf / nf.iloc[0]
    sets = {f"Nifty 500 ({len(C.columns)} stocks)": list(C.columns)}
    n100 = [s for s in nifty100() if s in C.columns]
    if n100:
        sets[f"Nifty 100 ({len(n100)} stocks)"] = n100
    rows, edges = run_grid(C, sets, ew, nf)
    report(rows, edges, ew, nf)


if __name__ == "__main__":
    main()
