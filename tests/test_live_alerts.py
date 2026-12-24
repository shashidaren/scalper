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


def test_first_fresh_snapshot_recovers_persisted_journal_outcome(monkeypatch, tmp_path):
    from gold_bot.journal import Journal

    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setenv('GOLD_JOURNAL', '0')
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    signal = (now - timedelta(minutes=15)).replace(tzinfo=None)

    def bar(ts, high=101, low=99):
        return {'time': ts, 'open': 100, 'high': high, 'low': low,
                'close': 100, 'volume': 10, 'spread': .1}

    history = [bar(signal), bar(signal + timedelta(minutes=5), high=103),
               bar(signal + timedelta(minutes=10))]
    status = {'active': True, 'connected': True, 'market_data_stale': False,
              'quote_fresh': True, 'quote_time_utc': now.replace(tzinfo=None).isoformat()}
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        path = tmp_path / 'journal.jsonl'
        journal = Journal(enabled=True, send_telegram=False, path=path)
        journal.open_from_record({
            'event': 'CONSENSUS_READY', 'time': signal.isoformat(), 'side': 'long',
            'entry': 100, 'stop': 98, 't1': 102,
        }, 'CONSENSUS_READY')
        monitor.journal = Journal(enabled=True, send_telegram=False, path=path)
        monitor.submit(history, status)  # baseline snapshot is enough for journal recovery
        monitor.jobs.join()
        stored = Journal(enabled=False, send_telegram=False, path=path)
        assert stored.closed[0]['outcome'] == 'tp1'
        assert stored.closed[0]['bars_held'] == 1
        assert not stored.open_trades
    finally:
        monitor.stop()


def test_prior_day_zone_alert_is_journaled_at_the_live_ask(monkeypatch, tmp_path):
    from gold_bot.journal import Journal

    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    t = (now - timedelta(minutes=10)).replace(tzinfo=None)
    bars = [{'time': t + timedelta(minutes=5 * n), 'open': 100, 'high': 101, 'low': 99,
             'close': 100.5, 'volume': 10, 'spread': .2} for n in range(2)]
    status = {'active': True, 'connected': True, 'market_data_stale': False,
              'quote_fresh': True, 'bid': 100.5, 'ask': 100.7, 'spread': .2,
              'quote_time_utc': now.replace(tzinfo=None).isoformat()}
    zone = {'event': 'TRIGGER', 'time': bars[1]['time'].isoformat(), 'side': 'long',
            'price': 100.5, 'entry': 99.5, 'stop': 98.0, 't1': 103.0, 'risk': 1.5}
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        monitor.journal = Journal(enabled=True, send_telegram=False,
                                  path=tmp_path / 'journal.jsonl')
        monkeypatch.setattr(live_alerts.live_guide, 'compute', lambda *a: {'ok': True})
        monkeypatch.setattr(monitor.alerter, 'observe',
                            lambda *a, **k: [{'event': 'STALK', 'side': None}, zone])
        monitor.submit(bars[:1], status)
        monitor.submit(bars, status)
        monitor.jobs.join()
        booked = [r for r in monitor.journal.opened if r['source'] == 'ZONE_TRIGGER']
        assert [(r['entry'], r['plan_entry'], r['risk']) for r in booked] == [
            (100.7, 99.5, 2.7)]
        assert 'fill' not in zone          # the dashboard's own feed is untouched
    finally:
        monitor.stop()


def test_opt_in_is_read_after_dotenv(monkeypatch, tmp_path):
    """GOLD_LIVE_ALERTS=1 in .env must work like the service environment."""
    env = tmp_path / '.env'
    env.write_text('GOLD_LIVE_ALERTS=1\nTELEGRAM_BOT_TOKEN=t\nTELEGRAM_CHAT_ID=c\n')
    monkeypatch.delenv('GOLD_LIVE_ALERTS', raising=False)
    monkeypatch.delenv('TELEGRAM_BOT_TOKEN', raising=False)
    monkeypatch.delenv('TELEGRAM_CHAT_ID', raising=False)
    monkeypatch.setattr(live_alerts.notify, 'ENV_FILE', env)
    monitor = live_alerts.LiveAlerts(200, 1)
    status = monitor.status()
    assert status['telegram_opt_in'] is True
    assert status['telegram_enabled'] is True
    assert status['telegram']['token_set'] and status['telegram']['chat_id_set']


