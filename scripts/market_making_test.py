"""Market making, Virtu-style: quote a BUY at the best bid and a SELL at the best ask at the same time, earn the spread when both fill, keep
inventory small. Replayed trade-by-trade on REAL Binance trades (data.binance.vision aggTrades).
Book estimate from the tape: a trade where the buyer was the maker hit the bid (price = best bid); otherwise it lifted the ask (= best ask).
Our quotes use only trades BEFORE the current one. Fill rule (OPTIMISTIC, an upper bound): our bid fills on the next sell-aggressor trade at or
below it with size >= our quote; we are assumed first in the queue (a real newcomer is last). Quote $100 a side; inventory capped at 5 quotes
(then only the reducing side is quoted); leftover inventory sold at the day's last price paying the taker fee.
Fees per fill: retail maker fees (spot 0.075% with BNB, USD-M futures 0.02%), versus zero, versus a 0.005% REBATE (big market makers are PAID to
provide liquidity). Reports spread captured vs fees, inventory gains/losses, net, and the share of profitable hours.
Our code only; run via the market-making-test workflow."""
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.binance_vision import get_zip_csv  # noqa: E402

DAYS = ("2025-02-03", "2025-06-02", "2025-10-01", "2026-02-02", "2026-06-01", "2026-11-02")
SPOT = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "ETHBTC", "ARBUSDT")
PERP = ("BTCUSDT", "ETHUSDT", "DOGEUSDT")
FEES = {"spot": 0.00075, "perp": 0.0002}
TAKER = {"spot": 0.001, "perp": 0.0005}


def load(kind, sym, day):
    path = (f"spot/daily/aggTrades/{sym}/{sym}-aggTrades-{day}.zip" if kind == "spot"
            else f"futures/um/daily/aggTrades/{sym}/{sym}-aggTrades-{day}.zip")
    df = get_zip_csv(path)
    if df is None or not len(df):
        return None
    a = df.iloc[:, [1, 2, 5, 6]].copy()
    a.columns = ["p", "q", "t", "m"]
    a["m"] = a["m"].astype(str).str.lower().eq("true")
    t = pd.to_numeric(a["t"])
    a["t"] = np.where(t > 1e14, t // 1000, t)
    return a.astype({"p": float, "q": float})


def simulate(tr: pd.DataFrame, fee: float, taker: float, quote_usd=100.0, max_q=5):
    p, q, m, t = tr["p"].values, tr["q"].values, tr["m"].values, tr["t"].values
    px0 = p[0]
    s = quote_usd / px0                                   # quote_usd is in the pair's QUOTE currency (BTC for ETHBTC)
    bid = ask = np.nan
    inv, cash, fills, spread_bps, fee_paid = 0.0, 0.0, 0, [], 0.0
    hour_eq, cur_hour = {}, t[0] // 3_600_000
    for i in range(len(p)):
        pi = p[i]
        if np.isfinite(bid) and np.isfinite(ask) and ask > bid:
            if m[i] and pi <= bid and inv < max_q * s and q[i] >= s:      # someone sold into our bid
                cash -= bid * s
                fee_paid += bid * s * fee
                inv += s
                fills += 1
            elif (not m[i]) and pi >= ask and inv > -max_q * s and q[i] >= s:  # someone bought from our ask
                cash += ask * s
                fee_paid += ask * s * fee
                inv -= s
                fills += 1
        if m[i]:
            bid = pi
        else:
            ask = pi
        if np.isfinite(bid) and np.isfinite(ask) and ask > bid and i % 50 == 0:
            spread_bps.append((ask - bid) / ((ask + bid) / 2) * 1e4)
        h = t[i] // 3_600_000
        if h != cur_hour:
            hour_eq[cur_hour] = cash + inv * pi - fee_paid
            cur_hour = h
    last = p[-1]
    final_gross = cash + inv * last
    exit_cost = abs(inv) * last * taker
    hour_eq[cur_hour] = final_gross - fee_paid - exit_cost
    he = pd.Series(hour_eq).sort_index().diff().dropna()
    return {"fills": fills, "spread_bps": float(np.median(spread_bps)) if spread_bps else float("nan"),
            "gross": final_gross, "fees": fee_paid, "exit_cost": exit_cost, "net": final_gross - fee_paid - exit_cost,
            "traded_usd": fills * quote_usd, "pos_hours": float((he > 0).mean() * 100) if len(he) else float("nan")}


def run(kind, syms, days, log=print):
    rows = []
    for sym in syms:
        for day in days:
            tr = load(kind, sym, day)
            if tr is None or len(tr) < 1000:
                continue
            qv = 0.0012 if sym.endswith("BTC") else 100.0          # ~$100 either way
            for label, fee in (("retail fee", FEES[kind]), ("zero fee", 0.0), ("rebate -0.005%", -0.00005)):
                r = simulate(tr, fee, TAKER[kind], quote_usd=qv)
                if sym.endswith("BTC"):                           # report in USD: convert BTC amounts at ~the day's BTC price
                    btc = load("spot", "BTCUSDT", day)
                    k = float(btc["p"].median()) if btc is not None else 1.0
                    r = {**r, **{x: r[x] * k for x in ("gross", "fees", "exit_cost", "net")}, "traded_usd": r["fills"] * qv * k}
                rows.append({"kind": kind, "sym": sym, "day": day, "fee": label, **r, "trades": len(tr)})
    df = pd.DataFrame(rows)
    if df.empty:
        log(f"{kind}: no data")
        return df
    for sym, g in df.groupby("sym"):
        r0 = g[g["fee"] == "retail fee"]
        log(f"\n{kind.upper()} {sym}: median quoted spread {r0['spread_bps'].median():.2f} bps vs maker fee {FEES[kind] * 1e4:.1f} bps per fill "
            f"({2 * FEES[kind] * 1e4:.1f} bps per round trip) | fills/day {r0['fills'].mean():.0f}")
        for fee, h in g.groupby("fee", sort=False):
            log(f"   {fee:15s}: net per day " + " ".join(f"{d[5:]}:{v:+7.2f}$" for d, v in zip(h["day"], h["net"])) +
                f" | total {h['net'].sum():+8.2f}$ on ${h['traded_usd'].sum():,.0f} traded | profitable days {100 * (h['net'] > 0).mean():.0f}% "
                f"| profitable hours {h['pos_hours'].mean():.0f}% | spread earned before fees {(h['gross'].sum()):+.2f}$")
    return df


def main():
    a = run("spot", SPOT, DAYS)
    b = run("perp", PERP, DAYS)
    df = pd.concat([a, b])
    if len(df):
        s = df.groupby("fee")["net"].agg(["sum", lambda x: (x > 0).mean() * 100])
        print("\nALL pairs/days: total net by fee level (USD, $100 quotes): " + " | ".join(f"{k}: {v['sum']:+.2f}$ ({v.iloc[1]:.0f}% days positive)"
                                                                                        for k, v in s.iterrows()))
    print("\nCaveats: OPTIMISTIC upper bound (first in queue, no latency, fills only need the tape to reach our price); real retail quotes "
          "sit behind HFT firms and get filled mostly when the price is about to move against them (adverse selection).")


if __name__ == "__main__":
    main()
