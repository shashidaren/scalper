"""Tests for closed-bar market structure (BOS / CHoCH / sweeps / FVGs)."""
import json
from datetime import datetime, timedelta

from gold_bot import structure


def _bar(t, o, h, l, c, v=100.0):
    return {"time": t, "open": o, "high": h, "low": l, "close": c,
            "volume": v, "spread": 0.3}


def _series(moves, start=4000.0, step=5):
    """Build bars from (open, high, low, close) offsets around a path.

    `moves` is a list of closes; each bar's range is +/-1 around it, and the
    body is open->close so a wide move gives a wide body (displacement).
    """
    t0 = datetime(2026, 8, 24, 9, 30)
    rows = []
    prev = start
    for i, c in enumerate(moves):
        o = prev
        rows.append(_bar(t0 + timedelta(minutes=step * i), o,
                         max(o, c) + 0.5, min(o, c) - 0.5, c))
        prev = c
    return rows


def _zigzag(legs):
    """Expand (target, n_bars) pairs into a bar path, monotone per leg."""
    closes = [4000.0]
    for target, n in legs:
        last = closes[-1]
        for k in range(1, n + 1):
            closes.append(last + (target - last) * k / n)
    return closes


# ------------------------------------------------------------------ pivots

def test_pivot_is_only_known_after_its_confirmation_bars():
    bars = _series(_zigzag([(4010, 4), (3990, 4), (4020, 4)]))
    pivots = structure.swings(bars, strength=2)
    assert pivots, "expected at least one pivot"
    for p in pivots:
        assert p["confirmed_at"] == p["index"] + 2 > p["index"]


def test_read_never_uses_bars_after_the_requested_index():
    bars = _series(_zigzag([(4010, 5), (3985, 5), (4025, 5), (3990, 5)]))
    first = structure.read(bars, 20)
    for b in bars[21:]:
        b["high"], b["low"], b["close"] = 9000, 1, 9000
    assert structure.read(bars, 20) == first


def test_short_history_is_not_forced_into_a_read():
    out = structure.read(_series([4000, 4001, 4002]), 2)
    assert out["ready"] is False and "closed bars" in out["reason"]


# ------------------------------------------------------------------ breaks

def test_close_above_the_last_swing_high_is_a_bos_in_an_up_sequence():
    # up (HH/HL) with 4+ distinct pivots -> pullback -> break above prior high
    bars = _series(_zigzag([(3992, 4), (4010, 4), (4002, 4), (4030, 6), (4015, 4)]))
    out = structure.read(bars, len(bars) - 1)
    assert out["ready"] is True
    assert out["trend"] == "bullish"
    kinds = [e["kind"] for e in out["events"]]
    assert "bos" in kinds
    bos = [e for e in out["events"] if e["kind"] == "bos"][-1]
    assert bos["direction"] == "up" and bos["displacement"] is True


def test_close_above_the_last_swing_high_after_a_down_sequence_is_a_choch():
    # rally, sell-off that breaks structure down, then a reclaim of the high
    bars = _series(_zigzag([(4022, 6), (3990, 6), (4008, 5), (3968, 7), (4030, 10)]))
    out = structure.read(bars, len(bars) - 1)
    kinds = [e["kind"] for e in out["events"]]
    assert "bos" in kinds and "choch" in kinds
    # the down legs were BOS (continuation), the reclaim against them is CHoCH
    sells = [e for e in out["events"] if e["direction"] == "down"]
    assert sells and sells[0]["kind"] == "bos"
    chiral = [e for e in out["events"] if e["kind"] == "choch"]
    assert chiral[-1]["direction"] == "up"


def test_a_wick_through_the_swing_is_not_a_break():
    bars = _series(_zigzag([(3992, 4), (4008, 4), (3996, 4), (4022, 6), (3998, 6), (4012, 5)]))
    top = max(b["high"] for b in bars)
    # a bar whose high clears the swing but which closes back below it
    t = bars[-1]["time"] + timedelta(minutes=5)
    close = top - 2.0
    bars.append(_bar(t, close + 0.2, top + 3.0, close - 0.4, close))
    out = structure.read(bars, len(bars) - 1)
    assert out["ready"] is True
    assert not any(e["index"] == len(bars) - 1 for e in out["events"])
    # ...but it is a sweep of that high, which is the honest label
    assert [s for s in out["sweeps"] if s["index"] == len(bars) - 1]


def test_a_marginal_close_is_a_break_but_is_flagged_as_no_displacement():
    bars = _series(_zigzag([(3992, 4), (4005, 4), (3996, 4), (4010, 5), (3999, 4), (4004, 4)]))
    pivots = structure.swings(bars, structure.DEFAULT_STRENGTH)
    level = [p for p in pivots if p["kind"] == "high"][-1]["price"]
    # tiny body that still closes just above the last confirmed swing high
    t = bars[-1]["time"] + timedelta(minutes=5)
    bars.append(_bar(t, level + 0.05, level + 0.2, level - 0.4, level + 0.1))
    out = structure.read(bars, len(bars) - 1)
    assert out["ready"] is True
    last = out["last_event"]
    assert last is not None and last["level"] == round(level, 2)
    assert last["displacement"] is False


