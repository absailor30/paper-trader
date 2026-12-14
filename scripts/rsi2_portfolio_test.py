"""Portfolio-level test of short-term pullback rules on stock baskets, the way a SMALL account would trade them.
Rules (all only when close > SMA200; signal at the close, buy at the NEXT open, at most `slots` positions, most oversold first):
  rsi2_sma5   : RSI(2) < 10, sell at next open after close > SMA5
  rsi2_70     : RSI(2) < 5,  sell at next open after RSI(2) > 70
  cum_rsi2    : RSI(2) today + yesterday < 35, sell after RSI(2) > 65
  ibs         : close in the bottom 20% of the day's range AND close below yesterday's low, sell after close > yesterday's high
Every position is also sold after 10 trading days. Each new position gets equity/slots. India: WHOLE shares, real delivery charges incl. the fixed
Rs15.93 DP charge per sell, brokerage Rs0 or Rs20/order. US: fractional shares (as Alpaca allows), 0.05% + 0.05% slippage per side.
Scored on 3 consecutive periods: PASS = positive in all three, max drawdown better than -30%, and ahead of cash. Shown next to the index and the
equal-weight basket. Our code only; run via the rsi2-portfolio-test workflow."""
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.marketlab_momentum_test import period_stats, thirds  # noqa: E402
from scripts.marketlab_swing_test import ew_benchmark  # noqa: E402
from scripts.momentum_capital_test import order_cost  # noqa: E402
from scripts.options_signal_rr_test import rsi  # noqa: E402

RULES = ("rsi2_sma5", "rsi2_70", "cum_rsi2", "ibs")
MAX_HOLD = 10


def frames(data: dict):
    """data: {sym: df(open, high, low, close)} -> dict of aligned DataFrames."""
    f = {k: pd.DataFrame({s: d[k] for s, d in data.items()}).sort_index() for k in ("open", "high", "low", "close")}
    c = f["close"]
    f["sma200"], f["sma5"] = c.rolling(200, min_periods=200).mean(), c.rolling(5).mean()
    f["rsi2"] = c.apply(lambda s: rsi(s.dropna(), 2)).reindex(c.index)
    rng = (f["high"] - f["low"]).replace(0, np.nan)
    f["ibs"] = (c - f["low"]) / rng
    return f


def rule_masks(f, rule):
    c, up = f["close"], f["close"] > f["sma200"]
    r2 = f["rsi2"]
    if rule == "rsi2_sma5":
        return up & (r2 < 10), c > f["sma5"], r2
    if rule == "rsi2_70":
        return up & (r2 < 5), r2 > 70, r2
    if rule == "cum_rsi2":
        cum = r2 + r2.shift(1)
        return up & (cum < 35), r2 > 65, cum
    if rule == "ibs":
        return up & (f["ibs"] < 0.2) & (c < f["low"].shift(1)), c > f["high"].shift(1), f["ibs"]
    raise ValueError(rule)


def us_cost(value, side, brokerage=0.0):
    return 0.001 * value


