#!/usr/bin/env python3
"""Send deduplicated Telegram alerts when either scalper engine goes stale.

Autosync invokes this after each of its existing 15-minute checks. Health is
computed from the two machine-local ``live_status.json`` mtimes via the same
logic as ``tools/heartbeat.py``; it is not inferred from the last trade. A
failure/unknown alert is sent once per status transition, followed by one
recovery message when that engine returns to ``ok``.

This tool only reads engine status files and writes its own ignored dedup state.
It never reads market data, imports the trading configs, restarts a service, or
touches an account/order. It reuses the bot/chat credentials already configured
for the consensus Telegram alerts in ``.env``.

Commands::

    python3 tools/engine_health_telegram.py --status     # no HTTP, no writes
    python3 tools/engine_health_telegram.py --dry-run    # show transition(s); no HTTP/state writes
    python3 tools/engine_health_telegram.py --test       # send one test message
    python3 tools/engine_health_telegram.py              # evaluate and send transitions

``TELEGRAM_ENGINE_ALERTS=0`` disables these messages; default is on when
Telegram credentials exist. Autosync's 15-minute cadence bounds alert latency.
"""
from __future__ import annotations

import argparse
import fcntl
import html
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import heartbeat as heartbeat_tool  # noqa: E402 - stdlib-only liveness calculation
import telegram_notify  # noqa: E402 - shared, token-redacting Bot API transport

ENV_FILE = ROOT / ".env"
STATE_REL = Path("logs") / "engine_health_telegram_state.json"
LOCK_REL = Path("logs") / "engine_health_telegram_state.lock"
STATE_VERSION = 1
ENABLE_KEY = "TELEGRAM_ENGINE_ALERTS"
BOOKS = {
    "gold": {
        "label": "Gold (GOLD)",
        "unit": "scalper-bot",
        "check": "systemctl status scalper-bot",
        "journal": "journalctl -u scalper-bot -n 40 --no-pager",
    },
    "btc": {
        "label": "Bitcoin (BTCUSD)",
        "unit": "scalper-btc-bot",
        "check": "systemctl status scalper-btc-bot",
        "journal": "journalctl -u scalper-btc-bot -n 40 --no-pager",
    },
}
FAILURE_STATES = {"stale", "unknown"}
VALID_STATES = {"ok", *FAILURE_STATES}


