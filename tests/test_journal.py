import json

from gold_bot.journal import Journal, summarize


class FakeTelegram:
    enabled = False

    def stamp(self, value=None):
        return str(value or "now")

    def send(self, text, silent=False):
        raise AssertionError("disabled fake telegram should not send")


def test_open_close_persistence_and_report(tmp_path):
    path = tmp_path / "journal.jsonl"
    j = Journal(FakeTelegram(), enabled=True, send_telegram=True, path=path, max_hold_bars=2)
    rec = {"event": "CONSENSUS_READY", "time": "2026-01-01T00:00:00", "price": 100,
           "side": "long", "entry": 100, "stop": 98, "t1": 104, "t2": 106,
           "t3": 108, "risk": 2, "votes_for": 6, "total_votes": 7,
           "strength": "strong"}
    opened = j.open_from_record(rec, "CONSENSUS_READY")
    assert opened and opened["journal_id"] == 1
    assert j.open_from_record({**rec, "event": "CONSENSUS_WAIT"}, "CONSENSUS_READY") is None
    # Ignore signal candle, count subsequent candles only, then time out.
    bars = [
        {"time": "2026-01-01T00:00:00", "high": 101, "low": 99, "close": 100},
        {"time": "2026-01-01T00:05:00", "high": 102, "low": 99, "close": 101},
        {"time": "2026-01-01T00:10:00", "high": 103, "low": 99, "close": 102},
    ]
    assert j.check_outcomes(bars, 2)[0]["outcome"] == "timeout"
    assert j.closed[0]["bars_held"] == 2
    report = summarize(j.opened, j.closed)
    assert report["overall"]["closed"] == 1
    assert report["overall"]["expectancy_r"] == 1
    reloaded = Journal(FakeTelegram(), enabled=False, path=path)
    assert reloaded.closed[0]["outcome"] == "timeout"
    assert reloaded.open_trades == {}
    assert len(path.read_text().splitlines()) == 2


def test_conservative_stop_precedence_and_unknown_excluded(tmp_path):
    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=tmp_path / "j.jsonl")
    rec = {"event": "TRIGGER", "time": "2026-01-01T00:00:00", "price": 100,
           "side": "short", "entry": 100, "stop": 102, "t1": 96, "risk": 2}
    j.open_from_record(rec, "ZONE_TRIGGER")
    bars = [{"time": "2026-01-01T00:05:00", "high": 103, "low": 95, "close": 99}]
    assert j.check_outcomes(bars, 0)[0]["outcome"] == "stop"
    j.open_from_record({**rec, "time": "2026-01-01T00:10:00"}, "ZONE_TRIGGER")
    j.close_unknown("gap")
    report = summarize(j.opened, j.closed)
    assert report["closed"] == 2
    assert report["overall"]["stop"] == 1
    assert report["overall"]["expectancy_r"] == -1
    assert json.loads((tmp_path / "j.jsonl").read_text().splitlines()[-1])["outcome"] == "unknown_gap"


def test_skips_non_actionable_or_missing_levels(tmp_path):
    j = Journal(FakeTelegram(), enabled=True, path=tmp_path / "j.jsonl")
    assert j.open_from_record({"event": "TRIGGER", "side": "long"}, "ZONE") is None
    assert j.open_from_record({"event": "CONSENSUS_READY", "side": "long",
                               "entry": 100, "stop": 100, "t1": 101}, "CONSENSUS") is None
    assert not (tmp_path / "j.jsonl").exists()
