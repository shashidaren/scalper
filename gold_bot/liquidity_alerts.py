"""Liquidity-state Telegram alerts, and the dashboard payload.

Off by default, exactly like the CHoCH alerts: nothing is sent unless **all**
of these are true.

1. `GOLD_LIQUIDITY_ALERTS=1` (a `LIQUIDITY_*` alert never sends otherwise),
2. `GOLD_LIVE_ALERTS=1` and working Telegram credentials,
3. the event is selected by `GOLD_LIQUIDITY_TELEGRAM_EVENTS` (default
   `LIQUIDITY_WATCH,LIQUIDITY_HIGH,LIQUIDITY_SWEEP`).

The states are the liquidity-risk proxies the `/chart` tab already computes
in the browser (`gold_bot/liquidity.py` is the server-side port of that
model): the level escalates `ok -> watch -> high` on spread/volume/swing
flags, and a new closed-bar liquidity sweep can complete at any level.
Escalation deliberately mirrors the browser beep: entering WATCH or HIGH
alerts, a new sweep alerts, and returning to OK is the only quiet transition.

Anti-spam rules, inherited from the beep and from the other alerters:

* evaluated **once per new closed M5 bar** by the live-alert worker, never on
  every poll, so a flickering quote cannot spam the chat;
* the first fresh snapshot after start/reconnect only **baselines** the
  state — a HIGH that was already there before we watched is recorded on the
  dashboard, never pushed as if we had seen it arrive;
* a withheld (stale/disconnected) feed emits nothing and resets the baseline,
  so reconnecting into a HIGH is silent too;
* one record per transition per bar (an escalation and a new sweep on the
  same bar are two distinct facts and produce two records).

Direction labelling (added after users read a sweep as a trade instruction):
only sweeps carry any side context at all — a `sweep_low` (low raided, close
back above) is labelled buy-side context and a `sweep_high` (high raided,
close back below) sell-side context, always with "not a buy/sell signal".
WATCH/HIGH/OK messages state explicitly `Direction: NONE` — proximity to a
swing or a wide spread says nothing about which way to trade. They also spell
out that HIGH/WATCH name the *risk* level: high risk means conditions are
thin/wide right now, the opposite of plentiful market liquidity — a naming
trap at least one user hit ("unless there's very high liquidity I might have
time to react?"). Reaction delay is unaffected by the level either way: it
comes from closed-bar evaluation, so a sweep is only known at that bar's
close, up to ~5 minutes after the wick printed inside it.

Read-only analysis. Liquidity proxies are reactive heuristics, not a signal
and not trade approval. No order is placed, modified, or closed anywhere.
"""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape

from . import consensus, consensus_alerts, liquidity, structure
from .notify import Telegram

KEEP = 30

EVENT_WATCH = "LIQUIDITY_WATCH"
EVENT_HIGH = "LIQUIDITY_HIGH"
EVENT_SWEEP = "LIQUIDITY_SWEEP"
EVENT_OK = "LIQUIDITY_OK"

ALL_EVENTS = frozenset({EVENT_WATCH, EVENT_HIGH, EVENT_SWEEP, EVENT_OK})
DEFAULT_EVENTS = frozenset({EVENT_WATCH, EVENT_HIGH, EVENT_SWEEP})

LEVEL_RANK = {"ok": 0, "watch": 1, "high": 2}

_HEADERS = {
    EVENT_WATCH: "👀 LIQUIDITY WATCH",
    EVENT_HIGH: "🚨 LIQUIDITY HIGH",
    EVENT_SWEEP: "🌊 NEW LIQUIDITY SWEEP",
    EVENT_OK: "✅ LIQUIDITY OK",
}


def parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    token = raw.strip().lower()
    if token in ("1", "true", "yes", "on"):
        return True
    if token in ("0", "false", "no", "off"):
        return False
    return default


def parse_events(raw: str | None,
                 default: frozenset[str] = DEFAULT_EVENTS) -> frozenset[str]:
    if raw is None or not raw.strip():
        return default
    token = raw.strip().upper()
    if token in ("ALL", "*"):
        return ALL_EVENTS
    if token in ("NONE", "OFF", "0"):
        return frozenset()
    parts = {item.strip().upper() for item in raw.split(",") if item.strip()}
    return frozenset(event for event in parts if event in ALL_EVENTS)


