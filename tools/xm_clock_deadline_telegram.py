#!/usr/bin/env python3
"""Warn, once, before the XM broker-clock evidence expires.

`tools/xm_clock_evidence.py` refuses evidence whose newest observation is older
than `MAX_EVIDENCE_AGE` (14 days), and refuses it after the next DST switch even
sooner. That refusal is correct -- it is how a stale offset is kept out of a
chart -- but with `BTC_CLOCK_SOURCE=xm` it darkens `/btc` and `/btc/consensus`
on BOTH dashboards, and the failure is silent until someone opens the page.

A calendar reminder depends on a person remembering to look at a calendar. This
tool is the same reminder, delivered by the notifier that is already running:
autosync invokes it after each 15-minute check, it reuses the same Telegram
credentials as the other alerts, adds no timer and changes no service.

What it reads: the evidence JSON (its `last_observation_utc` and the stated
rule) and the same in-repo builder the reader uses, so the predicted expiry is
what the reader will actually do -- not a second copy of the rule. No market
data, no account, no order, no service change, no config import.

    python3 tools/xm_clock_deadline_telegram.py --status    # no HTTP, no writes
    python3 tools/xm_clock_deadline_telegram.py --dry-run   # show what would send
    python3 tools/xm_clock_deadline_telegram.py --test      # send one test message
    python3 tools/xm_clock_deadline_telegram.py             # evaluate and send

`TELEGRAM_XM_CLOCK_ALERTS=0` disables these messages; the default is on when
Telegram credentials exist. Warnings start `WARN_DAYS` before expiry and the
whole curve is recomputed on every run, so there is exactly one alert per
threshold band per expiry date -- no daily nagging, and a re-recorded evidence
file starts a new band set instead of repeating an old one.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "tools"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import telegram_notify  # noqa: E402 - shared, token-redacting Bot API transport

STATE_REL = Path("logs") / "xm_clock_deadline_telegram_state.json"
LOCK_REL = Path("logs") / "xm_clock_deadline_telegram_state.lock"
ENABLE_KEY = "TELEGRAM_XM_CLOCK_ALERTS"
DEFAULT_EVIDENCE = ROOT / "docs" / "xm_clock_evidence_2026-12-06.json"

# Days-before-expiry at which a fresh warning is sent. The LAST band also covers
# "already expired", so the first run after an expiry still says so once.
WARN_BANDS = (7, 3, 1, 0)
PROFILE = "gold"          # shares the Gold/BTC notifier credentials


def _enabled_value(raw: Any, default: bool) -> bool:
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


def load_config(environ=None, env_file=None) -> dict[str, Any]:
    """Shared Telegram credentials + this tool's own switch."""
    env = dict(os.environ if environ is None else environ)
    path = Path(env_file) if env_file is not None else ROOT / ".env"
    merged = telegram_notify.parse_env_file(path)
    for key, value in env.items():
        if value is not None and str(value).strip():
            merged[key] = str(value).strip()
    cfg = telegram_notify.load_telegram_config(environ=env, env_file=path, profile=PROFILE)
    cfg["clock_alerts_enabled"] = _enabled_value(merged.get(ENABLE_KEY), True)
    return cfg


def _utc(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    return current if current.tzinfo else current.replace(tzinfo=timezone.utc)


def deadline(evidence_path: Path = DEFAULT_EVIDENCE,
             now: datetime | None = None) -> dict[str, Any]:
    """When does the evidence stop being usable, and why?

    The expiry is found by asking the real builder, not by re-deriving the rule:
    walk forward from `now` until `build_intervals()` refuses, then report the
    last instant that still worked. Both limits (age and the DST switch) are
    therefore represented exactly as the reader applies them.
    """
    sys.path.insert(0, str(ROOT / "tools"))
    import xm_clock_evidence as evidence_lib

    current = _utc(now)
    try:
        evidence = evidence_lib._load(str(evidence_path))
    except Exception as exc:                              # noqa: BLE001 - reported
        return {"ok": False, "reason": f"cannot read the clock evidence: {exc}"}
    last_run = (evidence.get("runs") or [])[-1] if evidence.get("runs") else {}
    observed_to = evidence_lib.utc_now(last_run["last_observation_utc"]) if last_run else None
    age_limit = (observed_to + evidence_lib.MAX_EVIDENCE_AGE) if observed_to else None

    # Binary search the last usable instant over the next two years: the builder
    # is monotone (once it refuses for age or a switch it does not recover).
    low, high = 0.0, 366.0 * 2 * 86400
    try:
        evidence_lib.build_intervals(evidence, now=current,
                                     server=last_run.get("server") or "",
                                     require_server=False)
    except Exception as exc:                              # noqa: BLE001 - reported
        return {"ok": False,
                "reason": f"the evidence is already unusable: {exc}",
                "expired": True, "observed_to": observed_to, "age_limit": age_limit,
                "stated_rule": evidence_lib.STATED_RULE}
    for _ in range(48):
        middle = (low + high) / 2
        moment = current + timedelta(seconds=middle)
        try:
            evidence_lib.build_intervals(evidence, now=moment,
                                         server=last_run.get("server") or "",
                                         require_server=False)
            low = middle
        except Exception:                                 # noqa: BLE001 - the boundary
            high = middle
    expires = current + timedelta(seconds=low)   # datetime, never nested
    try:
        evidence_lib.build_intervals(evidence, now=expires + timedelta(seconds=120),
                                     server=last_run.get("server") or "",
                                     require_server=False)
        refusal = ""
    except Exception as exc:                              # noqa: BLE001 - the reason
        refusal = str(exc)
    return {"ok": True, "expires_at": expires, "reason_after": refusal,
            "observed_to": observed_to, "age_limit": age_limit,
            "stated_rule": evidence_lib.STATED_RULE,
            "evidence_path": str(evidence_path)}


def band_for(days_left: float) -> int | None:
    """The tightest warning band crossed so far, else None.

    Bands are "warn at N days left". With 4.9 days left both the 7-day and the
    3-day band have been crossed, and the honest message is the 3-day one; the
    7-day message would understate the urgency.
    """
    crossed = [band for band in WARN_BANDS if days_left <= band]
    return min(crossed) if crossed else None


def load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temp, path)


