"""SYNTHETIC test: the 6-month momentum signal traded with long options instead of shares (Rs1,00,000, Indian stocks).
Each month (every 21 trading days): signal on day i, trade on day i+1 close. Buy ATM CALLS on the top-N momentum stocks and/or ATM PUTS on the bottom-N,
~45 calendar days to expiry, sell them one period later (about 15 days left). NO real option prices exist in our data, so prices are Black-Scholes
with the stock's 60-day realised volatility times a premium factor (real implied vol is usually above realised), plus a wide-spread slippage and
real Indian option charges. Lot sizes are IGNORED (fractional lots), which flatters the result: real stock-option lots are far bigger than Rs1 lakh
for most stocks. Indicative only, NOT proof. Our code only. Run via the momentum-options-test workflow."""
import math
import sys
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.marketlab_momentum_test import period_stats, thirds  # noqa: E402
from scripts.marketlab_swing_test import universe  # noqa: E402
from scripts.momentum_capital_test import nifty100  # noqa: E402

EVERY, LOOKBACK, SKIP, VOLWIN = 21, 126, 5, 60
DTE, RATE = 45 / 365, 0.07
SLIP_PREM, STT_SELL, TXN, SEBI, GST, BROK = 0.03, 0.001, 0.0003503, 1e-6, 0.18, 20.0


def _cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(spot, strike, years, vol, is_call, rate=RATE):
    if years <= 0 or vol <= 0:
        return max(spot - strike, 0.0) if is_call else max(strike - spot, 0.0)
    d1 = (math.log(spot / strike) + (rate + vol * vol / 2) * years) / (vol * math.sqrt(years))
    d2 = d1 - vol * math.sqrt(years)
    if is_call:
        return spot * _cdf(d1) - strike * math.exp(-rate * years) * _cdf(d2)
    return strike * math.exp(-rate * years) * _cdf(-d2) - spot * _cdf(-d1)


def opt_cost(premium_value, side):
    """Charges on one option order of this premium value (STT only on sell; brokerage Rs20 flat; slippage as % of premium)."""
    txn, sebi = TXN * premium_value, SEBI * premium_value
    stt = STT_SELL * premium_value if side == "SELL" else 0.0
    return stt + txn + sebi + BROK + GST * (BROK + txn + sebi) + SLIP_PREM * premium_value


def simulate(C, capital, top, mode, prem_pct, volx, first=300):
    """mode: 'calls' (top-N), 'puts' (bottom-N) or 'both'. prem_pct: share of account spent on premium per position."""
    dates, px = list(C.index), C.values.astype(float)
    score = (C.shift(SKIP) / C.shift(LOOKBACK) - 1).values
    vol = (C.pct_change().rolling(VOLWIN).std() * math.sqrt(252) * volx).values
    cash, book, eq, costs, n_opt = float(capital), [], [], 0.0, 0     # book: [col, is_call, strike, qty, entry_i]
    last = px[0].copy()

    def value(pos, i):
        j, is_call, k, q, e = pos
        s = px[i][j] if np.isfinite(px[i][j]) else last[j]
        v = vol[i][j] if np.isfinite(vol[i][j]) else vol[e][j]
        return q * bs_price(s, k, max(DTE - (i - e) * 365 / 252 / 365, 0), v, is_call)

    for i in range(first, len(dates)):
        last = np.where(np.isfinite(px[i]), px[i], last)
        if (i - first) % EVERY == 0 and i + 1 < len(dates):
            t = i + 1
            for pos in book:                                       # close everything at t
                v = value(pos, t)
                cash += v - (opt_cost(v, "SELL") if v > 0 else 0.0)
                costs += opt_cost(v, "SELL") if v > 0 else 0.0
            book = []
            sc = np.nan_to_num(score[i], nan=np.nan)
            ok = [j for j in range(px.shape[1]) if np.isfinite(sc[j]) and np.isfinite(px[t][j]) and np.isfinite(vol[i][j]) and vol[i][j] > 0]
            ok.sort(key=lambda j: -sc[j])
            picks = []
            if mode in ("calls", "both"):
                picks += [(j, True) for j in ok[:top]]
            if mode in ("puts", "both"):
                picks += [(j, False) for j in ok[-top:]]
            equity = cash
            for j, is_call in picks:
                spend = equity * prem_pct
                price = bs_price(px[t][j], px[t][j], DTE, vol[i][j], is_call)
                if price <= 0 or spend > cash:
                    continue
                unit = price * (1 + SLIP_PREM)
                q = spend / unit
                c = opt_cost(q * price, "BUY") - SLIP_PREM * q * price      # slippage already paid via the unit cost
                if q * unit + c > cash:
                    continue
                cash -= q * unit + c
                costs += c + SLIP_PREM * q * price
                book.append([j, is_call, px[t][j], q, t])
                n_opt += 1
        eq.append(cash + sum(value(p, i) for p in book if i >= p[4]))
    years = max((dates[-1] - dates[first]).days / 365.25, 1e-9)
    return {"curve": pd.Series(eq, index=pd.to_datetime(dates[first:])), "cost_pct_yr": costs / capital / years * 100, "n_opt": n_opt}