def sweep_key(sweep: dict) -> str:
    """Identity of a completed sweep: bar time + kind + raided level.

    Mirrors JS `sweepKey` in liquidity_beep.js, so a sweep that completed
    while the dashboard was closed is recognised exactly once.
    """
    if not isinstance(sweep, dict):
        return ""
    price = sweep.get("price")
    price_text = str(float(price)) if liquidity.is_finite(price) else ""
    return f"{sweep.get('time') or ''}|{sweep.get('kind') or ''}|{price_text}"


def new_sweeps(prev_model: dict | None, next_model: dict | None) -> list[dict]:
    """Sweeps present in `next_model` that were not in `prev_model` (JS twin)."""
    def keys(model):
        if not isinstance(model, dict):
            return set()
        return {key for key in (sweep_key(s) for s in model.get("sweeps") or []) if key}
    seen = keys(prev_model)
    sweeps = (next_model or {}).get("sweeps") or []
    return [s for s in sweeps if sweep_key(s) and sweep_key(s) not in seen]


def _money(value) -> str:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


DIRECTION_BUY_SIDE = "buy-side"
DIRECTION_SELL_SIDE = "sell-side"
DIRECTION_MIXED = "mixed"


def _direction_context(event: str, sweeps) -> str | None:
    """Side context for a sweep record, or None for non-sweep events.

    A low sweep (raid below a swing low, close back above) is a buy-side
    *reaction*; a high sweep (raid above a swing high, close back below) is
    sell-side. Both in one bar is mixed. Levels (watch/high/ok) have no
    direction at all — they describe conditions, not sides.
    """
    if event != EVENT_SWEEP:
        return None
    kinds = {s.get("kind") for s in (sweeps or []) if isinstance(s, dict)}
    if kinds == {"sweep_low"}:
        return DIRECTION_BUY_SIDE
    if kinds == {"sweep_high"}:
        return DIRECTION_SELL_SIDE
    if kinds & {"sweep_low", "sweep_high"}:
        return DIRECTION_MIXED
    return None


def _money3(value) -> str:
    try:
        return f"${float(value):.3f}"
    except (TypeError, ValueError):
        return "—"


