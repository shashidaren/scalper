import json

from gold_bot.journal import Journal, summarize, today_view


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


def _open(jid, time, side="long"):
    return {"type": "open", "journal_id": jid, "time": time, "side": side,
            "source": "CONSENSUS", "entry": 4000.0, "stop": 3990.0, "tp1": 4010.0}


def test_today_view_local_day_boundary_and_outcome_merge():
    from datetime import date

    opens = [
        _open(1, "2026-12-18 20:30:00"),               # Dec 19 04:30 at UTC+8
        _open(2, "2026-12-18 02:00:00", side="short"),  # Dec 18 10:00 at UTC+8
        _open(3, "not-a-time"),                         # unparseable: skipped
    ]
    closes = [{"journal_id": 1, "outcome": "tp1", "r": 0.98, "exit": 4009.8,
               "time": "2026-12-18 20:50:00", "bars_held": 4}]

    view = today_view(opens, closes, date(2026, 12, 19), 480)
    assert [tr["journal_id"] for tr in view["trades"]] == [1]
    trade = view["trades"][0]
    assert trade["status"] == "tp1" and trade["r"] == 0.98 and trade["bars_held"] == 4
    assert view["summary"]["opened"] == 1 and view["summary"]["closed"] == 1
    assert view["summary"]["tp1"] == 1 and view["summary"]["net_r"] == 0.98

    view18 = today_view(opens, closes, date(2026, 12, 18), 480)
    assert [tr["journal_id"] for tr in view18["trades"]] == [2]
    assert view18["trades"][0]["status"] == "open"
    assert view18["summary"]["still_open"] == 1 and view18["summary"]["net_r"] == 0.0


def test_today_view_utc_day_and_empty():
    from datetime import date

    opens = [_open(1, "2026-12-18 20:30:00"),
             _open(2, "2026-12-18 02:00:00", side="short")]
    closes = [{"journal_id": 2, "outcome": "stop", "r": -1.02, "exit": 4010.2,
               "time": "2026-12-18 02:25:00", "bars_held": 5}]
    view = today_view(opens, closes, date(2026, 12, 18), 0)
    assert [tr["journal_id"] for tr in view["trades"]] == [1, 2]  # journal order
    assert view["summary"]["closed"] == 1 and view["summary"]["stop"] == 1
    assert view["summary"]["net_r"] == -1.02

    empty = today_view([], [], date(2026, 12, 18), 480)
    assert empty["trades"] == [] and empty["summary"]["opened"] == 0
    assert empty["date"] == "2026-12-18" and empty["tz_offset_min"] == 480