def run_grid(C, ew, nf, capital=100_000, tops=(5, 10), modes=("calls", "puts", "both"), prems=(0.03, 0.06), volxs=(1.0, 1.2)):
    edges, rows = thirds(ew.index), []
    for top in tops:
        for mode in modes:
            for pp in prems:
                for vx in volxs:
                    r = simulate(C, capital, top, mode, pp, vx)
                    row = {"top": top, "mode": mode, "prem": pp, "volx": vx, "cost": r["cost_pct_yr"], "n": r["n_opt"], "pass": True}
                    for p in range(3):
                        s, n = period_stats(r["curve"], edges[p], edges[p + 1]), period_stats(nf, edges[p], edges[p + 1])
                        row[f"P{p + 1}"] = (s["ret"], s["dd"])
                        row["pass"] = bool(row["pass"] and s["ret"] > 0 and s["ret"] > n["ret"])
                    rows.append(row)
    return rows, edges


def report(rows, edges, nf, log=print):
    log("Nifty 50 (price only): " + " | ".join(f"P{p + 1} {period_stats(nf, edges[p], edges[p + 1])['ret']:+.0f}%" for p in range(3)))
    log("Periods: " + ", ".join(f"{pd.Timestamp(edges[i]).date()}->{pd.Timestamp(edges[i + 1]).date()}" for i in range(3)))
    for r in rows:
        cells = " | ".join(f"P{p + 1} {r[f'P{p + 1}'][0]:+8.1f}% (DD {r[f'P{p + 1}'][1]:6.1f})" for p in range(3))
        log(f"top {r['top']:2d} {r['mode']:5s} prem {r['prem'] * 100:.0f}%/pos vol x{r['volx']}: {cells} | costs {r['cost']:5.1f}%/yr | {'PASS' if r['pass'] else 'no'}")
    log(f"\nPassing {sum(r['pass'] for r in rows)} of {len(rows)}. SYNTHETIC prices (Black-Scholes on realised vol), lot sizes ignored, survivorship in the universe, "
        f"{len(rows)} variants on one dataset. Indicative only.")


def main():
    from loguru import logger
    logger.remove()
    from paper_trader.data.fetcher import DataFetcher
    fx = DataFetcher()
    start = (datetime.now() - timedelta(days=365 * 10 + 30)).strftime("%Y-%m-%d")
    syms, name = universe()
    n100 = set(nifty100())
    syms = [s for s in syms if s.replace(".NS", "") in n100 or s in n100] or syms
    DATA, t0 = {}, time.time()
    for s in syms:
        df = fx.fetch(s, start_date=start, india=True)
        if df is not None and len(df) >= 500:
            DATA[s] = df
    nifty = fx.fetch("^NSEI", start_date=start)
    print(f"universe: Nifty 100 subset of {name}; usable stocks {len(DATA)} ({time.time() - t0:.0f}s)", flush=True)
    C = pd.DataFrame({s: pd.Series(d.close.values, index=[x.date() for x in d.index]) for s, d in DATA.items()}).sort_index()
    nf = pd.Series(nifty.close.values, index=pd.to_datetime([x.date() for x in nifty.index]))
    nf = nf[nf.index >= pd.Timestamp(C.index[300])]
    nf = nf / nf.iloc[0]
    rows, edges = run_grid(C, nf, nf)
    report(rows, edges, nf)


if __name__ == "__main__":
    main()
