"""Tests for the read-only Telegram BUY/SELL range alerts.

No network and no MT5: the Telegram transport is faked with an injected
opener, and the watcher is fed synthetic ``/api/state``-shaped dicts.
Covers config/env parsing (including token secrecy), message formatting,
range-change deduplication across polls, the no-live-feed gate, the CLI
dry-run, the ``/health`` flags, and the no-order-function boundary.
"""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer

import pytest

from gold_bot.config import ConfigError, Settings, load_settings
from gold_bot.dashboard import error_snapshot
from gold_bot.telegram_notify import (
    TelegramNotifier,
    TelegramNotConfigured,
    TelegramRangeWatcher,
    TelegramSendError,
    format_ranges_message,
    format_test_message,
    main as telegram_main,
    ranges_fingerprint,
)
from gold_bot.web import make_handler

UTC = timezone.utc
NOW = datetime(2026, 12, 24, 7, 5, 0, tzinfo=UTC)  # 15:05 MYT
SECRET = "123456:SECRET-token-value"


def settings(**overrides) -> Settings:
    base = dict(symbol="XAUUSD")
    base.update(overrides)
    return Settings(**base)


def telegram_settings(**overrides) -> Settings:
    base = dict(telegram_bot_token=SECRET, telegram_chat_id="-100123",
                telegram_timezone="Asia/Kuala_Lumpur",
                telegram_alerts_enabled=True)
    base.update(overrides)
    return settings(**base)


class FakeNotifier:
    configured = True

    def __init__(self, fail: bool = False):
        self.sent: list[str] = []
        self.fail = fail

    def send_html(self, text, *, disable_notification=False):
        if self.fail:
            raise TelegramSendError("Telegram send failed (HTTP 500)")
        self.sent.append(text)
        return {"message_id": len(self.sent)}


def make_state(*, status="LOCKED_WAITING", range_high=2650.0, ok=True,
               mid=2645.0, plan_active=False) -> dict:
    size = range_high - 2640.0
    buy = {"entry_trigger": range_high, "sl_ref": 2640.0 - 1.0,
           "be_level": range_high, "tp1": range_high + size,
           "tp2": range_high + 1.5 * size, "tp3": range_high + 2 * size,
           "aligns_with_d1": True}
    sell = {"entry_trigger": 2640.0, "sl_ref": range_high + 1.0,
            "be_level": 2640.0, "tp1": 2640.0 - size,
            "tp2": 2640.0 - 1.5 * size, "tp3": 2640.0 - 2 * size,
            "aligns_with_d1": False}
    plan = {"active": plan_active, "side": "LONG" if plan_active else "FLAT",
            "hold_pct": 75.0 if plan_active else 0.0, "tp_stage": 1 if plan_active else 0,
            "entry": 2648.0 if plan_active else None,
            "stop": {"price": 2638.0} if plan_active else None,
            "tps": ([{"label": "TP1", "price": 2658.0, "hit": True},
                     {"label": "TP2", "price": 2663.0, "hit": False}]
                    if plan_active else []),
            "levels": [], "empty_text": "No active plan — wait for H1 close"}
    return {
        "ok": ok, "symbol": "XAUUSD",
        "generated": {"utc": NOW.isoformat(), "epoch": int(NOW.timestamp())},
        "price": {"mid": mid, "text": f"{mid:,.2f}"},
        "spread": {"text": "30 pts / $0.30"},
        "session": {"name": "LONDON"},
        "window": {"title": "READY TO CHECK"},
        "macro": {"bias": "LONG ONLY", "signal": "HOLD"},
        "action": {"text": "HOLD 75% (TP1 Hit)" if plan_active else
                   "NO ACTIVE PLAN — Wait for H1 close"},
        "london_range": {
            "date_utc": "2026-12-24", "status": status,
            "window_utc": "00:00-07:00", "window_myt": "08:00-15:00 MYT",
            "range_high": range_high, "range_low": 2640.0, "range_size": size,
            "buy_ref": buy, "sell_ref": sell, "runner_state": "NONE",
            "note": "Asian range locked; waiting for a closed bar outside the box",
        },
        "plan": plan,
    }


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
def test_config_defaults_silent():
    cfg = settings()
    assert cfg.telegram_bot_token == ""
    assert cfg.telegram_chat_id == ""
    assert cfg.telegram_timezone == "Asia/Kuala_Lumpur"
    assert cfg.telegram_alerts_enabled is False


def test_config_env_names_and_token_secrecy(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GOLD_MT5_SYMBOL=XAUUSD\n"
        f'TELEGRAM_BOT_TOKEN="{SECRET}"\n'
        "TELEGRAM_CHAT_ID=-100123\n"
        "TELEGRAM_TIMEZONE=Asia/Kuala_Lumpur ,\n"
        "GOLD_TELEGRAM_ALERTS=1\n", encoding="utf-8")
    cfg = load_settings(env={}, dotenv_path=env_file)
    assert cfg.telegram_bot_token == SECRET
    assert cfg.telegram_chat_id == "-100123"
    assert cfg.telegram_timezone == "Asia/Kuala_Lumpur"
    assert cfg.telegram_alerts_enabled is True
    assert SECRET not in repr(cfg)  # secret must never be printed


