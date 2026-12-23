"""Tests for the /simple manual-guide model: MYT session windows, the four
key levels, the closed-M5 sweep trigger, and the read-only trade numbers.

Everything here is pure arithmetic over synthetic closed bars; the endpoint
wiring lives in tests/test_server.py.
"""
from datetime import datetime, timedelta, timezone

from gold_bot import entries, risk_estimate, sessions, simple_guide

MYT_SESSION_LABELS = {
    "ACTIVE — Asia Morning",
    "ACTIVE — London–NY Overlap",
    "OFF-SESSION · WAIT",
}

FRESH = {"active": True, "connected": True, "quote_fresh": True,
         "market_data_stale": False}

SNAPSHOT = {"currency": "USD", "balance": 20000.0, "equity": 20000.0,
            "credit": 0.0, "volume_min": 0.01, "volume_max": 1.0,
            "volume_step": 0.01, "tick_size": 0.01,
            "buy_loss_per_tick_min_lot": 0.01,
            "sell_loss_per_tick_min_lot": 0.01}


# ------------------------------------------------------------------ windows

def test_guide_window_renders_the_overlap_in_myt_with_dst():
    # 13:30 UTC is 21:30 MYT in winter and 20:30 MYT in summer; the window
    # is 08:00-12:00 New York in both seasons.
    winter = sessions.guide_window(datetime(2026, 1, 15, 13, 30))
    assert winter["label"] == "ACTIVE — London–NY Overlap"
    assert winter["window_myt"] == "21:00–01:00 MYT"
    assert winter["prior_session"] == "asia"
    summer = sessions.guide_window(datetime(2026, 7, 15, 12, 30))
    assert summer["label"] == "ACTIVE — London–NY Overlap"
    assert summer["window_myt"] == "20:00–00:00 MYT"
    assert summer["prior_session"] == "asia"


def test_guide_window_asia_morning_is_fixed_myt():
    # 00:00-03:00 UTC is 08:00-11:00 MYT year-round (Malaysia has no DST).
    for hour, inside in ((0, True), (1, True), (2, True), (3, False)):
        moment = datetime(2026, 7, 15, hour, 30)
        got = sessions.guide_window(moment)
        assert (got["kind"] == "asia_morning") is inside
    asia = sessions.guide_window(datetime(2026, 7, 15, 0, 30))
    assert asia["label"] == "ACTIVE — Asia Morning"
    assert asia["window_myt"] == "08:00–11:00 MYT"
    assert asia["prior_session"] == "ny"


def test_guide_window_off_hours_name_the_next_window():
    # 06:00 MYT is deliberately off-session: the guide waits for Asia.
    early = sessions.guide_window(datetime(2026, 7, 14, 22, 0))   # 06:00 MYT
    assert early["label"] == "OFF-SESSION · WAIT"
    assert early["prior_session"] == "ny"
    assert early["next"]["label"] == "ACTIVE — Asia Morning"
    assert early["next"]["starts_myt"] == "08:00"
    # 12:00 MYT: off until the London-NY overlap, trades against Asia.
    midday = sessions.guide_window(datetime(2026, 7, 15, 4, 0))   # 12:00 MYT
    assert midday["label"] == "OFF-SESSION · WAIT"
    assert midday["prior_session"] == "asia"
    assert midday["next"]["label"] == "ACTIVE — London–NY Overlap"
    assert midday["next"]["starts_myt"] == "20:00"


def test_guide_window_labels_are_only_the_three_states():
    now = datetime(2026, 7, 15, 12, 0)
    for _ in range(24 * 12):
        assert sessions.guide_window(now)["label"] in MYT_SESSION_LABELS
        now += timedelta(minutes=15)


# ------------------------------------------------------------------ fixture

def _bars(days=3):
    """Three trading days of M5 bars; ranges cycle so extremes are known."""
    bars = []
    t0 = datetime(2026, 7, 13, 0, 0)
    for i in range(days * 288):
        t = t0 + timedelta(minutes=5 * i)
        base = 4000 + (t.day - 13) * 10
        o = base + (i % 20) * 0.2
        bars.append({"time": t, "open": o, "high": o + 1.0, "low": o - 1.0,
                     "close": o + 0.3, "volume": 100.0, "spread": 0.3})
    return bars


