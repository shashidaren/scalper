"""Tests for the CHoCH reversal state machine (read-only, closed bars only)."""
from datetime import datetime, timedelta

from gold_bot import choch, structure

WARM = 50
PATH = [4000, 4003, 4006, 4009, 4012, 4015, 4018, 4020,     # swing high 4020
        4017, 4014, 4011, 4008, 4005, 4002, 4001, 4000,     # swing low 4000
        4003, 4006, 4008, 4010, 4011, 4012,                 # external high 4012
        4010, 4008, 4006, 4005, 4004, 4005, 4006, 4007, 4008]  # external low 4004
ARM_INDEX = WARM + 3          # first bar inside the POI (close 4009)
SWEEP_INDEX = WARM + len(PATH)
CHOCH_INDEX = SWEEP_INDEX + 1
RETEST_INDEX = CHOCH_INDEX + 1
START = datetime(2026, 8, 24, 10, 0)

SWEEP = (4008.0, 4009.0, 3999.0, 4007.0)      # open, high, low, close
CHOCH = (4011.0, 4026.0, 4011.0, 4023.0)
RETEST = (4023.0, 4024.0, 4010.0, 4015.0)


def _bar(stamp, o, h, l, c):
    return {"time": stamp, "open": o, "high": h, "low": l, "close": c,
            "volume": 100.0, "spread": 0.3}


def _bars(sweep=SWEEP, choch_bar=CHOCH, retest=RETEST):
    rows = []
    previous = 4000.0
    for i in range(WARM):
        close = 4000 + (0.4 if i % 2 else -0.4)
        rows.append(_bar(START + timedelta(minutes=5 * i), previous,
                         max(previous, close) + 0.5, min(previous, close) - 0.5, close))
        previous = close
    for close in PATH:
        stamp = START + timedelta(minutes=5 * len(rows))
        rows.append(_bar(stamp, previous, max(previous, close) + 0.5,
                         min(previous, close) - 0.5, close))
        previous = close
    for candle in (sweep, choch_bar, retest):
        stamp = START + timedelta(minutes=5 * len(rows))
        rows.append(_bar(stamp, *candle))
        previous = candle[3]
    return rows


def _poi_result(prior_day_high=4030.0, lo=4008.0, hi=4012.0, side="bullish"):
    return {
        "pois": [{"id": f"H1|fvg|{side}|{lo:.2f}|{hi:.2f}|x", "tf": "H1",
                  "kind": "fvg", "side": side, "lo": lo, "hi": hi,
                  "level": (lo + hi) / 2, "mitigation": "intact", "age_bars": 6,
                  "distance_atr": 0.0, "priority": 3, "detail": "test gap"}],
        "levels": {"session_highs": [], "session_lows": [],
                   "prior_day_high": prior_day_high,
                   "prior_day_low": 4004.0},
    }


def _mirror(bars):
    out = []
    for bar in bars:
        out.append({"time": bar["time"], "open": 8000 - bar["open"],
                    "high": 8000 - bar["low"], "low": 8000 - bar["high"],
                    "close": 8000 - bar["close"], "volume": bar["volume"],
                    "spread": bar["spread"]})
    return out


def _run(bars, poi_result, start=ARM_INDEX, end=None, observer=None):
    observer = observer or choch.ChochObserver()
    records = []
    end = len(bars) - 1 if end is None else end
    for index in range(start, end + 1):
        _, new = observer.observe(bars, index, poi_result=poi_result)
        records.extend(new)
    return observer, records


# ------------------------------------------------------------- happy path

def test_bullish_setup_walks_the_five_states():
    bars = _bars()
    observer, records = _run(bars, _poi_result())
    assert [r["event"] for r in records] == [choch.EVENT_POI, choch.EVENT_SWEPT,
                                             choch.EVENT_CONFIRMED, choch.EVENT_RETEST]
    assert [r["state"] for r in records] == [choch.POI_TOUCHED, choch.SWEPT,
                                             choch.CHOCH_CONFIRMED, choch.RETEST_ZONE]
    status = observer.status()
    assert status["state"] == choch.RETEST_ZONE
    assert status["side"] == "long"
    assert status["checks"] == {"location": True, "right_level": True,
                                "body_close": True, "displacement": True}
    assert status["sweep"]["level"] == 3999.5           # external swing low raided
    assert status["choch"]["level"] == 4012.5           # external high that made the low
    assert status["entry_zone"]["kind"] == "fvg"
    assert status["invalidation"]["price"] == 3998.39   # 0.15 x ATR below the wick
    assert status["targets"][0]["price"] == 4020.5
    # Honesty gate: the nearest opposing liquidity is 0.95R from the zone mid,
    # under MIN_R (1.2), so the setup is displayed but is not alertable.
    assert status["best_r"] == 0.95
    assert status["alertable"] is False


