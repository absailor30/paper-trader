"""RSI(2) pullback (Connors-style, as in Wickline's example script) on SHARES, real daily data, judged against RANDOM entries.
Rule: close > SMA200 and RSI(2) < threshold -> buy at the NEXT open; sell at the next open after the close rises above SMA5 (or RSI(2) > 70).
Control: random entry days drawn from the SAME eligible days (close > SMA200), same exit rule, same number of trades, 200 draws. The signal only
has an edge if it beats ~95% of random draws. Also: 3 consecutive periods (avg net return per trade must be > 0 in all three), and for index ETFs
a compounded equity curve vs buy & hold. Costs per side: US 0.05% + 0.05% slippage; India 0.12% (STT, stamp, exchange) + 0.05% slippage.
Our code only; run via the rsi2-pullback-test workflow."""
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.marketlab_momentum_test import thirds  # noqa: E402
from scripts.options_signal_rr_test import rsi  # noqa: E402

COST = {"US": 0.001, "IN": 0.0017}           # per side, incl. slippage


def prep(df: pd.DataFrame) -> pd.DataFrame:
    d = df[["open", "close"]].astype(float).copy()
    d["sma200"] = d["close"].rolling(200).mean()
    d["sma5"] = d["close"].rolling(5).mean()
    d["rsi2"] = rsi(d["close"], 2)
    d["elig"] = d["close"] > d["sma200"]
    return d


def exits_from(d: pd.DataFrame, i: int, mode: str) -> int:
    """Index of the bar whose OPEN we sell at, for an entry made at open of bar i."""
    c, s5, r2 = d["close"].values, d["sma5"].values, d["rsi2"].values
    for j in range(i, len(d) - 1):
        if (mode == "sma5" and c[j] > s5[j]) or (mode == "rsi70" and r2[j] > 70):
            return j + 1
    return len(d) - 1


def run_trades(d: pd.DataFrame, entries, mode: str, cost: float):
    """entries: signal bar indices (decided at that close). One position at a time. -> list of (entry_date, exit_date, net return)."""
    o, out, busy_until = d["open"].values, [], -1
    for s in sorted(entries):
        i = s + 1
        if i >= len(d) - 1 or i <= busy_until:
            continue
        j = exits_from(d, i, mode)
        if j <= i:
            continue
        out.append((d.index[i], d.index[j], (o[j] * (1 - cost)) / (o[i] * (1 + cost)) - 1))
        busy_until = j
    return out


def signal_entries(d: pd.DataFrame, thr: float):
    ok = (d["elig"] & (d["rsi2"] < thr)).values
    return [i for i in range(len(d)) if ok[i]]


def random_entries(d: pd.DataFrame, n: int, rng):
    pool = np.flatnonzero(d["elig"].values)
    return list(rng.choice(pool, size=min(n, len(pool)), replace=False)) if len(pool) else []


def evaluate(datas: dict, market: str, thr: float, mode: str, draws=200, seed=0):
    """datas: {sym: prepared df}. Returns stats for the signal and the random-control distribution (pooled over all symbols)."""
    cost, rng = COST[market], np.random.default_rng(seed)
    sig = {s: run_trades(d, signal_entries(d, thr), mode, cost) for s, d in datas.items()}
    allt = [t for v in sig.values() for t in v]
    rand_avgs = []
    for _ in range(draws):
        rr = []
        for s, d in datas.items():
            rr += [t[2] for t in run_trades(d, random_entries(d, max(len(sig[s]), 1) * 2, rng), mode, cost)[:len(sig[s])]]
        rand_avgs.append(np.mean(rr) if rr else 0.0)
    return allt, np.array(rand_avgs)


def per_period(trades, edges):
    out = []
    for p in range(3):
        r = [t[2] for t in trades if edges[p] <= t[0] < edges[p + 1]]
        out.append((np.mean(r) if r else float("nan"), len(r)))
    return out


