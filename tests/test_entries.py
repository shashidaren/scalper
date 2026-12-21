from datetime import datetime

from gold_bot import entries, engine


def _walk(n=250, start=4000.0):
    """Synthetic bars: gentle trend + a bit of shape so setups can form."""
    bars, price = [], start
    for i in range(n):
        drift = 0.15 if i > n // 3 else -0.05
        o = price
        c = o + drift + ((i * 13) % 7 - 3) * 0.2
        h = max(o, c) + 0.6 + ((i * 5) % 3) * 0.2
        l = min(o, c) - 0.6 - ((i * 11) % 3) * 0.2
        v = 100 + ((i * 17) % 5) * 20 + (300 if i % 40 == 0 else 0)
        bars.append({"time": datetime(2026, 8, 24, 0, 0).replace(
            minute=i % 60, hour=8 + i // 60),
            "open": round(o, 2), "high": round(h, 2),
            "low": round(l, 2), "close": round(c, 2), "volume": float(v)})
        price = c
    return bars


def test_signals_have_valid_geometry():
    bars = _walk()
    sigs = entries.evaluate_window(bars)
    assert sigs, "expected signals on synthetic data"
    for s in sigs:
        risk = abs(s["entry"] - s["stop"])
        assert risk > 0
        if s["direction"] == "long":
            assert s["stop"] < s["entry"] < s["targets"][0] < s["targets"][1]
        else:
            assert s["stop"] > s["entry"] > s["targets"][0] > s["targets"][1]
        assert 40 <= s["confidence"] <= 92
        assert s["reasons"]
        assert s["rr"] > 0


def test_signals_on_real_data():
    bars = engine.load_bars()
    sigs = entries.evaluate_window(bars, start=len(bars) - 1200)
    kinds = {s["kind"] for s in sigs}
    assert len(sigs) >= 10, "entry engine should find setups in real data"
    assert kinds <= {"value_breakout", "poc_pullback", "vwap_reclaim",
                     "climax_reversal", "value_reversion"}


def test_dedupe_keeps_strongest():
    bars = _walk()
    sigs = entries.evaluate_window(bars)
    for a, b in zip(sigs, sigs[1:]):
        if a["kind"] == b["kind"] and a["direction"] == b["direction"]:
            assert b["bar"] - a["bar"] > 3


def test_warmup_is_silent():
    bars = _walk(45)
    assert entries.signals_at(bars, 5) == []


def test_position_size():
    assert entries.position_size(10_000, 1.0, 5.0) == 20.0   # $100 / $5
    assert entries.position_size(10_000, 1.0, 0.0) == 0.0
    # CORRECTED 2026-12-08: $100 x 1% / $90 = 0.011 oz. The old code returned
    # the 0.1 oz venue floor here, which risks $9 = 9% — 9x the plan. The
    # honest answer is no position (0.0); the engine then refuses to trade.
    assert entries.position_size(100, 1.0, 90.0) == 0.0
    assert entries.position_size(200, 1.0, 20.0) == 0.1      # just reachable


def test_short_poc_pullback_uses_vah_for_gate_and_stop(monkeypatch):
    # Controlled downtrend where close (102) is between VAL (95) and VAH (105),
    # tagging POC (103) and rejecting downward.
    bars = _walk(60, start=120.0)
    for idx, b in enumerate(bars):
        b.update(open=110.0 - idx * 0.1, high=111.0 - idx * 0.1,
                 low=109.0 - idx * 0.1, close=109.5 - idx * 0.1, volume=100.0)
    bars[-1].update(open=103.5, high=104.0, low=101.5, close=102.0, volume=150.0)
    monkeypatch.setattr(entries.levels, "profile", lambda _w: {
        "poc": 103.0, "vah": 105.0, "val": 95.0, "hvn": [], "lvn": []})
    monkeypatch.setattr(entries, "_vwap_pair", lambda _b, _i: (100.0, 100.0))

    sigs = entries.signals_at(bars, len(bars) - 1)
    short_pb = [s for s in sigs if s["kind"] == "poc_pullback" and s["direction"] == "short"]
    assert short_pb, "expected short poc_pullback when close rejects POC below VAH"
    assert short_pb[0]["stop"] > 105.0  # anchored above VAH (105), not VAL (95)
