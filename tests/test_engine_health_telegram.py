#!/usr/bin/env python3
"""Hermetic tests for deduplicated Gold/BTC engine-health Telegram alerts.

The monitor reads only the local live-status-file mtimes, uses the shared
Telegram transport with fake senders, and never invokes systemd or a trading
module. Tests pin per-book stale/unknown/recovery transitions, retry behavior,
configuration masking, dry-run/status read-only guarantees, and its integration
contract with the existing autosync cadence.

Run: python3 tests/test_engine_health_telegram.py
"""
from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools import engine_health_telegram as alerts  # noqa: E402

NOW = datetime(2026, 12, 6, 16, 0, tzinfo=timezone.utc)
TOKEN = "123456789:AAH-engine-health-secret"
CHAT = "987654321"
PASSES = 0
FAILS = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASSES, FAILS
    if condition:
        PASSES += 1
        print(f"  [PASS] {label}")
    else:
        FAILS += 1
        print(f"  [FAIL] {label}{(': ' + detail) if detail else ''}")


def make_repo(root: Path, *, gold_age: float | None = 1,
              btc_age: float | None = 1) -> None:
    for book, age in (("gold", gold_age), ("btc", btc_age)):
        log_dir = root / ("logs" if book == "gold" else "btc/logs")
        log_dir.mkdir(parents=True, exist_ok=True)
        if age is None:
            continue
        path = log_dir / "live_status.json"
        path.write_text('{"connected":true}\n', encoding="utf-8")
        stamp = (NOW - timedelta(minutes=age)).timestamp()
        os.utime(path, (stamp, stamp))


def set_age(root: Path, book: str, age: float | None) -> None:
    path = root / ("logs" if book == "gold" else "btc/logs") / "live_status.json"
    if age is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text('{}\n', encoding="utf-8")
    stamp = (NOW - timedelta(minutes=age)).timestamp()
    os.utime(path, (stamp, stamp))


def configured(enabled: bool = True) -> dict:
    return {
        "configured": True,
        "missing": [],
        "bot_token": TOKEN,
        "chat_id": CHAT,
        "token_masked": "123456789:AAH…ecret",
        "chat_masked": "••••4321",
        "engine_alerts_enabled": enabled,
        "stale_minutes": 10.0,
    }


