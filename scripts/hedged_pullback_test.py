"""Market-neutral version of the US pullback rules: the same long trades as scripts/rsi2_portfolio_test.py, plus a SHORT in SPY equal to the
money invested in stocks each day (adjusted daily). The market's move cancels; what is left is what the PICKS add. Hedge costs: 0.02% of every
change in the hedge, plus 0.5%/yr on the short (borrow/margin). Reports per-period returns, drawdown, correlation with SPY, and the share of
profitable days and months, unhedged vs hedged. Our code only; run via the hedged-pullback-test workflow."""
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from scripts.marketlab_momentum_test import period_stats, thirds  # noqa: E402
from scripts.rsi2_portfolio_test import RULES, frames, simulate  # noqa: E402

ADJ_COST, BORROW = 0.0002, 0.005


def hedge(curve: pd.Series, invested: pd.Series, spy: pd.Series) -> pd.Series:
    r = spy.reindex(curve.index).ffill().pct_change().fillna(0.0)
    inv_prev = invested.shift(1).fillna(0.0)
    pnl = -inv_prev * r - (invested.diff().abs().fillna(invested.iloc[0])) * ADJ_COST - inv_prev * BORROW / 252
    return curve + pnl.cumsum()


def describe(c: pd.Series, spy: pd.Series, edges):
    r = c.pct_change().dropna()
    rs = spy.reindex(c.index).ffill().pct_change().dropna()
    per = [period_stats(c, edges[p], edges[p + 1])["ret"] for p in range(3)]
    monthly = c.resample("ME").last().pct_change().dropna()
    yrs = (c.index[-1] - c.index[0]).days / 365.25
    return {"per": per, "cagr": ((c.iloc[-1] / c.iloc[0]) ** (1 / yrs) - 1) * 100, "dd": float((c / c.cummax() - 1).min() * 100),
            "corr": float(r.corr(rs.reindex(r.index))), "pos_days": float((r[r != 0] > 0).mean() * 100), "pos_months": float((monthly > 0).mean() * 100),
            "worst_month": float(monthly.min() * 100)}


def main():
    from loguru import logger
    logger.remove()
    from paper_trader.config import settings
    from paper_trader.data.fetcher import DataFetcher
    fx = DataFetcher()
    start = (datetime.now() - timedelta(days=365 * 12)).strftime("%Y-%m-%d")
    data = {}
    for s in settings.us_stocks:
        try:
            d = fx.fetch(s, start_date=start)
            if d is not None and len(d) > 400:
                data[s] = d[["open", "high", "low", "close"]].astype(float)
        except Exception:
            pass
    f = frames(data)
    spy = fx.fetch("SPY", start_date=start)["close"].astype(float)
    spy.index = pd.to_datetime([pd.Timestamp(x).date() for x in spy.index])
    f = {k: v.set_axis(pd.to_datetime([pd.Timestamp(x).date() for x in v.index])) for k, v in f.items()}
    print(f"US {len(data)} stocks")
    for cap, slots in ((1_000, 10),):
        for rule in RULES:
            r = simulate(f, rule, cap, slots, market="US", fractional=True)
            c, h = r["curve"], hedge(r["curve"], r["invested"], spy)
            edges = thirds(c.index)
            spy_c = spy.reindex(c.index).ffill()
            sb = describe(spy_c / spy_c.iloc[0] * cap, spy, edges)
            a, b = describe(c, spy, edges), describe(h, spy, edges)
            if rule == RULES[0]:
                print("SPY buy&hold: periods " + " ".join(f"{x:+.0f}%" for x in sb["per"]) + f" | CAGR {sb['cagr']:+.1f}% DD {sb['dd']:.0f}% "
                      f"profitable months {sb['pos_months']:.0f}% worst month {sb['worst_month']:+.1f}%")
            for name, x in (("unhedged", a), ("HEDGED", b)):
                ok = all(v > 0 for v in x["per"]) and x["dd"] > -20
                print(f"{rule:10s} ${cap:,} {name:8s}: periods " + " ".join(f"{v:+6.1f}%" for v in x["per"]) + f" | CAGR {x['cagr']:+5.1f}% "
                      f"DD {x['dd']:6.1f}% | corr with SPY {x['corr']:+.2f} | profitable days {x['pos_days']:3.0f}% months {x['pos_months']:3.0f}% "
                      f"worst month {x['worst_month']:+5.1f}% | {'PASS' if ok else 'no'}")
    print("\nCaveats: survivorship (today's 24 names), next-open fills, no dividends on longs or short, hedge adjusted at the close.")


if __name__ == "__main__":
    main()
