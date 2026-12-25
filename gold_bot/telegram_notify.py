"""Telegram range alerts for the GOLD dashboard (read-only notifications).

When ``GOLD_TELEGRAM_ALERTS=1`` (with ``TELEGRAM_BOT_TOKEN`` and
``TELEGRAM_CHAT_ID`` set in ``.env``), the web dashboard's background reader
hands each fresh snapshot to :class:`TelegramRangeWatcher`, which sends one
Telegram message whenever the confirmed BUY/SELL ranges change: the locked
Asian-range box with its buy/sell reference levels (trigger, SL ref, BE,
TP1-TP3, D1 alignment), any London break / runner state, and any active H1
plan (E1/E2/E3, invalidation, TP ladder, HOLD %). Messages are deduplicated
by a fingerprint of those range fields only, so the 2-5 s dashboard polls
never spam the chat.

Standalone use (from the repo root, reading ``./.env``)::

    python3 -m gold_bot.telegram_notify --test      # connection test message
    python3 -m gold_bot.telegram_notify --current   # send the ranges as they are now
    python3 -m gold_bot.telegram_notify --watch     # monitor + send on change
    python3 -m gold_bot.telegram_notify --test --dry-run   # print only, send nothing

Read-only by construction: this module talks only to the Telegram Bot API
(``sendMessage``), imports no MT5 package and no order function, and cannot
place, modify or close an order. The bot token is a secret: it is used only
to build the request URL and is stripped from every error message.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .config import ConfigError, Settings, load_settings

MYT = timezone(timedelta(hours=8))
DISCLAIMER = "Read-only guide. No orders are placed. Not financial advice."

_TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
_MAX_MESSAGE_CHARS = 4096

# IANA names that map to a fixed UTC+8 offset when the host has no tzdata
# (for example a bare Windows Python under Wine).
_FIXED_PLUS8 = {"Asia/Kuala_Lumpur", "Asia/Singapore"}


class TelegramNotConfigured(RuntimeError):
    """Raised when a send is attempted without token/chat id. Value-free."""


class TelegramSendError(RuntimeError):
    """Raised when Telegram rejects a send. Never carries the bot token."""


def telegram_timezone(name: str) -> Any:
    """Resolve an IANA timezone name, falling back to fixed offsets.

    ``Asia/Kuala_Lumpur`` (MYT, UTC+8, no DST) and ``UTC`` always resolve,
    even on a host without the tz database.
    """
    cleaned = (name or "").strip().rstrip(",") or "Asia/Kuala_Lumpur"
    if cleaned == "UTC":
        return timezone.utc
    if cleaned in _FIXED_PLUS8:
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(cleaned)
        except Exception:  # noqa: BLE001 — no tzdata on this host; fixed +8 is exact for MYT
            return MYT
    from zoneinfo import ZoneInfo

    return ZoneInfo(cleaned)


def tz_label(name: str) -> str:
    """Short human label for a timezone name (``Asia/Kuala_Lumpur`` -> ``MYT``)."""
    cleaned = (name or "").strip().rstrip(",")
    if cleaned in _FIXED_PLUS8:
        return "MYT"
    if cleaned == "UTC":
        return "UTC"
    return cleaned


class TelegramNotifier:
    """Minimal Telegram Bot API sender (standard library only).

    ``opener`` is injectable for tests: a callable ``(request, timeout)``
    returning a response context manager, like ``urllib.request.urlopen``.
    """

    def __init__(self, cfg: Settings, *, opener: Callable[..., Any] | None = None,
                 timeout: float = 10.0) -> None:
        self._token = (cfg.telegram_bot_token or "").strip()
        self._chat_id = (cfg.telegram_chat_id or "").strip()
        self._opener = opener or urllib.request.urlopen
        self._timeout = float(timeout)

    @property
    def configured(self) -> bool:
        return bool(self._token and self._chat_id)

    def send_html(self, text: str, *, disable_notification: bool = False) -> dict[str, Any]:
        """Send one HTML message. Returns the Telegram ``result`` object.

        Raises :class:`TelegramNotConfigured` when unconfigured and
        :class:`TelegramSendError` (token-free) on any transport/API error.
        """
        if not self.configured:
            raise TelegramNotConfigured(
                "Telegram is not configured: set TELEGRAM_BOT_TOKEN and "
                "TELEGRAM_CHAT_ID in .env")
        body = text[:_MAX_MESSAGE_CHARS]
        payload = {
            "chat_id": self._chat_id,
            "text": body,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": bool(disable_notification),
        }
        request = urllib.request.Request(
            _TELEGRAM_API.format(token=self._token),
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            # Never echo the request URL: it contains the bot token.
            raise TelegramSendError(
                f"Telegram send failed (HTTP {exc.code})") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TelegramSendError(
                f"Telegram send failed ({type(exc).__name__})") from None
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise TelegramSendError("Telegram returned an unreadable response") from None
        if not decoded.get("ok"):
            description = str(decoded.get("description") or "unknown error")
            raise TelegramSendError(f"Telegram rejected the message: {description}")
        result = decoded.get("result")
        return result if isinstance(result, dict) else {}


# ---------------------------------------------------------------------------
# message formatting (pure functions over the /api/state payload)
# ---------------------------------------------------------------------------
def _esc(value: Any) -> str:
    return (str(value).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def _px(value: Any) -> str:
    number = _num(value)
    return "—" if number is None else f"{number:,.2f}"


def _when(state: dict[str, Any], now: datetime | None) -> datetime:
    if now is not None:
        return now.astimezone(timezone.utc)
    generated = state.get("generated") or {}
    epoch = _num(generated.get("epoch"))
    if epoch is not None:
        return datetime.fromtimestamp(epoch, tz=timezone.utc)
    return datetime.now(timezone.utc)


def _stamp(when_utc: datetime, tz_name: str) -> str:
    local = when_utc.astimezone(telegram_timezone(tz_name))
    return local.strftime("%a %d %b %H:%M:%S") + f" {tz_label(tz_name)}"


def format_test_message(cfg: Settings, now: datetime | None = None) -> str:
    """The connection-test message text (HTML)."""
    moment = now or datetime.now(timezone.utc)
    return "\n".join([
        "✅ <b>GOLD guide — Telegram connected</b>",
        f"Time: {_esc(_stamp(moment, cfg.telegram_timezone))}",
        "Range alerts are <b>read-only notifications</b>: confirmed BUY/SELL "
        "range references will be sent here when they lock or change.",
        _esc(DISCLAIMER),
    ])


def _ref_lines(title: str, ref: dict[str, Any] | None) -> list[str]:
    if not ref:
        return [f"{title}: —"]
    aligned = ref.get("aligns_with_d1")
    align_text = (" · D1 ALIGNED" if aligned else " · COUNTER D1" if aligned is False else "")
    return [
        f"<b>{title}</b>{align_text}",
        f"  Trigger {_px(ref.get('entry_trigger'))} · SL ref {_px(ref.get('sl_ref'))}"
        f" · BE (entry) {_px(ref.get('be_level'))}",
        f"  TP1 {_px(ref.get('tp1'))} · TP2 {_px(ref.get('tp2'))} · TP3 {_px(ref.get('tp3'))}",
    ]


def format_ranges_message(state: dict[str, Any], cfg: Settings,
                          now: datetime | None = None) -> str:
    """One Telegram message confirming the current BUY/SELL ranges (HTML).

    Pure formatting of the ``/api/state`` blocks: Asian-range buy/sell
    references, London break/runner state, macro bias + H1 signal, and the
    active H1 plan when there is one. Sends both sides so the message reads
    as a confirmation of the range plan, never as an instruction to trade.
    """
    tz_name = cfg.telegram_timezone or "Asia/Kuala_Lumpur"
    moment = _when(state, now)
    symbol = str(state.get("symbol") or cfg.symbol or "GOLD")
    london = state.get("london_range") or {}
    macro = state.get("macro") or {}
    plan = state.get("plan") or {}
    price = state.get("price") or {}
    spread = state.get("spread") or {}
    window = state.get("window") or {}
    session = state.get("session") or {}

    status = str(london.get("status") or "—")
    if status == "BREAK_UP":
        headline = "🟢 GOLD — London BREAK UP: BUY range confirmed"
    elif status == "BREAK_DOWN":
        headline = "🔴 GOLD — London BREAK DOWN: SELL range confirmed"
    elif status in ("LOCKED_WAITING",):
        headline = "🔒 GOLD — Asian range locked: BUY/SELL ranges confirmed"
    elif plan.get("active"):
        headline = "📋 GOLD — BUY/SELL ranges"
    else:
        headline = "📋 GOLD — BUY/SELL ranges"

    lines = [
        f"<b>{_esc(headline)}</b>",
        f"Time: {_esc(_stamp(moment, tz_name))} · Symbol: {_esc(symbol)}",
        f"Live {_px(price.get('mid'))} · spread {_esc(spread.get('text') or '—')}"
        f" · session {_esc(session.get('name') or '—')}",
        f"D1 bias: <b>{_esc(macro.get('bias') or '—')}</b> · "
        f"H1 signal: <b>{_esc(macro.get('signal') or '—')}</b> · "
        f"window: {_esc(window.get('title') or '—')}",
        "",
        f"<b>Asian range</b> {_esc(london.get('window_utc') or '—')} UTC / "
        f"{_esc(london.get('window_myt') or '—')} · status <b>{_esc(status)}</b>",
        f"  High {_px(london.get('range_high'))} · Low {_px(london.get('range_low'))}"
        f" · Size {_px(london.get('range_size'))}",
    ]
    lines.extend(_ref_lines("BUY ref", london.get("buy_ref")))
    lines.extend(_ref_lines("SELL ref", london.get("sell_ref")))

    runner = str(london.get("runner_state") or "NONE")
    if runner != "NONE":
        lines.append(f"Runner: <b>{_esc(runner)}</b>")
    note = str(london.get("note") or "").strip()
    if note:
        lines.append(f"  {_esc(note)}")

    lines.append("")
    if plan.get("active"):
        stop = plan.get("stop") or {}
        stop_price = stop.get("price") if isinstance(stop, dict) else None
        tps = plan.get("tps") or []
        tp_text = " · ".join(
            f"{_esc(tp.get('label'))} {_px(tp.get('price'))}"
            f"{' ✓' if tp.get('hit') else ''}"
            for tp in tps if isinstance(tp, dict)) or "—"
        lines.append(
            f"<b>Active H1 plan ({_esc(plan.get('side') or '—')})</b> · "
            f"HOLD {_esc(plan.get('hold_pct'))}% · TP stage {_esc(plan.get('tp_stage'))}")
        lines.append(f"  Entry (E1) {_px(plan.get('entry'))} · SL {_px(stop_price)}")
        lines.append(f"  {tp_text}  (manual trims per the guide; read-only here)")
    else:
        lines.append(f"<b>H1 plan:</b> {_esc(plan.get('empty_text') or 'no active plan')}")
    action = state.get("action") or {}
    if action.get("text"):
        lines.append(f"Action: {_esc(action['text'])}")
    lines.append(_esc(DISCLAIMER))
    return "\n".join(lines)


def ranges_fingerprint(state: dict[str, Any]) -> str:
    """Stable identity of the *ranges* in a state payload (poll-proof).

    Covers the Asian box + buy/sell refs, break/runner state, bias/signal
    and the active plan's entry/stop/TP prices and hit state. Deliberately
    excludes the live mid, spread and clock, so 2-5 s polls of unchanged
    ranges fingerprint identically.
    """
    london = state.get("london_range") or {}
    macro = state.get("macro") or {}
    plan = state.get("plan") or {}
    stop = plan.get("stop") or {}
    selected = {
        "date": london.get("date_utc"),
        "london_status": london.get("status"),
        "range_high": london.get("range_high"),
        "range_low": london.get("range_low"),
        "range_size": london.get("range_size"),
        "buy_ref": london.get("buy_ref"),
        "sell_ref": london.get("sell_ref"),
        "runner_state": london.get("runner_state"),
        "bias": macro.get("bias"),
        "signal": macro.get("signal"),
        "plan_active": bool(plan.get("active")),
        "plan_side": plan.get("side"),
        "plan_entry": plan.get("entry"),
        "plan_stop": stop.get("price") if isinstance(stop, dict) else None,
        "plan_tps": [[tp.get("label"), tp.get("price"), bool(tp.get("hit"))]
                     for tp in (plan.get("tps") or []) if isinstance(tp, dict)],
        "plan_hold_pct": plan.get("hold_pct"),
        "plan_tp_stage": plan.get("tp_stage"),
    }
    return json.dumps(selected, sort_keys=True, default=str)


def _ranges_are_meaningful(state: dict[str, Any]) -> bool:
    """True when there are confirmed ranges worth a Telegram message.

    A merely *forming* Asian box (high/low still moving) never sends; the
    lock, a break, a runner state or an active H1 plan does.
    """
    london = state.get("london_range") or {}
    if str(london.get("status") or "") in ("LOCKED_WAITING", "BREAK_UP", "BREAK_DOWN"):
        return True
    if str(london.get("runner_state") or "NONE") != "NONE":
        return True
    return bool((state.get("plan") or {}).get("active"))


class TelegramRangeWatcher:
    """Watch dashboard states and notify Telegram when the ranges change.

    Constructed from settings; ``notifier`` is injectable for tests and
    only needs ``configured`` and ``send_html(text)``. ``observe_state``
    returns True exactly when a message was sent.
    """

    def __init__(self, cfg: Settings, notifier: Any | None = None) -> None:
        self._cfg = cfg
        self._notifier = notifier or TelegramNotifier(cfg)
        self._fingerprint: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._cfg.telegram_alerts_enabled and self._notifier.configured)

    def send_test(self, now: datetime | None = None) -> dict[str, Any]:
        """Send the connection-test message (explicit action; flag-independent)."""
        return self._notifier.send_html(format_test_message(self._cfg, now))

    def send_current(self, state: dict[str, Any],
                     now: datetime | None = None) -> dict[str, Any]:
        """Send the ranges exactly as they are now (explicit action)."""
        result = self._notifier.send_html(
            format_ranges_message(state, self._cfg, now))
        self._fingerprint = ranges_fingerprint(state)
        return result

    def observe_state(self, state: dict[str, Any]) -> bool:
        """Send a ranges message iff the confirmed ranges just changed."""
        if not self.enabled:
            return False
        feed = state.get("feed") or {}
        if state.get("ok") is False or feed.get("state") in ("stale", "down"):
            # No live feed: never notify on stale ranges, and forget the
            # last fingerprint so recovery re-confirms the ranges once.
            # (``ok`` alone is not enough: a snapshot whose last tick is
            # hours old — a holiday/weekend feed — still has ``ok`` true
            # while its feed state reads ``stale``.)
            self._fingerprint = None
            return False
        fingerprint = ranges_fingerprint(state)
        if fingerprint == self._fingerprint or not _ranges_are_meaningful(state):
            return False
        try:
            self._notifier.send_html(format_ranges_message(state, self._cfg))
        except TelegramSendError as exc:
            # Token-free by construction; keep the old fingerprint so the
            # next poll retries instead of silently dropping the alert.
            print(f"GOLD guide: Telegram range alert failed: {exc}", file=sys.stderr)
            return False
        self._fingerprint = fingerprint
        return True

    def observe_snapshot(self, snapshot: Any, cfg: Settings | None = None,
                         news: Any | None = None) -> bool:
        """Build the dashboard state for one snapshot and observe it."""
        from .news_windows import load_from_settings
        from .web_state import build_state

        settings = cfg or self._cfg
        schedule = news if news is not None else load_from_settings(settings)
        state = build_state(snapshot, settings, schedule)
        return self.observe_state(state)


# ---------------------------------------------------------------------------
# standalone CLI
# ---------------------------------------------------------------------------
def _load(env_path: Path | None) -> Settings:
    return load_settings(dotenv_path=env_path)


def main(argv: list[str] | None = None) -> int:
    """CLI: --test | --current | --watch, with --dry-run to print only."""
    parser = argparse.ArgumentParser(
        prog="python3 -m gold_bot.telegram_notify",
        description="Send GOLD dashboard BUY/SELL ranges to Telegram (read-only).")
    parser.add_argument("--test", action="store_true",
                        help="send a connection-test message")
    parser.add_argument("--current", action="store_true",
                        help="send the ranges from one live MT5 read")
    parser.add_argument("--watch", action="store_true",
                        help="monitor the dashboard and send when ranges change")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the message instead of sending it")
    parser.add_argument("--env", type=Path, default=None,
                        help="path to a .env file (default ./.env)")
    parser.add_argument("--max-cycles", type=int, default=0,
                        help="stop after N watch cycles (0 = forever; for smoke tests)")
    args = parser.parse_args(argv)
    if not (args.test or args.current or args.watch):
        parser.error("choose one of --test, --current or --watch")

    try:
        cfg = _load(args.env)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    watcher = TelegramRangeWatcher(cfg)
    dry = bool(args.dry_run)

    if args.test:
        message = format_test_message(cfg)
        if dry:
            print(message)
            return 0
        try:
            watcher.send_test()
        except (TelegramNotConfigured, TelegramSendError) as exc:
            print(f"Telegram test not sent: {exc}", file=sys.stderr)
            return 2
        print("Telegram test message sent ✓ (read-only notification, no order placed)")
        return 0

    if args.current:
        from .dashboard import Monitor
        from .news_windows import load_from_settings
        from .web_state import build_state

        monitor = Monitor(cfg)
        try:
            snapshot = monitor.poll_once()
            state = build_state(snapshot, cfg, load_from_settings(cfg))
        finally:
            monitor.close()
        message = format_ranges_message(state, cfg)
        if dry:
            print(message)
            return 0
        try:
            watcher.send_current(state)
        except (TelegramNotConfigured, TelegramSendError) as exc:
            print(f"Ranges message not sent: {exc}", file=sys.stderr)
            return 2
        print("Current BUY/SELL ranges sent to Telegram ✓ (read-only, no order placed)")
        return 0

    # --watch: standalone monitor loop (the web server does the same thing
    # in its reader thread when GOLD_TELEGRAM_ALERTS=1).
    if not dry and not watcher.enabled:
        print("Telegram watch is not configured: set TELEGRAM_BOT_TOKEN, "
              "TELEGRAM_CHAT_ID and GOLD_TELEGRAM_ALERTS=1 in .env",
              file=sys.stderr)
        return 2
    from .dashboard import Monitor

    monitor = Monitor(cfg)
    cycles = 0
    try:
        while True:
            snapshot = monitor.poll_once()
            if dry:
                from .news_windows import load_from_settings
                from .web_state import build_state

                state = build_state(snapshot, cfg, load_from_settings(cfg))
                print(format_ranges_message(state, cfg))
            else:
                watcher.observe_snapshot(snapshot, cfg)
            cycles += 1
            if args.max_cycles and cycles >= args.max_cycles:
                return 0
            import time

            time.sleep(max(2.0, min(5.0, float(cfg.poll_seconds))))
    except KeyboardInterrupt:
        return 0
    finally:
        monitor.close()


if __name__ == "__main__":
    raise SystemExit(main())
