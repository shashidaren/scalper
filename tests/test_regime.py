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
    diag = result['history']
    assert diag['m5_bars'] == 1199 and diag['recent_gaps'][-1]['missing_minutes'] == 5
    assert diag['timeframes']['H1']['latest_contiguous'] < 50
    assert result['state'] == 'UNFAVORABLE'
