"""Tests for the CHoCH Telegram alerts and their gates."""
import re

from gold_bot import choch, choch_alerts


class _FakeTelegram:
    enabled = True

    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    def stamp(self, _when=None):
        return "17 Dec 18:31 MYT"

    def send(self, text, silent=False):
        self.sent.append({"text": text, "silent": silent})
        return self.ok


def _status(state=choch.CHOCH_CONFIRMED, **over):
    base = {
        "ready": True, "state": state, "reason": None,
        "direction": "up", "side": "long",
        "poi": {"id": "H1|fvg|bullish|4008.00|4012.00|x", "tf": "H1",
                "kind": "fvg", "side": "bullish", "lo": 4008.0, "hi": 4012.0,
                "level": 4010.0, "mitigation": "touched", "age_bars": 11},
        "sweep": {"level": 3999.5, "extreme": 3999.0,
                  "source": "external swing low", "index": 81,
                  "time": "2026-08-24T16:45:00"},
        "choch": {"level": 4012.5, "close": 4023.0, "body_atr": 2.95,
                  "has_fvg": True, "bars_after_sweep": 1, "origin_kind": "high",
                  "confirmed_at": "2026-08-24T16:50:00"},
        "entry_zone": {"kind": "fvg", "lo": 4008.5, "hi": 4011.0,
                       "mid": 4009.75, "retest": "waiting"},
        "invalidation": {"price": 3998.39, "basis": "sweep extreme - 0.15 ATR"},
        "targets": [{"price": 4020.5, "basis": "opposing swing high", "r": 0.95},
                    {"price": 4040.0, "basis": "prior day high", "r": 2.66}],
        "checks": {"location": True, "right_level": True,
                   "body_close": True, "displacement": True},
        "missing": [], "alertable": True, "best_r": 0.95, "atr_m5": 4.0,
        "bars_to_expiry": 40, "hint": "Read-only state machine.",
        "time": "2026-08-24T16:50:00", "index": 82,
    }
    base.update(over)
    return base


def _record(event, state, **over):
    base = {"event": event, "state": state, "reason": "reason text",
            "time": "2026-08-24T16:50:00", "price": 4023.0, "side": "long",
            "poi_id": "H1|fvg|bullish|4008.00|4012.00|x", "tf": "H1",
            "kind": "fvg", "lo": 4008.5, "hi": 4011.0, "entry": 4009.75,
            "stop": 3998.39, "t1": 4020.5, "r": 0.95, "alertable": True,
            "text": None}
    base.update(over)
    return base


def _alerter(records, status, *, enabled=True, send=True, events=None, tg=None,
             ok=True):
    alerter = choch_alerts.ChochAlerter(
        telegram=tg or _FakeTelegram(ok=ok), enabled=enabled, send=send,
        events=events)
    alerter.observer.observe = lambda bars, index=None, poi_result=None: (status, records)
    return alerter


BARS = [{"time": "2026-08-24T16:50:00", "close": 4023.0}]


# ------------------------------------------------------------------- gates

def test_disabled_alerts_still_track_but_never_send():
    tg = _FakeTelegram()
    alerter = _alerter([_record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED)],
                       _status(), enabled=False, tg=tg)
    records = alerter.observe(BARS)
    assert tg.sent == []
    assert records and records[0]["sent"] is False
    assert records[0]["blocked"] is True
    assert "GOLD_CHOCH_ALERTS" in records[0]["blocked_reason"]
    # ...but the dashboard still knows where the setup is.
    assert alerter.dashboard_status()["state"] == choch.CHOCH_CONFIRMED


def test_master_send_switch_is_respected():
    tg = _FakeTelegram()
    alerter = _alerter([_record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED)],
                       _status(), enabled=True, send=False, tg=tg)
    alerter.observe(BARS)
    assert tg.sent == []


def test_events_are_selectable():
    tg = _FakeTelegram()
    alerter = _alerter([_record(choch.EVENT_RETEST, choch.RETEST_ZONE)],
                       _status(choch.RETEST_ZONE),
                       events={"CHOCH_CONFIRMED"}, tg=tg)
    records = alerter.observe(BARS)
    assert tg.sent == [] and records[0]["blocked_reason"] == "event not selected"


