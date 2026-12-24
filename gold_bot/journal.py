"""Hypothetical signal journal: learn from the engine's own calls.

Every live BUY/SELL signal — consensus READY (7-vote majority + timing),
prior-value zone TRIGGER, and buy/sell zone-call NOW (rejection-confirmed
zone with live price still in the entry range, source ``ZONE_CALL``) — is
recorded as one journal entry with its entry,
stop and targets, then closed on a later closed bar as TP1 hit, stop hit,
timeout (12 bars, matching consensus_eval), invalidated, or unknown (feed
gap). Entries and outcomes are appended to ``data/journal.jsonl`` and, when
Telegram is configured and journaling is opted in, sent to Telegram as
``📓 JOURNAL #n`` messages (entry + outcome only; WAIT/STALK stay silent).

This journals *hypothetical* signals, not your actual fills: the dashboard
never places orders and cannot verify account risk. Use the journal to learn
whether the engine's calls work — win rate, expectancy in R, by side, by
source, by vote strength — with ``python -m gold_bot.journal_report``. A
review only justifies paper forward-testing and, after a fresh broker-export
screen, tuning the live rules; it never proves a trading edge.

Enable with ``GOLD_JOURNAL=1`` in the service environment (a ``.env`` value
is honoured too). Journal Telegram messages need the same Telegram
credentials as the alert bot; they do not require ``GOLD_LIVE_ALERTS=1``.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

from .notify import Telegram, load_env

ROOT = Path(__file__).resolve().parent.parent
JOURNAL_FILE = ROOT / "data" / "journal.jsonl"
MAX_HOLD_BARS = 12  # matches consensus_eval time exit
ZONE_SOURCES = ("ZONE_CALL", "ZONE_TRIGGER")


def journal_enabled_from_env() -> bool:
    load_env()
    return os.environ.get("GOLD_JOURNAL", "0") == "1"


def old_booking(opened: dict) -> bool:
    """A zone record from before the PR #237 fix, booked at the zone's middle.

    That price is usually gone when the call fires, so its R is too kind (by
    about 0.28 R: docs/research-notes.md). Reports leave these out.
    """
    return opened.get("source") in ZONE_SOURCES and opened.get("plan_entry") is None


def _money(x: float) -> str:
    return f"${x:,.2f}"


def _r(x: float | None) -> str:
    return "—" if x is None else f"{x:+.2f}R"


def format_open(entry: dict, tg_stamp: str) -> str:
    side = "🟢 BUY" if entry["side"] == "long" else "🔴 SELL"
    lines = [
        f"<b>📓 JOURNAL #{entry['journal_id']} OPEN · {side} · {escape(str(entry['source']))} · XAU/USD</b>",
        f"Entry {_money(entry['entry'])} · SL {_money(entry['stop'])} · "
        f"TP1 {_money(entry['tp1'])} / TP2 {_money(entry['tp2']) if entry.get('tp2') else '—'} / "
        f"TP3 {_money(entry['tp3']) if entry.get('tp3') else '—'} · risk {_money(entry['risk'])}/oz",
    ]
    meta = []
    if entry.get("kind"):
        meta.append(escape(str(entry["kind"])))
    if entry.get("strength"):
        meta.append(f"{entry['votes_for']}/{entry['total_votes']} {escape(str(entry['strength']))}")
    if entry.get("confluence"):
        meta.append(escape(str(entry["confluence"])))
    if meta:
        lines.append(" · ".join(meta))
    if entry.get("plan_entry") is not None:
        lines.append(f"Entry is the live {'ask' if entry['side'] == 'long' else 'bid'}; "
                     f"the zone plan's reference was {_money(entry['plan_entry'])}.")
    lines.append(f"Signal close {_money(entry['price'])} · hypothetical — no order placed. Outcome tracked on closed bars.")
    lines.append(f"<i>{escape(tg_stamp)}</i>")
    return "\n".join(lines)


def format_close(close: dict, entry: dict, tg_stamp: str) -> str:
    outcome = close.get("outcome") or "unknown"
    head = {
        "tp1": "🎯 TP1 HIT", "stop": "🛑 STOP HIT", "timeout": "⏱ TIMEOUT",
        "invalid": "❌ INVALID", "unknown_gap": "⚪ UNKNOWN (feed gap)",
    }.get(outcome, "⚪ CLOSED")
    lines = [
        f"<b>📓 JOURNAL #{close['journal_id']} CLOSED · {head} · {_r(close.get('r'))} · XAU/USD</b>",
        f"Entry {_money(entry['entry'])} → exit {_money(close['exit'])} · held {close.get('bars_held', '—')} bars · "
        f"MFE {_r(close.get('mfe_r'))} · MAE {_r(close.get('mae_r'))}",
    ]
    if close.get("reason"):
        lines.append(f"Reason: {escape(str(close['reason']))}")
    lines.append(f"<i>{escape(tg_stamp)}</i>")
    return "\n".join(lines)


class Journal:
    """Append-only journal of hypothetical signals with outcome tracking."""

    def __init__(self, telegram: Telegram | None = None, *,
                 enabled: bool = True, send_telegram: bool = True,
                 path: Path = JOURNAL_FILE, max_hold_bars: int = MAX_HOLD_BARS):
        self.tg = telegram or Telegram()
        self.enabled = bool(enabled)
        self.send_telegram = bool(send_telegram)
        self.path = Path(path)
        self.max_hold_bars = max(1, int(max_hold_bars))
        self.open_trades: dict[int, dict] = {}
        self.opened: list[dict] = []
        self.closed: list[dict] = []
        self.next_id = 1
        self._load()

    # ------------------------------------------------------------ persistence

    def _load(self) -> None:
        try:
            lines = self.path.read_text().splitlines()
        except OSError:
            return
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            jid = rec.get("journal_id")
            if not isinstance(jid, int):
                continue
            self.next_id = max(self.next_id, jid + 1)
            if rec.get("type") == "open":
                self.opened.append(rec)
                self.open_trades[jid] = rec
            elif rec.get("type") == "close":
                self.open_trades.pop(jid, None)
                self.closed.append(rec)

    def _append(self, rec: dict) -> None:
        if not self.enabled:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
        except OSError:
            pass  # journaling must never break alert delivery

    def _stamp(self, when: str | datetime | None) -> str:
        if isinstance(when, datetime):
            return self.tg.stamp(when)
        if isinstance(when, str) and when:
            try:
                return self.tg.stamp(datetime.fromisoformat(when))
            except ValueError:
                return when
        return self.tg.stamp()

    # ------------------------------------------------------------ opening

    def open_from_record(self, rec: dict, source: str,
                         context: dict | None = None) -> dict | None:
        """Journal one emitted alert record if it is a BUY/SELL signal.

        ``context`` optionally carries the market conditions at the moment
        the signal fired (liquidity level, spread, ATR, regime, mode, ...).
        It is stored verbatim so later review can correlate conditions with
        outcomes — e.g. did BUY NOW signals fired under HIGH liquidity stop
        out more often? Unknown conditions are simply omitted, never guessed.

        ``rec["fill"]`` is the live ask (buy) or bid (sell) when the signal
        fired. A zone plan's own entry is the middle of the zone, a price
        usually gone by then, so the trade is booked at the fill and the
        plan's figure is kept as ``plan_entry``. A signal whose stop or TP1
        is already behind the fill could not be taken and is skipped.
        """
        if not self.enabled or not isinstance(rec, dict):
            return None
        event = rec.get("event")
        if event not in ("CONSENSUS_READY", "TRIGGER", "ZONE_CALL", "NEW_HIGH"):
            return None
        try:
            entry = float(rec.get("entry") if rec.get("entry") is not None
                          else (rec.get("lo") if rec.get("lo") is not None else rec.get("price")))
            stop = float(rec["stop"])
            tp1 = float(rec["t1"])
            risk = float(rec.get("risk") or abs(entry - stop))
        except (KeyError, TypeError, ValueError):
            return None
        if risk <= 0 or entry == stop:
            return None
        side = rec.get("side")
        if side not in ("long", "short"):
            return None
        plan_entry = None
        if rec.get("fill") is not None:
            plan_entry, entry = entry, float(rec["fill"])
            if not (stop < entry < tp1 if side == "long" else tp1 < entry < stop):
                return None
            risk = round(abs(entry - stop), 6)
        jid = self.next_id
        self.next_id += 1
        record = {
            "type": "open",
            "journal_id": jid,
            "time": str(rec.get("time") or ""),
            "source": source,
            "side": side,
            "entry": entry,
            "plan_entry": plan_entry,
            "stop": stop,
            "tp1": tp1,
            "tp2": float(rec["t2"]) if rec.get("t2") is not None else None,
            "tp3": float(rec["t3"]) if rec.get("t3") is not None else None,
            "risk": risk,
            "price": float(rec["price"]) if rec.get("price") is not None else entry,
            "kind": rec.get("kind"),
            "votes_for": rec.get("votes_for"),
            "total_votes": rec.get("total_votes"),
            "strength": rec.get("strength"),
            "confluence": rec.get("confluence"),
            "context": dict(context) if isinstance(context, dict) and context else None,
            "mfe_r": 0.0,
            "mae_r": 0.0,
            "bars_held": 0,
            "last_bar_time": str(rec.get("time") or ""),
            "max_hold_bars": int(rec.get("max_hold_bars") or self.max_hold_bars),
        }
        self.open_trades[jid] = record
        self.opened.append(record)
        self._append(record)
        if self.send_telegram and self.tg.enabled:
            self.tg.send(format_open(record, self._stamp(record["time"])))
        return record

    def open_from_records(self, records: list[dict], source: str,
                          context: dict | None = None) -> list[dict]:
        out = []
        for rec in records or []:
            opened = self.open_from_record(rec, source, context)
            if opened is not None:
                out.append(opened)
        return out

    # ------------------------------------------------------------ outcomes

    def _close(self, jid: int, *, outcome: str, exit_price: float,
               when: str, reason: str = "", r: float | None = None) -> dict:
        entry = self.open_trades.pop(jid)
        if r is None and outcome != "unknown_gap":
            sign = 1.0 if entry["side"] == "long" else -1.0
            r = (exit_price - entry["entry"]) * sign / entry["risk"]
        close = {
            "type": "close",
            "journal_id": jid,
            "time": when,
            "outcome": outcome,
            "exit": exit_price,
            "r": round(r, 3) if r is not None else None,
            "bars_held": entry.get("bars_held", 0),
            "mfe_r": round(float(entry.get("mfe_r") or 0.0), 3),
            "mae_r": round(float(entry.get("mae_r") or 0.0), 3),
            "reason": reason,
        }
        self.closed.append(close)
        self._append(close)
        if self.send_telegram and self.tg.enabled:
            self.tg.send(format_close(close, entry, self._stamp(when)))
        return close

    def check_outcomes(self, bars: list[dict], i: int) -> list[dict]:
        """Close open journals using closed bars up to index i. Returns closes."""
        if not self.open_trades or i < 0 or i >= len(bars):
            return []
        closed_now: list[dict] = []
        for jid, entry in list(self.open_trades.items()):
            sign = 1.0 if entry["side"] == "long" else -1.0
            risk = entry["risk"]
            # Compare instants, not their textual representation: consensus
            # timestamps use ISO "T", while live bars contain datetime objects
            # whose str() uses a space. Naive timestamps represent UTC.
            last_seen = _journal_time(entry.get("last_bar_time") or entry.get("time"))
            if last_seen is None:
                raise ValueError("Invalid journal signal timestamp")
            for b in bars[: i + 1]:
                btime = _journal_time(b.get("time"))
                if btime is None:
                    raise ValueError("Invalid journal bar timestamp")
                if btime <= last_seen:
                    continue
                # Never infer what happened across missing bars. This matters
                # especially during restart recovery, when the bridge supplies
                # an OHLC history snapshot that may not cover the full downtime.
                if btime - last_seen != timedelta(minutes=5):
                    closed_now.append(self._close(
                        jid, outcome="unknown_gap", exit_price=float(entry["price"]),
                        when=btime.isoformat(),
                        reason="Closed-bar history has a gap; outcome is unknown", r=None))
                    break
                last_seen = btime
                entry["last_bar_time"] = btime.isoformat()
                entry["bars_held"] = int(entry.get("bars_held") or 0) + 1
                # MT5 bars are bid prices. A short is closed by buying at the
                # ask, so its stop, target and time exit sit a spread higher.
                spread = 0.0 if sign > 0 else max(float(b.get("spread") or 0.0), 0.0)
                high, low, close = (float(b[k]) + spread
                                    for k in ("high", "low", "close"))
                fav = ((high if sign > 0 else low) - entry["entry"]) * sign / risk
                adv = ((low if sign > 0 else high) - entry["entry"]) * sign / risk
                entry["mfe_r"] = max(float(entry.get("mfe_r") or 0.0), fav)
                entry["mae_r"] = min(float(entry.get("mae_r") or 0.0), adv)
                stop_hit = low <= entry["stop"] if entry["side"] == "long" else high >= entry["stop"]
                tp_hit = high >= entry["tp1"] if entry["side"] == "long" else low <= entry["tp1"]
                if stop_hit:  # stop wins same-bar ambiguity (conservative)
                    closed_now.append(self._close(
                        jid, outcome="stop", exit_price=entry["stop"],
                        when=str(b["time"]), reason="stop traded through"))
                    break
                if tp_hit:
                    closed_now.append(self._close(
                        jid, outcome="tp1", exit_price=entry["tp1"],
                        when=str(b["time"]), reason="first hypothetical target reached"))
                    break
                max_hold = int(entry.get("max_hold_bars") or self.max_hold_bars)
                if entry["bars_held"] >= max_hold:
                    closed_now.append(self._close(
                        jid, outcome="timeout", exit_price=close,
                        when=str(b["time"]), reason=f"no TP1/stop in {max_hold} bars"))
                    break
        return closed_now

    def close_unknown(self, reason: str, when: str | None = None) -> list[dict]:
        """Close every open journal as unknown (feed gap / reset)."""
        when = when or datetime.now(timezone.utc).isoformat(timespec="seconds")
        out = []
        for jid, entry in list(self.open_trades.items()):
            out.append(self._close(
                jid, outcome="unknown_gap", exit_price=float(entry["price"]),
                when=when, reason=reason, r=None))
        return out

    # ------------------------------------------------------------ reporting

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "telegram_journal": bool(self.enabled and self.send_telegram and self.tg.enabled),
            "path": str(self.path),
            "next_id": self.next_id,
            "open": len(self.open_trades),
            "closed": len(self.closed),
            "open_ids": sorted(self.open_trades),
        }


def summarize(opens: list[dict], closes: list[dict]) -> dict:
    """Aggregate closed journals into learning stats (R-based, honest)."""
    by_id = {c["journal_id"]: c for c in closes}
    rows = []
    old = [o for o in opens if old_booking(o)]
    opens = [o for o in opens if not old_booking(o)]
    for o in opens:
        c = by_id.get(o["journal_id"])
        if c is None:
            continue
        rows.append({"open": o, "close": c})

    def stats(subset: list[dict]) -> dict:
        # Feed-gap/restart records have unknown prices and are not outcomes.
        measured = [r for r in subset if r["close"].get("outcome") != "unknown_gap"]
        known = [r for r in measured if r["close"].get("r") is not None]
        rs = [float(r["close"]["r"]) for r in known]
        tp = sum(1 for r in measured if r["close"].get("outcome") == "tp1")
        stop = sum(1 for r in measured if r["close"].get("outcome") == "stop")
        timeout = sum(1 for r in measured if r["close"].get("outcome") == "timeout")
        return {
            "closed": len(measured),
            "unknown": len(subset) - len(measured),
            "tp1": tp, "stop": stop, "timeout": timeout,
            "win_rate": (tp / len(measured)) if measured else None,
            "expectancy_r": (sum(rs) / len(rs)) if rs else None,
            "total_r": round(sum(rs), 2) if rs else None,
            "avg_mfe_r": (round(sum(float(r["close"].get("mfe_r") or 0) for r in measured) / len(measured), 2)
                          if measured else None),
            "avg_mae_r": (round(sum(float(r["close"].get("mae_r") or 0) for r in measured) / len(measured), 2)
                          if measured else None),
        }

    def split(key: str) -> dict:
        groups: dict[str, list[dict]] = {}
        for r in rows:
            k = str(r["open"].get(key) or "unknown")
            groups.setdefault(k, []).append(r)
        return {k: stats(v) for k, v in sorted(groups.items())}

    def split_context(key: str) -> dict:
        """Break down by a context field recorded at signal time (e.g.
        liquidity_level, regime, mode). Records without that context are
        grouped as "no data" so totals stay comparable to by_source/by_side.
        """
        groups: dict[str, list[dict]] = {}
        for r in rows:
            ctx = r["open"].get("context")
            val = ctx.get(key) if isinstance(ctx, dict) else None
            k = str(val) if val else "no data"
            groups.setdefault(k, []).append(r)
        return {k: stats(v) for k, v in sorted(groups.items())}

    return {
        "opened": len(opens),
        "closed": len(rows),
        "open": len(opens) - len(rows),
        "old_booking": len(old),
        "overall": stats(rows),
        "by_side": split("side"),
        "by_source": split("source"),
        "by_strength": split("strength"),
        "by_liquidity": split_context("liquidity_level"),
        "by_regime": split_context("regime"),
        "by_mode": split_context("mode"),
    }


def _journal_time(value: object) -> datetime | None:
    """Parse a stored journal timestamp to a naive UTC datetime, or None."""
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def today_view(opens: list[dict], closes: list[dict], day: date,
               tz_offset_min: int = 0) -> dict:
    """Trades opened on `day` for the Today tab, merged with their outcomes.

    Stored times are UTC bar times; shifting by `tz_offset_min` puts the day
    boundary on the reader's local calendar day. Trades keep journal order
    (oldest first); still-open trades report status "open".
    """
    by_id = {c["journal_id"]: c for c in closes}
    counts: Counter[str] = Counter()
    net_r = 0.0
    known_r = 0
    trades: list[dict] = []
    for entry in opens:
        opened_at = _journal_time(entry.get("time"))
        if opened_at is None:
            continue
        if (opened_at + timedelta(minutes=tz_offset_min)).date() != day:
            continue
        close = by_id.get(entry.get("journal_id"))
        outcome = str(close.get("outcome")) if close else "open"
        counts[outcome] += 1
        old = old_booking(entry)
        r_value = close.get("r") if close and not old else None
        if r_value is not None:
            net_r += float(r_value)
            known_r += 1
        trades.append({
            "journal_id": entry.get("journal_id"),
            "time": entry.get("time"),
            "side": entry.get("side"),
            "source": entry.get("source"),
            "context": entry.get("context"),
            "entry": entry.get("entry"),
            "stop": entry.get("stop"),
            "tp1": entry.get("tp1"),
            "status": outcome,
            "r": r_value,
            "old_booking": old,
            "exit": close.get("exit") if close else None,
            "close_time": close.get("time") if close else None,
            "bars_held": close.get("bars_held") if close else None,
            "reason": close.get("reason") if close else None,
        })
    closed_count = len(trades) - counts["open"]
    summary = {
        "opened": len(trades),
        "closed": closed_count,
        "still_open": counts["open"],
        "tp1": counts["tp1"],
        "stop": counts["stop"],
        "timeout": counts["timeout"],
        "invalid": counts["invalid"],
        "unknown": counts["unknown_gap"],
        "net_r": None if (closed_count > 0 and known_r == 0) else round(net_r, 2),
    }
    return {"date": day.isoformat(), "tz_offset_min": int(tz_offset_min),
            "summary": summary, "trades": trades}
