"""Tests for the London-zone research harness: fills, session/gap exits,
one-position rule, chronological segment splitting, drawdown, and the
fail-closed refusals (unpriced/short data never produces a verdict)."""
from datetime import datetime, timedelta

import pytest

from gold_bot import london_zone as lz
from gold_bot import london_zone_eval as ev

START = datetime(2026, 1, 5, 8, 0)          # Monday 08:00 UTC (London GMT)


def _bar(i, o=4000.0, h=4001.0, low=3999.0, c=4000.0, spread=0.3, start=START):
    return {"time": start + timedelta(minutes=5 * i), "open": float(o),
            "high": float(h), "low": float(low), "close": float(c),
            "volume": 100.0, "spread": float(spread)}


def _plan(index, stop=3995.0, target=4015.0):
    bar = _bar(index)
    return ev.SignalPlan(index=index, time=bar["time"].isoformat(), stop=stop,
                         target=target, entry_anchor=4002.0, rr=2.0,
                         candidate_id="test", zone_lo=3999.0, zone_hi=4005.0,
                         formed_at=None, tapped_at=None)


def _bars(n=20, **kw):
    return [_bar(i, **kw) for i in range(n)]


# ---------------------------------------------------------------- resolution

def test_entry_is_next_open_plus_costs_and_target_pays():
    bars = _bars(10)
    bars += [_bar(10, 4002, 4003, 4001, 4002),
             _bar(11, 4002, 4004, 4001, 4003),
             _bar(12, 4003, 4016, 4002, 4015)]
    trades, skipped = ev.resolve([_plan(10)], bars)
    assert skipped == {}
    trade = trades[0]
    assert round(trade.entry, 2) == 4002.20          # open + 0.15 spread/2 + 0.05
    assert trade.exit_reason == "TP1"
    assert round(trade.exit, 2) == round(4015 - 0.15 - 0.10, 2)
    assert trade.r > 0 and trade.bars_held == 2


def test_stop_wins_when_one_bar_touches_both():
    bars = _bars(10)
    bars += [_bar(10, 4002, 4003, 4001, 4002), _bar(11, 4002, 4003, 4001, 4002),
             _bar(12, 4002, 4020, 3990, 4000)]
    trades, _ = ev.resolve([_plan(10)], bars)
    assert trades[0].exit_reason == "stop" and trades[0].r < 0


def test_unfilled_plans_are_skipped_with_reasons():
    trades, skipped = ev.resolve([_plan(19)], _bars(20))
    assert trades == [] and skipped["signal at end of data"] == 1

    bars = _bars(12)                                  # stop above next open
    bars[11] = _bar(11, 4002, 4003, 4001, 4002)
    _, skipped = ev.resolve([_plan(10, stop=4005.0)], bars)
    assert skipped["next-open gap invalidated plan"] == 1

    bars = _bars(12)
    bars[11] = _bar(11, 4002, 4003, 4001, 4002)
    bars[11]["time"] += timedelta(hours=2)            # hole before the fill
    _, skipped = ev.resolve([_plan(10)], bars)
    assert skipped["feed gap at the fill"] == 1


def test_session_end_flattens_open_position():
    cfg = lz.LondonZoneConfig(session_start_minute=8 * 60,
                              session_end_minute=9 * 60)
    start = datetime(2026, 1, 5, 8, 30)
    bars = [_bar(i, start=start) for i in range(8)]   # 08:30 .. 09:05
    trades, skipped = ev.resolve([_plan(0, stop=3980.0, target=4020.0)],
                                 bars, config=cfg)
    assert skipped == {}
    assert trades[0].exit_reason == "session end"
    assert trades[0].exit < trades[0].entry           # costs charged on the flat


