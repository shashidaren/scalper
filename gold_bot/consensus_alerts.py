"""Rule-based GOLD consensus Telegram alerts (anti-spam state machine).

Complements prior-value zone alerts (`alerts.py`) using the 7-vote technical
consensus and timing gate in `consensus.py`. Fires only on meaningful state
transitions when live MT5 data is fresh:

  CONSENSUS_WAIT     (silent)  >= min_votes majority, waiting for pullback or
                               a confirming closed M5 candle
  CONSENSUS_READY    (buzz)    >= min_votes majority and technical timing checks
                               passed; tagged STRONG (5/7) or VERY STRONG (6-7/7)
  CONSENSUS_INVALID  (buzz if previously READY, silent if WAIT)
                               majority lost (<4/7), flipped side, 1H trend
                               turned opposing, or closed M5 broke the stop

Always read-only analysis; never verifies account sizing or places orders.
"""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape
import math

from . import consensus
from .notify import Telegram

DEFAULT_MIN_VOTES = 5
DEFAULT_COOLDOWN_BARS = 5
DEFAULT_SOFT_FAILURE_BARS = 2
DEFAULT_MAX_SETUP_BARS = 24
KEEP = 30
_SEND_TIME_TOKEN = "__CONSENSUS_SEND_TIME__"


def parse_bool(raw: str | None, default: bool = True) -> bool:
    if raw is None or not raw.strip():
        return default
    token = raw.strip().lower()
    if token in ("1", "true", "yes", "on"):
        return True
    if token in ("0", "false", "no", "off"):
        return False
    return default


def parse_int(raw: str | None, default: int, lo: int, hi: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(lo, min(hi, value))


def _money(x: float) -> str:
    return f"${x:,.2f}"


def quote_from_status(status: dict) -> dict | None:
    """Build the consensus quote dict from a live MT5 status snapshot."""
    try:
        bid = float(status["bid"])
        ask = float(status["ask"])
        point_size = float(status.get("point_size", 0.01))
        time_utc = status.get("quote_time_utc")
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(bid) and math.isfinite(ask) and math.isfinite(point_size)):
        return None
    if bid <= 0 or ask < bid or point_size <= 0:
        return None
    return {"bid": bid, "ask": ask, "point_size": point_size, "time_utc": time_utc}


def _wait_kind(timing: dict) -> str:
    if timing.get("technical_checks_passed"):
        return "READY"
    st = str(timing.get("status") or "")
    if st == "WAIT — EXTENDED":
        return "PULLBACK"
    if st.endswith("CONFIRMATION"):
        return "CONFIRMATION"
    if st == "WAIT — 1H CONFLICT":
        return "H1_CONFLICT"
    if st == "WAIT — SPREAD":
        return "SPREAD"
    return "OTHER"


def _strength_label(votes_for: int) -> str:
    if votes_for >= 6:
        return "VERY STRONG"
    if votes_for >= 5:
        return "STRONG"
    return "MODERATE"


def _zone_confluence(side: str, guide_result: dict | None, atr: float = 0.0) -> str | None:
    if not guide_result or not guide_result.get("ok"):
        return None
    want = "long" if side == "BUY" else "short"
    opp = "short" if want == "long" else "long"
    active = [
        z for z in guide_result.get("zones", [])
        if z.get("tradeable", True)
        and "invalid" not in str(z.get("status", "")).lower()
        and "burned" not in str(z.get("status", "")).lower()
    ]
    for z in active:
        if z.get("side") == want and z.get("ready"):
            far = z["lo"] if want == "long" else z["hi"]
            wide = (atr > 0 and (float(z["hi"]) - float(z["lo"])) > atr)
            note = "; wide zone (>1×ATR)" if wide else ""
            return (f"Prior-value zone TRIGGERED in same direction "
                    f"({_money(z['lo'])}–{_money(z['hi'])}, {z['kind']}; "
                    f"far edge {_money(far)}{note}) — A+ confluence.")
    for z in active:
        if z.get("side") == want:
            far = z["lo"] if want == "long" else z["hi"]
            wide = (atr > 0 and (float(z["hi"]) - float(z["lo"])) > atr)
            note = "; wide zone (>1×ATR)" if wide else ""
            return (f"Prior-value zone aligns "
                    f"({_money(z['lo'])}–{_money(z['hi'])}, {z['kind']}; "
                    f"far edge {_money(far)}{note}).")
    for z in active:
        if z.get("side") == opp and z.get("ready"):
            return (f"Caution: opposing prior-value zone triggered "
                    f"({_money(z['lo'])}–{_money(z['hi'])}, {z['kind']}).")
    return None