# ------------------------------------------------------------------ sweeps

def test_raid_of_a_swing_low_that_closes_back_inside_is_a_sweep():
    bars = _series(_zigzag([(4010, 4), (3996, 4), (4014, 4), (4000, 6), (4016, 6), (4002, 4)]))
    pivots = structure.swings(bars, structure.DEFAULT_STRENGTH)
    low = [p for p in pivots if p["kind"] == "low"][-1]["price"]
    t = bars[-1]["time"] + timedelta(minutes=5)
    bars.append(_bar(t, bars[-1]["close"], bars[-1]["close"] + 0.4,
                     low - 1.5, bars[-1]["close"] + 0.2))
    out = structure.read(bars, len(bars) - 1)
    assert out["ready"] is True
    sweeps = [s for s in out["sweeps"] if s["kind"] == "sweep_low"]
    assert sweeps and sweeps[-1]["index"] == len(bars) - 1
    assert sweeps[-1]["direction"] == "up"


def test_a_real_break_below_the_low_is_not_reported_as_a_sweep():
    bars = _series(_zigzag([(4010, 4), (3996, 4), (4014, 4), (4000, 6), (4016, 6), (4002, 4)]))
    pivots = structure.swings(bars, structure.DEFAULT_STRENGTH)
    low = [p for p in pivots if p["kind"] == "low"][-1]["price"]
    t = bars[-1]["time"] + timedelta(minutes=5)
    bars.append(_bar(t, bars[-1]["close"], bars[-1]["close"] + 0.4,
                     low - 4.0, low - 3.0))
    out = structure.read(bars, len(bars) - 1)
    assert out["ready"] is True
    assert not [s for s in out["sweeps"] if s["index"] == len(bars) - 1]


# -------------------------------------------------------------- order blocks

def test_order_block_candidate_uses_last_opposing_candle_and_tracks_retest():
    t0 = datetime(2026, 8, 24, 9, 30)
    bars = [_bar(t0 + timedelta(minutes=5 * i), 100, 101, 99, 100)
            for i in range(18)]
    bars[14] = _bar(t0 + timedelta(minutes=70), 100, 101, 98, 99)
    bars[15] = _bar(t0 + timedelta(minutes=75), 99, 104, 98, 103)
    bars[16] = _bar(t0 + timedelta(minutes=80), 100, 100.5, 99, 99.5)
    event = {"index": 15, "direction": "up", "kind": "bos"}

    block = structure.order_blocks(bars, [event], 16)[0]

    assert block["side"] == "bullish"
    assert (block["low"], block["high"]) == (98.0, 101.0)
    assert block["origin_index"] == 14 and block["formed_index"] == 15
    assert block["status"] == "retested" and block["retested_at"]
    assert "descriptive only" in block["detail"]


def test_order_block_invalidates_on_close_through_far_edge():
    t0 = datetime(2026, 8, 24, 9, 30)
    bars = [_bar(t0 + timedelta(minutes=5 * i), 100, 101, 99, 100)
            for i in range(18)]
    bars[14] = _bar(t0 + timedelta(minutes=70), 100, 101, 98, 99)
    bars[15] = _bar(t0 + timedelta(minutes=75), 99, 104, 98, 103)
    bars[17] = _bar(t0 + timedelta(minutes=85), 97, 98, 96, 97)
    block = structure.order_blocks(bars, [
        {"index": 15, "direction": "up", "kind": "choch"}], 17)[0]
    assert block["status"] == "invalidated"
    assert block["invalidated_at"] == bars[17]["time"].isoformat()


def test_structure_read_exposes_order_blocks_from_confirmed_breaks():
    bars = _series(_zigzag([(4022, 6), (3990, 6), (4008, 5), (3968, 7), (4030, 10)]))
    out = structure.read(bars, len(bars) - 1)
    choch = next(e for e in out["events"] if e["kind"] == "choch")
    candidates = [b for b in out["order_blocks"] if b["formed_index"] == choch["index"]]
    assert candidates and candidates[0]["side"] == "bullish"
    assert candidates[0]["break_kind"] == "choch"
    json.dumps(out)


def test_order_block_rejects_small_body_and_missing_opposing_candle():
    t0 = datetime(2026, 8, 24, 9, 30)
    bars = [_bar(t0 + timedelta(minutes=5 * i), 100, 101, 99, 100)
            for i in range(18)]
    bars[15] = _bar(t0 + timedelta(minutes=75), 100, 101, 99, 100.1)
    event = {"index": 15, "direction": "up", "kind": "bos"}
    assert structure.order_blocks(bars, [event], 15) == []
    bars[15] = _bar(t0 + timedelta(minutes=75), 100, 104, 98, 103)
    assert structure.order_blocks(bars, [event], 15) == []


# -------------------------------------------------------------------- FVG

