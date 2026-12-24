from datetime import datetime, timedelta

from gold_bot import fast_m1
from gold_bot.rule_eval import Market


def _bars(closes, spread=0.2):
    """Flat M1 bars around 4000 with a fixed 0.6 range, then the given tail."""
    out, t = [], datetime(2026, 8, 24, 9, 0)
    for k, c in enumerate(closes):
        o = out[-1]["close"] if out else 4000.0
        out.append({"time": t + timedelta(minutes=k), "open": o,
                    "high": max(o, c) + 0.3, "low": min(o, c) - 0.3,
                    "close": c, "volume": 100.0, "spread": spread})
    return out


def test_sweep_and_reclaim_gives_a_long_with_valid_geometry():
    base = [4000.0 + (k % 5 - 2) * 0.4 for k in range(60)]   # chop, 30-bar low ~3999.2
    bars = _bars(base)
    lo = min(b["low"] for b in bars[-30:])
    # bar that opens just under the low, wicks below it and closes back above it
    o = lo - 0.2
    bars.append({"time": bars[-1]["time"] + timedelta(minutes=1), "open": o,
                 "high": lo + 0.55, "low": lo - 0.5, "close": lo + 0.5,
                 "volume": 100.0, "spread": 0.2})
    m = Market(bars)
    found = fast_m1.find(m)
    longs = [s for s in found["E1"] if s.long and s.i == len(bars) - 1]
    assert longs, found
    s = longs[0]
    entry = bars[s.i]["close"]
    assert s.stop < entry < s.target
    assert abs(s.target - entry) > abs(entry - s.stop)


def test_quiet_market_gives_no_events():
    bars = _bars([4000.0 + (k % 2) * 0.1 for k in range(200)])
    found = fast_m1.find(Market(bars))
    assert found["E1"] == [] and found["E2"] == []
