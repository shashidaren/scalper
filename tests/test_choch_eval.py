"""Tests for the CHoCH reversal research harness (PR G).

The detector has its own tests; these pin the *harness*: fills, stop-first
resolution, one-position-at-a-time, the gap rule, and the refusal to score data
that cannot support a cost estimate.
"""
from datetime import datetime, timedelta

from gold_bot import choch, choch_eval

START = datetime(2026, 8, 24, 10, 0)   # a Monday


def _bar(i, o=4000.0, h=4001.0, l=3999.0, c=4000.0, spread=0.3):
    return {"time": START + timedelta(minutes=5 * i), "open": o, "high": h,
            "low": l, "close": c, "volume": 100.0, "spread": spread}


def _plan(index, side="long", stop=3995.0, target=4015.0, alertable=True):
    return choch_eval.Plan(
        index=index, time=_bar(index)["time"].isoformat(), side=side,
        stop=stop, target=target, poi_id="H1|fvg|bullish|4008.00|4012.00|x",
        tf="H1", kind="fvg", alertable=alertable, best_r=2.0)


# ----------------------------------------------------------------- resolution

def test_entry_is_next_open_plus_costs_and_target_pays():
    bars = [_bar(i) for i in range(10)]
    bars += [_bar(10, 4002, 4003, 4001, 4002),
             _bar(11, 4002, 4004, 4001, 4003),          # entry bar
             _bar(12, 4003, 4016, 4002, 4015)]          # runs into TP1
    trades, skipped = choch_eval.resolve([_plan(10)], bars,
                                         market_slip=0.05, stop_slip=0.10)
    assert skipped == {}
    trade = trades[0]
    # half the spread (0.15) plus adverse slippage (0.05) on a 4002 open
    assert round(trade.entry, 2) == 4002.20
    assert trade.exit_reason == "TP1"
    # target minus half spread minus stop slippage
    assert round(trade.exit, 2) == round(4015 - 0.15 - 0.10, 2)
    assert trade.r > 0 and trade.bars_held == 2
    assert trade.alertable is True


def test_stop_wins_when_one_bar_touches_both_levels():
    bars = [_bar(i) for i in range(10)]
    bars += [_bar(10, 4002, 4003, 4001, 4002),
             _bar(11, 4002, 4003, 4001, 4002),
             _bar(12, 4002, 4020, 3990, 4000)]
    trades, _ = choch_eval.resolve([_plan(10)], bars)
    assert trades[0].exit_reason == "stop"
    assert trades[0].r < 0


def test_short_side_is_the_mirror_image():
    bars = [_bar(i) for i in range(10)]
    bars += [_bar(10, 4000, 4001, 3999, 4000),
             _bar(11, 4000, 4001, 3999, 4000),
             _bar(12, 4000, 4001, 3980, 3985)]
    trades, _ = choch_eval.resolve(
        [_plan(10, side="short", stop=4006.0, target=3985.0)], bars)
    assert trades[0].side == "short"
    assert round(trades[0].entry, 2) == round(4000 - 0.15 - 0.05, 2)
    assert trades[0].exit_reason == "TP1" and trades[0].r > 0


def test_time_exit_closes_at_the_last_close():
    bars = [_bar(i) for i in range(10)]
    bars += [_bar(10, 4002, 4003, 4001, 4002),
             _bar(11, 4002, 4003, 4001, 4002)]
    bars += [_bar(i, 4002, 4003, 4001, 4002) for i in range(12, 20)]
    trades, _ = choch_eval.resolve([_plan(10)], bars, max_hold=4)
    assert trades[0].exit_reason == "time exit"
    assert trades[0].bars_held == 4


def test_one_position_at_a_time():
    bars = [_bar(i) for i in range(10)]
    bars += [_bar(10, 4002, 4003, 4001, 4002),
             _bar(11, 4002, 4003, 4001, 4002),
             _bar(12, 4002, 4016, 4001, 4015),
             _bar(13, 4015, 4016, 4014, 4015),
             _bar(14, 4015, 4016, 4014, 4015),
             _bar(15, 4015, 4016, 4014, 4015),
             _bar(16, 4015, 4016, 4014, 4015)]
    trades, skipped = choch_eval.resolve(
        [_plan(10), _plan(11), _plan(13, stop=4010.0, target=4030.0)], bars)
    assert len(trades) == 2                       # 10 and 13
    assert skipped["overlaps an open position"] == 1


