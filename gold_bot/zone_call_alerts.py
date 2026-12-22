"""Telegram push when a /zones call reaches BUY NOW or SELL NOW.

A browser can only warn you while it is awake, so a locked phone misses the
banner. This reads every accepted MT5 snapshot on its own thread and sends one
message per call. Read-only: it places no orders.
"""
from __future__ import annotations

import html
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import consensus, live_guide, structure, zone_calls

SENT_FILE = (Path(__file__).resolve().parent.parent
             / "data" / "zone_call_alerts.json")
SENT_LIMIT = 200  # calls remembered, so a restart never sends one twice


def feed_fresh(status: dict) -> bool:
    return bool(status.get("active") and status.get("connected")
                and status.get("quote_fresh")
                and not status.get("market_data_stale"))


def read_calls(bars: list[dict], status: dict, guide: dict,
               config: zone_calls.ZoneCallConfig,
               memory: zone_calls.CallMemory) -> tuple[dict, dict]:
    """The /zones block for a fresh live snapshot, plus the consensus read."""
    idx = len(bars) - 1
    quote = {"bid": status.get("bid"), "ask": status.get("ask"),
             "point_size": status.get("point_size") or 0.01,
             "time_utc": status.get("quote_time_utc")}
    consensus_result = consensus.analyze(
        bars, idx, quote=quote if quote["bid"] is not None else None)
    block = zone_calls.evaluate(
        bars, idx, zone_guide=guide,
        structure_result=structure.read(bars, idx),
        consensus_result=consensus_result, feed_fresh=True,
        quote=quote, config=config, memory=memory)
    return block, consensus_result


def format_now(call: dict, status: dict, digits: int, stamp: str) -> str:
    long_side = call["side"] == "long"
    word = "BUY" if long_side else "SELL"
    plan = call["plan"]
    entry = plan["entry_range"]

    def price(value) -> str:
        return f"{float(value):.{digits}f}"

    return "\n".join([
        f"{'🟢' if long_side else '🔴'} <b>{word} NOW · XAUUSD</b>",
        "",
        f"{word} RANGE {price(entry['lo'])} – {price(entry['hi'])}",
        f"SL {price(plan['stop'])}",
        "TP " + " / ".join(price(t) for t in plan["targets"]),
        "",
        f"Bid {price(status['bid'])} · Ask {price(status['ask'])} · "
        f"{html.escape(str(call.get('kind') or 'zone'))}",
        f"<b>Check MT5 first.</b> {word.title()} only while the price is "
        "inside the range; otherwise skip it.",
        f"No order placed · {stamp}",
    ])


class ZoneCallAlerts:
    """One Telegram message per call, the first time it shows NOW."""

    def __init__(self, telegram, *, enabled: bool,
                 config: zone_calls.ZoneCallConfig,
                 memory: zone_calls.CallMemory,
                 balance: float, risk_pct: float,
                 path: Path | None = None) -> None:
        self.tg = telegram
        self.enabled = bool(enabled and config.enabled and telegram.enabled)
        self.config, self.memory = config, memory
        self.balance, self.risk_pct = balance, risk_pct
        self.path = Path(path or SENT_FILE)
        self.error: str | None = None
        self.sent = 0
        self.last_sent: str | None = None
        self.sent_ids = self._load() if self.enabled else []
        self._latest = None
        self._slot = threading.Lock()
        self._wake = threading.Event()
        self._stopping = False
        self._thread = None
        if self.enabled:
            self._thread = threading.Thread(
                target=self._run, daemon=True, name="zone-call-alerts")
            self._thread.start()

    def submit(self, bars: list[dict], status: dict) -> None:
        """Keep only the newest snapshot; never blocks ingestion."""
        if not self.enabled:
            return
        with self._slot:
            self._latest = (bars, status)
        self._wake.set()

    def _run(self) -> None:
        while True:
            self._wake.wait()
            with self._slot:
                self._wake.clear()
                item, self._latest = self._latest, None
            if self._stopping:
                return
            if item is None:
                continue
            try:
                self.check(*item)
            except Exception as exc:  # noqa: BLE001 — keep watching
                self.error = f"{type(exc).__name__}: {exc}"

    def check(self, bars: list[dict], status: dict) -> bool:
        """Send the headline call if it is NOW and has not been sent."""
        if not self.enabled or not bars or not feed_fresh(status):
            return False
        guide = live_guide.compute(bars, status, self.balance, self.risk_pct)
        block, _ = read_calls(bars, status, guide, self.config, self.memory)
        call = block.get("primary")
        if not call or not call.get("now") or call["id"] in self.sent_ids:
            return False
        text = format_now(call, status, block.get("digits", 2),
                          self.tg.stamp())
        if not self.tg.send(text):
            # Not marked as sent: the next snapshot retries while still NOW.
            self.error = self.tg.last_error or "Telegram did not accept it"
            return False
        self.error = None
        self.sent += 1
        self.last_sent = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.sent_ids = (self.sent_ids + [call["id"]])[-SENT_LIMIT:]
        self._save()
        return True

    def _load(self) -> list[str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [str(item) for item in data["sent"]][-SENT_LIMIT:]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.error = f"could not read {self.path.name}: {exc}"
            return []

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps({"sent": self.sent_ids}),
                            encoding="utf-8")
            temp.replace(self.path)
        except OSError as exc:
            self.error = f"could not save {self.path.name}: {exc}"

    def status(self) -> dict:
        return {"enabled": self.enabled, "sent": self.sent,
                "last_sent": self.last_sent, "last_error": self.error}

    def stop(self, timeout: float = 2.0) -> None:
        self._stopping = True
        self._wake.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
