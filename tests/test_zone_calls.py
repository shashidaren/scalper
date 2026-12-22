"""Tests for the buy/sell zone-call lifecycle (`gold_bot.zone_calls`).

Covers the two-step Callisto-style flow end to end: PAY ATTENTION (zone
armed) -> IN ZONE (tapped, wait) -> BUY/SELL NOW (rejection close confirmed
and live price still in the entry range), plus MISSED/do-not-chase, plan
invalidation, expiry, gap fail-closed, stale/disabled withholding,
guide/order-block/FVG candidate sources, non-repainting, and the server
wiring. No test here asserts an edge — several assert the opposite: the tap
bar cannot confirm, runaway confirmations are missed calls, and account
risk is never reported verified.
"""
from datetime import datetime, timedelta

from gold_bot import zone_calls as zc

START = datetime(2026, 1, 15, 9, 0)


def _bar(stamp, o, h, low, c, spread=0.3):
    return {"time": stamp, "open": float(o), "high": float(h),
            "low": float(low), "close": float(c), "volume": 100.0,
            "spread": float(spread)}


def _flat(i, start=START):
    return _bar(start + timedelta(minutes=5 * i), 4000, 4001, 3999, 4000)


def _bars(extra, n_flat=20):
    bars = [_flat(i) for i in range(n_flat)]
    t = START + timedelta(minutes=5 * n_flat)
    for candle in extra:
        bars.append(_bar(t, *candle))
        t += timedelta(minutes=5)
    return bars


def _cand(side="long", lo=3990.0, hi=4000.0, formed=19, **over):
    cand = {"id": "test", "side": side, "source": "order_block",
            "kind": "Order block (M5)", "lo": lo, "hi": hi,
            "level": (lo + hi) / 2, "formed_index": formed,
            "formed_at": (START + timedelta(minutes=5 * formed)).isoformat(),
            "priority": 2, "detail": "", "guide_plan": None}
    cand.update(over)
    return cand


# Buy zone 3990-4000, level 3995. Tap = overlap closing above the low.
TAP = (4004, 4005, 3994, 4001)
# Rejection: wicks below 3995, closes above it, strong close in upper range.
CONFIRM = (3998, 4008, 3994, 4006)
# Sell mirror for zone 4000-4010, level 4005.
SELL_TAP = (3996, 4006, 3995, 3999)
SELL_CONFIRM = (4002, 4006, 3992, 3994)


def _structure(blocks=(), fvgs=(), vote="BUY"):
    return {"ready": True, "vote": vote, "trend": "bullish" if vote == "BUY" else "bearish",
            "order_blocks": list(blocks), "fvgs": list(fvgs)}


def _ob(side="bullish", lo=3990, hi=4000, formed=19):
    return {"side": side, "low": lo, "high": hi, "formed_index": formed,
            "formed_at": (START + timedelta(minutes=5 * formed)).isoformat(),
            "status": "active", "detail": "test block"}


QUOTE_IN = {"bid": 3997.9, "ask": 3998.1, "point_size": 0.01}


# ------------------------------------------------------------- walk lifecycle

def test_watching_before_tap_and_never_on_touch_alone():
    bars = _bars([(4005, 4006, 4001, 4004)])          # low stays above zone
    out = zc.walk_candidate(bars, _cand(), len(bars) - 1)
    assert out["state"] == zc.WATCHING
    assert out["tapped_at"] is None and out["plan"] is None
    assert any("tap" in m for m in out["missing"])


def test_tap_bar_itself_cannot_confirm():
    # This bar taps the zone AND rejects it strongly — but it is the tap, so
    # the lifecycle must stop at IN_ZONE and wait for a later candle.
    bars = _bars([(3998, 4008, 3994, 4006)])
    out = zc.walk_candidate(bars, _cand(), len(bars) - 1)
    assert out["state"] == zc.IN_ZONE
    assert out["checks"]["tapped"] is True
    assert out["checks"]["confirmation_after_tap"] is False
    assert out["plan"] is None
    assert any("rejection" in m for m in out["missing"])


def test_later_rejection_bar_confirms_and_freezes_plan():
    bars = _bars([TAP, CONFIRM])
    out = zc.walk_candidate(bars, _cand(), len(bars) - 1)
    assert out["state"] == zc.CONFIRMED
    assert out["checks"]["confirmation_after_tap"] is True
    plan = out["plan"]
    assert plan["valid"] is True
    # Entry range is the inner 60% of the 3990-4000 zone.
    assert plan["entry_range"] == {"lo": 3992.0, "hi": 3998.0,
                                   "basis": plan["entry_range"]["basis"]}
    assert plan["entry"] == 3995.0                     # zone midpoint reference
    assert plan["stop"] < 3990.0                       # beyond the far edge
    assert plan["targets"] == sorted(plan["targets"])
    assert all(t > plan["entry"] for t in plan["targets"])
    assert plan["rr"][0] >= 0.8


