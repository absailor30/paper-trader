import numpy as np
import pandas as pd

from paper_trader import watch as w


def _df(n=300, drift=0.001, seed=0):
    rng = np.random.default_rng(seed)
    c = 100 * np.cumprod(1 + rng.normal(drift, 0.01, n))
    idx = pd.bdate_range("2025-01-01", periods=n)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c}, index=idx)


def test_conditions_are_plain_language_and_complete():
    t = w.conditions(_df())
    assert set(t) == {"trend", "rsi14", "volatility", "last_5_days", "vs_52w_high"}
    assert t["trend"] in ("above 200-day average", "below 200-day average")


def test_signals_carry_tags_into_the_log():
    row = w.base_row("AAA", _df(), False)
    row["signal"] = "BREAKOUT"
    watch = {"markets": {"US": {"rows": [row]}}}
    log = w.log_signals(watch, None)
    assert log["entries"][0]["tags"]["trend"]


def test_postmortem_needs_100_samples_then_flags_a_losing_condition():
    entries, rows = [], []
    rng = np.random.default_rng(1)
    for i in range(300):
        bad = i % 2 == 0
        sym = f"S{i}"
        entries.append({"market": "US", "symbol": sym, "date": "2026-01-01", "price": 100.0, "signal": "BREAKOUT",
                        "tags": {"trend": "below 200-day average" if bad else "above 200-day average"}})
        rows.append({"symbol": sym, "price": 100.0 * (1 + (rng.normal(-0.05, 0.02) if bad else rng.normal(0.03, 0.02)))})
    watch = {"markets": {"US": {"rows": rows}}}
    pm = w.postmortem({"entries": entries}, watch)
    v = {r["condition"]: r["verdict"] for r in pm["US"]["rows"]}
    assert v["below 200-day average"] == "LOSING condition" and v["above 200-day average"] == "winning condition"
    small = w.postmortem({"entries": entries[:40]}, watch)
    assert all(r["verdict"].startswith("collecting") for r in small["US"]["rows"])


def test_dashboard_renders_learning_section_standalone(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path
    watch = {"generated": "2026-12-14 10:00 UTC", "markets": {"US": {"rows": [], "as_of": "2026-12-12"}},
             "scoreboard": {"US": {"signals": 3, "avg_ret": 1.0, "pct_positive": 66.0, "avg_days": 5.0}},
             "postmortem": {"US": {"signals": 3, "avg_ret": 1.0, "rows": [{"dimension": "trend", "condition": "above 200-day average", "n": 3,
                                                                         "avg_ret": 1.0, "pct_up": 66.0, "vs_rest": None, "verdict": "collecting (3/100)"}]}}}
    script = Path(__file__).resolve().parents[1] / "scripts" / "render_status_page.py"
    r = subprocess.run([sys.executable, str(script)], input=json.dumps({"WATCH": watch}).encode(), cwd=tmp_path,
                       env={"PATH": "/usr/bin:/bin", "PYTHONPATH": ""}, capture_output=True)
    assert r.returncode == 0, r.stderr.decode()[-500:]
    html = (tmp_path / "public" / "index.html").read_text()
    assert "what the signals are teaching" in html and "collecting (3/100)" in html
