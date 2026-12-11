"""Read-only live GOLD trade-guide dashboard (standard library only).

  GET  /                 single live entry-timing and risk-guide dashboard
  GET  /api/consensus    live-only technical context, timing, and SL/TP guide
  GET  /api/mt5/status   bridge connection and quote/bar freshness
  POST /api/mt5/ingest   authenticated closed GOLD M5 bars and bid/ask quote
  GET  /health           liveness and bridge status

The dashboard never substitutes replay data for a missing MT5 feed and has no
trade execution endpoint. The old simulator remains an explicit legacy CLI
option only; automatic CSV backtests are disabled by default.
"""
from __future__ import annotations

import csv
import hmac
import io
import json
import math
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import alerts, consensus, entries, guide, levels, mt5_import, live_guide, live_alerts
from . import engine, risk_estimate

STATIC = Path(__file__).resolve().parent / "static"
ROOT = STATIC.parent.parent
CHANGELOG = ROOT / "CHANGELOG.md"
WINDOW = 320          # bars sent to the browser
EQUITY_MAX = 600      # downsampled equity points
RELOAD_EVERY = 30     # seconds between CSV mtime checks (hot-load new bars)


def build_info() -> dict:
    """Git commit + date of the code that is running (for the dashboard
    footer and /health) — falls back gracefully outside a checkout."""
    info = {"commit": "unknown", "commit_date": None,
            "started": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), "log", "-1", "--format=%h %cI"],
            capture_output=True, text=True, timeout=3)
        if out.returncode == 0 and out.stdout.strip():
            sha, date = out.stdout.strip().split(" ", 1)
            info.update(commit=sha, commit_date=date)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return info


def changelog_text() -> str:
    try:
        return CHANGELOG.read_text()
    except OSError:
        return "# Changelog\n\n(no CHANGELOG.md in this checkout)\n"


def _next_rth_events(now_utc: datetime) -> list[dict]:
    """Next RTH open/close events (NY time) as UTC ISO timestamps."""
    now_ny = now_utc.astimezone(levels.NY)
    out = []
    # Look ahead a few days to find next open/close.
    for day_offset in range(0, 8):
        day = (now_ny + timedelta(days=day_offset)).date()
        rth_open = datetime(day.year, day.month, day.day,
                            levels.RTH_OPEN // 60, levels.RTH_OPEN % 60,
                            tzinfo=levels.NY)
        rth_close = datetime(day.year, day.month, day.day,
                             levels.RTH_CLOSE // 60, levels.RTH_CLOSE % 60,
                             tzinfo=levels.NY)
        if rth_open.weekday() < 5 and rth_open > now_ny:
            out.append({"name": "RTH open (09:30 ET)", "at_utc": rth_open.astimezone(timezone.utc).isoformat()})
        if rth_close.weekday() < 5 and rth_close > now_ny:
            out.append({"name": "RTH close (17:00 ET)", "at_utc": rth_close.astimezone(timezone.utc).isoformat()})
        if len(out) >= 2:
            break
    out.sort(key=lambda e: e["at_utc"])
    return out[:2]


def _session_context(now_utc: datetime, bar_time: datetime | None, session_info: dict | None,
                     zone_open: dict | None) -> dict:
    now_ny = now_utc.astimezone(levels.NY)
    tod = now_ny.hour * 60 + now_ny.minute
    in_rth = levels.RTH_OPEN <= tod < levels.RTH_CLOSE and now_ny.weekday() < 5
    in_overnight = tod >= levels.ON_OPEN or tod < levels.RTH_OPEN
    session_label = "RTH (New York)" if in_rth else ("Overnight" if in_overnight else "Break (17:00–18:00 ET)")
    if now_ny.weekday() >= 5:
        session_label = "Weekend"
    events = _next_rth_events(now_utc)

    # Weekend flat warning (Fri 20:00 UTC -> Sun 22:00 UTC)
    weekend = None
    wd = now_utc.weekday()
    fri_flat = now_utc.replace(hour=20, minute=0, second=0, microsecond=0)
    # Find this week's Friday 20:00 UTC
    days_since_fri = (wd - 4) % 7
    this_fri = (now_utc - timedelta(days=days_since_fri)).replace(hour=20, minute=0, second=0, microsecond=0)
    if wd < 4 or (wd == 4 and now_utc < this_fri):
        weekend = {"name": "Weekend flat cutoff (Fri 20:00 UTC)", "at_utc": this_fri.isoformat()}
    elif wd == 4 and now_utc >= this_fri:
        weekend = {"name": "Weekend flat active (until Sun 22:00 UTC)", "at_utc": None, "active": True}
    elif wd == 5 or (wd == 6 and now_utc.hour < 22):
        weekend = {"name": "Weekend flat active (until Sun 22:00 UTC)", "at_utc": None, "active": True}

    ctx = {
        "now_utc": now_utc.isoformat(timespec="seconds"),
        "now_ny": now_ny.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "session_label": session_label,
        "in_rth": in_rth,
        "next_events": events,
        "weekend": weekend,
    }
    if session_info:
        ctx["session_high"] = session_info.get("high")
        ctx["session_low"] = session_info.get("low")
        ctx["session_name"] = session_info.get("name")
        ctx["session_date"] = session_info.get("date")
        ctx["session_bars"] = session_info.get("bars")
    if zone_open:
        ctx["rth_open_price"] = zone_open.get("open")
        ctx["open_location"] = zone_open.get("location")
        ctx["bars_into_rth"] = zone_open.get("bars_in")
        ctx["open_confirmation"] = zone_open.get("confirmation")
    if bar_time is not None:
        ctx["bar_time_utc"] = bar_time.isoformat()
        ctx["bar_age_seconds"] = round((now_utc.replace(tzinfo=None) - bar_time).total_seconds())
    return ctx