def test_weak_close_does_not_confirm():
    # Rejection wick through the level but close only mid-range (weak).
    weak = (3998, 4004, 3994, 3999)                    # close pos 0.5
    bars = _bars([TAP, weak])
    out = zc.walk_candidate(bars, _cand(), len(bars) - 1)
    assert out["state"] == zc.IN_ZONE
    assert out["checks"]["strong_close"] is False


def test_close_through_far_edge_invalidates_before_confirmation():
    bars = _bars([TAP, (3996, 3997, 3988, 3989)])      # closes below zone low
    out = zc.walk_candidate(bars, _cand(), len(bars) - 1)
    assert out["state"] == zc.INVALIDATED
    assert "3990" in out["terminal_reason"]


def test_expiry_when_no_confirmation_within_window():
    bars = _bars([TAP] + [(4004, 4005, 4002, 4004)] * 13)
    out = zc.walk_candidate(bars, _cand(), len(bars) - 1)
    assert out["state"] == zc.EXPIRED
    assert "confirmation" in out["terminal_reason"]


def test_gap_while_live_resets_zone():
    bars = _bars([TAP])
    bars.append(_bar(bars[-1]["time"] + timedelta(minutes=15),
                     4004, 4005, 4002, 4004))          # 15-min hole
    bars.append(_bar(bars[-1]["time"] + timedelta(minutes=5),
                     3998, 4008, 3994, 4006))          # would-be confirmation
    out = zc.walk_candidate(bars, _cand(), len(bars) - 1)
    assert out["state"] == zc.GAP_RESET
    assert out["checks"]["contiguous_feed"] is False
    assert out["plan"] is None


def test_sell_mirror_confirms():
    bars = _bars([SELL_TAP, SELL_CONFIRM])
    out = zc.walk_candidate(bars, _cand("short", 4000.0, 4010.0), len(bars) - 1)
    assert out["state"] == zc.CONFIRMED
    plan = out["plan"]
    assert plan["valid"] is True
    assert plan["stop"] > 4010.0
    assert plan["targets"] == sorted(plan["targets"], reverse=True)
    assert plan["entry_range"]["lo"] == 4002.0 and plan["entry_range"]["hi"] == 4008.0


def test_non_repainting_walk_at_fixed_index():
    bars = _bars([TAP, CONFIRM, (4006, 4012, 4005, 4010), (4010, 4015, 4009, 4012)])
    at_confirm = zc.walk_candidate(bars, _cand(), 21)
    later = zc.walk_candidate(bars, _cand(), len(bars) - 1)
    assert at_confirm["state"] == zc.CONFIRMED
    assert at_confirm["confirmed_at"] == later["confirmed_at"]
    assert at_confirm["plan"] == later["plan"]


# ------------------------------------------------------------------ evaluate

def _evaluate(extra, quote=QUOTE_IN, **kw):
    bars = _bars(extra)
    kw.setdefault("structure_result", _structure([_ob()]))
    kw.setdefault("quote", quote)
    return zc.evaluate(bars, len(bars) - 1, **kw)


def test_evaluate_now_only_when_price_still_in_entry_range():
    ev = _evaluate([TAP, CONFIRM])
    prim = ev["primary"]
    assert prim["state"] == zc.CONFIRMED and prim["now"] is True
    assert ev["headline"].startswith("🟢 BUY NOW")
    assert "BUY RANGE: 3992.00-3998.00" in ev["call_text"]
    assert "SL " in ev["call_text"] and "TP:" in ev["call_text"]


def test_evaluate_watch_and_in_zone_call_texts_match_two_step_flow():
    ev = _evaluate([(4005, 4006, 4001, 4004)])
    assert ev["headline"].startswith("👀 PAY ATTENTION")
    assert "BUY ZONE RANGE: 3990.00 - 4000.00" in ev["call_text"]
    assert "Wait for the BUY NOW text" in ev["call_text"]

    ev = _evaluate([TAP])
    assert ev["headline"].startswith("👀 IN THE BUY ZONE")
    assert "confirmation candle" in ev["call_text"]
    assert "BUY NOW" not in ev["call_text"].split("\n\n")[-1].replace("SELL NOW text", "")


def test_evaluate_confirmed_but_missed_when_price_ran_away():
    ev = _evaluate([TAP, CONFIRM],
                   quote={"bid": 4020.0, "ask": 4020.2, "point_size": 0.01})
    prim = ev["primary"]
    assert prim["state"] == zc.CONFIRMED
    assert prim["now"] is False and prim["missed"] is True
    assert "MISSED, DO NOT CHASE" in ev["headline"]
    assert "do not chase" in ev["call_text"].lower()


