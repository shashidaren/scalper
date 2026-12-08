from datetime import datetime

from gold_bot import engine, levels


def test_session_labels():
    # 10:00 New York (UTC source clock 14:00 in winter) -> RTH
    assert levels.session_of(datetime(2026, 1, 6, 15, 0))[0] == "RTH"
    # 19:00 NY on the 5th = overnight for the 6th
    s = levels.session_of(datetime(2026, 1, 6, 0, 0))  # 19:00 NY on 5th (UTC clock)
    assert s[0] == "ON"
    # CORRECTED 2026-12-08: 16:30 NY used to be called "no session", but the
    # feed trades until 17:00 ET and prints every bar of it (48/day on the
    # bundled CSV). It belongs to the RTH that is still running.
    assert levels.session_of(datetime(2026, 1, 6, 21, 30)) == ("RTH", datetime(2026, 1, 6).date())
    assert levels.session_of(datetime(2026, 1, 6, 21, 55))[0] == "RTH"   # 16:55 NY
    assert levels.session_of(datetime(2026, 1, 6, 23, 0))[0] == "ON"     # 18:00 NY
    # no timestamp is session-less any more: VWAP can never reset mid-block
    for h in range(24):
        assert levels.session_of(datetime(2026, 1, 6, h, 0)) is not None


def test_real_data_has_no_session_less_bars():
    """The bundled CSV has bars in 16:00-16:55 ET every day. None of them may
    be session-less (that made each one its own one-bar VWAP)."""
    from zoneinfo import ZoneInfo

    from gold_bot import engine
    NY = ZoneInfo("America/New_York")
    bars = engine.load_bars()
    assert all(levels.session_of(b["time"]) is not None for b in bars)
    late = [b for b in bars
            if b["time"].replace(tzinfo=levels.SOURCE_TZ).astimezone(NY).hour == 16]
    assert late, "the bundled feed should still be printing bars at 16:xx ET"
    for b in late:                      # each is RTH of that ET day, not a fake gap
        kind, day = levels.session_of(b["time"])
        assert kind == "RTH"
        assert day == b["time"].replace(tzinfo=levels.SOURCE_TZ).astimezone(NY).date()


def test_profile_poc_and_value_area():
    # each bar lies inside one 0.50 bin so the volume split is unambiguous
    bars = []
    for low, vol in [(99.0, 10), (99.5, 10), (100.0, 100), (100.5, 15), (101.0, 10)]:
        bars.append({"low": low, "high": low + 0.4, "volume": vol})
    p = levels.profile(bars)
    assert p["poc"] == 100.25
    assert p["val"] <= 100.0 and p["vah"] >= 100.5


def test_summary_on_sample_data():
    bars = engine.load_bars()
    s = levels.summary(bars)
    assert s["sessions"], "expected session profiles from the sample CSV"
    for p in s["sessions"]:
        assert p["val"] <= p["poc"] <= p["vah"]