def _distance_row(label: str, ref_price: float | None, level_price: float | None, atr: float | None,
                  kind: str = "level") -> dict | None:
    if ref_price is None or level_price is None:
        return None
    dist = round(ref_price - level_price, 4)  # positive = reference price is above level
    row = {"label": label, "price": round(level_price, 4), "distance": dist,
           "distance_abs": round(abs(dist), 4),
           "position": "above" if dist > 0 else ("below" if dist < 0 else "at"),
           "kind": kind}
    if atr:
        row["distance_atr"] = round(dist / atr, 4)
        row["distance_abs_atr"] = round(abs(dist) / atr, 4)
    return row


def _distance_context(result: dict, zone_guide: dict | None, session_info: dict | None) -> dict:
    quote = result.get("quote") or {}
    bid = quote.get("bid")
    ask = quote.get("ask")
    mid = ((float(bid) + float(ask)) / 2) if bid is not None and ask is not None else None
    close = result.get("price")
    ref = mid if mid is not None else close
    atr = result.get("atr")
    out = {"reference_price": round(ref, 4) if ref is not None else None,
           "reference": "mid" if mid is not None else "close",
           "atr": atr}
    rows = []
    facts = result.get("facts") or {}

    vwap = facts.get("vwap")
    if vwap is not None and ref is not None:
        rows.append(_distance_row("Session VWAP", ref, float(vwap), atr, "vwap"))

    if zone_guide and zone_guide.get("ok"):
        prev = zone_guide.get("prev") or {}
        for name, key in (("Prev POC", "poc"), ("Prev VAH", "vah"), ("Prev VAL", "val")):
            if prev.get(key) is not None:
                rows.append(_distance_row(name, ref, float(prev[key]), atr, "prev_value"))
        dev = zone_guide.get("dev") or {}
        for name, key in (("Dev POC", "poc"), ("Dev VAH", "vah"), ("Dev VAL", "val")):
            if dev.get(key) is not None:
                rows.append(_distance_row(name, ref, float(dev[key]), atr, "dev_value"))

    if session_info and ref is not None:
        if session_info.get("high") is not None:
            rows.append(_distance_row("Session high", ref, float(session_info["high"]), atr, "session"))
        if session_info.get("low") is not None:
            rows.append(_distance_row("Session low", ref, float(session_info["low"]), atr, "session"))

    plan = result.get("levels") or {}
    if plan and ref is not None:
        for name, key in (("Plan entry", "entry"), ("Plan stop", "stop")):
            if plan.get(key) is not None:
                rows.append(_distance_row(name, ref, float(plan[key]), atr, "plan"))
        for i, t in enumerate(plan.get("targets") or [], 1):
            rows.append(_distance_row(f"Plan TP{i}", ref, float(t), atr, "plan"))

    out["levels"] = [r for r in rows if r]

    # Nearest armed zone distance (actionable for "too late?" question).
    nearest_zone = None
    if zone_guide and zone_guide.get("ok") and ref is not None:
        for z in zone_guide.get("zones") or []:
            if "invalid" in str(z.get("status", "")):
                continue
            lo, hi = float(z["lo"]), float(z["hi"])
            if ref < lo:
                dist = lo - ref          # price is below zone
                where = "zone_above"
            elif ref > hi:
                dist = ref - hi          # price is above zone
                where = "zone_below"
            else:
                dist = 0.0
                where = "inside"
            row = {
                "side": z.get("side"), "kind": z.get("kind"), "status": z.get("status"),
                "lo": lo, "hi": hi, "entry": z.get("entry"), "stop": z.get("stop"),
                "distance": round(dist, 4), "distance_atr": round(dist / atr, 4) if atr else None,
                "where": where, "action": z.get("action"), "guidance_state": z.get("guidance_state"),
                "ready": z.get("ready"), "tradeable": z.get("tradeable"),
            }
            if nearest_zone is None or row["distance"] < nearest_zone["distance"]:
                nearest_zone = row
    out["nearest_zone"] = nearest_zone

    # Spread vs risk context
    spread = None
    if bid is not None and ask is not None:
        spread = round(float(ask) - float(bid), 4)
    plan_risk = plan.get("risk") if plan else None
    out["spread"] = spread
    out["spread_vs_atr_pct"] = round(spread / atr * 100, 2) if spread is not None and atr else None
    out["spread_vs_plan_risk_pct"] = round(spread / float(plan_risk) * 100, 2) if spread is not None and plan_risk else None
    out["plan_risk"] = plan_risk
    return out