def test_status_reports_why_sending_is_off(monkeypatch, tmp_path):
    monkeypatch.setattr(live_alerts.notify, 'ENV_FILE', tmp_path / 'missing.env')
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.delenv('TELEGRAM_BOT_TOKEN', raising=False)
    monkeypatch.delenv('TELEGRAM_CHAT_ID', raising=False)
    status = live_alerts.LiveAlerts(200, 1).status()
    assert status['telegram_opt_in'] is False
    assert status['telegram']['enabled'] is False
    assert status['telegram']['last_error'] is None


def test_environment_opt_in_beats_dotenv_off(monkeypatch, tmp_path):
    """An explicit environment value is not overridden by .env (setdefault)."""
    env = tmp_path / '.env'
    env.write_text('GOLD_LIVE_ALERTS=0\n')
    monkeypatch.setattr(live_alerts.notify, 'ENV_FILE', env)
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '1')
    assert live_alerts.LiveAlerts(200, 1).status()['telegram_opt_in'] is True


def test_any_non_one_value_keeps_alerts_off(monkeypatch, tmp_path):
    monkeypatch.setattr(live_alerts.notify, 'ENV_FILE', tmp_path / 'missing.env')
    for value in ('true', 'yes', '2', ''):
        monkeypatch.setenv('GOLD_LIVE_ALERTS', value)
        assert live_alerts.LiveAlerts(200, 1).status()['telegram_opt_in'] is False


def test_choch_block_is_present_even_when_its_alerts_are_off(monkeypatch):
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setenv('GOLD_CHOCH_ALERTS', '0')
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        status = monitor.status()
        assert 'choch' in status
        assert status['choch']['enabled'] is False
        assert status['choch']['dashboard']['state'] == 'IDLE'
        assert monitor.choch_status()['alerts']['enabled'] is False
        # The dashboard block is served even though pushes are off.
        assert monitor.choch_status()['state'] == 'IDLE'
    finally:
        monitor.stop()


def test_live_worker_records_outcome_for_datetime_bar(monkeypatch, tmp_path):
    from gold_bot.journal import Journal

    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setenv('GOLD_JOURNAL', '0')
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    signal = (now - timedelta(minutes=10)).replace(tzinfo=None)
    def bar(ts, low):
        return {'time': ts, 'open': 100, 'high': 101, 'low': low,
                'close': 100, 'volume': 10, 'spread': .1}
    first, second = bar(signal, 99), bar(signal + timedelta(minutes=5), 97)
    status = {'active': True, 'connected': True, 'market_data_stale': False,
              'quote_fresh': True, 'quote_time_utc': now.replace(tzinfo=None).isoformat()}
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        path = tmp_path / 'journal.jsonl'
        monitor.journal = Journal(enabled=True, send_telegram=False, path=path)
        monitor.journal.open_from_record({
            'event': 'CONSENSUS_READY', 'time': signal.isoformat(), 'side': 'long',
            'entry': 100, 'stop': 98, 't1': 102,
        }, 'CONSENSUS_READY')
        monkeypatch.setattr(live_alerts.live_guide, 'compute', lambda *args: {'ok': True})
        monkeypatch.setattr(monitor.alerter, 'observe', lambda *args, **kwargs: [])
        monkeypatch.setattr(monitor.consensus_alerter, 'observe', lambda *args, **kwargs: [])
        monitor.submit([first], status)
        monitor.submit([first, second], status)
        monitor.jobs.join()
        assert monitor.status()['last_processed'] == second['time'].isoformat()
        stored = Journal(enabled=False, send_telegram=False, path=path)
        assert stored.closed[0]['outcome'] == 'stop'
        assert stored.closed[0]['bars_held'] == 1
    finally:
        monitor.stop()


def _zone_now_block(cid="order_block|short|4000.00|4010.00|2026-01-15T09:00:00"):
    return {"primary": {
        "id": cid, "side": "short", "kind": "Order block (M5)",
        "now": True, "state": "CONFIRMED",
        "plan": {"entry": 4005.0, "stop": 4010.5, "risk": 5.5,
                 "targets": [4000.0, 3995.0, 3990.0]},
        "confluence": [{"passed": True}, {"passed": True}, {"passed": False}]}}


