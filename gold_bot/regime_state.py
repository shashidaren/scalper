"""Durable, at-most-once decision state for experimental regime alerts.

Writes occur before delivery to prevent repeated alerts after a crash. Delivery
cannot be guaranteed: a crash or network failure may lose an alert, so the
user must not treat silence as proof that conditions are still favorable.
"""
import json
import os
import tempfile
from pathlib import Path


class StateStore:
    def __init__(self, path):
        self.path = Path(path)
        self.state = 'UNFAVORABLE'  # Missing/corrupt state fails closed.
        self.last_setup = None
        self.latch = None
        self.durable = True
        try:
            data = json.loads(self.path.read_text())
            if data.get('state') in ('FAVORABLE', 'UNFAVORABLE'):
                self.state = data['state']
                self.last_setup = data.get('last_setup')
                self.latch = data.get('latch') if data.get('latch') in ('BUY', 'SELL') else None
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        self.previous_bar = None  # Never catch up historical setup signals after startup.

    def _save(self, state, last_setup, latch):
        name = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile('w', dir=self.path.parent, delete=False, encoding='utf-8') as f:
                name = f.name
                os.chmod(name, 0o600)
                json.dump({'state': state, 'last_setup': last_setup, 'latch': latch}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self.path)
            self.state, self.last_setup, self.latch, self.durable = state, last_setup, latch, True
            return True
        except OSError:
            self.durable = False
            if name:
                try:
                    os.unlink(name)
                except OSError:
                    pass
            return False

    def update(self, state, bar_id=None, setup_side=None):
        if state not in ('FAVORABLE', 'UNFAVORABLE'):
            state = 'UNFAVORABLE'
        event = None if state == self.state else state
        new_bar = bool(bar_id and self.previous_bar and bar_id > self.previous_bar)
        if bar_id and (self.previous_bar is None or bar_id > self.previous_bar):
            self.previous_bar = bar_id
        setup = None
        key = f'{bar_id}:{setup_side}'
        active = setup_side if state == 'FAVORABLE' and setup_side in ('BUY', 'SELL') else None
        # Notify once when a setup appears or changes direction, not on every
        # bar while it remains active. First sample after restart is baseline.
        if active and new_bar and active != self.latch and key != self.last_setup:
            setup = key
        latch = active if new_bar or state != 'FAVORABLE' else self.latch
        if (event or setup or latch != self.latch or not self.path.exists() or not self.durable) and not self._save(state, setup or self.last_setup, latch):
            self.state = 'UNFAVORABLE'
            return []
        return ([event] if event else []) + ([f'SETUP:{setup_side}'] if setup else [])
