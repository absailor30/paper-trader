import json
import subprocess
import sys
from pathlib import Path

from paper_trader import carry

DAY = 86_400_000


class FakeData:
    def __init__(self, spot, mark, rates, t0=1_790_000_000_000):
        self._spot, self._mark, self.t0 = spot, mark, t0
        self.rates = rates                                   # list of per-event rates, oldest first, 3 per day

    def spot(self, coin):
        return self._spot[coin]

    def mark(self, coin):
        return self._mark[coin]

    def funding(self, coin, limit=100):
        n = len(self.rates)
        return [{"time": self.t0 + i * DAY // 3, "rate": r} for i, r in enumerate(self.rates)][::-1][:limit]


def test_opens_when_funding_pays_and_stays_neutral_to_price():
    d = FakeData({"BTC": 50_000.0, "ETH": 2_000.0}, {"BTC": 50_010.0, "ETH": 2_001.0}, [0.0001] * 21)   # 0.03%/day > 0.01%/day needed
    out = carry.run_cycle(carry.new_state(1000.0), d)
    st = out["state"]
    assert set(st["legs"]) == {"BTC", "ETH"}
    eq0 = carry.equity(st, d._spot, d._mark)
    assert 995 < eq0 < 1000                                  # only fees lost so far
    crash_spot, crash_mark = {"BTC": 25_000.0, "ETH": 1_000.0}, {"BTC": 25_005.0, "ETH": 1_000.5}
    eq1 = carry.equity(st, crash_spot, crash_mark)
    assert abs(eq1 - eq0) < 5                                # a 50% crash barely moves a hedged book


def test_funding_is_credited_once_and_only_after_opening():
    d = FakeData({"BTC": 50_000.0, "ETH": 2_000.0}, {"BTC": 50_000.0, "ETH": 2_000.0}, [0.0001] * 21)
    st = carry.run_cycle(carry.new_state(1000.0), d)["state"]
    assert st["funding_total"] == 0                          # events before the open are not ours
    d.rates = d.rates + [0.0002] * 3                         # one more day of funding
    st = carry.run_cycle(st, d)["state"]
    expected = sum(0.0002 * lg["qty"] * d._mark[c] for c, lg in st["legs"].items()) * 3
    assert abs(st["funding_total"] - expected) < 1e-6
    st = carry.run_cycle(st, d)["state"]                     # same history again -> no double count
    assert abs(st["funding_total"] - expected) < 1e-6


def test_closes_when_funding_turns_negative_and_records_trade():
    d = FakeData({"BTC": 50_000.0, "ETH": 2_000.0}, {"BTC": 50_000.0, "ETH": 2_000.0}, [0.0001] * 21)
    st = carry.run_cycle(carry.new_state(1000.0), d)["state"]
    d.rates = d.rates + [-0.0003] * 21
    msgs = []
    st = carry.run_cycle(st, d, notify=msgs.append)["state"]
    assert not st["legs"] and len(st["closed"]) == 2 and msgs and "CLOSE" in msgs[0]


def test_status_shape_and_dashboard_render(tmp_path):
    d = FakeData({"BTC": 50_000.0, "ETH": 2_000.0}, {"BTC": 50_000.0, "ETH": 2_000.0}, [0.0001] * 21)
    st = carry.run_cycle(carry.new_state(1000.0), d)["state"]
    view = carry.status(st)
    for k in ("total_value", "total_return_pct", "capital", "positions_value", "positions", "win_rate", "closed_trades", "recent_orders",
              "executed", "first_order", "all_closed"):
        assert k in view
    script = Path(__file__).resolve().parents[1] / "scripts" / "render_status_page.py"
    r = subprocess.run([sys.executable, str(script)], input=json.dumps({"CARRY": view}, default=str).encode(), cwd=tmp_path,
                       env={"PATH": "/usr/bin:/bin", "PYTHONPATH": ""}, capture_output=True)
    assert r.returncode == 0, r.stderr.decode()[-500:]
    html = (tmp_path / "public" / "index.html").read_text()
    assert "Crypto carry — market-neutral" in html and "funding collected" in html and "BTC spot + short perp" in html
