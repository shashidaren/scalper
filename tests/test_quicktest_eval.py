"""Tests for the quick-test panel dummy-money simulation harness.

Covers the panel-ingredients predicate (the same gates as the JS
quickTestModel), next-bar-open resolution with spread/slippage charged
(TP / stop / time exit / overlap / bounds / gap skips), the holdout
time filter, and the refusal to price files without observed spread.
"""
from datetime import datetime, timedelta

import pytest

from gold_bot import quicktest_eval as Q

START = datetime(2026, 1, 5, 0, 0)  # a Monday


def make_bar(i, o=100.0, h=100.0, l=100.0, c=100.0, spread=0.30):
    return {"time": START + timedelta(minutes=5 * i), "open": o, "high": h,
            "low": l, "close": c, "volume": 100.0, "spread": spread}


def flat_bars(n, price=100.0, spread=0.30):
    return [make_bar(i, price, price, price, price, spread) for i in range(n)]


def plan_at(bars, index, side="long", level=99.2, extreme=99.0, atr=5.0):
    return Q.Plan(index=index, time=bars[index]["time"].isoformat(), side=side,
                  sweep_level=level, sweep_extreme=extreme, atr=atr)


# --- panel ingredients predicate -------------------------------------------

def _liq(level="watch", kind="sweep_low", fresh=True):
    return {"fresh": fresh, "level": level, "sweeps": [{"kind": kind}]}


def _result(indication="BUY", buy=5, sell=2):
    return {"indication": indication, "buy_votes": buy, "sell_votes": sell}


def _timing(ok=True):
    return {"technical_checks_passed": ok}


def test_panel_all_ingredients_long():
    present, side = Q.panel_ingredients(_liq(), _result(), _timing(), sweep_age_min=10.0)
    assert (present, side) == (True, "long")


def test_panel_all_ingredients_short_at_vote_boundary():
    present, side = Q.panel_ingredients(
        _liq(kind="sweep_high"), _result("SELL", buy=3, sell=4), _timing(),
        sweep_age_min=15.0)
    assert (present, side) == (True, "short")


@pytest.mark.parametrize("liq,result,timing,age", [
    (_liq(level="high"), _result(), _timing(), 5.0),          # HIGH risk blocks
    (_liq(level="withheld", fresh=False), _result(), _timing(), 5.0),
    (_liq(fresh=False), _result(), _timing(), 5.0),           # stale feed
    (_liq(), _result(), _timing(), 16.0),                     # sweep too old
    (_liq(), _result(), _timing(), None),                     # no sweep age
    (_liq(), _result("SELL", buy=2, sell=5), _timing(), 5.0),  # vote disagrees
    (_liq(), _result("BUY", buy=3, sell=3), _timing(), 5.0),  # majority < 4
    (_liq(), _result(), _timing(ok=False), 5.0),              # timing not ready
    (None, _result(), _timing(), 5.0),                        # no liquidity model
    (_liq(), None, _timing(), 5.0),                           # no consensus
])
def test_panel_blocked_cases(liq, result, timing, age):
    present, side = Q.panel_ingredients(liq, result, timing, sweep_age_min=age)
    assert present is False and side is None


# --- resolution: costs charged, quick exits --------------------------------
# Long plan below: entry fill = 100 + 0.15 + 0.05 = 100.20,
# stop = 99.0 - 0.10*5 = 98.50, risk = 1.70, target = 101.90.

def test_resolve_long_tp_charges_spread_and_slip():
    bars = flat_bars(12)
    bars[6] = make_bar(6, o=100.2, h=102.5, l=100.5, c=102.0)
    trades, skipped = Q.resolve([plan_at(bars, 4)], bars)
    assert len(trades) == 1 and not skipped
    t = trades[0]
    assert t.exit_reason == "TP1" and t.bars_held == 2
    # TP exit fill = 101.90 - 0.15 - 0.10 = 101.65 -> R = 1.45/1.70 < 1
    assert 0.80 < t.r < 0.90


