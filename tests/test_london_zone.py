"""Tests for the research-only London-zone approximation.

Covers DST session boundaries, formation eligibility, the tap ->
confirmation lifecycle and timing, invalidation/expiry/gap fail-closed
behaviour, stop/target/R calculations, non-repainting, and the server
wiring (block present, withheld on stale/no live feed, existing dashboard
untouched). No test here asserts an edge — several assert the opposite:
poor plans are rejected and the feature stays research-only.
"""
from datetime import datetime, timedelta

import pytest

from gold_bot import london_zone as lz

START = datetime(2026, 1, 15, 8, 0)          # Thursday, London = GMT in Jan


def _bar(stamp, o, h, low, c, spread=0.3):
    return {"time": stamp, "open": float(o), "high": float(h),
            "low": float(low), "close": float(c), "volume": 100.0,
            "spread": float(spread)}


def _flat(i, spread=0.3, start=START):
    return _bar(start + timedelta(minutes=5 * i), 4000, 4001, 3999, 4000, spread)


# --------------------------------------------------------------- sessions/DST

def test_spring_forward_moves_london_open_forward_in_utc():
    before = datetime(2026, 3, 28, 12, 0)     # Sat, GMT: open 08:00 UTC
    after = datetime(2026, 3, 29, 12, 0)      # Sun, clocks forward: 07:00 UTC
    assert lz.session_summary(before)["start_utc"] == "2026-03-28T08:00:00"
    assert lz.session_summary(after)["start_utc"] == "2026-03-29T07:00:00"
    assert lz.in_session(datetime(2026, 3, 29, 6, 55)) is False
    assert lz.in_session(datetime(2026, 3, 29, 7, 0)) is True
    assert lz.in_session(datetime(2026, 3, 29, 15, 55)) is True
    assert lz.in_session(datetime(2026, 3, 29, 16, 0)) is False


def test_autumn_fallback_moves_london_open_back_in_utc():
    before = datetime(2026, 10, 24, 12, 0)    # Sat, BST: open 07:00 UTC
    after = datetime(2026, 10, 25, 12, 0)     # Sun, clocks back: 08:00 UTC
    assert lz.session_summary(before)["start_utc"] == "2026-10-24T07:00:00"
    assert lz.session_summary(after)["start_utc"] == "2026-10-25T08:00:00"
    assert lz.in_session(datetime(2026, 10, 25, 7, 0)) is False
    assert lz.in_session(datetime(2026, 10, 25, 8, 0)) is True
    assert lz.in_session(datetime(2026, 10, 25, 16, 55)) is True
    assert lz.in_session(datetime(2026, 10, 25, 17, 0)) is False


def test_winter_and_summer_offsets():
    assert lz.session_summary(datetime(2026, 1, 15, 12, 0))["start_utc"] \
        == "2026-01-15T08:00:00"
    assert lz.session_summary(datetime(2026, 7, 15, 12, 0))["start_utc"] \
        == "2026-07-15T07:00:00"


def test_custom_window_is_explicit_and_overnight_is_rejected():
    cfg = lz.LondonZoneConfig(session_start_minute=9 * 60 + 30,
                              session_end_minute=11 * 60)
    # 09:30 BST = 08:30 UTC; 11:00 BST = 10:00 UTC.
    assert lz.session_summary(datetime(2026, 7, 15, 12, 0), cfg)["start_utc"] \
        == "2026-07-15T08:30:00"
    assert lz.in_session(datetime(2026, 7, 15, 8, 30), cfg) is True
    assert lz.in_session(datetime(2026, 7, 15, 10, 0), cfg) is False
    assert cfg.session_start_label == "09:30" and cfg.session_end_label == "11:00"
    restr = dict(session_start_minute=17 * 60, session_end_minute=8 * 60)
    with pytest.raises(ValueError):
        lz.LondonZoneConfig(**restr)


