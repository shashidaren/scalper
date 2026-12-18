"""Tests for the server-side liquidity-proxy model (`gold_bot/liquidity.py`).

The fixtures mirror `tests/js/trade_chart.test.js` cases for the browser
`liquidityModel` on purpose: the Python port must produce the same level,
flag ids and headline for the same inputs, so the Telegram state and the
/chart` card can never disagree about which state we are in.
"""
from datetime import datetime, timedelta

from gold_bot import liquidity


def _bars(count=12, spread=0.15, volume=100):
    start = datetime(2026, 12, 15, 8, 5)
    return [{"time": start + timedelta(minutes=5 * i), "open": 100.0,
             "high": 101.0, "low": 99.0, "close": 100.0,
             "volume": volume, "spread": spread} for i in range(count)]


def _status(bid=100.0, ask=100.10, **over):
    status = {"active": True, "connected": True, "quote_fresh": True,
              "market_data_stale": False, "bid": bid, "ask": ask,
              "quote_time_utc": "2026-12-15T12:00:00"}
    status.update(over)
    return status


def _result(atr=1.0, rvol=1.0):
    return {"ready": True, "atr": atr, "facts": {"relative_volume": rvol}}


def _structure(sweeps=(), swing_high=None, swing_low=None):
    return {"ready": True, "sweeps": list(sweeps),
            "swing_high": swing_high, "swing_low": swing_low}


def _ids(model):
    return [flag["id"] for flag in model["flags"]]


# --------------------------------------------------------------- freshness

def test_withheld_on_stale_or_disconnected_feed():
    for over in ({"quote_fresh": False}, {"connected": False},
                 {"active": False}, {"market_data_stale": True}):
        model = liquidity.evaluate(_bars(), _status(**over), result=_result(),
                                   structure_result=_structure())
        assert model["fresh"] is False
        assert model["level"] == "withheld"
        assert model["headline"] == "Withheld — stale feed"
        assert model["flags"] == [] and model["sweeps"] == []
        assert model["metrics"]["spread_median"] is None
    # A missing freshness field is not fresh either (JS parity).
    status = _status()
    del status["market_data_stale"]
    assert liquidity.evaluate(_bars(), status)["level"] == "withheld"


# ------------------------------------------------------------ level / flags

def test_high_case_matches_the_browser_fixture():
    sweeps = [{"kind": "sweep_high", "direction": "down", "price": 100.9,
               "extreme": 101.2, "time": "2026-12-15T09:00:00",
               "detail": "took swing high"}]
    structure = _structure(
        sweeps,
        swing_high={"price": 100.9, "confirmed": True},
        swing_low={"price": 99.3, "confirmed": True})
    model = liquidity.evaluate(
        _bars(), _status(100.85, 101.20), result=_result(rvol=2.3),
        structure_result=structure, timing_status="WAIT — SPREAD")
    assert model["fresh"] is True and model["level"] == "high"
    assert set(_ids(model)) == {"spread_gate", "spread_spike", "rvol_high",
                                "recent_sweep", "swing_near"}
    assert model["headline"].startswith("HIGH · Spread gate blocked")
    assert model["metrics"]["spread_gate_blocked"] is True
    assert model["metrics"]["spread_median"] == 0.15
    assert model["metrics"]["spread_sample_count"] == 12
    assert model["metrics"]["near_level"]["kind"] == "swing high"


def test_watch_band_matches_the_browser_fixture():
    model = liquidity.evaluate(
        _bars(spread=0.125), _status(100.0, 100.20),
        result=_result(rvol=1.7), structure_result=_structure(),
        timing_status="WAIT — BUY CONFIRMATION")
    assert model["level"] == "watch"
    assert set(_ids(model)) == {"spread_near_limit", "spread_widening",
                                "rvol_watch"}
    assert model["headline"].startswith("WATCH · Spread nearing ATR limit")


def test_clean_market_is_ok_with_no_flags():
    model = liquidity.evaluate(_bars(), _status(100.0, 100.10),
                               result=_result(), structure_result=_structure())
    assert model["level"] == "ok"
    assert model["headline"] == "Normal · no elevated proxy flags"
    assert model["flags"] == []


def test_zero_spread_is_a_blocked_high_gate_not_ok():
    model = liquidity.evaluate(_bars(), _status(100.0, 100.0),
                               result=_result(), structure_result=_structure())
    assert model["metrics"]["spread_gate_blocked"] is True
    assert "zero or negative" in model["flags"][0]["detail"]
    assert model["level"] == "high"


