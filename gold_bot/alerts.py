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
  CHARACTER  the closed-bar market character changed (a CHoCH): the panel
           named "change of character" needs the same visibility as a zone
           rejection, so a human sees the transition as it prints

A zone that was stopped out or invalidated is BURNED for the rest of that
session (one shot per level per session — the second attempt is your
discretion, not an alert). State persists in data/alerts_state.json so a
restart does not re-announce everything.  Messages go to Telegram when configured and are always kept in
memory for the trade-guide page's alert feed.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from . import guide, structure
from .notify import Telegram

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "alerts_state.json"
ALERT_REACH_ATR = 4.0      # announce zones closer than this to price
KEEP = 60                  # alerts kept for the page
MODE_LABEL = {
    "mean-reversion": "Fade the value edges", "trend-long": "Trend day UP",
    "trend-short": "Trend day DOWN", "trend-failed": "Gap trade failed — rotation",
    "failed-breakout": "Failed breakout — fade to POC", "wait": "Wait (30-min window)",
    "pre-market": "Pre-market", "unknown": "unknown",
}


def _money(x: float) -> str:
    return f"${x:,.2f}"


def zone_key(z: dict) -> str:
    """Identity of a zone = side + setup + the LEVEL it is built on. The
    entry edges move a little with ATR every bar; the level does not."""
    base = z["kind"].split(" (")[0]            # drop "(2 test)" counters
    return f"{z['side']}|{base}|{z.get('level', z['entry']):.1f}"


CHARACTER_LABEL = {"bullish": "Bullish", "bearish": "Bearish",
                   "ranging": "Ranging"}
# Minimum spacing between two announced character changes. On M5 the
# character can flip every few bars; announcing each one is noise. A change
# that follows another within this many bars is treated as the same
# unsettled transition, not a new one.
CHARACTER_MIN_GAP_BARS = 20


def format_character(change: dict, g: dict, tg_stamp: str) -> str:
    """One message for a confirmed change of character (a CHoCH).

    The wording is deliberately careful: the character *changed*, which is a
    statement about closed bars. It does not say the new character will hold,
    and it never reads as an instruction to take the opposite side.
    """
    arrow = "▲" if change["direction"] == "up" else "▼"
    side = "above" if change["direction"] == "up" else "below"
    quality = ("with displacement (body ≥ 0.25 ATR)"
               if change.get("displacement") else
               "on a small body — weaker break, treat with more caution")
    return ("<b>🧭 CHARACTER CHANGE</b> "
            f"{CHARACTER_LABEL.get(change['from'], change['from'])} → "
            f"<b>{CHARACTER_LABEL.get(change['to'], change['to'])}</b> {arrow}\n"
            f"Closed {side} the {_money(change['level'])} swing {quality}.\n"
            f"Last 5m close {_money(g['price'])} · {tg_stamp}\n"
            "<i>Hypothesis about how price has been behaving — not a reversal "
            "signal, not a prediction that the new character holds, and no "
            "order is placed.</i>")


def format_zone(z: dict, g: dict, event: str, tg_stamp: str) -> str:
    long = z["side"] == "long"
    head = {"STALK": "👀 STALK", "TRIGGER": "🚨 REJECTION OBSERVED",
            "STOP": "🛑 STOPPED", "TARGET": "🎯 TARGET HIT",
            "INVALID": "❌ INVALID", "CANCEL": "⚪ CANCELLED"}[event]
    side = "🟢 BUY" if long else "🔴 SELL"
    lines = [f"<b>{head}</b> · {side} · {z['kind']} · XAU/USD",
             f"Entry zone {_money(z['lo'])}–{_money(z['hi'])} · SL {_money(z['stop'])} "
             f"· TP1 {_money(z['t1'])} ({z['rr1']:.1f}R, {z.get('t1_source', 'unknown')}) / "
             f"TP2 {_money(z['t2'])} ({z['rr2']:.1f}R, {z.get('t2_source', 'unknown')}) / "
             f"TP3 {_money(z['t3'])} ({z['rr3']:.1f}R, {z.get('t3_source', 'unknown')})",
             f"Last 5m close {_money(g['price'])} · {z['order']} · ATR {g['atr']:.2f} "
             f"· EMA(20) {g['ema20']:.2f} ({g['stretch_atr']:+.2f}×ATR)",
             f"Mode: {MODE_LABEL.get(g['mode'], g['mode'])} · value {g['regime']['name']}"]
    if event in ("STALK", "TRIGGER") and z.get("why"):
        lines.append("Why: " + "; ".join(z["why"][:2]))
    if event == "STALK" and z.get("missing"):
        lines.append("Missing: " + " | ".join(z["missing"]))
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
        lines.append("Reason: " + (z.get("reason") or z["status"]))
    if event == "CANCEL":
        lines.append("Reason: " + (z.get("reason") or "zone no longer in the guide"))
    if event == "TARGET":
        lines.append(z.get("reason") or "")
    if event == "STOP":
        lines.append("Reason: hypothetical stop traded through; check your actual position separately")
    lines.append(f"<i>{tg_stamp}</i>")
    return "\n".join(x for x in lines if x)


