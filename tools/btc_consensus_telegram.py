#!/usr/bin/env python3
"""One-shot Telegram notifier for the A+ Bitcoin Consensus Trade Setup card.

Started every five minutes (at `:45` on the 5m grid) by
`services/scalper-btc-telegram.timer`, or by hand:

    python3 tools/btc_consensus_telegram.py             # evaluate → notify (dedup via a state file)
    python3 tools/btc_consensus_telegram.py --dry-run   # print the card that WOULD be sent; no HTTP
    python3 tools/btc_consensus_telegram.py --test      # getMe + a test card to the configured chat
    python3 tools/btc_consensus_telegram.py --status    # config + state as JSON; no feed read, no HTTP

The Bitcoin twin of `tools/gold_consensus_telegram.py`. Each run builds the
exact payload `/btc/consensus` builds — `dashboard.btc_consensus_context()`:
the same `btc_view.build(include_bars=True)` path (local `data/btc_view/`
fixtures or the public BTC-USD feeds, shared 60 s candle cache) and the same
`btc_consensus.build()` — so a Telegram card can never disagree with the page.
`telegram_notify.decide()` then applies the transition rules with the Bitcoin
profile (READY → full Entry / SL / TP1–TP3 / validity card; STALKING →
heads-up; back to wait → stand-down; one card per setup, re-armed only after
the card's 90-minute validity passed) and `telegram_notify.send_message()`
performs the only network write. Deduplication lives in
`logs/telegram_btc_setup_state.json` (gitignored; atomic write; flock against
a concurrent manual run) — its own file, so the Gold and Bitcoin cards never
read or suppress each other.

Same bot token and chat as Gold (`TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` in
`.env`); `TELEGRAM_BTC_ENABLED=0` keeps this sender silent without touching
the Gold one. The card toggles (`TELEGRAM_NOTIFY_READY` / `_STALKING` /
`_STAND_DOWN`, `TELEGRAM_SETUP_REPEAT`) are shared.

Exit codes: 0 = nothing to do or card delivered; 1 = a card was attempted and
failed (or the run errored) — visible in `systemctl status`; 2 = `--test`
without a usable configuration. The journal stays quiet on uneventful runs
(`--verbose` prints every evaluation).

Read-only and viewer-only, like the page: no order, no account/position read,
no MT5 lifecycle call, no strategy gate and no `TRADING_MODE` input. It never
reads Gold candles and never falls back to another symbol: the payload is
BTC-USD on the `btc_view` path or nothing is sent.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import telegram_notify  # noqa: E402  — stdlib-only, repo root

PROFILE = telegram_notify.BTC_PROFILE
STATE_PATH = telegram_notify.state_path_for(PROFILE)
LOCK_PATH = telegram_notify.lock_path_for(PROFILE)
ENV_FILE = telegram_notify.ENV_FILE


def build_context():
    """The `/btc/consensus` context — the same payload the page renders."""
    import dashboard  # noqa: PLC0415 — deferred: --status/--test never need the web stack

    return dashboard.btc_consensus_context()


def _emit(verbose: bool, payload: dict) -> None:
    quiet = payload.get("action") in {"skip", "not_configured"} and not payload.get("error")
    if quiet and not verbose:
        return
    print(json.dumps(payload, sort_keys=True, default=str), flush=True)


def _lock(path: Path):
    """Non-blocking flock so a manual run and the timer never double-send."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def run_once(*, cfg: dict, context: dict | None, state_path: Path = STATE_PATH,
             dry_run: bool = False, opener=None, now: datetime | None = None,
             repeat: bool | None = None, log=None) -> dict:
    """One evaluation. `context` is the dashboard context (`None` = nothing read)."""
    log = log or print
    current = now or datetime.now(timezone.utc)
    if not cfg.get("configured"):
        payload = {"action": "not_configured",
                   "missing": cfg.get("missing"),
                   "hint": "set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env, then run --test"}
        return payload
    if not cfg.get("enabled", True):
        return {"action": "skip",
                "reason": "Bitcoin Telegram alerts are disabled (TELEGRAM_BTC_ENABLED=0)"}
    if repeat is not None:
        cfg = {**cfg, "repeat": bool(repeat)}
    if context is None:
        return {"action": "skip", "reason": "no Bitcoin consensus context was built; nothing read"}
    consensus = context.get("consensus") or {}
    setup = consensus.get("trade_setup") or {}
    state = telegram_notify.load_state(state_path)
    decision = telegram_notify.decide(setup, state, cfg, now=current, profile=PROFILE)
    state["last_check"] = {
        "at": current.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status_code": setup.get("status_code"), "side": setup.get("side"),
        "anchor": (setup.get("validity") or {}).get("anchor_closed_at"),
        "action": decision["action"], "kind": decision.get("kind"), "reason": decision.get("reason"),
        "dry_run": bool(dry_run),
    }
    if dry_run:
        # Report only: no HTTP and no state file written (a dry run from a
        # checkout must not create anything under logs/).
        return {"action": decision["action"], "kind": decision.get("kind"),
                "reason": decision.get("reason"), "key": decision.get("key"),
                "message": decision.get("message"), "dry_run": True,
                "status_code": setup.get("status_code"), "side": setup.get("side")}
    if decision["action"] != "send":
        state["counts"]["skipped"] += 1
        state["updated_at"] = state["last_check"]["at"]
        telegram_notify.save_state(state, state_path)
        return {"action": "skip", "reason": decision["reason"],
                "status_code": setup.get("status_code"), "side": setup.get("side")}
    payload = {"action": "send", "kind": decision["kind"], "key": decision["key"],
               "side": (decision.get("record") or {}).get("side"),
               "status_code": setup.get("status_code")}
    result = telegram_notify.send_message(cfg, decision["message"], opener=opener)
    payload.update(ok=bool(result.get("ok")), status_code=result.get("status_code"),
                   description=result.get("description"), message_id=result.get("message_id"),
                   parse_mode=result.get("parse_mode"))
    if result.get("ok"):
        state["last"] = decision["record"]
        state["counts"]["sent"] += 1
        state["last_error"] = None
    else:
        state["counts"]["failed"] += 1
        state["last_error"] = {"kind": decision["kind"], "key": decision["key"],
                               "at": state["last_check"]["at"],
                               "status_code": result.get("status_code"),
                               "description": result.get("description")}
    state["updated_at"] = state["last_check"]["at"]
    if not telegram_notify.save_state(state, state_path):
        payload["warning"] = f"could not write state file {state_path}"
    return payload


