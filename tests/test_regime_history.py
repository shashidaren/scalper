import json
from datetime import datetime, timedelta, timezone

from gold_bot.regime_history import RegimeHistory

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def result(state='UNFAVORABLE', failed=('regime',), spread=55.0, live=True):
    checks = {'spread': {'ok': 'spread' not in failed, 'points': spread},
              'news': {'ok': 'news' not in failed}, 'session': {'ok': 'session' not in failed},
              'volatility': {'ok': 'volatility' not in failed}, 'regime': {'ok': 'regime' not in failed}}
    return {'state': state, 'checks': checks, 'live': live, 'asof_utc': NOW.isoformat()}


def test_records_only_changes_and_interval_samples(tmp_path):
    store = RegimeHistory(tmp_path / 'h.jsonl', sample_minutes=15)
    assert store.record(result(), NOW)
    assert not store.record(result(), NOW + timedelta(minutes=5))     # unchanged, too soon
    assert store.record(result(), NOW + timedelta(minutes=16))        # interval sample
    assert store.record(result('FAVORABLE', failed=()), NOW + timedelta(minutes=17))
    rows = [json.loads(x) for x in (tmp_path / 'h.jsonl').read_text().splitlines()]
    assert [r['state'] for r in rows] == ['UNFAVORABLE', 'UNFAVORABLE', 'FAVORABLE']
    assert rows[0]['failed'] == ['regime'] and rows[0]['spread_points'] == 55.0
    assert (tmp_path / 'h.jsonl').stat().st_mode & 0o777 == 0o600


def test_summary_reports_percentage_last_green_and_failures(tmp_path):
    store = RegimeHistory(tmp_path / 'h.jsonl', sample_minutes=1)
    for minute in range(4):
        store.record(result(), NOW + timedelta(minutes=minute))
    store.record(result('FAVORABLE', failed=()), NOW + timedelta(minutes=5))
    summary = store.summary(NOW + timedelta(minutes=6))
    assert summary['samples'] == 5 and summary['favorable'] == 1
    assert summary['favorable_pct'] == 20.0
    assert summary['last_favorable_utc'].startswith('2026-12-09T12:05')
    assert summary['failed_samples'] == {'regime': 4}


def test_corrupt_or_unwritable_history_never_raises(tmp_path):
    path = tmp_path / 'h.jsonl'
    path.write_text('not json\n{"at": 5}\n')
    store = RegimeHistory(path)
    assert store.summary(NOW)['samples'] == 0
    assert store.record(result(), NOW) is True
    blocked = RegimeHistory(tmp_path / 'missing' / 'sub')
    (tmp_path / 'missing').write_text('file blocks directory creation')
    assert blocked.record(result(), NOW) is False
    assert 'error' in blocked.summary(NOW)


def test_history_is_excluded_from_git():
    import subprocess
    out = subprocess.run(['git', 'check-ignore', '-q', 'data/regime_history.jsonl'],
                         capture_output=True).returncode
    assert out == 0


def test_startup_snapshot_without_data_is_not_recorded(tmp_path):
    store = RegimeHistory(tmp_path / 'h.jsonl', sample_minutes=15)
    dead = result('UNFAVORABLE', failed=('spread', 'news', 'session', 'volatility', 'regime'), live=False)
    assert store.record(dead, NOW) is False
    assert not (tmp_path / 'h.jsonl').exists()
    assert store.record(result(), NOW) is True
    assert store.summary(NOW)['samples'] == 1