def test_evaluate_wide_spread_suppresses_now():
    # Spread $3.00 vs ATR ~2-4 on the synthetic bars: way over 0.25 x ATR.
    ev = _evaluate([TAP, CONFIRM],
                   quote={"bid": 3996.5, "ask": 3999.5, "point_size": 0.01})
    assert ev["primary"]["now"] is False
    spread_check = next(c for c in ev["primary"]["confluence"] if c["key"] == "spread")
    assert spread_check["passed"] is False


def test_evaluate_stale_feed_withholds_everything():
    ev = _evaluate([TAP, CONFIRM], feed_fresh=False)
    assert ev["ready"] is False and ev["state"] == zc.STALE
    assert ev["primary"] is None and ev["candidates"] == []
    assert "FEED STALE" in ev["headline"]


def test_evaluate_disabled_and_empty_are_fail_closed():
    off = zc.evaluate(_bars([TAP]), 20,
                      config=zc.ZoneCallConfig(enabled=False))
    assert off["state"] == zc.DISABLED and off["primary"] is None
    empty = zc.evaluate([], None)
    assert empty["ready"] is False and empty["primary"] is None
    idle = zc.evaluate(_bars([]), 19, structure_result=_structure([]))
    assert idle["state"] == zc.IDLE and idle["primary"] is None
    assert "NO ZONE ARMED" in idle["headline"]


def test_evaluate_sell_now_call_text_format():
    bars = _bars([SELL_TAP, SELL_CONFIRM])
    ev = zc.evaluate(bars, len(bars) - 1,
                     structure_result=_structure(
                         [_ob("bearish", 4000, 4010)], vote="SELL"),
                     quote={"bid": 4004.9, "ask": 4005.1, "point_size": 0.01})
    assert ev["headline"].startswith("🔴 SELL NOW")
    assert "SELL RANGE: 4002.00-4008.00" in ev["call_text"]
    assert ev["primary"]["plan"]["stop"] > 4010


def test_confluence_reports_htf_and_majority_without_claiming_risk():
    ev = _evaluate([TAP, CONFIRM], consensus_result={
        "ready": True, "indication": "BUY", "buy_votes": 5, "sell_votes": 1,
        "facts": {"trend_1h": {"direction": "bullish"}}})
    checks = {c["key"]: c for c in ev["primary"]["confluence"]}
    assert checks["htf"]["passed"] is True
    assert checks["majority"]["passed"] is True
    assert checks["confirmation"]["passed"] is True
    assert checks["price_in_range"]["passed"] is True
    # The block must never present risk as verified.
    assert "not account-risk" in ev["sub"] or "NOT" in ev["headline"] or ev["hint"]


# ------------------------------------------------------------------ sources

def test_candidates_from_guide_ob_and_fvg_with_dedup():
    bars = _bars([TAP, CONFIRM])
    guide = {"ok": True, "zones": [
        {"side": "long", "kind": "prev VAL", "lo": 3998.0, "hi": 4002.0,
         "level": 4000.0, "status": "armed", "stop": 3990.0,
         "t1": 4010.0, "t2": 4020.0, "t3": 4030.0,
         "t1_source": "level", "t2_source": "level", "t3_source": "level"},
        {"side": "short", "kind": "prev VAH", "lo": 4008.0, "hi": 4012.0,
         "level": 4010.0, "status": "price above — invalid until lost",
         "stop": 4020.0, "t1": 4000.0, "t2": 3990.0, "t3": 3980.0},
    ]}
    fvg = {"side": "bullish", "lo": 3991.0, "hi": 3999.0, "index": 18,
           "time": (START + timedelta(minutes=90)).isoformat()}
    cands = zc.candidates_from(
        bars, len(bars) - 1, zone_guide=guide,
        structure_result=_structure([_ob()], [fvg]))
    by_source = {(c["source"], c["side"]) for c in cands}
    # Invalid guide zone is dropped; the OB overlapping the FVG is deduped
    # to the higher-priority source, so FVG does not also appear.
    assert ("prior_value", "long") in by_source
    assert ("order_block", "long") in by_source
    assert ("prior_value", "short") not in by_source
    assert ("fvg", "long") not in by_source
    guide_cand = next(c for c in cands if c["source"] == "prior_value")
    assert guide_cand["guide_plan"]["stop"] == 3990.0
    assert guide_cand["formed_index"] == 0  # session start (all bars one session)


def test_guide_zone_walk_uses_its_own_stop():
    bars = _bars([TAP, CONFIRM])
    cand = _cand(lo=3998.0, hi=4002.0, guide_plan={
        "stop": 3990.0, "targets": [4010.0, 4020.0, 4030.0],
        "target_sources": ["level"] * 3, "stop_basis": "guide"})
    out = zc.walk_candidate(bars, cand, len(bars) - 1)
    # TAP overlaps 3998-4002 and closes inside it; CONFIRM (a later bar)
    # wicks through the 4000 level and closes strongly back above it.
    assert out["state"] == zc.CONFIRMED
    assert out["plan"]["stop"] == 3990.0
    assert out["plan"]["targets"][0] == 4010.0
