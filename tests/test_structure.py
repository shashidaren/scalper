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
    # up (HH/HL) -> pullback -> break above the prior high
    bars = _series(_zigzag([(4010, 4), (4002, 3), (4030, 6), (4015, 3)]))
    out = structure.read(bars, 16)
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
    bars = _series(_zigzag([(4022, 6), (3998, 6), (4012, 5)]))
    top = max(b["high"] for b in bars)
    # a bar whose high clears the swing but which closes back below it
    t = bars[-1]["time"] + timedelta(minutes=5)
    close = top - 2.0
    bars.append(_bar(t, close + 0.2, top + 3.0, close - 0.4, close))
    out = structure.read(bars, len(bars) - 1)
    assert not any(e["index"] == len(bars) - 1 for e in out["events"])
    # ...but it is a sweep of that high, which is the honest label
    assert [s for s in out["sweeps"] if s["index"] == len(bars) - 1]


def test_a_marginal_close_is_a_break_but_is_flagged_as_no_displacement():
    bars = _series(_zigzag([(4010, 5), (3999, 4), (4004, 3)]))
    level = max(b["high"] for b in bars[:9])
    # tiny body that still closes just above the level
    t = bars[-1]["time"] + timedelta(minutes=5)
    bars.append(_bar(t, level + 0.05, level + 0.2, level - 0.4, level + 0.1))
    out = structure.read(bars, len(bars) - 1)
    last = out["last_event"]
    assert last is not None and last["level"] == round(level, 2)
    assert last["displacement"] is False


# ------------------------------------------------------------------ sweeps

def test_raid_of_a_swing_low_that_closes_back_inside_is_a_sweep():
    bars = _series(_zigzag([(4000, 6), (4016, 6), (4002, 4)]))
    low = min(b["low"] for b in bars[:7])
    t = bars[-1]["time"] + timedelta(minutes=5)
    bars.append(_bar(t, bars[-1]["close"], bars[-1]["close"] + 0.4,
                     low - 1.5, bars[-1]["close"] + 0.2))
    out = structure.read(bars, len(bars) - 1)
    sweeps = [s for s in out["sweeps"] if s["kind"] == "sweep_low"]
    assert sweeps and sweeps[-1]["index"] == len(bars) - 1
    assert sweeps[-1]["direction"] == "up"


def test_a_real_break_below_the_low_is_not_reported_as_a_sweep():
    bars = _series(_zigzag([(4000, 6), (4016, 6), (4002, 4)]))
    low = min(b["low"] for b in bars[:7])
    t = bars[-1]["time"] + timedelta(minutes=5)
    bars.append(_bar(t, bars[-1]["close"], bars[-1]["close"] + 0.4,
                     low - 4.0, low - 3.0))
    out = structure.read(bars, len(bars) - 1)
    assert not [s for s in out["sweeps"] if s["index"] == len(bars) - 1]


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
        _zigzag([(3990, 5), (3975, 4), (4010, 6), (3985, 4), (4005, 4)]))
    out = structure.read(bars, len(bars) - 1)
    assert out["ready"] is True
    assert out["vote"] in {"BUY", "SELL", "NEUTRAL"}
    if out["choppy"]:
        assert "choppy" in out["hint"]
    assert set(out["trend"].split()) <= {"bullish", "bearish", "ranging"}


# -------------------------------------------------------------- character

def test_character_changes_from_bearish_to_bullish_on_a_choch():
    # rally -> sell-off (character bearish) -> reclaim (character changes)
    bars = _series(_zigzag([(4022, 6), (3990, 6), (4008, 5), (3968, 7), (4030, 10)]))
    out = structure.read(bars, len(bars) - 1)
    ch = out["character"]
    assert ch["current"] == "bullish"
    assert ch["changes"] >= 1
    last = ch["last_change"]
    assert last["from"] == "bearish" and last["to"] == "bullish"
    assert last["kind"] == "choch"
    assert last["direction"] == "up"
    assert last["displacement"] is True


def test_a_bos_continues_the_character_and_is_not_a_change():
    # up (HH/HL) -> pullback -> break above the prior high is continuation
    bars = _series(_zigzag([(4010, 4), (4002, 3), (4030, 6), (4015, 3)]))
    out = structure.read(bars, 16)
    assert out["last_event"]["kind"] == "bos"
    assert out["character"]["changes"] == 0
    assert out["character"]["current"] == "bullish"


def test_character_history_records_the_transitions_newest_last():
    bars = _series(_zigzag([(4022, 6), (3990, 6), (4008, 5), (3968, 7), (4030, 10)]))
    out = structure.read(bars, len(bars) - 1)
    hist = out["character"]["history"]
    assert hist
    for entry in hist:
        assert entry["from"] in structure.CHARACTERS
        assert entry["to"] in structure.CHARACTERS
        assert entry["from"] != entry["to"]
        assert entry["kind"] == "choch"
    # newest last, and the last history entry matches last_change
    times = [h["time"] for h in hist]
    assert times == sorted(times)
    assert hist[-1]["to"] == out["character"]["last_change"]["to"]


def test_an_old_character_change_is_marked_stale_not_fresh():
    bars = _series(_zigzag([(4022, 6), (3990, 6), (4008, 5), (3968, 7), (4030, 10)]))
    # read far enough past the change that it is no longer fresh
    out = structure.read(bars, len(bars) - 1)
    ch = out["character"]
    if ch["last_change"]["bars_ago"] > structure.CHARACTER_AGE_BARS:
        assert ch["fresh"] is False
        assert ch["stale"] is True
        assert "background" in out["hint"]
    else:
        assert ch["fresh"] is True
        assert ch["stale"] is False


def test_character_read_helper_returns_just_the_character_state():
    bars = _series(_zigzag([(4022, 6), (3990, 6), (4008, 5), (3968, 7), (4030, 10)]))
    full = structure.read(bars, len(bars) - 1)
    only = structure.character(bars, len(bars) - 1)
    assert only == full["character"]
    # the helper keeps the same not-ready contract
    short = structure.character(_series([4000, 4001, 4002]), 2)
    assert short["ready"] is False and "closed bars" in short["reason"]


def test_character_is_json_serialisable_and_uses_only_known_vocabulary():
    bars = _series(_zigzag([(4022, 6), (3990, 6), (4008, 5), (3968, 7), (4030, 10)]))
    out = structure.read(bars, len(bars) - 1)
    json.dumps(out)
    ch = out["character"]
    assert ch["current"] in structure.CHARACTERS
    assert ch["trend"] in structure.CHARACTERS