def test_config_from_env_kill_switch_custom_window_and_malformed_fails_closed(monkeypatch):
    monkeypatch.setenv("GOLD_LONDON_ZONE", "0")
    assert lz.config_from_env().enabled is False
    monkeypatch.setenv("GOLD_LONDON_ZONE", "1")
    monkeypatch.setenv("GOLD_LONDON_SESSION_START", "07:15")
    monkeypatch.setenv("GOLD_LONDON_SESSION_END", "12:30")
    cfg = lz.config_from_env()
    assert (cfg.session_start_label, cfg.session_end_label) == ("07:15", "12:30")
    monkeypatch.setenv("GOLD_LONDON_SESSION_START", "8am")
    cfg = lz.config_from_env()
    assert cfg.enabled is False and cfg.config_error


# ------------------------------------------------------------ walker helpers

def _walker_bars(extra):
    bars = [_flat(i) for i in range(5)]
    bars.append(_bar(START + timedelta(minutes=25), 4012, 4020, 4010, 4015))
    t = START + timedelta(minutes=30)
    for candle in extra:
        bars.append(_bar(t, *candle))
        t += timedelta(minutes=5)
    return bars


def _candidate(**over):
    cand = {"id": "test", "side": "bullish", "lo": 4000.0, "hi": 4005.0,
            "origin_index": 4, "formed_index": 5, "eligible": True,
            "eligibility_reasons": []}
    cand.update(over)
    return cand


TAP = (4012, 4013, 4004, 4006)                 # overlaps, closes above lo
CONFIRM = (4007, 4025, 4004, 4020)             # bullish, > zone & prev high, touches


def test_no_tap_without_closed_overlap():
    bars = _walker_bars([(4020, 4021, 4006, 4015)])     # low stays above zone
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["state"] == lz.CANDIDATE
    assert out["tapped_at"] is None and out["checks"]["tapped_closed_overlap"] is False


def test_tap_bar_itself_cannot_confirm():
    # This bar overlaps the zone AND closes bullish above it and above the
    # formation bar's high — but it *is* the tap, so no confirmation yet.
    bars = _walker_bars([(4004, 4025, 4003, 4022)])
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["state"] == lz.TAPPED
    assert out["confirmed_at"] is None
    assert out["checks"]["tap_before_confirmation"] is False
    assert out["plan"] is None


def test_confirmation_needs_later_bullish_close_above_zone_and_prev_high():
    bars = _walker_bars([TAP,
                         (4007, 4014, 4004, 4012),   # above zone, not prev high (4013)
                         CONFIRM])
    mid = lz.walk_candidate(bars, _candidate(), 7)
    assert mid["state"] == lz.TAPPED
    assert mid["checks"]["closes_above_zone"] is True
    assert mid["checks"]["closes_above_prev_high"] is False
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["confirmed_at"] == bars[-1]["time"].isoformat()
    assert out["state"] == lz.REJECTED_PLAN      # no resistance in flat bars
    for key in ("bullish_confirmation", "closes_above_zone",
                "closes_above_prev_high", "confirmation_touches_zone",
                "tap_before_confirmation"):
        assert out["checks"][key] is True


def test_bearish_and_non_touching_candles_do_not_confirm():
    bars = _walker_bars([TAP, (4025, 4026, 4020, 4022)])   # bearish, no zone touch
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["state"] == lz.TAPPED and out["confirmed_at"] is None
    assert out["checks"]["bullish_confirmation"] is False

    bars = _walker_bars([TAP, (4007, 4025, 4006, 4020)])   # low never reaches zone
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["state"] == lz.TAPPED
    assert out["checks"]["confirmation_touches_zone"] is False


def test_close_below_zone_low_invalidates_before_and_after_tap():
    bars = _walker_bars([(4010, 4011, 3995, 3999)])        # through the low
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["state"] == lz.INVALIDATED and out["tapped_at"] is None

    bars = _walker_bars([TAP, (4006, 4007, 3995, 3998)])
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["state"] == lz.INVALIDATED
    assert out["tapped_at"] is not None and out["confirmed_at"] is None


def test_wick_below_zone_close_above_low_taps_without_invalidating():
    bars = _walker_bars([(4010, 4011, 3990, 4002)])
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["state"] == lz.TAPPED and out["invalidated_at"] is None