def _fresh_quote(close):
    return {"bid": close, "ask": close + 0.2, "point_size": 0.01,
            "time_utc": "2026-07-16T00:00:00"}


def _evaluate(bars, *, now=None, live=None, snapshot=None, percent=None):
    quote = _fresh_quote(bars[-1]["close"])
    return simple_guide.evaluate(
        bars, live if live is not None else FRESH, quote=quote,
        risk_snapshot=snapshot, risk_percent=percent,
        now=now or (bars[-1]["time"] + timedelta(minutes=5)))


# ------------------------------------------------------------------ levels

def test_levels_come_from_completed_windows_with_distances():
    bars = _bars()
    ext = sessions.extremes(bars)
    res = _evaluate(bars)
    assert res["ready"] is True
    levels = res["levels"]
    assert levels["pdh"]["value"] == round(ext["prior_day"]["high"], 2)
    assert levels["pdl"]["value"] == round(ext["prior_day"]["low"], 2)
    # 00:00 UTC after the fixture is 08:00 MYT: Asia Morning trades against
    # the overnight completed NY range.
    assert res["session"]["prior_session"] == "ny"
    ny = ext["sessions"]["ny"]
    assert levels["prior_session_high"]["value"] == round(ny["high"], 2)
    assert levels["prior_session_low"]["value"] == round(ny["low"], 2)
    mid = bars[-1]["close"] + 0.1
    assert levels["pdh"]["distance"] == round(levels["pdh"]["value"] - mid, 2)
    zone = levels["middle_zone"]
    span = ny["high"] - ny["low"]
    assert zone["low"] == round(ny["low"] + 0.25 * span, 2)
    assert zone["high"] == round(ny["low"] + 0.75 * span, 2)
    assert "middle 50%" in zone["basis"]


# ------------------------------------------------------------------ trigger

def test_buy_guide_when_the_bar_swept_pdl_and_closed_back_above():
    bars = _bars()
    pdl = sessions.extremes(bars)["prior_day"]["low"]
    last = bars[-1]
    last.update(low=pdl - 3.0, close=pdl + 2.0, high=pdl + 3.0, open=pdl + 1.0)
    res = _evaluate(bars)
    assert res["trigger"]["status"] == "BUY GUIDE"
    assert res["trigger"]["side"] == "buy"
    assert res["trigger"]["swept_levels"][0]["name"] == "PDL"
    plan = res["plan"]
    assert plan["entry"] == last["close"]
    atr = entries._atr(bars[-(entries.ATR_N + 1):])
    assert plan["stop"] == round(last["low"] - 0.15 * atr, 2)
    risk = last["close"] - (last["low"] - 0.15 * atr)     # unrounded, like the model
    assert plan["risk"] == round(risk, 2)
    assert plan["tp1"] == round(last["close"] + 2 * risk, 2)
    assert plan["swept_level"] == "PDL"
    assert plan["bar_time"] == last["time"].isoformat()


def test_sell_guide_is_the_mirror_of_buy():
    bars = _bars()
    pdh = sessions.extremes(bars)["prior_day"]["high"]
    last = bars[-1]
    last.update(high=pdh + 1.0, close=pdh - 0.4, low=pdh - 1.5, open=pdh - 0.2)
    res = _evaluate(bars)
    assert res["trigger"]["status"] == "SELL GUIDE"
    plan = res["plan"]
    atr = entries._atr(bars[-(entries.ATR_N + 1):])
    assert plan["stop"] == round(last["high"] + 0.15 * atr, 2)
    risk = (last["high"] + 0.15 * atr) - last["close"]   # unrounded, like the model
    assert plan["tp1"] == round(last["close"] - 2 * risk, 2)


