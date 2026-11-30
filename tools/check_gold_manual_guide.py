#!/usr/bin/env python3
"""Hermetic checks for the Gold reference guide; run from the repository root."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gold_view

now = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
bars = [{"time": (now - timedelta(minutes=5 * (24 - i))).strftime("%Y-%m-%d %H:%M"),
         "open": 3000 + i, "high": 3002 + i, "low": 2999 + i,
         "close": 3001 + i, "volume": 1} for i in range(25)]
result = {"ok": True, "bars": bars, "source": "test futures"}
g = gold_view.compute_manual_5m_guide(result, now)
assert g["available"] and g["source"] == "test futures"
assert g["buy"]["sl"] < g["buy"]["entry"] < g["buy"]["tp1"] < g["buy"]["tp2"]
assert g["sell"]["tp2"] < g["sell"]["tp1"] < g["sell"]["entry"] < g["sell"]["sl"]
assert not gold_view.compute_manual_5m_guide({"ok": False}, now)["available"]
assert not gold_view.compute_manual_5m_guide({**result, "bars": bars[:10]}, now)["available"]
assert not gold_view.compute_manual_5m_guide(result, now + timedelta(hours=1))["available"]
flat = [{**b, "open": 3000, "high": 3000, "low": 3000, "close": 3000} for b in bars]
assert not gold_view.compute_manual_5m_guide({**result, "bars": flat}, now)["available"]
# The spot overlay must not affect the guide returned by build().
def fetch(tf):
    return {"bars": bars, "source": "test futures", "meta": {}}
view = gold_view.build(data_dir=None, cache=None, fetcher=fetch, now=now,
                       spot_cache=None, spot_fetcher=lambda timeout: {"price": 4000})
assert view["manual_5m"]["buy"]["entry"] == bars[-1]["close"]
assert view["spot_proxy"]["price"] == 4000
print("Gold manual guide checks passed")
