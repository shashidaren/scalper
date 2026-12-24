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
           "side": "short", "entry": 100, "stop": 102, "t1": 96, "risk": 2,
           "fill": 100}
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


def test_a_short_exits_on_the_ask_and_its_excursions_point_the_right_way(tmp_path):
    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=tmp_path / "j.jsonl")
    rec = {"event": "ZONE_CALL", "time": "2026-01-01T00:00:00", "price": 4000,
           "side": "short", "entry": 4000, "stop": 4010, "t1": 3990, "risk": 10}
    j.open_from_record(rec, "ZONE_CALL")
    # MT5 bars are bid prices: with a 0.50 spread the ask reaches 3990.3 (not
    # the 3990 target) on the first bar and 4010.1 (the stop) on the second.
    bars = [{"time": "2026-01-01T00:05:00", "high": 4004, "low": 3989.8, "close": 4000, "spread": 0.5},
            {"time": "2026-01-01T00:10:00", "high": 4009.6, "low": 3999, "close": 4005, "spread": 0.5}]
    assert j.check_outcomes(bars, 0) == []
    closed = j.check_outcomes(bars, 1)[0]
    assert closed["outcome"] == "stop" and closed["r"] == -1
    assert closed["mfe_r"] == 0.97 and closed["mae_r"] == -1.01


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


def test_live_datetime_bar_hits_stop_after_iso_signal(tmp_path):
    """Live bars use datetime, while consensus emits an ISO T timestamp."""
    from datetime import datetime

    path = tmp_path / "j.jsonl"
    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=path)
    j.open_from_record({"event": "CONSENSUS_READY", "time": "2026-12-21T08:05:00",
                        "side": "long", "entry": 3673.27, "stop": 3668.01,
                        "t1": 3677.79}, "CONSENSUS_READY")
    bars = [
        # The signal candle itself does not count, even when it hit the stop.
        {"time": datetime(2026, 12, 21, 8, 5), "high": 3674, "low": 3667, "close": 3673},
        {"time": datetime(2026, 12, 21, 8, 10), "high": 3674, "low": 3667, "close": 3669},
    ]
    result = j.check_outcomes(bars, 1)
    assert len(result) == 1 and result[0]["outcome"] == "stop"
    assert result[0]["bars_held"] == 1
    assert Journal(FakeTelegram(), enabled=False, path=path).closed[0]["outcome"] == "stop"


def test_mixed_timestamps_timeout_counts_each_bar_once(tmp_path):
    from datetime import datetime, timedelta, timezone

    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=tmp_path / "j.jsonl")
    start = datetime(2026, 12, 21, 23, 30)
    j.open_from_record({"event": "CONSENSUS_READY", "time": start.isoformat() + "+00:00",
                        "side": "short", "entry": 100, "stop": 102, "t1": 98},
                       "CONSENSUS_READY")
    def bar(t):
        return {"time": t, "high": 101, "low": 99, "close": 100}

    # Equivalent timezone representations and the signal bar must not count.
    same = (start.replace(tzinfo=timezone.utc)
            .astimezone(timezone(timedelta(hours=8))).isoformat())
    assert not j.check_outcomes([bar(same)], 0)
    for n in range(1, 12):
        b = bar(start + timedelta(minutes=5 * n))
        assert not j.check_outcomes([b, b], 1)  # duplicate snapshot/bar
        assert j.open_trades[1]["bars_held"] == n
    last = bar((start + timedelta(minutes=60)).isoformat() + "Z")
    result = j.check_outcomes([last], 0)
    assert len(result) == 1 and result[0]["outcome"] == "timeout"
    assert result[0]["bars_held"] == 12


def test_mixed_timestamp_short_tp_and_stop_first(tmp_path):
    from datetime import datetime

    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=tmp_path / "j.jsonl")
    rec = {"event": "CONSENSUS_READY", "time": "2026-12-21T09:15:00", "side": "short",
           "entry": 3670.88, "stop": 3677.06, "t1": 3664.47}
    j.open_from_record(rec, "CONSENSUS_READY")
    result = j.check_outcomes([{"time": datetime(2026, 12, 21, 9, 20),
                                "high": 3671, "low": 3664, "close": 3665}], 0)
    assert result[0]["outcome"] == "tp1" and result[0]["bars_held"] == 1
    j.open_from_record(rec, "CONSENSUS_READY")
    result = j.check_outcomes([{"time": datetime(2026, 12, 21, 9, 20),
                                "high": 3678, "low": 3664, "close": 3665}], 0)
    assert result[0]["outcome"] == "stop"


