"""Tests for the Telegram push when a zone call shows BUY/SELL NOW."""
import threading
from datetime import timedelta

import pytest

from gold_bot import live_alerts, notify, zone_call_alerts, zone_calls as zc
from test_zone_calls import (CONFIRM_NEAR, QUOTE_IN, TAP, _bar, _bars, _cand,
                             _flat, _ob, _structure)

STATUS = {"active": True, "connected": True, "quote_fresh": True,
          "market_data_stale": False, **QUOTE_IN,
          "quote_time_utc": "2026-01-15T10:50:00"}


class FakeTelegram:
    enabled = True
    last_error = None

    def __init__(self, results=()):
        self.messages = []
        self.results = list(results)
        self.delivered = threading.Event()

    def stamp(self):
        return "15 Jan 18:50 Asia/Kuala_Lumpur"

    def send(self, text):
        self.messages.append(text)
        self.delivered.set()
        return self.results.pop(0) if self.results else True


@pytest.fixture(autouse=True)
def _one_order_block(monkeypatch):
    monkeypatch.setattr(zone_call_alerts.structure, "read",
                        lambda *a, **k: _structure([_ob()]))
    monkeypatch.setattr(zone_call_alerts.consensus, "analyze",
                        lambda *a, **k: {"ready": False})
    monkeypatch.setattr(zone_call_alerts.live_guide, "compute",
                        lambda *a, **k: {"ok": False})


def _alerts(tmp_path, telegram, enabled=True, config=None):
    return zone_call_alerts.ZoneCallAlerts(
        telegram, enabled=enabled, config=config or zc.ZoneCallConfig(),
        memory=zc.CallMemory(), balance=200, risk_pct=1,
        path=tmp_path / "sent.json")


def test_a_now_call_is_sent_once_even_across_restarts(tmp_path):
    bars = _bars([TAP, CONFIRM_NEAR])
    telegram = FakeTelegram()
    alerts = _alerts(tmp_path, telegram)
    try:
        assert alerts.check(bars, STATUS) is True
        assert alerts.check(bars, STATUS) is False
        assert alerts.status()["sent"] == 1
    finally:
        alerts.stop()
    text = telegram.messages[0]
    assert "BUY NOW · XAUUSD" in text
    assert "BUY RANGE 3992.00 – 3998.00" in text
    assert "\nSL " in text and "\nTP " in text
    assert "Bid 3997.90 · Ask 3998.10 · Order block (M5)" in text
    assert "only while the price is inside the range" in text

    restarted = _alerts(tmp_path, telegram)
    try:
        assert restarted.check(bars, STATUS) is False
    finally:
        restarted.stop()
    assert len(telegram.messages) == 1


@pytest.mark.parametrize("status", [
    {**STATUS, "quote_fresh": False},
    {**STATUS, "market_data_stale": True},
    {**STATUS, "connected": False},
    {**STATUS, "bid": 4000.0, "ask": 4000.2},  # ran past the entry range
])
def test_nothing_is_sent_without_a_live_now(tmp_path, status):
    telegram = FakeTelegram()
    alerts = _alerts(tmp_path, telegram)
    try:
        assert alerts.check(_bars([TAP, CONFIRM_NEAR]), status) is False
    finally:
        alerts.stop()
    assert telegram.messages == []


def test_a_failed_send_is_retried_on_the_next_snapshot(tmp_path):
    telegram = FakeTelegram(results=[False, True])
    alerts = _alerts(tmp_path, telegram)
    bars = _bars([TAP, CONFIRM_NEAR])
    try:
        assert alerts.check(bars, STATUS) is False
        assert alerts.status()["last_error"]
        assert alerts.check(bars, STATUS) is True
        assert alerts.status()["last_error"] is None
    finally:
        alerts.stop()


def test_submit_sends_from_its_own_thread(tmp_path):
    telegram = FakeTelegram()
    alerts = _alerts(tmp_path, telegram)
    try:
        alerts.submit(_bars([TAP, CONFIRM_NEAR]), STATUS)
        assert telegram.delivered.wait(10)
    finally:
        alerts.stop()
    assert "BUY NOW" in telegram.messages[0]


@pytest.mark.parametrize("off", ["switch", "zone_calls"])
def test_switched_off_means_no_thread_and_no_message(tmp_path, off):
    telegram = FakeTelegram()
    alerts = _alerts(tmp_path, telegram, enabled=off != "switch",
                     config=zc.ZoneCallConfig(enabled=off != "zone_calls"))
    alerts.submit(_bars([TAP, CONFIRM_NEAR]), STATUS)
    assert alerts.check(_bars([TAP, CONFIRM_NEAR]), STATUS) is False
    assert alerts.status()["enabled"] is False and telegram.messages == []
    assert alerts._thread is None


@pytest.mark.parametrize("live, switch, signals, expected", [
    ("1", "", "1", True), ("1", "0", "1", False), ("0", "", "1", False),
    ("1", "", "", False)])  # signals are off unless asked for
def test_live_alerts_sends_from_ingested_snapshots(monkeypatch, tmp_path,
                                                   live, switch, signals,
                                                   expected):
    monkeypatch.setenv("GOLD_LIVE_ALERTS", live)
    monkeypatch.setenv("GOLD_ZONE_CALL_ALERTS", switch)
    monkeypatch.setenv("GOLD_SIGNALS", signals)
    monkeypatch.setenv("GOLD_JOURNAL", "0")
    monkeypatch.setenv("GOLD_PAPER", "0")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(zone_call_alerts, "SENT_FILE", tmp_path / "sent.json")
    telegram = FakeTelegram()
    monkeypatch.setattr(notify.Telegram, "send",
                        lambda self, text, silent=False: telegram.send(text))
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        assert monitor.status()["zone_call_alerts"]["enabled"] is expected
        if not signals:   # nothing that says buy or sell can leave
            assert monitor.alerter.send_enabled is False
            assert monitor.consensus_alerter.send_enabled is False
            assert monitor.choch_alerter.send_enabled is False
            assert monitor.journal.send_telegram is False
        # The very first snapshot: a locked phone must not wait for a new bar.
        monitor.submit(_bars([TAP, CONFIRM_NEAR]), STATUS)
        assert telegram.delivered.wait(10 if expected else 0.3) is expected
    finally:
        monitor.stop()


def test_a_frozen_target_does_not_move_when_old_bars_leave_the_window():
    """The bridge keeps a sliding window; a confirmed call's levels must not
    change when the swing they came from drops out of it."""
    bars = [_flat(i) for i in range(60)]
    bars[10] = _bar(bars[10]["time"], 4000, 4030, 3999, 4000)  # old swing high
    for candle in (TAP, CONFIRM_NEAR):
        bars.append(_bar(bars[-1]["time"] + timedelta(minutes=5), *candle))
    cand = _cand(formed=59)
    slid = bars[20:], {**cand, "formed_index": 39}

    def plan(window, candidate, memory=None):
        return zc.walk_candidate(window, candidate, len(window) - 1,
                                 memory=memory)["plan"]

    memory = zc.CallMemory()
    first = plan(bars, cand, memory)
    assert first["targets"][0] == 4030.0
    assert plan(*slid)["targets"][0] != 4030.0     # rebuilt, it would move
    assert plan(*slid, memory) == first            # remembered, it does not
