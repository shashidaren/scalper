from datetime import datetime, timedelta, timezone

from gold_bot import live_alerts


def test_only_new_consecutive_fresh_bars_are_processed(monkeypatch):
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    t = (now - timedelta(minutes=10)).replace(tzinfo=None)
    bar = lambda ts: {'time': ts, 'open': 100, 'high': 101, 'low': 99,
                      'close': 100, 'volume': 10, 'spread': .1}
    status = {'active': True, 'connected': True, 'market_data_stale': False,
              'quote_fresh': True, 'quote_time_utc': now.replace(tzinfo=None).isoformat()}
    monitor = live_alerts.LiveAlerts(200, 1)
    calls = []
    monkeypatch.setattr(live_alerts.live_guide, 'compute', lambda *args: {'ok': True})
    monkeypatch.setattr(monitor.alerter, 'observe', lambda bars, i, **kwargs: calls.append(bars[i]['time']))
    first = bar(t)
    second = bar(t + timedelta(minutes=5))
    monitor.submit([first], status)  # initial snapshot is only a baseline
    monitor.submit([first], status)  # repeated snapshot
    monitor.jobs.join()
    assert calls == []
    monitor.submit([first, second], status)
    monitor.submit([first, second], status)
    monitor.jobs.join()
    assert calls == [second['time']]
    assert monitor.status()['last_processed'] == second['time'].isoformat()
    monitor.alerter.zones['old'] = {'state': 'live'}
    gap = bar(t + timedelta(minutes=20))
    monitor.submit([second, gap], status)
    monitor.jobs.join()
    assert calls == [second['time']]
    assert not monitor.alerter.zones
    assert 'reset' in monitor.status()['warning']


def test_stale_feed_never_emits(monkeypatch):
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    t = (now - timedelta(minutes=10)).replace(tzinfo=None)
    first = {'time': t}
    second = {'time': t + timedelta(minutes=5)}
    status = {'quote_time_utc': (now - timedelta(minutes=10)).replace(tzinfo=None).isoformat()}
    monitor = live_alerts.LiveAlerts(200, 1)
    calls = []
    monkeypatch.setattr(monitor.alerter, 'observe', lambda *args, **kwargs: calls.append(True))
    monitor.submit([first], status)
    monitor.submit([first, second], status)
    monitor.jobs.join()
    assert not calls and 'stale' in monitor.status()['warning']


def test_overdue_closed_m5_bar_never_emits(monkeypatch):
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    t = (now - timedelta(minutes=16)).replace(tzinfo=None)
    first = {'time': t}
    second = {'time': t + timedelta(minutes=5)}  # closed six minutes ago
    status = {'active': True, 'connected': True, 'quote_fresh': True,
              'market_data_stale': False, 'quote_time_utc': now.replace(tzinfo=None).isoformat()}
    monitor = live_alerts.LiveAlerts(200, 1)
    calls = []
    monkeypatch.setattr(monitor.alerter, 'observe', lambda *args, **kwargs: calls.append(True))
    monitor.submit([first], status)
    monitor.submit([first, second], status)
    monitor.jobs.join()
    assert not calls and 'stale' in monitor.status()['warning']


def test_regime_pipeline_disables_legacy_telegram_sends(monkeypatch):
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '1')
    monkeypatch.setenv('GOLD_REGIME_ALERTS', '1')
    monitor = live_alerts.LiveAlerts(200, 1)
    assert not monitor.send_enabled and not monitor.alerter.send_enabled