def test_outcome_tracking_marks_missing_closed_bars_unknown(tmp_path):
    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=tmp_path / "j.jsonl")
    j.open_from_record({"event": "CONSENSUS_READY", "time": "2026-12-21T08:05:00",
                        "side": "long", "entry": 100, "stop": 98, "t1": 102},
                       "CONSENSUS_READY")
    # The first available bar is ten minutes after the signal: do not infer
    # whether stop or target was hit during the missing interval.
    result = j.check_outcomes([
        {"time": "2026-12-21T08:15:00", "high": 103, "low": 97, "close": 100},
    ], 0)
    assert len(result) == 1 and result[0]["outcome"] == "unknown_gap"
    assert result[0]["r"] is None
    assert "history has a gap" in result[0]["reason"]


def test_invalid_timestamp_fails_closed_instead_of_guessing(tmp_path):
    import pytest

    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=tmp_path / "j.jsonl")
    j.open_from_record({"event": "CONSENSUS_READY", "time": "2026-12-21T08:05:00",
                        "side": "long", "entry": 100, "stop": 98, "t1": 102},
                       "CONSENSUS_READY")
    with pytest.raises(ValueError, match="bar timestamp"):
        j.check_outcomes([{"time": "not a date", "high": 101, "low": 99, "close": 100}], 0)
    assert j.open_trades[1]["bars_held"] == 0


def test_today_view_exposes_reason_and_null_net_r_when_all_closed_unknown():
    from datetime import date

    opens = [
        _open(1, "2026-12-21T00:05:00"),
        _open(2, "2026-12-21T01:15:00", side="short"),
        _open(3, "2026-12-22T01:00:00"),
        _open(4, "2026-12-22T02:00:00", side="short"),
        _open(5, "2026-12-22T03:00:00"),
    ]
    closes = [
        {"journal_id": 1, "outcome": "unknown_gap", "r": None, "exit": 3672.4,
         "time": "2026-12-21T06:46:00+00:00", "bars_held": 0,
         "reason": "Service restarted; bars during downtime are unobserved"},
        {"journal_id": 2, "outcome": "unknown_gap", "r": None, "exit": 3670.14,
         "time": "2026-12-21T06:46:00+00:00", "bars_held": 0,
         "reason": "Feed gap or stale feed; outcome is unknown"},
        {"journal_id": 3, "outcome": "unknown_gap", "r": None, "exit": 4000.0,
         "time": "2026-12-22T01:10:00+00:00", "bars_held": 0,
         "reason": "Alert queue overflow; bars were missed"},
        {"journal_id": 4, "outcome": "tp1", "r": 0.98, "exit": 3990.2,
         "time": "2026-12-22T02:15:00+00:00", "bars_held": 3,
         "reason": "first hypothetical target reached"},
    ]

    all_unknown = today_view(opens, closes, date(2026, 12, 21), 480)
    assert all_unknown["summary"]["closed"] == 2
    assert all_unknown["summary"]["unknown"] == 2
    assert all_unknown["summary"]["net_r"] is None
    assert [tr["reason"] for tr in all_unknown["trades"]] == [
        "Service restarted; bars during downtime are unobserved",
        "Feed gap or stale feed; outcome is unknown",
    ]

    mixed = today_view(opens, closes, date(2026, 12, 22), 0)
    assert mixed["summary"]["closed"] == 2 and mixed["summary"]["still_open"] == 1
    assert mixed["summary"]["net_r"] == 0.98
    assert mixed["trades"][0]["reason"] == "Alert queue overflow; bars were missed"
    assert mixed["trades"][1]["reason"] == "first hypothetical target reached"
    assert mixed["trades"][2]["reason"] is None


