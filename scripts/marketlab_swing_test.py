"""Independent test of market-lab's SWING (daily) strategies (github.com/heysanjeevv/market-lab, MIT, pinned commit; run from a clone via
PYTHONPATH). We run THEIR code (23 strategies x exit rules, delivery costs, next-open entries) on a wide India universe with our own
data (yfinance) and judge it with OUR rules, not theirs:
  * 3 consecutive periods by entry date; robust = in ALL THREE: n >= 30 trades, average net return > 0 AND average excess return over an
    equal-weight buy-and-hold of the same universe over the same holding window > 0 (excess removes the market drift that flatters long-only rules).
  * chance baseline: with ~150 combos and 3 coin-flip periods, ~12% show 'positive in all three' by luck alone; we report the actual count.
Caveats printed with the results: survivorship bias (today's index members), 23 x 7 = 161 combos tried, same data for all.
Read-only; needs real data, so run via the marketlab-swing-test workflow (no secrets)."""
import sys
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

MIN_N, PERIODS = 30, 3
FALLBACK = """RELIANCE TCS HDFCBANK INFY ICICIBANK HINDUNILVR ITC SBIN BHARTIARTL KOTAKBANK LT AXISBANK ASIANPAINT MARUTI SUNPHARMA TITAN
BAJFINANCE NESTLEIND ULTRACEMCO WIPRO HCLTECH TECHM POWERGRID NTPC ONGC TATASTEEL JSWSTEEL ADANIENT ADANIPORTS COALINDIA M&M TATAMOTORS
BAJAJFINSV DRREDDY CIPLA EICHERMOT HEROMOTOCO BRITANNIA DIVISLAB GRASIM HINDALCO INDUSINDBK APOLLOHOSP BPCL SBILIFE HDFCLIFE
PIDILITIND DABUR GODREJCP HAVELLS SIEMENS ABB BERGEPAINT COLPAL MARICO AMBUJACEM SHREECEM TVSMOTOR BAJAJ-AUTO MUTHOOTFIN CHOLAFIN
PFC RECLTD IRCTC HAL BEL BHEL SAIL VEDL NMDC GAIL IOC TORNTPHARM LUPIN AUROPHARMA ALKEM ZYDUSLIFE MAXHEALTH FORTIS
PERSISTENT COFORGE MPHASIS LTIM OFSS INDIGO TRENT DMART JUBLFOOD PAGEIND VOLTAS CROMPTON POLYCAB DIXON ASTRAL SUPREMEIND
CUMMINSIND THERMAX BOSCHLTD MRF BALKRISIND ESCORTS ASHOKLEY FEDERALBNK IDFCFIRSTB BANDHANBNK AUBANK PNB BANKBARODA CANBK UNIONBANK
LICHSGFIN MANAPPURAM SRF PIIND DEEPAKNTR UPL COROMANDEL CHAMBLFERT NAVINFLUOR TATAELXSI KPITTECH LAURUSLABS BIOCON""".split()


def universe(log=print):
    """Current Nifty 500 from NSE (as market-lab does); falls back to a built-in list of ~120 large/mid caps if NSE blocks the runner."""
    try:
        import csv
        import io
        import urllib.request
        req = urllib.request.Request("https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv", headers={"User-Agent": "Mozilla/5.0"})
        syms = sorted({r["Symbol"] for r in csv.DictReader(io.StringIO(urllib.request.urlopen(req, timeout=30).read().decode()))})
        if len(syms) > 300:
            log(f"universe: Nifty 500 list from NSE ({len(syms)} symbols)")
            return syms, "NSE Nifty 500"
    except Exception as e:
        log(f"universe: NSE list unavailable ({type(e).__name__}); using the built-in fallback list")
    return sorted(set(FALLBACK)), "built-in fallback list"


def split_periods(dates, k=PERIODS):
    ds = sorted(pd.to_datetime(pd.Series(dates)).unique())
    edges = [ds[int(len(ds) * i / k)] for i in range(k)] + [ds[-1] + pd.Timedelta(days=1)]
    return edges


def ew_benchmark(C: pd.DataFrame) -> pd.Series:
    r = C.pct_change(fill_method=None)
    r = r.where(r.abs() < 0.35)
    ew = (1 + r.mean(axis=1).fillna(0)).cumprod()
    ew.index = pd.to_datetime(ew.index)
    return ew


def annotate(t: pd.DataFrame, ew: pd.Series) -> pd.DataFrame:
    t = t.copy()
    t["d_in"], t["d_out"] = pd.to_datetime(t.d_in), pd.to_datetime(t.d_out)
    t["bench"] = (ew.reindex(t.d_out, method="ffill").values / ew.reindex(t.d_in - pd.Timedelta(days=1), method="ffill").values - 1) * 100
    t["excess"] = t.net - t.bench          # net (after costs) vs a free buy-and-hold of the same universe over the same days
    return t