def test_wait_when_no_key_level_is_swept():
    bars = _bars()
    pdl = sessions.extremes(bars)["prior_day"]["low"]
    bars[-1].update(low=pdl + 5.0, close=pdl + 6.0, high=pdl + 7.0, open=pdl + 5.5)
    res = _evaluate(bars)
    assert res["trigger"]["status"] == "WAIT"
    assert res["plan"] is None
    assert "No key level swept" in res["trigger"]["reason"]


def test_wait_when_both_sides_are_swept_on_the_same_bar():
    bars = _bars()
    ext = sessions.extremes(bars)
    pdl, pdh = ext["prior_day"]["low"], ext["prior_day"]["high"]
    bars[-1].update(low=pdl - 2.0, high=pdh + 2.0,
                    close=(pdl + pdh) / 2, open=pdl + 1.0)
    res = _evaluate(bars)
    assert res["trigger"]["status"] == "WAIT"
    assert "Both a key high and a key low" in res["trigger"]["reason"]


def test_middle_zone_price_overrides_a_reclaimed_sweep():
    bars = _bars()
    ext = sessions.extremes(bars)
    pdl = ext["prior_day"]["low"]
    ny = ext["sessions"]["ny"]
    zone_mid = (ny["low"] + ny["high"]) / 2     # inside the middle 50%
    bars[-1].update(low=pdl - 2.0, close=zone_mid, high=zone_mid + 1.0,
                    open=pdl + 1.0)
    res = _evaluate(bars)
    assert res["trigger"]["status"] == "WAIT"
    assert "no-trade middle zone" in res["trigger"]["reason"]
    assert res["plan"] is None
    assert res["levels"]["middle_zone"]["contains_price"] is True


# ------------------------------------------------------------------ MTF check

def _trend_bars(direction=1, days=3):
    """Monotonic M5 series: every aggregated timeframe trends one way."""
    bars = []
    t0 = datetime(2026, 7, 13, 0, 0)
    for i in range(days * 288):
        t = t0 + timedelta(minutes=5 * i)
        base = 4000 + direction * i * 0.05
        bars.append({"time": t, "open": base, "high": base + 0.3,
                     "low": base - 0.3, "close": base + direction * 0.1,
                     "volume": 100.0, "spread": 0.3})
    return bars


def test_mtf_block_lists_h4_h1_m15_m5_top_down_on_closed_buckets():
    res = _evaluate(_bars())
    mtf = res["mtf"]
    assert [r["key"] for r in mtf["timeframes"]] == ["H4", "H1", "M15", "M5"]
    assert mtf["side"] is None and mtf["verdict"] == "no_trigger"
    by_key = {r["key"]: r for r in mtf["timeframes"]}
    # 3 fixture days cannot build the 50 complete H4 buckets the shared
    # trend read needs — reported unknown, never estimated.
    assert by_key["H4"]["direction"] == "unknown"
    assert by_key["H4"]["bars"] < 50
    assert "50" in by_key["H4"]["detail"]
    assert by_key["M5"]["role"] == "trigger"
    assert by_key["H1"]["status"] is None        # no guide side to align to


def test_mtf_aligned_when_higher_timeframes_agree_with_the_side():
    bars = _trend_bars(direction=1)
    mtf = simple_guide._mtf_confirmation(bars, bars[-1], "buy")
    assert mtf["verdict"] == "aligned"
    assert mtf["aligned"] == ["H1", "M15"]
    assert mtf["opposed"] == []
    # H4 still warns: 3 days of bars cannot build 50 H4 buckets.
    assert any(w.startswith("H4 unknown") for w in mtf["warnings"])


def test_mtf_counter_trend_when_every_known_higher_timeframe_opposes():
    bars = _trend_bars(direction=1)
    mtf = simple_guide._mtf_confirmation(bars, bars[-1], "sell")
    assert mtf["verdict"] == "counter_trend"
    assert mtf["opposed"] == ["H1", "M15"]
    assert any("only confirmation" in w for w in mtf["warnings"])


def _rows(mtf):
    return {r["key"]: r for r in mtf["timeframes"]}


