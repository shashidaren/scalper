"""Tests for the liquidity-state Telegram alerts and their gates."""
import os
from datetime import datetime, timedelta

from gold_bot import liquidity_alerts


class _FakeTelegram:
    enabled = True

    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    def stamp(self, _when=None):
        return "15 Dec 20:00 MYT"

    def send(self, text, silent=False):
        self.sent.append({"text": text, "silent": silent})
        return self.ok


def _bars(count=12):
    start = datetime(2026, 12, 15, 8, 5)
    return [{"time": start + timedelta(minutes=5 * i), "open": 100.0,
             "high": 101.0, "low": 99.0, "close": 100.0,
             "volume": 100.0, "spread": 0.15} for i in range(count)]


def _status(bid=100.0, ask=100.10, **over):
    status = {"active": True, "connected": True, "quote_fresh": True,
              "market_data_stale": False, "bid": bid, "ask": ask,
              "quote_time_utc": "2026-12-15T12:00:00"}
    status.update(over)
    return status


RESULT = {"ready": True, "atr": 1.0, "facts": {"relative_volume": 1.0}}
STRUCT = {"ready": True, "sweeps": [], "swing_high": None, "swing_low": None}
SWEEP_A = {"kind": "sweep_low", "direction": "up", "price": 99.0,
           "extreme": 98.8, "time": "2026-12-15T09:05:00",
           "detail": "took the 99.00 low and closed back above it"}
SWEEP_B = {"kind": "sweep_high", "direction": "down", "price": 101.0,
           "extreme": 101.2, "time": "2026-12-15T09:10:00",
           "detail": "took the 101.00 high and closed back below it"}


def _structure(sweeps=()):
    return {"ready": True, "sweeps": list(sweeps),
            "swing_high": None, "swing_low": None}


def _alerter(tg=None, *, enabled=True, send=True, events=None):
    return liquidity_alerts.LiquidityAlerter(
        telegram=tg or _FakeTelegram(), enabled=enabled, send=send,
        events=events)


def _observe(alerter, bid=100.0, ask=100.10, structure=STRUCT, **status_over):
    return alerter.observe(_bars(), _status(bid, ask, **status_over),
                           result=RESULT, structure_result=structure,
                           timing_status="")


def _events(records):
    return [record["event"] for record in records]


# ------------------------------------------------------------------- gates

def test_disabled_alerts_still_track_but_never_send():
    tg = _FakeTelegram()
    alerter = _alerter(tg, enabled=False)
    assert _observe(alerter) == []                       # ok baseline
    records = _observe(alerter, ask=100.35)              # -> high
    assert tg.sent == []
    assert _events(records) == ["LIQUIDITY_HIGH"]
    assert records[0]["sent"] is False and records[0]["blocked"] is True
    assert "GOLD_LIQUIDITY_ALERTS" in records[0]["blocked_reason"]
    # ...but the dashboard still knows the state.
    assert alerter.dashboard_status()["level"] == "high"


def test_master_send_switch_is_respected():
    tg = _FakeTelegram()
    alerter = _alerter(tg, enabled=True, send=False)
    _observe(alerter)
    _observe(alerter, ask=100.35)
    assert tg.sent == []


def test_unconfigured_telegram_is_a_silent_noop():
    tg = _FakeTelegram()
    tg.enabled = False
    alerter = _alerter(tg)
    _observe(alerter)
    records = _observe(alerter, ask=100.35)
    assert tg.sent == [] and records[0]["sent"] is False


def test_events_are_selectable_and_none_mutes_everything():
    tg = _FakeTelegram()
    alerter = _alerter(tg, events={"LIQUIDITY_HIGH"})
    _observe(alerter)
    records = _observe(alerter, ask=100.20)              # watch: not selected
    assert tg.sent == []
    assert records[0]["blocked_reason"] == "event not selected"
    records = _observe(alerter, ask=100.35)              # high: selected
    assert _events(records) == ["LIQUIDITY_HIGH"] and len(tg.sent) == 1

    muted = liquidity_alerts.LiquidityAlerter(
        telegram=_FakeTelegram(), enabled=True, send=True,
        events=liquidity_alerts.parse_events("NONE"))
    _observe(muted)
    assert _observe(muted, ask=100.35)[0]["blocked_reason"] == "event not selected"


