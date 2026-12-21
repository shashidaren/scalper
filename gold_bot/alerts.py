"""Zone alerts: STALK -> TRIGGER -> (STOP | TARGET | INVALID | CANCEL).

Runs on every *new* closed bar (hot-loaded data, never on historical
replay), compares the trade guide's zones with what was announced before,
and emits a message on each transition:

  STALK    a new, armed zone within ALERT_REACH ATR of price — "stalk the
           pullback into lo–hi", with what is still missing (stretch vs
           EMA-20, distance, no-fly)
  TRIGGER  a previously stalked zone meets the guide’s closed-bar rejection
           and safety gates; the subsequent target/stop tracking is hypothetical
  STOP     a triggered zone's stop was traded through
  TARGET   a triggered zone reached TP1 (one message, then TP2 / TP3)
  INVALID  an armed zone lost its basis (price closed through the stop side,
           LVN burned, status flipped to invalid)
  CANCEL   the zone vanished from the guide (mode changed, no-fly, new day)
  MODE     the day's mode changed (e.g. trend-long -> trend-failed)

A zone that was stopped out or invalidated is BURNED for the rest of that
session (one shot per level per session — the second attempt is your
discretion, not an alert). State persists in data/alerts_state.json so a
restart does not re-announce everything.  Messages go to Telegram when configured and are always kept in
memory for the trade-guide page's alert feed.
"""
from __future__ import annotations

from html import escape
import json
from datetime import datetime
from pathlib import Path

from . import guide, structure
from .notify import Telegram

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "alerts_state.json"
ALERT_REACH_ATR = 4.0      # announce zones closer than this to price
KEEP = 60                  # alerts kept for the page
ALL_ZONE_EVENTS = frozenset({
    "STALK", "TRIGGER", "STOP", "TARGET", "INVALID", "CANCEL", "MODE", "ORDER_BLOCK",
})
# High-signal defaults for live Telegram pushes (dashboard feed keeps all events).
DEFAULT_LIVE_TELEGRAM_EVENTS = frozenset({"TRIGGER", "STOP", "TARGET", "INVALID"})


def parse_telegram_events(
    raw: str | None,
    default: frozenset[str] = DEFAULT_LIVE_TELEGRAM_EVENTS,
) -> frozenset[str]:
    """Parse GOLD_ZONE_TELEGRAM_EVENTS (comma-separated, ALL, or NONE)."""
    if raw is None or not raw.strip():
        return default
    token = raw.strip().upper()
    if token in ("ALL", "*"):
        return ALL_ZONE_EVENTS
    if token in ("NONE", "OFF", "0"):
        return frozenset()
    parts = {item.strip().upper() for item in raw.split(",") if item.strip()}
    return frozenset(ev for ev in parts if ev in ALL_ZONE_EVENTS)


MODE_LABEL = {
    "mean-reversion": "Fade the value edges", "trend-long": "Trend day UP",
    "trend-short": "Trend day DOWN", "trend-failed": "Gap trade failed — rotation",
    "failed-breakout": "Failed breakout — fade to POC", "wait": "Wait (30-min window)",
    "pre-market": "Pre-market", "unknown": "unknown",
}


def _money(x: float) -> str:
    return f"${x:,.2f}"


def _ob_sort_key(key: str) -> tuple[str, str, str]:
    """Sort order-block keys (`side|time|formed_at`) chronologically."""
    parts = key.split("|", 2)
    if len(parts) == 3:
        return (parts[2], parts[1], parts[0])
    return ("", "", key)


def zone_key(z: dict) -> str:
    """Identity of a zone = side + setup + the LEVEL it is built on. The
    entry edges move a little with ATR every bar; the level does not."""
    base = z["kind"].split(" (")[0]            # drop "(2 test)" counters
    return f"{z['side']}|{base}|{z.get('level', z['entry']):.1f}"