def test_expiry_at_session_end_and_wait_windows():
    cfg = lz.LondonZoneConfig(session_start_minute=8 * 60,
                              session_end_minute=9 * 60)
    bars = _walker_bars([(4012, 4013, 4010, 4012)] * 8)    # no tap, runs past 09:00
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1, cfg)
    assert out["state"] == lz.EXPIRED and "session ended" in out["terminal_reason"]

    cfg = lz.LondonZoneConfig(max_tap_wait_bars=2)
    bars = _walker_bars([(4012, 4013, 4010, 4012)] * 4)
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1, cfg)
    assert out["state"] == lz.EXPIRED and "no tap within" in out["terminal_reason"]

    cfg = lz.LondonZoneConfig(confirm_window_bars=1)
    bars = _walker_bars([TAP, (4012, 4013, 4010, 4012), (4012, 4013, 4010, 4012)])
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1, cfg)
    assert out["state"] == lz.EXPIRED and "no confirmation within" in out["terminal_reason"]


def test_gap_resets_candidate_and_never_confirms_across_it():
    bars = _walker_bars([TAP])
    hole = _bar(bars[-1]["time"] + timedelta(minutes=15), *CONFIRM)  # 2 bars missing
    bars.append(hole)
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["state"] == lz.GAP_RESET
    assert out["confirmed_at"] is None
    assert out["checks"]["contiguous_feed"] is False
    assert "feed gap" in out["terminal_reason"]


def test_first_confirmation_consumes_candidate_even_when_plan_rejected():
    bars = _walker_bars([TAP, CONFIRM, CONFIRM])
    out = lz.walk_candidate(bars, _candidate(), len(bars) - 1)
    assert out["state"] == lz.REJECTED_PLAN
    assert out["confirmed_index"] == 7          # the first qualifying candle


# ----------------------------------------------------------------- plan maths

def _resistance_bars(spike=4100.0):
    bars = [_flat(i) for i in range(30)]
    bars[25] = _bar(bars[25]["time"], 4000, spike, 3999, 4000)
    bars[29] = _bar(bars[29]["time"], 4000, 4001, 3999, 4000)
    return bars


def _confirm_bar(bars, close=4010.0, spread=0.3):
    return _bar(bars[-1]["time"] + timedelta(minutes=5),
                close - 5, close + 2, close - 6, close, spread)


def test_next_resistance_needs_a_confirmed_pivot():
    bars = _resistance_bars()
    assert lz.next_confirmed_resistance(bars, 27, 4005.0) is None          # +2 bars
    found = lz.next_confirmed_resistance(bars, 28, 4005.0)                 # +3 bars
    assert found["price"] == 4100.0
    assert lz.next_confirmed_resistance(bars, 29, 4100.0) is None          # not above


def test_build_plan_valid_levels_and_costs():
    bars = _resistance_bars()
    bars.append(_confirm_bar(bars))
    plan = lz.build_plan(bars, 4000.0, 4005.0, 30)
    assert plan["valid"] is True and plan["reject_reasons"] == []
    assert plan["entry"] == 4010.20                       # 4010 + 0.30/2 + 0.05
    assert plan["stop"] < 4000.0                          # below the zone low
    assert plan["stop_buffer"] > 0 and "zone low" in plan["stop_basis"]
    assert plan["target"] == 4100.0                       # confirmed resistance
    assert plan["risk"] == round(plan["entry"] - plan["stop"], 2)
    assert plan["rr"] >= 1.2


def test_build_plan_spread_floor_and_custom_slippage():
    bars = _resistance_bars()
    bars.append(_confirm_bar(bars, spread=0.0))
    cfg = lz.LondonZoneConfig(entry_slippage=0.20, min_assumed_spread=0.30)
    plan = lz.build_plan(bars, 4000.0, 4005.0, 30, cfg)
    assert plan["assumed_spread"] == 0.30                 # floor, not the zero
    assert plan["entry"] == 4010.35                       # +0.15 + 0.20


def test_build_plan_rejects_when_no_resistance_and_invents_nothing():
    bars = [_flat(i) for i in range(30)]
    bars.append(_confirm_bar(bars))
    plan = lz.build_plan(bars, 4000.0, 4005.0, 30)
    assert plan["target"] is None and plan["valid"] is False
    assert any("no target is invented" in r for r in plan["reject_reasons"])


