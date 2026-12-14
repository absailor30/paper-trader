"""
Crypto FUNDING CARRY paper account (market-neutral). Tested in scripts/funding_carry_test.py (2020-2026: BTC/ETH +6-7%/yr on capital,
max drawdown about -1%, ~92% of months profitable; the edge shrinks in quiet markets).

Per coin (BTC, ETH): BUY spot and SHORT the same amount of the USDT perpetual on OKX. Price moves cancel; the short collects the funding
rate whenever it is positive (and pays when negative). Prices and real funding come from OKX public data (reachable from GitHub runners;
Binance futures is geo-blocked there).
  ON  when the trailing 7-day average funding per day repays a round trip of fees within ~30 days (same rule as the backtest),
  OFF (close both legs) when it no longer does.
Capital = 2 x notional (spot paid in full + 1x margin for the short). Each coin gets equity/4 notional. Taker fees: spot 0.1%, perp 0.05%.
Paper only: no keys, no real orders.
"""
import json
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from loguru import logger

from paper_trader.config import settings

STATE_KEY = "carry_portfolio"
COINS = ("BTC", "ETH")
FEE_SPOT, FEE_PERP = 0.001, 0.0005
NEED_PER_DAY = 2 * (FEE_SPOT + FEE_PERP) / 30        # funding per day that repays a round trip within ~30 days
OKX = "https://www.okx.com/api/v5"


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    data = json.loads(urllib.request.urlopen(req, timeout=20).read())
    if str(data.get("code")) != "0":
        raise RuntimeError(f"OKX error {data.get('code')}: {data.get('msg')}")
    return data["data"]


class OkxData:
    """Live public data for one coin: spot last price, perp mark price, funding history (newest first)."""

    def spot(self, coin: str) -> float:
        return float(_get(f"{OKX}/market/ticker?instId={coin}-USDT")[0]["last"])

    def mark(self, coin: str) -> float:
        return float(_get(f"{OKX}/public/mark-price?instType=SWAP&instId={coin}-USDT-SWAP")[0]["markPx"])

    def funding(self, coin: str, limit: int = 100) -> List[dict]:
        rows = _get(f"{OKX}/public/funding-rate-history?instId={coin}-USDT-SWAP&limit={limit}")
        return [{"time": int(r["fundingTime"]), "rate": float(r.get("realizedRate") or r["fundingRate"])} for r in rows]


def new_state(capital: float) -> dict:
    return {"capital0": capital, "cash": capital, "legs": {}, "closed": [], "orders": [], "funding_total": 0.0, "fees_total": 0.0,
            "last_run": None, "started": datetime.now(timezone.utc).strftime("%Y-%m-%d")}


def avg_funding_per_day(hist: List[dict], days: int = 7) -> Optional[float]:
    """Average funding per day over the last `days` days of events (OKX funds every 8h -> ~3 events a day)."""
    if not hist:
        return None
    newest = max(h["time"] for h in hist)
    win = [h["rate"] for h in hist if h["time"] > newest - days * 86_400_000]
    if not win:
        return None
    span_days = max(days, 1)
    return sum(win) / span_days


def equity(state: dict, spot: Dict[str, float], mark: Dict[str, float]) -> float:
    eq = state["cash"]
    for c, lg in state["legs"].items():
        eq += lg["qty"] * spot[c] + lg["qty"] * (lg["perp_entry"] - mark[c])
    return eq


def _order(state, coin, side, qty, spot_px, perp_px, fee, reason):
    state["orders"].append({"timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M"), "symbol": f"{coin} carry", "side": side,
                            "quantity": qty, "price": spot_px, "perp_price": perp_px, "status": "FILLED", "commission": fee,
                            "strategy": "Funding_Carry", "reason": reason})
    state["orders"] = state["orders"][-300:]


def open_leg(state, coin, notional, spot_px, perp_px, reason):
    qty = notional / spot_px
    fee = qty * spot_px * FEE_SPOT + qty * perp_px * FEE_PERP
    state["cash"] -= qty * spot_px + fee                       # buy spot; the short's margin stays in cash as collateral
    state["fees_total"] += fee
    state["legs"][coin] = {"qty": qty, "spot_entry": spot_px, "perp_entry": perp_px, "opened": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                           "funding": 0.0, "fees": fee, "last_funding_time": None}
    _order(state, coin, "BUY", qty, spot_px, perp_px, fee, reason)


def close_leg(state, coin, spot_px, perp_px, reason):
    lg = state["legs"].pop(coin)
    fee = lg["qty"] * spot_px * FEE_SPOT + lg["qty"] * perp_px * FEE_PERP
    spot_pnl = lg["qty"] * (spot_px - lg["spot_entry"])
    perp_pnl = lg["qty"] * (lg["perp_entry"] - perp_px)
    state["cash"] += lg["qty"] * spot_px + perp_pnl - fee
    state["fees_total"] += fee
    invested = lg["qty"] * lg["spot_entry"]
    pnl = spot_pnl + perp_pnl + lg["funding"] - lg["fees"] - fee
    state["closed"].append({"symbol": f"{coin} carry", "entry_time": lg["opened"], "exit_time": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                            "entry_price": lg["spot_entry"], "exit_price": spot_px, "quantity": lg["qty"], "pnl": pnl,
                            "pnl_pct": pnl / invested * 100 if invested else 0.0, "strategy": "Funding_Carry", "reasoning": reason,
                            "funding": lg["funding"], "fees": lg["fees"] + fee})
    _order(state, coin, "SELL", lg["qty"], spot_px, perp_px, fee, reason)


