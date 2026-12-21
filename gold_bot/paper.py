"""Quote-sampled, local-only paper trading. Never sends MT5 orders.

Quotes are samples, not ticks. Unobserved stops/targets and actual broker
execution cannot be reconstructed, so results are illustrative only.
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAPER_FILE = ROOT / "data" / "paper_trades.jsonl"
START_BALANCE = 200.0
RISK_USD = 2.0
HOLD_SECONDS = 30 * 60
MAX_QUOTE_GAP = 120
MARKET_SLIP = 0.05  # assumed adverse USD/oz per market fill
STOP_SLIP = 0.10    # assumed adverse USD/oz on stop fill


def _time(value):
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return (dt.astimezone(timezone.utc).replace(tzinfo=None)
            if dt.tzinfo else dt)


class PaperSimulator:
    def __init__(self, *, enabled=False, path=None):
        self.enabled = enabled
        self.path = Path(path) if path is not None else PAPER_FILE
        self.trades = []
        self.position = None
        self.balance = START_BALANCE
        self.last_quote = None
        self.warning = None
        self.halted = False
        self._load()
        if self.enabled and self.position and not self.halted:
            try:
                self.unknown("Service restarted while a simulated position was open")
            except (OSError, ValueError, TypeError):
                self.fail()

    def _load(self):
        if not self.path.exists():
            return
        try:
            for line in self.path.read_text().splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec['type'] == 'open' and self.position is None:
                    self.position = rec
                    self.trades.append(dict(rec))
                elif rec['type'] == 'close' and self.position and rec['id'] == self.position['id']:
                    self.trades[-1].update(rec)
                    self.position = None
                    if rec['outcome'] == 'unknown':
                        self.balance = None
                        self.halted = True
                    elif self.balance is not None:
                        self.balance += float(rec['pnl'])
                else:
                    raise ValueError('invalid paper ledger sequence')
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            self.balance = None
            self.halted = True
            self.warning = 'Paper ledger unreadable or invalid; simulation halted.'

    def _append(self, rec):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a', encoding='utf-8') as f:
            f.write(json.dumps(rec, allow_nan=False, separators=(',', ':')) + '\n')
            f.flush()
            os.fsync(f.fileno())

    def fail(self):
        self.halted = True
        self.balance = None
        self.warning = 'Paper simulator error or storage failure; simulation halted.'

    def unknown(self, reason):
        if not self.enabled:
            return
        if self.position:
            close = {'type': 'close', 'id': self.position['id'], 'outcome': 'unknown',
                     'exit_time': datetime.now(timezone.utc).isoformat(), 'exit': None,
                     'pnl': None, 'reason': reason}
            self._append(close)
            self.trades[-1].update(close)
            self.position = None
            self.balance = None
            self.halted = True
            self.warning = 'Unobserved position outcome; paper balance unknown. Simulation halted.'

    def quote(self, status):
        if not self.enabled or self.halted:
            return
        t = _time(status['quote_time_utc'])
        bid, ask = float(status['bid']), float(status['ask'])
        if not all(math.isfinite(x) for x in (bid, ask)) or bid <= 0 or ask < bid:
            self.unknown('Invalid quote')
            return
        if self.last_quote is not None:
            elapsed = (t - self.last_quote).total_seconds()
            if elapsed < 0 or (self.position and elapsed > MAX_QUOTE_GAP):
                self.unknown('Quote sequence or feed gap')
                return
            if elapsed == 0:
                return
        self.last_quote = t
        pos = self.position
        if not pos:
            return
        executable = bid if pos['side'] == 'long' else ask
        stop = executable <= pos['stop'] if pos['side'] == 'long' else executable >= pos['stop']
        target = executable >= pos['target'] if pos['side'] == 'long' else executable <= pos['target']
        timeout = (t - _time(pos['entry_time'])).total_seconds() >= HOLD_SECONDS
        if stop or target or timeout:
            outcome = 'stop' if stop else 'tp1' if target else 'timeout'
            slip = STOP_SLIP if stop else MARKET_SLIP
            exit_price = executable + (-slip if pos['side'] == 'long' else slip)
            sign = 1 if pos['side'] == 'long' else -1
            pnl = (exit_price - pos['entry']) * sign * pos['ounces']
            close = {'type': 'close', 'id': pos['id'], 'outcome': outcome,
                     'exit_time': t.isoformat(), 'exit': exit_price, 'pnl': pnl,
                     'reason': 'First observed qualifying quote; intermediate ticks unavailable'}
            self._append(close)
            self.trades[-1].update(close)
            self.position = None
            self.balance += pnl

    def open_signal(self, rec, source, status):
        if not self.enabled or self.halted or self.position or self.balance < RISK_USD:
            return
        if rec.get('event') not in ('CONSENSUS_READY', 'TRIGGER'):
            return
        side = rec.get('side')
        if side not in ('long', 'short'):
            return
        try:
            t = _time(status['quote_time_utc'])
            signal_close = _time(rec['time']) + timedelta(minutes=5)
            bid, ask, stop, target = (float(status['bid']), float(status['ask']),
                                      float(rec['stop']), float(rec['t1']))
        except (KeyError, ValueError, TypeError):
            return
        age = (datetime.now(timezone.utc).replace(tzinfo=None) - t).total_seconds()
        if (t < signal_close or self.last_quote != t or not -2 <= age <= 30
                or not all(math.isfinite(x) for x in (bid, ask, stop, target))):
            return
        entry = ask + MARKET_SLIP if side == 'long' else bid - MARKET_SLIP
        if not ((0 < stop < bid <= ask < entry < target) if side == 'long'
                else (0 < target < entry < bid <= ask < stop)):
            return
        ounces = RISK_USD / (abs(entry - stop) + STOP_SLIP)
        opened = {'type': 'open', 'id': len(self.trades) + 1, 'source': source,
                  'side': side, 'signal_time': str(rec.get('time', '')),
                  'entry_time': t.isoformat(), 'entry': entry, 'stop': stop,
                  'target': target, 'ounces': ounces}
        self._append(opened)
        self.position = opened
        self.trades.append(dict(opened))

    def status(self):
        return {'enabled': self.enabled, 'halted': self.halted, 'warning': self.warning,
                'balance': round(self.balance, 2) if self.balance is not None else None,
                'starting_balance': START_BALANCE, 'risk_usd': RISK_USD,
                'max_hold_seconds': HOLD_SECONDS, 'open': bool(self.position),
                'last_quote': self.last_quote.isoformat() if self.last_quote else None,
                'trades': [dict(t) for t in self.trades[-100:]]}