def simulate(f, rule, capital, slots, market="IN", brokerage=0.0, fractional=False, first=200):
    entry, exit_, score = rule_masks(f, rule)
    O, C = f["open"].values, f["close"].values
    E, X, S = entry.values, exit_.values, score.values
    cost = (lambda v, side: order_cost(v, side, brokerage)) if market == "IN" else us_cost
    dates = f["close"].index
    cash, pos, eq, costs, ntr, inv = float(capital), {}, [], 0.0, 0, []   # pos: col -> [shares, entry_index]
    last = np.where(np.isfinite(C[0]), C[0], np.nan)
    for t in range(first, len(dates)):
        o = O[t]
        if t > first:
            for j in list(pos):                                            # exits at today's open (decided at yesterday's close)
                sh, ei = pos[j]
                if np.isfinite(o[j]) and (X[t - 1][j] or t - ei >= MAX_HOLD):
                    v = sh * o[j]
                    c = cost(v, "SELL")
                    cash += v - c
                    costs += c
                    del pos[j]
            free = slots - len(pos)
            if free > 0:
                cand = [j for j in np.flatnonzero(np.nan_to_num(E[t - 1], nan=0).astype(bool)) if j not in pos and np.isfinite(o[j]) and o[j] > 0]
                cand.sort(key=lambda j: S[t - 1][j])
                equity = cash + sum(sh * last[j] for j, (sh, _) in pos.items())
                for j in cand[:free]:
                    alloc = min(equity / slots, cash)
                    sh = alloc / (o[j] * 1.003) if fractional else int(alloc // (o[j] * 1.003))
                    if sh <= 0:
                        continue
                    v = sh * o[j]
                    c = cost(v, "BUY")
                    if v + c > cash:
                        continue
                    cash -= v + c
                    costs += c
                    ntr += 1
                    pos[j] = [sh, t]
        last = np.where(np.isfinite(C[t]), C[t], last)
        held = sum(sh * last[j] for j, (sh, _) in pos.items())
        inv.append(held)
        eq.append(cash + held)
    curve = pd.Series(eq, index=dates[first:])
    yrs = max((dates[-1] - dates[first]).days / 365.25, 1e-9)
    return {"curve": curve, "invested": pd.Series(inv, index=dates[first:]), "trades": ntr, "trades_yr": ntr / yrs, "cost_pct_yr": costs / capital / yrs * 100,
            "cagr": ((curve.iloc[-1] / capital) ** (1 / yrs) - 1) * 100, "dd": float((curve / curve.cummax() - 1).min() * 100)}


def report(name, f, index_curve, configs, log=print):
    ew = ew_benchmark(f["close"])
    ew = ew[ew.index >= f["close"].index[200]]
    ew = ew / ew.iloc[0]
    edges = thirds(ew.index)
    ix = index_curve[index_curve.index >= ew.index[0]]
    ix = ix / ix.iloc[0]
    def per(c):
        return [period_stats(c, edges[p], edges[p + 1])["ret"] for p in range(3)]
    log(f"\n=== {name}: {f['close'].shape[1]} stocks; periods " + ", ".join(f"{pd.Timestamp(edges[i]).date()}->{pd.Timestamp(edges[i + 1]).date()}" for i in range(3)))
    log("benchmarks (price only, no costs): index " + " ".join(f"P{p + 1} {v:+.0f}%" for p, v in enumerate(per(ix))) +
        f" (DD {float((ix / ix.cummax() - 1).min() * 100):.0f}%) | equal-weight basket " + " ".join(f"P{p + 1} {v:+.0f}%" for p, v in enumerate(per(ew))) +
        f" (DD {float((ew / ew.cummax() - 1).min() * 100):.0f}%)")
    rows = []
    for rule in RULES:
        for cfg in configs:
            r = simulate(f, rule, **cfg)
            ps = per(r["curve"])
            ok = all(v > 0 for v in ps) and r["dd"] > -30
            rows.append((rule, cfg, r, ps, ok))
            label = f"Rs{cfg['capital']:,}" if cfg.get("market", "IN") == "IN" else f"${cfg['capital']:,}"
            log(f"{rule:10s} {label:>9s} slots {cfg['slots']:2d}{' brok Rs20' if cfg.get('brokerage') else ''}: " +
                " ".join(f"P{p + 1} {v:+6.1f}%" for p, v in enumerate(ps)) + f" | CAGR {r['cagr']:+5.1f}% DD {r['dd']:6.1f}% | "
                f"{r['trades_yr']:5.0f} trades/yr, costs {r['cost_pct_yr']:4.1f}%/yr | {'PASS' if ok else 'no'}")
    return rows


def main():
    from loguru import logger
    logger.remove()
    from paper_trader.config import settings
    from paper_trader.data.fetcher import DataFetcher
    from scripts.momentum_capital_test import nifty100
    fx = DataFetcher()
    start = (datetime.now() - timedelta(days=365 * 12)).strftime("%Y-%m-%d")

    def load(syms, india):
        out = {}
        for s in syms:
            try:
                d = fx.fetch(s, start_date=start, india=india)
                if d is not None and len(d) > 400:
                    out[s] = d[["open", "high", "low", "close"]].astype(float)
            except Exception:
                pass
        return out

    def idx(sym):
        d = fx.fetch(sym, start_date=start)
        return d["close"].astype(float)

    ind = load(nifty100(), True)
    fi = frames(ind)
    report("INDIA Nifty 100 (today's members)", fi, idx("^NSEI"), [
        {"capital": 10_000, "slots": 3}, {"capital": 10_000, "slots": 5},
        {"capital": 100_000, "slots": 5}, {"capital": 100_000, "slots": 10}, {"capital": 100_000, "slots": 10, "brokerage": 20.0}])
    us = load(settings.us_stocks, False)
    fu = frames(us)
    report("US (our 24 stocks)", fu, idx("SPY"), [
        {"capital": 100, "slots": 5, "market": "US", "fractional": True}, {"capital": 1_000, "slots": 10, "market": "US", "fractional": True}])
    print("\nCaveats: survivorship (today's index members), next-open fills with slippage, no dividends, 4 rules x several sizes tried.")


if __name__ == "__main__":
    main()