def test_zone_call_journaled_once_per_candidate(monkeypatch, tmp_path):
    """First BUY/SELL NOW opens one ZONE_CALL journal entry; repeats don't.

    Also: not-NOW primaries and a disabled journal record nothing.
    """
    from gold_bot.journal import Journal

    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setenv('GOLD_JOURNAL', '1')
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        path = tmp_path / 'journal.jsonl'
        monitor.journal = Journal(enabled=True, send_telegram=False, path=path)
        t = datetime(2026, 1, 15, 9, 30)
        bars = [{'time': t, 'open': 4005, 'high': 4006, 'low': 4004,
                 'close': 4005, 'volume': 10, 'spread': 0.2}]
        status = {'active': True, 'connected': True, 'quote_fresh': True,
                  'market_data_stale': False, 'bid': 4004.9, 'ask': 4005.1,
                  'point_size': 0.01, 'quote_time_utc': t.isoformat()}
        monkeypatch.setattr(live_alerts.structure, 'read',
                            lambda *a, **k: {'ready': True})
        monkeypatch.setattr(live_alerts.consensus, 'analyze',
                            lambda *a, **k: {'ready': True, 'buy_votes': 2,
                                             'sell_votes': 5, 'total_votes': 7})
        monkeypatch.setattr(live_alerts.zone_calls, 'evaluate',
                            lambda *a, **k: _zone_now_block())
        opened = monitor._journal_zone_call(bars, status, {'ok': False})
        assert opened and opened['source'] == 'ZONE_CALL'
        assert opened['side'] == 'short' and opened['tp1'] == 4000.0
        assert opened['votes_for'] == 5 and opened['strength'] == 'zone NOW'
        # A sell is booked at the live bid; the zone's middle is only noted.
        assert opened['entry'] == 4004.9 and opened['plan_entry'] == 4005.0
        assert '2/3 zone checks' in opened['confluence']
        # Same candidate lit again next bar: still exactly one entry.
        assert monitor._journal_zone_call(bars, status, {'ok': False}) is None
        assert len(monitor.journal.open_trades) == 1
        assert monitor.status()['zone_calls_journal']['open'] == 1
        assert monitor.status()['zone_calls_journal']['recorded_candidates'] == 1
        # A different candidate records separately.
        monkeypatch.setattr(live_alerts.zone_calls, 'evaluate',
                            lambda *a, **k: _zone_now_block('fvg|long|1|2|x'))
        assert monitor._journal_zone_call(bars, status, {'ok': False}) is not None
        assert len(monitor.journal.open_trades) == 2
    finally:
        monitor.stop()


def test_zone_call_not_journaled_when_not_now_or_disabled(monkeypatch, tmp_path):
    from gold_bot.journal import Journal

    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setenv('GOLD_JOURNAL', '0')
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        t = datetime(2026, 1, 15, 9, 30)
        bars = [{'time': t, 'open': 4005, 'high': 4006, 'low': 4004,
                 'close': 4005, 'volume': 10, 'spread': 0.2}]
        status = {'active': True, 'connected': True, 'quote_fresh': True,
                  'market_data_stale': False, 'bid': 4004.9, 'ask': 4005.1,
                  'point_size': 0.01, 'quote_time_utc': t.isoformat()}
        monkeypatch.setattr(live_alerts.structure, 'read',
                            lambda *a, **k: {'ready': True})
        monkeypatch.setattr(live_alerts.consensus, 'analyze',
                            lambda *a, **k: {'ready': False})
        watching = _zone_now_block()
        watching['primary']['now'] = False
        monkeypatch.setattr(live_alerts.zone_calls, 'evaluate',
                            lambda *a, **k: watching)
        # Journal disabled (default opt-in path): nothing recorded.
        assert monitor._journal_zone_call(bars, status, {'ok': False}) is None
        # Enable journaling: a watching (not NOW) zone still records nothing.
        monitor.journal = Journal(enabled=True, send_telegram=False,
                                  path=tmp_path / 'j.jsonl')
        assert monitor._journal_zone_call(bars, status, {'ok': False}) is None
        assert not monitor.journal.open_trades
        # Stale feed: nothing, even on NOW.
        monkeypatch.setattr(live_alerts.zone_calls, 'evaluate',
                            lambda *a, **k: _zone_now_block())
        stale = {**status, 'quote_fresh': False}
        assert monitor._journal_zone_call(bars, stale, {'ok': False}) is None
        assert not monitor.journal.open_trades
    finally:
        monitor.stop()