def test_build_plan_rejects_inadequate_risk_reward():
    bars = _resistance_bars(spike=4020.0)
    bars.append(_confirm_bar(bars))
    plan = lz.build_plan(bars, 4000.0, 4005.0, 30)
    assert plan["target"] == 4020.0 and plan["valid"] is False
    assert any("reward/risk" in r for r in plan["reject_reasons"])


def test_build_plan_rejects_oversized_risk():
    bars = _resistance_bars()
    bars.append(_confirm_bar(bars))
    plan = lz.build_plan(bars, 3900.0, 4005.0, 30)        # stop ~110 below entry
    assert plan["valid"] is False
    assert any("exceeds" in r for r in plan["reject_reasons"])


def test_valid_confirmation_then_post_confirmation_invalidation():
    bars = _resistance_bars()
    bars.append(_bar(bars[-1]["time"] + timedelta(minutes=5),
                     4010, 4016, 4004, 4015))             # confirm index 30
    cand = _candidate(lo=4000.0, hi=4005.0, formed_index=28)
    bars[29] = _bar(bars[29]["time"], 4010, 4011, 4004, 4006)   # tap before it
    ok = lz.walk_candidate(bars, cand, 30)
    assert ok["state"] == lz.CONFIRMED and ok["plan"]["valid"] is True
    bars.append(_bar(bars[-1]["time"] + timedelta(minutes=5),
                     4010, 4011, 3990, 3995))             # closes below zone low
    dead = lz.walk_candidate(bars, cand, 31)
    assert dead["state"] == lz.INVALIDATED
    assert dead.get("invalidated_after_confirmation") is True
    assert dead["plan"]["valid"] is True                  # historical plan frozen


# ---------------------------------------------------- formation (integration)

WARM = 50
PATH = [4000, 4003, 4006, 4009, 4012, 4015, 4018, 4020,
        4017, 4014, 4011, 4008, 4005, 4002, 4001, 4000,
        4003, 4006, 4008, 4010, 4011, 4012,
        4010, 4008, 4006, 4005, 4004, 4005, 4006, 4007, 4008]
FORMED_START = datetime(2026, 1, 15, 7, 0)      # 07:00 GMT; formation 13:50 GMT


def _formed_bars():
    rows = []
    previous = 4000.0
    stamp = FORMED_START
    for i in range(WARM):
        close = 4000 + (0.4 if i % 2 else -0.4)
        rows.append(_bar(stamp, previous, max(previous, close) + 0.5,
                         min(previous, close) - 0.5, close))
        stamp += timedelta(minutes=5)
        previous = close
    for close in PATH:
        rows.append(_bar(stamp, previous, max(previous, close) + 0.5,
                         min(previous, close) - 0.5, close))
        stamp += timedelta(minutes=5)
        previous = close
    rows.append(_bar(stamp, 4008, 4009, 3999, 4007))     # origin (sweep candle)
    stamp += timedelta(minutes=5)
    rows.append(_bar(stamp, 4011, 4026, 4011, 4023))     # displacement break
    return rows


def _append(bars, candle):
    return bars + [_bar(bars[-1]["time"] + timedelta(minutes=5), *candle)]


def test_formation_finds_bullish_london_candidate_and_stays_unconfirmed():
    bars = _formed_bars()
    formed = len(bars) - 1
    cands = lz.formation_candidates(bars, formed)
    assert len(cands) == 1
    cand = cands[0]
    assert (cand["lo"], cand["hi"]) == (3999.0, 4009.0)
    assert cand["eligible"] is True and cand["break_kind"] in ("bos", "choch")
    ev = lz.evaluate(bars, formed)
    assert ev["state"] == lz.CANDIDATE and ev["plan"] is None
    assert ev["research_only"] is True and ev["alerts"]["telegram"] is False


