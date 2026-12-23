"""The retest test must build zones and entries without seeing the future."""
import random
from datetime import datetime, timedelta

from gold_bot import retest_eval as R
from gold_bot.rule_eval import Market


def _bar(i, o, h, low, c, start=datetime(2024, 1, 2, 13)):
    return {"time": start + timedelta(minutes=5 * i), "open": o, "high": h,
            "low": low, "close": c, "volume": 100.0, "spread": 0.1}


def _walk(n, seed=5):
    rng, t, price, bars = random.Random(seed), datetime(2024, 1, 1), 2000.0, []
    while len(bars) < n:
        if t.weekday() < 5 and t.hour != 22:
            o, price = price, price + rng.gauss(0, 1)
            bars.append({"time": t, "open": o, "close": price, "volume": 100.0,
                         "high": max(o, price) + abs(rng.gauss(0, 0.5)),
                         "low": min(o, price) - abs(rng.gauss(0, 0.5)),
                         "spread": 0.1})
        t += timedelta(minutes=5)
    return bars


def _setup(flip=False):
    """Flat, a swing high at 102, a break, a retest and a rejection candle."""
    rows = [(100, 100.5, 99.5, 100)] * 20
    rows += [(100, 102, 99.8, 101)]                          # 20: the swing high
    rows += [(100.6, 101, 99.6, 100.2)] * 4                  # confirmed at 23
    rows += [(100.2, 103.4, 100.1, 103.2)]                   # 25: the break
    rows += [(103.2, 104, 102.9, 103.8)]
    rows += [(103.8, 103.9, 101.6, 101.8)]                   # 27: the tap
    rows += [(101.8, 103, 101.2, 102.9)]                     # 28: the rejection
    rows += [(102.9, 103.5, 102.5, 103)] * 5
    if flip:
        rows = [(200 - o, 200 - low, 200 - h, 200 - c) for o, h, low, c in rows]
    return Market([_bar(i, *r) for i, r in enumerate(rows)])


def test_a_retest_buys_only_after_the_rejection_closes():
    for flip in (False, True):
        m = _setup(flip)
        zone = R.find_zones(m, 5)[0]
        assert zone.formed == 25 and zone.long is not flip
        edges = (98.0, 99.0) if flip else (101.0, 102.0)     # body top to the high
        assert (round(zone.lo, 6), round(zone.hi, 6)) == edges
        out = R.signals(m, R.Context(m), [zone], 5)
        (touch,), (confirm,) = out["1 touch"], out["2 confirm"]
        assert (touch.i, confirm.i) == (27, 28)
        risk = abs(m.bars[28]["close"] - confirm.stop)
        assert abs(abs(confirm.target - m.bars[28]["close"]) - 2 * risk) < 1e-9
        beyond = 99.0 + 0.0 if flip else 101.0
        assert confirm.stop > beyond if flip else confirm.stop < beyond
        assert not out["3 trend"]                            # no H1/H4 history


def test_a_higher_candle_is_unknown_until_it_has_closed():
    bars = _walk(400)
    for minutes in (15, 240):
        for c in R.buckets(bars, minutes):
            end = c["time"] + timedelta(minutes=minutes)
            if c["known"] < len(bars):
                assert bars[c["known"]]["time"] + R.M5 >= end


def test_later_bars_do_not_change_earlier_entries():
    bars, cut = _walk(6000), 5000
    full, short = Market(bars), Market(bars[:cut])
    a, b = R.Context(full), R.Context(short)
    assert a.trend[:cut] == b.trend and a.highs[:cut] == b.highs
    for minutes in R.CHARTS:
        early = [s for s in R.signals(full, a, R.find_zones(full, minutes),
                                      minutes)["2 confirm"] if s.i < cut]
        assert early and early == R.signals(
            short, b, R.find_zones(short, minutes), minutes)["2 confirm"]


def test_session_highs_are_dropped_once_traded():
    m = Market(_walk(3000))
    ctx = R.Context(m)
    assert any(ctx.highs) and any(ctx.lows)
    for i, b in enumerate(m.bars):
        assert all(x > b["high"] for x in ctx.highs[i])
        assert all(x < b["low"] for x in ctx.lows[i])


def test_random_prices_do_not_pass():
    m = Market(_walk(20000))
    rows = R.evaluate(m, datetime(2024, 2, 5), workers=1)
    assert len(rows) == 10 and not any(row[-1] for row in rows)
    assert all(abs(row[2]["t"]) < 4 for row in rows)