def test_alertable_when_tp1_clears_the_configured_min_r():
    bars = _bars()
    observer, records = _run(bars, _poi_result(),
                             observer=choch.ChochObserver(min_r=0.5))
    assert records[-1]["event"] == choch.EVENT_RETEST
    assert records[-1]["alertable"] is True


def test_bearish_setup_is_the_mirror_image():
    bars = _mirror(_bars())
    # Mirroring p -> 8000 - p keeps the structure and swaps highs for lows.
    poi_result = _poi_result(prior_day_high=3996.0, lo=3988.0, hi=3992.0,
                             side="bearish")
    poi_result["levels"]["prior_day_low"] = 3970.0
    observer, records = _run(bars, poi_result)
    assert [r["event"] for r in records] == [choch.EVENT_POI, choch.EVENT_SWEPT,
                                             choch.EVENT_CONFIRMED, choch.EVENT_RETEST]
    status = observer.status()
    assert status["side"] == "short"
    assert status["direction"] == "down"
    assert status["choch"]["level"] == 3987.5
    assert status["invalidation"]["price"] > status["sweep"]["extreme"]


# -------------------------------------------------------------- the checks

def test_wick_only_break_is_not_a_body_close():
    # Spikes through the level but closes back below it: a sweep, not a CHoCH.
    bars = _bars(choch_bar=(4010.0, 4030.0, 4010.0, 4011.0))
    observer, records = _run(bars, _poi_result(), end=CHOCH_INDEX)
    assert choch.EVENT_CONFIRMED not in [r["event"] for r in records]
    assert observer.status()["state"] == choch.SWEPT
    assert observer.status()["checks"]["body_close"] is False


def test_small_body_without_fvg_fails_displacement():
    # Closes 0.4 above the level with a tiny body: body close yes, force no.
    bars = _bars(choch_bar=(4012.3, 4014.0, 4012.0, 4013.6))
    observer, records = _run(bars, _poi_result(), end=CHOCH_INDEX)
    assert choch.EVENT_CONFIRMED not in [r["event"] for r in records]
    assert observer.last_status["checks"]["body_close"] is True
    assert observer.last_status["checks"]["displacement"] is False


def test_location_check_rejects_a_late_choch(monkeypatch):
    monkeypatch.setattr(choch, "CHOCH_MAX_BARS", 0)
    bars = _bars()
    observer, records = _run(bars, _poi_result())
    assert choch.EVENT_CONFIRMED not in [r["event"] for r in records]
    assert observer.last_status["checks"]["location"] is False
    assert any("after the sweep" in m for m in observer.last_status["missing"])


def test_sweep_through_the_poi_without_a_choch_expires():
    # The retest and CHoCH bars are removed: the sweep is real, the reversal
    # never confirms, so the lifecycle must expire rather than stay armed.
    bars = _bars()[:SWEEP_INDEX + 1]
    observer = choch.ChochObserver()
    for index in range(ARM_INDEX, len(bars)):
        observer.observe(bars, index, poi_result=_poi_result())
    assert observer.status()["state"] == choch.SWEPT


def test_close_through_the_sweep_extreme_invalidates():
    # Sweep happens, then price closes below the wick instead of reversing:
    # that is continuation, and the setup must die rather than stay armed.
    bars = _bars()[:SWEEP_INDEX + 1]
    bars.append(_bar(bars[-1]["time"] + timedelta(minutes=5), 4007, 4008, 3990, 3992))
    observer, records = _run(bars, _poi_result())
    assert records[-1]["event"] == choch.EVENT_INVALID
    assert "continuation" in records[-1]["reason"]
    assert observer.status()["state"] == choch.INVALIDATED