def test_h4_populates_and_drives_the_verdict_on_a_long_window():
    bars = _trend_bars(direction=1, days=12)     # 72 complete H4 buckets
    buy = simple_guide._mtf_confirmation(bars, bars[-1], "buy")
    h4 = _rows(buy)["H4"]
    assert h4["direction"] == "bullish" and h4["bars"] == 72
    assert h4["status"] == "aligned" and h4["ema50"] is not None
    assert buy["verdict"] == "aligned"
    assert buy["aligned"] == ["H4", "H1", "M15"] and buy["warnings"] == []
    sell = simple_guide._mtf_confirmation(bars, bars[-1], "sell")
    assert sell["verdict"] == "counter_trend"
    assert sell["opposed"] == ["H4", "H1", "M15"]


def test_h4_alone_can_change_the_verdict():
    # Nine days up, two flat, then a one-day pullback: M15 and H1 turn down
    # while H4 is still up.
    bars = _trend_bars(direction=1, days=12)
    peak = bars[-865]["close"]
    for i, b in enumerate(bars[-864:]):
        base = peak - max(0, i - 576) * 0.014
        b.update(open=base, high=base + 0.3, low=base - 0.3, close=base - 0.1)
    recent = simple_guide._mtf_confirmation(bars[-1200:], bars[-1], "buy")
    assert _rows(recent)["H4"]["direction"] == "unknown"
    assert recent["verdict"] == "counter_trend"
    full = simple_guide._mtf_confirmation(bars, bars[-1], "buy")
    assert _rows(full)["H4"]["direction"] == "bullish"
    assert full["aligned"] == ["H4"] and full["opposed"] == ["H1", "M15"]
    assert full["verdict"] == "mixed"
    # Only H4 reads the longer history: M15 and H1 match the other tabs.
    for key in ("H1", "M15"):
        assert _rows(full)[key] == _rows(recent)[key]


def test_sell_guide_carries_a_known_h4_into_the_plan():
    bars = _trend_bars(direction=1, days=12)[:-60]     # ends 19:00 UTC
    pdh = sessions.extremes(bars)["prior_day"]["high"]
    bars[-1].update(high=pdh + 1.0, close=pdh - 0.4, low=pdh - 1.5, open=pdh - 0.2)
    res = _evaluate(bars)
    assert res["trigger"]["status"] == "SELL GUIDE"
    assert "H4 bullish" in res["trigger"]["reason"]
    assert "H4" in res["mtf"]["opposed"]
    assert res["plan"]["mtf_verdict"] == res["mtf"]["verdict"] == "counter_trend"


def _market_bars(count, end):
    """The last `count` M5 bars before `end` on gold's winter hours: closed
    22:00-23:00 UTC daily and from Friday 22:00 to Sunday 23:00."""
    out, t = [], end
    while len(out) < count:
        t -= timedelta(minutes=5)
        day, hour = t.weekday(), t.hour
        if hour == 22 or day == 5 or (day == 4 and hour > 22) \
                or (day == 6 and hour < 23):
            continue
        out.append(t)
    return [{"time": t, "open": 4000 + i * .05, "high": 4000.3 + i * .05,
             "low": 3999.7 + i * .05, "close": 4000.1 + i * .05,
             "volume": 100.0, "spread": 0.3} for i, t in enumerate(reversed(out))]


def test_default_bridge_window_fills_h4_on_real_market_hours():
    # Five complete H4 buckets a day, not six: the 20:00 UTC one spans the
    # daily break. The old 1,200-bar default gave the 21/50 seen live.
    end = datetime(2026, 1, 29, 14, 0)
    new = _rows(simple_guide._mtf_confirmation(
        (b := _market_bars(4000, end)), b[-1], "buy"))["H4"]
    assert new["direction"] == "bullish" and new["bars"] >= 70
    old = _rows(simple_guide._mtf_confirmation(b[-1200:], b[-1], "buy"))["H4"]
    assert old["direction"] == "unknown" and old["bars"] == 21
    assert "InpBarsToSend to 4000" in old["detail"]