def score(t: pd.DataFrame) -> pd.DataFrame:
    edges = split_periods(t.d_in)
    rows = []
    for (strat, ex), g in t.groupby(["strat", "exit"]):
        row = {"strat": strat, "exit": ex, "n": len(g), "net": g.net.mean(), "excess": g.excess.mean(), "win": (g.net > 0).mean() * 100, "days": g.days.mean()}
        ok = True
        for p in range(PERIODS):
            gp = g[(g.d_in >= edges[p]) & (g.d_in < edges[p + 1])]
            row[f"n{p + 1}"], row[f"net{p + 1}"], row[f"exc{p + 1}"] = len(gp), gp.net.mean() if len(gp) else np.nan, gp.excess.mean() if len(gp) else np.nan
            ok = ok and len(gp) >= MIN_N and gp.net.mean() > 0 and gp.excess.mean() > 0
        row["robust"] = bool(ok)
        row["pos_all3"] = bool(all(row[f"net{p + 1}"] > 0 for p in range(PERIODS) if row[f"n{p + 1}"] > 0)) and all(row[f"n{p + 1}"] > 0 for p in range(PERIODS))
        row["worst_exc"] = float(np.nanmin([row[f"exc{p + 1}"] for p in range(PERIODS)]))
        rows.append(row)
    return pd.DataFrame(rows), edges


def report(S: pd.DataFrame, edges, t: pd.DataFrame, ew: pd.Series, uni_name: str, n_syms: int, log=print):
    log(f"\n=== market-lab SWING strategies on our data: {n_syms} stocks ({uni_name}), {len(t):,} trades, entries {pd.Timestamp(edges[0]).date()} -> {pd.Timestamp(edges[-1]).date()} ===")
    for p in range(PERIODS):
        a, b = pd.Timestamp(edges[p]), pd.Timestamp(edges[p + 1])
        e = ew[(ew.index >= a) & (ew.index < b)]
        log(f"P{p + 1} {a.date()} -> {b.date()}: equal-weight buy&hold of the universe {((e.iloc[-1] / e.iloc[0]) - 1) * 100:+.1f}%")
    combos = len(S)
    log(f"\nCombos (strategy x exit): {combos}. Positive net in all 3 periods: {int(S.pos_all3.sum())} ({S.pos_all3.mean() * 100:.0f}%; ~12% expected from luck alone). "
        f"ROBUST (also beat buy&hold in all 3, n>={MIN_N} each): {int(S.robust.sum())}.")
    log("\nTop 15 by WORST-period excess return over buy&hold (net of costs, % per trade):")
    log(f"{'strategy':28s} {'exit':8s} {'n':>6s} {'win%':>5s} | " + " | ".join(f"P{p + 1} net/exc (n)" for p in range(PERIODS)) + " | robust")
    for _, r in S.sort_values("worst_exc", ascending=False).head(15).iterrows():
        cells = " | ".join(f"{r[f'net{p + 1}']:+5.2f}/{r[f'exc{p + 1}']:+5.2f} ({int(r[f'n{p + 1}']):4d})" for p in range(PERIODS))
        log(f"{r.strat:28s} {r.exit:8s} {int(r.n):6d} {r.win:5.1f} | {cells} | {'YES' if r.robust else 'no'}")
    log("\nBy strategy (best exit by worst-period excess):")
    best = S.sort_values("worst_exc", ascending=False).groupby("strat").head(1).sort_values("worst_exc", ascending=False)
    for _, r in best.iterrows():
        log(f"  {r.strat:28s} {r.exit:8s} worst-period excess {r.worst_exc:+5.2f}%  net {r.net:+5.2f}%  {'ROBUST' if r.robust else ''}")
    log("\nCaveats: survivorship bias (today's index members tested over the past; the benchmark shares it, so excess is fair but absolute returns are flattered); "
        f"{combos} combos on the same data (multiple comparisons); next-open entries skip trades that open below their stop; long-only delivery.")


def run(DATA: dict, nifty: pd.DataFrame, log=print, uni_name="n/a", procs=4):
    import multiprocessing as mp

    import lab.bars as B
    import lab.swing as S
    B.load = lambda sym, tf: nifty if sym == "NIFTY" else DATA.get(sym)      # market-lab reads from disk; feed it our data instead
    S._N = {"n": S.nifty_table()}
    syms = sorted(DATA)
    ctx = mp.get_context("fork")
    out = []
    with ctx.Pool(procs) as pool:
        for i, rows in enumerate(pool.imap_unordered(S._work, syms, chunksize=4)):
            out.extend(rows)
            if i % 50 == 0:
                log(f"  swing backtest {i}/{len(syms)} stocks, {len(out):,} trades")
    t = pd.DataFrame(out, columns=S.COLS)
    C = pd.DataFrame({s: pd.Series(d.close.values, index=[x.date() for x in d.index]) for s, d in DATA.items()}).sort_index()
    ew = ew_benchmark(C)
    t = annotate(t, ew)
    Sx, edges = score(t)
    report(Sx, edges, t, ew, uni_name, len(DATA), log)
    return t, Sx, edges, ew, C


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
        if i % 50 == 0:
            print(f"  downloaded {i}/{len(syms)} ({len(DATA)} usable), {time.time() - t0:.0f}s", flush=True)
    nifty = fx.fetch("^NSEI", start_date=start)
    print(f"usable stocks: {len(DATA)} of {len(syms)}; NIFTY bars {len(nifty)}", flush=True)
    run(DATA, nifty, uni_name=name)


if __name__ == "__main__":
    main()