def test_confirmed_and_retest_buzz_but_poi_and_sweep_are_silent():
    tg = _FakeTelegram()
    records = [_record(choch.EVENT_POI, choch.POI_TOUCHED),
               _record(choch.EVENT_SWEPT, choch.SWEPT),
               _record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED),
               _record(choch.EVENT_RETEST, choch.RETEST_ZONE)]
    alerter = _alerter(records, _status(choch.RETEST_ZONE),
                       events=choch_alerts.ALL_EVENTS, tg=tg)
    alerter.observe(BARS)
    assert [item["silent"] for item in tg.sent] == [True, True, False, False]
    assert len(tg.sent) == 4


def test_poor_first_target_is_never_pushed():
    tg = _FakeTelegram()
    alerter = _alerter([_record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED,
                               alertable=False)],
                       _status(alertable=False), tg=tg)
    records = alerter.observe(BARS)
    assert tg.sent == []
    assert records[0]["blocked_reason"] == "TP1 under the R gate"
    assert "under the 1.2R gate" in records[0]["text"]


def test_invalidation_is_quiet_when_nothing_was_announced():
    tg = _FakeTelegram()
    alerter = _alerter([_record(choch.EVENT_INVALID, choch.INVALIDATED,
                                reason="closed through the sweep extreme")],
                       _status(choch.INVALIDATED), tg=tg)
    records = alerter.observe(BARS)
    assert tg.sent == []
    assert records[0]["blocked_reason"] == "setup was never announced"


def test_invalidation_after_an_announcement_is_pushed():
    tg = _FakeTelegram()
    poi_id = "H1|fvg|bullish|4008.00|4012.00|x"
    confirmed = _alerter([_record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED)],
                         _status(), tg=tg)
    confirmed.observe(BARS)
    assert len(tg.sent) == 1 and poi_id in confirmed.alerted
    stale = _alerter([_record(choch.EVENT_INVALID, choch.INVALIDATED,
                              reason="closed through the sweep extreme")],
                     _status(choch.INVALIDATED), tg=tg)
    stale.alerted = {poi_id}
    records = stale.observe(BARS)
    assert len(tg.sent) == 2 and records[0]["sent"] is True
    assert "closed through the sweep extreme" in tg.sent[-1]["text"]


def test_telegram_failure_is_reported_not_raised():
    alerter = _alerter([_record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED)],
                       _status(), ok=False)
    records = alerter.observe(BARS)
    assert records[0]["sent"] is False


def test_observer_errors_reset_instead_of_crashing_the_worker():
    alerter = _alerter([], _status(), enabled=True)

    def boom(*args, **kwargs):
        raise ValueError("bad bars")

    alerter.observer.observe = boom
    assert alerter.observe(BARS) == []
    assert "bad bars" in alerter.error
    assert alerter.dashboard["state"] == choch.IDLE


# -------------------------------------------------------------- formatting

def test_message_shows_the_levels_checks_and_the_disclaimer():
    alerter = _alerter([], _status())
    text = choch_alerts.format_choch(
        _record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED),
        _status(), "17 Dec 18:31 MYT")
    assert "CHoCH CONFIRMED" in text and "🟢 BUY" in text
    assert "POI: H1 fvg $4,008.00–$4,012.00" in text
    assert "Sweep: external swing low $3,999.50" in text
    assert "2.95× ATR" in text
    assert "Entry zone: $4,008.50–$4,011.00" in text
    assert "Invalidation: $3,998.39" in text
    assert "TP1 $4,020.50" in text and "0.95R" in text
    assert "Location ✓ · Right level ✓ · Body close ✓ · Displacement ✓" in text
    assert "no order placed" in text
    assert "excluded from the 4-of-7 majority" in text
    assert "17 Dec 18:31 MYT" in text
    assert alerter.status()["events"]


