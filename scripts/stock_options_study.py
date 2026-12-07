"""Out-of-sample test of chart-signal option BUYING with fixed reward:risk exits on NSE STOCK options (all F&O stocks, real daily prices, 2018-2026).
The RSI-pullback rule was found on the NIFTY index; here it meets ~200 stocks it was never tuned on. Random entries (same exits) are the control.
Survivorship-free: every stock that had options on a given day is used, straight from NSE's own daily F&O bhavcopy files.
Pipeline: download every daily file -> daily stock price (NSE underlying column / expiry-day settlement / put-call parity) -> split/bonus detection
-> signals on the adjusted close -> the exact contract each signal buys at the NEXT day's settlement (~30-day monthly expiry, ATM or 2% ITM) ->
its real daily settlement path -> exits: stop -R / target +ratio*R on the premium, or 7 days before expiry. Costs: real Indian option charges for
Rs1L account risking 1% (Rs1,000) per trade, plus slippage % of premium per side. Our code only; run via the stock-options-study workflow."""
import itertools
import math
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.nifty_options_backtest import leg_cost  # noqa: E402
from scripts.nse_options_data import url_for  # noqa: E402
from scripts.options_signal_rr_test import signals  # noqa: E402

ZIPS = "data/fo_zips"
CAPITAL, RISK = 100_000.0, 0.01
SIGS = ("rsi_pullback", "ema20_50", "random")


# ---------- download & parse ----------
def zip_path(d: date) -> str:
    return f"{ZIPS}/{d:%Y%m%d}.zip"