def test_plans_that_cannot_be_filled_are_reported_not_guessed():
    bars = [_bar(i) for i in range(10)]           # last index 9: no bar 10 to fill on
    trades, skipped = choch_eval.resolve([_plan(9)], bars)
    assert trades == []
    assert skipped["signal at end of data"] == 1

    bars2 = [_bar(i) for i in range(10)]
    bars2 += [_bar(10, 4002, 4003, 4001, 4002),
              _bar(11, 4002, 4003, 4001, 4002)]
    _, skipped2 = choch_eval.resolve([_plan(10, stop=4005.0)], bars2)
    assert skipped2["next-open gap invalidated plan"] == 1


def test_feed_gap_boundary_is_not_traded():
    bars = [_bar(i) for i in range(10)]
    bars += [_bar(10, 4002, 4003, 4001, 4002)]
    gap_bar = _bar(11, 4002, 4003, 4001, 4002)
    gap_bar["time"] += timedelta(hours=3)
    # rebuild the remaining bars on the new cadence
    tail = [{"time": gap_bar["time"] + timedelta(minutes=5 * k), "open": 4002,
             "high": 4003, "low": 4001, "close": 4002, "volume": 100.0,
             "spread": 0.3} for k in range(1, 5)]
    _, skipped = choch_eval.resolve([_plan(10)], bars + [gap_bar] + tail)
    assert skipped["feed gap at the fill"] == 1


# --------------------------------------------------------------- the machine

WARM = 50
PATH = [4000, 4003, 4006, 4009, 4012, 4015, 4018, 4020,
        4017, 4014, 4011, 4008, 4005, 4002, 4001, 4000,
        4003, 4006, 4008, 4010, 4011, 4012,
        4010, 4008, 4006, 4005, 4004, 4005, 4006, 4007, 4008]
SWEEP = (4008.0, 4009.0, 3999.0, 4007.0)
CHOCH_BAR = (4011.0, 4026.0, 4011.0, 4023.0)
RETEST = (4023.0, 4024.0, 4010.0, 4015.0)


def _fixture(sweep=SWEEP, choch_bar=CHOCH_BAR, retest=RETEST, gap_before=None):
    rows = []
    previous = 4000.0
    for i in range(WARM):
        close = 4000 + (0.4 if i % 2 else -0.4)
        rows.append({"time": START + timedelta(minutes=5 * i), "open": previous,
                     "high": max(previous, close) + 0.5,
                     "low": min(previous, close) - 0.5, "close": close,
                     "volume": 100.0, "spread": 0.3})
        previous = close
    for close in PATH:
        stamp = START + timedelta(minutes=5 * len(rows))
        rows.append({"time": stamp, "open": previous,
                     "high": max(previous, close) + 0.5,
                     "low": min(previous, close) - 0.5, "close": close,
                     "volume": 100.0, "spread": 0.3})
        previous = close
    for candle in (sweep, choch_bar, retest):
        stamp = START + timedelta(minutes=5 * len(rows))
        if gap_before is not None and candle is sweep:
            stamp += gap_before                      # a real hole, as the feed would send
        rows.append({"time": stamp, "open": candle[0], "high": candle[1],
                     "low": candle[2], "close": candle[3],
                     "volume": 100.0, "spread": 0.3})
        previous = candle[3]
    return rows


def _poi_provider(lo=4008.0, hi=4012.0):
    def provider(bars, index):
        return {
            "pois": [{"id": f"H1|fvg|bullish|{lo:.2f}|{hi:.2f}|x", "tf": "H1",
                      "kind": "fvg", "side": "bullish", "lo": lo, "hi": hi,
                      "level": (lo + hi) / 2, "mitigation": "intact",
                      "age_bars": 6, "distance_atr": 0.0, "priority": 3,
                      "detail": "test gap"}],
            "levels": {"session_highs": [], "session_lows": [],
                       "prior_day_high": 4030.0, "prior_day_low": 4004.0},
        }
    return provider


def test_collect_plans_books_the_machines_retest_levels():
    bars = _fixture()
    plans, stats, _ = choch_eval.collect_plans(bars, poi_provider=_poi_provider())
    assert len(plans) == 1
    plan = plans[0]
    assert plan.index == len(bars) - 1          # the retest is the last bar
    assert plan.side == "long"
    assert plan.stop == 3998.39 and plan.target == 4020.5
    assert stats["confirmed"] == 1 and stats["retests"] == 1