def test_config_gold_prefixed_aliases(tmp_path):
    cfg = load_settings(
        env={"GOLD_MT5_SYMBOL": "XAUUSD",
             "GOLD_TELEGRAM_BOT_TOKEN": SECRET,
             "GOLD_TELEGRAM_CHAT_ID": "42",
             "GOLD_TELEGRAM_ALERTS": "on"},
        dotenv_path=tmp_path / "missing.env")
    assert cfg.telegram_bot_token == SECRET
    assert cfg.telegram_chat_id == "42"
    assert cfg.telegram_alerts_enabled is True


@pytest.mark.parametrize("overrides", [
    {"telegram_alerts_enabled": True, "telegram_bot_token": "",
     "telegram_chat_id": "1"},
    {"telegram_alerts_enabled": True, "telegram_bot_token": SECRET,
     "telegram_chat_id": ""},
    {"telegram_alerts_enabled": True, "telegram_bot_token": SECRET,
     "telegram_chat_id": "1", "telegram_timezone": "Mars/Olympus"},
])
def test_config_enabled_requires_complete_setup(overrides):
    with pytest.raises(ConfigError):
        settings(**overrides).validate()


# ---------------------------------------------------------------------------
# transport (fake opener; token must never leak)
# ---------------------------------------------------------------------------
class FakeResponse:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_notifier_posts_expected_payload():
    captured = {}

    def opener(request, timeout=None):
        captured["url"] = request.full_url
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResponse({"ok": True, "result": {"message_id": 7}})

    notifier = TelegramNotifier(telegram_settings(), opener=opener)
    result = notifier.send_html("<b>hello</b>")
    assert result == {"message_id": 7}
    assert SECRET in captured["url"]  # token only inside the request itself
    assert captured["payload"]["chat_id"] == "-100123"
    assert captured["payload"]["text"] == "<b>hello</b>"
    assert captured["payload"]["parse_mode"] == "HTML"


def test_notifier_errors_never_contain_token():
    def http_fail(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 400, "Bad Request", hdrs=None, fp=io.BytesIO(b"{}"))

    notifier = TelegramNotifier(telegram_settings(), opener=http_fail)
    with pytest.raises(TelegramSendError) as caught:
        notifier.send_html("x")
    assert SECRET not in str(caught.value)
    assert "400" in str(caught.value)


def test_notifier_unconfigured():
    notifier = TelegramNotifier(settings())
    assert notifier.configured is False
    with pytest.raises(TelegramNotConfigured):
        notifier.send_html("x")


# ---------------------------------------------------------------------------
# formatting
# ---------------------------------------------------------------------------
def test_format_ranges_message_confirms_buy_and_sell():
    text = format_ranges_message(make_state(), telegram_settings(), NOW)
    # Locked Asian box with both sides confirmed.
    assert "Asian range locked" in text
    assert "BUY ref" in text and "Trigger 2,650.00" in text
    assert "SELL ref" in text and "Trigger 2,640.00" in text
    assert "TP1 2,660.00" in text and "TP3 2,620.00" in text
    assert "D1 ALIGNED" in text and "COUNTER D1" in text
    assert "15:05" in text and "MYT" in text  # TELEGRAM_TIMEZONE applied
    assert "No orders are placed" in text


def test_format_ranges_message_active_plan_and_break():
    state = make_state(status="BREAK_UP", plan_active=True)
    text = format_ranges_message(state, telegram_settings(), NOW)
    assert "BREAK UP" in text
    assert "Active H1 plan (LONG)" in text
    assert "Entry (E1) 2,648.00" in text
    assert "TP1 2,658.00 ✓" in text


def test_format_test_message():
    text = format_test_message(telegram_settings(), NOW)
    assert "Telegram connected" in text
    assert "15:05" in text and "MYT" in text
    assert SECRET not in text


def test_fingerprint_ignores_live_mid_and_clock():
    a = make_state(mid=2645.0)
    b = make_state(mid=2649.0)
    b["generated"] = {"epoch": int(NOW.timestamp()) + 3600}
    assert ranges_fingerprint(a) == ranges_fingerprint(b)
    c = make_state(range_high=2652.0)
    assert ranges_fingerprint(a) != ranges_fingerprint(c)


