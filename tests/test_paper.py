from datetime import datetime, timedelta, timezone
import json
import threading

import pytest

from gold_bot import paper, live_alerts


def quote(t, bid=100, ask=100.2):
    return {'quote_time_utc': t.isoformat(), 'bid': bid, 'ask': ask}


def signal(side='long'):
    return {'event': 'CONSENSUS_READY', 'time': (datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat(),
            'side': side, 'stop': 99 if side == 'long' else 101.2,
            't1': 102 if side == 'long' else 98}


def test_long_entry_spread_stop_risk_and_persistence(tmp_path):
    p = paper.PaperSimulator(enabled=True, path=tmp_path / 'p.jsonl')
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    p.quote(quote(t))
    p.open_signal(signal(), 'CONSENSUS_READY', quote(t))
    pos = p.position
    assert pos['entry'] == pytest.approx(100.25)
    assert pos['ounces'] * (pos['entry'] - pos['stop'] + paper.STOP_SLIP) == pytest.approx(2)
    p.open_signal(signal(), 'CONSENSUS_READY', quote(t))
    assert len(p.trades) == 1  # one position at a time
    p.quote(quote(t + timedelta(seconds=30), bid=99, ask=99.2))
    assert p.trades[0]['outcome'] == 'stop'
    assert p.trades[0]['pnl'] == pytest.approx(-2)
    assert p.balance == pytest.approx(198)
    reloaded = paper.PaperSimulator(enabled=True, path=p.path)
    assert reloaded.balance == pytest.approx(198)
    assert not reloaded.position and not reloaded.halted


def test_short_target_and_spread(tmp_path):
    p = paper.PaperSimulator(enabled=True, path=tmp_path / 'p.jsonl')
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    p.quote(quote(t))
    p.open_signal(signal('short'), 'ZONE_TRIGGER', quote(t))
    assert p.position['entry'] == pytest.approx(99.95)
    p.quote(quote(t + timedelta(seconds=30), bid=97.7, ask=97.9))
    assert p.trades[0]['outcome'] == 'tp1'
    assert p.trades[0]['exit'] == pytest.approx(97.95)
    assert p.balance > 200


def test_timeout_uses_first_quote_after_30_minutes(tmp_path):
    p = paper.PaperSimulator(enabled=True, path=tmp_path / 'p.jsonl')
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    p.quote(quote(t)); p.open_signal(signal(), 'CONSENSUS_READY', quote(t))
    for i in range(1, 30):
        p.quote(quote(t + timedelta(minutes=i)))
        assert p.position
    p.quote(quote(t + timedelta(minutes=30)))
    assert p.trades[0]['outcome'] == 'timeout'
    assert p.trades[0]['exit'] == pytest.approx(99.95)


def test_gap_and_restart_leave_the_trade_out_and_carry_on(tmp_path):
    path = tmp_path / 'p.jsonl'
    p = paper.PaperSimulator(enabled=True, path=path)
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    p.quote(quote(t)); p.open_signal(signal(), 'CONSENSUS_READY', quote(t))
    p.quote(quote(t + timedelta(seconds=121)))
    assert not p.halted and p.balance == 200 and p.trades[0]['outcome'] == 'unknown'
    assert p.status()['unknown'] == 1 and not p.position
    p = paper.PaperSimulator(enabled=True, path=path)
    assert not p.halted and p.balance == 200
    p.quote(quote(t)); p.open_signal(signal(), 'CONSENSUS_READY', quote(t))
    assert p.position and len(p.trades) == 2
    restarted = paper.PaperSimulator(enabled=True, path=path)
    assert not restarted.halted and restarted.balance == 200
    assert restarted.status()['unknown'] == 2 and not restarted.position


def test_invalid_or_delayed_entries_and_corrupt_ledger_fail_closed(tmp_path):
    p = paper.PaperSimulator(enabled=True, path=tmp_path / 'p.jsonl')
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    p.quote(quote(t))
    p.open_signal({**signal(), 'stop': 101}, 'CONSENSUS_READY', quote(t))
    assert not p.position
    # The decision candle must already be closed at the sampled quote.
    p.open_signal({**signal(), 'time': t.isoformat()}, 'CONSENSUS_READY', quote(t))
    assert not p.position
    old = t - timedelta(minutes=3)
    p.last_quote = old
    p.open_signal(signal(), 'CONSENSUS_READY', quote(old))
    assert not p.position
    p.path.write_text('{broken\n')
    broken = paper.PaperSimulator(enabled=True, path=p.path)
    assert broken.halted and broken.balance is None


def test_worker_paper_signals_and_quotes_even_without_new_bar(monkeypatch, tmp_path):
    monkeypatch.setenv('GOLD_PAPER', '1')
    monkeypatch.setenv('GOLD_JOURNAL', '0')
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setattr(paper, 'PAPER_FILE', tmp_path / 'p.jsonl')
    now = datetime.now(timezone.utc).replace(microsecond=0)
    bar_time = (now - timedelta(minutes=10)).replace(tzinfo=None)
    def bar(t):
        return {'time': t, 'open': 100, 'high': 101, 'low': 99,
                'close': 100, 'volume': 10, 'spread': .2}
    first, second = bar(bar_time), bar(bar_time + timedelta(minutes=5))
    t = (now - timedelta(seconds=10)).replace(tzinfo=None)
    status = {**quote(t), 'active': True, 'connected': True,
              'market_data_stale': False, 'quote_fresh': True}
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        monkeypatch.setattr(live_alerts.live_guide, 'compute', lambda *args: {'ok': False})
        monkeypatch.setattr(monitor.consensus_alerter, 'observe', lambda *args, **kw: [signal()])
        monitor.submit([first], status)
        monitor.submit([first, second], status)
        monitor.jobs.join()
        assert monitor.paper.position is not None
        exit_status = {**status, **quote(t + timedelta(seconds=5), bid=99, ask=99.2)}
        monitor.submit([first, second], exit_status)
        monitor.jobs.join()
        assert monitor.status()['paper']['trades'][0]['outcome'] == 'stop'
        assert len([json.loads(x) for x in monitor.paper.path.read_text().splitlines()]) == 2
    finally:
        monitor.stop()


def test_disabled_simulator_never_modifies_ledger(tmp_path):
    path = tmp_path / 'p.jsonl'
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    running = paper.PaperSimulator(enabled=True, path=path)
    running.quote(quote(t)); running.open_signal(signal(), 'CONSENSUS_READY', quote(t))
    before = path.read_text()
    disabled = paper.PaperSimulator(enabled=False, path=path)
    disabled.quote(quote(t + timedelta(seconds=30), bid=99, ask=99.2))
    disabled.unknown('Feed gap')
    assert path.read_text() == before


def test_paper_storage_failure_does_not_interrupt_live_worker(monkeypatch, tmp_path):
    monkeypatch.setenv('GOLD_PAPER', '1')
    monkeypatch.setenv('GOLD_JOURNAL', '0')
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setattr(paper, 'PAPER_FILE', tmp_path / 'p.jsonl')
    now = datetime.now(timezone.utc).replace(microsecond=0)
    t = (now - timedelta(minutes=10)).replace(tzinfo=None)
    def bar(ts):
        return {'time': ts, 'open': 100, 'high': 101, 'low': 99,
                'close': 100, 'volume': 10, 'spread': .2}
    first, second = bar(t), bar(t + timedelta(minutes=5))
    status = {**quote(now.replace(tzinfo=None)), 'active': True, 'connected': True,
              'market_data_stale': False, 'quote_fresh': True}
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        monkeypatch.setattr(live_alerts.live_guide, 'compute', lambda *args: {'ok': False})
        monkeypatch.setattr(monitor.consensus_alerter, 'observe', lambda *args, **kw: [signal()])
        def broken(*args):
            raise OSError('disk unavailable')
        monkeypatch.setattr(monitor.paper, '_append', broken)
        monitor.submit([first], status); monitor.submit([first, second], status)
        monitor.jobs.join()
        assert monitor.status()['last_processed'] == second['time'].isoformat()
        assert monitor.status()['paper']['halted'] is True
        assert monitor.status()['paper']['balance'] is None
    finally:
        monitor.stop()


def test_worker_marks_position_unknown_on_stale_status(monkeypatch, tmp_path):
    monkeypatch.setenv('GOLD_PAPER', '1')
    monkeypatch.setenv('GOLD_JOURNAL', '0')
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setattr(paper, 'PAPER_FILE', tmp_path / 'p.jsonl')
    now = datetime.now(timezone.utc).replace(microsecond=0)
    t = (now - timedelta(minutes=10)).replace(tzinfo=None)
    def bar(ts):
        return {'time': ts, 'open': 100, 'high': 101, 'low': 99,
                'close': 100, 'volume': 10, 'spread': .2}
    first, second = bar(t), bar(t + timedelta(minutes=5))
    status = {**quote(now.replace(tzinfo=None)), 'active': True, 'connected': True,
              'market_data_stale': False, 'quote_fresh': True}
    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        monkeypatch.setattr(live_alerts.live_guide, 'compute', lambda *args: {'ok': False})
        monkeypatch.setattr(monitor.consensus_alerter, 'observe', lambda *args, **kw: [signal()])
        monitor.submit([first], status); monitor.submit([first, second], status)
        monitor.jobs.join()
        assert monitor.paper.position is not None
        monitor.submit([first, second], {**status, 'market_data_stale': True})
        monitor.jobs.join()
        assert not monitor.paper.halted and monitor.paper.balance == 200
        assert monitor.paper.trades[0]['outcome'] == 'unknown'
    finally:
        monitor.stop()


def _fresh_feed():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    start = (now - timedelta(minutes=11)).replace(tzinfo=None)   # both bars closed
    bars = [{'time': start + timedelta(minutes=5 * i), 'open': 100, 'high': 101,
             'low': 99, 'close': 100, 'volume': 10, 'spread': .2} for i in range(2)]
    status = {**quote((now - timedelta(seconds=10)).replace(tzinfo=None)),
              'active': True, 'connected': True, 'point_size': 0.01,
              'market_data_stale': False, 'quote_fresh': True}
    return bars, status


def test_worker_paper_bot_takes_a_buy_now_call(monkeypatch, tmp_path):
    monkeypatch.setenv('GOLD_PAPER', '1')
    monkeypatch.setenv('GOLD_JOURNAL', '1')
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setattr(paper, 'PAPER_FILE', tmp_path / 'p.jsonl')
    bars, status = _fresh_feed()
    block = {'primary': {'id': 'z1', 'side': 'long', 'kind': 'Order block (M5)',
                         'now': True, 'confluence': [],
                         'plan': {'entry': 100.2, 'stop': 99, 'risk': 1.2,
                                  'targets': [102]}}}
    monitor = live_alerts.LiveAlerts(200, 1)
    monitor.journal = live_alerts.Journal(enabled=True, send_telegram=False,
                                          path=tmp_path / 'j.jsonl')
    try:
        monkeypatch.setattr(live_alerts.live_guide, 'compute', lambda *a: {'ok': False})
        monkeypatch.setattr(monitor.consensus_alerter, 'observe', lambda *a, **k: [])
        monkeypatch.setattr(live_alerts.structure, 'read', lambda *a, **k: {'ready': True})
        monkeypatch.setattr(live_alerts.consensus, 'analyze', lambda *a, **k: {'ready': False})
        monkeypatch.setattr(live_alerts.zone_calls, 'evaluate', lambda *a, **k: block)
        monitor.submit(bars[:1], status)
        monitor.submit(bars, status)
        monitor.jobs.join()
        trade = monitor.status()['paper']['trades'][0]
        assert trade['source'] == 'ZONE_CALL' and trade['side'] == 'long'
        assert (trade['stop'], trade['target']) == (99, 102)
    finally:
        monitor.stop()


def test_quote_samples_never_pile_up_behind_a_slow_send(monkeypatch, tmp_path):
    monkeypatch.setenv('GOLD_PAPER', '1')
    monkeypatch.setenv('GOLD_JOURNAL', '0')
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setattr(paper, 'PAPER_FILE', tmp_path / 'p.jsonl')
    bars, status = _fresh_feed()
    started, release = threading.Event(), threading.Event()

    def slow_send(*args, **kwargs):
        started.set()
        release.wait(10)
        return []

    monitor = live_alerts.LiveAlerts(200, 1)
    try:
        monkeypatch.setattr(live_alerts.live_guide, 'compute', lambda *a: {'ok': False})
        monkeypatch.setattr(monitor.consensus_alerter, 'observe', slow_send)
        monitor.submit(bars[:1], status)
        monitor.submit(bars, status)
        assert started.wait(5)
        for _ in range(20):
            monitor.submit(bars, status)
        assert monitor.jobs.qsize() == 1 and monitor.generation == 0
    finally:
        release.set()
        monitor.stop()
