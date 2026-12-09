"""Optional polling monitor for regime transitions and new closed-bar setups."""
import html
import math
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import consensus, live_guide, regime
from .notify import Telegram
from .regime_history import RegimeHistory
from .regime_state import StateStore


class RegimeAlerts:
    def __init__(self, desk, state_path=None, telegram=None, start=True, history_path=None):
        self.desk = desk
        self.telegram = telegram or Telegram()
        base = Path(__file__).resolve().parent.parent / 'data'
        self.store = StateStore(state_path or base / 'regime_state.json')
        # Scoreboard only: failures here never change the gate decision.
        self.history = RegimeHistory(history_path or base / 'regime_history.jsonl')
        self.lock = threading.Lock()
        self.last = None
        self.error = None
        self.last_delivery = None
        self.history_summary = None
        self.enabled = os.environ.get('GOLD_REGIME_ALERTS', '0') == '1'
        if self.enabled and start:
            threading.Thread(target=self._run, daemon=True, name='regime-gate').start()

    @staticmethod
    def evaluate_current(bars, status, news, guide, sessions=None):
        def setting(name, default, low):
            try:
                value = float(os.environ.get(name, default))
                return value if math.isfinite(value) and value > low else float('nan')
            except (ValueError, OverflowError):
                return float('nan')
        return regime.evaluate(bars, status, news, guide.get('mode') if guide.get('ok') else None,
                               max_spread_points=setting('GOLD_REGIME_MAX_SPREAD_POINTS', '75', 0),
                               spread_median_multiple=setting('GOLD_REGIME_SPREAD_MEDIAN_MULTIPLE', '1.5', 1),
                               sessions=sessions)

    def _sample(self):
        with self.desk.lock:
            status = self.desk._live_status_unlocked()
            bars = self.desk.live_bars
            news = self.desk.live_calendar
            sessions = self.desk.live_sessions
            g = live_guide.compute(bars, status, self.desk.broker.balance0, self.desk.broker.risk_pct)
            result = self.evaluate_current(bars, status, news, g, sessions)
            setup = None
            if result['state'] == 'FAVORABLE' and bars and self.desk.live_meta:
                quote = {k: self.desk.live_meta[k] for k in ('bid', 'ask', 'point_size')}
                quote['time_utc'] = self.desk.live_meta['quote_time_utc']
                analysis = consensus.analyze(bars, len(bars) - 1, quote=quote)
                timing = consensus.entry_timing(analysis, bars, status)
                plan = analysis.get('levels')
                if timing.get('status', '').endswith('ENTRY WINDOW') and plan:
                    side = plan.get('side')
                    mode = g.get('mode')
                    aligned = ((mode == 'trend-long' and side == 'long') or
                               (mode == 'trend-short' and side == 'short') or mode == 'mean-reversion')
                    if side in ('long', 'short') and aligned:
                        setup = {'side': 'BUY' if side == 'long' else 'SELL',
                                 'stop_distance': plan.get('risk'), 'atr': analysis.get('atr'),
                                 'entry': plan.get('entry'), 'stop': plan.get('stop')}
            return result, bars[-1]['time'].isoformat() if bars else None, setup

    def tick(self):
        result, bar_id, setup = self._sample()
        events = self.store.update(result['state'], bar_id, setup['side'] if setup else None)
        if not self.store.durable:
            result['state'] = 'UNFAVORABLE'
            result['checks']['state_storage'] = {'ok': False, 'detail': 'Alert state could not be saved; stand aside.'}
        try:
            self.history.record(result)
            history = self.history.summary()
        except Exception:
            history = None
        with self.lock:
            self.last = result
            self.history_summary = history
            self.error = None if self.store.durable else 'Alert state persistence unavailable.'
        for event in events:
            if event == 'FAVORABLE' or event.startswith('SETUP:'):
                # Re-sample immediately before sending; never intentionally emit
                # a green/setup message based on a superseded snapshot.
                current, current_bar, current_setup = self._sample()
                valid = current['state'] == 'FAVORABLE'
                if event.startswith('SETUP:'):
                    valid = valid and current_bar == bar_id and current_setup is not None and current_setup['side'] == setup['side']
                if not valid:
                    if current['state'] != 'FAVORABLE':
                        extra = self.store.update('UNFAVORABLE')
                        with self.lock:
                            self.last = current
                        if 'UNFAVORABLE' in extra:
                            failed = [c['detail'] for c in current['checks'].values() if not c['ok']]
                            self._deliver('UNFAVORABLE', '🔴 <b>STAND DOWN</b>\n' + '\n'.join('• ' + html.escape(x) for x in failed))
                    continue
            if event == 'UNFAVORABLE':
                failed = [c['detail'] for c in result['checks'].values() if not c['ok']]
                text = '🔴 <b>STAND DOWN</b>\n' + '\n'.join('• ' + html.escape(x) for x in failed)
            elif event == 'FAVORABLE':
                c = result['checks']
                text = ('🟢 <b>GREEN LIGHT</b> — filters passed, not a trade recommendation.\n' +
                        '\n'.join(html.escape(c[k]['detail']) for k in ('regime', 'volatility', 'spread')))
            else:
                text = (f"⚡ <b>{setup['side']} SETUP</b> — heuristic, no order placed.\n"
                        f"Reference entry {setup['entry']}, stop {setup['stop']}; stop distance {setup['stop_distance']} "
                        f"(M5 ATR {setup['atr']}). Account and actual-fill risk unverified.")
            self._deliver(event, text)

    def _deliver(self, event, text):
        text += f"\n<i>{html.escape(self.telegram.stamp())}</i>"
        delivered = self.telegram.send(text) if self.telegram.enabled else False
        with self.lock:
            self.last_delivery = {'event': event, 'delivered': delivered}
            if not delivered:
                self.error = 'Telegram alert was not delivered; not retried to avoid duplicates.'

    def _run(self):
        import time
        while True:
            try:
                self.tick()
            except Exception as exc:
                with self.lock:
                    self.last = None
                    self.error = f'Regime processing failed ({type(exc).__name__}); stand aside.'
                # No valid evaluation should ever leave the persisted state green.
                events = self.store.update('UNFAVORABLE')
                if 'UNFAVORABLE' in events:
                    try:
                        self._deliver('UNFAVORABLE', '🔴 <b>STAND DOWN</b>\nRegime processing unavailable; stand aside.')
                    except Exception:
                        pass
            time.sleep(10)

    def status(self):
        with self.lock:
            if not self.enabled:
                return {'enabled': False, 'state': 'UNFAVORABLE', 'reason': 'Regime gate is disabled.'}
            result = dict(self.last) if self.last else {'state': 'UNFAVORABLE', 'checks': {}}
            # A wedged worker must not present an old green light.
            try:
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(result['asof_utc'])).total_seconds()
                if not 0 <= age <= 30:
                    result['state'] = 'UNFAVORABLE'
            except (KeyError, ValueError, TypeError):
                result['state'] = 'UNFAVORABLE'
            result.update(enabled=True, warning=self.error, last_delivery=self.last_delivery,
                          history=getattr(self, 'history_summary', None))
            return result
