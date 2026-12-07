from datetime import datetime

from scalp_dash import feed, levels


def test_session_labels():
    # Source clock is Europe/Athens (winter UTC+2). Jan: NY = Athens - 7h.
    # 10:00 NY -> 17:00 Athens -> RTH
    assert levels.session_of(datetime(2026, 1, 6, 17, 0))[0] == "RTH"
    # 19:00 NY on the 5th -> 02:00 Athens on the 6th -> overnight for the 6th
    s = levels.session_of(datetime(2026, 1, 6, 2, 0))
    assert s == ("ON", datetime(2026, 1, 6).date())
    # 16:30 NY -> 23:30 Athens -> gap
    assert levels.session_of(datetime(2026, 1, 6, 23, 30)) is None


def test_profile_poc_and_value_area():
    # each bar lies inside one 0.50 bin so the volume split is unambiguous
    bars = []
    for low, vol in [(99.0, 10), (99.5, 10), (100.0, 100), (100.5, 15), (101.0, 10)]:
        bars.append({"low": low, "high": low + 0.4, "volume": vol})
    p = levels.profile(bars)
    assert p["poc"] == 100.25
    assert p["val"] <= 100.0 and p["vah"] >= 100.5


def test_summary_on_sample_data():
    bars = feed.load_bars()
    s = levels.summary(bars)
    assert s["sessions"], "expected session profiles from the sample CSV"
    for p in s["sessions"]:
        assert p["val"] <= p["poc"] <= p["vah"]