def test_three_bar_imbalance_is_found_and_a_filled_one_is_dropped():
    t0 = datetime(2026, 8, 24, 9, 30)
    bars = [
        _bar(t0, 4000, 4001, 3999, 4000.5),
        _bar(t0 + timedelta(minutes=5), 4000.5, 4010, 4000, 4009),
        _bar(t0 + timedelta(minutes=5 * 2), 4009, 4012, 4006, 4010),
    ]
    gaps = structure.fvgs(bars, 2, atr=4.0)
    assert gaps and gaps[0]["side"] == "bullish"
    assert gaps[0]["lo"] == 4001 and gaps[0]["hi"] == 4006
    # a later bar trading back through the gap fills it
    bars.append(_bar(t0 + timedelta(minutes=15), 4010, 4010, 4000.5, 4003))
    assert structure.fvgs(bars, 3, atr=4.0) == []


def test_microscopic_gaps_are_ignored():
    t0 = datetime(2026, 8, 24, 9, 30)
    bars = [
        _bar(t0, 4000, 4001, 3999, 4000.5),
        _bar(t0 + timedelta(minutes=5), 4000.5, 4003, 4000, 4002),
        _bar(t0 + timedelta(minutes=10), 4002, 4004, 4001.02, 4003),
    ]
    assert structure.fvgs(bars, 2, atr=10.0) == []


def test_structure_read_with_open_fvg_is_json_serializable():
    # Build enough confirmed swings for a full structure read, then add an
    # unfilled bullish gap at the end. FVG timestamps must be API-safe strings.
    bars = _series(_zigzag([
        (4010, 4), (3990, 4), (4020, 4), (3995, 4),
        (4030, 4), (4000, 4), (4040, 5),
    ]))
    t = bars[-1]["time"] + timedelta(minutes=5)
    bars.extend([
        _bar(t, 4040, 4041, 4039, 4040.5),
        _bar(t + timedelta(minutes=5), 4040.5, 4055, 4040.5, 4054),
        _bar(t + timedelta(minutes=10), 4054, 4057, 4048, 4055),
    ])

    result = structure.read(bars, len(bars) - 1)

    assert result["ready"]
    assert result["fvgs"]
    assert isinstance(result["fvgs"][0]["time"], str)
    json.dumps(result)


# ------------------------------------------------------------------- vote

def test_vote_follows_the_current_sequence_and_flags_chop():
    bars = _series(
        _zigzag([(4008, 4), (3990, 5), (4006, 4), (3975, 4), (4010, 6), (3985, 4), (4005, 4)]))
    out = structure.read(bars, len(bars) - 1)
    assert out["ready"] is True
    assert out["vote"] in {"BUY", "SELL", "NEUTRAL"}
    if out["choppy"]:
        assert "choppy" in out["hint"]
    assert set(out["trend"].split()) <= {"bullish", "bearish", "ranging"}


def test_distinct_equal_highs_each_trigger_their_own_structure_break():
    # Two separate swing highs at the exact same price (4020). Breaking the
    # first pivot must not suppress breaking the second distinct pivot.
    t0 = datetime(2026, 1, 15, 10, 0)
    bars = []
    for i in range(30):
        close = 4010.0
        if i in (10, 25):
            close = 4025.0
        bars.append(_bar(t0 + timedelta(minutes=5 * i), 4010.0, max(close, 4012.0), 4008.0, close))
    pivots = [
        {"kind": "high", "index": 3, "confirmed_at": 6, "price": 4020.0},
        {"kind": "low", "index": 4, "confirmed_at": 7, "price": 4000.0},
        {"kind": "high", "index": 15, "confirmed_at": 18, "price": 4020.0},
    ]
    breaks, _ = structure._breaks(bars, pivots, len(bars) - 1, atr=2.0)
    at_4020 = [ev for ev in breaks if ev["level"] == 4020.0]
    assert [ev["index"] for ev in at_4020] == [10, 25]


def test_character_labels_follow_breaks_and_keep_last_change_through_bos():
    bars = _series(_zigzag([(4022, 6), (3990, 6), (4008, 5), (3968, 7), (4030, 10)]))
    out = structure.read(bars, len(bars) - 1)
    ch = out['character']
    assert ch['current'] == out['trend'] == 'bullish'
    assert ch['basis'] == 'break sequence'
    assert ch['last_change']['from'] == 'bearish'
    assert ch['last_change']['to'] == 'bullish'
    assert ch['last_change']['bars_ago'] >= 0
    assert ch['choppy'] == out['choppy']
    assert ch['history'][-1] == ch['last_change']
    assert ch['changes'] == len(ch['history'])
    assert ch['fresh'] is True and ch['stale'] is False
    json.dumps(ch)
    assert structure.read(bars[:32], 31)['character'] == structure.read(bars, 31)['character']


def test_first_break_is_not_a_character_change():
    bars = _series(_zigzag([(3992, 4), (4010, 4), (4002, 4), (4030, 6), (4015, 4)]))
    ch = structure.read(bars, len(bars) - 1)['character']
    assert ch['current'] == 'bullish'
    assert ch['last_change'] is None