def format_liquidity(record: dict, model: dict, stamp: str) -> str:
    """One HTML message for a liquidity transition. Pure formatting."""
    model = model if isinstance(model, dict) else {}
    metrics = model.get("metrics") or record.get("metrics") or {}
    flags = model.get("flags") or record.get("flags") or []
    event = str(record.get("event") or "")
    header = _HEADERS.get(event, "LIQUIDITY")
    level = str(model.get("level") or record.get("level") or "")
    prev_level = str(record.get("prev_level") or "")

    context = record.get("direction_context") or _direction_context(
        event, record.get("new_sweeps") or [])
    if event == EVENT_SWEEP and context in (DIRECTION_BUY_SIDE, DIRECTION_SELL_SIDE):
        header = f"{header} · {context.upper()}"
    lines = [f"<b>{header} · XAU/USD</b>"]
    if event == EVENT_OK:
        lines.append("Liquidity proxies are back to normal — no elevated flags"
                     + (f" (was {escape(prev_level.upper())})." if prev_level else "."))
    elif model.get("headline"):
        lines.append(escape(str(model["headline"])))

    if event == EVENT_SWEEP:
        if context == DIRECTION_BUY_SIDE:
            lines.append("Direction context: BUY-side — low swept and reclaimed "
                         "(buyers defended the low). Context only: NOT a buy "
                         "signal/instruction; needs confirmation elsewhere.")
        elif context == DIRECTION_SELL_SIDE:
            lines.append("Direction context: SELL-side — high swept and rejected "
                         "(sellers defended the high). Context only: NOT a sell "
                         "signal/instruction; needs confirmation elsewhere.")
        elif context == DIRECTION_MIXED:
            lines.append("Direction context: MIXED — both a high and a low were "
                         "swept; no single-side read. Not a trade instruction.")
    else:
        lines.append("Direction: NONE — conditions/risk warning only "
                     "(near a swing or a wide spread ≠ buy/sell). "
                     "Not a buy or sell signal.")
        if level in ("watch", "high"):
            lines.append(f"Note: {level.upper()} = risk level is {level} — "
                         "liquidity is thin/wide right now, NOT plentiful. "
                         "OK = no elevated flags (normal conditions).")

    if event == EVENT_SWEEP:
        for sweep in (record.get("new_sweeps") or [])[:3]:
            if not isinstance(sweep, dict):
                continue
            kind = str(sweep.get("kind") or "sweep")
            label = "high" if kind == "sweep_high" else "low" if kind == "sweep_low" else kind
            line = (f"Sweep: {escape(label)} level {_money(sweep.get('price'))} raided, "
                    f"wick {_money(sweep.get('extreme'))}, closed back inside")
            if sweep.get("time"):
                line += f" at {escape(str(sweep['time']))} UTC"
            lines.append(line)
            if sweep.get("detail"):
                lines.append(escape(str(sweep["detail"])))

    for flag in flags[:6]:
        if not isinstance(flag, dict):
            continue
        label = escape(str(flag.get("label") or flag.get("id") or "flag"))
        detail = str(flag.get("detail") or "")
        lines.append(f"• {label}" + (f" — {escape(detail)}" if detail else ""))
    if len(flags) > 6:
        lines.append(f"• …and {len(flags) - 6} more proxy flags")

    parts = []
    if liquidity.is_finite(metrics.get("spread")):
        text = f"Spread {_money3(metrics['spread'])}"
        if liquidity.is_finite(metrics.get("spread_atr")):
            text += f" ({float(metrics['spread_atr']):.2f}×ATR"
            if liquidity.is_finite(metrics.get("spread_ratio")):
                text += f", {float(metrics['spread_ratio']):.1f}× median"
            text += ")"
        parts.append(text)
    if liquidity.is_finite(metrics.get("rvol")):
        parts.append(f"Tick vol {float(metrics['rvol']):.2f}×")
    near = metrics.get("near_level")
    if isinstance(near, dict) and liquidity.is_finite(near.get("price")):
        parts.append(f"Near {escape(str(near.get('kind', 'swing')))} "
                     f"{_money(near['price'])}")
    if liquidity.is_finite(metrics.get("mid")):
        parts.append(f"Mid {_money(metrics['mid'])}")
    if parts:
        lines.append(" · ".join(parts))

    if event == EVENT_SWEEP and model.get("sweeps"):
        count = len(model["sweeps"])
        lines.append(f"{count} completed sweep{'s' if count != 1 else ''} on recent closed M5 bars.")
    lines.append("Liquidity proxies only — reactive heuristics from the live quote, "
                 "closed-bar spread/volume baseline and swing sweeps (no DOM, ticks "
                 "or news feed). Not a signal and not trade approval; no order "
                 "placed or modified. Verify spread and risk independently.")
    lines.append(f"<i>Sent {escape(str(stamp))} · M5 bar opened "
                 f"{escape(str(record.get('time') or model.get('time') or '—'))} UTC</i>")
    return "\n".join(line for line in lines if line)