def format_zone(z: dict, g: dict, event: str, tg_stamp: str) -> str:
    long = z["side"] == "long"
    head = {"STALK": "👀 STALK", "TRIGGER": "🚨 REJECTION OBSERVED",
            "STOP": "🛑 STOPPED", "TARGET": "🎯 TARGET HIT",
            "INVALID": "❌ INVALID", "CANCEL": "⚪ CANCELLED"}[event]
    side = "🟢 BUY" if long else "🔴 SELL"
    lines = [f"<b>{head}</b> · {side} · {escape(str(z['kind']))} · XAU/USD",
             f"Entry zone {_money(z['lo'])}–{_money(z['hi'])} · SL {_money(z['stop'])} "
             f"· TP1 {_money(z['t1'])} ({z['rr1']:.1f}R, {escape(str(z.get('t1_source', 'unknown')))}) / "
             f"TP2 {_money(z['t2'])} ({z['rr2']:.1f}R, {escape(str(z.get('t2_source', 'unknown')))}) / "
             f"TP3 {_money(z['t3'])} ({z['rr3']:.1f}R, {escape(str(z.get('t3_source', 'unknown')))})",
             f"Last 5m close {_money(g['price'])} · {escape(str(z['order']))} · ATR {g['atr']:.2f} "
             f"· EMA(20) {g['ema20']:.2f} ({g['stretch_atr']:+.2f}×ATR)",
             f"Mode: {escape(str(MODE_LABEL.get(g['mode'], g['mode'])))} · value {escape(str(g['regime']['name']))}"]
    if event in ("STALK", "TRIGGER") and z.get("why"):
        lines.append("Why: " + "; ".join(escape(str(x)) for x in z["why"][:2]))
    if event == "STALK" and z.get("missing"):
        lines.append("Missing: " + " | ".join(escape(str(x)) for x in z["missing"]))
    if event == "TRIGGER":
        if g.get("risk_verified") is False:
            lines.append("Account and broker position sizing not verified. No order placed; calculate actual-fill risk separately.")
        else:
            lines.append(f"Illustrative midpoint size {z['size_oz']:.1f} oz · {_money(z['risk_usd'])} at risk · "
                         f"risk/oz {z['risk']:.2f}; reassess at actual fill. No order placed.")
        lines.append("Prior-value setup only; check live consensus, spread and quote separately.")
    elif event == "STALK" and g.get("risk_verified") is False:
        lines.append("Planning balance and broker position sizing are not verified; do not use as account risk.")
    if event == "INVALID":
        lines.append("Reason: " + escape(str(z.get("reason") or z["status"])))
    if event == "CANCEL":
        lines.append("Reason: " + escape(str(z.get("reason") or "zone no longer in the guide")))
    if event == "TARGET":
        lines.append(escape(str(z.get("reason") or "")))
    if event == "STOP":
        lines.append("Reason: hypothetical stop traded through; check your actual position separately")
    lines.append(f"<i>{escape(str(tg_stamp))}</i>")
    return "\n".join(x for x in lines if x)


