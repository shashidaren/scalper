"""The rule test must fill bid bars correctly and tell an edge from luck."""
import random
from datetime import datetime, timedelta

from gold_bot import rule_eval


def _bar(t, o, h, low, c, spread=0.5):
    return {"time": t, "open": o, "high": h, "low": low, "close": c,
            "volume": 100.0, "spread": spread}


def _walk(n=20000, seed=5):
    rng, t, price, bars = random.Random(seed), datetime(2024, 1, 1), 2000.0, []
    while len(bars) < n:
        if t.weekday() < 5:
            o = price
            price = o + rng.gauss(0, 1)
            bars.append(_bar(t, o, max(o, price) + abs(rng.gauss(0, 0.5)),
                             min(o, price) - abs(rng.gauss(0, 0.5)), price, 0.1))
        t += timedelta(minutes=5)
    return bars


def test_buys_pay_the_ask_and_short_stops_trigger_on_the_ask():
    t = datetime(2024, 1, 2, 10)
    bars = [_bar(t + timedelta(minutes=5 * i), 100, 101, 99, 100) for i in range(3)]
    bars[2] = _bar(bars[2]["time"], 100, 101.6, 99, 101)
    m = rule_eval.Market(bars)
    # A short with its stop at 102: bid high 101.6 + 0.5 spread reaches it.
    short = rule_eval.Signal(0, False, 102.0, 90.0, 5, 1.0)
    r, exit_bar = m.resolve(short)
    entry, stopped = 100 - 0.05, 102 + 0.10
    assert exit_bar == 2
    assert abs(r - (entry - stopped) / (102 - entry)) < 1e-9
    # A long bought at open + spread + slip, held to the last close (bid).
    long = rule_eval.Signal(0, True, 90.0, 120.0, 5, 1.0)
    r, _ = m.resolve(long)
    entry = 100 + 0.5 + 0.05
    assert abs(r - (101 - 0.05 - entry) / (entry - 90)) < 1e-9


def test_a_peeking_rule_is_seen_and_a_coin_flip_does_not_pass():
    m = rule_eval.Market(_walk())
    split = datetime(2024, 2, 5)
    results = {}
    for name, accuracy in (("peek", 0.9), ("coin", 0.5)):
        trades = m.take(rule_eval.peek(m, accuracy=accuracy, every=13))
        results[name] = rule_eval.score(m, trades, m.controls(trades), split)
    assert results["peek"]["t"] > 10 and results["peek"]["passes"]
    assert abs(results["coin"]["t"]) < rule_eval.PASS_T
    assert not results["coin"]["passes"]
