"""Backtest on REAL NSE settlement prices (data/nifty_opts.csv.gz from scripts/nse_options_data.py): Nifty index options, Rs1,00,000 account.
Strategies: iron condor and put credit spread (defined risk, SELL premium) vs a long straddle (BUY premium, the control). Entry at a day's settlement
price, exit at expiry or earlier by a 50%-profit / 100%-loss rule. Short strikes are placed at +-k x the ATM straddle price from spot (about 0.8 sigma for
k=1); wings are 0.5 x straddle further out. Position size: the max loss of the trade = risk% of the account (fractional lots - real lots are
indivisible; see the lot line). Costs: Rs20/leg/side, STT 0.1% on premium sold (0.15% on intrinsic of long legs exercised), exchange/SEBI/GST/stamp, plus
slippage in index points per unit per leg-side. Scored on 3 consecutive periods: PASS = positive in all three AND worst drawdown above -30%.
Our code only; run via the nifty-options-backtest workflow."""
import gzip
import math
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.marketlab_momentum_test import period_stats, thirds  # noqa: E402

BROK, STT_SELL, STT_EXER, TXN, SEBI, STAMP_BUY, GST = 20.0, 0.001, 0.0015, 0.0005, 1e-6, 0.00003, 0.18


def leg_cost(value, side):
    """Charges on one option order whose premium value is `value` (rupees)."""
    txn, sebi = TXN * value, SEBI * value
    return BROK + GST * (BROK + txn + sebi) + txn + sebi + (STT_SELL * value if side == "SELL" else STAMP_BUY * value)


def build(df: pd.DataFrame) -> dict:
    """DataFrame (date, expiry, strike, typ, settle, spot, lot) -> {'days': [...], 'chain': {day: {expiry: {(strike,typ): settle}}}, 'spot': {day: x}}"""
    df = df.copy()
    df["date"], df["expiry"] = pd.to_datetime(df["date"]), pd.to_datetime(df["expiry"])
    chain, spot = {}, {}
    for d, g in df.groupby("date"):
        spot[d] = float(g["spot"].iloc[0])
        ch = {}
        for e, h in g.groupby("expiry"):
            ch[e] = {(float(k), t): float(s) for k, t, s in zip(h["strike"], h["typ"], h["settle"])}
        chain[d] = ch
    lots = pd.to_numeric(df["lot"], errors="coerce").dropna() if "lot" in df else pd.Series(dtype=float)
    return {"days": sorted(chain), "chain": chain, "spot": spot, "lot": int(lots.iloc[-1]) if len(lots) else None}


def _legs(strat, ch, sp, k, w=0.5):
    cs = sorted(s for (s, t) in ch if t == "CE")
    ps = sorted(s for (s, t) in ch if t == "PE")
    both = [s for s in cs if (s, "PE") in ch]
    if not both:
        return None
    atm = min(both, key=lambda s: abs(s - sp))
    st = ch[(atm, "CE")] + ch[(atm, "PE")]
    if strat == "straddle_long":
        return [("CE", atm, 1), ("PE", atm, 1)], st
    below = [s for s in ps if s <= sp - k * st]
    if not below:
        return None
    sput = max(below)
    lows = [s for s in ps if s <= sput - w * st]
    if not lows:
        return None
    legs = [("PE", sput, -1), ("PE", max(lows), 1)]
    if strat == "condor":
        above = [s for s in cs if s >= sp + k * st]
        if not above:
            return None
        sc = min(above)
        highs = [s for s in cs if s >= sc + w * st]
        if not highs:
            return None
        legs += [("CE", sc, -1), ("CE", min(highs), 1)]
    return legs, st