def test_message_escapes_html_from_upstream_text():
    status = _status()
    status["sweep"]["source"] = "<script>alert(1)</script>"
    text = choch_alerts.format_choch(
        _record(choch.EVENT_SWEPT, choch.SWEPT), status, "now")
    assert "<script>" not in text and "&lt;script&gt;" in text


def test_invalid_message_withdraws_without_claiming_a_trade():
    text = choch_alerts.format_choch(
        _record(choch.EVENT_INVALID, choch.INVALIDATED,
                reason="closed through the sweep extreme"),
        _status(choch.INVALIDATED), "now")
    assert "SETUP INVALID" in text
    assert "closed through the sweep extreme" in text
    assert "only withdraws the watch" in text


# ----------------------------------------------------------------- status

def test_status_and_feed_shape():
    alerter = _alerter([_record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED)],
                       _status())
    alerter.observe(BARS)
    status = alerter.status()
    assert status["enabled"] is True and status["send_enabled"] is True
    assert status["events"] and status["state"] == choch.CHOCH_CONFIRMED
    assert status["feed"] and status["feed"][0]["event"] == choch.EVENT_CONFIRMED
    dashboard = alerter.dashboard_status()
    assert dashboard["state"] == choch.CHOCH_CONFIRMED
    assert dashboard["alerts"]["min_r"] == choch.MIN_R
    assert dashboard["targets"][0]["price"] == 4020.5


def test_reset_clears_the_lifecycle_and_the_announced_set():
    alerter = _alerter([_record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED)],
                       _status())
    alerter.observe(BARS)
    alerter.reset("feed gap")
    assert alerter.dashboard["state"] == choch.IDLE
    assert "feed gap" in alerter.dashboard["reason"]
    assert alerter.alerted == set()


# ---------------------------------------------------------------- parsing

def test_env_parsers_are_defensive():
    assert choch_alerts.parse_bool(None, False) is False
    assert choch_alerts.parse_bool("1") is True
    assert choch_alerts.parse_bool("nonsense", False) is False
    assert choch_alerts.parse_float("abc", 1.2, 0.5, 5.0) == 1.2
    assert choch_alerts.parse_float("99", 1.2, 0.5, 5.0) == 5.0
    assert choch_alerts.parse_float("0.1", 1.2, 0.5, 5.0) == 0.5
    assert choch_alerts.parse_events(None) == choch_alerts.DEFAULT_EVENTS
    assert choch_alerts.parse_events("ALL") == choch_alerts.ALL_EVENTS
    assert choch_alerts.parse_events("NONE") == frozenset()
    assert choch_alerts.parse_events("CHOCH_CONFIRMED, BOGUS") == frozenset({"CHOCH_CONFIRMED"})


def test_default_events_exclude_the_chatty_states():
    assert choch.EVENT_POI not in choch_alerts.DEFAULT_EVENTS
    assert choch.EVENT_SWEPT not in choch_alerts.DEFAULT_EVENTS
    assert choch.EVENT_CONFIRMED in choch_alerts.DEFAULT_EVENTS
    assert re.fullmatch(r"CHOCH_[A-Z_]+", choch.EVENT_RETEST)


def test_alerted_pruning_evicts_oldest_inserted_and_keeps_set_type():
    newest_id = "AAA|newest|2026-03-01"
    alerter = _alerter(
        [_record(choch.EVENT_CONFIRMED, choch.CHOCH_CONFIRMED, poi_id=newest_id)],
        _status(),
    )
    # Seed 256 IDs where the earliest inserted ID sorts LAST alphabetically.
    first_id = "ZZZ|oldest|2026-01-01"
    alerter.alerted.add(first_id)
    alerter._alerted_order.append(first_id)
    for k in range(255):
        pid = f"AAA|{k:03d}|2026-02-01"
        alerter.alerted.add(pid)
        alerter._alerted_order.append(pid)
    alerter.observe(BARS)
    assert isinstance(alerter.alerted, set)
    assert len(alerter.alerted) == 192
    assert newest_id in alerter.alerted
    assert first_id not in alerter.alerted