def test_h4_is_unknown_after_the_daily_break_and_says_why():
    b = _market_bars(4000, datetime(2026, 1, 29, 2, 0))      # 10:00 MYT
    h4 = _rows(simple_guide._mtf_confirmation(b, b[-1], "buy"))["H4"]
    assert h4["direction"] == "unknown" and h4["bars"] >= 70
    assert "08:00 to 12:00 MYT" in h4["detail"]
    assert "InpBarsToSend" not in h4["detail"]
    b = _market_bars(4000, datetime(2026, 1, 29, 4, 0))      # 12:00 MYT
    h4 = _rows(simple_guide._mtf_confirmation(b, b[-1], "buy"))["H4"]
    assert h4["direction"] == "bullish"


def test_mtf_unknown_when_no_higher_timeframe_has_enough_history():
    bars = _bars(days=1)[:120]                   # < 50 H1 buckets, < 50 M15
    mtf = simple_guide._mtf_confirmation(bars, bars[-1], "buy")
    assert mtf["verdict"] == "unknown"
    assert mtf["aligned"] == [] and mtf["opposed"] == []


def test_buy_guide_carries_the_mtf_verdict_and_warnings_into_the_reason():
    bars = _bars()
    pdl = sessions.extremes(bars)["prior_day"]["low"]
    bars[-1].update(low=pdl - 3.0, close=pdl + 2.0, high=pdl + 3.0, open=pdl + 1.0)
    res = _evaluate(bars)
    assert res["trigger"]["status"] == "BUY GUIDE"
    # At a swept low the M15 trend is bearish by construction: a
    # counter-trend fade, warned on the trigger, the plan and the verdict.
    assert res["mtf"]["verdict"] == "counter_trend"
    assert res["mtf"]["opposed"] == ["M15"]
    assert "MTF check" in res["trigger"]["reason"]
    assert "M15 bearish" in res["trigger"]["reason"]
    assert "H4 unknown" in res["trigger"]["reason"]
    assert res["plan"]["mtf_verdict"] == "counter_trend"
    assert any("M15 is bearish" in w for w in res["plan"]["mtf_warnings"])
    m5 = {r["key"]: r for r in res["mtf"]["timeframes"]}["M5"]
    assert m5["status"] == "trigger"
    assert m5["close_position"] == 0.833


def test_sell_guide_is_not_vetoed_by_opposing_higher_timeframes():
    # The fixture drifts up, so M15/H1 both oppose a PDH fade. That is the
    # normal extreme-fade shape: the guide warns (counter-trend verdict)
    # instead of vetoing, unlike the momentum gate in consensus.py.
    bars = _bars()
    pdh = sessions.extremes(bars)["prior_day"]["high"]
    bars[-1].update(high=pdh + 1.0, close=pdh - 0.4, low=pdh - 1.5, open=pdh - 0.2)
    res = _evaluate(bars)
    assert res["trigger"]["status"] == "SELL GUIDE"
    assert res["mtf"]["verdict"] == "counter_trend"
    assert res["mtf"]["opposed"] == ["H1", "M15"]
    assert res["plan"] is not None


def test_mtf_verdict_is_stale_on_a_dead_feed_and_disabled_when_unbuilt():
    bars = _bars()
    pdl = sessions.extremes(bars)["prior_day"]["low"]
    bars[-1].update(low=pdl - 3.0, close=pdl + 2.0, high=pdl + 3.0, open=pdl + 1.0)
    res = _evaluate(bars, live={**FRESH, "market_data_stale": True})
    assert res["mtf"]["verdict"] == "stale" and res["mtf"]["side"] is None
    assert res["plan"] is None
    off = simple_guide.disabled_status("Waiting for live MT5 data.")
    assert off["mtf"]["verdict"] == "disabled"
    assert all(r["direction"] == "unknown" for r in off["mtf"]["timeframes"])