def _pullback_zone_line(result: dict, side: str) -> str | None:
    facts = result.get("facts") or {}
    vwap = facts.get("vwap")
    atr = float(result.get("atr") or 0.0)
    if vwap is None or atr <= 0:
        return None
    v = float(vwap)
    if side == "BUY":
        lo, hi = v, v + 1.5 * atr
        span = "VWAP to +1.5×ATR"
    elif side == "SELL":
        lo, hi = v - 1.5 * atr, v
        span = "-1.5×ATR to VWAP"
    else:
        return None
    return (f"Pullback zone: {_money(lo)}–{_money(hi)} ({span}); "
            "SL/TP recalculate once price resets.")


def _entry_discipline_line(result: dict, side: str) -> str | None:
    """Compute 1.5R preferred fill and 1.0R hard no-chase cap to TP1."""
    lv = result.get("levels") or {}
    targets = lv.get("targets") or []
    if not targets or lv.get("stop") is None or lv.get("entry") is None:
        return None
    entry = float(lv["entry"])
    stop = float(lv["stop"])
    tp1 = float(targets[0])
    if side == "BUY" and tp1 > stop:
        cap = (tp1 + stop) / 2.0
        pref = (tp1 + 1.5 * stop) / 2.5
        warn = " (current ref above 1.0R cap — consider skipping)" if entry > cap else ""
        return (f"Entry discipline (BUY): aim ≤ {_money(pref)} (1.5R to TP1) · "
                f"hard cap {_money(cap)} (1.0R) — skip above{warn}.")
    if side == "SELL" and stop > tp1:
        cap = (tp1 + stop) / 2.0
        pref = (tp1 + 1.5 * stop) / 2.5
        warn = " (current ref below 1.0R cap — consider skipping)" if entry < cap else ""
        return (f"Entry discipline (SELL): aim ≥ {_money(pref)} (1.5R to TP1) · "
                f"hard cap {_money(cap)} (1.0R) — skip below{warn}.")
    return None


def _context_line(result: dict, side: str) -> str:
    facts = result.get("facts") or {}
    t15 = str((facts.get("trend_15m") or {}).get("direction", "unknown"))
    t1h = str((facts.get("trend_1h") or {}).get("direction", "unknown"))
    parts = [f"15M: {escape(t15)}", f"1H: {escape(t1h)}"]
    atr = float(result.get("atr") or 0.0)
    quote = result.get("quote") or {}
    if quote.get("bid") is not None and quote.get("ask") is not None:
        spread = float(quote["ask"]) - float(quote["bid"])
        if atr > 0:
            parts.append(f"Spread {_money(spread)} ({spread / atr:.2f}×ATR)")
        else:
            parts.append(f"Spread {_money(spread)}")
    vwap = facts.get("vwap")
    if vwap is not None:
        ref = result["price"]
        if quote.get("bid") is not None and quote.get("ask") is not None:
            ref = float(quote["ask"] if side == "BUY" else quote["bid"])
        if atr > 0:
            parts.append(f"VWAP {_money(float(vwap))} ({(ref - float(vwap)) / atr:+.2f}×ATR)")
        else:
            parts.append(f"VWAP {_money(float(vwap))}")
    return " · ".join(parts)