class Alerter:
    def __init__(self, telegram: Telegram | None = None,
                 state_file: Path = STATE_FILE, send: bool = True):
        self.tg = telegram or Telegram()
        self.state_file = state_file
        self.send_enabled = send
        self.zones: dict[str, dict] = {}       # key -> {state, zone, since}
        self.mode: str | None = None
        self.character: str | None = None      # last announced character
        self.character_index: int | None = None  # bar index of that change
        self.feed: list[dict] = []
        self._load()

    # ------------------------------------------------------------ state

    def _load(self) -> None:
        try:
            d = json.loads(self.state_file.read_text())
            self.zones = d.get("zones", {})
            self.mode = d.get("mode")
            self.character = d.get("character")
            self.character_index = d.get("character_index")
            self.feed = d.get("feed", [])[-KEEP:]
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(
                {"zones": self.zones, "mode": self.mode,
                 "character": self.character,
                 "character_index": self.character_index,
                 "feed": self.feed[-KEEP:]},
                indent=1, default=str))
        except OSError:
            pass

    def _emit(self, event: str, text: str, z: dict | None, g: dict) -> dict:
        bar_t = datetime.fromisoformat(g["time"])
        rec = {"event": event, "time": g["time"], "price": g["price"],
               "side": z["side"] if z else None, "kind": z["kind"] if z else None,
               "lo": z["lo"] if z else None, "hi": z["hi"] if z else None,
               "text": text, "sent": False}
        if self.send_enabled and self.tg.enabled:
            rec["sent"] = self.tg.send(text, silent=event in ("STALK", "CANCEL", "CHARACTER"))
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
        stamp = self.tg.stamp(b["time"])
        atr = g["atr"]
        price = g["price"]

        # -- mode change ---------------------------------------------------
        if self.mode is not None and g["mode"] != self.mode:
            text = (f"<b>🔁 MODE</b> {MODE_LABEL.get(self.mode, self.mode)} → "
                    f"<b>{MODE_LABEL.get(g['mode'], g['mode'])}</b>\n"
                    + "\n".join("• " + r for r in g["reasons"][:3])
                    + f"\nLast 5m close {_money(price)} · {stamp}")
            out.append(self._emit("MODE", text, None, g))
        self.mode = g["mode"]

        # -- change of character ---------------------------------------------
        # A CHoCH is the event the "change of character" panel is named for.
        # Announce it once, when it happens, so a human watching the live
        # feed sees the transition rather than only its aftermath.
        #
        # Only a *confirmed* change is announced: fresh, with displacement,
        # and not part of a chop sequence. On M5 the character ping-pongs
        # between bullish and bearish every few bars; announcing each of
        # those is noise, not information.
        st = structure.read(bars, i)
        if st.get("ready"):
            ch = st.get("character") or {}
            change = ch.get("last_change")
            if change is not None:
                if self.character is None:
                    # First read. If the change is happening on this very
                    # bar it is a real event and is announced; otherwise the
                    # baseline is the character *before* the change so the
                    # next change can still be announced when it happens.
                    if change.get("bars_ago") == 0 and ch.get("confirmed"):
                        text = format_character(change, g, stamp)
                        out.append(self._emit("CHARACTER", text, None, g))
                        self.character = change["to"]
                        self.character_index = i
                    else:
                        self.character = change["from"]
                elif (change.get("bars_ago") == 0 and ch.get("confirmed")
                      and change["to"] != self.character):
                    last_index = self.character_index
                    spaced = (last_index is None
                              or i - last_index >= CHARACTER_MIN_GAP_BARS)
                    if spaced:
                        text = format_character(change, g, stamp)
                        out.append(self._emit("CHARACTER", text, None, g))
                        self.character = change["to"]
                        self.character_index = i
                    else:
                        # Too soon after the last announced change: this is
                        # the same unsettled transition, not a new one.
                        self.character = change["to"]
                elif change["to"] != self.character and not ch.get("confirmed"):
                    # Track the character even when the change was not
                    # announced, so the next *confirmed* change is judged
                    # against what actually happened, not a stale baseline.
                    self.character = change["to"]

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
                if key not in current:
                    z = dict(z, reason="zone no longer in the guide "
                                       f"(mode now: {MODE_LABEL.get(g['mode'], g['mode'])})")
                    out.append(self._emit("CANCEL", format_zone(z, g, "CANCEL", stamp), z, g))
                    del self.zones[key]
                    continue
                self.zones[key]["zone"] = z
                invalid = ("invalid" in z["status"] or "burned" in z["status"]
                           or (b["close"] < z["stop"] if long else b["close"] > z["stop"]))
                if invalid:
                    z = dict(z, reason=("closed through the stop" if
                                        ((b["close"] < z["stop"]) if long else (b["close"] > z["stop"]))
                                        else z["status"]))
                    out.append(self._emit("INVALID", format_zone(z, g, "INVALID", stamp), z, g))
                    self.zones[key] = {"state": "burned", "zone": z, "epoch": epoch,
                                       "since": g["time"]}
                elif z.get("ready", False):
                    out.append(self._emit("TRIGGER", format_zone(z, g, "TRIGGER", stamp), z, g))
                    st.update(state="live", zone=z, hit=0, since=g["time"])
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
                self.zones[key] = {"state": "stalk", "zone": z, "since": g["time"]}
                out.append(self._emit("STALK", format_zone(z, g, "STALK", stamp), z, g))

        if out:
            self._save()
        return out

    def status(self) -> dict:
        return {"telegram": self.tg.status(),
                "tracking": [{"key": k, "state": v["state"], "since": v.get("since"),
                              "hit": v.get("hit", 0)}
                             for k, v in self.zones.items()],
                "mode": self.mode, "character": self.character,
                "feed": self.feed[-KEEP:][::-1]}