def simulate(D, strat, dte, k, exit_rule, slip, risk=0.05, capital=100_000.0, tp=0.5, sl=1.0, lot=None, start=0, max_lot_risk=0.10):
    """lot=None: fractional units sized to the risk budget. lot=N: whole lots only; if the budget is below one lot's max loss, take ONE lot only when
    that loss is <= max_lot_risk of the account, otherwise skip the trade (counted in 'skipped')."""
    days, chain, spot = D["days"], D["chain"], D["spot"]
    cash, trade, eq, trades, costs, skipped = float(capital), None, [], [], 0.0, 0

    def mark(tr, ch, sp, d):
        tot = 0.0
        for lg in tr["legs"]:
            px = ch.get(tr["exp"], {}).get((lg["k"], lg["t"]))
            if px is None:
                if d == tr["exp"] and tr["exp"] in ch:
                    px = 0.0                    # expiry day: contracts that settled worthless are not listed
                elif d >= tr["exp"]:
                    px = max(sp - lg["k"], 0) if lg["t"] == "CE" else max(lg["k"] - sp, 0)    # expiry-day data missing: intrinsic at today's spot
                else:
                    px = lg["last"]
            lg["last"] = px
            tot += lg["side"] * px
        return tot

    for di, d in enumerate(days):
        ch, sp = chain[d], spot[d]
        if trade:
            m = mark(trade, ch, sp, d)
            pnl_unit = m - trade["entry_val"]                       # per-unit value change of the long-minus-short package
            at_exp = d >= trade["exp"]
            hit = exit_rule == "manage" and (pnl_unit >= tp * trade["basis"] or pnl_unit <= -sl * trade["basis"])
            if at_exp or hit:
                c = 0.0
                for lg in trade["legs"]:
                    px = lg["last"]
                    if at_exp:
                        if lg["side"] > 0 and px > 0:
                            c += STT_EXER * px * trade["qty"]       # exercise STT on long ITM legs
                    else:
                        fill = max(px - slip, 0.05) if lg["side"] > 0 else px + slip   # closing: sell longs, buy back shorts
                        c += leg_cost(trade["qty"] * fill, "SELL" if lg["side"] > 0 else "BUY")
                        px = fill
                    cash += lg["side"] * px * trade["qty"]
                cash -= c
                costs += c
                trades.append((cash - trade["cash0"]) / trade["cash0"])
                trade = None
        if trade is None and di >= start and d != days[-1] and cash >= 0.2 * capital:      # below 20% of the starting account = ruined, stop trading
            cands = [(e, (e - d).days) for e in ch if (e - d).days >= max(3, 0.6 * dte)]
            if cands:
                e = min(cands, key=lambda x: abs(x[1] - dte))[0]
                got = _legs(strat, ch[e], sp, k)
                if got:
                    legs, st = got
                    fills, ok = [], True
                    for t, kk, side in legs:
                        px = ch[e].get((kk, t))
                        if not px or px < 0.1:
                            ok = False
                            break
                        fills.append(px + slip if side > 0 else max(px - slip, 0.05))
                    if ok:
                        net = sum(-s * f for (_, _, s), f in zip(legs, fills))        # >0 = credit per unit
                        if strat == "straddle_long":
                            maxloss = -net
                        else:
                            wp = legs[0][1] - legs[1][1]
                            wc = (legs[3][1] - legs[2][1]) if strat == "condor" else 0
                            maxloss = max(wp, wc) - net
                        if maxloss > 0:
                            qty = cash * risk / maxloss
                            if lot:
                                lots = int(qty // lot)
                                if lots < 1:
                                    if maxloss * lot <= max_lot_risk * cash:
                                        lots = 1
                                    else:
                                        skipped += 1
                                        lots = 0
                                qty = lots * lot
                            if qty <= 0:
                                eq.append(cash)
                                continue
                            c = sum(leg_cost(qty * f, "BUY" if s > 0 else "SELL") for (_, _, s), f in zip(legs, fills))
                            cash0 = cash
                            cash += qty * net - c
                            costs += c
                            ev = -net                               # entry package value per unit (long positive) for mark comparison
                            trade = {"exp": e, "qty": qty, "cash0": cash0, "entry_val": ev, "basis": abs(net) if strat != "straddle_long" else -net,
                                     "legs": [{"t": t, "k": kk, "side": s, "last": f} for (t, kk, s), f in zip(legs, fills)]}
        val = cash
        if trade:
            val += trade["qty"] * sum(lg["side"] * lg["last"] for lg in trade["legs"])
        eq.append(val)
    years = max((days[-1] - days[0]).days / 365.25, 1e-9)
    return {"curve": pd.Series(eq, index=days), "trades": trades, "cost_pct_yr": costs / capital / years * 100, "skipped": skipped}


def run_grid(D, nf, strats=("condor", "put_spread", "straddle_long"), dtes=(7, 30), ks=(1.0, 1.5), exits=("expiry", "manage"), slips=(1.0, 2.0)):
    edges, rows = thirds(nf.index), []
    for s in strats:
        for dte in dtes:
            for k in (ks if s != "straddle_long" else (1.0,)):
                for ex in exits:
                    for sl in slips:
                        r = simulate(D, s, dte, k, ex, sl)
                        row = {"strat": s, "dte": dte, "k": k, "exit": ex, "slip": sl, "n": len(r["trades"]), "cost": r["cost_pct_yr"], "pass": True, "ruin": bool(r["curve"].min() < 0.2 * 100_000),
                               "win": 100 * float(np.mean([t > 0 for t in r["trades"]])) if r["trades"] else 0.0,
                               "worst": 100 * min(r["trades"]) if r["trades"] else 0.0}
                        for p in range(3):
                            st = period_stats(r["curve"], edges[p], edges[p + 1])
                            row[f"P{p + 1}"] = (st["ret"], st["dd"])
                            row["pass"] = bool(row["pass"] and st["ret"] > 0 and st["dd"] > -30)
                        rows.append(row)
    return rows, edges


def report(rows, edges, nf, lot, log=print):
    log("Nifty (price only): " + " | ".join(f"P{p + 1} {period_stats(nf, edges[p], edges[p + 1])['ret']:+.0f}%" for p in range(3)))
    log("Periods: " + ", ".join(f"{pd.Timestamp(edges[i]).date()}->{pd.Timestamp(edges[i + 1]).date()}" for i in range(3)))
    for r in rows:
        cells = " | ".join(f"P{p + 1} {r[f'P{p + 1}'][0]:+7.1f}% (DD {r[f'P{p + 1}'][1]:6.1f})" for p in range(3))
        log(f"{'RUIN ' if r['ruin'] else ''}{r['strat']:13s} dte {r['dte']:2d} k {r['k']:.1f} {r['exit']:6s} slip {r['slip']:.0f}pt: {cells} | trades {r['n']:3d} win {r['win']:3.0f}% worst {r['worst']:6.1f}% costs {r['cost']:4.1f}%/yr | {'PASS' if r['pass'] else 'no'}")
    keys = {(r["strat"], r["dte"], r["k"], r["exit"]) for r in rows}
    robust = [k for k in sorted(keys) if all(r["pass"] for r in rows if (r["strat"], r["dte"], r["k"], r["exit"]) == k)]
    log(f"\nROBUST (pass at every slippage level): {robust if robust else 'none'}")
    log(f"\nPassing {sum(r['pass'] for r in rows)} of {len(rows)} (positive in all 3 periods and no drawdown beyond -30%). Latest Nifty lot size in data: {lot}. "
        f"Fractional lots assumed; REAL prices, 7 years, {len(rows)} variants tried on one dataset, risk 5%/trade, trading stops below 20% of capital (RUIN), entries at settlement prices.")


def main(path="data/nifty_opts.csv.gz"):
    with gzip.open(path, "rt") as f:
        df = pd.read_csv(f)
    D = build(df)
    print(f"days {len(D['days'])} {D['days'][0].date()} -> {D['days'][-1].date()}, rows {len(df)}, lot {D['lot']}", flush=True)
    nf = pd.Series([D["spot"][d] for d in D["days"]], index=D["days"])
    nf = nf / nf.iloc[0]
    rows, edges = run_grid(D, nf)
    report(rows, edges, nf, D["lot"])


if __name__ == "__main__":
    main()
