"""Live MT5 alert monitor. No historical replay or restart catch-up alerts."""
import os
import queue
import threading
from datetime import datetime, timedelta, timezone

from . import alerts, live_guide, notify


class _MemoryAlerter(alerts.Alerter):
    # Live tracking is intentionally reset on restart: we cannot infer fills or
    # stop/target ordering while the bridge was offline.
    def _load(self):
        pass

    def _save(self):
        pass


class LiveAlerts:
    def __init__(self, balance, risk_pct):
        self.balance, self.risk_pct = balance, risk_pct
        # Load the private .env BEFORE reading the opt-in, so
        # GOLD_LIVE_ALERTS=1 in .env works the same as in the service
        # environment. Previously the opt-in was read first and a .env
        # value was silently ignored (Telegram() loads .env later).
        notify.load_env(notify.ENV_FILE)
        self.send_enabled = os.environ.get("GOLD_LIVE_ALERTS", "0") == "1"
        self.alerter = _MemoryAlerter(send=self.send_enabled)
        self.lock = threading.Lock()
        self.status_lock = threading.Lock()
        self.jobs = queue.Queue(maxsize=4)
        self.previous = None
        self.generation = 0
        self.error = None
        self.last_processed = None
        self._status_snapshot = self._build_status()
        self._worker_thread = threading.Thread(
            target=self._worker, daemon=True, name="live-zone-alerts")
        self._worker_thread.start()

    def _build_status(self):
        return {"telegram_enabled": self.send_enabled and self.alerter.tg.enabled,
                "telegram_opt_in": self.send_enabled,
                # Full Telegram status (token/chat presence, last error)
                # so a failed send is diagnosable from the API instead
                # of showing only "not sent" in the feed.
                "telegram": self.alerter.tg.status(),
                "last_processed": self.last_processed, "warning": self.error,
                "feed": list(reversed(self.alerter.feed[-15:]))}

    def _publish_status(self):
        snap = self._build_status()
        with self.status_lock:
            self._status_snapshot = snap

    def stop(self, timeout: float = 2.0):
        """Stop the background worker cleanly (safe to call multiple times)."""
        try:
            self.jobs.put_nowait(None)
        except queue.Full:
            self.generation += 1
            try:
                self.jobs.get_nowait()
                self.jobs.task_done()
            except queue.Empty:
                pass
            try:
                self.jobs.put_nowait(None)
            except queue.Full:
                pass
        if self._worker_thread.is_alive():
            self._worker_thread.join(timeout=timeout)

    def submit(self, bars, status):
        """Called in snapshot order under the Desk lock. First snapshot is baseline."""
        last = bars[-1]
        old = self.previous
        self.previous = last.copy()
        if old is None or last["time"] == old["time"]:
            return
        contiguous = (last["time"] - old["time"] == timedelta(minutes=5)
                      and len(bars) > 1 and bars[-2] == old)
        try:
            self.jobs.put_nowait((bars, status.copy(), not contiguous, self.generation))
        except queue.Full:
            # Do not advance through unknown bars or emit possibly stale alerts.
            self.generation += 1  # invalidate every queued job without blocking ingest
            self.previous = None

    def _worker(self):
        while True:
            item = self.jobs.get()
            if item is None:
                self.jobs.task_done()
                return
            bars, status, reset, generation = item
            try:
                with self.lock:
                    if generation != self.generation:
                        self.alerter.zones.clear()
                        self.alerter.mode = None
                        self.error = "Alert queue overflow; tracking reset."
                        self._publish_status()
                        continue
                    now = datetime.now(timezone.utc)
                    quote = datetime.fromisoformat(status["quote_time_utc"]).replace(tzinfo=timezone.utc)
                    bar_end = bars[-1]["time"].replace(tzinfo=timezone.utc) + timedelta(minutes=5)
                    if reset or not -60 <= (now - quote).total_seconds() <= 120 or not 0 <= (now - bar_end).total_seconds() <= live_guide.M5_MAX_CLOSED_AGE:
                        self.alerter.zones.clear()
                        self.alerter.mode = None
                        self.error = "Tracking reset after a gap or stale feed; waiting for a new bar."
                        self._publish_status()
                        continue
                    g = live_guide.compute(bars, status, self.balance, self.risk_pct)
                    if not g.get("ok"):
                        self.alerter.zones.clear()
                        self.alerter.mode = None
                        self.error = g.get("reason")
                        self._publish_status()
                        continue
                    # Run observe() without holding status_lock so HTTP status reads
                    # never stall behind Telegram network timeouts.
                    self.alerter.observe(bars, len(bars) - 1, g=g,
                                         balance=self.balance, risk_pct=self.risk_pct)
                    self.last_processed = bars[-1]["time"].isoformat()
                    self.error = None
                    self._publish_status()
            except Exception as exc:
                with self.lock:
                    self.alerter.zones.clear()
                    self.alerter.mode = None
                    self.error = f"Live alert processing failed: {type(exc).__name__}"
                    self._publish_status()
            finally:
                self.jobs.task_done()

    def status(self):
        # Always serve a snapshot protected only by status_lock so slow
        # Telegram HTTP requests inside _worker() cannot block /api/live_mt5
        # or /api/consensus responses.
        with self.status_lock:
            snap = self._status_snapshot
            return {**snap, "telegram": dict(snap["telegram"]), "feed": list(snap["feed"])}