def main() -> int:
    # Isolate all test configuration from machine/user credentials.
    for key in [key for key in os.environ if key.startswith("TELEGRAM_")]:
        os.environ.pop(key, None)
    temp = Path(tempfile.mkdtemp(prefix="engine_health_telegram_"))
    repo = temp / "repo"
    state = temp / "logs" / "state.json"
    repo.mkdir()

    print("== 1. health is per-engine, mtime-based, and clock-pinned")
    make_repo(repo, gold_age=4, btc_age=18)
    snapshot = alerts.health_snapshot(repo, NOW, stale_minutes=10)
    check("Gold is healthy below the shared 10-minute boundary",
          snapshot["books"]["gold"]["verdict"] == "ok")
    check("BTC independently goes stale above the boundary",
          snapshot["books"]["btc"]["verdict"] == "stale")
    check("health timestamp is deterministic UTC",
          snapshot["as_of_utc"] == "2026-12-06T16:00:00Z")
    set_age(repo, "btc", None)
    snapshot = alerts.health_snapshot(repo, NOW, stale_minutes=10)
    check("a missing live-status file is unknown, never healthy",
          snapshot["books"]["btc"]["verdict"] == "unknown")

    print("== 2. credentials, alert switch and threshold are merged safely")
    env_file = temp / ".env"
    env_file.write_text(
        f'TELEGRAM_BOT_TOKEN="{TOKEN}"\nTELEGRAM_CHAT_ID="{CHAT}"\n'
        "TELEGRAM_ENGINE_ALERTS=0\n",
        encoding="utf-8")
    cfg = alerts.load_config(environ={}, env_file=env_file)
    check("quoted shared Telegram credentials are recognized", cfg["configured"])
    check("engine alert switch can be disabled independently",
          cfg["engine_alerts_enabled"] is False)
    check("default threshold matches heartbeat.py",
          cfg["stale_minutes"] == alerts.heartbeat_tool.DEFAULT_STALE_MIN)
    cfg_override = alerts.load_config(
        environ={"TELEGRAM_ENGINE_ALERTS": "1", "HEARTBEAT_STALE_MINUTES": "15"},
        env_file=env_file)
    check("process environment overrides dotenv values",
          cfg_override["engine_alerts_enabled"] is True
          and cfg_override["stale_minutes"] == 15.0)
    status_text = json.dumps(alerts.status(repo, cfg=cfg_override,
                                           state_path=state, now=NOW), ensure_ascii=False)
    check("status masks both credentials", TOKEN not in status_text and CHAT not in status_text
          and "123456789:…ret" in status_text and "4321" in status_text)
    check("status does not create dedup state", not state.exists())

    print("== 3. first healthy poll baselines quietly; failures and recovery notify once")
    make_repo(repo, gold_age=1, btc_age=1)
    sent: list[str] = []
    sender = lambda text: (sent.append(text) or {"ok": True})
    result = alerts.run_once(repo, cfg=configured(), state_path=state, now=NOW, sender=sender)
    check("healthy initial poll is quiet", result["action"] == "quiet" and not sent)
    baseline_row = alerts.load_state(state)["books"]["gold"]
    check("healthy status becomes the dedup baseline without claiming a message was sent",
          baseline_row["last_observed_status"] == "ok"
          and baseline_row["last_notified_at"] is None)

    set_age(repo, "gold", 17)
    result = alerts.run_once(repo, cfg=configured(), state_path=state, now=NOW, sender=sender)
    check("Gold stale transition sends one failure alert",
          result["action"] == "sent" and len(sent) == 1
          and result["events"][0]["book"] == "gold"
          and result["events"][0]["kind"] == "failure")
    check("failure alert gives the stale age, threshold and read-only diagnostics",
          "Gold (GOLD) engine stale" in sent[-1]
          and "17.0 minutes" in sent[-1] and "10 minutes" in sent[-1]
          and "systemctl status scalper-bot" in sent[-1]
          and "journalctl -u scalper-bot" in sent[-1])
    check("failure alert contains no account/position or strategy details",
          "balance" not in sent[-1].lower() and "position" not in sent[-1].lower()
          and "strategy" not in sent[-1].lower())
    result = alerts.run_once(repo, cfg=configured(), state_path=state, now=NOW, sender=sender)
    check("repeat stale poll is deduplicated", result["action"] == "quiet" and len(sent) == 1)

    set_age(repo, "gold", 1)
    result = alerts.run_once(repo, cfg=configured(), state_path=state, now=NOW, sender=sender)
    check("fresh status sends a recovery message", result["action"] == "sent"
          and len(sent) == 2 and "Gold (GOLD) engine recovered" in sent[-1])
    result = alerts.run_once(repo, cfg=configured(), state_path=state, now=NOW, sender=sender)
    check("repeated healthy poll does not repeat recovery", result["action"] == "quiet"
          and len(sent) == 2)

    print("== 4. BTC alerts are independent and send-failures retry")
    set_age(repo, "btc", 24)
    result = alerts.run_once(repo, cfg=configured(), state_path=state, now=NOW, sender=sender)
    check("BTC stale transition identifies Bitcoin and its own service",
          result["action"] == "sent" and result["events"][0]["book"] == "btc"
          and "Bitcoin (BTCUSD) engine stale" in sent[-1]
          and "scalper-btc-bot" in sent[-1])
    set_age(repo, "btc", None)
    result = alerts.run_once(repo, cfg=configured(), state_path=state, now=NOW, sender=sender)
    check("stale-to-missing transition raises an unknown-state alert",
          result["action"] == "sent" and result["events"][0]["status"] == "unknown"
          and "engine health unknown" in sent[-1])
    set_age(repo, "btc", 1)
    result = alerts.run_once(repo, cfg=configured(), state_path=state, now=NOW, sender=sender)
    check("unknown-to-fresh transition sends a recovery notice",
          result["action"] == "sent" and result["events"][0]["kind"] == "recovery"
          and "Bitcoin (BTCUSD) engine recovered" in sent[-1])

    retry_state = temp / "logs" / "retry.json"
    set_age(repo, "gold", 30)
    failed = alerts.run_once(repo, cfg=configured(), state_path=retry_state, now=NOW,
                             sender=lambda _text: {"ok": False, "description": "HTTP 503"})
    check("failed Telegram delivery is reported and not marked notified",
          failed["action"] == "failed"
          and alerts.load_state(retry_state)["books"]["gold"]["last_observed_status"] is None)
    retry = alerts.run_once(repo, cfg=configured(), state_path=retry_state, now=NOW,
                            sender=sender)
    check("the next poll retries an undelivered failure alert",
          retry["action"] == "sent" and retry["events"][0]["book"] == "gold")

    print("== 5. disabled, unconfigured and dry-run paths never send or write state")
    disabled_state = temp / "logs" / "disabled.json"
    result = alerts.run_once(repo, cfg=configured(enabled=False), state_path=disabled_state,
                             now=NOW, sender=sender)
    check("explicit alert opt-out is quiet", result["action"] == "disabled"
          and not disabled_state.exists())
    unconfigured = {"configured": False, "missing": ["TELEGRAM_BOT_TOKEN"]}
    result = alerts.run_once(repo, cfg=unconfigured, state_path=disabled_state,
                             now=NOW, sender=sender)
    check("missing shared credentials are quiet", result["action"] == "not_configured"
          and not disabled_state.exists())
    dry_state = temp / "logs" / "dry.json"
    result = alerts.run_once(repo, cfg=unconfigured, state_path=dry_state, now=NOW,
                             sender=sender, dry_run=True)
    check("dry-run previews failure transitions without sending or writing",
          result["action"] == "dry_run" and result["events"]
          and not dry_state.exists())

    print("== 6. monitor has no trading/service-control imports and autosync calls it")
    source = (ROOT / "tools" / "engine_health_telegram.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = {alias.name.split(".")[0]
               for node in ast.walk(tree)
               if isinstance(node, ast.Import)
               for alias in node.names}
    imports |= {node.module.split(".")[0]
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module}
    check("monitor imports no strategy, engine, MT5 or subprocess module",
          not (imports & {"config", "strategy", "run", "paper", "mt5_bridge", "subprocess"}))
    check("monitor source has no service start/stop/restart action",
          "systemctl start" not in source and "systemctl stop" not in source
          and "systemctl restart" not in source)
    autosync = (ROOT / "tools" / "autosync.sh").read_text(encoding="utf-8")
    check("existing autosync invokes the monitor quietly, with no new timer",
          "tools/engine_health_telegram.py" in autosync
          and "--quiet" in autosync and "engine-health Telegram" in autosync)

    print(f"\n{PASSES} passed; {FAILS} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