def _levels_lines(result: dict, side: str) -> list[str]:
    lv = result.get("levels")
    if not lv:
        return []
    entry = float(lv["entry"])
    risk = float(lv["risk"])
    sign = 1.0 if side == "BUY" else -1.0
    lines = [
        f"Entry ref {_money(entry)} · SL {_money(lv['stop'])} "
        f"(risk {_money(risk)}/oz · {escape(str(lv.get('sl_source', 'unknown')))})"
    ]
    targets = lv.get("targets") or []
    sources = lv.get("tp_sources") or []
    if targets:
        tp_parts = []
        for idx, tp in enumerate(targets[:3], start=1):
            tp_price = float(tp)
            rr = ((tp_price - entry) * sign / risk) if risk > 0 else 0.0
            src = sources[idx - 1] if idx - 1 < len(sources) else "unknown"
            tp_parts.append(
                f"TP{idx} {_money(tp_price)} ({rr:.1f}R, {escape(str(src))})"
            )
        lines.append(" / ".join(tp_parts))
    return lines


def format_consensus(event: str, result: dict, timing: dict, tg_stamp: str, *,
                     side: str | None = None, wait_kind: str | None = None,
                     reason: str = "", confluence: str | None = None,
                     prev_stop: float | None = None,
                     prev_phase: str | None = None) -> str:
    side = side or result.get("indication") or "HOLD"
    opp = "SELL" if side == "BUY" else "BUY"
    votes_for = result.get("buy_votes", 0) if side == "BUY" else result.get("sell_votes", 0)
    total = result.get("total_votes", consensus.VOTE_COUNT)
    strength = _strength_label(votes_for)
    side_tag = "🟢 BUY" if side == "BUY" else "🔴 SELL" if side == "SELL" else side

    if event == "CONSENSUS_INVALID":
        if prev_phase == "wait":
            lines = [
                f"<b>⚪ WAIT CANCELLED · {escape(side)} · XAU/USD</b>",
                "Never turned READY — no setup was triggered.",
                f"Reason: {escape(reason)}",
                f"Last M5 close {_money(result['price'])}",
                ("This withdraws the technical watch only; price may still reach "
                 "the prior zone. It is not an active entry signal and does not "
                 "place or cancel broker orders."),
                "Stand aside until a new consensus setup aligns.",
                f"<i>{escape(str(tg_stamp))}</i>",
            ]
            return "\n".join(lines)
        lines = [
            f"<b>❌ SETUP INVALID · {escape(side)} · XAU/USD</b>",
            f"Reason: {escape(reason)}",
        ]
        if prev_stop is not None:
            lines.append(
                f"Prior ref SL {_money(prev_stop)} · Last M5 close {_money(result['price'])}"
            )
        lines.append("Stand aside until a new consensus setup aligns.")
        lines.append(f"<i>{escape(str(tg_stamp))}</i>")
        return "\n".join(lines)

    if event == "CONSENSUS_WAIT":
        label = "WAIT FOR PULLBACK" if wait_kind == "PULLBACK" else "WAIT FOR CONFIRMATION"
        ext_tag = ""
        if wait_kind == "PULLBACK":
            facts = result.get("facts") or {}
            vwap = facts.get("vwap")
            atr = float(result.get("atr") or 0.0)
            quote = result.get("quote") or {}
            if vwap is not None and atr > 0:
                ref = float(result["price"])
                if quote.get("bid") is not None and quote.get("ask") is not None:
                    ref = float(quote["ask"] if side == "BUY" else quote["bid"])
                ext_tag = f" · extended {(ref - float(vwap)) / atr:+.2f}×ATR"
            detail_lines = [
                x for x in (_pullback_zone_line(result, side),) if x
            ]
        else:
            detail_lines = [
                *_levels_lines(result, side),
                *[x for x in (_entry_discipline_line(result, side),) if x],
            ]
        lines = [
            f"<b>⏳ {label} · {side_tag} bias ({votes_for}/{total}{ext_tag}) · XAU/USD</b>",
            escape(str(timing.get("reason") or reason)),
            *detail_lines,
            _context_line(result, side),
            f"Votes: {result.get('buy_votes', 0)} BUY / {result.get('sell_votes', 0)} SELL / {result.get('neutral_votes', 0)} NEUTRAL",
            f"<i>{escape(str(tg_stamp))}</i>",
        ]
        return "\n".join(x for x in lines if x)

    # CONSENSUS_READY
    votes = result.get("votes") or []
    agree = [v["name"] for v in votes if v.get("vote") == side]
    dissent = [v["name"] for v in votes if v.get("vote") == opp]
    neutral = [v["name"] for v in votes if v.get("vote") == "NEUTRAL"]
    discipline = _entry_discipline_line(result, side)
    lines = [
        f"<b>🚨 {strength} · {side_tag} ({votes_for}/{total}) · XAU/USD</b>",
        "<i>Technical checks passed — verify risk independently</i>",
        *_levels_lines(result, side),
        *([discipline] if discipline else []),
        _context_line(result, side),
        f"Votes: {result.get('buy_votes', 0)} BUY / {result.get('sell_votes', 0)} SELL / {result.get('neutral_votes', 0)} NEUTRAL",
    ]
    if agree:
        lines.append("Agree: " + ", ".join(escape(x) for x in agree))
    if dissent:
        lines.append("Dissent: " + ", ".join(escape(x) for x in dissent))
    if neutral:
        lines.append("Neutral: " + ", ".join(escape(x) for x in neutral))
    if confluence:
        lines.append("Confluence: " + escape(confluence))
    lines.append("Not financial advice; account sizing unverified. No order placed.")
    lines.append(f"<i>{escape(str(tg_stamp))}</i>")
    return "\n".join(lines)


