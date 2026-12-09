from gold_bot.regime_alerts import RegimeAlerts
from datetime import datetime, timezone


class FakeTelegram:
    enabled = True
    def __init__(self): self.messages = []
    def stamp(self): return 'test time'
    def send(self, message): self.messages.append(message); return True


def result(state):
    ok = state == 'FAVORABLE'
    return {'state': state, 'asof_utc': datetime.now(timezone.utc).isoformat(),
            'checks': {k: {'ok': ok, 'detail': k} for k in ('regime', 'volatility', 'spread', 'session', 'news')}}


def test_alerts_only_transition_once_and_setups_only_on_green(tmp_path, monkeypatch):
    monkeypatch.setenv('GOLD_REGIME_ALERTS', '1')
    tg = FakeTelegram()
    m = RegimeAlerts(None, tmp_path / 'state.json', tg, start=False)
    sample = [result('UNFAVORABLE'), '00:00', None]
    monkeypatch.setattr(m, '_sample', lambda: tuple(sample))
    m.tick(); m.tick()
    assert not tg.messages
    sample[:] = [result('FAVORABLE'), '00:00', None]
    m.tick(); m.tick()
    assert len(tg.messages) == 1 and 'GREEN LIGHT' in tg.messages[0]
    setup = {'side':'BUY', 'stop_distance':1, 'atr':1, 'entry':100, 'stop':99}
    sample[:] = [result('FAVORABLE'), '00:05', setup]
    m.tick(); m.tick()
    assert len(tg.messages) == 2 and 'BUY SETUP' in tg.messages[-1]
    sample[1] = '00:10'
    m.tick()
    assert len(tg.messages) == 2
    sample[:] = [result('UNFAVORABLE'), '00:15', setup]
    m.tick(); m.tick()
    assert len(tg.messages) == 3 and 'STAND DOWN' in tg.messages[-1]


def test_superseded_green_is_not_sent(tmp_path, monkeypatch):
    monkeypatch.setenv('GOLD_REGIME_ALERTS', '1')
    tg = FakeTelegram()
    m = RegimeAlerts(None, tmp_path / 'state.json', tg, start=False)
    samples = iter([(result('FAVORABLE'), '00:00', None), (result('UNFAVORABLE'), '00:00', None)])
    monkeypatch.setattr(m, '_sample', lambda: next(samples))
    m.tick()
    assert len(tg.messages) == 1 and 'STAND DOWN' in tg.messages[0]
    assert m.store.state == 'UNFAVORABLE'