def _message(info: dict[str, Any], band: int, days_left: float) -> str:
    stamp = info["expires_at"].strftime("%Y-%m-%d %H:%M UTC")
    when = ("already EXPIRED" if days_left < 0 else
            f"expires in {days_left:.1f} day(s), at {stamp}")
    lines = [
        f"<b>XM broker-clock evidence {when}</b>",
        "",
        "With <code>BTC_CLOCK_SOURCE=xm</code> the /btc and /btc/consensus pages "
        "on BOTH dashboards refuse to convert while this is unusable — the pages "
        "go dark with the reason rather than showing public data.",
        "",
        f"Last observation: {info['observed_to'].strftime('%Y-%m-%d %H:%M UTC')}"
        if info.get("observed_to") else "Last observation: unknown",
        f"Stated rule: {info['stated_rule']}",
    ]
    if info.get("reason_after"):
        lines += ["", f"Why: {info['reason_after']}"]
    lines += [
        "",
        "Re-record it (in the Gold repo checkout, where the quote logs live):",
        "<code>python3 tools/xm_clock_evidence.py record --csv-dir "
        "&lt;fresh quotes-*.csv&gt; --out docs/xm_clock_evidence_YYYY-MM-DD.json</code>",
        "then run the self-test and <code>tests/test_xm_clock_evidence.py</code>, "
        "and commit the new file.",
        "",
        f"Detail: <code>tools/xm_clock_deadline_telegram.py --status</code> "
        f"(this is the {band}-day warning)",
    ]
    return "\n".join(lines)


def _test_message() -> str:
    return ("<b>XM clock-deadline alert test</b>\n\n"
            "If the broker-clock evidence expires, /btc and /btc/consensus go dark "
            "instead of falling back to public data. This notifier warns before that "
            "happens. No market data was read and no service was touched.")


def run_once(*, cfg: dict, state_path: Path, dry_run: bool = False,
             evidence_path: Path = DEFAULT_EVIDENCE, now: datetime | None = None,
             sender: Callable | None = None) -> dict[str, Any]:
    """One evaluation: a deadline, a band, and at most one message per band."""
    current = _utc(now)
    if not cfg.get("clock_alerts_enabled", True):
        return {"action": "skip", "reason": f"{ENABLE_KEY}=0 disables these alerts"}
    if not cfg.get("configured"):
        return {"action": "not_configured", "missing": cfg.get("missing")}
    info = deadline(evidence_path, now=current)
    state = load_state(state_path)
    if not info.get("ok"):
        # Unreadable or already-unusable evidence is the loudest case there is.
        # The key is the FILE, never the message: the refusal text carries the
        # evidence's age, so keying on it would re-alert every single day. One
        # alert per evidence file, and a re-recorded file speaks again.
        identity = ""
        if info.get("observed_to"):
            identity = info["observed_to"].strftime("%Y-%m-%dT%H:%M:%SZ")
        key = f"broken|{identity or info.get('evidence_path') or 'unknown'}"
        payload = {"action": "send", "band": "broken", "reason": info.get("reason"),
                   "message": (f"<b>XM clock evidence is not usable</b>\n\n"
                               f"{info.get('reason')}\n\n"
                               "With BTC_CLOCK_SOURCE=xm the BTC pages are dark. "
                               "Re-record the evidence, or unset the switch."),
                   "key": key}
        if dry_run:
            return {**payload, "dry_run": True}
        if state.get("last_key") == key:
            return {"action": "skip", "reason": "already alerted for this failure",
                    "key": key}
        result = (sender or (lambda text: telegram_notify.send_message(cfg, text)))(payload["message"])
        if result.get("ok"):
            save_state(state_path, {"last_key": key, "last_sent_at":
                                    current.strftime("%Y-%m-%dT%H:%M:%SZ")})
        return {**payload, "sent": bool(result.get("ok")),
                "description": result.get("description")}

    days_left = (info["expires_at"] - current).total_seconds() / 86400
    band = band_for(days_left)
    summary = {"deadline": info["expires_at"].strftime("%Y-%m-%dT%H:%M:%SZ"),
               "days_left": round(days_left, 2), "band": band,
               "stated_rule": info["stated_rule"],
               "last_observation": (info["observed_to"].strftime("%Y-%m-%dT%H:%M:%SZ")
                                    if info.get("observed_to") else None)}
    if band is None:
        return {"action": "skip", "reason": f"{days_left:.1f} days left is outside "
                                            "every warning band", **summary}
    key = f"{summary['deadline']}|{band}"
    if state.get("last_key") == key:
        return {"action": "skip", "reason": "already alerted for this band", "key": key,
                **summary}
    message = _message(info, band, days_left)
    if dry_run:
        return {"action": "send", "key": key, "message": message, "dry_run": True, **summary}
    result = (sender or (lambda text: telegram_notify.send_message(cfg, text)))(message)
    if result.get("ok"):
        save_state(state_path, {"last_key": key,
                                "last_sent_at": current.strftime("%Y-%m-%dT%H:%M:%SZ")})
    return {"action": "send", "key": key, "sent": bool(result.get("ok")),
            "description": result.get("description"), **summary}