class ConsensusAlerter:
    """In-memory consensus transition monitor (no historical replay)."""

    def __init__(self, telegram: Telegram | None = None, *,
                 enabled: bool = True, send: bool = True,
                 min_votes: int = DEFAULT_MIN_VOTES,
                 send_wait: bool = False,
                 cooldown_bars: int = DEFAULT_COOLDOWN_BARS,
                 soft_failure_bars: int = DEFAULT_SOFT_FAILURE_BARS,
                 max_setup_bars: int = DEFAULT_MAX_SETUP_BARS):
        self.tg = telegram or Telegram()
        self.enabled = bool(enabled)
        self.send_enabled = bool(send)
        self.min_votes = max(4, min(consensus.VOTE_COUNT, int(min_votes)))
        self.send_wait = bool(send_wait)
        self.cooldown_bars = max(0, min(48, int(cooldown_bars)))
        self.soft_failure_bars = max(1, min(10, int(soft_failure_bars)))
        self.max_setup_bars = max(1, min(288, int(max_setup_bars)))
        self.active: dict | None = None
        self.cooldown: dict[str, int] = {}
        self.feed: list[dict] = []

    def reset(self) -> None:
        self.active = None
        self.cooldown.clear()

    def _emit(self, event: str, text: str, result: dict, *,
              side: str, label: str, silent: bool,
              telegram_allowed: bool = True) -> dict:
        lv = result.get("levels") or {}
        entry = lv.get("entry")
        targets = lv.get("targets") or []
        votes_for = (result.get("buy_votes", 0) if side == "BUY"
                     else result.get("sell_votes", 0) if side == "SELL" else 0)
        # Stamp immediately before the Telegram dispatch, while retaining the
        # closed M5 candle's open time separately in the message footer.
        text = text.replace(
            _SEND_TIME_TOKEN, self.tg.stamp(datetime.now(timezone.utc))
        )
        sent = False
        if telegram_allowed and self.send_enabled and self.tg.enabled:
            sent = self.tg.send(text, silent=silent)
        rec = {
            "event": event,
            "time": result["time"],
            "price": result["price"],
            "side": "long" if side == "BUY" else "short",
            "kind": label,
            "lo": entry,
            "hi": entry,
            "entry": entry,
            "stop": lv.get("stop"),
            "t1": targets[0] if len(targets) > 0 else None,
            "t2": targets[1] if len(targets) > 1 else None,
            "t3": targets[2] if len(targets) > 2 else None,
            "risk": lv.get("risk"),
            "votes_for": votes_for,
            "total_votes": result.get("total_votes"),
            "strength": _strength_label(votes_for) if votes_for else None,
            "text": text,
            "sent": sent,
            "silent": silent,
        }
        self.feed.append(rec)
        self.feed = self.feed[-KEEP:]
        return rec

    def _invalidate(self, cur_side: str, reason: str, result: dict,
                    timing: dict, stamp: str) -> dict:
        prev = self.active or {}
        prev_phase = prev.get("phase", "wait")
        was_ready = prev_phase == "ready"
        text = format_consensus(
            "CONSENSUS_INVALID", result, timing, stamp,
            side=cur_side, reason=reason,
            prev_stop=prev.get("stop") if was_ready else None,
            prev_phase=prev_phase,
        )
        rec = self._emit(
            "CONSENSUS_INVALID", text, result, side=cur_side,
            label=f"consensus invalid ({prev_phase})",
            silent=not was_ready,
        )
        self.active = None
        if self.cooldown_bars > 0:
            self.cooldown[cur_side] = self.cooldown_bars
        return rec

    def observe(self, bars: list[dict], status: dict, *,
                guide_result: dict | None = None,
                result: dict | None = None,
                timing: dict | None = None) -> list[dict]:
        if not self.enabled:
            return []
        for s in list(self.cooldown):
            self.cooldown[s] -= 1
            if self.cooldown[s] <= 0:
                del self.cooldown[s]

        if result is None:
            quote = quote_from_status(status)
            result = consensus.analyze(bars, len(bars) - 1, quote=quote)
        if not result.get("ready"):
            return []
        if timing is None:
            timing = consensus.entry_timing(result, bars, status)

        bar_stamp = self.tg.stamp(bars[-1]["time"])
        stamp = f"Sent {_SEND_TIME_TOKEN} · M5 bar opened {bar_stamp}"
        majority = result["indication"]
        votes_for = (result["buy_votes"] if majority == "BUY"
                     else result["sell_votes"] if majority == "SELL" else 0)
        strength = _strength_label(votes_for)
        kind = _wait_kind(timing)
        close = float(bars[-1]["close"])

        # 1) Track an existing active setup (wait or ready)
        if self.active is not None:
            cur_side = self.active["side"]
            phase = self.active["phase"]
            stop = self.active.get("stop")

            # A READY setup's reference stop is the more important invalidation
            # to report than a simultaneous vote collapse/flip. Check it first;
            # otherwise a HOLD result masks the fact that price closed through
            # the prior stop (as happened on some SELL invalidations).
            if phase == "ready" and stop is not None:
                broke = (close <= stop) if cur_side == "BUY" else (close >= stop)
                if broke:
                    reason = f"Closed M5 ({_money(close)}) broke reference stop ({_money(stop)})."
                    if majority == "HOLD":
                        reason += (f" Consensus also lost 4-of-7 majority "
                                   f"({result['buy_votes']} BUY / {result['sell_votes']} SELL / "
                                   f"{result['neutral_votes']} NEUTRAL).")
                    elif majority != cur_side:
                        reason += (f" Consensus also flipped to {majority} "
                                   f"({result['buy_votes']} BUY / {result['sell_votes']} SELL / "
                                   f"{result['neutral_votes']} NEUTRAL).")
                    return [self._invalidate(cur_side, reason, result, timing, stamp)]
            # A setup must not live forever if price never reaches its entry.
            try:
                since = datetime.fromisoformat(str(self.active.get("since")))
                now_bar = bars[-1]["time"]
                if isinstance(now_bar, str):
                    now_bar = datetime.fromisoformat(now_bar)
                age_bars = max(0, int((now_bar - since).total_seconds() // 300))
            except (TypeError, ValueError, AttributeError):
                age_bars = 0
            if age_bars >= self.max_setup_bars:
                rec = self._invalidate(cur_side, "Setup expired before entry/retest (maximum setup age reached).", result, timing, stamp)
                rec["event"] = "CONSENSUS_EXPIRED"
                rec["kind"] = "consensus expired"
                return [rec]
            soft_reason = None
            if majority == "HOLD":
                soft_reason = f"Lost 4-of-7 majority ({result['buy_votes']} BUY / {result['sell_votes']} SELL / {result['neutral_votes']} NEUTRAL)."
            elif majority != cur_side:
                soft_reason = f"Consensus flipped to {majority} ({result['buy_votes']} BUY / {result['sell_votes']} SELL / {result['neutral_votes']} NEUTRAL)."
            elif kind == "H1_CONFLICT":
                soft_reason = "1H trend turned opposing to the setup."
            if soft_reason:
                count = self.active.get("soft_failures", 0) + 1
                self.active["soft_failures"] = count
                if count < self.soft_failure_bars:
                    return []
                return [self._invalidate(cur_side, soft_reason, result, timing, stamp)]
            self.active["soft_failures"] = 0

            if phase == "wait":
                if kind == "READY" and votes_for >= self.min_votes:
                    confluence = _zone_confluence(
                        cur_side, guide_result, atr=float(result.get("atr") or 0.0)
                    )
                    text = format_consensus(
                        "CONSENSUS_READY", result, timing, stamp,
                        side=cur_side, confluence=confluence,
                    )
                    lv = result.get("levels") or {}
                    self.active = {
                        "side": cur_side, "phase": "ready", "wait_kind": None,
                        "stop": lv.get("stop"), "entry": lv.get("entry"),
                        "votes": votes_for, "strength": strength,
                        "since": result["time"],
                    }
                    return [self._emit(
                        "CONSENSUS_READY", text, result, side=cur_side,
                        label=f"consensus {votes_for}/{result['total_votes']} {strength}",
                        silent=False,
                    )]
                if (kind in ("PULLBACK", "CONFIRMATION")
                        and kind != self.active.get("wait_kind")):
                    self.active["wait_kind"] = kind
                    text = format_consensus(
                        "CONSENSUS_WAIT", result, timing, stamp,
                        side=cur_side, wait_kind=kind,
                    )
                    return [self._emit(
                        "CONSENSUS_WAIT", text, result, side=cur_side,
                        label=f"consensus wait ({kind.lower()})",
                        silent=True, telegram_allowed=self.send_wait,
                    )]
            return []

        # 2) No active setup: arm only on strong alignment and outside cooldown
        if majority not in ("BUY", "SELL") or votes_for < self.min_votes:
            return []
        if self.cooldown.get(majority, 0) > 0:
            return []

        if kind == "READY":
            confluence = _zone_confluence(
                majority, guide_result, atr=float(result.get("atr") or 0.0)
            )
            text = format_consensus(
                "CONSENSUS_READY", result, timing, stamp,
                side=majority, confluence=confluence,
            )
            lv = result.get("levels") or {}
            self.active = {
                "side": majority, "phase": "ready", "wait_kind": None,
                "stop": lv.get("stop"), "entry": lv.get("entry"),
                "votes": votes_for, "strength": strength,
                "since": result["time"],
            }
            return [self._emit(
                "CONSENSUS_READY", text, result, side=majority,
                label=f"consensus {votes_for}/{result['total_votes']} {strength}",
                silent=False,
            )]

        if kind in ("PULLBACK", "CONFIRMATION"):
            lv = result.get("levels") or {}
            self.active = {
                "side": majority, "phase": "wait", "wait_kind": kind,
                "stop": lv.get("stop"), "entry": lv.get("entry"),
                "votes": votes_for, "strength": strength,
                "since": result["time"],
            }
            text = format_consensus(
                "CONSENSUS_WAIT", result, timing, stamp,
                side=majority, wait_kind=kind,
            )
            return [self._emit(
                "CONSENSUS_WAIT", text, result, side=majority,
                label=f"consensus wait ({kind.lower()})",
                silent=True, telegram_allowed=self.send_wait,
            )]

        return []

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "send_enabled": self.send_enabled,
            "min_votes": self.min_votes,
            "send_wait": self.send_wait,
            "cooldown_bars": self.cooldown_bars,
            "active": dict(self.active) if self.active else None,
            "cooldown": dict(self.cooldown),
            "feed": list(reversed(self.feed[-KEEP:])),
        }
