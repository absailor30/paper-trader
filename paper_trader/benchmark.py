"""'Vs market' view for the status page: each paper account against simply holding its market over the same dates, and every closed trade split
into what the MARKET did while it was held and what the PICK added (edge = trade % - market %). Read-only; a data hiccup returns None, never raises."""
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional

import pandas as pd
from loguru import logger

from paper_trader.config import settings

BENCH = {
    "US": (["SPY"], "S&P 500 (SPY)"),
    "INDIA": (["^NSEI"], "Nifty 50"),
    "CRYPTO": (["BTC-USD"], "Bitcoin"),
    "COMMODITIES": (None, "its commodity funds, equal weight"),
    "CARRY": (["BTC-USD"], "Bitcoin (for contrast: carry is market-neutral)"),
}


def _series(syms: List[str], start: str, fetch: Callable) -> Optional[pd.Series]:
    """Equal-weight normalised close series of `syms` from `start` (daily, dates only)."""
    parts = []
    for s in syms:
        try:
            df = fetch(s, start)
            if df is not None and len(df):
                c = df["close"].astype(float)
                c.index = pd.to_datetime([pd.Timestamp(x).date() for x in c.index])
                parts.append(c / c.iloc[0])
        except Exception as e:  # one bad symbol must not sink the view
            logger.warning(f"benchmark fetch {s} failed: {type(e).__name__}")
    if not parts:
        return None
    return pd.concat(parts, axis=1).ffill().mean(axis=1)


def _ret(s: pd.Series, a: str, b: Optional[str] = None) -> Optional[float]:
    """% change of s from the last close ON/BEFORE date a to the last close on/before b (or the latest)."""
    a_ts = pd.Timestamp(a)
    before = s[s.index <= a_ts]
    x0 = before.iloc[-1] if len(before) else s.iloc[0]
    tail = s if b is None else s[s.index <= pd.Timestamp(b)]
    if not len(tail):
        return None
    return (tail.iloc[-1] / x0 - 1) * 100


def compare(key: str, status: dict, fetch: Callable) -> Optional[dict]:
    start = status.get("first_order")
    if not start or key not in BENCH:
        return None
    syms, label = BENCH[key]
    syms = syms or list(settings.commodities)
    from_date = (pd.Timestamp(start) - timedelta(days=10)).strftime("%Y-%m-%d")
    s = _series(syms, from_date, fetch)
    if s is None or not len(s):
        return None
    bench = _ret(s, start)
    acct = status.get("total_return_pct")
    trades = []
    for t in status.get("all_closed", []):
        m = _ret(s, t["entry_date"], t["exit_date"])
        if m is None:
            continue
        trades.append({"symbol": t["symbol"], "entry_date": t["entry_date"], "exit_date": t["exit_date"], "pnl_pct": t["pnl_pct"],
                       "market_pct": m, "edge_pts": t["pnl_pct"] - m, "strategy": t.get("strategy", "")})
    edges = [t["edge_pts"] for t in trades]
    return {"label": label, "symbols": syms, "start": start, "bench_pct": bench, "account_pct": acct,
            "diff_pts": (acct - bench) if acct is not None and bench is not None else None,
            "trades": trades, "avg_edge_pts": sum(edges) / len(edges) if edges else None,
            "beat_market_share": 100 * sum(e > 0 for e in edges) / len(edges) if edges else None,
            "asof": str(s.index[-1].date())}


def all_compare(result: Dict[str, dict], fetch: Optional[Callable] = None) -> Dict[str, Optional[dict]]:
    if fetch is None:
        from paper_trader.data.fetcher import DataFetcher
        fx = DataFetcher()
        fetch = lambda sym, start: fx.fetch(sym, start_date=start)  # noqa: E731
    out = {}
    for key in BENCH:
        try:
            out[key] = compare(key, result.get(key) or {}, fetch)
        except Exception as e:
            logger.warning(f"benchmark {key} failed: {type(e).__name__}")
            out[key] = None
    return out