class LiquidityAlerter:
    """Owns the live liquidity-proxy state and its Telegram pushes."""

    def __init__(self, telegram: Telegram | None = None, *,
                 enabled: bool = False, send: bool = True,
                 events: frozenset[str] | set[str] | None = None):
        self.tg = telegram or Telegram()
        self.enabled = bool(enabled)
        self.send_enabled = bool(send and enabled)
        self.events = (frozenset(DEFAULT_EVENTS) if events is None
                       else frozenset(events))
        self.prev: dict | None = None
        self.feed: list[dict] = []
        self.error: str | None = None
        self.dashboard: dict = liquidity.withheld_model(
            "Waiting for a live MT5 snapshot.")

    # ------------------------------------------------------------- control

    def reset(self, reason: str = "tracking reset") -> None:
        self.prev = None
        self.dashboard = liquidity.withheld_model(reason)

    def observe(self, bars: list[dict], status: dict, *,
                result: dict | None = None,
                structure_result: dict | None = None,
                timing_status: str | None = None) -> list[dict]:
        """Advance one closed bar; return the records this bar produced.

        The proxy state is always computed so the dashboard has something to
        show even when pushes are off; `enabled` only decides whether a
        transition is delivered. Missing consensus/structure inputs are
        computed from `bars`/`status`, exactly as the consensus alerter does.
        """
        try:
            if bars:
                index = len(bars) - 1
                if result is None:
                    result = consensus.analyze(
                        bars, index,
                        quote=consensus_alerts.quote_from_status(status or {}))
                if structure_result is None:
                    structure_result = structure.read(bars, index)
                if timing_status is None:
                    timing_status = (consensus.entry_timing(result, bars, status)
                                     .get("status", "") if result else "")
            model = liquidity.evaluate(bars, status or {}, result=result,
                                       structure_result=structure_result,
                                       timing_status=timing_status or "")
        except Exception as exc:                       # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self.reset("liquidity state failed; tracking reset")
            return []
        self.error = None
        self.dashboard = model

        if not model.get("fresh") or model.get("level") == "withheld":
            # Never push a stale-feed state, and never treat the next fresh
            # snapshot as a watched transition: re-baseline silently.
            self.prev = None
            return []
        if self.prev is None:
            # First fresh snapshot: baseline only, even if already HIGH or a
            # sweep is already on the recent bars.
            self.prev = model
            return []

        prev_model = self.prev
        self.prev = model
        records: list[dict] = []
        prev_rank = LEVEL_RANK.get(str(prev_model.get("level")), 0)
        next_rank = LEVEL_RANK.get(str(model.get("level")), 0)
        if next_rank > prev_rank:
            event = EVENT_HIGH if model["level"] == "high" else EVENT_WATCH
            records.append(self._emit(event, model, prev_model, []))
        elif next_rank == 0 and prev_rank > 0:
            records.append(self._emit(EVENT_OK, model, prev_model, []))
        fresh = new_sweeps(prev_model, model)
        if fresh:
            records.append(self._emit(EVENT_SWEEP, model, prev_model, fresh))
        return records

    # --------------------------------------------------------------- emit

    def _emit(self, event: str, model: dict, prev_model: dict,
              fresh_sweeps: list[dict]) -> dict:
        silent = event == EVENT_OK
        allowed = event in self.events
        blocked = (not self.enabled) or (not allowed)
        metrics = model.get("metrics") or {}
        price = metrics.get("mid") if liquidity.is_finite(metrics.get("mid")) \
            else model.get("price")
        record = {
            "event": event,
            "time": model.get("time"),
            "price": price,
            "side": None,
            "kind": f"liquidity {model.get('level')}",
            "direction_context": _direction_context(event, fresh_sweeps),
            "level": model.get("level"),
            "prev_level": prev_model.get("level"),
            "headline": model.get("headline"),
            "flags": list(model.get("flags") or []),
            "sweeps": list(model.get("sweeps") or []),
            "new_sweeps": list(fresh_sweeps),
            "metrics": dict(metrics),
        }
        text = format_liquidity(
            record, model, self.tg.stamp(datetime.now(timezone.utc)))
        sent = False
        if not blocked and self.send_enabled and self.tg.enabled:
            sent = self.tg.send(text, silent=silent)
        record.update({
            "text": text, "sent": sent, "silent": silent, "allowed": allowed,
            "blocked": blocked,
            "blocked_reason": ("alerts disabled (GOLD_LIQUIDITY_ALERTS)"
                               if not self.enabled
                               else "event not selected" if not allowed
                               else None),
        })
        self.feed.append(record)
        self.feed = self.feed[-KEEP:]
        return record

    # -------------------------------------------------------------- status

    def dashboard_status(self) -> dict:
        """The `/api/consensus` block: proxy state plus alert switches."""
        return {**self.dashboard,
                "alerts": {"enabled": self.enabled,
                           "send_enabled": self.send_enabled,
                           "events": sorted(self.events)}}

    def status(self) -> dict:
        return {"enabled": self.enabled, "send_enabled": self.send_enabled,
                "events": sorted(self.events), "error": self.error,
                "state": self.dashboard.get("level"),
                "dashboard": self.dashboard_status(),
                "feed": list(reversed(self.feed[-KEEP:]))}
