from gold_bot.regime_state import StateStore


def test_persisted_transitions_and_no_restart_setup_replay(tmp_path):
    path = tmp_path / 'state.json'
    s = StateStore(path)
    assert s.update('UNFAVORABLE', '2026-01-01T00:00') == []
    assert s.update('FAVORABLE', '2026-01-01T00:00', 'BUY') == ['FAVORABLE']
    assert s.update('FAVORABLE', '2026-01-01T00:00', 'BUY') == []
    assert s.update('FAVORABLE', '2026-01-01T00:05', 'BUY') == ['SETUP:BUY']
    assert s.update('UNFAVORABLE', '2026-01-01T00:10', 'BUY') == ['UNFAVORABLE']
    assert s.update('UNFAVORABLE', '2026-01-01T00:15', 'BUY') == []
    assert StateStore(path).state == 'UNFAVORABLE'
    assert s.update('FAVORABLE', '2026-01-01T00:15') == ['FAVORABLE']
    resumed = StateStore(path)
    assert resumed.update('FAVORABLE', '2026-01-01T00:20', 'SELL') == []
    assert resumed.update('UNFAVORABLE', '2026-01-01T00:20') == ['UNFAVORABLE']


def test_storage_failure_never_emits_or_stays_green(tmp_path):
    parent = tmp_path / 'not_a_directory'
    parent.write_text('x')
    s = StateStore(parent / 'state.json')
    assert s.update('FAVORABLE', '1', 'BUY') == []
    assert s.state == 'UNFAVORABLE' and not s.durable


def test_repeated_setup_not_reannounced_each_bar(tmp_path):
    s = StateStore(tmp_path / 'state.json')
    s.update('UNFAVORABLE', '00:00')
    s.update('FAVORABLE', '00:00')
    assert s.update('FAVORABLE', '00:05', 'BUY') == ['SETUP:BUY']
    assert s.update('FAVORABLE', '00:10', 'BUY') == []
    assert s.update('FAVORABLE', '00:15', None) == []
    assert s.update('FAVORABLE', '00:20', 'BUY') == ['SETUP:BUY']
