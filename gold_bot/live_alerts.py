"""Live MT5 alert monitor. No historical replay or restart catch-up alerts."""
import os
import queue
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from . import (alerts, choch, choch_alerts, consensus, consensus_alerts,
               liquidity_alerts, live_guide, notify, new_high, paper,
               structure, zone_call_alerts, zone_calls)
from .journal import Journal, journal_enabled_from_env


class _MemoryAlerter(alerts.Alerter):
    # Live tracking is intentionally reset on restart: we cannot infer fills or
    # stop/target ordering while the bridge was offline.
    def _load(self):
        pass

    def _save(self):
        pass


def _with_fill(record: dict, status: dict) -> dict:
    """The record plus the price it could be taken at now: ask or bid."""
    return {**record, "fill": status.get("ask" if record.get("side") == "long"
                                         else "bid")}


class LiveAlerts:
    def __init__(self, balance, risk_pct):
        self.balance, self.risk_pct = balance, risk_pct
        # Load the private .env BEFORE reading the opt-in, so
        # GOLD_LIVE_ALERTS=1 in .env works the same as in the service
        # environment. Previously the opt-in was read first and a .env
        # value was silently ignored (Telegram() loads .env later).
        notify.load_env(notify.ENV_FILE)
        self.send_enabled = os.environ.get("GOLD_LIVE_ALERTS", "0") == "1"
        # No message tells anyone to buy or sell unless GOLD_SIGNALS=1: nothing
        # tested so far beats chance (docs/research-notes.md). Still journaled.
        self.signals = consensus_alerts.parse_bool(
            os.environ.get("GOLD_SIGNALS"), False)
        send_calls = self.send_enabled and self.signals
        zone_events = alerts.parse_telegram_events(
            os.environ.get("GOLD_ZONE_TELEGRAM_EVENTS")
        )
        self.alerter = _MemoryAlerter(
            send=send_calls, telegram_events=zone_events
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
            send=send_calls and choch_enabled,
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
            send=send_calls and consensus_enabled,
            min_votes=consensus_min_votes,
            send_wait=consensus_send_wait,
            cooldown_bars=consensus_cooldown,
            soft_failure_bars=consensus_soft_failure_bars,
            max_setup_bars=consensus_max_setup_bars,
        )
        self.journal = Journal(
            telegram=self.alerter.tg,
            enabled=journal_enabled_from_env(),
            send_telegram=self.signals,
        )
        # Zone-call settings (read after .env is loaded) and what the lifecycle
        # must remember between evaluations. The /zones payload uses the same
        # two, so the tab and the journal agree on which calls are enterable.
        self.zone_call_config = zone_calls.config_from_env()
        self.zone_call_memory = zone_calls.CallMemory()
        # New five-day-high buy (frozen rule, docs/research-notes.md: a lead,
        # not an edge): one journal entry per state trigger, per process —
        # restart resets it, like the other observers. Inert unless GOLD_NEW_HIGH=1.
        self.new_high_config = new_high.config_from_env()
        self._new_high_seen: set[str] = set()
        # Telegram push when a /zones call turns BUY/SELL NOW, so it reaches a
        # locked phone. On with live alerts; GOLD_ZONE_CALL_ALERTS=0 stops it.
        self.zone_call_alerts = zone_call_alerts.ZoneCallAlerts(
            self.alerter.tg,
            enabled=send_calls and consensus_alerts.parse_bool(
                os.environ.get("GOLD_ZONE_CALL_ALERTS"), True),
            config=self.zone_call_config, memory=self.zone_call_memory,
            balance=balance, risk_pct=risk_pct)
        # Zone-call NOW candidates already journaled by this process, keyed
        # by the zone_calls candidate id: one journal entry per armed zone,
        # however many bars the NOW headline stays lit. Restart = reset,
        # like the other observers (an unobserved NOW is never replayed).
        self._zone_journal_seen: set[str] = set()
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
                "zone_calls_journal": {
                    "recorded_candidates": len(
                        getattr(self, "_zone_journal_seen", set())),
                    "open": sum(1 for e in self.journal.open_trades.values()
                                if e.get("source") == "ZONE_CALL"),
                },
                "new_high_journal": {
                    "recorded_candidates": len(
                        getattr(self, "_new_high_seen", set())),
                    "open": sum(1 for e in self.journal.open_trades.values()
                                if e.get("source") == "NEW_HIGH"),
                },
                "zone_call_alerts": self.zone_call_alerts.status(),
                "paper": self.paper.status(),
                "last_processed": self.last_processed, "warning": self.error,
                "feed": self._combined_feed()}

    def _publish_status(self):
        snap = self._build_status()
        with self.status_lock:
            self._status_snapshot = snap

    def stop(self, timeout: float = 2.0):
        """Stop the background worker cleanly (safe to call multiple times)."""
        self.zone_call_alerts.stop(timeout=timeout)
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

    def submit(self, bars, status, full_bars=None):
        """Called in snapshot order under the Desk lock. First snapshot is baseline."""
        # The frozen new-high rule needs ~6 days of history (~1,900 bars);
        # the 1,200-bar slice sent by the Desk is for the other paths. Keep the
        # full snapshot separately so the new-high eval sees it.
        if full_bars:
            self._full_bars = list(full_bars)
        # Every snapshot, on its own thread: NOW depends on the live quote.
        self.zone_call_alerts.submit(bars, status.copy())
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
        # A quote-only sample for the paper bot is dropped while the worker is
        # behind (a slow Telegram send): an overflow would reset every tracker.
        if not new_bar and not journal_recovery and self.jobs.qsize():
            return
        contiguous = (not new_bar or (last["time"] - old["time"] == timedelta(minutes=5)
                      and len(bars) > 1 and bars[-2] == old))
        try:
            self.jobs.put_nowait((bars, status.copy(), not contiguous, self.generation, new_bar))
        except queue.Full:
            # Do not advance through unknown bars or emit possibly stale alerts.
            self.generation += 1  # invalidate every queued job without blocking ingest
            self.previous = None

    def _signal_context(self, g: dict, status: dict) -> dict:
        """Market conditions at the moment a signal fires, for journal review.

        Captures only facts already computed for the guide/alert path — no
        extra market work. These fields let a later report correlate conditions
        (liquidity level, spread, ATR, regime) with each BUY NOW's outcome,
        answering "why didn't this one work" from recorded data.
        """
        ctx: dict = {}
        if isinstance(g, dict) and g.get("ok"):
            ctx["guide_price"] = g.get("price")
            ctx["atr"] = g.get("atr")
            ctx["spread"] = g.get("spread")
            ctx["stretch_atr"] = g.get("stretch_atr")
            reg = g.get("regime")
            if isinstance(reg, dict):
                ctx["regime"] = reg.get("name")
                ctx["regime_overlap"] = reg.get("overlap")
            if g.get("mode"):
                ctx["mode"] = g["mode"]
            ses = g.get("session")
            if isinstance(ses, dict):
                ctx["session"] = ses.get("kind")
        liq = self.liquidity_alerter.dashboard
        if isinstance(liq, dict):
            level = liq.get("level")
            if level:
                ctx["liquidity_level"] = level
            # Conservative-state fields from the proxy, if present.
            for k in ("state", "pace", "regime"):
                if liq.get(k):
                    ctx[f"liquidity_{k}"] = liq[k]
        return ctx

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
                        self.journal.open_from_records(
                            [_with_fill(r, status) for r in zone_records or []],
                            "ZONE_TRIGGER",
                            self._signal_context(g, status))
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
                        consensus_records, "CONSENSUS_READY",
                        self._signal_context(g, status))
                    if paper_fresh:
                        for record in consensus_records or []:
                            self._paper_call("open_signal", record, "CONSENSUS_READY", status)
                    # Buy/sell zone calls: journal the first BUY/SELL NOW of
                    # each candidate (source ZONE_CALL) for later review.
                    # Gated by GOLD_JOURNAL inside the helper; never raises.
                    call = self._journal_zone_call(bars, status, g)
                    if call and paper_fresh:
                        self._paper_call("open_signal", {**call, "event": "ZONE_CALL",
                                                         "t1": call["tp1"]},
                                         "ZONE_CALL", status)
                    # New five-day-high buy (frozen lead, docs/research-notes.md):
                    # journal the first trigger of a state, once, per process.
                    nh_call = self._journal_new_high(bars, status, g)
                    if nh_call and paper_fresh:
                        self._paper_call("open_signal", {**nh_call, "event": "NEW_HIGH",
                                                         "t1": nh_call["tp1"]},
                                         "NEW_HIGH", status)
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

    def _journal_new_high(self, bars: list[dict], status: dict,
                          guide: dict) -> dict | None:
        """Journal the first NEW HIGH trigger of each five-day-high state.

        Same convention as `_journal_zone_call`: one entry per state trigger,
        per process lifetime; the seen-set is keyed by the trigger bar's time
        so a restart never replays a signal already taken. The state itself
        (the rule, not the call) is computed by `new_high.evaluate`; only a
        ready trigger is recorded. Gated by GOLD_NEW_HIGH=1 (via config) and
        by GOLD_JOURNAL inside the journal helper; never raises — journaling
        must not break alert processing. The signal is a lead, not a proven
        edge; see docs/research-notes.md.
        """
        if not self.new_high_config.enabled:
            return None
        if not getattr(self.journal, "enabled", False):
            return None
        try:
            if not bars or not zone_call_alerts.feed_fresh(status):
                return None
            full = getattr(self, "_full_bars", None) or bars
            if full is not bars and len(full) < len(bars):
                full = bars            # never shrink the fresh-bar slice
            idx = len(full) - 1
            wp = new_high.evaluate(full, idx, self.new_high_config)
            if not wp.get("ready") or not wp.get("trigger"):
                return None
            key = wp.get("time")
            if not key or key in self._new_high_seen:
                return None
            # Mark before the write attempt, like the zone calls, so a
            # malformed plan can never retry-spam the journal every bar.
            self._new_high_seen.add(key)
            try:
                fill = float(status["ask"])
            except (TypeError, ValueError, KeyError):
                return None
            atr = float(wp.get("atr_1h") or 0.0)
            if not atr or atr <= 0:
                return None
            close = float(wp["close"])
            rec = {
                "event": "NEW_HIGH",
                "time": key,
                "side": "long",
                "entry": close,
                "stop": fill - self.new_high_config.stop_atr * atr,
                "t1": fill + self.new_high_config.target_atr * atr,
                "price": close,
                "kind": "new_high",
                "strength": "new 5-day high",
                "max_hold_bars": self.new_high_config.max_hold_bars,
            }
            return self.journal.open_from_record(
                _with_fill(rec, status), "NEW_HIGH",
                self._signal_context(guide, status))
        except Exception:
            return None

    def _journal_zone_call(self, bars: list[dict], status: dict,
                           guide: dict) -> dict | None:
        """Journal the first BUY/SELL NOW of each zone candidate, once.

        Runs the same pure `zone_calls.evaluate` the /zones tab reads, on
        this new closed bar. Only a primary with `now` set (rejection
        confirmed, live mid still in the entry range, spread acceptable,
        valid frozen plan) is recorded — source ``ZONE_CALL`` — and the
        existing journal outcome tracker then closes it on later closed
        bars (TP1 / stop / 12-bar timeout / unknown across a gap). Gated
        by the same GOLD_JOURNAL opt-in as every other journal entry, and
        fail-silent: journaling must never break alert processing. The
        seen-set is one-shot per candidate id for this process's lifetime
        (resets of the other observers keep it), so a NOW headline lit for
        many bars still produces exactly one entry.
        """
        if not getattr(self.journal, "enabled", False):
            return None
        try:
            if not bars or not zone_call_alerts.feed_fresh(status):
                return None
            idx = len(bars) - 1
            # signals=True: what would have been called is still recorded.
            block, consensus_result = zone_call_alerts.read_calls(
                bars, status, guide,
                replace(self.zone_call_config, signals=True),
                self.zone_call_memory)
            prim = block.get("primary") if isinstance(block, dict) else None
            if not prim or not prim.get("now"):
                return None
            cid = str(prim.get("id") or "")
            if not cid or cid in self._zone_journal_seen:
                return None
            # One shot per candidate, marked before the write attempt so a
            # malformed plan can never retry-spam the journal every bar.
            self._zone_journal_seen.add(cid)
            plan = prim.get("plan") or {}
            targets = plan.get("targets") or []
            if len(targets) < 1:
                return None
            side = prim.get("side")
            votes_for = None
            if consensus_result.get("ready"):
                votes_for = (consensus_result.get("buy_votes") if side == "long"
                             else consensus_result.get("sell_votes"))
            checks = prim.get("confluence") or []
            passed = sum(1 for c in checks if c.get("passed"))
            rec = {
                "event": "ZONE_CALL",
                "time": bars[idx]["time"].isoformat(),
                "side": side,
                "entry": plan.get("entry"),
                "stop": plan.get("stop"),
                "t1": targets[0],
                "t2": targets[1] if len(targets) > 1 else None,
                "t3": targets[2] if len(targets) > 2 else None,
                "risk": plan.get("risk"),
                "price": float(bars[idx]["close"]),
                "kind": prim.get("kind"),
                "votes_for": votes_for,
                "total_votes": consensus_result.get("total_votes")
                if consensus_result.get("ready") else None,
                "strength": "zone NOW",
                "confluence": f"{passed}/{len(checks)} zone checks",
            }
            return self.journal.open_from_record(
                _with_fill(rec, status), "ZONE_CALL",
                self._signal_context(guide, status))
        except Exception:
            return None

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
                # Live-computed (not snapshot): zone-call journaling happens
                # on the worker between publishes.
                "zone_calls_journal": {
                    "recorded_candidates": len(self._zone_journal_seen),
                    "open": sum(1 for e in self.journal.open_trades.values()
                                if e.get("source") == "ZONE_CALL"),
                },
                "new_high_journal": {
                    "recorded_candidates": len(self._new_high_seen),
                    "open": sum(1 for e in self.journal.open_trades.values()
                                if e.get("source") == "NEW_HIGH"),
                },
                # Live too: it is sent from its own thread.
                "zone_call_alerts": self.zone_call_alerts.status(),
                "choch": {**choch, "feed": list(choch["feed"])},
                "liquidity": {**liq, "dashboard": dict(liq["dashboard"]),
                              "feed": list(liq["feed"])},
                "feed": list(snap["feed"]),
            }
