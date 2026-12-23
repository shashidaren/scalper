"""Another trader's zones are compared with what the app showed at that time."""
from datetime import datetime, timedelta

import pytest

from gold_bot import engine, zone_compare as Z


@pytest.fixture(scope="module")
def bars():
    return engine.load_bars(engine.DEFAULT_CSV, now=None)[:1500]


def _note(bars, i, side, lo, hi):
    return {"time": bars[i]["time"] + Z.M5, "side": side, "lo": lo, "hi": hi}


def test_notes_are_read_as_malaysia_time():
    note = Z.parse("2026-12-23 14:30 BUY 3,600.5 - 3598")
    assert note == {"time": datetime(2026, 12, 23, 6, 30), "side": "long",
                    "lo": 3598.0, "hi": 3600.5}
    assert Z.parse("2026-12-23 9:05 sell 3610 to 3612")["side"] == "short"
    for bad in ("buy 3598-3600", "2026-12-23 14:30 buy 3598",
                "2026-12-23 14:30 buy 3598-3598"):
        with pytest.raises(ValueError):
            Z.parse(bad)


def test_only_bars_closed_by_then_are_used(bars):
    t = bars[1300]["time"]
    assert Z.closed_bar(bars, t + Z.M5) == 1300
    assert Z.closed_bar(bars, t + Z.M5 - timedelta(minutes=1)) == 1299
    assert Z.closed_bar(bars, bars[-1]["time"] + timedelta(hours=2)) is None
    assert Z.closed_bar(bars, bars[0]["time"]) is None
    assert Z.app_zones(bars, 1300) == Z.app_zones(bars[:1301], 1300)


def test_the_apps_own_zone_matches_and_the_wrong_side_does_not(bars):
    i, zones = next((i, z) for i in range(1300, 1450)
                    if (z := Z.app_zones(bars, i)))
    z = zones[0]
    other = "short" if z["side"] == "long" else "long"
    far = z["hi"] + 500
    out = Z.compare([_note(bars, i, z["side"], z["lo"], z["hi"]),
                     _note(bars, i, z["side"], far, far + 2),
                     _note(bars, 0, "long", 1, 2) | {"time": datetime(2001, 1, 1)}],
                    bars, times=10)
    assert [bool(r["match"]) for r in out["rows"]] == [True, False, False]
    assert (out["compared"], out["matched"]) == (2, 1)
    assert out["rows"][1]["luck"] == 0 and 0 <= out["luck"] <= 1
    text = Z.describe(out, bars)
    assert "<- overlaps his" in text and "no recorded prices then" in text
    assert "Same zone: 1 of 2. By luck alone: about" in text
    assert Z.match({**z, "side": other},
                   [x for x in zones if x["side"] == z["side"]]) is None


def test_command_line(bars, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(Z, "RANDOM_TIMES", 3)
    path = tmp_path / "m5.csv"
    with open(engine.DEFAULT_CSV) as f:
        path.write_text("".join(f.readlines()[:1301]))
    last = engine.load_bars(path, now=None)[-1]
    local = (last["time"] + Z.M5 + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
    price = last["close"]
    Z.main([f"{local} buy {price - 5:.2f}-{price - 2:.2f}", "--csv", str(path)])
    out = capsys.readouterr().out
    assert f"price then: {price:.2f}" in out and "Too few to tell" in out
    with pytest.raises(SystemExit):
        Z.main(["buy 1-2", "--csv", str(path)])
