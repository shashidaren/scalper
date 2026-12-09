"""The manual-trading guide: regime, gates, LVNs, stops/targets."""
from datetime import datetime, timedelta

from gold_bot import engine, guide

# 09:30 ET = 14:30 UTC in December (EST)
RTH_OPEN = datetime(2026, 12, 2, 14, 30)


def _day(start, path, vol=100.0, spread=0.30):
    """78 M5 bars of an RTH day following `path` (list of closes, interpolated)."""
    out = []
    n = 78
    for k in range(n):
        t = k / (n - 1)
        pos = t * (len(path) - 1)
        a, b = path[int(pos)], path[min(len(path) - 1, int(pos) + 1)]
        c = a + (b - a) * (pos - int(pos))
        out.append({"time": start + timedelta(minutes=5 * k), "open": c - 0.2,
                    "high": c + 1.0, "low": c - 1.0, "close": c,
                    "volume": vol, "spread": spread})
    return out


def _three_days(d1, d2, d3):
    bars = _day(RTH_OPEN, d1) + _day(RTH_OPEN + timedelta(days=1), d2) \
        + _day(RTH_OPEN + timedelta(days=2), d3)
    return bars


def test_va_regime_rules():
    assert guide.va_regime({"val": 110, "vah": 120}, {"val": 100, "vah": 110})[0] == "bullish"
    assert guide.va_regime({"val": 90, "vah": 100}, {"val": 100, "vah": 110})[0] == "bearish"
    name, share = guide.va_regime({"val": 100, "vah": 110}, {"val": 102, "vah": 112})
    assert name == "balance" and share > 0.5


def test_lvn_zones_flag_thin_bins_only():
    bars = []
    # heavy volume at 4000 and 4010, a thin shelf in between
    for k in range(60):
        px = 4000 if k % 2 == 0 else 4010
        bars.append({"time": RTH_OPEN + timedelta(minutes=5 * k), "open": px,
                     "high": px + 0.5, "low": px - 0.5, "close": px,
                     "volume": 100.0, "spread": 0.3})
    bars.append({"time": RTH_OPEN + timedelta(minutes=5 * 60), "open": 4000,
                 "high": 4010, "low": 4000, "close": 4005, "volume": 10.0, "spread": 0.3})
    z = guide.lvn_zones(bars)
    assert z and all(4000.5 <= x["lo"] and x["hi"] <= 4009.5 for x in z)
    assert all(x["share"] < guide.LVN_RATIO for x in z)


def test_needs_a_completed_rth_day():
    bars = _day(RTH_OPEN, [4000, 4005])
    g = guide.compute(bars, len(bars) - 1)
    assert g["ok"] is False and "RTH" in g["reason"]


def test_open_inside_value_means_mean_reversion_with_edge_zones():
    d1 = [4000, 4010, 4000]              # value roughly 3999..4011
    d2 = [4000, 4010, 4000]
    d3 = [4005, 4006, 4005]              # opens inside, stays inside
    bars = _three_days(d1, d2, d3)
    g = guide.compute(bars, len(bars) - 1)
    assert g["ok"] and g["open"]["location"] == "inside"
    assert g["mode"] == "mean-reversion"
    kinds = {(z["side"], z["kind"]) for z in g["zones"]}
    assert ("long", "prev VAL") in kinds and ("short", "prev VAH") in kinds
    assert not any("acceptance" in z["kind"] for z in g["zones"])


def test_open_above_and_held_is_trend_long_and_blocks_short_fade():
    d1 = [4000, 4010, 4000]
    d2 = [4000, 4010, 4000]
    d3 = [4030, 4032, 4035]              # gap up, holds the whole day
    bars = _three_days(d1, d2, d3)
    g = guide.compute(bars, len(bars) - 1)
    assert g["open"]["location"] == "above" and g["open"]["confirmation"] == "held"
    assert g["mode"] == "trend-long"
    sides = {z["side"] for z in g["zones"]}
    assert sides == {"long"}
    assert any("acceptance" in z["kind"] for z in g["zones"])


def test_gap_that_fails_back_inside_flips_to_rotation():
    d1 = [4000, 4010, 4000]
    d2 = [4000, 4010, 4000]
    d3 = [4030, 4031, 4030, 4005]        # holds 30 min, then collapses into value
    bars = _three_days(d1, d2, d3)
    g = guide.compute(bars, len(bars) - 1)
    assert g["mode"] == "trend-failed"
    assert not any("acceptance" in z["kind"] for z in g["zones"])


def test_nofly_zone_near_prev_poc():
    d1 = [4000, 4010, 4000]
    d2 = [4000, 4010, 4000]
    probe = _three_days(d1, d2, [4005, 4005])
    poc = guide.compute(probe, len(probe) - 1)["prev"]["poc"]
    bars = _three_days(d1, d2, [poc, poc])          # today sits on prev POC
    g = guide.compute(bars, len(bars) - 1)
    assert g["nofly"] and g["checklist"][0]["ok"] is False
    assert any("NO-FLY" in r for r in g["reasons"])
    # and well away from it the zone is clear
    far = _three_days(d1, d2, [poc + 6, poc + 6])
    assert not any("prev POC" in n for n in guide.compute(far, len(far) - 1)["nofly"])


