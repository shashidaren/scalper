from datetime import datetime, timedelta, timezone

from gold_bot import regime

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def market():
    start = (NOW - timedelta(minutes=5 * 1200)).replace(tzinfo=None)
    bars = []
    for i in range(1200):
        price = 2000 + i * .01
        bars.append({'time': start + timedelta(minutes=5 * i), 'open': price,
                     'high': price + .2, 'low': price - .2, 'close': price + .01,
                     'volume': 100, 'spread': .1})
    status = {'active': True, 'connected': True, 'quote_fresh': True,
              'market_data_stale': False, 'quote_age_seconds': 0, 'received_age_seconds': 0, 'point_size': .01, 'bid': 2012, 'ask': 2012.1}
    news = {'complete': True, 'fetched_at': NOW.isoformat(),
            'coverage_start': (NOW - timedelta(days=1)).isoformat(),
            'coverage_end': (NOW + timedelta(days=7)).isoformat(), 'events': []}
    return bars, status, news


def test_favorable_requires_all_five_and_trend_alignment():
    bars, status, news = market()
    result = regime.evaluate(bars, status, news, 'trend-long', now=NOW)
    assert result['state'] == 'FAVORABLE', result
    assert set(result['checks']) == {'spread', 'news', 'session', 'volatility', 'regime'}
    assert regime.evaluate(bars, status, news, 'trend-short', now=NOW)['state'] == 'UNFAVORABLE'
    assert regime.evaluate(bars, status, news, None, now=NOW)['state'] == 'UNFAVORABLE'


def test_spread_threshold_and_stale_feed_fail_closed():
    bars, status, news = market()
    status['ask'] = status['bid'] + .2  # 20 points > 1.5 times median of 10
    assert not regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['spread']['ok']
    status['ask'] = status['bid'] + .31  # > configured 30 points
    assert not regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['spread']['ok']
    status['quote_fresh'] = False
    result = regime.evaluate(bars, status, news, 'trend-long', NOW)
    assert result['state'] == 'UNFAVORABLE'
    assert not result['checks']['volatility']['ok']


def test_news_window_boundaries_and_missing_calendar():
    bars, status, news = market()
    assert not regime.evaluate(bars, status, None, 'trend-long', NOW)['checks']['news']['ok']
    for delta, blocked in [(30, True), (31, False), (-20, True), (-21, False)]:
        news['events'] = [{'name': 'CPI', 'time': (NOW + timedelta(minutes=delta)).isoformat(), 'exact': True}]
        check = regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['news']
        assert check['ok'] is not blocked, check
    news['events'] = [{'name': 'FOMC', 'time': NOW.isoformat(), 'exact': False}]
    assert not regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['news']['ok']
    news['fetched_at'] = (NOW - timedelta(minutes=6)).isoformat()
    assert not regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['news']['ok']


def test_session_weekend_and_insufficient_or_gapped_history():
    bars, status, news = market()
    for now in (NOW.replace(hour=6), NOW.replace(hour=17), NOW.replace(day=12)):
        assert not regime.evaluate(bars, status, news, 'trend-long', now)['checks']['session']['ok']
    assert not regime.evaluate(bars[-200:], status, news, 'trend-long', NOW)['checks']['regime']['ok']
    del bars[-100]
    assert not regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['regime']['ok']


def test_atr_ratio_detects_abnormal_volatility():
    bars, status, news = market()
    for b in bars[-12:]:
        b['high'] += 10
        b['low'] -= 10
    check = regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['volatility']
    assert not check['ok'] and check['h1_ratio'] > 2.2


def test_history_diagnostics_reports_gaps_without_relaxing_gate():
    bars, status, news = market()
    del bars[-100]
    result = regime.evaluate(bars, status, news, 'trend-long', NOW)
    diag = result['data_quality']
    assert diag['m5_bars'] == 1199 and diag['recent_gaps'][-1]['missing_minutes'] == 5
    assert diag['timeframes']['H1']['latest_contiguous'] < 50
    assert result['state'] == 'UNFAVORABLE'


SESSIONS = {'utc_offset_minutes': 120,
            'sessions': [{'day_of_week': d, 'from_seconds': 3600, 'to_seconds': 86340}
                         for d in range(1, 6)]}


def _is_open(moment):
    server = moment + timedelta(minutes=120)
    seconds = server.hour * 3600 + server.minute * 60
    return server.weekday() < 5 and 3600 <= seconds < 86340