class Alerter:
    def __init__(self, telegram: Telegram | None = None,
                 state_file: Path = STATE_FILE, send: bool = True,
                 telegram_events: set[str] | frozenset[str] | None = None):
        self.tg = telegram or Telegram()
        self.state_file = state_file
        self.send_enabled = send
        self.telegram_events = (
            None if telegram_events is None else frozenset(ev.upper() for ev in telegram_events)
        )
        self.zones: dict[str, dict] = {}       # key -> {state, zone, since}
        self.mode: str | None = None
        self.feed: list[dict] = []
        self.order_blocks: set[str] = set()
        self._load()

    # ------------------------------------------------------------ state

    def _load(self) -> None:
        try:
            d = json.loads(self.state_file.read_text())
            self.zones = d.get("zones", {})
            self.mode = d.get("mode")
            self.feed = d.get("feed", [])[-KEEP:]
            self.order_blocks = set(d.get("order_blocks", []))
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_name(f".{self.state_file.name}.tmp")
            tmp.write_text(json.dumps(
                {"zones": self.zones, "mode": self.mode, "feed": self.feed[-KEEP:],
                 "order_blocks": sorted(self.order_blocks)},
                indent=1, default=str))
            tmp.replace(self.state_file)
        except OSError:
            pass

    def _emit(self, event: str, text: str, z: dict | None, g: dict,
              *, send_telegram: bool = True) -> dict:
        rec = {"event": event, "time": g["time"], "price": g["price"],
               "side": z["side"] if z else None, "kind": z["kind"] if z else None,
               "lo": z["lo"] if z else None, "hi": z["hi"] if z else None,
               "entry": z.get("entry") if z else None,
               "stop": z.get("stop") if z else None,
               "t1": z.get("t1") if z else None,
               "t2": z.get("t2") if z else None,
               "t3": z.get("t3") if z else None,
               "risk": z.get("risk") if z else None,
               "text": text, "sent": False}
        allowed = (self.telegram_events is None or event in self.telegram_events)
        if self.send_enabled and self.tg.enabled and send_telegram and allowed:
            # Regime labels can flip several times in a session and are
            # descriptive context, not urgent trade events. Keep them in the
            # dashboard feed, but make them silent like STALK/CANCEL notices.
            rec["sent"] = self.tg.send(
                text, silent=event in ("STALK", "CANCEL", "MODE", "ORDER_BLOCK"))
        self.feed.append(rec)
        self.feed = self.feed[-KEEP:]
        return rec

    # ------------------------------------------------------------ logic

    def observe(self, bars: list[dict], i: int, g: dict | None = None,
                balance: float = 200.0, risk_pct: float = 1.0) -> list[dict]:
        """Evaluate bar i (must be a closed bar). Returns alerts emitted."""
        g = g or guide.compute(bars, i, balance=balance, risk_pct=risk_pct)
        out: list[dict] = []
        if not g.get("ok"):
            return out
        b = bars[i]

        # Order blocks are annotations from a newly confirmed structural break,
        # never zone-guide entries or trade triggers. Telegram delivery, when
        # opted in, is silent; the dashboard feed always records the notice.
        structural = structure.read(bars, i)
        for block in structural.get("order_blocks", []):
            if block.get("formed_index") != i:
                continue
            key = f"{block['side']}|{block['time']}|{block['formed_at']}"
            if key in self.order_blocks:
                continue
            self.order_blocks.add(key)
            if len(self.order_blocks) > 512:
                self.order_blocks = set(sorted(self.order_blocks, key=_ob_sort_key)[-384:])
            label = "Bullish" if block["side"] == "bullish" else "Bearish"
            ob_side = "long" if block["side"] == "bullish" else "short"
            message = (f"<b>📍 {label} order-block candidate · XAU/USD</b>\n"
                       f"Zone {_money(block['low'])}–{_money(block['high'])} · "
                       f"{escape(str(block['break_kind']).upper())} {escape(str(block['side']))} break · "
                       f"{block['displacement_atr']:.2f}× ATR displacement\n"
                       "Descriptive chart context only; not a trade signal or order.")
            rec = self._emit("ORDER_BLOCK", message,
                             {"side": ob_side, "kind": "order_block",
                              "lo": block["low"], "hi": block["high"]}, g)
            out.append(rec)
        stamp = self.tg.stamp(b["time"])
        atr = g["atr"]
        price = g["price"]

        # -- mode change ---------------------------------------------------
        if self.mode is not None and g["mode"] != self.mode:
            text = (f"<b>🔁 MODE</b> {escape(str(MODE_LABEL.get(self.mode, self.mode)))} → "
                    f"<b>{escape(str(MODE_LABEL.get(g['mode'], g['mode'])))}</b>\n"
                    + "\n".join("• " + escape(str(r)) for r in g["reasons"][:3])
                    + f"\nLast 5m close {_money(price)} · {escape(str(stamp))}")
            out.append(self._emit("MODE", text, None, g))
        self.mode = g["mode"]

        epoch = f"{g['session']['kind']} {g['session']['date']}"
        # a zone the account cannot size at the 0.1 oz floor is not an entry:
        # never announce it (CORRECTED 2026-12-08 — it used to say "Size 0.0 oz")
        current = {zone_key(z): z for z in g["zones"] if z.get("tradeable", True)}

        # -- zones we already track ------------------------------------------
        for key, st in list(self.zones.items()):
            state = st["state"]
            # a LIVE trade keeps the levels it was triggered with; only a
            # zone still being stalked follows the guide's latest edges
            z = (current.get(key) or st["zone"]) if state == "stalk" else st["zone"]
            long = z["side"] == "long"
            if state == "burned":
                if st.get("epoch") != epoch:
                    del self.zones[key]            # new session: level may be traded again
                continue
            if state == "stalk":
                announced = self.telegram_events is None or bool(st.get("tg_sent", False))
                if key not in current:
                    z = dict(z, reason="zone no longer in the guide "
                                       f"(mode now: {MODE_LABEL.get(g['mode'], g['mode'])})")
                    out.append(self._emit(
                        "CANCEL", format_zone(z, g, "CANCEL", stamp), z, g,
                        send_telegram=announced,
                    ))
                    del self.zones[key]
                    continue
                self.zones[key]["zone"] = z
                invalid = ("invalid" in z["status"] or "burned" in z["status"]
                           or (b["close"] < z["stop"] if long else b["close"] > z["stop"]))
                if invalid:
                    z = dict(z, reason=("closed through the stop" if
                                        ((b["close"] < z["stop"]) if long else (b["close"] > z["stop"]))
                                        else z["status"]))
                    out.append(self._emit(
                        "INVALID", format_zone(z, g, "INVALID", stamp), z, g,
                        send_telegram=announced,
                    ))
                    self.zones[key] = {"state": "burned", "zone": z, "epoch": epoch,
                                       "since": g["time"]}
                elif z.get("ready", False):
                    rec = self._emit("TRIGGER", format_zone(z, g, "TRIGGER", stamp), z, g)
                    out.append(rec)
                    st.update(state="live", zone=z, hit=0, since=g["time"],
                              tg_sent=bool(rec["sent"]))
            elif state == "live":
                stopped = (b["low"] <= z["stop"]) if long else (b["high"] >= z["stop"])
                if stopped:
                    out.append(self._emit("STOP", format_zone(z, g, "STOP", stamp), z, g))
                    self.zones[key] = {"state": "burned", "zone": z, "epoch": epoch,
                                       "since": g["time"]}
                    continue
                tps = [z["t1"], z["t2"], z["t3"]]
                hit = st.get("hit", 0)
                while hit < 3 and ((b["high"] >= tps[hit]) if long else (b["low"] <= tps[hit])):
                    hit += 1
                    zz = dict(z, reason=f"TP{hit} {_money(tps[hit - 1])} reached — "
                                        + ("first hypothetical target" if hit == 1
                                           else "second hypothetical target" if hit == 2
                                           else "final hypothetical target"))
                    out.append(self._emit("TARGET", format_zone(zz, g, "TARGET", stamp), zz, g))
                st["hit"] = hit
                if hit >= 3:
                    self.zones[key] = {"state": "burned", "zone": z, "epoch": epoch,
                                       "since": g["time"]}

        # -- new zones ------------------------------------------------------
        for key, z in current.items():
            if key in self.zones:
                continue
            armed = ("invalid" not in z["status"] and "burned" not in z["status"])
            near = abs(z["entry"] - price) <= ALERT_REACH_ATR * atr
            if armed and near:
                rec = self._emit("STALK", format_zone(z, g, "STALK", stamp), z, g)
                self.zones[key] = {"state": "stalk", "zone": z, "since": g["time"],
                                   "tg_sent": bool(rec["sent"])}
                out.append(rec)

        if out:
            self._save()
        return out

    def status(self) -> dict:
        return {"telegram": self.tg.status(),
                "tracking": [{"key": k, "state": v["state"], "since": v.get("since"),
                              "hit": v.get("hit", 0)}
                             for k, v in self.zones.items()],
                "mode": self.mode, "feed": self.feed[-KEEP:][::-1]}