def test_watch_high_and_sweep_buzz_but_recovery_is_silent():
    tg = _FakeTelegram()
    alerter = _alerter(tg, events=liquidity_alerts.ALL_EVENTS)
    _observe(alerter)                                    # ok baseline
    _observe(alerter, ask=100.20)                        # watch (buzz)
    _observe(alerter, ask=100.35)                        # high (buzz)
    _observe(alerter, ask=100.10)                        # ok again (silent)
    _observe(alerter, structure=_structure([SWEEP_A]))   # sweep (buzz)
    assert [item["silent"] for item in tg.sent] == [False, False, True, False, False]


# -------------------------------------------------------------- transitions

def test_first_fresh_snapshot_only_baselines_even_when_high():
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    assert _observe(alerter, ask=100.35) == []           # already HIGH: silent
    assert tg.sent == []
    assert alerter.dashboard_status()["level"] == "high"
    # A later genuine escalation from that baseline does alert.
    _observe(alerter)                                    # recovers to ok
    assert _events(_observe(alerter, ask=100.35)) == ["LIQUIDITY_HIGH"]


def test_no_repeat_alerts_without_a_transition():
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    _observe(alerter)
    assert _events(_observe(alerter, ask=100.20)) == ["LIQUIDITY_WATCH"]
    assert _observe(alerter, ask=100.20) == []           # same watch: silent
    assert _observe(alerter, ask=100.21) == []           # still watch: silent
    assert _events(_observe(alerter, ask=100.35)) == ["LIQUIDITY_HIGH"]
    assert _observe(alerter, ask=100.35) == []
    assert _observe(alerter, ask=100.20) == []           # high -> watch: quiet
    assert len(tg.sent) == 2


def test_direct_ok_to_high_emits_only_high():
    alerter = _alerter()
    _observe(alerter)
    assert _events(_observe(alerter, ask=100.35)) == ["LIQUIDITY_HIGH"]


def test_recovery_to_ok_is_opt_in_via_events():
    tg = _FakeTelegram()
    alerter = _alerter(tg)                               # default events: no OK
    _observe(alerter, ask=100.35)                        # baseline high
    records = _observe(alerter)                          # recovered
    assert _events(records) == ["LIQUIDITY_OK"]
    assert records[0]["blocked_reason"] == "event not selected"
    assert tg.sent == []

    tg2 = _FakeTelegram()
    alerter2 = _alerter(tg2, events=liquidity_alerts.ALL_EVENTS)
    _observe(alerter2, ask=100.35)
    records = _observe(alerter2)
    assert records[0]["sent"] is True and records[0]["silent"] is True
    assert "back to normal" in tg2.sent[0]["text"]


def test_new_sweep_alerts_once_per_sweep():
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    _observe(alerter)
    records = _observe(alerter, structure=_structure([SWEEP_A]))
    assert "LIQUIDITY_SWEEP" in _events(records)
    sweep_record = [r for r in records if r["event"] == "LIQUIDITY_SWEEP"][0]
    assert [s["kind"] for s in sweep_record["new_sweeps"]] == ["sweep_low"]
    assert _observe(alerter, structure=_structure([SWEEP_A])) == []
    records = _observe(alerter, structure=_structure([SWEEP_A, SWEEP_B]))
    assert _events(records) == ["LIQUIDITY_SWEEP"]
    assert records[0]["new_sweeps"][0]["kind"] == "sweep_high"


def test_sweep_present_at_baseline_does_not_alert():
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    assert _observe(alerter, structure=_structure([SWEEP_A])) == []
    assert tg.sent == []


def test_withheld_feed_is_silent_and_rebaselines():
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    _observe(alerter)                                    # ok baseline
    assert _observe(alerter, ask=100.10, quote_fresh=False) == []
    assert alerter.dashboard_status()["level"] == "withheld"
    # Reconnecting straight into HIGH is a new baseline, not an escalation.
    assert _observe(alerter, ask=100.35) == []
    assert tg.sent == []
    assert alerter.dashboard_status()["level"] == "high"


def test_reset_rebaselines_without_losing_the_feed():
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    _observe(alerter)
    _observe(alerter, ask=100.35)
    assert len(tg.sent) == 1
    alerter.reset("feed gap")
    assert alerter.dashboard["level"] == "withheld"
    assert alerter.dashboard["reason"] == "feed gap"
    assert len(alerter.feed) == 1                        # history kept
    assert _observe(alerter, ask=100.35) == []           # silent re-baseline


