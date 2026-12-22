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

import pytest

from gold_bot import (engine, guide, journal, live_alerts, structure,
                      zone_calls as zc)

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
# The same rejections closing inside the entry range (3992-3998 buy,
# 4002-4008 sell), so the call is enterable at the confirmation close. The two
# above close past every target: price has left before the call exists.
CONFIRM_NEAR = (3993, 3998, 3991, 3997.5)
SELL_CONFIRM_NEAR = (4007, 4009, 4002, 4002.5)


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
    ev = _evaluate([TAP, CONFIRM_NEAR])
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


def _quote_at(mid):
    return {"bid": mid - 0.25, "ask": mid + 0.25, "point_size": 0.01}


def test_waiting_buy_and_sell_zones_show_together_and_do_not_flip():
    structure_result = _structure([_ob(), _ob(side="bearish", lo=4006, hi=4010)])
    seen = set()
    for mid in (4005.9, 4006.1):  # either side of the sell zone's edge
        ev = _evaluate([TAP], structure_result=structure_result,
                       quote=_quote_at(mid))
        assert [c["side"] for c in ev["pair"]] == ["short", "long"]
        seen.add((ev["headline"], ev["call_text"]))
    assert seen == {(
        "👀 WAIT — NO CALL YET",
        "👀 No call yet — do not trade\n\n"
        "SELL ZONE RANGE: 4006.00 - 4010.00\n\n"
        "BUY ZONE RANGE: 3990.00 - 4000.00\n\n"
        "Wait for the BUY NOW or SELL NOW text.")}

    # A call is never diluted by the zone waiting on the other side.
    ev = _evaluate([TAP, CONFIRM_NEAR], structure_result=structure_result)
    assert ev["pair"] == [] and ev["headline"].startswith("🟢 BUY NOW")


def test_a_tapped_zone_does_not_claim_price_is_still_inside_it():
    ev = _evaluate([TAP], quote=_quote_at(4005))
    assert ev["pair"] == []
    assert ev["headline"].startswith("👀 BUY ZONE TOUCHED")
    assert "Price has touched the zone" in ev["call_text"]
    assert "Price is in the zone" in _evaluate([TAP])["call_text"]


SELL_ZONE_TAP = (4000, 4007, 3999, 4003)
SELL_ZONE_REJECT = (4005, 4009, 3996, 3997)


def test_signals_off_keeps_the_zones_but_never_calls():
    on = _evaluate([TAP, CONFIRM_NEAR])
    off = _evaluate([TAP, CONFIRM_NEAR], config=zc.ZoneCallConfig(signals=False))
    assert on["primary"]["now"] is True and on["signals"] is True
    assert off["signals"] is False
    assert off["headline"] == "⚪ SIGNALS OFF — ZONES FOR REFERENCE"
    assert off["primary"]["lo"] == on["primary"]["lo"]
    assert not any(c["now"] or c["plan"] for c in off["candidates"])
    assert off["counts"]["now"] == 0


def test_the_server_leaves_signals_off_unless_asked(monkeypatch):
    monkeypatch.delenv("GOLD_SIGNALS", raising=False)
    assert zc.config_from_env().signals is False
    monkeypatch.setenv("GOLD_SIGNALS", "1")
    assert zc.config_from_env().signals is True


def test_a_buy_is_dropped_when_a_sell_confirmed_within_the_hour():
    both = _structure([_ob(), _ob(side="bearish", lo=4006, hi=4010)])
    bars = [SELL_ZONE_TAP, SELL_ZONE_REJECT, CONFIRM_NEAR]
    at = _quote_at(3997.5)  # clear of the tiny gap these bars also leave
    assert _evaluate(bars, quote=at)["primary"]["now"] is True  # no sell zone

    ev = _evaluate(bars, structure_result=both, quote=at)
    prim = ev["primary"]
    assert prim["side"] == "long" and prim["spent"] == "opposed"
    assert not any(c["now"] for c in ev["candidates"])
    assert ev["headline"] == "⚪ NO BUY — SELL ALSO CONFIRMED"
    assert "Do not buy" in ev["call_text"]

    # The sell turning up later does not overwrite what already happened.
    memory = zc.CallMemory()
    memory.mark_spent(prim["id"], "tp1")
    again = _evaluate(bars, structure_result=both, quote=at, memory=memory)
    assert [c["spent"] for c in again["candidates"] if c["id"] == prim["id"]] == ["tp1"]

    # A sell whose stop had traded before the buy confirmed argues nothing.
    stopped = [SELL_ZONE_TAP, SELL_ZONE_REJECT, (4004, 4012, 3999, 4003),
               CONFIRM_NEAR]
    ev = _evaluate(stopped, structure_result=both, quote=at)
    assert ev["primary"]["side"] == "long" and ev["primary"]["now"] is True