def test_evaluate_lifecycle_tap_then_rejected_plan_no_signal_early():
    bars = _formed_bars()
    formed = len(bars) - 1
    bars = _append(bars, (4015, 4016, 4005, 4008))       # tap
    ev = lz.evaluate(bars, len(bars) - 1)
    assert ev["state"] == lz.TAPPED and ev["plan"] is None
    bars = _append(bars, (4007, 4025, 4006, 4020))       # confirmation candle
    ev = lz.evaluate(bars, len(bars) - 1)
    assert ev["state"] == lz.REJECTED_PLAN               # target only 4020.5
    assert ev["candidate"]["confirmed_at"] == bars[-1]["time"].isoformat()
    assert ev["plan"]["valid"] is False
    assert any("reward/risk" in m for m in ev["missing"])
    # Anchoring: the answer at the formation bar does not change with later bars.
    assert lz.evaluate(bars, formed)["state"] == lz.CANDIDATE


def test_evaluate_is_anchored_against_mutated_future():
    bars = _formed_bars()
    formed = len(bars) - 1
    bars = _append(bars, (4015, 4016, 4005, 4008))
    before = lz.evaluate(bars, formed)
    for bar in bars[formed + 1:]:
        bar["high"], bar["low"], bar["close"] = 9999.0, 1.0, 9999.0
    assert lz.evaluate(bars, formed) == before


def test_evaluate_fails_closed_stale_disabled_and_outside_session():
    bars = _formed_bars()
    formed = len(bars) - 1
    stale = lz.evaluate(bars, formed, feed_fresh=False)
    assert stale["ready"] is False and stale["state"] == lz.STALE
    assert stale["candidates"] == [] and stale["candidate"] is None
    off = lz.evaluate(bars, formed, lz.LondonZoneConfig(enabled=False))
    assert off["state"] == lz.DISABLED and off["ready"] is False
    early = lz.evaluate(bars, 0)
    assert early["candidate"] is None and early["state"] == "NO_SESSION"
    empty = lz.evaluate([], 0)
    assert empty["ready"] is False and empty["candidate"] is None


# ---------------------------------------------------------------- server wire

def test_server_consensus_carries_fail_closed_london_zone(tmp_path):
    from gold_bot import server

    csv_path = tmp_path / "bars.csv"
    rows = ["time,open,high,low,close,tick_volume,spread"]
    t0 = datetime(2026, 8, 24, 9, 30)
    for i in range(60):
        t = t0 + timedelta(minutes=5 * i)
        rows.append(f"{t:%Y-%m-%d %H:%M:%S},4000,4001,3999,4000,100,30")
    csv_path.write_text("\n".join(rows) + "\n")
    desk = server.Desk(str(csv_path), 200.0, 1.0, autorun=False)
    try:
        out = desk.consensus()                            # no live bars yet
        assert out["london_zone"]["ready"] is False
        assert out["london_zone"]["state"] == lz.DISABLED
        assert out["london_zone"]["candidate"] is None
        assert "choch" in out                             # existing block intact

        start = datetime(2025, 1, 2, 9, 30, tzinfo=__import__("datetime").timezone.utc)
        payload_rows = []
        close = 4000.0
        for i in range(80):
            stamp = start + timedelta(minutes=5 * i)
            close = 4000 + i * 0.2
            payload_rows.append({
                "time_server_epoch": int((stamp + timedelta(minutes=120)).timestamp()),
                "open": close - 0.05, "high": close + 0.25,
                "low": close - 0.2, "close": close,
                "tick_volume": 100 + i, "spread_points": 15})
        now_epoch = int(datetime.now(__import__("datetime").timezone.utc).timestamp())
        desk.ingest_live_mt5({
            "symbol": "GOLD", "timeframe": "M5", "point_size": 0.01,
            "utc_offset_minutes": 120,
            "quote_server_epoch": now_epoch + 120 * 60,
            "bid": close - 0.1, "ask": close + 0.1, "bars": payload_rows})
        out = desk.consensus()                            # bars are from 2025: stale
        assert out["london_zone"]["ready"] is False
        assert out["london_zone"]["state"] == lz.STALE
        assert out["london_zone"]["candidate"] is None
        assert out["ready"] is True                       # consensus itself unaffected
        assert "structure" in out and "choch" in out
    finally:
        desk.close()