def test_telegram_failure_is_reported_not_raised():
    alerter = _alerter(_FakeTelegram(ok=False))
    _observe(alerter)
    records = _observe(alerter, ask=100.35)
    assert records[0]["sent"] is False


def test_observer_errors_reset_instead_of_crashing_the_worker(monkeypatch):
    alerter = _alerter()
    _observe(alerter)

    def boom(*args, **kwargs):
        raise ValueError("bad bars")

    monkeypatch.setattr(liquidity_alerts.liquidity, "evaluate", boom)
    assert alerter.observe(_bars(), _status(), result=RESULT,
                           structure_result=STRUCT, timing_status="") == []
    assert "bad bars" in alerter.error
    assert alerter.dashboard["level"] == "withheld"


def test_missing_inputs_are_computed_from_bars_and_status():
    # No injected result/structure: observe() must run the real consensus +
    # structure reads (12 bars is too few to be ready, but must not crash
    # and must still baseline a withheld/ok dashboard state).
    alerter = _alerter()
    assert alerter.observe(_bars(), _status()) == []
    assert alerter.error is None
    assert alerter.dashboard_status()["level"] in ("ok", "withheld")


# -------------------------------------------------------------- formatting

def test_message_shows_flags_metrics_and_the_disclaimer():
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    _observe(alerter)
    _observe(alerter, ask=100.35)
    text = tg.sent[0]["text"]
    assert "LIQUIDITY HIGH" in text and "XAU/USD" in text
    assert "HIGH · Spread gate blocked" in text
    assert "Spread gate blocked" in text
    assert "Spread $0.350 (0.35×ATR, 2.3× median)" in text
    assert "Mid $100.17" in text
    # A HIGH is a conditions warning, never a side instruction.
    assert "Direction: NONE" in text and "Not a buy or sell signal" in text
    # ...and HIGH names the risk level (thin/wide), never plentiful liquidity.
    assert "HIGH = risk level is high" in text
    assert "NOT plentiful" in text
    assert "Liquidity proxies only" in text
    assert "not trade approval" in text and "no order" in text
    assert "15 Dec 20:00 MYT" in text                      # send stamp
    assert "M5 bar opened 2026-12-15T09:00:00 UTC" in text  # bar time, not send time


def test_sweep_message_names_the_raided_level():
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    _observe(alerter)
    records = _observe(alerter, structure=_structure([SWEEP_A]))
    text = tg.sent[-1]["text"]
    assert "NEW LIQUIDITY SWEEP" in text and "BUY-SIDE" in text
    assert "low level $99.00 raided, wick $98.80" in text
    assert "took the 99.00 low" in text
    # A low sweep is buy-side *context*, explicitly not a buy instruction.
    assert "Direction context: BUY-side" in text
    assert "NOT a buy signal/instruction" in text
    sweep_record = [r for r in records if r["event"] == "LIQUIDITY_SWEEP"][0]
    assert sweep_record["direction_context"] == "buy-side"


def test_high_sweep_is_labelled_sell_side_not_a_sell_instruction():
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    _observe(alerter)
    records = _observe(alerter, structure=_structure([SWEEP_B]))
    text = tg.sent[-1]["text"]
    assert "SELL-SIDE" in text
    assert "high level $101.00 raided, wick $101.20" in text
    assert "Direction context: SELL-side" in text
    assert "NOT a sell signal/instruction" in text
    sweep_record = [r for r in records if r["event"] == "LIQUIDITY_SWEEP"][0]
    assert sweep_record["direction_context"] == "sell-side"


def test_level_records_carry_no_direction_context():
    alerter = _alerter(_FakeTelegram())
    _observe(alerter)
    records = _observe(alerter, ask=100.35)
    assert records[0]["direction_context"] is None


def test_message_escapes_html_from_upstream_text():
    evil = dict(SWEEP_A, detail="<script>alert(1)</script>")
    tg = _FakeTelegram()
    alerter = _alerter(tg)
    _observe(alerter)
    _observe(alerter, structure=_structure([evil]))
    assert "<script>" not in tg.sent[-1]["text"]
    assert "&lt;script&gt;" in tg.sent[-1]["text"]


# ------------------------------------------------------------------- status