def test_an_opposite_call_counts_for_one_hour_while_it_stands():
    buy = {"side": "long", "confirmed_index": 30}

    buy.update(lo=3990.0, hi=4000.0)

    def sell(at, ended=None, valid=True, lo=4006.0):
        return {"id": "s", "side": "short", "confirmed_index": at,
                "terminal_index": ended, "plan": {"valid": valid},
                "lo": lo, "hi": lo + 4}

    def opposed(other):
        return zc._opposed(buy, [other], zc.ZoneCallConfig(), zc.CallMemory())

    assert opposed(sell(18)) and opposed(sell(31)) and opposed(sell(20, 31))
    assert not opposed(sell(17))              # more than an hour before
    assert not opposed(sell(20, 30))          # over by the time of the buy
    assert not opposed(sell(20, valid=False))  # never a call
    assert not opposed(sell(20, lo=3980.0))    # a sell below the buy

    # The mirror: a buy below a sell blocks it, a buy above does not.
    short = {"side": "short", "confirmed_index": 30, "lo": 4006.0, "hi": 4010.0}
    other = {**sell(28, lo=3990.0), "side": "long"}
    assert zc._opposed(short, [other], zc.ZoneCallConfig(), zc.CallMemory())
    other.update(lo=4012.0, hi=4016.0)
    assert not zc._opposed(short, [other], zc.ZoneCallConfig(), zc.CallMemory())


def test_evaluate_confirmed_but_missed_when_price_ran_away():
    # Past the 0.5 x ATR chase limit above the range, short of TP1.
    ev = _evaluate([TAP, CONFIRM_NEAR],
                   quote={"bid": 4000.0, "ask": 4000.2, "point_size": 0.01})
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
    bars = _bars([SELL_TAP, SELL_CONFIRM_NEAR])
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

def test_candidates_from_guide_ob_and_fvg():
    bars = _bars([TAP, CONFIRM])
    zone_guide = {"ok": True, "zones": [
        {"side": "long", "kind": "prev VAL", "lo": 3998.0, "hi": 4002.0,
         "level": 4000.0, "status": "armed", "stop": 3990.0,
         "t1": 4010.0, "t2": 4020.0, "t3": 4030.0,
         "t1_source": "level", "t2_source": "level", "t3_source": "level"},
        {"side": "short", "kind": "prev VAH", "lo": 4008.0, "hi": 4012.0,
         "level": 4010.0, "status": "price above — invalid until lost",
         "stop": 4020.0, "t1": 4000.0, "t2": 3990.0, "t3": 3980.0},
    ]}
    cands = zc.candidates_from(
        bars, len(bars) - 1, zone_guide=zone_guide,
        structure_result=_structure([_ob()]))
    by_source = {(c["source"], c["side"]) for c in cands}
    # Invalid guide zone is dropped.
    assert ("prior_value", "long") in by_source
    assert ("order_block", "long") in by_source
    assert ("prior_value", "short") not in by_source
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


# --------------------------------------------------------------- non-repainting

# A quiet bar inside the buy range: no stop, no target, no chase.
QUIET = (3996, 3998, 3994, 3996)


def _zone(lo, hi, side="long", level=None, **over):
    return {"side": side, "kind": "prev VAL", "lo": lo, "hi": hi,
            "level": (lo + hi) / 2 if level is None else level,
            "status": "armed", **over}


def _guide_from_bar_19(monkeypatch, zones):
    """Give the guide a history: it offers `zones` from the last flat bar on."""
    offered = {"ok": True, "zones": zones}
    monkeypatch.setattr(
        zc.guide, "compute",
        lambda bars, j=None, **_: offered if j >= 19 else {"ok": False})
    return offered


def _breathing_guide(bars, j=None, **_):
    """A guide whose zone width and stop move on every bar, as ATR makes them."""
    j = len(bars) - 1 if j is None else j
    if j < 19:
        return {"ok": False}
    extra = (j - 19) % 4
    return {"ok": True, "zones": [_zone(
        3990.0 - extra, 4000.0 + extra, stop=3988.0 - (j % 4) * 0.5,
        t1=4010.0, t2=4020.0, t3=4030.0)]}


def _only(ev, source):
    return next(c for c in ev["candidates"] if c["source"] == source)