def accrue_funding(state, coin, hist: List[dict], mark_px: float) -> float:
    """Credit every funding event since the leg's last accrual (short receives +rate x notional)."""
    lg = state["legs"].get(coin)
    if not lg:
        return 0.0
    last = lg["last_funding_time"] or 0
    new = sorted((h for h in hist if h["time"] > last), key=lambda h: h["time"])
    got = 0.0
    for h in new:
        amt = h["rate"] * lg["qty"] * mark_px
        got += amt
        lg["last_funding_time"] = h["time"]
    lg["funding"] += got
    state["cash"] += got
    state["funding_total"] += got
    return got


def run_cycle(state: Optional[dict] = None, data=None, notify: Optional[Callable[[str], None]] = None) -> dict:
    data = data or OkxData()
    state = state or new_state(settings.carry_capital)
    spot, mark, avg, events, hists = {}, {}, {}, [], {}
    for c in COINS:
        spot[c], mark[c] = data.spot(c), data.mark(c)
        hist = hists[c] = data.funding(c)
        avg[c] = avg_funding_per_day(hist)
        got = accrue_funding(state, c, hist, mark[c])
        if got:
            events.append(f"{c}: funding {'+' if got >= 0 else ''}{got:.4f}$")
    eq = equity(state, spot, mark)
    for c in COINS:
        want = avg[c] is not None and avg[c] > NEED_PER_DAY
        have = c in state["legs"]
        a = f"{avg[c] * 100:.4f}%/day" if avg[c] is not None else "n/a"
        if want and not have:
            open_leg(state, c, eq / (2 * len(COINS)), spot[c], mark[c], f"7d avg funding {a} > {NEED_PER_DAY * 100:.4f}%/day")
            state["legs"][c]["last_funding_time"] = max((h["time"] for h in hists[c]), default=0)   # only LATER payments count
            events.append(f"OPEN {c} carry (7d funding {a})")
        elif have and not want:
            close_leg(state, c, spot[c], mark[c], f"7d avg funding {a} <= {NEED_PER_DAY * 100:.4f}%/day")
            events.append(f"CLOSE {c} carry (7d funding {a})")
    state["last_run"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    state["last_prices"] = {"spot": spot, "mark": mark, "avg_funding_day": avg}
    if notify and any(e.startswith(("OPEN", "CLOSE")) for e in events):
        notify("Funding carry (paper): " + "; ".join(events) + f" | equity ${equity(state, spot, mark):,.2f}")
    return {"state": state, "events": events, "equity": equity(state, spot, mark), "avg_funding_day": avg}


def status(state: Optional[dict]) -> Optional[dict]:
    """Dashboard dict in the same shape as the other accounts (one row per coin = spot long + perp short)."""
    if not state:
        return None
    lp = state.get("last_prices") or {}
    spot, mark = lp.get("spot", {}), lp.get("mark", {})
    positions = []
    for c, lg in state["legs"].items():
        s, m = spot.get(c, lg["spot_entry"]), mark.get(c, lg["perp_entry"])
        invested = lg["qty"] * lg["spot_entry"]
        pnl = lg["qty"] * (s - lg["spot_entry"]) + lg["qty"] * (lg["perp_entry"] - m) + lg["funding"] - lg["fees"]
        positions.append({"symbol": f"{c} spot + short perp", "quantity": lg["qty"], "entry_price": lg["spot_entry"], "current_price": s,
                          "invested": invested, "current_value": invested + pnl, "unrealized_pnl": pnl,
                          "unrealized_pnl_pct": pnl / invested * 100 if invested else 0.0, "stop_loss": None, "take_profit": None})
    eq = equity(state, spot, mark) if all(c in spot and c in mark for c in state["legs"]) else state["cash"]
    hist = state["closed"]
    filled = state["orders"]
    return {
        "market": "CARRY", "total_value": eq, "total_return_pct": (eq / state["capital0"] - 1) * 100,
        "capital": state["cash"],
        "positions_value": eq - state["cash"], "positions": positions,
        "num_trades": len(filled), "win_rate": 100 * sum(t["pnl"] > 0 for t in hist) / len(hist) if hist else 0.0,
        "realized_pnl": sum(t["pnl"] for t in hist), "num_closed": len(hist),
        "closed_trades": [{"symbol": t["symbol"], "entry_date": t["entry_time"], "exit_date": t["exit_time"], "entry_price": t["entry_price"],
                           "exit_price": t["exit_price"], "quantity": t["quantity"], "pnl": t["pnl"], "pnl_pct": t["pnl_pct"],
                           "strategy": t["strategy"], "reason": t.get("reasoning", "")} for t in reversed(hist[-15:])],
        "all_closed": [{"symbol": t["symbol"], "entry_date": t["entry_time"], "exit_date": t["exit_time"], "pnl_pct": t["pnl_pct"],
                        "strategy": t["strategy"]} for t in hist],
        "recent_orders": [{"time": o["timestamp"].replace("T", " "), "side": o["side"], "symbol": o["symbol"], "quantity": o["quantity"],
                           "price": o["price"], "status": o["status"], "reason": o.get("reason", "")} for o in reversed(filled[-15:])],
        "executed": [{"time": o["timestamp"].replace("T", " "), "side": o["side"], "symbol": o["symbol"], "quantity": o["quantity"],
                      "price": o["price"], "value": o["quantity"] * o["price"], "commission": o.get("commission", 0.0), "strategy": o["strategy"],
                      "pnl": None, "pnl_pct": None} for o in reversed(filled)],
        "first_order": filled[0]["timestamp"][:10] if filled else (state.get("started") or None),
        "funding_total": state["funding_total"], "fees_total": state["fees_total"],
        "avg_funding_day": lp.get("avg_funding_day", {}), "need_per_day": NEED_PER_DAY, "last_run": state.get("last_run"),
    }
