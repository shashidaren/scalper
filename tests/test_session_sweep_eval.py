"""Research-only London–NY sweep replay tests."""
from datetime import datetime, timedelta

from gold_bot import rule_eval


def _bar(t, price=100.0):
    return {"time": t, "open": price, "high": price + 1.0,
            "low": price - 1.0, "close": price, "volume": 100.0,
            "spread": 0.5}


def _bars(start, count=30):
    return [_bar(start + timedelta(minutes=5 * i)) for i in range(count)]


def test_sweep_uses_past_bars_and_converts_guide_plans(monkeypatch):
    # July 15 is in daylight time: 12:00 UTC is the start of the guide's
    # London–NY overlap. The first 15 bars are deliberately insufficient ATR
    # history; the evaluator must not emit signals before that warmup.
    bars = _bars(datetime(2026, 7, 15, 11, 30))
    market = rule_eval.Market(bars)
    calls = []

    def fake_evaluate(window, fresh, *, quote, now):
        calls.append((window[-1]["time"], len(window)))
        return {"trigger": {"status": "BUY GUIDE", "side": "buy"},
                "plan": {"stop": 90.0, "tp1": 120.0}}

    monkeypatch.setattr(rule_eval.simple_guide, "evaluate", fake_evaluate)
    signals = rule_eval.sweep(market)

    # The last bar cannot be filled because there is no next bar. Every
    # emitted signal must use only the window ending at its decision bar.
    assert [s.i for s in signals] == list(range(15, 29))
    assert [t for t, _ in calls] == [bars[s.i]["time"] for s in signals]
    assert all(length <= rule_eval.SWEEP_LOOKBACK for _, length in calls)
    assert all(s.long and s.stop == 90.0 and s.target == 120.0
               and s.hold == rule_eval.SWEEP_HOLD_BARS for s in signals)


def test_sweep_does_not_evaluate_outside_the_overlap(monkeypatch):
    # 00:00 UTC is 08:00 MYT: Asia Morning, not the London–NY overlap.
    bars = _bars(datetime(2026, 7, 15, 0, 0), count=20)
    market = rule_eval.Market(bars)

    def unexpected(*args, **kwargs):
        raise AssertionError("out-of-session bars must not reach the guide")

    monkeypatch.setattr(rule_eval.simple_guide, "evaluate", unexpected)
    assert rule_eval.sweep(market) == []