@pytest.mark.parametrize("remember", [True, False])
def test_prior_value_zone_and_plan_do_not_repaint(monkeypatch, remember):
    monkeypatch.setattr(zc.guide, "compute", _breathing_guide)
    bars = _bars([TAP, CONFIRM_NEAR, QUIET, QUIET, QUIET])
    memory = zc.CallMemory() if remember else None
    seen = []
    for k in range(20, len(bars)):
        ev = zc.evaluate(bars[:k + 1], zone_guide=_breathing_guide(bars, k),
                         quote=QUOTE_IN, memory=memory)
        prim = ev["primary"]
        seen.append((prim["id"], prim["tapped_at"], prim["confirmed_at"],
                     prim["plan"] and prim["plan"]["stop"]))
    assert len({row[0] for row in seen}) == 1       # one zone, one identity
    assert seen[0][2] is None                       # tapped, not yet confirmed
    # Confirmed on bar 21 with the stop the guide showed on bar 21, for good.
    confirmed = (seen[0][0], seen[0][1], bars[21]["time"].isoformat(),
                 3988.0 - (21 % 4) * 0.5)
    assert seen[1:] == [confirmed] * 4


def test_replay_of_bundled_bars_never_rewrites_or_revives_a_zone():
    bars = engine.load_bars(now=None)
    memory = zc.CallMemory()
    facts: dict[str, dict] = {}
    confirmations = calls = 0
    for i in range(1500, 1800):
        window = bars[:i + 1]
        zone_guide = guide.compute(window, i)
        st = structure.read(window, i)
        for cand in zc.candidates_from(window, i, zone_guide=zone_guide,
                                       structure_result=st, memory=memory):
            walked = zc.walk_candidate(window, cand, i)
            known = facts.setdefault(walked["id"], {})
            for key in ("tapped_at", "confirmed_at", "plan"):
                if key in known:
                    assert walked[key] == known[key], (walked["id"], key)
                elif walked[key] is not None:
                    known[key] = walked[key]
                    confirmations += key == "confirmed_at"
            assert not known.get("dead") or walked["state"] in zc.TERMINAL
            known["dead"] = walked["state"] in zc.TERMINAL
        close = window[i]["close"]
        prim = zc.evaluate(
            window, i, zone_guide=zone_guide, structure_result=st,
            memory=memory, quote={"bid": close - 0.1, "ask": close + 0.1,
                                  "point_size": 0.01})["primary"]
        if prim and prim["now"]:
            calls += 1
            assert not prim["targets_touched"] and not prim["spent"]
    assert confirmations >= 10 and calls >= 1       # the slice exercises both


# ------------------------------------------------------- calls that are over

@pytest.mark.parametrize("bar, spent, headline", [
    ((3997, 4000.6, 3996, 3997), "tp1", "TP1 ALREADY TRADED"),
    ((3997, 3999.8, 3996, 3997), "missed", "MISSED"),
])
def test_a_call_that_traded_away_does_not_light_again(bar, spent, headline):
    ev = _evaluate([TAP, CONFIRM_NEAR, bar])          # back inside the range
    prim = ev["primary"]
    assert prim["state"] == zc.CONFIRMED and prim["spent"] == spent
    assert prim["now"] is False and prim["in_entry_range"] is True
    assert headline in ev["headline"] and "NOW" not in ev["call_text"]


def test_confirming_close_already_past_the_targets_is_not_enterable():
    prim = _evaluate([TAP, CONFIRM])["primary"]       # closes at 4006
    assert prim["state"] == zc.CONFIRMED and prim["spent"] == "tp1"
    assert prim["now"] is False


@pytest.mark.parametrize("extra, block", [
    ([TAP, CONFIRM_NEAR, (3997, 3998, 3989, 3993)], _ob()),
    ([SELL_TAP, SELL_CONFIRM_NEAR, (4003, 4011, 4002, 4006)],
     _ob("bearish", 4000, 4010)),
])
def test_stop_traded_after_confirmation_ends_the_call(extra, block):
    ev = _evaluate(extra, structure_result=_structure([block]))
    call = _only(ev, "order_block")                   # closed back in the zone
    assert call["state"] == zc.INVALIDATED and call["now"] is False
    assert f"the stop {call['plan']['stop']:.2f} traded" in call["terminal_reason"]