def test_collect_plans_drops_the_lifecycle_on_a_feed_gap():
    bars = _fixture(gap_before=timedelta(hours=5))
    plans, stats, _ = choch_eval.collect_plans(bars, poi_provider=_poi_provider())
    assert plans == []
    assert stats["gap resets"] >= 1


def test_collect_plans_never_reads_a_future_bar():
    bars = _fixture()
    full, _, _ = choch_eval.collect_plans(bars, poi_provider=_poi_provider())
    truncated = _fixture()[:-1]                 # drop the retest bar
    partial, _, _ = choch_eval.collect_plans(truncated, poi_provider=_poi_provider())
    assert partial == []
    # the identical history must produce the identical plan once the bar closes
    assert full == choch_eval.collect_plans(bars, poi_provider=_poi_provider())[0]


# --------------------------------------------------------------------- guard

def test_zero_spread_data_is_refused(capsys):
    bars = [_bar(i, spread=0.0) for i in range(400)]
    ok = choch_eval.evaluate(bars, "unit test", START + timedelta(days=1))
    out = capsys.readouterr().out
    assert ok is False
    assert "no observed spread" in out


def test_provenance_is_required(capsys):
    bars = [_bar(i) for i in range(400)]
    assert choch_eval.evaluate(bars, "   ", START + timedelta(days=1)) is False
    assert "provenance" in capsys.readouterr().out


def test_holdout_must_leave_history_and_bars(capsys):
    bars = [_bar(i) for i in range(400)]
    assert choch_eval.evaluate(bars, "unit test", START) is False
    assert "must leave both" in capsys.readouterr().out


def test_cli_rejects_a_useless_window(monkeypatch, tmp_path, capsys):
    path = tmp_path / "bars.csv"
    path.write_text("time,open,high,low,close,tick_volume,spread\n"
                    "2026-08-24 10:00:00,4000,4001,3999,4000,100,30\n")
    monkeypatch.setattr("sys.argv", ["choch_eval", "--csv", str(path),
                                     "--provenance", "unit test",
                                     "--holdout-start", "2026-08-25",
                                     "--window", "100"])
    try:
        choch_eval.main()
        assert False, "should have exited"
    except SystemExit as exc:
        assert exc.code == 2
    assert "at least 300" in capsys.readouterr().err


def test_min_r_parameter_changes_only_alertability_not_the_detection():
    bars = _fixture()
    strict, _, _ = choch_eval.collect_plans(bars, poi_provider=_poi_provider())
    loose, _, _ = choch_eval.collect_plans(bars, poi_provider=_poi_provider(),
                                        min_r=choch.MIN_R)
    assert [p.alertable for p in strict] == [p.alertable for p in loose]


def test_explore_mode_refuses_to_be_a_verdict(monkeypatch, capsys):
    bars = [_bar(i) for i in range(600)]
    for i, bar in enumerate(bars):
        bar["time"] = START + timedelta(minutes=5 * i)
    plan = _plan(100)
    monkeypatch.setattr(choch_eval, "collect_plans",
                        lambda *a, **k: ([plan], {"retests": 1}, []))
    monkeypatch.setattr(choch_eval, "run",
                        lambda *a, **k: choch_eval.RunResult([], [plan], {}, {}))
    assert choch_eval.explore(bars, "unit test") is False
    out = capsys.readouterr().out
    assert "DESCRIPTIVE ONLY, NOT EVIDENCE" in out
    assert "NOT A RESULT" in out


def test_explore_requires_provenance(capsys):
    bars = [_bar(i) for i in range(600)]
    assert choch_eval.explore(bars, "  ") is False
    assert "provenance" in capsys.readouterr().out


def test_cli_needs_a_holdout_unless_exploring(monkeypatch, tmp_path, capsys):
    path = tmp_path / "bars.csv"
    path.write_text("time,open,high,low,close,tick_volume,spread\n"
                    "2026-08-24 10:00:00,4000,4001,3999,4000,100,30\n")
    monkeypatch.setattr("sys.argv", ["choch_eval", "--csv", str(path),
                                     "--provenance", "unit test"])
    try:
        choch_eval.main()
        assert False, "should have exited"
    except SystemExit as exc:
        assert exc.code == 2
    assert "--holdout-start is required" in capsys.readouterr().err


