"""Read-only live GOLD trade-guide dashboard (standard library only).

  GET  /                 single live entry-timing and risk-guide dashboard
  GET  /zones            buy/sell zone-call lifecycle tab (pay attention -> NOW)
  GET  /simple           manual-guide tab (session window, key levels,
                         sweep trigger, read-only trade numbers)
  GET  /compare          another trader's zone drawn beside the app's
  GET  /range            the last hour's sideways range against the spread
  GET  /api/consensus    live-only technical context, timing, and SL/TP guide
                         (carries the `zone_calls` block the /zones tab reads)
  GET  /api/simple-guide live-only manual-guide model behind the /simple tab
  GET  /api/scalp-range  that range, or the visitor's own (lo, hi); not stored
  GET  /api/zone-compare one such zone, from the candles in memory; not stored
  GET  /api/mt5/status   bridge connection and quote/bar freshness
  POST /api/mt5/ingest   authenticated closed GOLD M5 bars and bid/ask quote
  GET  /health           liveness and bridge status

The dashboard never substitutes replay data for a missing MT5 feed and has no
trade execution endpoint. The old simulator remains an explicit legacy CLI
option only; automatic CSV backtests are disabled by default.
"""
from __future__ import annotations

import hmac
import json
import math
import os
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import (alerts, consensus, entries, journal, levels, live_guide,
               live_alerts, london_zone, new_high, scalp_range, simple_guide,
               structure, zone_calls,
               zone_compare)
from . import engine, risk_estimate
from .research_capture import ResearchCapture

STATIC = Path(__file__).resolve().parent / "static"
ROOT = STATIC.parent.parent
CHANGELOG = ROOT / "CHANGELOG.md"
WINDOW = 320          # bars sent to the browser
EQUITY_MAX = 600      # downsampled equity points
RELOAD_EVERY = 30     # seconds between CSV mtime checks (hot-load new bars)
MAX_PRICE = 1_000_000.0
MAX_VOLUME = 1e12
MAX_SPREAD_POINTS = 100_000.0
REJECT_SAVE_INTERVAL = 30.0
# Most closed M5 bars accepted per snapshot; same number in the EA. 4,000 (the
# EA default) hold 71+ complete H4 buckets, 5,000 hold 89+; 50 are needed.
MAX_LIVE_BARS = 5000


def _as_float(value: object) -> float:
    """Convert numeric input to float while rejecting booleans."""
    if isinstance(value, bool):
        raise ValueError("boolean is not a valid number")
    return float(value)  # type: ignore[arg-type]


def _as_int(value: object) -> int:
    """Convert integer input to int while rejecting booleans and fractional floats."""
    if isinstance(value, bool):
        raise ValueError("boolean is not a valid integer")
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError("non-integer float is not a valid integer")
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value)
    raise ValueError("invalid integer value")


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