@pytest.mark.parametrize("side, bid, ask, spent", [
    ("long", 3989.3, 3989.5, "stop"),        # longs stop out on the bid
    ("long", 4000.6, 4000.8, "tp1"),
    ("long", 3999.7, 3999.9, "missed"),      # past the chase limit, short of TP1
    ("short", 4010.4, 4010.6, "stop"),       # shorts stop out on the ask
])
def test_a_live_touch_is_remembered_after_price_comes_back(side, bid, ask, spent):
    if side == "long":
        extra, block, back = [TAP, CONFIRM_NEAR], _ob(), QUOTE_IN
    else:
        extra, block = [SELL_TAP, SELL_CONFIRM_NEAR], _ob("bearish", 4000, 4010)
        back = {"bid": 4004.9, "ask": 4005.1, "point_size": 0.01}
    run = lambda quote, **kw: _only(_evaluate(
        extra, quote=quote, structure_result=_structure([block]), **kw),
        "order_block")
    memory = zc.CallMemory()
    assert run(back, memory=memory)["now"] is True
    run({"bid": bid, "ask": ask, "point_size": 0.01}, memory=memory)
    after = run(back, memory=memory)
    assert after["now"] is False and after["spent"] == spent
    assert run(back)["now"] is True          # the closed bars alone cannot know


def test_gap_after_confirmation_withdraws_the_call():
    bars = _bars([TAP, CONFIRM_NEAR])
    bars.append(_bar(bars[-1]["time"] + timedelta(minutes=15),
                     3997, 3998, 3996, 3997))
    ev = zc.evaluate(bars, structure_result=_structure([_ob()]), quote=QUOTE_IN)
    call = _only(ev, "order_block")
    assert call["state"] == zc.GAP_RESET and call["now"] is False
    assert "after confirmation" in call["terminal_reason"]


# ------------------------------------------------------------ hidden live zones

def test_a_dead_zone_never_hides_a_live_one():
    # The guide zone was tapped by the flat bars and lapsed; the order block
    # at the same prices formed later and is the one being called.
    ev = _evaluate([TAP, CONFIRM_NEAR],
                   zone_guide={"ok": True, "zones": [_zone(3990.0, 4000.0)]})
    assert "prior_value" not in [c["source"] for c in ev["candidates"]]
    assert ev["primary"]["source"] == "order_block" and ev["primary"]["now"]


def test_dead_zones_cannot_crowd_a_live_one_out_of_the_list():
    above = [_ob("bullish", 4100 + 10 * i, 4105 + 10 * i, formed=10 + i)
             for i in range(zc.MAX_CANDIDATES)]       # closed through: dead
    ev = _evaluate([], structure_result=_structure(
        above + [_ob("bullish", 3980, 3985, formed=3)]))
    assert ev["state"] == zc.WATCHING and ev["primary"]["lo"] == 3980.0
    assert len(ev["candidates"]) == zc.MAX_CANDIDATES


def test_near_identical_live_zones_are_listed_once(monkeypatch):
    offered = _guide_from_bar_19(monkeypatch, [_zone(3990.5, 4000.0)])
    ev = _evaluate([(4005, 4006, 4001, 4004)] * 2, zone_guide=offered,
                   structure_result=_structure([_ob()]))
    assert [c["source"] for c in ev["candidates"]] == ["prior_value"]


# ------------------------------------------------------------------------ FVGs

# After the flat bars (high 4001) these leave a buy gap at 4001-4005, then tap it.
GAP_UP = [(4000, 4009, 4000.5, 4008), (4008, 4010, 4005, 4009),
          (4008, 4009, 4004, 4006)]


def _fvg(ev_or_list):
    rows = ev_or_list if isinstance(ev_or_list, list) else ev_or_list["candidates"]
    return [c for c in rows if c["source"] == "fvg" and c["lo"] == 4001.0]


def test_the_bar_that_fills_a_gap_can_also_reject_it():
    ev = _evaluate(GAP_UP + [(4002, 4004.5, 4000.5, 4004)],
                   structure_result=_structure(),
                   quote={"bid": 4002.9, "ask": 4003.1, "point_size": 0.01})
    gap = _fvg(ev)[0]
    assert gap["state"] == zc.CONFIRMED and gap["now"] is True
    assert ev["primary"]["id"] == gap["id"]


def test_a_gap_filled_without_a_rejection_is_dead():
    ev = _evaluate(GAP_UP + [(4004, 4005, 4000.5, 4002)],
                   structure_result=_structure())
    gap = _fvg(ev)[0]
    assert gap["state"] == zc.INVALIDATED
    assert gap["terminal_reason"] == "the gap was filled without a rejection close"


def test_later_volatility_does_not_erase_a_gap():
    small = [(4000, 4003, 3999.5, 4002.5), (4002.5, 4004, 4001.3, 4003.5)]
    wild = [(4010, 4030, 4005, 4012)] * 14         # ATR ~2 -> ~20, gap unfilled
    bars = _bars(small + wild)
    cands = zc.candidates_from(bars, len(bars) - 1,
                               structure_result=_structure())
    assert [c["hi"] for c in _fvg(cands)] == [4001.3]


