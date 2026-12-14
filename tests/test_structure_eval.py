"""Tests for the structure backtest harness (not for whether it is profitable)."""
from gold_bot import engine, structure, structure_eval as SE


def test_structure_broker_takes_only_its_own_rule(monkeypatch):
    bars = engine.load_bars("data/GOLD_M5.csv", now=None)
    b = SE.run(bars, 200.0, 1.0)
    assert b.trades, "the structure rule should fire somewhere on the M5 fixture"
    assert all(t.kind.startswith("structure_") for t in b.trades)
    assert len(b.trades) < 80  # not every bar


def test_rule_needs_a_fresh_break_and_a_sensible_stop():
    bars = engine.load_bars("data/GOLD_M5.csv", now=None)
    fired = None
    for i in range(40, len(bars)):
        sig = SE.rules(bars, i)
        if sig:
            fired = (i, sig)
            break
    assert fired, "expected at least one structure entry on the M5 fixture"
    i, sig = fired
    st = structure.read(bars, i)
    assert st["vote"] in ("BUY", "SELL")
    assert st["last_event"]["bars_ago"] <= 1
    close = bars[i]["close"]
    if sig["direction"] == "long":
        assert sig["stop"] < close < sig["targets"][0] < sig["targets"][1]
    else:
        assert sig["stop"] > close > sig["targets"][0] > sig["targets"][1]


def test_evaluation_seed_is_deterministic():
    bars = engine.load_bars("data/GOLD_M5.csv", now=None)
    a = SE.run(bars, 200.0, 1.0)
    c = SE.run(bars, 200.0, 1.0)
    assert [t.r for t in a.trades] == [t.r for t in c.trades]