def test_zone_call_records_open_outcome_and_report(tmp_path):
    """A zone-call NOW record journals like any signal (source ZONE_CALL)."""
    from datetime import date

    j = Journal(FakeTelegram(), enabled=True, send_telegram=False,
                path=tmp_path / "j.jsonl")
    rec = {"event": "ZONE_CALL", "time": "2026-01-01T00:00:00", "price": 3666,
           "side": "short", "entry": 3666, "stop": 3673, "t1": 3652,
           "t2": 3648, "t3": 3638, "risk": 7, "kind": "Order block (M5)",
           "votes_for": 2, "total_votes": 7, "strength": "zone NOW",
           "confluence": "4/6 zone checks", "fill": 3666}
    opened = j.open_from_record(rec, "ZONE_CALL")
    assert opened and opened["source"] == "ZONE_CALL"
    assert opened["tp1"] == 3652 and opened["tp3"] == 3638
    # Next closed bar trades through TP1 (3652): outcome tp1 at +2R.
    bars = [{"time": "2026-01-01T00:05:00", "high": 3668, "low": 3650, "close": 3655}]
    closes = j.check_outcomes(bars, 0)
    assert closes[0]["outcome"] == "tp1" and closes[0]["r"] == 2.0
    # Non-journalable events still rejected.
    assert j.open_from_record({**rec, "event": "ZONE_WATCHING"}, "ZONE_CALL") is None
    # Report and Today view surface the source for later review.
    report = summarize(j.opened, j.closed)
    assert report["by_source"]["ZONE_CALL"]["expectancy_r"] == 2.0
    view = today_view(j.opened, j.closed, date(2026, 1, 1), 0)
    assert view["trades"][0]["source"] == "ZONE_CALL"
    assert view["trades"][0]["status"] == "tp1"
    assert view["summary"]["net_r"] == 2.0
    # Persisted to disk for journal_report / restart recovery.
    reloaded = Journal(FakeTelegram(), enabled=False, path=tmp_path / "j.jsonl")
    assert reloaded.opened[0]["source"] == "ZONE_CALL"
    assert reloaded.closed[0]["outcome"] == "tp1"


def test_open_records_market_context(tmp_path):
    j = Journal(FakeTelegram(), enabled=True, path=tmp_path / "j.jsonl")
    ctx = {"guide_price": 4000.0, "atr": 12.5, "spread": 0.4,
           "regime": "bullish", "mode": "trend-long",
           "liquidity_level": "HIGH"}
    rec = {"event": "TRIGGER", "time": "2026-01-01T00:00:00", "price": 4000,
           "side": "long", "entry": 4000, "stop": 3988, "t1": 4012, "risk": 12}
    opened = j.open_from_record(rec, "ZONE_TRIGGER", ctx)
    assert opened is not None and opened["context"] == ctx
    # context must persist to the JSONL file
    stored = json.loads((tmp_path / "j.jsonl").read_text().splitlines()[0])
    assert stored["context"] == ctx
    # context flows through open_from_records too
    out = j.open_from_records([{**rec, "time": "2026-01-01T00:10:00"}],
                              "ZONE_TRIGGER", ctx)
    assert out[0]["context"] == ctx
    # no context is stored as None, not a fabricated value
    out2 = j.open_from_records([{**rec, "time": "2026-01-01T00:20:00"}],
                               "ZONE_TRIGGER")
    assert out2[0]["context"] is None


def test_summarize_breaks_down_by_context(tmp_path):
    j = Journal(FakeTelegram(), enabled=True, path=tmp_path / "j.jsonl", max_hold_bars=2)
    base = {"event": "TRIGGER", "side": "long", "entry": 100, "stop": 98,
            "t1": 104, "risk": 2, "fill": 100}
    # HIGH liquidity signal hits TP1; LOW liquidity signal stops out.
    j.open_from_record({**base, "time": "2026-01-01T00:00:00"},
                       "ZONE_TRIGGER", {"liquidity_level": "HIGH"})
    j.open_from_record({**base, "time": "2026-01-01T00:10:00"},
                       "ZONE_TRIGGER", {"liquidity_level": "LOW"})
    bars = [
        {"time": "2026-01-01T00:00:00", "high": 101, "low": 99, "close": 100},
        {"time": "2026-01-01T00:05:00", "high": 104, "low": 99, "close": 103},
        {"time": "2026-01-01T00:10:00", "high": 101, "low": 99, "close": 100},
        {"time": "2026-01-01T00:15:00", "high": 101, "low": 97, "close": 98},
    ]
    j.check_outcomes(bars, 3)
    report = summarize(j.opened, j.closed)
    assert set(report["by_liquidity"]) == {"HIGH", "LOW"}
    assert report["by_liquidity"]["HIGH"]["tp1"] == 1
    assert report["by_liquidity"]["LOW"]["stop"] == 1
    # records without context land in "no data"
    assert "no data" in report["by_regime"]