def market_with_broker_hours(count=1400):
    """Weekly 01:00-23:59 server quotes like the reported GOLD schedule."""
    bars, stamp = [], NOW - timedelta(minutes=5)
    while len(bars) < count:
        if _is_open(stamp):
            price = 2000 + (count - len(bars)) * .01
            bars.append({'time': stamp, 'open': price, 'high': price + .2,
                         'low': price - .2, 'close': price + .01,
                         'volume': 100, 'spread': .1})
        stamp -= timedelta(minutes=5)
    _, status, news = market()
    return list(reversed(bars)), status, news


def test_reported_broker_closures_restore_history_otherwise_strict():
    bars, status, news = market_with_broker_hours()
    strict = regime.evaluate(bars, status, news, 'trend-long', NOW)
    assert strict['broker_sessions'] is False
    assert not strict['checks']['volatility']['ok'] and not strict['checks']['regime']['ok']
    relaxed = regime.evaluate(bars, status, news, 'trend-long', NOW, sessions=SESSIONS)
    assert relaxed['broker_sessions'] is True
    assert relaxed['checks']['volatility']['ok'], relaxed['checks']['volatility']
    assert relaxed['checks']['regime']['ok'], relaxed['checks']['regime']
    # Session metadata only excuses slots the broker reports closed.
    del bars[-40]
    gap = regime.evaluate(bars, status, news, 'trend-long', NOW, sessions=SESSIONS)
    assert not gap['checks']['volatility']['ok'] or not gap['checks']['regime']['ok']


def test_malformed_or_missing_broker_sessions_fall_back_to_strict_history():
    bars, status, news = market_with_broker_hours()
    for broken in ({'utc_offset_minutes': 120, 'sessions': [{'day_of_week': 9, 'from_seconds': 1, 'to_seconds': 2}]},
                   {'utc_offset_minutes': 120, 'sessions': []},
                   {'utc_offset_minutes': 120, 'sessions': [{'day_of_week': 1, 'from_seconds': 0, 'to_seconds': 86400}] * 60}):
        result = regime.evaluate(bars, status, news, 'trend-long', NOW, sessions=broken)
        assert result['broker_sessions'] is False, broken
        assert not result['checks']['regime']['ok']


def test_spread_uses_median_with_wider_absolute_cap():
    bars, status, news = market()
    # Median of the last 20 bar spreads is 10 points.
    status['ask'] = status['bid'] + .60          # 60 points, but 6x the 10-point median
    check = regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['spread']
    assert not check['ok'], check                          # median rule still catches widening
    status['ask'] = status['bid'] + .14          # 14 points, under 1.5x median
    assert regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['spread']['ok']
    status['ask'] = status['bid'] + .80          # over the absolute cap
    assert not regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['spread']['ok']


def test_news_blocks_only_named_majors_whatever_the_importance_label():
    bars, status, news = market()
    def event(name, importance, delta=0, exact=True):
        return {'name': name, 'importance': importance, 'exact': exact,
                'time': (NOW + timedelta(minutes=delta)).isoformat()}
    for name in ('Wholesale Inventories m/m', 'EIA Crude Oil Stocks Change',
                 'Existing Home Sales', 'ADP Employment Change'):
        news['events'] = [event(name, 3)]
        assert regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['news']['ok'], name
    for name in ('CPI m/m', 'Core PPI y/y', 'Non-Farm Payrolls', 'FOMC Statement',
                 'Federal Funds Rate', 'Retail Sales m/m', 'Fed Chair Powell Speaks'):
        news['events'] = [event(name, 1)]
        assert not regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['news']['ok'], name
    # An uncertain time for a named major still blocks around that day.
    news['events'] = [event('CPI y/y', 2, exact=False)]
    assert not regime.evaluate(bars, status, news, 'trend-long', NOW)['checks']['news']['ok']


def test_data_quality_key_does_not_collide_with_scoreboard_history():
    bars, status, news = market()
    result = regime.evaluate(bars, status, news, 'trend-long', NOW)
    assert 'data_quality' in result and 'history' not in result


def test_result_reports_whether_the_feed_was_live():
    bars, status, news = market()
    assert regime.evaluate(bars, status, news, 'trend-long', NOW)['live'] is True
    status['connected'] = False
    assert regime.evaluate(bars, status, news, 'trend-long', NOW)['live'] is False