def test_expiry_after_the_maximum_lifecycle(monkeypatch):
    monkeypatch.setattr(choch, "SETUP_MAX_BARS", 2)
    bars = _bars()[:ARM_INDEX + 4]
    observer = choch.ChochObserver()
    for index in range(ARM_INDEX, len(bars)):
        observer.observe(bars, index, poi_result=_poi_result())
    assert observer.status()["state"] == choch.EXPIRED
    assert observer.setup is None


def test_burned_point_of_interest_is_not_rearmed():
    bars = _bars()[:SWEEP_INDEX + 1]
    bars.append(_bar(bars[-1]["time"] + timedelta(minutes=5), 4007, 4008, 3990, 3992))
    observer, _ = _run(bars, _poi_result())
    assert observer.status()["state"] == choch.INVALIDATED
    assert _poi_result()["pois"][0]["id"] in observer.burned
    # Price returns to the same POI on a later bar: no re-announcement.
    back = dict(bars[-1])
    back_time = bars[-1]["time"] + timedelta(minutes=5)
    status, records = observer.observe(
        bars + [_bar(back_time, 3992, 4010, 3991, 4009)],
        len(bars), poi_result=_poi_result())
    assert records == [] and status["state"] == choch.IDLE


def test_consumed_poi_invalidates_before_the_sweep():
    bars = _bars()
    observer = choch.ChochObserver()
    for index in range(ARM_INDEX, SWEEP_INDEX):
        observer.observe(bars, index, poi_result=_poi_result())
    assert observer.status()["state"] == choch.POI_TOUCHED
    consumed = _poi_result()
    consumed["pois"][0]["mitigation"] = "consumed"
    status, records = observer.observe(bars, SWEEP_INDEX, poi_result=consumed)
    assert records[-1]["event"] == choch.EVENT_INVALID
    assert "consumed" in records[-1]["reason"]
    assert status["state"] == choch.INVALIDATED


def test_poi_dropping_out_of_the_snapshot_does_not_kill_the_setup():
    bars = _bars()
    observer = choch.ChochObserver()
    for index in range(ARM_INDEX, SWEEP_INDEX):
        observer.observe(bars, index, poi_result=_poi_result())
    empty = {"pois": [], "levels": _poi_result()["levels"]}
    status, _ = observer.observe(bars, SWEEP_INDEX, poi_result=empty)
    assert status["state"] == choch.SWEPT


def test_poor_first_target_is_not_alertable():
    bars = _bars()
    observer, records = _run(bars, _poi_result(prior_day_high=4016.0))
    assert choch.EVENT_RETEST in [r["event"] for r in records]
    assert observer.status()["targets"][0]["r"] < choch.MIN_R
    assert observer.status()["alertable"] is False


# ------------------------------------------------------- non-repainting

def test_evaluate_is_anchored_to_the_closed_bar():
    bars = _bars()
    setup = None
    before = choch.evaluate(bars, SWEEP_INDEX, setup=setup, poi_result=_poi_result())
    for bar in bars[SWEEP_INDEX + 1:]:
        bar["high"], bar["low"], bar["close"] = 9999.0, 1.0, 9999.0
    after = choch.evaluate(bars, SWEEP_INDEX, setup=setup, poi_result=_poi_result())
    assert before == after


def test_polling_the_same_index_does_not_re_emit():
    bars = _bars()
    observer = choch.ChochObserver()
    for index in range(ARM_INDEX, RETEST_INDEX + 1):
        _, records = observer.observe(bars, index, poi_result=_poi_result())
        assert len({r["event"] for r in records}) == len(records)
    first_status = observer.status()
    again, records = observer.observe(bars, RETEST_INDEX, poi_result=_poi_result())
    assert records == [] and again == first_status


def test_no_poi_means_idle_with_a_reason():
    bars = _bars()
    empty = {"pois": [], "levels": {"session_highs": [], "session_lows": []}}
    result = choch.evaluate(bars, ARM_INDEX, poi_result=empty)
    assert result["state"] == choch.IDLE and result["setup"] is None
    assert "POI" in result["status"]["reason"]


def test_short_history_is_refused_not_guessed():
    bars = _bars()[:20]
    result = choch.evaluate(bars, len(bars) - 1, poi_result=_poi_result())
    assert result["state"] == choch.IDLE
    assert "closed M5 bars" in result["status"]["reason"]