def _zone(side, fill, **extra):
    """A zone from 3998 to 4002: its plan says 4000, the market is at `fill`."""
    up = side == "long"
    return {"event": "ZONE_CALL", "time": "2026-01-01T00:00:00", "side": side,
            "entry": 4000, "stop": 3996 if up else 4004, "price": 4001,
            "t1": 4006 if up else 3994, "risk": 4, "fill": fill, **extra}


def test_zone_signals_are_booked_at_the_live_price_not_the_middle_of_the_zone(tmp_path):
    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=tmp_path / "j.jsonl")
    buy = j.open_from_record(_zone("long", 4001.5), "ZONE_CALL")
    sell = j.open_from_record(_zone("short", 3998.5), "ZONE_CALL")
    assert [(t["entry"], t["plan_entry"], t["risk"]) for t in (buy, sell)] == [
        (4001.5, 4000.0, 5.5), (3998.5, 4000.0, 5.5)]
    j.check_outcomes([{"time": "2026-01-01T00:05:00", "high": 4003, "low": 3993,
                       "close": 3995}], 0)
    # The buy stops for a full loss; the sell makes 4.50 on 5.50, not 6 on 4.
    assert [c["r"] for c in j.closed] == [-1.0, 0.818]
    assert summarize(j.opened, j.closed)["old_booking"] == 0


def test_a_zone_signal_already_past_its_target_or_stop_is_skipped(tmp_path):
    j = Journal(FakeTelegram(), enabled=True, path=tmp_path / "j.jsonl")
    for side, fill in (("long", 4006), ("long", 3996), ("short", 3994), ("short", 4004)):
        assert j.open_from_record(_zone(side, fill), "ZONE_CALL") is None
    assert not (tmp_path / "j.jsonl").exists() and j.next_id == 1


def test_older_zone_records_are_left_out_of_the_totals(tmp_path, capsys):
    from datetime import date

    from gold_bot import journal_report

    path = tmp_path / "j.jsonl"
    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=path)
    old = _zone("long", None)
    del old["fill"]
    j.open_from_record(old, "ZONE_CALL")                        # before the fix
    j.open_from_record(_zone("long", 4002), "ZONE_CALL")
    j.open_from_record({**old, "event": "CONSENSUS_READY"}, "CONSENSUS_READY")
    j.check_outcomes([{"time": "2026-01-01T00:05:00", "high": 4007, "low": 3999,
                       "close": 4006}], 0)
    assert [c["r"] for c in j.closed] == [1.5, 0.667, 1.5]

    report = summarize(j.opened, j.closed)
    assert report["old_booking"] == 1 and report["opened"] == report["closed"] == 2
    assert report["by_source"]["ZONE_CALL"]["total_r"] == 0.67
    assert report["by_source"]["CONSENSUS_READY"]["total_r"] == 1.5   # was at the ask

    view = today_view(j.opened, j.closed, date(2026, 1, 1), 0)
    assert [(t["old_booking"], t["r"]) for t in view["trades"]] == [
        (True, None), (False, 0.667), (False, 1.5)]
    assert view["summary"]["net_r"] == 2.17 and view["summary"]["closed"] == 3

    journal_report.main(["--path", str(path)])
    assert "Left out: 1 older zone signal(s)" in capsys.readouterr().out


def test_telegram_names_the_live_price_and_the_plan_reference(tmp_path):
    from gold_bot.journal import format_open

    j = Journal(FakeTelegram(), enabled=True, send_telegram=False, path=tmp_path / "j.jsonl")
    text = format_open(j.open_from_record(_zone("short", 3998.5), "ZONE_CALL"), "now")
    assert "Entry $3,998.50" in text and "risk $5.50/oz" in text
    assert "live bid; the zone plan's reference was $4,000.00" in text