def test_resolve_long_stop_charges_spread_and_slip():
    bars = flat_bars(12)
    bars[6] = make_bar(6, o=100.2, h=100.6, l=98.0, c=98.4)
    trades, _ = Q.resolve([plan_at(bars, 4)], bars)
    t = trades[0]
    assert t.exit_reason == "stop"
    # stop fill = 98.50 - 0.15 - 0.10 = 98.25 -> R = -1.95/1.70 < -1
    assert -1.20 < t.r < -1.05


def test_resolve_short_tp_mirror():
    bars = flat_bars(12)
    bars[6] = make_bar(6, o=99.8, h=99.5, l=97.5, c=98.0)
    plan = plan_at(bars, 4, side="short", level=100.8, extreme=101.0)
    trades, skipped = Q.resolve([plan], bars)
    assert len(trades) == 1 and not skipped
    assert trades[0].exit_reason == "TP1"
    assert 0.80 < trades[0].r < 0.90


def test_resolve_time_exit_after_six_bars():
    bars = flat_bars(14)
    for i in range(5, 12):
        bars[i] = make_bar(i, o=100.0, h=100.8, l=99.8, c=100.3)
    trades, _ = Q.resolve([plan_at(bars, 4)], bars)
    t = trades[0]
    assert t.exit_reason == "time exit" and t.bars_held == Q.MAX_HOLD_BARS


def test_resolve_overlap_skip_and_immediate_next_bar_allowed():
    bars = flat_bars(20)
    for i in range(5, 12):
        bars[i] = make_bar(i, o=100.0, h=100.8, l=99.8, c=100.3)
    first = plan_at(bars, 4)          # time-exits on bar 10
    overlapping = plan_at(bars, 7)    # entry bar 8 <= busy_until 10
    trades, skipped = Q.resolve([first, overlapping], bars)
    assert len(trades) == 1
    assert skipped.get("overlaps an open position") == 1

    after = plan_at(bars, 10)         # entry bar 11 > busy_until 10: allowed
    trades, skipped = Q.resolve([first, after], bars)
    assert len(trades) == 2 and not skipped


def test_resolve_stop_too_close_and_gap_past_stop_are_skipped():
    bars = flat_bars(12)
    tight = plan_at(bars, 4, extreme=99.9)  # stop 99.4, risk 0.80 < 0.20*ATR
    trades, skipped = Q.resolve([tight], bars)
    assert not trades and skipped.get("stop distance out of scalp bounds") == 1

    gap_bars = flat_bars(12)
    gap_bars[5] = make_bar(5, o=98.0, h=98.2, l=97.8, c=98.0)
    trades, skipped = Q.resolve([plan_at(gap_bars, 4)], gap_bars)
    assert not trades and skipped.get("next-open gap invalidated plan") == 1


def test_resolve_rejects_bad_cost_settings():
    with pytest.raises(ValueError):
        Q.resolve([], [], spread_multiplier=0.5)
    with pytest.raises(ValueError):
        Q.resolve([], [], market_slip=-0.01)


def test_run_from_time_keeps_only_holdout_plans():
    bars = flat_bars(320)
    early = plan_at(bars, 4)
    late = plan_at(bars, 300)  # 300 * 5 min = next day 01:00
    result = Q.run(bars, from_time=datetime(2026, 1, 6), plans=[early, late])
    assert [t.signal_time for t in result.trades] == [late.time]


# --- honesty refusals -------------------------------------------------------

def test_explore_refuses_to_price_unobserved_spread(capsys):
    bars = flat_bars(300, spread=0.0)
    assert Q.explore(bars, "synthetic fixture") is False
    out = capsys.readouterr().out
    assert "no observed spread" in out
    assert "net expectancy" not in out


def test_evaluate_refuses_unobserved_spread(capsys):
    bars = flat_bars(20, spread=0.0)
    passed = Q.evaluate(bars, "synthetic fixture", "2026-01-05T01:00:00")
    assert passed is False
    assert "no observed spread" in capsys.readouterr().out


def test_evaluate_requires_provenance(capsys):
    assert Q.evaluate(flat_bars(20), "  ", "2026-01-05T01:00:00") is False
    assert "provenance" in capsys.readouterr().out
