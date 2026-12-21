"""Tests for the Asian / London / New York session extremes."""
from datetime import datetime, timedelta

from gold_bot import sessions


def _bars(start: datetime, hours: float, *, base: float = 4000.0):
    rows = []
    count = int(hours * 12)
    for i in range(count):
        stamp = start + timedelta(minutes=5 * i)
        rows.append({"time": stamp, "open": base, "high": base + 0.5,
                     "low": base - 0.5, "close": base, "volume": 100.0,
                     "spread": 0.3})
    return rows


def _at(day: datetime, hour: int, minute: int = 0) -> datetime:
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


# ------------------------------------------------------------------ labels

def test_session_of_maps_the_three_cash_sessions():
    day = datetime(2026, 1, 15)
    assert sessions.session_of(_at(day, 3)) == "asia"        # 12:00 Tokyo
    assert sessions.session_of(_at(day, 9)) == "london"      # 09:00 London
    assert sessions.session_of(_at(day, 15)) == "ny"         # 10:00 ET
    assert sessions.session_of(_at(day, 23)) is None         # outside all three


def test_session_of_is_dst_aware_not_a_fixed_offset():
    winter = datetime(2026, 1, 15, 13, 0)      # 08:00 ET — before the NY cash open
    summer = datetime(2026, 7, 15, 13, 0)      # 09:00 EDT — still before the open
    assert sessions.session_of(winter) == "london"
    assert sessions.session_of(summer) == "london"
    # 14:35 UTC is 09:35 ET in winter (open) but 10:35 EDT in summer (also open).
    assert sessions.session_of(datetime(2026, 1, 15, 14, 35)) == "ny"
    assert sessions.session_of(datetime(2026, 7, 15, 14, 35)) == "ny"
    # 17:30 UTC: London closed (17:30 GMT), but still 12:30 ET -> NY only.
    assert sessions.session_of(datetime(2026, 1, 15, 17, 30)) == "ny"
    assert sessions.session_of(datetime(2026, 7, 15, 16, 30)) == "ny"


def test_trading_day_rolls_at_1800_new_york():
    # 18:00 EST is 23:00 UTC; the roll is not a UTC boundary.
    assert sessions.trading_day(datetime(2026, 1, 15, 20, 0)).isoformat() == "2026-01-15"
    assert sessions.trading_day(datetime(2026, 1, 15, 23, 1)).isoformat() == "2026-01-16"
    # DST: 18:00 EDT is 22:00 UTC, not 23:00.
    assert sessions.trading_day(datetime(2026, 7, 15, 21, 59)).isoformat() == "2026-07-15"
    assert sessions.trading_day(datetime(2026, 7, 15, 22, 1)).isoformat() == "2026-07-16"


# ---------------------------------------------------------------- extremes

def test_overlap_bars_count_for_both_london_and_new_york():
    day = datetime(2026, 1, 15)
    bars = _bars(day, 24)                       # 00:00 -> 24:00 UTC, 288 bars
    spike = _at(day, 15, 0)                     # 10:00 ET = inside London *and* NY
    for bar in bars:
        if bar["time"] == spike:
            bar["high"] = 4050.0
    out = sessions.extremes(bars, len(bars) - 1)
    assert out["ready"] is True
    assert out["sessions"]["london"]["high"] == 4050.0
    assert out["sessions"]["ny"]["high"] == 4050.0
    assert out["sessions"]["asia"]["high"] < 4050.0


def test_running_session_is_developing_and_never_a_level():
    day = datetime(2026, 1, 15)
    bars = _bars(day, 20)                       # ends 20:00 UTC: London shut, NY open
    out = sessions.extremes(bars, len(bars) - 1)
    assert "ny" not in out["sessions"]
    assert out["developing"] is not None and out["developing"]["name"] == "ny"
    assert out["developing"]["complete"] is False
    # London (08:00-17:00 UTC) already finished, so only NY is running.
    assert out["sessions"]["london"]["high"] == 4000.5


def test_completed_sessions_use_their_own_windows():
    day = datetime(2026, 1, 15)
    bars = _bars(day, 23)                       # past 22:00 UTC -> all three done
    for bar in bars:
        if bar["time"] == _at(day, 2):          # Asia only
            bar["low"] = 3990.0
        if bar["time"] == _at(day, 20):         # NY only (London closed at 17:00)
            bar["high"] = 4040.0
    out = sessions.extremes(bars, len(bars) - 1)
    assert out["sessions"]["asia"]["low"] == 3990.0
    assert out["sessions"]["ny"]["high"] == 4040.0
    assert out["sessions"]["london"]["high"] < 4040.0


def test_prior_day_appears_only_once_the_day_is_complete():
    start = datetime(2026, 1, 15)
    day_one = _bars(start, 24)
    day_two = [{**bar, "time": bar["time"] + timedelta(days=1)}
               for bar in _bars(start, 24)]
    for bar in day_two:
        if bar["time"] == _at(start + timedelta(days=1), 15):
            bar["high"] = 4075.0
    # While the first day is still running there is no completed prior day.
    assert sessions.extremes(day_one, 200)["prior_day"] is None
    # Once the roll passes 18:00 ET, day one becomes the prior day.
    assert sessions.extremes(day_one, len(day_one) - 1)["prior_day"]["date"] == "2026-01-15"

    more = day_one + day_two
    out = sessions.extremes(more, len(more) - 1)
    assert out["prior_day"] is not None
    assert out["prior_day"]["date"] == "2026-01-16"
    assert out["prior_day"]["high"] == 4075.0


def test_extremes_read_only_bars_through_the_requested_index():
    day = datetime(2026, 1, 15)
    bars = _bars(day, 24)
    index = 200
    first = sessions.extremes(bars, index)
    for bar in bars[index + 1:]:
        bar["high"], bar["low"], bar["close"] = 9999.0, 1.0, 9999.0
    assert sessions.extremes(bars, index) == first


def test_empty_and_short_input_is_reported_not_guessed():
    assert sessions.extremes([])["ready"] is False
    short = _bars(datetime(2026, 1, 15), 1)
    out = sessions.extremes(short, len(short) - 1)
    assert out["ready"] is False and out["reason"]


def test_developing_session_prefers_ny_during_london_ny_overlap():
    # 2026-01-15 14:55 UTC is 09:55 ET (inside both London and NY sessions).
    bars = _bars(datetime(2026, 1, 15, 0, 0), 15)
    out = sessions.extremes(bars, len(bars) - 1)
    assert out["developing"] is not None
    assert out["developing"]["name"] == sessions.session_of(bars[-1]["time"]) == "ny"