def forming_bar(previous: dict | None, last_closed: datetime, m1: list[dict],
                when: datetime, bid: float) -> dict | None:
    """The M5 candle still open at `when`: closed M1 candles plus the bids seen.

    MT5 candles are bid candles and the bridge sends closed ones only. This one
    is for drawing; no zone, signal or journal entry reads it.
    """
    start = when.replace(minute=when.minute // 5 * 5, second=0, microsecond=0)
    if start <= last_closed:
        return None
    bar = (dict(previous) if previous and previous["time"] == start else
           {"time": start, "open": bid, "high": bid, "low": bid})
    inside = [b for b in m1 if b["time"] >= start]
    if inside and inside[0]["time"] == start:
        bar["open"] = inside[0]["open"]
    bar["high"] = max([bar["high"], bid] + [b["high"] for b in inside])
    bar["low"] = min([bar["low"], bid] + [b["low"] for b in inside])
    bar["close"] = bid
    return bar


class Desk:
    """Shared bot state behind one lock."""

    def __init__(self, csv_path: str, balance: float, risk_pct: float,
                 autorun: bool = False):
        self.csv_path = csv_path
        self.sample_csv_path = csv_path
        load_warning: str | None = None
        try:
            self.bars = engine.load_bars(csv_path)
        except (OSError, ValueError) as exc:
            self.bars = []
            load_warning = f"Could not load {csv_path}: {exc}"
        self.feed = {"kind": "csv", "label": Path(csv_path).name,
                     "symbol": None, "timezone": None, "rows": len(self.bars)}
        self.live_bars: list[dict] = []
        self.live_forming: dict | None = None
        self.live_m1_bars: list[dict] = []
        self.live_m1_error: str | None = None
        self.live_m1_watermark: datetime | None = None
        self.live_meta: dict | None = None
        self.live_risk_snapshot: dict | None = None
        self.lock = threading.Lock()
        self._watch_stop = threading.Event()
        self._watch_thread: threading.Thread | None = None
        self.speed = 4
        self.playing = False
        self.backtesting = False
        self.autorun = autorun
        self.info = build_info()
        self.data = {"mtime": self._mtime(), "last_reload": None,
                     "reloads": 0, "added": 0, "warning": load_warning}
        # Diagnostics only (timestamps/result, no prices or IDs): survives a
        # restart so "the snapshot went missing after reboot" can be answered
        # by looking at when the EA last reached the server rather than guessed.
        self.ingest_state_path = (Path(csv_path).resolve().parent
                                  / "mt5_ingest_state.json")
        self.ingest_state = self._load_ingest_state()
        self.journal_path = journal.JOURNAL_FILE
        self.research_capture = ResearchCapture(
            self.ingest_state_path.parent / "research_capture")
        # Research-only London-zone approximation: explicit config (session
        # window, kill switch) read once at startup. It is computed purely
        # per consensus request below — no worker, no Telegram, no votes.
        self.london_zone_config = london_zone.config_from_env()
        self.ingest_attempts = 0
        self.ingest_rejects = 0
        self._last_reject_save = 0.0
        self.alerter = alerts.Alerter()
        self.live_alerts = live_alerts.LiveAlerts(balance, risk_pct)
        self.zone_comparer = zone_compare.Comparer()
        self.build(balance, risk_pct)
        if autorun:
            self.control({"action": "backtest"})
            self._watch_thread = threading.Thread(target=self._watch_csv, daemon=True)
            self._watch_thread.start()

    def close(self) -> None:
        """Stop background threads cleanly."""
        self._watch_stop.set()
        if self._watch_thread and self._watch_thread.is_alive():
            self._watch_thread.join(timeout=2.0)
        if hasattr(self, "live_alerts"):
            self.live_alerts.stop()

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
            msg = f"could not read {self.csv_path}: {e}"
            with self.lock:
                self.data["warning"] = msg
            return {"added": 0, "warning": msg}
        with self.lock:
            cur = self.bars
            n = len(cur)
            same = (len(fresh) >= n and n > 0
                    and fresh[0]["time"] == cur[0]["time"]
                    and fresh[n - 1]["time"] == cur[n - 1]["time"]
                    and fresh[n // 2]["time"] == cur[n // 2]["time"])
            if not same:
                msg = ("CSV history changed (not a pure append) — "
                       "restart the engine to load it")
                self.data["warning"] = msg
                return {"added": 0, "warning": msg}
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
            bars_snapshot = list(cur) if add else []
            bal0, risk_pct = self.broker.balance0, self.broker.risk_pct
        if add and self.autorun and not self.backtesting:
            self.control({"action": "backtest"})   # step through the new bars
        # zone alerts run on NEW closed bars only — never on historical replay
        for j in range(n, n + len(add)):
            try:
                self.alerter.observe(bars_snapshot, j, balance=bal0,
                                     risk_pct=risk_pct)
            except Exception as e:              # alerts must never break data
                with self.lock:
                    self.data["warning"] = f"alerts failed on bar {j}: {e}"
        return {"added": len(add), "warning": None}

    def _watch_csv(self) -> None:
        while not self._watch_stop.wait(RELOAD_EVERY):
            try:
                if self._mtime() != self.data["mtime"]:
                    self.reload_bars()
            except Exception as e:          # never let the watcher die
                with self.lock:
                    self.data["warning"] = f"reload failed: {e}"

    def build(self, balance: float, risk_pct: float) -> None:
        trades_path = engine.TRADES_JSON if self.autorun else None
        self.broker = engine.Broker(self.bars, balance=balance,
                                    risk_pct=risk_pct, trades_path=trades_path)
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

    def _load_ingest_state(self) -> dict:
        """Persisted bridge diagnostics; never live data. Fails silent."""
        try:
            raw = json.loads(self.ingest_state_path.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        keep = ("last_accepted_at", "last_attempt_at", "last_result",
                "last_reason", "last_symbol", "last_bars", "last_bar_utc")
        return {k: raw[k] for k in keep if k in raw}

    def _save_ingest_state(self) -> None:
        try:
            self.ingest_state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.ingest_state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.ingest_state))
            tmp.replace(self.ingest_state_path)
        except OSError:
            pass                           # diagnostics must never break ingest

    def _record_ingest_unlocked(self, result: str, reason: str = "",
                                meta: dict | None = None,
                                bar_count: int | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        clean = " ".join(str(reason).split())[:120] if reason else ""
        prev_result = self.ingest_state.get("last_result")
        self.ingest_attempts += 1
        if result != "accepted":
            self.ingest_rejects += 1
        self.ingest_state.update(
            last_attempt_at=now, last_result=result, last_reason=clean)
        should_save = False
        if result == "accepted":
            m = meta or self.live_meta or {}
            self.ingest_state.update(
                last_accepted_at=now, last_reason="",
                last_symbol=m.get("symbol"),
                last_bars=bar_count if bar_count is not None else len(self.live_bars),
                last_bar_utc=m.get("last_bar_utc"))
            should_save = True
        else:
            now_mono = time.monotonic()
            last_save = getattr(self, "_last_reject_save", 0.0)
            if prev_result != "rejected" or (now_mono - last_save) >= REJECT_SAVE_INTERVAL:
                self._last_reject_save = now_mono
                should_save = True
        if should_save:
            self._save_ingest_state()

    def record_ingest(self, result: str, reason: str = "") -> None:
        """Record one accepted or rejected bridge attempt (no secrets stored)."""
        if not hasattr(self, "ingest_state"):
            return          # partial instance (tests) — nothing to record
        with self.lock:
            self._record_ingest_unlocked(result, reason)

    def _bridge_hint(self, configured: bool, connected: bool) -> str:
        """One actionable sentence for why the bridge is not delivering."""
        state = getattr(self, "ingest_state", {}) or {}
        started = (getattr(self, "info", {}) or {}).get("started")

        def age(iso: str | None) -> int | None:
            if not iso:
                return None
            try:
                return max(0, int((datetime.now(timezone.utc)
                                   - datetime.fromisoformat(iso)).total_seconds()))
            except (TypeError, ValueError):
                return None
        if not configured:
            return ("Live MT5 ingestion is disabled on this server: set "
                    "GOLD_MT5_INGEST_TOKEN (32+ chars) in the protected env "
                    "file, then restart the engine.")
        if connected:
            return ""
        reject_age = age(state.get("last_attempt_at")) \
            if state.get("last_result") == "rejected" else None
        accept_age = age(state.get("last_accepted_at"))
        if reject_age is not None and reject_age <= 900:
            return (f"Bridge snapshot rejected {reject_age}s ago: "
                    f"{state.get('last_reason') or 'invalid request'}. Check the "
                    "EA's bearer token, symbol and payload.")
        if accept_age is not None and started:
            started_age = age(started)
            if started_age is not None and accept_age > started_age:
                return (f"The server restarted {started_age}s ago and holds no "
                        f"snapshot yet; the last accepted one was {accept_age}s "
                        "ago. Waiting for GoldReadOnlyBridge to send again — "
                        "check MT5 is running with the EA attached and Algo "
                        "Trading enabled.")
        if accept_age is not None:
            return (f"No snapshot received in the last {accept_age}s; the EA "
                    "may have stopped (MT5 terminal closed, EA removed, or Algo "
                    "Trading off).")
        return ("No MT5 bridge snapshot has reached this server yet. Check the "
                "EA is attached to GOLD M5, Algo Trading is enabled, its "
                "endpoint points at this server, and the token matches.")

    def _live_status_unlocked(self) -> dict:
        configured = len(os.environ.get("GOLD_MT5_INGEST_TOKEN", "")) >= 32
        meta = self.live_meta
        if not meta:
            state = getattr(self, "ingest_state", {}) or {}
            return {"configured": configured, "connected": False,
                    "active": False, "snapshot_in_memory": False,
                    "server_started_at": self.info.get("started"),
                    "last_ingest_at": state.get("last_attempt_at"),
                    "last_ingest_result": state.get("last_result"),
                    "last_ingest_reason": state.get("last_reason") or "",
                    "last_accepted_at": state.get("last_accepted_at"),
                    "ingest_attempts_since_start": getattr(self, "ingest_attempts", 0),
                    "ingest_rejects_since_start": getattr(self, "ingest_rejects", 0),
                    "hint": self._bridge_hint(configured, False),
                    "research_capture": (self.research_capture.status()
                                         if hasattr(self, "research_capture")
                                         else {"enabled": False}),
                    "expected_symbol":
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
        connected = received_age <= 120
        state = getattr(self, "ingest_state", {}) or {}
        return {"configured": configured, "connected": connected,
                "active": True, "snapshot_in_memory": True,
                "server_started_at": (getattr(self, "info", {}) or {}).get("started"),
                "last_ingest_at": state.get("last_attempt_at") or meta["received_at"],
                "last_ingest_result": state.get("last_result") or "accepted",
                "last_ingest_reason": state.get("last_reason") or "",
                "last_accepted_at": state.get("last_accepted_at") or meta["received_at"],
                "ingest_attempts_since_start": getattr(self, "ingest_attempts", 0),
                "ingest_rejects_since_start": getattr(self, "ingest_rejects", 0),
                "hint": self._bridge_hint(configured, connected),
                "symbol": meta["symbol"],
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
                "spread": round(meta["ask"] - meta["bid"], 4),
                "research_capture": (self.research_capture.status()
                                     if hasattr(self, "research_capture")
                                     else {"enabled": False})}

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
            if not isinstance(row, dict):
                raise ValueError("M1 snapshot contains invalid fields")
            try:
                stamp = (datetime.fromtimestamp(_as_int(row["time_server_epoch"]), timezone.utc)
                         - timedelta(minutes=offset)).replace(tzinfo=None)
                o, h, l, c = (_as_float(row[k]) for k in ("open", "high", "low", "close"))
                volume = _as_float(row["tick_volume"])
                spread = _as_float(row.get("spread_points", 0))
            except (TypeError, KeyError, ValueError, OverflowError, OSError):
                raise ValueError("M1 snapshot contains invalid fields") from None
            if not all(math.isfinite(x) for x in (o, h, l, c, volume, spread)) or min(o, h, l, c) <= 0:
                raise ValueError("M1 snapshot has non-finite or invalid prices")
            if max(o, h, l, c) > MAX_PRICE or volume > MAX_VOLUME or spread > MAX_SPREAD_POINTS:
                raise ValueError("M1 snapshot values exceed allowed bounds")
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
            data = {name: _as_float(value[name]) for name in names}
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
            offset = _as_int(body["utc_offset_minutes"])
            point_size = _as_float(body["point_size"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("Missing or invalid MT5 UTC offset / point size") from None
        if not -840 <= offset <= 840 or not math.isfinite(point_size) or not 0 < point_size <= 1:
            raise ValueError("MT5 UTC offset or point size is outside allowed bounds")
        try:
            quote_epoch = _as_int(body["quote_server_epoch"])
            bid, ask = _as_float(body["bid"]), _as_float(body["ask"])
            quote_time = (datetime.fromtimestamp(quote_epoch, timezone.utc)
                          - timedelta(minutes=offset))
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            raise ValueError("Live snapshot must include a valid bid/ask quote and timestamp") from None
        if not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0 or ask < bid or ask > MAX_PRICE:
            raise ValueError("MT5 bid/ask quote is invalid")
        rows = body.get("bars")
        if not isinstance(rows, list) or not consensus.MIN_BARS <= len(rows) <= MAX_LIVE_BARS:
            raise ValueError(f"Send between {consensus.MIN_BARS} and {MAX_LIVE_BARS} closed M5 bars")

        now = datetime.now(timezone.utc)
        by_time: dict[datetime, dict] = {}
        for n, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                raise ValueError(f"bar {n} is not an object")
            try:
                epoch = _as_int(row["time_server_epoch"])
                stamp = (datetime.fromtimestamp(epoch, timezone.utc)
                         - timedelta(minutes=offset)).replace(tzinfo=None)
                o, h, l, c = (_as_float(row[k]) for k in ("open", "high", "low", "close"))
                volume = _as_float(row["tick_volume"])
                spread_points = _as_float(row.get("spread_points", 0))
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                raise ValueError(f"bar {n} has missing or invalid fields") from None
            if not all(math.isfinite(x) for x in (o, h, l, c, volume, spread_points)):
                raise ValueError(f"bar {n} contains a non-finite value")
            if min(o, h, l, c) <= 0 or h < max(o, c, l) or l > min(o, c, h):
                raise ValueError(f"bar {n} has inconsistent OHLC")
            if max(o, h, l, c) > MAX_PRICE:
                raise ValueError(f"bar {n} price exceeds allowed bound")
            if volume < 0 or spread_points < 0 or volume > MAX_VOLUME or spread_points > MAX_SPREAD_POINTS:
                raise ValueError(f"bar {n} has invalid volume or spread")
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
            self.live_forming = forming_bar(
                self.live_forming, normalized[-1]["time"], m1,
                quote_time.replace(tzinfo=None), bid)
            meta = {"symbol": symbol, "timeframe": timeframe,
                    "point_size": point_size,
                    "utc_offset_minutes": offset,
                    "received_at": received,
                    "last_bar_utc": last_bar_utc,
                    "quote_time_utc": quote_time.replace(tzinfo=None).isoformat(),
                    "bid": bid, "ask": ask}
            self.live_meta = meta
            self.research_capture.record(
                symbol=symbol,
                received_at=datetime.fromisoformat(received).replace(tzinfo=timezone.utc),
                quote_time=quote_time.replace(tzinfo=timezone.utc),
                bid=bid, ask=ask, bars=normalized)
            self.live_alerts.submit(normalized[-consensus.SIGNAL_BARS:],
                                    self._live_status_unlocked(), normalized)
            if hasattr(self, "ingest_state"):
                self._record_ingest_unlocked("accepted", meta=meta,
                                             bar_count=len(normalized))
        return {"ok": True, "symbol": symbol, "timeframe": timeframe,
                "bars": len(normalized), "last_bar_utc": last_bar_utc,
                "received_at": received}

    def consensus(self) -> dict:
        """Live-MT5-only analysis; never substitutes a CSV or replay bar."""
        with self.lock:
            live_status = self._live_status_unlocked()
            if not self.live_bars or not self.live_meta:
                return {"ready": False,
                        "reason": "Waiting for authenticated live MT5 GOLD M5 data. Replay data is disabled on this dashboard.",
                        "votes": [], "feed": {"kind": "live_mt5", "label": "Live MT5",
                                                **live_status},
                        "live_status": live_status, "timing": {
                            "status": "NO TRADE", "side": None,
                            "reason": "Live MT5 feed is not connected."},
                        "idx": None, "total": 0, "forming": None,
                        "chart": [], "chart_m1": [],
                        "chart_wide": [], "chart_flow": [], "chart_m1_flow": [],
                        # Read-only CHoCH lifecycle state: advances only on new
                        # closed bars in the alert worker, never in this request.
                        "choch": self.live_alerts.choch_status(),
                        "liquidity": self.live_alerts.liquidity_status(),
                        # Research-only London-zone block: fail-closed with no
                        # live MT5 bars (never substituted from replay/CSV).
                        "london_zone": london_zone.disabled_status(
                            getattr(self, "london_zone_config", None)
                            or london_zone.config_from_env(),
                            "Waiting for authenticated live MT5 GOLD M5 data."),
                        # Zone-call lifecycle tab: fail-closed with no live
                        # MT5 bars, exactly like the London-zone block.
                        "zone_calls": zone_calls.disabled_status(
                            self.live_alerts.zone_call_config,
                            "Waiting for authenticated live MT5 GOLD M5 data."),
                        # New five-day-high buy (frozen lead, not an edge):
                        # fail-closed with no live MT5 bars.
                        "new_high": new_high.disabled_status(
                            self.live_alerts.new_high_config,
                            "Waiting for authenticated live MT5 GOLD M5 data."),
                        "build": self.info}
            bars = self.live_bars[-consensus.SIGNAL_BARS:]
            m1_bars = list(self.live_m1_bars)
            forming = self.live_forming
            meta = dict(self.live_meta)
            account_risk = self._account_risk_unlocked(live_status)
            m1_status = self._m1_status_unlocked(live_status)
            bal0, risk_pct = self.broker.balance0, self.broker.risk_pct
            build = self.info

        # Run indicator, structure, and zone-guide math on copied snapshots
        # outside self.lock so ingest and status requests never stall.
        idx = len(bars) - 1
        quote = {"bid": meta["bid"], "ask": meta["ask"],
                 "point_size": meta["point_size"],
                 "time_utc": meta["quote_time_utc"]}
        result = consensus.analyze(bars, idx, quote=quote)
        result["idx"] = idx
        result["total"] = len(bars)
        result["build"] = build
        result["feed"] = {"kind": "live_mt5", "label": "Live MT5",
                          **live_status}
        result["live_status"] = live_status
        result["account_risk"] = account_risk
        result["timing"] = consensus.entry_timing(result, bars, live_status)
        # Descriptive closed-bar structure (BOS / CHoCH / sweeps / FVGs).
        # It is deliberately NOT part of the 7-vote majority or the entry
        # timing gate: it is unvalidated context for a human to read.
        result["structure"] = structure.read(bars, idx)
        # CHoCH reversal state machine. Descriptive/read-only: it is NOT part of
        # the 4-of-7 majority, the entry-timing gate, or any order path. Its
        # Telegram pushes are off unless GOLD_CHOCH_ALERTS=1.
        result["choch"] = self.live_alerts.choch_status()
        # Liquidity-proxy state, advanced only on new closed bars in the
        # alert worker (never in this request). The /chart card recomputes
        # the same model live from this payload; this block is the worker's
        # last bar-close state plus its Telegram switches (off unless
        # GOLD_LIQUIDITY_ALERTS=1). Additive: older clients ignore it.
        result["liquidity"] = self.live_alerts.liquidity_status()
        # Research-only London-zone approximation (docs/london-zone.md).
        # Pure closed-bar read over this same snapshot, reusing the structure
        # read above; withheld entirely when the feed is stale. It is NOT
        # part of the 7-vote majority, the entry-timing gate, journal, paper
        # or any Telegram path, and an error here must never break the
        # established dashboard — hence the fail-closed fallback.
        try:
            lz_feed_fresh = bool(
                live_status.get("active") and live_status.get("connected")
                and live_status.get("quote_fresh")
                and not live_status.get("market_data_stale"))
            result["london_zone"] = london_zone.evaluate(
                bars, idx,
                getattr(self, "london_zone_config", None)
                or london_zone.config_from_env(),
                feed_fresh=lz_feed_fresh,
                structure_result=result["structure"])
        except Exception as exc:  # noqa: BLE001 — research block only
            result["london_zone"] = london_zone.disabled_status(
                getattr(self, "london_zone_config", None)
                or london_zone.config_from_env(),
                f"London-zone research block unavailable "
                f"({type(exc).__name__}); existing dashboard unaffected.")
        # New five-day-high buy (frozen lead, not an edge): closed-bar read
        # over the same snapshot; withheld fail-closed when the feed is stale.
        # It is NOT part of the 7-vote majority, the entry-timing gate, the
        # zone-call lifecycle or any order path, and an error here must never
        # break the established dashboard — hence the fail-closed fallback.
        try:
            nh_feed_fresh = bool(
                live_status.get("active") and live_status.get("connected")
                and live_status.get("quote_fresh")
                and not live_status.get("market_data_stale"))
            # The frozen rule needs the last day plus five prior days of
            # history (~1,900 bars), so it is evaluated over the full bridge
            # window, not the 1,200-bar slice every other block uses.
            nh_bars = self.live_bars
            result["new_high"] = (new_high.evaluate(
                                    nh_bars, len(nh_bars) - 1,
                                    self.live_alerts.new_high_config)
                                  if nh_feed_fresh and len(nh_bars) > 1
                                  else new_high.disabled_status(
                                      self.live_alerts.new_high_config,
                                      "Feed not fresh; new-high block withheld."))
        except Exception as exc:  # noqa: BLE001 — research block only
            result["new_high"] = new_high.disabled_status(
                self.live_alerts.new_high_config,
                f"New-high block unavailable ({type(exc).__name__}); "
                "existing dashboard unaffected.")
        result["zone_guide"] = live_guide.compute(bars, live_status,
                                                  bal0, risk_pct)
        # Buy/sell zone calls for the /zones tab: the two-step lifecycle
        # (PAY ATTENTION -> IN ZONE -> BUY/SELL NOW) over the same snapshot.
        # Pure closed-bar read reusing the zone guide, the structure read
        # and this consensus result above; withheld when the feed is stale.
        # It is NOT part of the 7-vote majority or the entry-timing gate,
        # sends no Telegram, and an error here must never break the
        # established dashboard — hence the fail-closed fallback.
        try:
            zc_feed_fresh = bool(
                live_status.get("active") and live_status.get("connected")
                and live_status.get("quote_fresh")
                and not live_status.get("market_data_stale"))
            result["zone_calls"] = zone_calls.evaluate(
                bars, idx,
                zone_guide=result["zone_guide"],
                structure_result=result["structure"],
                consensus_result=result,
                feed_fresh=zc_feed_fresh,
                quote={"bid": meta["bid"], "ask": meta["ask"],
                       "point_size": meta["point_size"]},
                config=self.live_alerts.zone_call_config,
                memory=self.live_alerts.zone_call_memory)
        except Exception as exc:  # noqa: BLE001 — zone-call block only
            result["zone_calls"] = zone_calls.disabled_status(
                self.live_alerts.zone_call_config,
                f"Zone-call block unavailable ({type(exc).__name__}); "
                "existing dashboard unaffected.")
        result["m1_status"] = m1_status
        result["chart_m1"] = [{"time": b["time"].isoformat(), "open": b["open"],
                               "high": b["high"], "low": b["low"], "close": b["close"]}
                              for b in m1_bars[-90:]] if m1_status["ready"] else []
        result["chart"] = [{"time": b["time"].isoformat(), "open": b["open"],
                             "high": b["high"], "low": b["low"],
                             "close": b["close"]} for b in bars[-90:]]
        # Wider closed-bar window for the dedicated trade-chart tab; the
        # established 90-bar `chart` payload used by the guide stays as is.
        result["chart_wide"] = [{"time": b["time"].isoformat(), "open": b["open"],
                                  "high": b["high"], "low": b["low"],
                                  "close": b["close"]} for b in bars[-240:]]
        # The candle still open, for the /zones chart. Closed bars only above.
        result["forming"] = ({**forming, "time": forming["time"].isoformat()}
                             if forming and live_status["connected"]
                             and live_status["quote_fresh"] else None)
        # Additive tick-volume and bar-spread series (already sent by the
        # MT5 bridge) kept separate so existing chart OHLC shapes stay intact.
        result["chart_flow"] = [{"time": b["time"].isoformat(), "volume": b["volume"],
                                  "spread": round(b["spread"], 6)} for b in bars[-240:]]
        result["chart_m1_flow"] = [{"time": b["time"].isoformat(), "volume": b["volume"],
                                     "spread": round(b["spread"], 6)}
                                    for b in m1_bars[-90:]] if m1_status["ready"] else []
        key = levels.session_of(bars[-1]["time"])
        if key:
            session_bars = [b for b in bars if levels.session_of(b["time"]) == key]
            point_text = f"{meta['point_size']:.8f}".rstrip("0").rstrip(".")
            price_digits = max(0, min(6, len(point_text.partition(".")[2])))
            result["session"] = {"name": key[0], "date": key[1].isoformat(),
                                 "bars": len(session_bars),
                                 "high": round(max(b["high"] for b in session_bars), price_digits),
                                 "low": round(min(b["low"] for b in session_bars), price_digits)}
        return result

    def today(self, day: date | None = None, tz_offset_min: int = 0) -> dict:
        """Today's hypothetical journal trades for the /today tab (read-only)."""
        if day is None:
            shifted = datetime.now(timezone.utc) + timedelta(minutes=tz_offset_min)
            day = shifted.date()
        records = journal.Journal(enabled=False, send_telegram=False,
                                  path=self.journal_path)
        view = journal.today_view(records.opened, records.closed, day,
                                  tz_offset_min)
        view["journal_enabled"] = journal.journal_enabled_from_env()
        view["journal_exists"] = Path(self.journal_path).exists()
        view["signals"] = zone_calls.config_from_env().signals
        return view

    def _risk_percent_setting(self) -> float | None:
        """Explicit equity risk % for indicative lots, else None.

        Same gates as `private_risk_estimate`: the settings must be declared
        in the environment; nothing is inferred from the simulator balance.
        """
        if os.environ.get("GOLD_RISK_BASIS") != "equity":
            return None
        try:
            pct = float(os.environ["GOLD_RISK_PERCENT"])
        except (KeyError, ValueError, OverflowError):
            return None
        return pct if math.isfinite(pct) and 0 < pct <= 5 else None

    def compare_zone(self, note: str) -> dict:
        """Another trader's zone beside the app's, for the /compare tab. The
        note is answered and forgotten. ValueError says why it cannot be."""
        if not self.live_alerts.zone_call_config.enabled:
            raise ValueError(zone_calls.SWITCHED_OFF)
        with self.lock:
            bars = self.live_bars          # replaced, never changed, by ingest
        return self.zone_comparer.view(note, bars)

    def scalp_range(self, own: tuple[float, float] | None = None) -> dict:
        """The Scalp range tab: display only, read from closed M1 candles."""
        with self.lock:
            status = self._live_status_unlocked()
            m1 = self.live_m1_bars         # replaced, never changed, by ingest
            m1_status = self._m1_status_unlocked(status)
        return scalp_range.read(m1, status, m1_status, own)

    def simple_guide(self) -> dict:
        """Read-only manual-guide model for the /simple tab (live MT5 only)."""
        with self.lock:
            live_status = self._live_status_unlocked()
            if not self.live_bars or not self.live_meta:
                return {**simple_guide.disabled_status(
                    "Waiting for authenticated live MT5 GOLD M5 data. "
                    "Replay data is disabled on this dashboard."),
                    "feed": {"kind": "live_mt5", "label": "Live MT5",
                             **live_status},
                    "build": self.info}
            bars = list(self.live_bars)      # the full window: H4 needs it
            meta = dict(self.live_meta)
            risk_snapshot = (dict(self.live_risk_snapshot)
                             if self.live_risk_snapshot else None)
        quote = {"bid": meta["bid"], "ask": meta["ask"],
                 "point_size": meta["point_size"],
                 "time_utc": meta["quote_time_utc"]}
        try:
            result = simple_guide.evaluate(
                bars, live_status, quote=quote,
                risk_snapshot=risk_snapshot,
                risk_percent=self._risk_percent_setting())
        except Exception as exc:  # noqa: BLE001 — display block only
            result = simple_guide.disabled_status(
                f"Manual-guide model unavailable ({type(exc).__name__}); "
                "stand aside.")
        result["feed"] = {"kind": "live_mt5", "label": "Live MT5",
                          **live_status}
        result["build"] = self.info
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
            bars = self.live_bars[-consensus.SIGNAL_BARS:]
            meta = dict(self.live_meta)
            risk_snapshot = dict(self.live_risk_snapshot)
        quote = {"bid": meta["bid"], "ask": meta["ask"],
                 "point_size": meta["point_size"],
                 "time_utc": meta["quote_time_utc"]}
        analysis = consensus.analyze(bars, len(bars) - 1, quote=quote)
        plan = analysis.get("levels")
        if not plan or plan.get("side") not in ("long", "short"):
            return {"ok": False, "reason": "No directional reference stop is available."}
        side = plan["side"]
        entry = quote["ask"] if side == "long" else quote["bid"]
        result = risk_estimate.estimate(risk_snapshot, side, entry, plan["stop"], pct)
        if result.get("ok"):
            result.update(side=side, quote_time_utc=quote["time_utc"],
                          received_at=meta["received_at"],
                          disclaimer="Indicative only: one-tick broker estimate extrapolated to the stop; actual loss can exceed budget. Not trade approval.")
        return result

    def health(self) -> dict:
        return {"ok": True, "build": self.info,
                "live_mt5": self.live_status()}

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


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """HTTP server that stays quiet when a client disconnects early.

    Browsers and health-check probes routinely close the connection before
    the response finishes writing (tab closed, poll timed out, load-balancer
    probe). The default ``handle_error`` prints a full ``BrokenPipeError``
    traceback for each one, which floods ``out/engine.log`` with harmless
    noise. Suppress only the disconnect errors; everything else still
    prints via the default handler.
    """

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class Handler(SimpleHTTPRequestHandler):
    desk: Desk = None  # type: ignore[assignment]

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # Client went away mid-response; nothing useful to do.
            pass

    def _text(self, body: str, ctype: str = "text/plain; charset=utf-8") -> None:
        data = body.encode()
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            # Client went away mid-response; nothing useful to do.
            pass

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            self._json(self.desk.health())
            return
        if path == "/api/consensus":
            self._json(self.desk.consensus())
            return
        if path == "/api/simple-guide":
            self._json(self.desk.simple_guide())
            return
        if path == "/api/private-risk-estimate":
            expected = os.environ.get("GOLD_RISK_ACCESS_TOKEN", "")
            bridge_token = os.environ.get("GOLD_MT5_INGEST_TOKEN", "")
            if len(expected) < 32 or expected == bridge_token or not expected.isascii():
                self._json({"error": "Private risk access is not configured."}, 503)
                return
            scheme, _, supplied = self.headers.get("Authorization", "").partition(" ")
            if (scheme.lower() != "bearer"
                    or not expected.isascii()
                    or not supplied.isascii()
                    or not hmac.compare_digest(supplied, expected)):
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
        if path == "/api/today":
            query = parse_qs(urlparse(self.path).query)
            day_raw = (query.get("date") or [""])[0]
            try:
                day = date.fromisoformat(day_raw) if day_raw else None
            except ValueError:
                self._json({"error": "date must be YYYY-MM-DD"}, 400)
                return
            try:
                offset = int((query.get("offset") or ["0"])[0])
            except ValueError:
                offset = 0
            self._json(self.desk.today(day, max(-840, min(840, offset))))
            return
        if path == "/api/mt5/status":
            self._json(self.desk.live_status())
            return
        if path == "/api/zone-compare":
            note = (parse_qs(urlparse(self.path).query).get("note") or [""])[0]
            try:
                self._json(self.desk.compare_zone(note))
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
            return
        if path == "/api/scalp-range":
            query = parse_qs(urlparse(self.path).query)
            try:
                own = scalp_range.parse_range(*((query.get(k) or [""])[0]
                                                for k in ("lo", "hi")))
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
                return
            self._json(self.desk.scalp_range(own))
            return
        if path in ("/", "/index.html", "/consensus", "/guide", "/guide.html"):
            # The old standalone guide page is replay-backed and its API was
            # retired. Keep legacy bookmarks on the current live-only guide
            # and checklist rather than serving a broken/stale page.
            self.path = "/consensus.html"
        if path in ("/chart", "/chart.html"):
            self.path = "/trade_chart.html"
        if path in ("/zones", "/zones.html", "/calls", "/zone-calls"):
            self.path = "/zone_calls.html"
        if path in ("/today", "/today.html"):
            self.path = "/today.html"
        if path in ("/simple", "/simple.html", "/manual", "/manual-guide"):
            self.path = "/simple_guide.html"
        if path in ("/compare", "/compare.html"):
            self.path = "/zone_compare.html"
        if path in ("/range", "/scalp"):
            self.path = "/range.html"
        if path in ("/api/changelog", "/changelog"):
            self._text(changelog_text(), "text/markdown; charset=utf-8")
            return
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/api/mt5/ingest":
            self.send_error(404)
            return
        expected = os.environ.get("GOLD_MT5_INGEST_TOKEN", "")
        if len(expected) < 32:
            self.desk.record_ingest("rejected", "ingestion disabled: token not configured")
            self._json({"error": "Live MT5 ingestion is disabled; configure a 32+ character GOLD_MT5_INGEST_TOKEN"}, 503)
            return
        scheme, _, supplied = self.headers.get("Authorization", "").partition(" ")
        if (scheme.lower() != "bearer"
                or not expected.isascii()
                or not supplied.isascii()
                or not hmac.compare_digest(supplied, expected)):
            self.desk.record_ingest("rejected", "401 unauthorized bearer token")
            self._json({"error": "Unauthorized MT5 bridge"}, 401)
            return
        try:
            raw_len = self.headers.get("Content-Length")
            n = int(raw_len) if raw_len is not None and raw_len != "" else 0
        except ValueError:
            self.desk.record_ingest("rejected", "invalid Content-Length")
            self._json({"error": "Invalid Content-Length header"}, 400)
            return
        max_body = 2 * 1024 * 1024
        if n < 0 or n > max_body:
            self._json({"error": "Request exceeds the size limit"}, 413)
            return
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self.desk.record_ingest("rejected", "malformed JSON body")
            self._json({"error": "Malformed JSON body"}, 400)
            return
        if not isinstance(body, dict):
            self.desk.record_ingest("rejected", "JSON body is not an object")
            self._json({"error": "Expected a JSON object"}, 400)
            return
        try:
            self._json(self.desk.ingest_live_mt5(body))
        except (KeyError, ValueError, TypeError) as e:
            self.desk.record_ingest("rejected", str(e))
            self._json({"error": str(e)}, 400)

    def log_message(self, fmt, *args):
        pass


def serve(host: str, port: int, csv_path: str, balance: float,
          risk_pct: float, autorun: bool = False) -> None:
    desk = Desk(csv_path, balance, risk_pct, autorun=autorun)
    Handler.desk = desk
    handler = partial(Handler, directory=str(STATIC))
    httpd = QuietThreadingHTTPServer((host, port), handler)
    bridge = desk.live_status()["configured"]
    print(f"Gold live trade guide on http://{host}:{port}  "
          f"(read-only MT5 bridge {'configured' if bridge else 'disabled'}, "
          f"build {desk.info['commit']}, legacy simulator "
          f"{'enabled' if autorun else 'off'})", flush=True)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        desk.close()