# ---------------------------------------------------------------------------
# watcher dedupe / gates
# ---------------------------------------------------------------------------
def test_watcher_sends_once_per_range_change(tmp_path):
    fake = FakeNotifier()
    watcher = TelegramRangeWatcher(telegram_settings(), notifier=fake)
    assert watcher.enabled is True

    # First meaningful observation sends; identical polls do not.
    assert watcher.observe_state(make_state()) is True
    assert watcher.observe_state(make_state(mid=2647.0)) is False
    assert len(fake.sent) == 1

    # Ranges change -> send again. Break -> send again.
    assert watcher.observe_state(make_state(range_high=2652.0)) is True
    assert watcher.observe_state(make_state(status="BREAK_UP",
                                            range_high=2652.0)) is True
    assert len(fake.sent) == 3
    assert all("BUY ref" in message for message in fake.sent)


def test_watcher_never_sends_while_forming_or_dead():
    fake = FakeNotifier()
    watcher = TelegramRangeWatcher(telegram_settings(), notifier=fake)
    assert watcher.observe_state(make_state(status="FORMING")) is False
    assert watcher.observe_state(make_state(ok=False)) is False
    # A stale feed (holiday/weekend: ok=True but the last tick is hours old)
    # must not send either — its ranges are yesterday's prices.
    stale_state = make_state()
    stale_state["feed"] = {"state": "stale", "tick_age_sec": 46830.0}
    assert watcher.observe_state(stale_state) is False
    down_state = make_state()
    down_state["feed"] = {"state": "down", "tick_age_sec": None}
    assert watcher.observe_state(down_state) is False
    assert fake.sent == []
    # Recovery re-confirms the ranges once (fingerprint was cleared).
    assert watcher.observe_state(make_state()) is True
    assert len(fake.sent) == 1


def test_watcher_disabled_flag_stays_silent():
    fake = FakeNotifier()
    cfg = telegram_settings(telegram_alerts_enabled=False)
    watcher = TelegramRangeWatcher(cfg, notifier=fake)
    assert watcher.enabled is False
    assert watcher.observe_state(make_state()) is False
    assert fake.sent == []
    # ...but the explicit one-off sends still work.
    watcher.send_test(NOW)
    assert len(fake.sent) == 1


def test_watcher_send_failure_retries_next_poll():
    fake = FakeNotifier(fail=True)
    watcher = TelegramRangeWatcher(telegram_settings(), notifier=fake)
    assert watcher.observe_state(make_state()) is False  # swallowed, logged
    fake.fail = False
    assert watcher.observe_state(make_state()) is True    # retry succeeds
    assert len(fake.sent) == 1


def test_watcher_observe_snapshot_dead_feed_sends_nothing():
    fake = FakeNotifier()
    cfg = telegram_settings()
    watcher = TelegramRangeWatcher(cfg, notifier=fake)
    snapshot = error_snapshot(cfg, "MT5 not connected", now_utc=NOW)
    assert watcher.observe_snapshot(snapshot, cfg) is False
    assert fake.sent == []


def test_send_current_is_unconditional():
    fake = FakeNotifier()
    watcher = TelegramRangeWatcher(telegram_settings(), notifier=fake)
    watcher.send_current(make_state(status="FORMING"), NOW)
    assert len(fake.sent) == 1 and "BUY ref" in fake.sent[0]


# ---------------------------------------------------------------------------
# CLI dry-run + health flags
# ---------------------------------------------------------------------------
def test_cli_test_dry_run_prints_without_sending(tmp_path, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GOLD_MT5_SYMBOL=XAUUSD\n"
        f"TELEGRAM_BOT_TOKEN={SECRET}\n"
        "TELEGRAM_CHAT_ID=-100123\n"
        "TELEGRAM_TIMEZONE=Asia/Kuala_Lumpur\n", encoding="utf-8")
    code = telegram_main(["--test", "--dry-run", "--env", str(env_file)])
    out = capsys.readouterr().out
    assert code == 0
    assert "Telegram connected" in out
    assert SECRET not in out


def test_cli_test_unconfigured_fails_cleanly(tmp_path, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text("GOLD_MT5_SYMBOL=XAUUSD\n", encoding="utf-8")
    code = telegram_main(["--test", "--env", str(env_file)])
    err = capsys.readouterr().err
    assert code == 2
    assert "TELEGRAM_BOT_TOKEN" in err


class StubMonitor:
    def __init__(self, snapshot):
        self._snapshot = snapshot

    @property
    def latest(self):
        return self._snapshot


def test_health_reports_telegram_flags_without_token():
    cfg = telegram_settings()
    server = ThreadingHTTPServer(("127.0.0.1", 0),
                                 make_handler(StubMonitor(None), cfg))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/health"
        with urllib.request.urlopen(url, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
    finally:
        server.shutdown()
        server.server_close()
    assert payload["telegram_alerts_enabled"] is True
    assert payload["telegram_configured"] is True
    assert SECRET not in json.dumps(payload)


def test_telegram_module_has_no_order_path():
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent
              / "gold_bot" / "telegram_notify.py").read_text(encoding="utf-8")
    assert "api.telegram.org" in source
    for token in ("order_send", "order_check", "send_order", "MetaTrader5",
                  "mt5_feed"):
        assert token not in source