def do_test(cfg: dict, *, opener=None, api_base: str | None = None) -> tuple[int, dict]:
    if not cfg.get("configured"):
        return 2, {"action": "test", "ok": False, "missing": cfg.get("missing"),
                   "description": "Telegram is not configured: set TELEGRAM_BOT_TOKEN and "
                                  "TELEGRAM_CHAT_ID in .env (quotes are fine)"}
    result = telegram_notify.send_test(cfg, opener=opener, api_base=api_base, profile=PROFILE)
    result["action"] = "test"
    result.setdefault("bot", cfg.get("token_masked"))
    result.setdefault("chat", cfg.get("chat_masked"))
    return (0 if result.get("ok") else 1), result


def do_status(cfg: dict, state_path: Path = STATE_PATH) -> tuple[int, dict]:
    snapshot = telegram_notify.status_snapshot(state_path, cfg, profile=PROFILE)
    snapshot["action"] = "status"
    snapshot["env_file"] = str(ENV_FILE)
    snapshot["timer_unit"] = PROFILE["timer_unit"]
    return 0, snapshot


def main(argv=None, *, opener=None) -> int:
    """`opener` is a test seam (a `urllib`-shaped client); production uses urllib."""
    parser = argparse.ArgumentParser(
        description="Telegram notifier for the A+ Bitcoin Consensus Trade Setup (read-only).")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the card that would be sent; no HTTP, state file untouched")
    parser.add_argument("--test", action="store_true",
                        help="verify the bot (getMe) and post a test card to the chat")
    parser.add_argument("--status", action="store_true",
                        help="print the configuration (masked) and the notifier state as JSON")
    parser.add_argument("--verbose", action="store_true",
                        help="print a JSON line for every evaluation, not only events")
    parser.add_argument("--repeat", dest="repeat", action="store_true", default=None,
                        help="override: re-send the READY card on every new 15m anchor")
    parser.add_argument("--no-repeat", dest="repeat", action="store_false",
                        help="override: never re-send a READY card while its validity lasts")
    parser.add_argument("--env-file", default=None,
                        help="dotenv file to read instead of the repo's .env")
    parser.add_argument("--state-file", default=None,
                        help="state file to use instead of logs/telegram_btc_setup_state.json")
    args = parser.parse_args(argv)

    cfg = telegram_notify.load_telegram_config(env_file=args.env_file, profile=PROFILE)
    state_path = Path(args.state_file) if args.state_file else STATE_PATH
    verbose = bool(args.verbose)

    if args.status:
        code, payload = do_status(cfg, state_path)
        print(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return code
    if args.test:
        code, payload = do_test(cfg, opener=opener)
        print(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return code

    lock = _lock(LOCK_PATH if not args.state_file else Path(str(state_path) + ".lock"))
    if lock is None:
        _emit(verbose, {"action": "skip", "reason": "another notifier run holds the lock"})
        return 0
    try:
        try:
            context = build_context()
        except Exception as exc:                        # never mask a dead feed as "nothing"
            payload = {"action": "error", "error": f"{type(exc).__name__}: {exc}"}
            hint = telegram_notify.by_hand_hint(exc)
            if hint:
                payload["hint"] = hint
            _emit(verbose, payload)
            return 1
        payload = run_once(cfg=cfg, context=context, state_path=state_path,
                           dry_run=args.dry_run, opener=opener, now=None, repeat=args.repeat)
        if args.dry_run:
            print(payload.get("message") or json.dumps(payload, sort_keys=True, default=str))
        else:
            _emit(verbose, payload)
        if payload.get("error"):
            return 1
        if not args.dry_run and payload.get("action") == "send" and not payload.get("ok"):
            return 1
        return 0
    finally:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