def test_stop_is_at_least_one_atr_and_size_matches_risk():
    bars = _three_days([4000, 4010, 4000], [4000, 4010, 4000], [4005, 4006, 4005])
    g = guide.compute(bars, len(bars) - 1, balance=200.0, risk_pct=1.0)
    for z in g["zones"]:
        assert z["risk"] >= g["atr"] - 1e-6
        assert z["size_oz"] * z["risk"] <= 2.0 + 1e-6      # never above 1% of $200
        assert z["rr1"] > 0 and z["rr2"] >= z["rr1"]
        if z["side"] == "long":
            assert z["stop"] < z["lo"] < z["entry"] < z["t1"] <= z["t2"]
        else:
            assert z["stop"] > z["hi"] > z["entry"] > z["t1"] >= z["t2"]


def test_real_dataset_guide_is_sane():
    bars = engine.load_bars()
    g = guide.compute(bars, len(bars) - 1)
    assert g["ok"] and g["prev"]["date"] < g["session"]["date"]
    assert g["mode"] in ("mean-reversion", "trend-long", "trend-short",
                         "trend-failed", "failed-breakout", "wait", "pre-market")
    assert all(len(z["why"]) >= 2 for z in g["zones"])


def test_position_guidance_waits_for_pullback_and_rejection():
    z = guide._zone('long', 'test', 99, 101, 97, [105], 2, 1000, 1, ['test'], level=100)
    bar = {'open': 104, 'high': 105, 'low': 103, 'close': 104}
    guide._position_guidance(z, bar, 2, 0, [], 'trend-long')
    assert z['guidance_state'] == 'approach' and 'pullback' in z['action']
    assert '3.00' in z['action'] and not z['ready']
    bar.update(open=100.5, high=101, low=100.2, close=100.8)
    guide._position_guidance(z, bar, 2, 0, [], 'trend-long')
    assert z['guidance_state'] == 'trigger' and not z['ready']
    bar.update(open=100.5, high=102, low=99.5, close=101.5)
    guide._position_guidance(z, bar, 2, 0, [], 'trend-long')
    assert z['ready'] and z['guidance_state'] == 'confirmed'
    guide._position_guidance(z, bar, 2, 0, ['POC'], 'trend-long')
    assert not z['ready'] and z['guidance_state'] == 'blocked'
    guide._position_guidance(z, bar, 2, 0, [], 'wait')
    assert not z['ready'] and z['guidance_state'] == 'blocked'
    z['tradeable'] = False
    guide._position_guidance(z, bar, 2, 0, [], 'trend-long')
    assert not z['ready'] and z['guidance_state'] == 'blocked'


def test_position_guidance_short_waits_for_rally():
    z = guide._zone('short', 'test', 99, 101, 103, [95], 2, 1000, 1, ['test'], level=100)
    bar = {'open': 96, 'high': 97, 'low': 95, 'close': 96}
    guide._position_guidance(z, bar, 2, 0, [], 'trend-short')
    assert z['guidance_state'] == 'approach' and 'rally' in z['action']
    bar.update(open=100, high=101, low=98, close=99.5)
    guide._position_guidance(z, bar, 2, 0, [], 'trend-short')
    assert z['ready']
    guide._position_guidance(z, bar, 2, -1.5, [], 'trend-short')
    assert not z['ready'] and any('stretched' in x for x in z['missing'])


def test_targets_are_ordered_and_projections_are_marked_for_both_sides():
    for side, targets in [('long', [120]), ('short', [80])]:
        z = guide._zone(side, 'test', 99.5, 100.5, 99 if side == 'long' else 101,
                        targets, 1, 200, 1, ['test'])
        sign = 1 if side == 'long' else -1
        assert sign * (z['t1'] - z['entry']) > 0
        assert sign * (z['t2'] - z['t1']) > 0
        assert sign * (z['t3'] - z['t2']) > 0
        assert z['t1_source'] == 'level'
        assert z['t2_source'] == z['t3_source'] == 'projection'
        assert z['rr1'] < z['rr2'] < z['rr3']


def test_target_sources_distinguish_levels_and_fallbacks():
    z = guide._zone('long', 'test', 99.5, 100.5, 99, [100.1], 1, 200, 1, ['test'])
    assert [z[f't{i}_source'] for i in range(1, 4)] == ['projection'] * 3
    assert z['entry'] < z['t1'] < z['t2'] < z['t3']
    z = guide._zone('short', 'test', 99.5, 100.5, 101, [99, 97, 95], 1, 200, 1, ['test'])
    assert [z[f't{i}_source'] for i in range(1, 4)] == ['level'] * 3
    assert z['entry'] > z['t1'] > z['t2'] > z['t3']