def test_one_position_at_a_time():
    bars = _bars(10)
    bars += [_bar(10, 4002, 4003, 4001, 4002), _bar(11, 4002, 4004, 4001, 4003),
             _bar(12, 4003, 4016, 4002, 4015), _bar(13, 4015, 4016, 4014, 4015),
             _bar(14, 4015, 4031, 4014, 4025)]
    trades, skipped = ev.resolve(
        [_plan(10), _plan(11), _plan(13, stop=4010.0, target=4030.0)], bars)
    assert [t.signal_time for t in trades] == [_plan(10).time, _plan(13).time]
    assert skipped["overlaps an open position"] == 1


def test_plans_from_events_keeps_only_valid_confirmations():
    good = {"state": lz.CONFIRMED, "confirmed_index": 7,
            "confirmed_at": "2026-01-05T09:00:00", "lo": 3999.0, "hi": 4005.0,
            "id": "x", "formed_at": "2026-01-05T08:00:00", "tapped_at": None,
            "plan": {"valid": True, "stop": 3995.0, "target": 4015.0,
                     "entry": 4002.0, "rr": 2.0}}
    bad_plan = {**good, "plan": {**good["plan"], "valid": False}}
    rejected = {**good, "state": lz.REJECTED_PLAN}
    plans = ev.plans_from_events([good, bad_plan, rejected])
    assert len(plans) == 1 and plans[0].index == 7 and plans[0].target == 4015.0


# ------------------------------------------------------------- splits / stats

def test_segment_boundaries_are_chronological_and_inclusive():
    val = datetime(2026, 2, 1)
    oos = datetime(2026, 3, 1)
    plans = []
    for i, when in enumerate([datetime(2026, 1, 15), val, datetime(2026, 2, 15),
                              oos, datetime(2026, 3, 5)]):
        plans.append(ev.SignalPlan(i, when.isoformat(), 3995.0, 4015.0,
                                   4002.0, 2.0, "c", 3999.0, 4005.0, None, None))
    grouped = ev._segment_plans(plans, val, oos)
    assert [len(grouped[k]) for k in ("train", "validation", "oos")] == [1, 2, 2]


def test_drawdown_stats_peak_to_trough_in_r_and_normalized_pct():
    assert ev.drawdown_stats([]) == (0.0, 0.0)
    dd_r, dd_pct = ev.drawdown_stats([1.0, -0.5, -1.0, 2.0])
    assert dd_r == 1.5 and dd_pct == pytest.approx(1.5, abs=0.1)
    assert ev.drawdown_stats([1.0, 1.0, 1.0]) == (0.0, 0.0)


def test_evaluate_rejects_misordered_splits():
    with pytest.raises(ValueError):
        ev.evaluate(_bars(400), "synthetic", "2026-02-01", "2026-01-01")


def test_evaluate_refuses_unpriced_data(capsys):
    bars = []
    t = datetime(2026, 1, 5)
    for i in range(1200):
        bars.append(_bar(i, spread=0.0, start=t))
    assert ev.evaluate(bars, "synthetic fixture", "2026-01-06", "2026-01-07") is False
    assert "no observed spread" in capsys.readouterr().out


def test_evaluate_fails_closed_on_short_priced_data(capsys):
    bars = []
    t = datetime(2026, 1, 5)
    for i in range(1200):                             # ~4 days, priced, flat
        bars.append(_bar(i, start=t))
    assert ev.evaluate(bars, "synthetic fixture", "2026-01-06",
                       "2026-01-08") is False
    out = capsys.readouterr().out
    assert "FAIL" in out and "train days" in out


def test_explore_never_passes_and_omits_pricing_without_spread(capsys):
    bars = [_bar(i, spread=0.0) for i in range(400)]
    assert ev.explore(bars, "synthetic fixture") is False
    out = capsys.readouterr().out
    assert "EXPLORE MODE" in out and "NOT A RESULT" in out
    assert "net expectancy" not in out


def test_explore_requires_provenance_and_minimum_bars(capsys):
    assert ev.explore(_bars(400), "") is False
    assert ev.explore(_bars(10), "synthetic") is False
    assert "FATAL" in capsys.readouterr().out
