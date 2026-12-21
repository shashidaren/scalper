"""CHoCH state-change alerts for Telegram, and the dashboard payload.

Off by default, exactly like the zone and consensus alerts: nothing is sent
unless **all** of these are true.

1. `GOLD_CHOCH_ALERTS=1` (a `CHOCH_*` alert never sends otherwise),
2. `GOLD_LIVE_ALERTS=1` and working Telegram credentials,
3. the event is selected by `GOLD_CHOCH_TELEGRAM_EVENTS` (default
   `CHOCH_CONFIRMED,CHOCH_RETEST,CHOCH_INVALID`),
4. for `CHOCH_CONFIRMED` / `CHOCH_RETEST`, the setup is `alertable` — TP1 must
   clear `GOLD_CHOCH_MIN_R` (default 1.2R). A poor-R setup stays on the
   dashboard and is *not* pushed,
5. for `CHOCH_INVALID`, this setup already produced a pushed alert (no
   "invalid" message for something that was never announced).

Escalation is deliberately quiet: `CHOCH_POI_TOUCHED` and `CHOCH_SWEPT` are
silent (dashboard only unless explicitly selected), the confirmation and retest
buzz, and an invalidation buzzes only when it withdraws something that was
announced. One message per state per setup; the state machine itself guarantees
one evaluation per closed bar, so polling cannot spam.

Read-only analysis. No order is placed, modified, or closed anywhere in here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape

from . import choch
from .notify import Telegram

KEEP = 30
ALL_EVENTS = frozenset({choch.EVENT_POI, choch.EVENT_SWEPT,
                        choch.EVENT_CONFIRMED, choch.EVENT_RETEST,
                        choch.EVENT_INVALID})
DEFAULT_EVENTS = frozenset({choch.EVENT_CONFIRMED, choch.EVENT_RETEST,
                            choch.EVENT_INVALID})

STATE_LABEL = {
    choch.POI_TOUCHED: "POI TOUCHED",
    choch.SWEPT: "LIQUIDITY SWEPT",
    choch.CHOCH_CONFIRMED: "CHoCH CONFIRMED",
    choch.RETEST_ZONE: "RETEST ZONE",
    choch.INVALIDATED: "SETUP INVALID",
    choch.EXPIRED: "SETUP EXPIRED",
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


def parse_float(raw: str | None, default: float, lo: float, hi: float) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        return default
    if not (value == value) or value in (float("inf"), float("-inf")):
        return default
    return max(lo, min(hi, value))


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


def _money(value) -> str:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


def _checks_line(checks: dict) -> str:
    if not checks:
        return ""
    labels = (("location", "Location"), ("right_level", "Right level"),
              ("body_close", "Body close"), ("displacement", "Displacement"))
    return " · ".join(f"{name} {'✓' if checks.get(key) else '✗'}"
                      for key, name in labels)


def format_choch(record: dict, status: dict, stamp: str) -> str:
    """One HTML message for a state transition. Pure formatting."""
    state = str(record.get("state") or choch.IDLE)
    side = record.get("side")
    side_tag = "🟢 BUY" if side == "long" else "🔴 SELL" if side == "short" else "—"
    setup = status or {}
    zone = setup.get("entry_zone") or {}
    poi = setup.get("poi") or {}
    sweep = setup.get("sweep") or {}
    confirmation = setup.get("choch") or {}
    targets = setup.get("targets") or []
    label = STATE_LABEL.get(state, state)

    header = {"CHOCH_POI_TOUCHED": f"👀 {label}",
              "CHOCH_SWEPT": f"🌊 {label}",
              "CHOCH_CONFIRMED": f"🚨 {label}",
              "CHOCH_RETEST": f"🎯 {label}",
              "CHOCH_INVALID": f"❌ {label}"}.get(state, label)

    lines = [f"<b>{header} · {side_tag} · XAU/USD</b>"]
    if state == choch.INVALIDATED:
        lines.append(f"Reason: {escape(str(record.get('reason') or setup.get('reason') or 'setup withdrawn'))}")
        if setup.get("choch"):
            lines.append(f"Was tracking CHoCH at {_money(setup['choch'].get('level'))} "
                         f"after the sweep of {_money(sweep.get('extreme'))}")
        lines.append("Nothing was announced as an entry; this only withdraws the watch.")
    elif state == choch.EXPIRED:
        lines.append("Reason: the setup expired before a retest. No message was pending.")
    else:
        if poi:
            detail = f"{escape(str(poi.get('tf', '')))} {escape(str(poi.get('kind', '')))}"
            lines.append(f"POI: {detail} {_money(poi.get('lo'))}–{_money(poi.get('hi'))} "
                         f"({escape(str(poi.get('mitigation', 'intact')))}, "
                         f"{poi.get('age_bars', 0)} bars old)")
        if sweep:
            lines.append(f"Sweep: {escape(str(sweep.get('source', 'level')))} "
                         f"{_money(sweep.get('level'))} → wick "
                         f"{_money(sweep.get('extreme'))}, closed back inside")
        if confirmation:
            lines.append(f"CHoCH: body {float(confirmation.get('body_atr') or 0):.2f}× ATR "
                         f"closed beyond {_money(confirmation.get('level'))} "
                         f"({escape(str(confirmation.get('origin_kind', 'swing')))}, "
                         f"{confirmation.get('bars_after_sweep', 0)} bars after the sweep)")
        if zone:
            kind = "fresh FVG" if zone.get("kind") == "fvg" else "broken level"
            lines.append(f"Entry zone: {_money(zone.get('lo'))}–{_money(zone.get('hi'))} "
                         f"({kind}) · mid {_money(zone.get('mid'))} — reference only, not a fill")
        if setup.get("invalidation"):
            lines.append(f"Invalidation: {_money(setup['invalidation'].get('price'))} "
                         f"({escape(str(setup['invalidation'].get('basis', 'beyond the sweep'))).replace('ATR', '×ATR')})")
        if targets:
            parts = []
            for index, target in enumerate(targets[:3], start=1):
                parts.append(f"TP{index} {_money(target.get('price'))} "
                             f"({escape(str(target.get('basis', '')))}, "
                             f"{float(target.get('r') or 0):.2f}R)")
            lines.append(" · ".join(parts))
        if state == choch.RETEST_ZONE:
            lines.append(f"Price returned into the zone and closed back inside "
                         f"(retest {escape(str(zone.get('retest', 'held')))}).")
        if setup.get("missing"):
            lines.append("Still missing: " + "; ".join(escape(str(x)) for x in setup["missing"][:3]))
        checks = _checks_line(setup.get("checks") or {})
        if checks:
            lines.append(checks)

    if record.get("alertable") is False and state in (choch.CHOCH_CONFIRMED,
                                                      choch.RETEST_ZONE):
        lines.append(f"TP1 is under the {choch.MIN_R:.1f}R gate — shown for context, "
                     f"not pushed as a setup.")
    lines.append("Read-only state machine; not trade approval, not financial advice, "
                 "no order placed or modified. It is excluded from the 4-of-7 majority "
                 "and the entry-timing gate. Verify risk independently.")
    lines.append(f"<i>Sent {escape(str(stamp))} · M5 bar opened "
                 f"{escape(str(record.get('time') or '—'))} UTC</i>")
    return "\n".join(line for line in lines if line)


class ChochAlerter:
    """Owns the live CHoCH state machine and its Telegram pushes."""

    def __init__(self, telegram: Telegram | None = None, *,
                 enabled: bool = False, send: bool = True,
                 min_r: float = choch.MIN_R,
                 displacement: float = choch.DISPLACEMENT_STRONG,
                 events: frozenset[str] | set[str] | None = None):
        self.tg = telegram or Telegram()
        self.enabled = bool(enabled)
        self.send_enabled = bool(send and enabled)
        self.min_r = float(min_r)
        self.displacement = float(displacement)
        self.events = (frozenset(DEFAULT_EVENTS) if events is None
                       else frozenset(events))
        self.observer = choch.ChochObserver(min_r=self.min_r,
                                            displacement=self.displacement)
        self.feed: list[dict] = []
        self.alerted: set[str] = set()
        self._alerted_order: list[str] = []
        self.error: str | None = None
        self.dashboard: dict = choch._status(
            None, [], 0, reason="Waiting for a live MT5 snapshot.")

    # ------------------------------------------------------------- control

    def reset(self, reason: str = "tracking reset") -> None:
        self.observer.reset(reason)
        self.dashboard = choch._status(None, [], 0, reason=reason)
        self.alerted.clear()
        self._alerted_order.clear()

    def observe(self, bars: list[dict], index: int | None = None,
                *, poi_result: dict | None = None) -> list[dict]:
        """Advance one closed bar; return the records this bar produced.

        The state machine always runs so the dashboard has something to show
        even when pushes are off; `enabled` only decides whether a record is
        delivered. That way the card can be watched for a week before anyone
        turns the Telegram pushes on.
        """
        try:
            status, records = self.observer.observe(bars, index,
                                                    poi_result=poi_result)
        except Exception as exc:                       # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self.reset("state machine failed; tracking reset")
            return []
        self.dashboard = status
        return [self._emit(record, status) for record in records]

    # --------------------------------------------------------------- emit

    def _emit(self, record: dict, status: dict) -> dict:
        event = record["event"]
        silent = event in (choch.EVENT_POI, choch.EVENT_SWEPT)
        allowed = event in self.events
        # The R gate: a confirmed/retested setup whose first honest target pays
        # under MIN_R is displayed on the dashboard but never pushed.
        poor_r = (event in (choch.EVENT_CONFIRMED, choch.EVENT_RETEST)
                  and not record.get("alertable"))
        # Never announce an invalidation of something we never announced.
        quiet_invalid = (event == choch.EVENT_INVALID
                         and record.get("poi_id") not in self.alerted)
        blocked = (not self.enabled) or (not allowed) or poor_r or quiet_invalid
        text = format_choch(record, status, self.tg.stamp(datetime.now(timezone.utc)))
        sent = False
        if not blocked and self.send_enabled and self.tg.enabled:
            sent = self.tg.send(text, silent=silent)
        if sent and event in (choch.EVENT_CONFIRMED, choch.EVENT_RETEST):
            poi_id = str(record.get("poi_id") or "")
            if poi_id:
                if poi_id not in self.alerted:
                    self.alerted.add(poi_id)
                    self._alerted_order.append(poi_id)
                if len(self.alerted) > 256:
                    ordered = [k for k in self._alerted_order if k in self.alerted]
                    extras = sorted(self.alerted.difference(ordered))
                    kept = (extras + ordered)[-192:]
                    self._alerted_order = kept
                    self.alerted = set(kept)
        delivered = {**record, "text": text, "sent": sent, "silent": silent,
                     "allowed": allowed, "blocked": blocked,
                     "blocked_reason": ("alerts disabled (GOLD_CHOCH_ALERTS)"
                                        if not self.enabled
                                        else "event not selected" if not allowed
                                        else "TP1 under the R gate" if poor_r
                                        else "setup was never announced" if quiet_invalid
                                        else None)}
        self.feed.append(delivered)
        self.feed = self.feed[-KEEP:]
        return delivered

    # -------------------------------------------------------------- status

    def dashboard_status(self) -> dict:
        """The `/api/consensus` block: state machine plus alert switches."""
        return {**self.dashboard,
                "alerts": {"enabled": self.enabled,
                           "send_enabled": self.send_enabled,
                           "min_r": self.min_r,
                           "displacement_atr": self.displacement,
                           "events": sorted(self.events)}}

    def status(self) -> dict:
        return {"enabled": self.enabled, "send_enabled": self.send_enabled,
                "min_r": self.min_r, "displacement_atr": self.displacement,
                "events": sorted(self.events), "error": self.error,
                "state": self.dashboard.get("state"),
                "dashboard": self.dashboard_status(),
                "feed": list(reversed(self.feed[-KEEP:]))}
