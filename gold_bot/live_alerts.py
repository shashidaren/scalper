"""Live MT5 alert monitor. No historical replay or restart catch-up alerts."""
import os
import queue
import threading
from datetime import datetime, timedelta, timezone

from . import (alerts, choch, choch_alerts, consensus_alerts,
               liquidity_alerts, live_guide, notify, paper)
from .journal import Journal, journal_enabled_from_env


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
        zone_events = alerts.parse_telegram_events(
            os.environ.get("GOLD_ZONE_TELEGRAM_EVENTS")
        )
        self.alerter = _MemoryAlerter(
            send=self.send_enabled, telegram_events=zone_events
        )
        consensus_enabled = consensus_alerts.parse_bool(
            os.environ.get("GOLD_CONSENSUS_ALERTS"), True
        )
        consensus_min_votes = consensus_alerts.parse_int(
            os.environ.get("GOLD_CONSENSUS_MIN_VOTES"),
            consensus_alerts.DEFAULT_MIN_VOTES, 4, 7,
        )
        consensus_send_wait = consensus_alerts.parse_bool(
            os.environ.get("GOLD_CONSENSUS_SEND_WAIT"), False
        )
        consensus_soft_failure_bars = consensus_alerts.parse_int(
            os.environ.get("GOLD_CONSENSUS_SOFT_FAILURE_BARS"), 2, 1, 10
        )
        consensus_max_setup_bars = consensus_alerts.parse_int(
            os.environ.get("GOLD_CONSENSUS_MAX_SETUP_BARS"), 24, 1, 288
        )
        consensus_cooldown = consensus_alerts.parse_int(
            os.environ.get("GOLD_CONSENSUS_COOLDOWN_BARS"),
            consensus_alerts.DEFAULT_COOLDOWN_BARS, 0, 24,
        )
        choch_enabled = choch_alerts.parse_bool(
            os.environ.get("GOLD_CHOCH_ALERTS"), False
        )
        choch_min_r = choch_alerts.parse_float(
            os.environ.get("GOLD_CHOCH_MIN_R"), choch.MIN_R, 0.5, 5.0
        )
        choch_displacement = choch_alerts.parse_float(
            os.environ.get("GOLD_CHOCH_DISPLACEMENT_ATR"),
            choch.DISPLACEMENT_STRONG, 1.0, 2.0,
        )
        choch_events = choch_alerts.parse_events(
            os.environ.get("GOLD_CHOCH_TELEGRAM_EVENTS")
        )
        self.choch_alerter = choch_alerts.ChochAlerter(
            telegram=self.alerter.tg,
            enabled=choch_enabled,
            send=self.send_enabled and choch_enabled,
            min_r=choch_min_r,
            displacement=choch_displacement,
            events=choch_events,
        )
        liquidity_enabled = liquidity_alerts.parse_bool(
            os.environ.get("GOLD_LIQUIDITY_ALERTS"), False
        )
        liquidity_events = liquidity_alerts.parse_events(
            os.environ.get("GOLD_LIQUIDITY_TELEGRAM_EVENTS")
        )
        self.liquidity_alerter = liquidity_alerts.LiquidityAlerter(
            telegram=self.alerter.tg,
            enabled=liquidity_enabled,
            send=self.send_enabled and liquidity_enabled,
            events=liquidity_events,
        )
        self.consensus_alerter = consensus_alerts.ConsensusAlerter(
            telegram=self.alerter.tg,
            enabled=consensus_enabled,
            send=self.send_enabled and consensus_enabled,
            min_votes=consensus_min_votes,
            send_wait=consensus_send_wait,
            cooldown_bars=consensus_cooldown,
            soft_failure_bars=consensus_soft_failure_bars,
            max_setup_bars=consensus_max_setup_bars,
        )
        self.journal = Journal(
            telegram=self.alerter.tg,
            enabled=journal_enabled_from_env(),
            send_telegram=True,
        )
        # Persisted hypothetical signals are reconciled against the first
        # fresh MT5 history snapshot in submit(). If that history cannot
        # establish an outcome (gap/coverage), Journal.check_outcomes closes
        # them as unknown rather than guessing. Do not close them here before
        # the bridge has had a chance to provide its retained closed bars.
        self.paper = paper.PaperSimulator(enabled=os.environ.get("GOLD_PAPER", "0") == "1")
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

    def _combined_feed(self):
        combined = (list(self.alerter.feed[-15:])
                    + list(self.consensus_alerter.feed[-15:])
                    + list(self.choch_alerter.feed[-15:])
                    + list(self.liquidity_alerter.feed[-15:]))
        # Reverse first so equal-timestamp entries keep the most recent emission first.
        combined.reverse()
        combined.sort(key=lambda item: str(item.get("time") or ""), reverse=True)
        return combined[:15]

    def _build_status(self):
        return {"telegram_enabled": self.send_enabled and self.alerter.tg.enabled,
                "telegram_opt_in": self.send_enabled,
                # Full Telegram status (token/chat presence, last error)
                # so a failed send is diagnosable from the API instead
                # of showing only "not sent" in the feed.
                "telegram": self.alerter.tg.status(),
                "zone_telegram_events": (
                    sorted(self.alerter.telegram_events)
                    if self.alerter.telegram_events is not None else "ALL"
                ),
                "consensus": self.consensus_alerter.status(),
                "choch": self.choch_alerter.status(),
                "liquidity": self.liquidity_alerter.status(),
                "journal": self.journal.status(),
                "paper": self.paper.status(),
                "last_processed": self.last_processed, "warning": self.error,
                "feed": self._combined_feed()}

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
        new_bar = old is not None and last["time"] != old["time"]
        # On the first post-restart snapshot, reconcile persisted hypothetical
        # journal entries against the bridge's closed-bar history even though
        # this snapshot is only a baseline for alert generation.
        journal_recovery = old is None and bool(self.journal.open_trades)
        if not new_bar and not self.paper.enabled and not journal_recovery:
            return
        contiguous = (not new_bar or (last["time"] - old["time"] == timedelta(minutes=5)
                      and len(bars) > 1 and bars[-2] == old))
        try:
            self.jobs.put_nowait((bars, status.copy(), not contiguous, self.generation, new_bar))
        except queue.Full:
            # Do not advance through unknown bars or emit possibly stale alerts.
            self.generation += 1  # invalidate every queued job without blocking ingest
            self.previous = None

    def _paper_call(self, method, *args):
        try:
            getattr(self.paper, method)(*args)
        except Exception:
            # Paper persistence must not interrupt or alter live guidance.
            self.paper.fail()

    def _worker(self):
        while True:
            item = self.jobs.get()
            if item is None:
                self.jobs.task_done()
                return
            bars, status, reset, generation, new_bar = item
            try:
                with self.lock:
                    if generation != self.generation:
                        self.alerter.zones.clear()
                        self.alerter.mode = None
                        self.consensus_alerter.reset()
                        self.choch_alerter.reset("Alert queue overflow; tracking reset.")
                        self.liquidity_alerter.reset("Alert queue overflow; tracking reset.")
                        self.journal.close_unknown("Alert queue overflow; bars were missed")
                        self._paper_call("unknown", "Alert queue overflow; quotes were missed")
                        self.error = "Alert queue overflow; tracking reset."
                        self._publish_status()
                        continue
                    now = datetime.now(timezone.utc)
                    quote = datetime.fromisoformat(status["quote_time_utc"]).replace(tzinfo=timezone.utc)
                    bar_end = bars[-1]["time"].replace(tzinfo=timezone.utc) + timedelta(minutes=5)
                    stale = (not -60 <= (now - quote).total_seconds() <= 120
                             or not 0 <= (now - bar_end).total_seconds() <= live_guide.M5_MAX_CLOSED_AGE
                             or bool(status.get("market_data_stale")))
                    if stale and not reset:
                        self._paper_call("unknown", "Live feed unavailable or stale")
                        self.error = "Feed paused (stale); retaining active consensus setup until fresh closed bars resume."
                        self._publish_status()
                        continue
                    if reset:
                        self.alerter.zones.clear()
                        self.alerter.mode = None
                        self.consensus_alerter.reset()
                        self.choch_alerter.reset("Feed gap or stale feed; tracking reset.")
                        self.liquidity_alerter.reset("Feed gap or stale feed; tracking reset.")
                        self.journal.close_unknown("Feed gap or stale feed; outcome is unknown")
                        self._paper_call("unknown", "Feed gap or stale feed")
                        self.error = "Tracking reset after a gap or stale feed; waiting for a new bar."
                        self._publish_status()
                        continue
                    paper_fresh = bool(status.get("active") and status.get("connected")
                                       and status.get("quote_fresh")
                                       and not status.get("market_data_stale"))
                    if paper_fresh:
                        self._paper_call("quote", status)
                    else:
                        self._paper_call("unknown", "Live feed unavailable or stale")
                    # Update already-open hypothetical signals before evaluating
                    # this bar for new entries, so the signal bar never counts.
                    # This also runs on the first baseline snapshot after restart
                    # to recover outcomes from bars retained by the MT5 bridge.
                    self.journal.check_outcomes(bars, len(bars) - 1)
                    if not new_bar:
                        self._publish_status()
                        continue
                    g = live_guide.compute(bars, status, self.balance, self.risk_pct)
                    # Run observe() without holding status_lock so HTTP status reads
                    # never stall behind Telegram network timeouts.
                    if g.get("ok"):
                        zone_records = self.alerter.observe(
                            bars, len(bars) - 1, g=g,
                            balance=self.balance, risk_pct=self.risk_pct)
                        self.journal.open_from_records(zone_records, "ZONE_TRIGGER")
                        if paper_fresh:
                            for record in zone_records or []:
                                self._paper_call("open_signal", record, "ZONE_TRIGGER", status)
                        zone_warning = None
                    else:
                        self.alerter.zones.clear()
                        self.alerter.mode = None
                        zone_warning = g.get("reason")
                    # Run consensus alerts independently so an incomplete prior RTH
                    # session never blocks strong 7-vote consensus alerts.
                    consensus_records = self.consensus_alerter.observe(
                        bars, status, guide_result=g)
                    self.journal.open_from_records(
                        consensus_records, "CONSENSUS_READY")
                    if paper_fresh:
                        for record in consensus_records or []:
                            self._paper_call("open_signal", record, "CONSENSUS_READY", status)
                    # CHoCH reversal lifecycle: independent of the 4-of-7 vote,
                    # read-only, off unless GOLD_CHOCH_ALERTS=1.
                    self.choch_alerter.observe(bars, len(bars) - 1)
                    # Liquidity-proxy states: same model as the /chart card,
                    # read-only, off unless GOLD_LIQUIDITY_ALERTS=1. Runs on
                    # this closed bar only, so quote flicker cannot spam.
                    self.liquidity_alerter.observe(bars, status)
                    self.last_processed = bars[-1]["time"].isoformat()
                    if zone_warning and self.consensus_alerter.enabled:
                        self.error = f"Prior-value zone alerts paused ({zone_warning}); consensus alerts active."
                    else:
                        self.error = zone_warning
                    self._publish_status()
            except Exception as exc:
                with self.lock:
                    self.alerter.zones.clear()
                    self.alerter.mode = None
                    self.consensus_alerter.reset()
                    self.choch_alerter.reset("Alert processing error; tracking reset.")
                    self.liquidity_alerter.reset("Alert processing error; tracking reset.")
                    self.journal.close_unknown(
                        f"Alert processing error ({type(exc).__name__}); outcome unknown")
                    self._paper_call("unknown", "Alert processing error")
                    self.error = f"Live alert processing failed: {type(exc).__name__}"
                    self._publish_status()
            finally:
                self.jobs.task_done()

    def choch_status(self) -> dict:
        """Dashboard-shaped CHoCH block for `/api/consensus` (lock-free read)."""
        return self.choch_alerter.dashboard_status()

    def liquidity_status(self) -> dict:
        """Dashboard-shaped liquidity block for `/api/consensus` (lock-free)."""
        return self.liquidity_alerter.dashboard_status()

    def status(self):
        # Always serve a snapshot protected only by status_lock so slow
        # Telegram HTTP requests inside _worker() cannot block /api/live_mt5
        # or /api/consensus responses.
        with self.status_lock:
            snap = self._status_snapshot
            cons = snap["consensus"]
            choch = snap["choch"]
            liq = snap["liquidity"]
            return {
                **snap,
                "telegram": dict(snap["telegram"]),
                "zone_telegram_events": (
                    list(snap["zone_telegram_events"])
                    if isinstance(snap["zone_telegram_events"], list)
                    else snap["zone_telegram_events"]
                ),
                "consensus": {
                    **cons,
                    "active": dict(cons["active"]) if cons["active"] else None,
                    "cooldown": dict(cons["cooldown"]),
                    "feed": list(cons["feed"]),
                },
                "choch": {**choch, "feed": list(choch["feed"])},
                "liquidity": {**liq, "dashboard": dict(liq["dashboard"]),
                              "feed": list(liq["feed"])},
                "feed": list(snap["feed"]),
            }
