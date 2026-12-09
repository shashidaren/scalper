from gold_bot.risk_estimate import estimate


def snapshot():
    return {'equity': 1000, 'currency': 'USD', 'volume_min': .01, 'volume_max': 10,
            'volume_step': .01, 'tick_size': .01, 'buy_loss_per_tick_min_lot': .01,
            'sell_loss_per_tick_min_lot': .02}


def test_explicit_equity_risk_uses_directional_broker_values_and_rounds_down():
    buy = estimate(snapshot(), 'long', 4000, 3999, .5)
    sell = estimate(snapshot(), 'short', 4000, 4001, .5)
    assert buy['ok'] and buy['budget'] == '5.0' and buy['lots'] == '0.01'
    assert sell['ok'] and sell['lots'] == '0.01'
    assert float(sell['estimated_loss']) <= 5


def test_minimum_lot_is_never_rounded_up_and_limits_are_enforced():
    s = snapshot()
    s['equity'] = 1
    assert not estimate(s, 'long', 4000, 3999, .5)['ok']
    s['equity'] = 1000000
    s['volume_max'] = .02
    assert estimate(s, 'long', 4000, 3999, .5)['lots'] == '0.01'
    s['volume_min'] = .015
    assert not estimate(s, 'long', 4000, 3999, .5)['ok']


def test_invalid_data_policy_direction_and_stops_fail_closed():
    s = snapshot()
    for args in [('short', 4000, 3999, .5), ('long', 4000, 4001, .5),
                 ('long', 4000, 3999, 0), ('long', 4000, 3999, 6),
                 ('other', 4000, 3999, .5)]:
        assert not estimate(s, *args)['ok']
    s['equity'] = float('nan')
    assert not estimate(s, 'long', 4000, 3999, .5)['ok']


def test_lot_cap_is_never_exceeded_or_rounded_up():
    s = snapshot()
    result = estimate(s, 'long', 4000, 3999, .5)
    assert result['ok'] and result['lots'] == result['max_lots'] == '0.01'
    s['volume_min'] = .02
    s['volume_step'] = .01
    result = estimate(s, 'long', 4000, 3999, .5)
    assert not result['ok'] and 'cap' in result['reason']
    s = snapshot()
    s['equity'] = 1
    assert not estimate(s, 'long', 4000, 3999, .5)['ok']
    s = snapshot()
    s['volume_min'] = .001
    s['volume_step'] = .001
    s['equity'] = 1
    assert not estimate(s, 'long', 4000, 3999, .5)['ok']


def test_smaller_broker_step_can_produce_less_than_cap():
    s = snapshot()
    s.update(equity=100, volume_min=.001, volume_step=.001,
             buy_loss_per_tick_min_lot=.001)
    result = estimate(s, 'long', 4000, 3999, .5)
    assert result['ok'] and result['lots'] == '0.005'
    assert float(result['estimated_loss']) <= float(result['budget'])