def _now_utc(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _json_read(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _enabled_value(raw: Any, default: bool = True) -> bool:
    if raw is None or not str(raw).strip():
        return default
    value = str(raw).strip().split()[0].lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return default


def load_config(environ=None, env_file=None) -> dict[str, Any]:
    """Shared Telegram credentials + alert switch + heartbeat threshold."""
    env = dict(os.environ if environ is None else environ)
    path = Path(env_file) if env_file is not None else ENV_FILE
    merged = telegram_notify.parse_env_file(path)
    for key, value in env.items():
        if value is not None and str(value).strip():
            merged[key] = str(value).strip()
    cfg = telegram_notify.load_telegram_config(environ=env, env_file=path, profile="gold")
    cfg["engine_alerts_enabled"] = _enabled_value(merged.get(ENABLE_KEY), True)
    try:
        # This mirrors heartbeat.py: systemd EnvironmentFile values and
        # explicit process environment are visible here; cron callers may
        # export the same key when they override the default.
        threshold = float(env.get("HEARTBEAT_STALE_MINUTES",
                                 heartbeat_tool.DEFAULT_STALE_MIN))
        if not math.isfinite(threshold) or threshold < 0:
            raise ValueError
    except (TypeError, ValueError):
        threshold = heartbeat_tool.DEFAULT_STALE_MIN
    cfg["stale_minutes"] = threshold
    return cfg


def health_snapshot(root: Path = ROOT, now: datetime | None = None,
                    stale_minutes: float | None = None) -> dict[str, Any]:
    """Fresh local liveness snapshot; never writes or trusts a published cache.

    The live-status mtime and stale boundary are the same ones used by
    ``tools/heartbeat.py``. No account, position, strategy or market data is
    read; a missing status file is reported as unknown.
    """
    current = _now_utc(now)
    threshold = (heartbeat_tool.DEFAULT_STALE_MIN if stale_minutes is None
                 else float(stale_minutes))
    if not math.isfinite(threshold) or threshold < 0:
        raise ValueError("stale_minutes must be a finite non-negative number")
    root = Path(root).resolve()
    books: dict[str, Any] = {}
    for name in BOOKS:
        log_dir = root / heartbeat_tool.BOOKS[name]
        live_path = log_dir / "live_status.json"
        age = heartbeat_tool._age_minutes(live_path, current.timestamp())
        verdict = "unknown" if age is None else "stale" if age > threshold else "ok"
        books[name] = {
            "verdict": verdict,
            "engine_status_age_min": age,
        }
    try:
        host = os.uname().nodename
    except Exception:
        host = "?"
    return {
        "as_of_utc": _iso(current),
        "host": host,
        "verdict": ("stale" if any(book["verdict"] == "stale" for book in books.values())
                    else "unknown" if any(book["verdict"] == "unknown" for book in books.values())
                    else "ok"),
        "stale_after_minutes": threshold,
        "books": books,
    }


def default_state() -> dict[str, Any]:
    return {"version": STATE_VERSION, "books": {}}


def normalize_state(raw: Any) -> dict[str, Any]:
    state = default_state()
    books = raw.get("books") if isinstance(raw, dict) else None
    if not isinstance(books, dict):
        return state
    for name in BOOKS:
        row = books.get(name)
        if not isinstance(row, dict):
            continue
        status = row.get("last_observed_status")
        if status not in VALID_STATES:
            status = None
        state["books"][name] = {
            "last_observed_status": status,
            "last_notified_at": row.get("last_notified_at")
            if isinstance(row.get("last_notified_at"), str) else None,
            "last_attempt_at": row.get("last_attempt_at")
            if isinstance(row.get("last_attempt_at"), str) else None,
            "last_error": row.get("last_error")
            if isinstance(row.get("last_error"), str) else None,
        }
    return state


def load_state(path: Path) -> dict[str, Any]:
    return normalize_state(_json_read(Path(path)))


def save_state(state: dict[str, Any], path: Path) -> bool:
    """Atomic state write. The state file is gitignored and never contains secrets."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tmp.open("w", encoding="utf-8") as stream:
            json.dump(state, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def _book_health(snapshot: dict[str, Any], name: str) -> dict[str, Any]:
    raw_books = snapshot.get("books")
    raw = raw_books.get(name) if isinstance(raw_books, dict) else None
    if not isinstance(raw, dict):
        raw = {}
    status = raw.get("verdict")
    if status not in VALID_STATES:
        status = "unknown"
    age = raw.get("engine_status_age_min")
    if type(age) not in (int, float):
        age = None
    else:
        age = float(age)
    return {
        "verdict": status,
        "engine_status_age_min": age,
    }


def _age_text(age: float | None) -> str:
    if age is None:
        return "unknown"
    return f"{age:.1f} minutes"


def format_failure(name: str, health: dict[str, Any], snapshot: dict[str, Any],
                   stale_minutes: float) -> str:
    """Build a short HTML Telegram alert with all dynamic values escaped."""
    spec = BOOKS[name]
    label = html.escape(spec["label"])
    status = health["verdict"]
    as_of = html.escape(str(snapshot.get("as_of_utc") or "unknown"))
    age = html.escape(_age_text(health.get("engine_status_age_min")))
    threshold = html.escape(f"{float(stale_minutes):g} minutes")
    if status == "stale":
        heading = f"🚨 <b>{label} engine stale</b>"
        issue = f"No fresh engine status for {age} (threshold: {threshold})."
    else:
        heading = f"⚠️ <b>{label} engine health unknown</b>"
        issue = "No usable live engine status file was found."
    return "\n".join([
        heading,
        issue,
        f"Last health check: {as_of}",
        "Check on the MT5 host:",
        f"<code>{html.escape(spec['check'])}</code>",
        f"<code>{html.escape(spec['journal'])}</code>",
        "Automated engine-health alert; not a trade signal.",
    ])


def format_recovery(name: str, health: dict[str, Any], snapshot: dict[str, Any]) -> str:
    spec = BOOKS[name]
    label = html.escape(spec["label"])
    as_of = html.escape(str(snapshot.get("as_of_utc") or "unknown"))
    age = html.escape(_age_text(health.get("engine_status_age_min")))
    return "\n".join([
        f"✅ <b>{label} engine recovered</b>",
        f"Engine status is fresh again ({age}).",
        f"Last health check: {as_of}",
        "Automated engine-health recovery notice; no trading setting was changed.",
    ])


def plan_transitions(snapshot: dict[str, Any], state: dict[str, Any],
                     now: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return unsent transition events and healthy baselines to initialize."""
    events: list[dict[str, Any]] = []
    baseline: dict[str, Any] = {}
    for name in BOOKS:
        health = _book_health(snapshot, name)
        previous = (state.get("books", {}).get(name) or {}).get("last_observed_status")
        current = health["verdict"]
        if current == "ok":
            if previous in FAILURE_STATES:
                events.append({"book": name, "kind": "recovery", "status": current,
                               "message": format_recovery(name, health, snapshot)})
            elif previous is None:
                baseline[name] = {"last_observed_status": "ok",
                                  "last_notified_at": None,
                                  "last_attempt_at": None, "last_error": None}
        elif current in FAILURE_STATES and previous != current:
            events.append({"book": name, "kind": "failure", "status": current,
                           "message": format_failure(
                               name, health, snapshot,
                               snapshot.get("stale_after_minutes", 10.0))})
    return events, baseline


def run_once(root: Path = ROOT, *, cfg: dict[str, Any] | None = None,
             state_path: Path | None = None, now: datetime | None = None,
             stale_minutes: float | None = None, sender: Callable | None = None,
             dry_run: bool = False) -> dict[str, Any]:
    """Check both engines, sending at most one message per status transition."""
    root = Path(root).resolve()
    current = _now_utc(now)
    cfg = cfg if cfg is not None else load_config()
    state_path = Path(state_path) if state_path is not None else root / STATE_REL
    state = load_state(state_path)
    threshold = (cfg.get("stale_minutes", heartbeat_tool.DEFAULT_STALE_MIN)
                 if stale_minutes is None else stale_minutes)
    snapshot = health_snapshot(root, current, threshold)
    events, baseline = plan_transitions(snapshot, state, current)
    health = {name: _book_health(snapshot, name) for name in BOOKS}

    if dry_run:
        return {"action": "dry_run", "health": health,
                "events": [{k: v for k, v in event.items() if k != "message"}
                           | {"message": event["message"]} for event in events]}
    if not cfg.get("engine_alerts_enabled", True):
        return {"action": "disabled", "health": health, "events": []}
    if not cfg.get("configured"):
        return {"action": "not_configured", "missing": cfg.get("missing") or [],
                "health": health, "events": []}

    # Record healthy baselines so the first later stale/unknown state is a
    # transition. Failure states are recorded only after Telegram accepts them.
    state["books"].update(baseline)
    if baseline and not save_state(state, state_path):
        baseline_warning = "could not persist initial healthy state"
    else:
        baseline_warning = None

    send = sender or (lambda message: telegram_notify.send_message(cfg, message))
    results: list[dict[str, Any]] = []
    failed = False
    for event in events:
        try:
            sent = send(event["message"])
            if not isinstance(sent, dict):
                sent = {"ok": False, "description": "sender returned an invalid result"}
        except Exception as exc:
            sent = {"ok": False,
                    "description": telegram_notify.redact(f"{type(exc).__name__}: {exc}",
                                                          cfg.get("bot_token", ""))}
        result = {key: value for key, value in event.items() if key != "message"}
        result["ok"] = bool(sent.get("ok"))
        if sent.get("ok"):
            state["books"][event["book"]] = {
                "last_observed_status": event["status"],
                "last_notified_at": _iso(current),
                "last_attempt_at": _iso(current),
                "last_error": None,
            }
            if not save_state(state, state_path):
                result["warning"] = "message sent, but dedup state could not be saved"
        else:
            failed = True
            result["description"] = str(sent.get("description") or "Telegram send failed")
            state["books"].setdefault(event["book"], {})
            state["books"][event["book"]].update(
                last_attempt_at=_iso(current), last_error=result["description"])
            if not save_state(state, state_path):
                result["warning"] = "Telegram send failed and attempt state could not be saved"
        results.append(result)

    action = "failed" if failed else "sent" if results else "quiet"
    output = {"action": action, "health": health, "events": results}
    if baseline_warning:
        output["warning"] = baseline_warning
    return output


def status(root: Path = ROOT, *, cfg: dict[str, Any] | None = None,
           state_path: Path | None = None, now: datetime | None = None,
           stale_minutes: float | None = None) -> dict[str, Any]:
    """Read-only masked config and live local health; no HTTP or state writes."""
    root = Path(root).resolve()
    current = _now_utc(now)
    cfg = cfg if cfg is not None else load_config()
    state_path = Path(state_path) if state_path is not None else root / STATE_REL
    threshold = (cfg.get("stale_minutes", heartbeat_tool.DEFAULT_STALE_MIN)
                 if stale_minutes is None else stale_minutes)
    snapshot = health_snapshot(root, current, threshold)
    state = load_state(state_path)
    return {
        "action": "status",
        "enabled": bool(cfg.get("engine_alerts_enabled", True)),
        "configured": bool(cfg.get("configured")),
        "missing": cfg.get("missing") or [],
        "bot": cfg.get("token_masked"),
        "chat": cfg.get("chat_masked"),
        "stale_after_minutes": snapshot.get("stale_after_minutes"),
        "checked_at_utc": _iso(current),
        "books": {
            name: {**_book_health(snapshot, name),
                  "last_observed_status": (state.get("books", {}).get(name) or {}).get(
                      "last_observed_status"),
                  "last_notified_at": (state.get("books", {}).get(name) or {}).get(
                      "last_notified_at"),
                  "last_error": (state.get("books", {}).get(name) or {}).get("last_error")}
            for name in BOOKS
        },
    }


def _test_message() -> str:
    return ("✅ <b>Scalper engine-health alerts test</b>\n"
            "Telegram delivery is configured. This is a test only; no engine "
            "state or trading setting was changed.")


def _lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def main(argv=None, *, sender: Callable | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=str(ROOT), help="repo root (default: this checkout)")
    parser.add_argument("--env-file", default=None, help="dotenv path; defaults to repo .env")
    parser.add_argument("--state-file", default=None, help="override the ignored dedup state path")
    parser.add_argument("--stale-minutes", type=float, default=None,
                        help="override heartbeat threshold; default HEARTBEAT_STALE_MINUTES (10)")
    parser.add_argument("--dry-run", action="store_true", help="show alerts without HTTP or state writes")
    parser.add_argument("--status", action="store_true", help="masked config + current local health; no HTTP")
    parser.add_argument("--test", action="store_true", help="send one test message; does not change dedup state")
    parser.add_argument("--quiet", action="store_true", help="suppress no-op output (for autosync)")
    args = parser.parse_args(argv)

    root = Path(args.repo).resolve()
    state_path = Path(args.state_file) if args.state_file else root / STATE_REL
    if args.state_file and not state_path.is_absolute():
        state_path = root / state_path
    cfg = load_config(env_file=args.env_file or root / ".env")
    if args.status:
        print(json.dumps(status(root, cfg=cfg, state_path=state_path,
                                stale_minutes=args.stale_minutes), indent=2, sort_keys=True))
        return 0
    if args.test:
        if not cfg.get("configured"):
            print(json.dumps({"action": "test", "ok": False,
                              "missing": cfg.get("missing") or []}, sort_keys=True))
            return 2
        result = (sender or (lambda message: telegram_notify.send_message(cfg, message)))(_test_message())
        print(json.dumps({"action": "test", "ok": bool(result.get("ok")),
                          "description": result.get("description"),
                          "bot": cfg.get("token_masked"), "chat": cfg.get("chat_masked")},
                         sort_keys=True))
        return 0 if result.get("ok") else 1

    if args.dry_run:
        result = run_once(root, cfg=cfg, state_path=state_path,
                          stale_minutes=args.stale_minutes, dry_run=True)
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
        return 0

    lock_path = (root / LOCK_REL if args.state_file is None
                 else Path(str(state_path) + ".lock"))
    lock = _lock(lock_path)
    if lock is None:
        if not args.quiet:
            print(json.dumps({"action": "skip", "reason": "another health-alert run holds the lock"}))
        return 0
    try:
        result = run_once(root, cfg=cfg, state_path=state_path,
                          stale_minutes=args.stale_minutes, sender=sender)
    finally:
        lock.close()

    if not args.quiet or result["action"] not in {"quiet", "disabled", "not_configured"}:
        if args.quiet:
            print(json.dumps(result, sort_keys=True, separators=(",", ":"), default=str))
        else:
            print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 1 if result["action"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