def test_status_and_feed_shape():
    alerter = _alerter()
    _observe(alerter)
    _observe(alerter, ask=100.35)
    status = alerter.status()
    assert status["enabled"] is True and status["send_enabled"] is True
    assert status["state"] == "high"
    assert status["events"] == sorted(liquidity_alerts.DEFAULT_EVENTS)
    assert status["feed"][0]["event"] == "LIQUIDITY_HIGH"
    assert status["feed"][0]["prev_level"] == "ok"
    dashboard = alerter.dashboard_status()
    assert dashboard["level"] == "high"
    assert dashboard["alerts"]["enabled"] is True
    assert dashboard["metrics"]["spread_gate_blocked"] is True


def test_default_events_mirror_the_beep_triggers():
    assert liquidity_alerts.EVENT_OK not in liquidity_alerts.DEFAULT_EVENTS
    for event in ("LIQUIDITY_WATCH", "LIQUIDITY_HIGH", "LIQUIDITY_SWEEP"):
        assert event in liquidity_alerts.DEFAULT_EVENTS
    assert liquidity_alerts.EVENT_OK in liquidity_alerts.ALL_EVENTS


# ------------------------------------------------------------------ parsing

def test_env_parsers_are_defensive():
    assert liquidity_alerts.parse_bool(None, False) is False
    assert liquidity_alerts.parse_bool("1") is True
    assert liquidity_alerts.parse_bool("nonsense", False) is False
    assert liquidity_alerts.parse_bool("0", True) is False
    assert liquidity_alerts.parse_events(None) == liquidity_alerts.DEFAULT_EVENTS
    assert liquidity_alerts.parse_events("ALL") == liquidity_alerts.ALL_EVENTS
    assert liquidity_alerts.parse_events("NONE") == frozenset()
    parsed = liquidity_alerts.parse_events("liquidity_ok, BOGUS")
    assert parsed == frozenset({"LIQUIDITY_OK"})


def test_sweep_key_matches_js_identity():
    assert liquidity_alerts.sweep_key(SWEEP_A) == \
        "2026-12-15T09:05:00|sweep_low|99.0"
    prev = {"sweeps": [SWEEP_A]}
    nxt = {"sweeps": [SWEEP_A, SWEEP_B]}
    assert liquidity_alerts.new_sweeps(prev, nxt) == [SWEEP_B]
    assert liquidity_alerts.new_sweeps(None, nxt) == [SWEEP_A, SWEEP_B]


# ------------------------------------------------------------ live wiring

def test_live_alerts_wiring_defaults_off_and_status_block_present(
        monkeypatch, tmp_path):
    from gold_bot import live_alerts
    monkeypatch.setattr(live_alerts.notify, "ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "1")
    monkeypatch.delenv("GOLD_LIQUIDITY_ALERTS", raising=False)
    monkeypatch.delenv("GOLD_LIQUIDITY_TELEGRAM_EVENTS", raising=False)
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        status = monitor.status()
        assert status["liquidity"]["enabled"] is False
        assert status["liquidity"]["state"] == "withheld"
        assert monitor.liquidity_status()["alerts"]["enabled"] is False
        assert monitor.liquidity_status()["level"] == "withheld"
    finally:
        monitor.stop()
        # load_env() setdefaults into os.environ (untracked by monkeypatch
        # when the var started absent): do not leak opt-ins into later tests.
        for key in ("GOLD_LIQUIDITY_ALERTS", "GOLD_LIVE_ALERTS"):
            os.environ.pop(key, None)


def test_live_alerts_wiring_opt_in_enables_liquidity_pushes(
        monkeypatch, tmp_path):
    from gold_bot import live_alerts
    env = tmp_path / ".env"
    env.write_text("GOLD_LIVE_ALERTS=1\nGOLD_LIQUIDITY_ALERTS=1\n"
                   "TELEGRAM_BOT_TOKEN=t\nTELEGRAM_CHAT_ID=c\n")
    monkeypatch.delenv("GOLD_LIVE_ALERTS", raising=False)
    monkeypatch.delenv("GOLD_LIQUIDITY_ALERTS", raising=False)
    monkeypatch.delenv("GOLD_LIQUIDITY_TELEGRAM_EVENTS", raising=False)
    monkeypatch.setattr(live_alerts.notify, "ENV_FILE", env)
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        status = monitor.status()
        assert status["liquidity"]["enabled"] is True
        assert status["liquidity"]["send_enabled"] is True
        assert status["liquidity"]["events"] == \
            sorted(liquidity_alerts.DEFAULT_EVENTS)
    finally:
        monitor.stop()
        for key in ("GOLD_LIQUIDITY_ALERTS", "GOLD_LIVE_ALERTS",
                    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
            os.environ.pop(key, None)