def _canned_evaluate(monkeypatch, *, checks_first=None):
    """Drive collect_plans with a scripted two-step lifecycle."""
    calls = {"n": 0}

    def fake_evaluate(bars, index, *, setup=None, poi_result=None, exclude=None,
                      min_r=None, displacement=None):
        calls["n"] += 1
        if calls["n"] >= 3:
            return {"setup": None, "transitions": [],
                    "status": {"state": choch.IDLE, "checks": {}}}
        if calls["n"] == 1:
            armed = {"poi": {"id": "H1|fvg|bullish|4008.00|4012.00|x", "tf": "H1",
                             "kind": "fvg"}, "side": "long", "state": choch.POI_TOUCHED,
                    "index": 0, "direction": "up"}
            return {"setup": armed, "transitions": [
                        {"event": choch.EVENT_POI, "state": choch.POI_TOUCHED, "reason": None}],
                    "status": {"state": choch.POI_TOUCHED, "checks": {}, "poi": armed["poi"]}}
        dead = {"poi": {"id": "H1|fvg|bullish|4008.00|4012.00|x", "tf": "H1", "kind": "fvg"},
                "side": "long", "state": choch.INVALIDATED, "index": 0, "direction": "up"}
        checks = dict(checks_first or {})
        return {"setup": dead, "transitions": [
                    {"event": choch.EVENT_INVALID, "state": choch.INVALIDATED,
                     "reason": "closed through the sweep extreme"}],
                "status": {"state": choch.INVALIDATED, "checks": checks,
                           "poi": dead["poi"], "side": "long"}}

    monkeypatch.setattr(choch_eval.choch, "evaluate", fake_evaluate)


def test_collect_plans_explains_each_dead_lifecycle(monkeypatch):
    _canned_evaluate(monkeypatch, checks_first={"location": True, "body_close": True})
    bars = [_bar(i) for i in range(4)]
    plans, stats, deaths = choch_eval.collect_plans(bars, explain=True)
    assert plans == []
    assert stats["touch"] == 1 and stats["invalidated"] == 1
    assert len(deaths) == 1
    death = deaths[0]
    assert death["state"] == choch.INVALIDATED
    assert death["reason"] == "closed through the sweep extreme"
    assert death["checks"]["location"] is True
    assert death["checks"]["displacement"] is False
    assert death["tf"] == "H1"


def test_explore_runs_without_a_spread_but_prices_nothing(monkeypatch, capsys):
    bars = [_bar(i, spread=0.0) for i in range(400)]
    assert choch_eval.explore(bars, "unit test") is False
    out = capsys.readouterr().out
    assert "no observed spread" in out
    assert "DETECTOR ACTIVITY" in out
    assert "BASE COSTS" not in out


def test_explore_omits_pricing_even_when_retests_exist_without_spread(monkeypatch, capsys):
    bars = [_bar(i, spread=0.0) for i in range(400)]
    fake_plan = choch_eval.Plan(
        index=100, time=bars[100]["time"].isoformat(), side="long",
        stop=3995.0, target=4010.0, poi_id="x", tf="H1", kind="fvg",
        alertable=True, best_r=2.0)
    monkeypatch.setattr(choch_eval, "collect_plans",
                        lambda *a, **kw: ([fake_plan], {"touch": 1, "retests": 1}, []))
    assert choch_eval.explore(bars, "unit test") is False
    out = capsys.readouterr().out
    assert "1 retest(s) printed, but pricing/expectancy were omitted" in out
    assert "BASE COSTS" not in out
    assert "COST STRESS" not in out


def test_funnel_reports_a_rate_when_nothing_confirmed(capsys):
    stats = {"touch": 42, "confirmed": 0, "retests": 0}
    # the shape of the real run: 37 location / 24 right level / 11 body close /
    # 14 displacement, and no lifecycle with all four
    deaths = []
    for i in range(42):
        deaths.append({"checks": {"location": i < 37, "right_level": i < 24,
                                  "body_close": i < 11,
                                  "displacement": i < 14}})
    choch_eval._report_funnel(stats, deaths, 10.7)
    out = capsys.readouterr().out
    assert "SAMPLE BUDGET" in out
    assert "location 37/42" in out
    assert "body_close 11/42" in out
    assert "would take roughly" in out
    assert "Order of magnitude" in out


def test_funnel_reports_observed_rate_once_retests_exist(capsys):
    choch_eval._report_funnel({"touch": 60, "confirmed": 7, "retests": 6},
                              [], 15.0)
    out = capsys.readouterr().out
    assert "6 retests = 0.40 retests/day" in out
    assert "30-retest gate" in out
