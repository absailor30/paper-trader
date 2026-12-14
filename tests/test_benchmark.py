import json
import subprocess
import sys
from pathlib import Path

import pandas as pd

from paper_trader import benchmark as bm
from paper_trader.config import settings
from paper_trader.execution.paper_trader import PaperTrader
from paper_trader.history import history_view


def _fetch_factory(prices):
    """prices: {sym: list of (date, close)} -> fetch(sym, start)."""
    def fetch(sym, start):
        rows = prices[sym]
        idx = pd.to_datetime([d for d, _ in rows])
        return pd.DataFrame({"close": [c for _, c in rows]}, index=idx)
    return fetch


def test_history_view_exposes_first_order_and_all_closed():
    t = PaperTrader(1000.0, settings.commission_rate, settings.slippage_rate)
    t.place_order("b1", "AAA", "BUY", 5.0, 100.0, "S")
    t.place_order("s1", "AAA", "SELL", 5.0, 120.0, "S")
    v = history_view(t)
    assert v["first_order"] and len(v["all_closed"]) == 1 and v["all_closed"][0]["pnl_pct"] > 0


def test_compare_account_vs_market_and_trade_edge():
    days = [("2026-10-26", 100.0), ("2026-10-27", 100.0), ("2026-11-10", 110.0), ("2026-12-11", 114.0)]
    fetch = _fetch_factory({"^NSEI": days})
    status = {"first_order": "2026-10-27", "total_return_pct": 6.0,
              "all_closed": [{"symbol": "ICICI", "entry_date": "2026-10-27", "exit_date": "2026-11-10", "pnl_pct": 12.0}]}
    vs = bm.compare("INDIA", status, fetch)
    assert abs(vs["bench_pct"] - 14.0) < 1e-9 and abs(vs["diff_pts"] - (-8.0)) < 1e-9
    t = vs["trades"][0]
    assert abs(t["market_pct"] - 10.0) < 1e-9 and abs(t["edge_pts"] - 2.0) < 1e-9     # the trade made 12%, the market 10%: the pick added 2
    assert vs["beat_market_share"] == 100


def test_commodities_use_equal_weight_of_its_funds_and_failures_are_none():
    prices = {s: [("2026-10-10", 10.0), ("2026-10-15", 10.0), ("2026-12-11", 9.0)] for s in settings.commodities}
    vs = bm.compare("COMMODITIES", {"first_order": "2026-10-15", "total_return_pct": -5.0, "all_closed": []}, _fetch_factory(prices))
    assert abs(vs["bench_pct"] + 10.0) < 1e-9
    def broken(sym, start):
        raise RuntimeError("down")
    out = bm.all_compare({"US": {"first_order": "2026-10-01", "total_return_pct": 1.0}}, fetch=broken)
    assert out["US"] is None and out["INDIA"] is None


def test_dashboard_renders_vs_market_standalone(tmp_path):
    acct = {"total_value": 106.0, "total_return_pct": 6.0, "capital": 6.0, "positions_value": 100.0, "num_trades": 1, "win_rate": 100.0,
            "positions": [], "realized_pnl": 12.0, "num_closed": 1, "closed_trades": [], "recent_orders": []}
    vs = {"label": "Nifty 50", "symbols": ["^NSEI"], "start": "2026-10-27", "bench_pct": 14.0, "account_pct": 6.0, "diff_pts": -8.0,
          "trades": [{"symbol": "ICICI", "entry_date": "2026-10-27", "exit_date": "2026-11-10", "pnl_pct": 12.0, "market_pct": 10.0,
                      "edge_pts": 2.0, "strategy": "M"}], "avg_edge_pts": 2.0, "beat_market_share": 100.0, "asof": "2026-12-11"}
    status = {"INDIA": acct, "VS_MARKET": {"INDIA": vs, "US": None}}
    script = Path(__file__).resolve().parents[1] / "scripts" / "render_status_page.py"
    r = subprocess.run([sys.executable, str(script)], input=json.dumps(status).encode(), cwd=tmp_path,
                       env={"PATH": "/usr/bin:/bin", "PYTHONPATH": ""}, capture_output=True)
    assert r.returncode == 0, r.stderr.decode()[-500:]
    html = (tmp_path / "public" / "index.html").read_text()
    assert "vs Nifty 50 since 2026-10-27" in html and "behind by 8.0 pts" in html and "edge +2.0 pts" in html