def status(*, cfg: dict, evidence_path: Path = DEFAULT_EVIDENCE,
           state_path: Path, now: datetime | None = None) -> dict[str, Any]:
    """Masked config + the predicted deadline; no HTTP and no state writes."""
    current = _utc(now)
    info = deadline(evidence_path, now=current)
    out: dict[str, Any] = {
        "configured": bool(cfg.get("configured")),
        "alerts_enabled": bool(cfg.get("clock_alerts_enabled", True)),
        "bot": cfg.get("token_masked"), "chat": cfg.get("chat_masked"),
        "evidence": str(evidence_path),
        "last_alert": load_state(state_path).get("last_sent_at"),
    }
    if info.get("ok"):
        days_left = (info["expires_at"] - current).total_seconds() / 86400
        out.update(expires_at=info["expires_at"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                   days_left=round(days_left, 2), band=band_for(days_left),
                   stated_rule=info["stated_rule"],
                   last_observation=info["observed_to"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                   reason_after=info["reason_after"])
    else:
        out.update(usable=False, reason=info.get("reason"))
    return out


def main(argv=None, *, sender: Callable | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=str(ROOT), help="repo root (default: this checkout)")
    parser.add_argument("--env-file", default=None, help="dotenv path; defaults to repo .env")
    parser.add_argument("--state-file", default=None, help="override the ignored dedup state path")
    parser.add_argument("--evidence", default=None, help="evidence JSON to watch")
    parser.add_argument("--status", action="store_true", help="masked config + deadline; no HTTP")
    parser.add_argument("--dry-run", action="store_true", help="show the alert; no HTTP or state")
    parser.add_argument("--test", action="store_true", help="send one test message")
    parser.add_argument("--quiet", action="store_true", help="suppress no-op output (for autosync)")
    args = parser.parse_args(argv)

    root = Path(args.repo).resolve()
    evidence_path = Path(args.evidence) if args.evidence else root / "docs" / DEFAULT_EVIDENCE.name
    state_path = Path(args.state_file) if args.state_file else root / STATE_REL
    cfg = load_config(env_file=args.env_file or root / ".env")

    if args.status:
        print(json.dumps(status(cfg=cfg, evidence_path=evidence_path,
                                state_path=state_path), indent=2, sort_keys=True, default=str))
        return 0
    if args.test:
        if not cfg.get("configured"):
            print(json.dumps({"action": "test", "ok": False,
                              "missing": cfg.get("missing") or []}, sort_keys=True))
            return 2
        result = (sender or (lambda text: telegram_notify.send_message(cfg, text)))(_test_message())
        print(json.dumps({"action": "test", "ok": bool(result.get("ok")),
                          "description": result.get("description")}, sort_keys=True))
        return 0 if result.get("ok") else 1

    lock_path = root / LOCK_REL if args.state_file is None else Path(str(state_path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if not args.quiet:
                print("another run holds the lock")
            return 0
        result = run_once(cfg=cfg, state_path=state_path, dry_run=args.dry_run,
                          evidence_path=evidence_path, sender=sender)
    if args.quiet and result.get("action") == "skip":
        return 0
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0 if result.get("action") != "send" or result.get("dry_run") or result.get("sent") else 1


if __name__ == "__main__":
    raise SystemExit(main())
