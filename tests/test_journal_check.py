"""The server-side check of recorded calls against the captured prices."""
import json
from datetime import datetime, timedelta

from gold_bot import engine, journal, journal_check
from tests.test_rule_eval import _walk


def _capture(directory, bars):
    directory.mkdir()
    with open(directory / "bars.jsonl", "w") as b, open(directory / "quotes.jsonl", "w") as q:
        for bar in bars:
            stamp = bar["time"].isoformat()
            b.write(json.dumps({"time_utc": stamp, **{k: bar[k] for k in
                    ("open", "high", "low", "close", "volume")}}) + "\n")
            q.write(json.dumps({"observed_at_utc": (bar["time"] + timedelta(seconds=30)).isoformat(),
                                "bid": bar["close"], "ask": bar["close"] + 0.1}) + "\n")


def test_recorded_calls_are_scored_against_random_entries(tmp_path, capsys):
    bars = _walk(3000)
    _capture(tmp_path / "capture", bars)
    book = journal.Journal(enabled=True, send_telegram=False, path=tmp_path / "j.jsonl")
    for i in range(100, 2900, 60):          # calls that know the next hour
        up = bars[i + 12]["close"] > bars[i]["close"]
        price, d = bars[i]["close"], 2.0 if up else -2.0
        book.open_from_record({"event": "ZONE_CALL", "time": bars[i]["time"].isoformat(),
                               "side": "long" if up else "short", "entry": price,
                               "stop": price - d, "t1": price + d}, "ZONE_CALL")
    book.open_from_record({"event": "ZONE_CALL", "time": "2001-01-01T00:00:00",
                           "side": "long", "entry": 10, "stop": 9, "t1": 11}, "ZONE_CALL")

    book.opened[0]["source"] = "CONSENSUS_READY"
    result = journal_check.check(book.opened, journal_check.captured_bars(tmp_path / "capture"))
    # Friday-night calls and the one with no captured bar are left out.
    assert result["calls"] + result["skipped"] == 48 and result["calls"] >= 40
    assert result["r"] > result["control"] + 0.3 and result["t"] > 3
    assert result["by_source"]["CONSENSUS_READY"][0] == 1
    assert "zone BUY/SELL NOW:" in journal_check.describe(result)

    journal_check.main(["--journal", str(book.path), "--capture", str(tmp_path / "capture")])
    out = capsys.readouterr().out
    assert f"{result['calls']} recorded would-be calls" in out
    assert "could not be scored" in out
    assert "Too early to tell" in out or "Beats random" in out


def test_nothing_recorded_yet(tmp_path, capsys):
    _capture(tmp_path / "capture", _walk(50))
    journal_check.main(["--journal", str(tmp_path / "none.jsonl"),
                        "--capture", str(tmp_path / "capture")])
    assert "Nothing to compare yet" in capsys.readouterr().out


def test_replaying_a_price_history_gives_the_calls_the_server_would_record(tmp_path, capsys):
    with open(engine.DEFAULT_CSV) as f:
        (tmp_path / "m5.csv").write_text("".join(f.readlines()[:621]))
    bars = engine.load_bars(tmp_path / "m5.csv", now=None)

    calls = journal_check.replay(bars, workers=1)
    assert calls and {c["source"] for c in calls} == {"ZONE_CALL"}
    for c in calls:
        sign = 1 if c["side"] == "long" else -1
        assert sign * (c["entry"] - c["stop"]) > 0 and sign * (c["tp1"] - c["entry"]) > 0
    later = journal_check.replay(bars, datetime.fromisoformat(calls[1]["time"]), workers=1)
    assert [c["time"] for c in later] == [c["time"] for c in calls[1:]]

    journal_check.main(["--csv", str(tmp_path / "m5.csv"), "--replay"])
    assert f"{len(calls)} recorded would-be calls" in capsys.readouterr().out