# -------------------------------------------------------------- guide offers

def test_a_zone_the_guide_withdraws_cannot_be_called(monkeypatch):
    offered = _guide_from_bar_19(
        monkeypatch, [_zone(3990.0, 4000.0), _zone(3970.0, 3975.0)])
    bars = _bars([TAP, CONFIRM_NEAR])
    withdrawn = {"ok": True, "zones": []}
    ev = zc.evaluate(bars, zone_guide=withdrawn, quote=QUOTE_IN)
    prim = ev["primary"]
    # The confirmed call stays visible; the untested zone is simply gone.
    assert [c["lo"] for c in ev["candidates"]] == [3990.0]
    assert prim["held"] is True and prim["now"] is False
    assert "STAND ASIDE" in ev["headline"] and "Do not enter" in ev["call_text"]
    assert zc.evaluate(bars, zone_guide=offered, quote=QUOTE_IN)["primary"]["now"]


def test_prior_value_zone_arms_again_at_the_new_york_open(monkeypatch):
    start = datetime(2026, 1, 15, 7, 0)               # 02:00 ET, overnight
    bars = [_flat(i, start) for i in range(100)]      # 9:30 ET is bar 90
    zone_guide = {"ok": True, "zones": [_zone(3980.0, 3985.0)]}
    monkeypatch.setattr(zc.guide, "compute", lambda *a, **k: zone_guide)
    overnight = zc.evaluate(bars[:81], zone_guide=zone_guide)
    assert overnight["state"] == zc.EXPIRED           # 6 h without a tap
    day = zc.evaluate(bars, zone_guide=zone_guide)
    assert [c["state"] for c in day["candidates"]] == [zc.WATCHING]
    assert day["primary"]["formed_at"] == "2026-01-15T14:30:00"


# ------------------------------------------------------ journal + kill switch

def _journaling(monkeypatch, tmp_path, structure_result):
    """A real LiveAlerts whose zone-call journal writes to a temp file."""
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    monkeypatch.setenv("GOLD_JOURNAL", "1")
    monitor = live_alerts.LiveAlerts(200, 1)
    monitor.journal = journal.Journal(enabled=True, send_telegram=False,
                                      path=tmp_path / "journal.jsonl")
    monkeypatch.setattr(live_alerts.structure, "read",
                        lambda *a, **k: structure_result)
    monkeypatch.setattr(live_alerts.consensus, "analyze",
                        lambda *a, **k: {"ready": False})
    return monitor


STATUS = {"active": True, "connected": True, "quote_fresh": True,
          "market_data_stale": False, **QUOTE_IN,
          "quote_time_utc": "2026-01-15T10:50:00"}


def test_one_call_is_journaled_once_while_the_guide_zone_breathes(
        monkeypatch, tmp_path):
    monkeypatch.setattr(zc.guide, "compute", _breathing_guide)
    monitor = _journaling(monkeypatch, tmp_path, {"ready": False})
    # Price waits above the zone, then taps and rejects it.
    bars = [_bar(b["time"], 4008, 4009, 4007, 4008) if i < 20 else b
            for i, b in enumerate(
                _bars([TAP, CONFIRM_NEAR, QUIET, QUIET, QUIET]))]
    try:
        opened = [monitor._journal_zone_call(
            bars[:k + 1], STATUS, _breathing_guide(bars, k))
            for k in range(21, len(bars))]
        assert [bool(entry) for entry in opened] == [True, False, False, False]
        # A queue-overflow reset does not make the same call new again.
        monitor.jobs.put((bars, STATUS, False, monitor.generation - 1, True))
        monitor.jobs.join()
        assert monitor._journal_zone_call(
            bars, STATUS, _breathing_guide(bars)) is None
    finally:
        monitor.stop()


@pytest.mark.parametrize("switch, journaled", [("1", True), ("0", False)])
def test_kill_switch_stops_the_journal_too(monkeypatch, tmp_path, switch,
                                           journaled):
    monkeypatch.setenv("GOLD_ZONE_CALLS", switch)
    monkeypatch.delenv("GOLD_SIGNALS", raising=False)
    monitor = _journaling(monkeypatch, tmp_path, _structure([_ob()]))
    bars = _bars([TAP, CONFIRM_NEAR])
    try:
        assert bool(monitor._journal_zone_call(
            bars, STATUS, {"ok": False})) is journaled
        assert bool(monitor.journal.open_trades) is journaled
        # Signals off: recorded for later review, never sent.
        assert monitor.journal.send_telegram is False
    finally:
        monitor.stop()
