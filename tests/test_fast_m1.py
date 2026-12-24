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


def test_peek_hold_geometry_and_hold():
    """A short mirrors the level: its stop is above the close, its target below."""
    bars = _bars([4000.0 + (k % 7 - 3) * 1.5 for k in range(200)])
    m = Market(bars)
    found = fast_m1.peek_hold(m, hold=12, barrier=4)
    assert found and any(s.long for s in found) and any(not s.long for s in found)
    for s in found:
        close, a = m.bars[s.i]["close"], m.atr[s.i]
        assert s.hold == 12
        if s.long:
            assert s.stop < close < s.target
            assert abs((close - s.stop) - 4 * a) < 1e-9
            assert abs((s.target - close) - 4 * a) < 1e-9
        else:
            assert s.target < close < s.stop
            assert abs((s.stop - close) - 4 * a) < 1e-9
            assert abs((close - s.target) - 4 * a) < 1e-9


def test_peek_hold_at_the_original_horizon_is_rule_eval_peek():
    """The h=12, b=1 cell must be the published control, signal for signal."""
    from gold_bot.rule_eval import peek

    bars = _bars([4000.0 + (k % 7 - 3) * 1.5 for k in range(300)])
    m = Market(bars)
    assert fast_m1.peek_hold(m, hold=12, barrier=1) == peek(m)


def test_peek_hold_accuracy_is_measured_over_the_hold():
    """The control must know the direction `hold` bars ahead, not 12."""
    bars = _bars([4000.0 + k * 0.5 for k in range(400)])   # always rising
    m = Market(bars)
    for hold in (12, 60):
        sure = fast_m1.peek_hold(m, hold=hold, barrier=1, accuracy=1.0)
        blind = fast_m1.peek_hold(m, hold=hold, barrier=1, accuracy=0.0)
        assert sure and len(sure) == len(blind)
        assert all(s.long for s in sure)          # it always rises, and it knows
        assert all(not s.long for s in blind)     # and it always gets it wrong
        assert all(s.hold == hold for s in sure)


def test_control_grid_covers_every_pre_registered_cell():
    bars = _bars([4000.0 + (k % 5 - 2) * 0.4 for k in range(300)])
    grid = fast_m1.control_grid(Market(bars))
    assert sorted(grid) == sorted(f"peekH {h}/{bar}"
                                  for h in fast_m1.CONTROL_HOLDS
                                  for bar in fast_m1.CONTROL_BARRIERS)
    assert len(grid) == 8