class Desk:
    """Shared bot state behind one lock."""

    def __init__(self, csv_path: str, balance: float, risk_pct: float,
                 autorun: bool = False):
        self.csv_path = csv_path
        self.sample_csv_path = csv_path
        self.bars = engine.load_bars(csv_path)
        self.feed = {"kind": "csv", "label": Path(csv_path).name,
                     "symbol": None, "timezone": None, "rows": len(self.bars)}
        self.live_bars: list[dict] = []
        self.live_m1_bars: list[dict] = []
        self.live_m1_error: str | None = None
        self.live_m1_watermark: datetime | None = None
        self.live_meta: dict | None = None
        self.live_risk_snapshot: dict | None = None
        self.lock = threading.Lock()
        self.speed = 4
        self.playing = False
        self.backtesting = False
        self.autorun = autorun
        self.info = build_info()
        self.data = {"mtime": self._mtime(), "last_reload": None,
                     "reloads": 0, "added": 0, "warning": None}
        self.alerter = alerts.Alerter()
        self.live_alerts = live_alerts.LiveAlerts(balance, risk_pct)
        self.build(balance, risk_pct)
        if autorun:
            self.control({"action": "backtest"})
            threading.Thread(target=self._watch_csv, daemon=True).start()

    # ---------------------------------------------------------- hot-load

    def _mtime(self) -> float:
        try:
            return os.stat(self.csv_path).st_mtime
        except OSError:
            return 0.0

    def reload_bars(self) -> dict:
        """Append bars that a data refresh added to the CSV, in place, so the
        running bot keeps trading on them — no restart, ledger untouched.
        History must be unchanged (same bars up to our last one); otherwise
        we refuse and say so, and a restart is needed."""
        try:
            # `now` makes the loader drop a whole-minute candle that is still
            # forming (a pre-fix refresh could have written one). CORRECTED
            # 2026-12-08: this was the only path into a live trade.
            fresh = engine.load_bars(self.csv_path)
        except (OSError, ValueError) as e:
            self.data["warning"] = f"could not read {self.csv_path}: {e}"
            return {"added": 0, "warning": self.data["warning"]}
        with self.lock:
            cur = self.bars
            n = len(cur)
            same = (len(fresh) >= n and n > 0
                    and fresh[0]["time"] == cur[0]["time"]
                    and fresh[n - 1]["time"] == cur[n - 1]["time"]
                    and fresh[n // 2]["time"] == cur[n // 2]["time"])
            if not same:
                self.data["warning"] = ("CSV history changed (not a pure append) — "
                                        "restart the engine to load it")
                return {"added": 0, "warning": self.data["warning"]}
            add = fresh[n:]
            if add:
                cur.extend(add)                 # broker.bars is this same list
                self.data.update(added=self.data["added"] + len(add),
                                 reloads=self.data["reloads"] + 1,
                                 last_reload=datetime.now(timezone.utc)
                                 .isoformat(timespec="seconds"),
                                 warning=None)
                self.broker.log.append({"time": add[-1]["time"].isoformat(),
                                        "text": f"DATA +{len(add)} new bar(s) "
                                                f"to {add[-1]['time']:%m-%d %H:%M}"})
            self.data["mtime"] = self._mtime()
        if add and self.autorun and not self.backtesting:
            self.control({"action": "backtest"})   # step through the new bars
        # zone alerts run on NEW closed bars only — never on historical replay
        for j in range(n, n + len(add)):
            try:
                self.alerter.observe(self.bars, j, balance=self.broker.balance0,
                                     risk_pct=self.broker.risk_pct)
            except Exception as e:              # alerts must never break data
                self.data["warning"] = f"alerts failed on bar {j}: {e}"
        return {"added": len(add), "warning": None}

    def _watch_csv(self) -> None:
        while True:
            time.sleep(RELOAD_EVERY)
            try:
                if self._mtime() != self.data["mtime"]:
                    self.reload_bars()
            except Exception as e:          # never let the watcher die
                self.data["warning"] = f"reload failed: {e}"

    def build(self, balance: float, risk_pct: float) -> None:
        self.broker = engine.Broker(self.bars, balance=balance,
                                    risk_pct=risk_pct)
        self.broker.step(1)          # show the first bar immediately

    # ---------------------------------------------------------- payload

    def state(self) -> dict:
        b = self.broker
        i = b.i
        lo = max(0, i - WINDOW + 1)
        bars = []
        for j in range(lo, i + 1):
            x = self.bars[j]
            d = {"t": x["time"].strftime("%m-%d %H:%M"), "o": x["open"],
                 "h": x["high"], "l": x["low"], "c": x["close"],
                 "v": x["volume"]}
            sigs = b.signals.get(j)
            if sigs:
                d["s"] = [{"k": s["kind"], "d": s["direction"],
                           "c": s["confidence"]} for s in sigs]
            bars.append(d)

        # signal cards: latest few in the window
        cards = []
        for j in range(i, max(lo - 1, entries.WARMUP), -1):
            for s in b.signals.get(j, []):
                cards.append({k: s[k] for k in
                              ("kind", "direction", "entry", "stop", "targets",
                               "rr", "confidence", "reasons", "time")})
            if len(cards) >= 4:
                break

        curve = b.equity_curve[-EQUITY_MAX:]
        pos = None
        if b.position:
            p = b.position
            live = p.realized_pnl + b.unrealized()
            pos = {"side": p.side, "qty": p.qty, "qty0": p.qty0,
                   "entry": p.entry, "stop": p.stop, "stop0": p.stop0,
                   "t1": p.t1, "t2": p.t2, "opened_at": p.opened_at,
                   "kind": p.kind, "note": p.note, "took_t1": p.took_t1,
                   "pnl": round(live, 2),
                   "r": round(live / p.risk_dollars, 2)
                   if p.risk_dollars else 0.0}

        prof = None
        if i >= 0:
            p = levels.profile(
                self.bars[max(0, i - entries.PROFILE_N + 1): i + 1])
            if p:
                vwap, _ = entries.session_vwap(self.bars, i)
                prof = {"poc": p["poc"], "vah": p["vah"], "val": p["val"],
                        "vwap": round(vwap, 2) if vwap else None}

        # suggested SL/TP for the manual buy/sell buttons (1.5 x ATR)
        suggest = None
        if i >= entries.ATR_N:
            atr = entries._atr(self.bars[max(0, i - entries.ATR_N): i + 1])
            if atr and b.price:
                d = 1.5 * atr
                suggest = {
                    "long": {"stop": round(b.price - d, 2),
                             "targets": [round(b.price + 1.5 * d, 2),
                                         round(b.price + 2.5 * d, 2)]},
                    "short": {"stop": round(b.price + d, 2),
                              "targets": [round(b.price - 1.5 * d, 2),
                                          round(b.price - 2.5 * d, 2)]},
                    "atr": round(atr, 2),
                }

        return {
            "bars": bars,
            "suggest": suggest,
            "idx": i,
            "total": len(self.bars),
            "clock": self.bars[i]["time"].isoformat() if i >= 0 else None,
            "price": b.price,
            "spread": round(self.bars[i]["spread"], 2) if i >= 0 else None,
            "signals": cards,
            "position": pos,
            "equity_curve": [[t, e] for t, e in curve],
            "stats": b.stats(),
            "trades": [{k: getattr(t, k) for k in
                        ("side", "qty", "entry", "exit", "pnl", "r",
                         "closed_at", "how", "kind", "legs")}
                       for t in b.trades[-60:]][::-1],
            "log": b.log[-30:][::-1],
            "profile": prof,
            "bot": {"blocked": b.blocked_reason(),
                    "day_pnl": round(b.day_pnl(), 2),
                    "trades_today": b.trades_today(),
                    # the trading day the limits are counted against: gold
                    # rolls at 22:00 UTC, not midnight (CORRECTED 2026-12-08)
                    "trading_day": engine.trading_day(self.bars[i]["time"])
                    if i >= 0 else None,
                    "day_roll_utc": f"{engine.TRADING_DAY_ROLL_HOUR:02d}:00"},
            "cfg": {"auto": b.auto, "threshold": b.threshold,
                    "risk_pct": b.risk_pct, "balance0": b.balance0,
                    "speed": self.speed, "playing": self.playing,
                    "backtesting": self.backtesting,
                    "autorun": self.autorun,
                    "csv": self.csv_path},
            "build": self.info,
            "data": self.data,
            "feed": self.feed,
        }

    def guide(self) -> dict:
        with self.lock:
            b = self.broker
            g = guide.compute(self.bars, b.i, balance=b.balance0,
                              risk_pct=b.risk_pct)
            g["build"] = self.info
            g["idx"] = b.i
            g["total"] = len(self.bars)
            return g

    def _live_status_unlocked(self) -> dict:
        configured = len(os.environ.get("GOLD_MT5_INGEST_TOKEN", "")) >= 32
        meta = self.live_meta
        if not meta:
            return {"configured": configured, "connected": False,
                    "active": False, "expected_symbol":
                    os.environ.get("GOLD_MT5_SYMBOL", "GOLD")}
        now = datetime.now(timezone.utc)
        received = datetime.fromisoformat(meta["received_at"])
        received_age = max(0, int((now - received).total_seconds()))
        last_bar = datetime.fromisoformat(meta["last_bar_utc"]).replace(tzinfo=timezone.utc)
        raw_bar_age = (now - (last_bar + timedelta(minutes=5))).total_seconds()
        bar_age = max(0, int(raw_bar_age))
        recent_gap = (len(self.live_bars) >= 2 and
                      levels.session_of(self.live_bars[-1]["time"]) == levels.session_of(self.live_bars[-2]["time"]) and
                      self.live_bars[-1]["time"] - self.live_bars[-2]["time"] != timedelta(minutes=5))
        quote_time = datetime.fromisoformat(meta["quote_time_utc"]).replace(tzinfo=timezone.utc)
        quote_age = int((now - quote_time).total_seconds())
        return {"configured": configured, "connected": received_age <= 120,
                "active": True, "symbol": meta["symbol"],
                "timeframe": meta["timeframe"], "bars": len(self.live_bars),
                "last_bar_utc": meta["last_bar_utc"],
                "received_at": meta["received_at"],
                "received_age_seconds": received_age,
                "bar_age_seconds": bar_age,
                "market_data_stale": raw_bar_age < 0 or raw_bar_age > live_guide.M5_MAX_CLOSED_AGE or recent_gap,
                "recent_bar_gap": recent_gap, "m5_max_closed_age_seconds": live_guide.M5_MAX_CLOSED_AGE,
                "point_size": meta["point_size"],
                "utc_offset_minutes": meta["utc_offset_minutes"],
                "quote_time_utc": meta["quote_time_utc"],
                "quote_age_seconds": quote_age,
                "quote_fresh": -60 <= quote_age <= 120,
                "bid": meta["bid"], "ask": meta["ask"],
                "spread": round(meta["ask"] - meta["bid"], 4)}

    def live_status(self) -> dict:
        with self.lock:
            return self._live_status_unlocked()

    @staticmethod
    def _parse_m1(rows, offset: int, point_size: float, now: datetime) -> list[dict]:
        """Validate optional closed M1 candles; never derive them from M5."""
        if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
            raise ValueError("M1 snapshot must contain 1–500 bars")
        by_time = {}
        for row in rows:
            try:
                stamp = (datetime.fromtimestamp(int(row["time_server_epoch"]), timezone.utc)
                         - timedelta(minutes=offset)).replace(tzinfo=None)
                o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
                volume, spread = float(row["tick_volume"]), float(row.get("spread_points", 0))
            except (TypeError, KeyError, ValueError, OverflowError, OSError):
                raise ValueError("M1 snapshot contains invalid fields") from None
            if not all(math.isfinite(x) for x in (o, h, l, c, volume, spread)) or min(o, h, l, c) <= 0:
                raise ValueError("M1 snapshot has non-finite or invalid prices")
            if h < max(o, c, l) or l > min(o, c, h) or volume < 0 or spread < 0:
                raise ValueError("M1 snapshot has inconsistent OHLC, volume or spread")
            if stamp.second or stamp.microsecond or stamp.replace(tzinfo=timezone.utc) + timedelta(minutes=1) > now:
                raise ValueError("M1 candle is unaligned or still forming")
            if stamp in by_time:
                raise ValueError("M1 snapshot contains duplicate timestamps")
            by_time[stamp] = {"time": stamp, "open": o, "high": h, "low": l,
                              "close": c, "volume": volume, "spread": spread * point_size}
        return [by_time[t] for t in sorted(by_time)]

    def _m1_status_unlocked(self, live_status: dict) -> dict:
        bars = self.live_m1_bars
        if not bars:
            return {"ready": False, "reason": self.live_m1_error or
                    "Waiting for M1 bars from the updated MT5 bridge."}
        last = bars[-1]["time"].replace(tzinfo=timezone.utc)
        age = int((datetime.now(timezone.utc) - (last + timedelta(minutes=1))).total_seconds())
        if not live_status.get("connected") or not live_status.get("quote_fresh") or age < 0 or age > 180:
            return {"ready": False, "reason": "M1 bars or quote are stale; waiting for a fresh snapshot.",
                    "last_bar_utc": bars[-1]["time"].isoformat(), "bar_age_seconds": age}
        recent = bars[-90:]
        gaps = sum(1 for a, b in zip(recent, recent[1:]) if b["time"] - a["time"] != timedelta(minutes=1))
        return {"ready": True, "bars": len(bars), "last_bar_utc": bars[-1]["time"].isoformat(),
                "bar_age_seconds": age, "gaps": gaps}

    @staticmethod
    def _parse_risk_snapshot(value: object) -> dict:
        """Validate optional read-only account/spec data; never accept identifiers."""
        if not isinstance(value, dict):
            raise ValueError("Invalid account/spec snapshot")
        try:
            currency = value["currency"]
            names = ("balance", "equity", "credit", "volume_min", "volume_max",
                     "volume_step", "tick_size", "buy_loss_per_tick_min_lot",
                     "sell_loss_per_tick_min_lot")
            data = {name: float(value[name]) for name in names}
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("Incomplete account/spec snapshot") from None
        if not isinstance(currency, str) or not currency.isascii() or not currency.isalnum() or not 1 <= len(currency) <= 12:
            raise ValueError("Invalid account currency")
        if not all(math.isfinite(v) and abs(v) <= 1e12 for v in data.values()):
            raise ValueError("Invalid account/spec values")
        if data["balance"] <= 0 or data["equity"] <= 0 or data["credit"] < 0:
            raise ValueError("Account funds unavailable")
        if not 0 < data["volume_min"] <= data["volume_max"] or not 0 < data["volume_step"] <= data["volume_min"]:
            raise ValueError("Invalid broker lot limits")
        if not 0 < data["tick_size"] <= 1000 or data["buy_loss_per_tick_min_lot"] <= 0 or data["sell_loss_per_tick_min_lot"] <= 0:
            raise ValueError("Broker loss calculation unavailable")
        return {"currency": currency, **data}

    def _account_risk_unlocked(self, live_status: dict) -> dict:
        if not self.live_risk_snapshot:
            return {"available": False, "reason": "Waiting for opt-in account and broker data from the updated MT5 bridge."}
        if (not live_status.get("connected") or not live_status.get("quote_fresh")
                or live_status.get("market_data_stale")
                or not 0 <= live_status.get("received_age_seconds", -1) <= 45
                or not 0 <= live_status.get("quote_age_seconds", -1) <= 45):
            return {"available": False, "reason": "Live account, quote or M5 feed is stale; estimates withheld."}
        # The dashboard GET API has no account authentication. Never expose
        # private account values here, even on a nominally private network.
        return {"available": True, "sizing_enabled": False,
                "reason": "Account data received; the public risk-verification gate remains closed."}

    def ingest_live_mt5(self, body: dict) -> dict:
        symbol = str(body.get("symbol") or "").strip()
        expected = os.environ.get("GOLD_MT5_SYMBOL", "GOLD").strip()
        if symbol != expected:
            raise ValueError(f"Unexpected MT5 symbol {symbol!r}; server expects {expected!r}")
        timeframe = str(body.get("timeframe") or "").upper()
        if timeframe != "M5":
            raise ValueError("Live consensus bridge accepts only M5 bars")
        try:
            offset = int(body["utc_offset_minutes"])
            point_size = float(body["point_size"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("Missing or invalid MT5 UTC offset / point size") from None
        if not -840 <= offset <= 840 or not math.isfinite(point_size) or not 0 < point_size <= 1:
            raise ValueError("MT5 UTC offset or point size is outside allowed bounds")
        try:
            quote_epoch = int(body["quote_server_epoch"])
            bid, ask = float(body["bid"]), float(body["ask"])
            quote_time = (datetime.fromtimestamp(quote_epoch, timezone.utc)
                          - timedelta(minutes=offset))
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            raise ValueError("Live snapshot must include a valid bid/ask quote and timestamp") from None
        if not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0 or ask < bid:
            raise ValueError("MT5 bid/ask quote is invalid")
        rows = body.get("bars")
        if not isinstance(rows, list) or not consensus.MIN_BARS <= len(rows) <= 1500:
            raise ValueError(f"Send between {consensus.MIN_BARS} and 1500 closed M5 bars")

        now = datetime.now(timezone.utc)
        by_time: dict[datetime, dict] = {}
        for n, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                raise ValueError(f"bar {n} is not an object")
            try:
                epoch = int(row["time_server_epoch"])
                stamp = (datetime.fromtimestamp(epoch, timezone.utc)
                         - timedelta(minutes=offset)).replace(tzinfo=None)
                o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
                volume = float(row["tick_volume"])
                spread_points = float(row.get("spread_points", 0))
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                raise ValueError(f"bar {n} has missing or invalid fields") from None
            if not all(math.isfinite(x) for x in (o, h, l, c, volume, spread_points)):
                raise ValueError(f"bar {n} contains a non-finite value")
            if min(o, h, l, c) <= 0 or h < max(o, c, l) or l > min(o, c, h):
                raise ValueError(f"bar {n} has inconsistent OHLC")
            if volume < 0 or spread_points < 0:
                raise ValueError(f"bar {n} has negative volume or spread")
            if stamp.second or stamp.minute % 5:
                raise ValueError(f"bar {n} is not aligned to a 5-minute timestamp")
            if stamp.replace(tzinfo=timezone.utc) + timedelta(minutes=5) > now + timedelta(minutes=2):
                raise ValueError(f"bar {n} is still forming or has a timezone offset error")
            if stamp in by_time:
                raise ValueError(f"duplicate MT5 bar timestamp {stamp.isoformat()}")
            by_time[stamp] = {"time": stamp, "open": o, "high": h,
                              "low": l, "close": c, "volume": volume,
                              "spread": spread_points * point_size}

        normalized = [by_time[t] for t in sorted(by_time)]
        m1, m1_error = [], None
        if "m1_bars" in body:
            try:
                m1 = self._parse_m1(body["m1_bars"], offset, point_size, now)
            except ValueError as exc:
                # An optional chart must never interrupt the established M5 feed.
                m1_error = str(exc)
        account_risk = None
        if "account_risk" in body:
            try:
                account_risk = self._parse_risk_snapshot(body["account_risk"])
            except ValueError:
                # An invalid optional risk snapshot must never interrupt M5.
                pass
        received = datetime.now(timezone.utc).isoformat(timespec="seconds")
        last_bar_utc = normalized[-1]["time"].isoformat()
        with self.lock:
            if self.live_bars and normalized[-1]["time"] < self.live_bars[-1]["time"]:
                raise ValueError("Older MT5 snapshot rejected; latest closed bar moved backwards")
            self.live_bars = normalized
            # Clear old account data on every snapshot when omitted or invalid.
            self.live_risk_snapshot = account_risk
            if m1 and self.live_m1_watermark and m1[-1]["time"] < self.live_m1_watermark:
                m1, m1_error = [], "M1 snapshot moved backwards; waiting for a fresh snapshot."
            if m1:
                self.live_m1_watermark = m1[-1]["time"]
            self.live_m1_bars, self.live_m1_error = m1, m1_error
            self.live_meta = {"symbol": symbol, "timeframe": timeframe,
                              "point_size": point_size,
                              "utc_offset_minutes": offset,
                              "received_at": received,
                              "last_bar_utc": last_bar_utc,
                              "quote_time_utc": quote_time.replace(tzinfo=None).isoformat(),
                              "bid": bid, "ask": ask}
            self.live_alerts.submit(normalized, self._live_status_unlocked())
            return {"ok": True, "symbol": symbol, "timeframe": timeframe,
                    "bars": len(normalized), "last_bar_utc": last_bar_utc,
                    "received_at": received}

    def consensus(self) -> dict:
        """Live-MT5-only analysis; never substitutes a CSV or replay bar."""
        with self.lock:
            live_status = self._live_status_unlocked()
            if not self.live_bars or not self.live_meta:
                timing = {"status": "NO TRADE", "side": None,
                          "reason": "Live MT5 feed is not connected.",
                          "gates": [
                              {"id": "feed", "label": "Live MT5 feed connected", "ok": False,
                               "detail": "Live MT5 feed is not connected; no replay substitute is used."},
                              {"id": "fresh", "label": "Quote and closed-bar feed fresh", "ok": None,
                               "detail": "Waiting for feed connection"},
                          ],
                          "context": {}}
                return {"ready": False,
                        "reason": "Waiting for authenticated live MT5 GOLD M5 data. Replay data is disabled on this dashboard.",
                        "votes": [], "feed": {"kind": "live_mt5", "label": "Live MT5",
                                                **live_status},
                        "live_status": live_status, "timing": timing,
                        "idx": None, "total": 0, "chart": [],
                        "session_context": _session_context(datetime.now(timezone.utc), None, None, None),
                        "build": self.info}
            bars = self.live_bars
            idx = len(bars) - 1
            quote = {"bid": self.live_meta["bid"], "ask": self.live_meta["ask"],
                     "point_size": self.live_meta["point_size"],
                     "time_utc": self.live_meta["quote_time_utc"]}
            result = consensus.analyze(bars, idx, quote=quote)
            result["idx"] = idx
            result["total"] = len(bars)
            result["build"] = self.info
            result["feed"] = {"kind": "live_mt5", "label": "Live MT5",
                              **live_status}
            result["live_status"] = live_status
            result["account_risk"] = self._account_risk_unlocked(live_status)
            result["timing"] = consensus.entry_timing(result, bars, live_status)
            result["zone_guide"] = live_guide.compute(bars, live_status,
                                                       self.broker.balance0, self.broker.risk_pct)
            m1_status = self._m1_status_unlocked(live_status)
            result["m1_status"] = m1_status
            result["chart_m1"] = [{"time": b["time"].isoformat(), "open": b["open"],
                                   "high": b["high"], "low": b["low"], "close": b["close"]}
                                  for b in self.live_m1_bars[-90:]] if m1_status["ready"] else []
            result["chart"] = [{"time": b["time"].isoformat(), "open": b["open"],
                                 "high": b["high"], "low": b["low"],
                                 "close": b["close"]} for b in bars[-90:]]
            key = levels.session_of(bars[-1]["time"])
            session_info = None
            if key:
                session_bars = [b for b in bars if levels.session_of(b["time"]) == key]
                point_text = f"{self.live_meta['point_size']:.8f}".rstrip("0").rstrip(".")
                price_digits = max(0, min(6, len(point_text.partition(".")[2])))
                session_info = {"name": key[0], "date": key[1].isoformat(),
                                     "bars": len(session_bars),
                                     "high": round(max(b["high"] for b in session_bars), price_digits),
                                     "low": round(min(b["low"] for b in session_bars), price_digits)}
                result["session"] = session_info
            zone_open = result["zone_guide"].get("open") if isinstance(result.get("zone_guide"), dict) else None
            result["session_context"] = _session_context(datetime.now(timezone.utc), bars[-1]["time"], session_info, zone_open)
            result["distances"] = _distance_context(result, result.get("zone_guide"), session_info)
            return result

    def private_risk_estimate(self) -> dict:
        """Compute from one locked snapshot; never expose account values publicly."""
        if os.environ.get("GOLD_RISK_BASIS") != "equity":
            return {"ok": False, "reason": "Explicit equity risk settings are not configured."}
        try:
            pct = float(os.environ["GOLD_RISK_PERCENT"])
        except (KeyError, ValueError, OverflowError):
            return {"ok": False, "reason": "Explicit risk percentage is not configured."}
        if not math.isfinite(pct) or not 0 < pct <= 5:
            return {"ok": False, "reason": "Risk percentage must be above 0 and at most 5."}
        with self.lock:
            status = self._live_status_unlocked()
            availability = self._account_risk_unlocked(status)
            if not availability.get("available"):
                return {"ok": False, "reason": availability["reason"]}
            quote = {"bid": self.live_meta["bid"], "ask": self.live_meta["ask"],
                     "point_size": self.live_meta["point_size"],
                     "time_utc": self.live_meta["quote_time_utc"]}
            analysis = consensus.analyze(self.live_bars, len(self.live_bars) - 1, quote=quote)
            plan = analysis.get("levels")
            if not plan or plan.get("side") not in ("long", "short"):
                return {"ok": False, "reason": "No directional reference stop is available."}
            side = plan["side"]
            entry = quote["ask"] if side == "long" else quote["bid"]
            result = risk_estimate.estimate(self.live_risk_snapshot, side, entry, plan["stop"], pct)
            if result.get("ok"):
                result.update(side=side, quote_time_utc=quote["time_utc"],
                              received_at=self.live_meta["received_at"],
                              disclaimer="Indicative only: one-tick broker estimate extrapolated to the stop; actual loss can exceed budget. Not trade approval.")
            return result

    @staticmethod
    def _mt5_payload(body: dict) -> tuple[dict, dict]:
        text = body.get("csv")
        if not isinstance(text, str):
            raise ValueError("Choose an MT5 CSV file first")
        symbol = str(body.get("symbol") or "").strip()
        if not symbol or len(symbol) > 40:
            raise ValueError("Enter the MT5 symbol exactly as shown by your broker (for example XAUUSD)")
        parsed = mt5_import.parse_export(
            text, timezone_name=str(body.get("timezone") or ""),
            point_size=body.get("point_size", 0.01))
        # Apply the same forming-candle guard as the running bot. All importer
        # timestamps are normalized to naive UTC before this check.
        from datetime import datetime, timezone
        bars = engine.drop_partial_tail(
            parsed["bars"], datetime.now(timezone.utc).replace(tzinfo=None))
        report = dict(parsed["report"])
        report.update(symbol=symbol, closed_bars=len(bars),
                      consensus_ready=len(bars) >= consensus.MIN_BARS,
                      last_closed=(bars[-1]["time"].isoformat() if bars else None))
        if len(bars) < consensus.MIN_BARS:
            report["warning"] = (f"Only {len(bars)} closed bars remain; consensus needs "
                                 f"at least {consensus.MIN_BARS} bars to warm up")
        return parsed, report

    def preview_mt5(self, body: dict) -> dict:
        _, report = self._mt5_payload(body)
        return {"ok": True, "report": report}

    def activate_mt5(self, body: dict) -> dict:
        parsed, report = self._mt5_payload(body)
        from datetime import datetime, timezone
        active_bars = engine.drop_partial_tail(
            parsed["bars"], datetime.now(timezone.utc).replace(tzinfo=None))
        if len(active_bars) < consensus.MIN_BARS:
            raise ValueError(f"Need at least {consensus.MIN_BARS} closed bars; found {len(active_bars)}")

        target = ROOT / "data" / "mt5_import.csv"
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(".csv.tmp")
        try:
            temp.write_text(parsed["csv_text"], encoding="utf-8", newline="")
            with self.lock:
                if self.backtesting:
                    raise ValueError("Wait for the current backtest to finish before switching data")
                # Keep the original source untouched; activation switches the
                # in-memory replay and preserves the normalized import beside it.
                os.replace(temp, target)
                self.csv_path = str(target)
                self.bars = active_bars
                old = self.broker
                self.build(old.balance0, old.risk_pct)
                self.broker.auto = old.auto
                self.broker.threshold = old.threshold
                self.alerter = alerts.Alerter()
                self.feed = {"kind": "mt5", "label": target.name,
                             "symbol": report["symbol"],
                             "timezone": report["timezone"],
                             "rows": len(active_bars),
                             "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "point_size": report["point_size"]}
                self.data.update(mtime=self._mtime(), last_reload=None,
                                 reloads=0, added=0, warning=None)
                idx = self.broker.i
            if self.autorun:
                self.control({"action": "backtest"})
            return {"ok": True, "feed": self.feed, "report": report,
                    "idx": idx, "backtesting": self.backtesting}
        finally:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass

    def restore_sample(self) -> dict:
        bars = engine.load_bars(self.sample_csv_path)
        if not bars:
            raise ValueError("Bundled sample data is empty")
        with self.lock:
            if self.backtesting:
                raise ValueError("Wait for the current backtest to finish before switching data")
            old = self.broker
            self.csv_path = self.sample_csv_path
            self.bars = bars
            self.build(old.balance0, old.risk_pct)
            self.broker.auto = old.auto
            self.broker.threshold = old.threshold
            self.alerter = alerts.Alerter()
            self.feed = {"kind": "csv", "label": Path(self.sample_csv_path).name,
                         "symbol": None, "timezone": None, "rows": len(bars)}
            self.data.update(mtime=self._mtime(), last_reload=None,
                             reloads=0, added=0, warning=None)
        if self.autorun:
            self.control({"action": "backtest"})
        return {"ok": True, "feed": self.feed, "backtesting": self.backtesting}

    def health(self) -> dict:
        return {"ok": True, "build": self.info,
                "live_mt5": self.live_status()}

    def export_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["side", "qty_oz", "entry", "exit", "pnl_usd", "r",
                    "opened_at", "closed_at", "how", "setup", "legs"])
        for t in self.broker.trades:
            w.writerow([t.side, t.qty, t.entry, t.exit, t.pnl, t.r,
                        t.opened_at, t.closed_at, t.how, t.kind, t.legs])
        return buf.getvalue()

    # ---------------------------------------------------------- actions

    def _run_backtest(self) -> None:
        try:
            while True:
                with self.lock:
                    if self.broker.i + 1 >= len(self.bars):
                        break
                    self.broker.step(200)
        finally:
            with self.lock:
                self.backtesting = False
                self.playing = False

    def control(self, body: dict) -> dict:
        with self.lock:
            action = body.get("action", "")
            value = body.get("value")
            if action == "step":
                self.broker.step(int(value or 1))
            elif action == "play":
                self.playing = True
            elif action == "pause":
                self.playing = False
            elif action == "speed":
                self.speed = max(1, min(60, int(value or 4)))
            elif action == "auto":
                self.broker.auto = bool(value)
            elif action == "risk":
                self.broker.risk_pct = max(0.1, min(5.0, float(value or 1.0)))
            elif action == "threshold":
                self.broker.threshold = max(40, min(92, int(value or 70)))
            elif action == "backtest":
                if not self.backtesting:
                    self.backtesting = True
                    self.playing = False
                    threading.Thread(target=self._run_backtest,
                                     daemon=True).start()
            elif action == "reset":
                bal = self.broker.balance0
                risk = self.broker.risk_pct
                auto = self.broker.auto
                thr = self.broker.threshold
                self.build(bal, risk)
                self.broker.auto = auto
                self.broker.threshold = thr
                self.playing = False
            return self.state()

    def order(self, body: dict) -> dict:
        with self.lock:
            if body.get("action") == "close":
                ev = self.broker.close()
            else:
                side = "long" if body.get("side") in ("buy", "long") else "short"
                stop = float(body["stop"])
                targets = body.get("targets")
                targets = [float(targets[0]), float(targets[1])] if targets else None
                ev = self.broker.open(side, stop, targets,
                                      kind=body.get("kind", "manual"),
                                      note=body.get("note", ""))
            errs = [e for e in ev if e.get("kind") == "error"]
            if errs:
                return {"error": errs[0]["text"]}
            return self.state()


class Handler(SimpleHTTPRequestHandler):
    desk: Desk = None  # type: ignore[assignment]

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _text(self, body: str, ctype: str = "text/plain; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            self._json(self.desk.health())
            return
        if path == "/api/consensus":
            self._json(self.desk.consensus())
            return
        if path == "/api/private-risk-estimate":
            expected = os.environ.get("GOLD_RISK_ACCESS_TOKEN", "")
            bridge_token = os.environ.get("GOLD_MT5_INGEST_TOKEN", "")
            if len(expected) < 32 or expected == bridge_token or not expected.isascii():
                self._json({"error": "Private risk access is not configured."}, 503)
                return
            scheme, _, supplied = self.headers.get("Authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not supplied.isascii() or not hmac.compare_digest(supplied, expected):
                self._json({"error": "Unauthorized private risk access."}, 401)
                return
            self._json(self.desk.private_risk_estimate())
            return
        if path == "/api/live-alerts":
            live = self.desk.live_status()
            status = self.desk.live_alerts.status()
            status["feed_fresh"] = bool(live.get("active") and live.get("connected")
                                        and live.get("quote_fresh") and not live.get("market_data_stale"))
            self._json(status)
            return
        if path == "/api/mt5/status":
            self._json(self.desk.live_status())
            return
        if path in ("/", "/index.html", "/consensus", "/guide"):
            self.path = "/consensus.html"
        if path in ("/api/changelog", "/changelog"):
            self._text(changelog_text(), "text/markdown; charset=utf-8")
            return
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/mt5/ingest":
            expected = os.environ.get("GOLD_MT5_INGEST_TOKEN", "")
            if len(expected) < 32:
                self._json({"error": "Live MT5 ingestion is disabled; configure a 32+ character GOLD_MT5_INGEST_TOKEN"}, 503)
                return
            scheme, _, supplied = self.headers.get("Authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(supplied, expected):
                self._json({"error": "Unauthorized MT5 bridge"}, 401)
                return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            max_body = 2 * 1024 * 1024 if path == "/api/mt5/ingest" else 22 * 1024 * 1024
            if n < 0 or n > max_body:
                self._json({"error": "Request exceeds the size limit"}, 413)
                return
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                self._json({"error": "Expected a JSON object"}, 400)
                return
        except (ValueError, json.JSONDecodeError):
            body = {}
        try:
            if path == "/api/mt5/ingest":
                self._json(self.desk.ingest_live_mt5(body))
            else:
                self.send_error(404)
        except (KeyError, ValueError, TypeError) as e:
            self._json({"error": str(e)})

    def log_message(self, fmt, *args):
        pass


def serve(host: str, port: int, csv_path: str, balance: float,
          risk_pct: float, autorun: bool = False) -> None:
    Handler.desk = Desk(csv_path, balance, risk_pct, autorun=autorun)
    handler = partial(Handler, directory=str(STATIC))
    httpd = ThreadingHTTPServer((host, port), handler)
    bridge = Handler.desk.live_status()["configured"]
    print(f"Gold live trade guide on http://{host}:{port}  "
          f"(read-only MT5 bridge {'configured' if bridge else 'disabled'}, "
          f"build {Handler.desk.info['commit']}, legacy simulator "
          f"{'enabled' if autorun else 'off'})", flush=True)
    httpd.serve_forever()