def test_stale_feed_returns_stale_and_withholds_the_numbers():
    bars = _bars()
    pdl = sessions.extremes(bars)["prior_day"]["low"]
    bars[-1].update(low=pdl - 3.0, close=pdl + 2.0, high=pdl + 3.0, open=pdl + 1.0)
    res = _evaluate(bars, live={**FRESH, "market_data_stale": True})
    assert res["trigger"]["status"] == "STALE"
    assert res["trigger"]["headline"] == "STALE / WITHHELD"
    assert res["plan"] is None
    assert res["levels"]["pdh"]["value"] is not None   # levels stay visible
    res2 = _evaluate(bars, live={**FRESH, "connected": False})
    assert res2["trigger"]["status"] == "STALE"


def test_disabled_status_is_fail_closed_and_still_shows_the_session():
    res = simple_guide.disabled_status("Waiting for authenticated live MT5 GOLD M5 data.")
    assert res["ready"] is False
    assert res["trigger"]["status"] == "STALE"
    assert res["levels"] is None and res["plan"] is None
    assert res["session"]["label"] in MYT_SESSION_LABELS


# ------------------------------------------------------------------ numbers

def test_tp2_prefers_the_midpoint_beyond_tp1_otherwise_the_opposite_level():
    bars = _bars()
    ext = sessions.extremes(bars)
    pdl = ext["prior_day"]["low"]
    ny = ext["sessions"]["ny"]
    midpoint = (ny["high"] + ny["low"]) / 2
    # Tight sweep: TP1 lands below the range midpoint -> TP2 = midpoint.
    last = bars[-1]
    last.update(low=pdl - 0.5, close=pdl + 1.0, high=pdl + 2.0, open=pdl + 0.8)
    res = _evaluate(bars)
    plan = res["plan"]
    assert plan["tp2"] == round(midpoint, 2)
    assert "midpoint" in plan["tp2_basis"]
    # Deep reclaim: TP1 already covers the midpoint -> TP2 = opposite key
    # level (PDH), the runner.
    bars2 = _bars()
    pdl2 = sessions.extremes(bars2)["prior_day"]["low"]
    pdh2 = sessions.extremes(bars2)["prior_day"]["high"]
    bars2[-1].update(low=pdl2 - 4.0, close=pdl2 + 2.0, high=pdl2 + 3.0,
                     open=pdl2 + 1.0)
    res2 = _evaluate(bars2)
    assert res2["plan"]["tp2"] == round(pdh2, 2)
    assert "opposite key level PDH" in res2["plan"]["tp2_basis"]


def test_indicative_lot_is_the_capped_risk_estimate_output():
    bars = _bars()
    pdl = sessions.extremes(bars)["prior_day"]["low"]
    bars[-1].update(low=pdl - 3.0, close=pdl + 2.0, high=pdl + 3.0, open=pdl + 1.0)
    res = _evaluate(bars, snapshot=SNAPSHOT, percent=1.0)
    lot = res["plan"]["indicative_lot"]
    assert lot["ok"] is True
    assert lot["lots"] == "0.01" == lot["max_lots"]      # capped output
    # Exactly the risk_estimate cap: no account values may leak publicly.
    assert set(lot) == {"ok", "lots", "max_lots", "risk_percent", "disclaimer"}
    expected = risk_estimate.estimate(SNAPSHOT, "long", res["plan"]["entry"],
                                      res["plan"]["stop"], 1.0)
    assert lot["lots"] == expected["lots"]


def test_indicative_lot_withholds_without_opt_in_data():
    bars = _bars()
    pdl = sessions.extremes(bars)["prior_day"]["low"]
    bars[-1].update(low=pdl - 3.0, close=pdl + 2.0, high=pdl + 3.0, open=pdl + 1.0)
    res = _evaluate(bars, percent=1.0)
    lot = res["plan"]["indicative_lot"]
    assert lot["ok"] is False and "snapshot" in lot["reason"]
    res2 = _evaluate(bars, snapshot=SNAPSHOT)
    assert res2["plan"]["indicative_lot"]["ok"] is False
    assert "GOLD_RISK_PERCENT" in res2["plan"]["indicative_lot"]["reason"]