def test_spread_gate_can_come_from_timing_status_alone():
    # JS ORs `timing.status.includes('SPREAD')` into the gate even when the
    # raw quote sample happens to look fine.
    model = liquidity.evaluate(_bars(), _status(100.0, 100.10),
                               result=_result(), structure_result=_structure(),
                               timing_status="WAIT — SPREAD")
    assert model["metrics"]["spread_gate_blocked"] is True
    assert model["level"] == "high"


def test_thin_spread_baseline_leaves_median_null_and_stays_ok():
    model = liquidity.evaluate(_bars(count=6), _status(100.0, 100.10),
                               result=_result(atr=2.0),
                               structure_result=_structure())
    assert model["level"] == "ok"
    assert model["metrics"]["spread_median"] is None
    assert model["metrics"]["spread_ratio"] is None
    assert model["metrics"]["spread_sample_count"] == 6
    assert model["metrics"]["flow_baseline"] is None


def test_missing_atr_and_rvol_degrade_without_flags():
    model = liquidity.evaluate(_bars(), _status(100.0, 100.10), result=None,
                               structure_result=None)
    assert model["level"] == "ok"
    assert model["metrics"]["spread_atr"] is None
    assert model["metrics"]["rvol"] is None


def test_sweeps_are_filtered_sanitised_and_directional():
    structure = _structure([
        {"kind": "sweep_low", "price": 99.0, "extreme": 98.8,
         "time": "2026-12-15T09:05:00"},                      # direction inferred up
        {"kind": "bos", "price": 1.0, "extreme": 1.0, "time": "x"},   # wrong kind
        {"kind": "sweep_high", "price": "bad", "extreme": 1.0, "time": "x"},
        {"kind": "sweep_high", "price": 101.0, "extreme": 101.2},     # no time
    ])
    model = liquidity.evaluate(_bars(), _status(), result=_result(),
                               structure_result=structure)
    assert len(model["sweeps"]) == 1
    sweep = model["sweeps"][0]
    assert sweep["kind"] == "sweep_low" and sweep["direction"] == "up"
    assert sweep["detail"] == ""
    assert "recent_sweep" in _ids(model)
    # Unready structure contributes no sweeps at all.
    structure["ready"] = False
    model = liquidity.evaluate(_bars(), _status(), result=_result(),
                               structure_result=structure)
    assert model["sweeps"] == []


def test_near_swing_requires_confirmed_swing_within_threshold():
    far = _structure(swing_high={"price": 105.0, "confirmed": True})
    model = liquidity.evaluate(_bars(), _status(), result=_result(),
                               structure_result=far)
    assert model["metrics"]["near_level"] is None
    unconfirmed = _structure(swing_high={"price": 100.2, "confirmed": False})
    model = liquidity.evaluate(_bars(), _status(), result=_result(),
                               structure_result=unconfirmed)
    assert model["metrics"]["near_level"] is None
    assert "swing_near" not in _ids(model)


# --------------------------------------------------------- session windows

def test_session_windows_match_the_browser_clock():
    cases = [
        ("2026-12-15T12:00:00", []),                       # quiet Tue 07:00 ET
        ("2026-12-15T13:30:00", ["us_macro_clock"]),       # Tue 08:30 ET
        ("2026-12-15T14:30:00", ["rth_open"]),             # Tue 09:30 ET
        ("2026-12-15T22:05:00", ["rollover"]),             # Tue 17:05 ET
        ("2026-07-14T13:30:00", ["rth_open"]),             # summer EDT 09:30
        ("2026-12-18T20:30:00", ["weekend_close"]),        # Fri 20:30 UTC
    ]
    for stamp, expected in cases:
        windows = liquidity.session_liquidity_window(stamp)
        assert [w["id"] for w in windows] == expected, stamp
    assert liquidity.session_liquidity_window("not-a-date") == []
    assert liquidity.session_liquidity_window(None) == []


def test_session_window_enters_the_flags_as_watch():
    model = liquidity.evaluate(_bars(), _status(quote_time_utc="2026-12-15T22:05:00"),
                               result=_result(), structure_result=_structure())
    assert model["level"] == "watch"
    assert "rollover" in _ids(model)
    assert model["metrics"]["session_windows"][0]["id"] == "rollover"


# ------------------------------------------------------------------ helpers

def test_median_and_flow_summary_basics():
    assert liquidity.median([]) is None
    assert liquidity.median([0, -1, "x"]) is None
    assert liquidity.median([3.0, 1.0, 2.0]) == 2.0
    assert liquidity.median([1.0, 2.0, 3.0, 4.0]) == 2.5
    summary = liquidity.flow_summary(_bars(count=12, spread=0.15))
    assert summary["spread_median"] == 0.15
    assert summary["spread_alert"] == 0.30
    assert summary["last_spread"] == 0.15
