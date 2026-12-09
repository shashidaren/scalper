"""Bounded, read-only regime scoreboard; never influences the gate decision.

Records a compact sample when the state changes or when a sample is due, so the
dashboard can show how often the filters actually agree on this broker. The file
holds only state, time and failed check names: no account data, tokens or prices.
A missing, corrupt or unwritable history must never change the gate's decision.
"""
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

SAMPLE_MINUTES = 15
MAX_RECORDS = 4000


class RegimeHistory:
    def __init__(self, path, sample_minutes=SAMPLE_MINUTES, keep=MAX_RECORDS):
        self.path = Path(path)
        self.sample = timedelta(minutes=sample_minutes)
        self.keep = keep
        self.error = None

    def _load(self):
        try:
            with self.path.open(encoding='utf-8') as f:
                rows = [json.loads(line) for line in f if line.strip()]
        except (OSError, ValueError):
            return []
        return [r for r in rows if isinstance(r, dict)]

    def _write(self, rows):
        name = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile('w', dir=self.path.parent, delete=False,
                                             encoding='utf-8') as f:
                name = f.name
                os.chmod(name, 0o600)
                for row in rows[-self.keep:]:
                    f.write(json.dumps(row, separators=(',', ':')) + '\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self.path)
            self.error = None
            return True
        except OSError:
            self.error = 'Regime history could not be saved.'
            if name:
                try:
                    os.unlink(name)
                except OSError:
                    pass
            return False

    def record(self, result, now=None):
        """Append one sample; returns True when the file was written."""
        try:
            now = now or datetime.now(timezone.utc)
            state = result.get('state')
            if state not in ('FAVORABLE', 'UNFAVORABLE'):
                return False
            # A startup or reconnecting snapshot has no data to observe; recording
            # it would report an outage as if it were a market condition.
            if result.get('live') is False:
                return False
            rows = self._load()
            try:
                previous = json.loads(json.dumps(rows[-1])) if rows else None
                previous_at = datetime.fromisoformat(previous['at'])
            except (KeyError, ValueError, TypeError):
                previous, previous_at = None, None
            due = previous is None or previous.get('state') != state or \
                previous_at is None or now - previous_at >= self.sample
            if not due:
                return False
            failed = sorted(name for name, check in (result.get('checks') or {}).items()
                            if not check.get('ok'))
            rows.append({'at': now.isoformat(timespec='seconds'), 'state': state,
                         'failed': failed,
                         'spread_points': round(float(result['checks']['spread']['points']), 1)
                         if isinstance(result.get('checks', {}).get('spread', {}).get('points'), (int, float))
                         and not isinstance(result['checks']['spread']['points'], bool) else None})
            return self._write(rows)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            self.error = 'Regime history could not be updated.'
            return False

    def summary(self, now=None, window=timedelta(hours=24)):
        """Counts for the dashboard; an unreadable file simply reports nothing."""
        try:
            now = now or datetime.now(timezone.utc)
            rows = []
            for row in self._load():
                try:
                    at = datetime.fromisoformat(row['at'])
                except (KeyError, ValueError, TypeError):
                    continue
                if at.tzinfo is None or row.get('state') not in ('FAVORABLE', 'UNFAVORABLE'):
                    continue
                if now - window <= at <= now + timedelta(minutes=5):
                    rows.append((at, row['state'], row.get('failed') or []))
            total = len(rows)
            green = sum(1 for _, state, _ in rows if state == 'FAVORABLE')
            last_green = next((at for at, state, _ in reversed(rows) if state == 'FAVORABLE'), None)
            recent = [name for at, state, failed in rows if state == 'UNFAVORABLE' for name in failed]
            counts = {name: recent.count(name) for name in sorted(set(recent))}
            return {'window_hours': int(window.total_seconds() // 3600),
                    'samples': total, 'favorable': green,
                    'favorable_pct': round(100 * green / total, 1) if total else None,
                    'last_favorable_utc': last_green.isoformat(timespec='seconds') if last_green else None,
                    'failed_samples': counts, 'error': self.error}
        except (OSError, ValueError, TypeError):
            return {'window_hours': int(window.total_seconds() // 3600), 'samples': 0,
                    'favorable': 0, 'favorable_pct': None, 'last_favorable_utc': None,
                    'failed_samples': {}, 'error': 'Regime history unavailable.'}