def equity_vs_hold(d: pd.DataFrame, trades, edges):
    """Compounded single-instrument equity (fully invested in each trade) vs buy & hold, per period, plus time in market."""
    rows = []
    for p in range(3):
        tr = [t for t in trades if edges[p] <= t[0] < edges[p + 1]]
        eq = float(np.prod([1 + t[2] for t in tr])) - 1 if tr else 0.0
        c = d["close"][(d.index >= edges[p]) & (d.index < edges[p + 1])]
        bh = c.iloc[-1] / c.iloc[0] - 1 if len(c) > 1 else float("nan")
        days = sum((t[1] - t[0]).days for t in tr)
        span = max((c.index[-1] - c.index[0]).days, 1) if len(c) > 1 else 1
        rows.append((eq * 100, bh * 100, 100 * days / span))
    return rows


def report_group(name, datas, market, log=print, thrs=(5, 10), modes=("sma5", "rsi70"), single=False):
    idx = sorted(set().union(*[set(d.index) for d in datas.values()]))
    edges = thirds(pd.DatetimeIndex(idx))
    log(f"\n=== {name} ({len(datas)} symbols) periods " + ", ".join(f"{pd.Timestamp(edges[i]).date()}->{pd.Timestamp(edges[i + 1]).date()}" for i in range(3)))
    for thr in thrs:
        for mode in modes:
            trades, rnd = evaluate(datas, market, thr, mode)
            if not trades:
                log(f"RSI2<{thr} exit {mode}: no trades")
                continue
            avg = np.mean([t[2] for t in trades]) * 100
            pct = float((rnd * 100 < avg).mean() * 100)
            pp = per_period(trades, edges)
            ok = all(np.isfinite(a) and a > 0 and n >= 10 for a, n in pp) and pct >= 95
            log(f"RSI2<{thr:2d} exit {mode}: trades {len(trades):4d} win {100 * np.mean([t[2] > 0 for t in trades]):3.0f}% avg {avg:+.2f}%/trade | random "
                f"{np.mean(rnd) * 100:+.2f}% (95th pct {np.percentile(rnd, 95) * 100:+.2f}%) -> beats {pct:3.0f}% of random | per period " +
                " ".join(f"{a * 100:+.2f}%(n{n})" for a, n in pp) + f" | {'PASS' if ok else 'no'}")
            if single:
                for s, d in datas.items():
                    eh = equity_vs_hold(d, trades, edges)
                    log("    compounded vs buy&hold: " + " | ".join(f"P{p + 1} {e:+.0f}% vs {b:+.0f}% (in market {m:.0f}%)" for p, (e, b, m) in enumerate(eh)))


def main():
    from loguru import logger
    logger.remove()
    from paper_trader.config import settings
    from paper_trader.data.fetcher import DataFetcher
    from scripts.momentum_capital_test import nifty100
    fx = DataFetcher()
    start = (datetime.now() - timedelta(days=365 * 12)).strftime("%Y-%m-%d")

    def get(sym, india=False):
        try:
            df = fx.fetch(sym, start_date=start, india=india)
            return prep(df) if df is not None and len(df) > 400 else None
        except Exception:
            return None

    for sym in ("SPY", "QQQ", "DIA", "IWM"):
        d = get(sym)
        if d is not None:
            report_group(sym, {sym: d}, "US", single=True)
    for sym in ("^NSEI", "^NSEBANK"):
        d = get(sym)
        if d is not None:
            report_group(sym + " (index; trade via NIFTYBEES/BANKBEES)", {sym: d}, "IN", single=True)
    us = {s: d for s in settings.us_stocks if (d := get(s)) is not None}
    report_group("US stocks (our universe, survivorship applies)", us, "US")
    n100 = nifty100()
    ind = {s: d for s in n100 if (d := get(s, india=True)) is not None}
    if ind:
        report_group("Nifty 100 stocks (today's members, survivorship applies)", ind, "IN")
    print("\nCaveats: next-open fills, no dividends, costs per side as stated, random control uses the same eligible days and exits.")


if __name__ == "__main__":
    main()