def download(d: date):
    p = zip_path(d)
    if os.path.exists(p):
        return d, "have"
    for attempt in range(4):
        try:
            raw = urllib.request.urlopen(urllib.request.Request(url_for(d), headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read()
            with open(p, "wb") as f:
                f.write(raw)
            return d, "ok"
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return d, "missing"
        except Exception:
            pass
        time.sleep(2 * (attempt + 1))
    return d, "failed"


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    """Either bhavcopy format -> stock-option rows: sym, exp, K, t, settle, vol, oi, lot, under (under is NaN in the old format)."""
    if "INSTRUMENT" in df.columns:
        x = df[df["INSTRUMENT"].astype(str).str.strip() == "OPTSTK"]
        out = pd.DataFrame({"sym": x["SYMBOL"].astype(str).str.strip(), "exp": pd.to_datetime(x["EXPIRY_DT"], format="%d-%b-%Y"),
                            "K": x["STRIKE_PR"].astype(float), "t": x["OPTION_TYP"].astype(str).str.strip(), "settle": x["SETTLE_PR"].astype(float),
                            "vol": x["CONTRACTS"].astype(float), "oi": x["OPEN_INT"].astype(float), "lot": np.nan, "under": np.nan})
    else:
        x = df[df["FinInstrmTp"].astype(str).str.strip() == "STO"]
        out = pd.DataFrame({"sym": x["TckrSymb"].astype(str).str.strip(), "exp": pd.to_datetime(x["XpryDt"]), "K": x["StrkPric"].astype(float),
                            "t": x["OptnTp"].astype(str).str.strip(), "settle": x["SttlmPric"].astype(float), "vol": x["TtlTradgVol"].astype(float),
                            "oi": x["OpnIntrst"].astype(float), "lot": pd.to_numeric(x["NewBrdLotQty"], errors="coerce"),
                            "under": pd.to_numeric(x["UndrlygPric"], errors="coerce")})
    return out.reset_index(drop=True)


def read_day(d: date):
    p = zip_path(d)
    if not os.path.exists(p):
        return None
    try:
        return normalize(pd.read_csv(p, low_memory=False))
    except Exception:
        return None


def day_spots(n: pd.DataFrame, d: date) -> pd.Series:
    """Per-stock price for day d. Priority: expiry-day settlement (NSE puts the underlying's settlement price in SETTLE of expiring contracts),
    then NSE's underlying column (new format), then put-call parity on the nearest expiry with >= 3 days left."""
    dt = pd.Timestamp(d)
    out = n[(n["exp"] == dt) & (n["settle"] > 0)].groupby("sym")["settle"].median()
    und = n.dropna(subset=["under"]).groupby("sym")["under"].first()
    out = out.combine_first(und)
    rest = n[~n["sym"].isin(out.index) & (n["exp"] >= dt + pd.Timedelta(days=3)) & (n["settle"] > 0)]
    if len(rest):
        near = rest.groupby("sym")["exp"].transform("min")
        r = rest[rest["exp"] == near]
        pt = r.pivot_table(index=["sym", "K"], columns="t", values="settle", aggfunc="first")
        if {"CE", "PE"} <= set(pt.columns):
            pt = pt.dropna(subset=["CE", "PE"])
            if len(pt):
                best = (pt["CE"] - pt["PE"]).abs().groupby(level=0).idxmin()
                T = r.groupby("sym")["exp"].first().reindex([i[0] for i in best]).values
                vals = {}
                for (sym, k), tt in zip(best, T):
                    ce, pe = pt.loc[(sym, k), "CE"], pt.loc[(sym, k), "PE"]
                    vals[sym] = k * math.exp(-0.07 * (pd.Timestamp(tt) - dt).days / 365) + ce - pe
                out = out.combine_first(pd.Series(vals, dtype=float))
    return out[out > 0]


# ---------- splits & signals ----------
def adjust_splits(s: pd.Series, lo=0.6, hi=1.6):
    """Detect corporate-action jumps (one-day ratio outside [lo, hi]) and back-adjust. Returns (adjusted series, set of split dates)."""
    s = s.dropna()
    r = s / s.shift(1)
    jumps = r[(r < lo) | (r > hi)]
    adj = s.copy()
    for d, ratio in jumps.items():
        adj.loc[adj.index < d] *= ratio
    return adj, set(jumps.index)


# ---------- trade outcome ----------
def outcome(path, entry_px, exp, R, ratio, slip, time_exit=7):
    """path: list of (date, settle) AFTER entry day. Returns (gross R multiple, exit date). Slippage is a fraction of premium per side."""
    fill = entry_px * (1 + slip)
    last = entry_px
    for d, px in path:
        last = px
        g = px / fill - 1
        at_exp = d >= exp
        if at_exp or g <= -R or g >= ratio * R or (exp - d).days <= time_exit:
            out = px if at_exp else px * (1 - slip)
            return (out / fill - 1) / R, d
    out = last * (1 - slip)
    return (out / fill - 1) / R, (path[-1][0] if path else None)


def cost_R(entry_px, rmult, R, slip):
    """Charges for one trade sized so that the stop loses RISK x CAPITAL (Rs1,000), expressed in R."""
    risk_amt = RISK * CAPITAL
    prem = risk_amt / R
    exit_val = max(prem * (1 + rmult * R), 0.0)
    return (leg_cost(prem, "BUY") + leg_cost(exit_val, "SELL")) / risk_amt


# ---------- main pipeline ----------
def build_dataset(start=date(2018, 1, 1), log=print):
    os.makedirs(ZIPS, exist_ok=True)
    days = [start + timedelta(n) for n in range((date.today() - start).days + 1)]
    days = [d for d in days if d.weekday() < 5]
    t0, stat = time.time(), {}
    with ThreadPoolExecutor(8) as ex:
        for d, s in ex.map(download, days):
            stat[s] = stat.get(s, 0) + 1
    log(f"download {stat} in {time.time() - t0:.0f}s", flush=True)
    spots, have = {}, []
    t0 = time.time()
    for i, d in enumerate(days):
        n = read_day(d)
        if n is None or not len(n):
            continue
        have.append(d)
        spots[pd.Timestamp(d)] = day_spots(n, d)
        if i % 300 == 0:
            log(f"  spots {i}/{len(days)} {time.time() - t0:.0f}s", flush=True)
    S = pd.DataFrame(spots).T.sort_index()
    log(f"trading days {len(S)}, stocks ever with options {S.shape[1]}", flush=True)
    return have, S


def make_signals(S: pd.DataFrame):
    """-> list of (sym, signal_name, signal_date, direction) and {sym: split dates}."""
    out, splits = [], {}
    for j, sym in enumerate(S.columns):
        adj, sp = adjust_splits(S[sym])
        splits[sym] = sp
        if len(adj) < 260:
            continue
        sg = signals(adj, seed=j)
        rnd = [k for k in sg if k.startswith("random")][0]
        for name, key in (("rsi_pullback", "rsi_pullback"), ("ema20_50", "ema20_50"), ("random", rnd)):
            v = sg[key]
            for d, x in v[v != 0].items():
                if d in sp:
                    continue
                out.append((sym, name, d, int(x)))
    return out, splits


def collect_trades(have, S, sigs, log=print):
    """Second pass over the files: pick each signal's contracts on the entry day and record their daily settlement paths."""
    tdays = [pd.Timestamp(d) for d in have]
    nxt = {tdays[i]: tdays[i + 1] for i in range(len(tdays) - 1)}
    pending = {}
    for sym, name, d, x in sigs:
        e = nxt.get(pd.Timestamp(d))
        if e is not None:
            pending.setdefault(e, []).append((sym, name, x))
    trades, watch, t0 = [], {}, time.time()
    for i, d in enumerate(tdays):
        need = {s for s, _, _ in pending.get(d, [])} | {w["sym"] for w in watch.values()}
        if not need:
            continue
        n = read_day(d.date())
        if n is None:
            continue
        n = n[n["sym"].isin(need)]
        sp = S.loc[d] if d in S.index else pd.Series(dtype=float)
        grp = dict(tuple(n.groupby("sym")))
        for tid in list(watch):
            w = watch[tid]
            g = grp.get(w["sym"])
            px = None
            if d >= w["exp"]:
                u = sp.get(w["sym"], np.nan)
                if np.isfinite(u):
                    px = max(u - w["K"], 0.0) if w["t"] == "CE" else max(w["K"] - u, 0.0)
            elif g is not None:
                m = g[(g["exp"] == w["exp"]) & (g["K"] == w["K"]) & (g["t"] == w["t"])]
                if len(m) and m["settle"].iloc[0] > 0:
                    px = float(m["settle"].iloc[0])
            if px is not None:
                trades[tid]["path"].append((d, px))
            if d >= w["exp"]:
                del watch[tid]
        for sym, name, x in pending.get(d, []):
            g, u = grp.get(sym), sp.get(sym, np.nan)
            if g is None or not np.isfinite(u):
                continue
            dte = (g["exp"] - d).dt.days
            ok = g[(dte >= 20) & (dte <= 50)]
            if not len(ok):
                continue
            e = ok.loc[(dte[ok.index] - 30).abs().idxmin(), "exp"]
            t = "CE" if x > 0 else "PE"
            ch = g[(g["exp"] == e) & (g["t"] == t) & (g["settle"] > 0)]
            for itm in (0.0, 0.02):
                if not len(ch):
                    continue
                want = u * (1 - itm) if x > 0 else u * (1 + itm)
                row = ch.loc[(ch["K"] - want).abs().idxmin()]
                if row["settle"] < 0.5:
                    continue
                trades.append({"sym": sym, "sig": name, "dir": x, "itm": itm, "entry": d, "exp": e, "K": float(row["K"]), "t": t,
                               "px": float(row["settle"]), "vol": float(row["vol"]), "oi": float(row["oi"]),
                               "lot": float(row["lot"]) if pd.notna(row["lot"]) else np.nan, "path": []})
                watch[len(trades) - 1] = {"sym": sym, "exp": e, "K": float(row["K"]), "t": t}
        if i % 300 == 0:
            log(f"  trades pass {i}/{len(tdays)} trades {len(trades)} watching {len(watch)} {time.time() - t0:.0f}s", flush=True)
    return trades


def evaluate(trades, splits, edges, Rs=(0.25, 0.33), ratios=(2.0, 3.0), slips=(0.01, 0.03)):
    rows = []
    for sig, R, ratio, itm, liq in itertools.product(SIGS, Rs, ratios, (0.0, 0.02), ("all", "traded")):
        sel = [t for t in trades if t["sig"] == sig and t["itm"] == itm and t["path"] and (liq == "all" or t["vol"] > 0)]
        res = {}
        for slip in slips:
            rs, per = [], [[], [], []]
            for t in sel:
                g, xd = outcome(t["path"], t["px"], t["exp"], R, ratio, slip)
                if xd is None or any(t["entry"] < s <= xd for s in splits.get(t["sym"], ())):
                    continue
                net = g - cost_R(t["px"], g, R, slip)
                rs.append((t["entry"], xd, net))
                p = 0 if t["entry"] < edges[1] else (1 if t["entry"] < edges[2] else 2)
                per[p].append(net)
            res[slip] = (rs, per)
        rs, per = res[slips[0]]
        rs3, per3 = res[slips[-1]]
        ok = all(len(p) >= 30 and np.mean(p) > 0 for p in per) and all(len(p) >= 30 and np.mean(p) > 0 for p in per3)
        rows.append({"sig": sig, "R": R, "ratio": ratio, "itm": itm, "liq": liq, "n": len(rs), "win": 100 * np.mean([x[2] > 0 for x in rs]) if rs else 0,
                     "avg": np.mean([x[2] for x in rs]) if rs else 0, "avg3": np.mean([x[2] for x in rs3]) if rs3 else 0,
                     "per": [np.mean(p) if p else float("nan") for p in per3], "pass": ok, "trades": rs3})
    return rows


def portfolio(trs, max_open=10):
    """Equity path when every trade risks 1% of current equity, at most max_open at once (trades taken in entry order)."""
    eq, open_, curve = CAPITAL, [], []
    for entry, xd, r in sorted(trs, key=lambda x: x[0]):
        for o in [o for o in open_ if o[0] <= entry]:
            eq += o[1]
            curve.append((o[0], eq))
            open_.remove(o)
        if len(open_) >= max_open:
            continue
        open_.append((xd, RISK * eq * r))
    for o in sorted(open_):
        eq += o[1]
        curve.append((o[0], eq))
    return pd.Series([c[1] for c in curve], index=[c[0] for c in curve]) if curve else pd.Series(dtype=float)


def report(rows, trades, edges, log=print):
    log("Periods by entry date: " + ", ".join(f"{pd.Timestamp(edges[i]).date()}->{pd.Timestamp(edges[i + 1]).date()}" for i in range(3)))
    for r in rows:
        log(f"{r['sig']:12s} stop -{r['R'] * 100:.0f}% target +{r['R'] * r['ratio'] * 100:.0f}% {'ATM' if not r['itm'] else 'ITM'} {r['liq']:6s}: "
            f"trades {r['n']:5d} win {r['win']:3.0f}% avg {r['avg']:+.2f}R (slip1%) {r['avg3']:+.2f}R (slip3%) | per period (slip3%) " +
            " ".join(f"{x:+.2f}R" for x in r["per"]) + f" | {'PASS' if r['pass'] else 'no'}")
    rnd = [r for r in rows if r["sig"] == "random"]
    best = max(r["avg3"] for r in rnd)
    log(f"\nRandom control (slip 3%): avg {np.mean([r['avg3'] for r in rnd]):+.2f}R, best {best:+.2f}R, passes {sum(r['pass'] for r in rnd)}/{len(rnd)}")
    good = [r for r in rows if r["pass"] and r["sig"] != "random" and r["avg3"] > best]
    log("PASS and better than every random variant: " + (", ".join(f"{r['sig']} -{r['R'] * 100:.0f}%/+{r['R'] * r['ratio'] * 100:.0f}% "
        f"{'ATM' if not r['itm'] else 'ITM'} {r['liq']}" for r in good) if good else "none"))
    for sig in SIGS:
        cand = sorted([r for r in rows if r["sig"] == sig], key=lambda r: -r["avg3"])[:1]
        for r in cand:
            c = portfolio(r["trades"])
            if len(c):
                dd = (c / c.cummax() - 1).min() * 100
                yr = c.groupby(c.index.year).last()
                prev = pd.concat([pd.Series([CAPITAL]), yr.iloc[:-1]]).values
                log(f"  portfolio {sig} best variant (risk 1%/trade, max 10 open, slip 3%): Rs1L -> Rs{c.iloc[-1]:,.0f}, max DD {dd:.0f}% | yearly " +
                    " ".join(f"{y}:{(v / p - 1) * 100:+.0f}%" for y, v, p in zip(yr.index, yr.values, prev)))
    lots = [t for t in trades if t["sig"] == "rsi_pullback" and np.isfinite(t["lot"])]
    if lots:
        fit = np.mean([t["lot"] * t["px"] <= CAPITAL and t["lot"] * t["px"] * 0.25 <= 0.05 * CAPITAL for t in lots]) * 100
        log(f"\nLot check (new-format period only, rsi_pullback): {fit:.0f}% of trades fit Rs1L with one lot risking <= 5% at a -25% stop; "
            f"median premium per lot Rs{np.median([t['lot'] * t['px'] for t in lots]):,.0f}")


def main():
    have, S = build_dataset()
    sigs, splits = make_signals(S)
    print(f"signals: " + ", ".join(f"{k} {sum(1 for s in sigs if s[1] == k)}" for k in SIGS), flush=True)
    trades = collect_trades(have, S, sigs)
    print(f"contracts recorded {len(trades)}; with price paths {sum(1 for t in trades if t['path'])}", flush=True)
    idx = S.index
    edges = [idx[0], idx[len(idx) // 3], idx[2 * len(idx) // 3], idx[-1] + pd.Timedelta(days=1)]
    rows = evaluate(trades, splits, edges)
    report(rows, trades, edges)
    print("\nCaveats: daily settlement prices (illiquid strikes have theoretical settlements -> see 'traded' rows), fractional sizing, "
          "split detection by price jumps, 24 variants per signal on one history.")


if __name__ == "__main__":
    main()