def test_record_shape_carries_the_read_only_plan():
    bars = _bars()
    _, records = _run(bars, _poi_result())
    retest = records[-1]
    for key in ("event", "state", "time", "price", "side", "lo", "hi",
                "entry", "stop", "t1", "r", "alertable", "reason"):
        assert key in retest
    assert retest["stop"] < retest["entry"] < retest["t1"]
    assert retest["side"] == "long"


# ---------------------------------------------------- structure primitives

def test_internal_pivot_is_not_an_external_swing():
    bars = _bars()
    pivots = structure.swings(bars, structure.DEFAULT_STRENGTH)
    external = {(p["kind"], p["index"]) for p in structure.external_swings(bars, len(bars) - 1)}
    internal = [p for p in pivots if (p["kind"], p["index"]) not in external]
    assert internal, "the 3-bar pivots inside the legs must not all be external"
    for pivot in structure.external_swings(bars, len(bars) - 1):
        assert pivot["confirmed_at"] >= pivot["index"] + structure.EXTERNAL_SPAN


def test_swing_origin_is_the_swing_that_produced_the_last_extreme():
    bars = _bars()
    pivots = structure.swings(bars, structure.DEFAULT_STRENGTH)
    local = len(bars) - 1
    up = structure.swing_origin(pivots, local, "up")
    down = structure.swing_origin(pivots, local, "down")
    assert up["pivot"]["kind"] == "high" and up["anchor"]["kind"] == "low"
    assert up["pivot"]["index"] < up["anchor"]["index"]
    assert down["pivot"]["kind"] == "low" and down["anchor"]["kind"] == "high"
    assert structure.swing_origin(pivots, local, "sideways") is None


# ------------------------------------------------------- rolling windows

def test_observer_advances_and_expires_on_fixed_length_rolling_window(monkeypatch):
    monkeypatch.setattr(choch, "SETUP_MAX_BARS", 3)
    full = _bars()
    window_len = ARM_INDEX + 1
    observer = choch.ChochObserver()
    # Arm on the right edge of a fixed-length window.
    w0 = full[:window_len]
    status, recs = observer.observe(w0, len(w0) - 1, poi_result=_poi_result())
    assert recs and recs[0]["event"] == choch.EVENT_POI
    assert status["bars_to_expiry"] == 3

    # Re-polling the exact same bar timestamp at the same index does nothing.
    again, recs_again = observer.observe(w0, len(w0) - 1, poi_result=_poi_result())
    assert recs_again == [] and again["time"] == status["time"]

    # Slide the window forward by 1 bar at a time (len stays fixed at window_len).
    seen_times = [status["time"]]
    for shift in range(1, 5):
        w = full[shift:shift + window_len]
        assert len(w) == window_len
        status, recs = observer.observe(w, len(w) - 1, poi_result=_poi_result())
        seen_times.append(status["time"])
    assert len(set(seen_times)) == 5
    assert status["state"] == choch.EXPIRED
    assert observer.setup is None


def test_rolling_window_enforces_sweep_max_bars_and_opposing_break():
    full = _bars()
    window_len = SWEEP_INDEX + 1
    poi_res = _poi_result()
    # Arm and sweep with window_len fixed so local index stays constant.
    setup = None
    for end in range(ARM_INDEX, SWEEP_INDEX + 1):
        w = full[max(0, end - window_len + 1):end + 1]
        res = choch.evaluate(w, len(w) - 1, setup=setup, poi_result=poi_res)
        setup = res["setup"]
    assert setup is not None and setup["state"] == choch.SWEPT

    # Insert 9 quiet bars after the sweep while keeping window_len constant.
    quiet = []
    t = full[SWEEP_INDEX]["time"]
    for k in range(1, 10):
        quiet.append(_bar(t + timedelta(minutes=5 * k), 4007.0, 4008.0, 4006.0, 4007.0))
    late_choch = _bar(t + timedelta(minutes=50), *CHOCH)
    extended = full[:SWEEP_INDEX + 1] + quiet + [late_choch]
    for end in range(SWEEP_INDEX + 1, len(extended)):
        w = extended[end - window_len + 1:end + 1]
        assert len(w) == window_len
        res = choch.evaluate(w, len(w) - 1, setup=setup, poi_result=poi_res)
        setup = res["setup"]
    assert res["state"] == choch.SWEPT
    assert res["status"]["checks"]["location"] is False
    assert any("after the sweep" in m for m in res["status"]["missing"])
