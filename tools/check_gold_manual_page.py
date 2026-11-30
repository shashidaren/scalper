#!/usr/bin/env python3
"""Check page/JSON integration with fake feeds; no network or engine writes."""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dashboard
import gold_view
import btc_view
from fastapi.testclient import TestClient

now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
def fetch(tf):
    minutes = {'1m': 1, '5m': 5, '15m': 15, '1h': 60, '1d': 1440}.get(tf, 5)
    bars = [{'time': (now - timedelta(minutes=minutes * (99 - i))).strftime('%Y-%m-%d %H:%M'),
             'open': 3000+i*.2, 'high': 3002+i*.2, 'low': 2999+i*.2,
             'close': 3001+i*.2, 'volume': 100} for i in range(100)]
    return {'bars': bars, 'source':'fake gold futures', 'meta':{}}
view = gold_view.build(tf='5m', data_dir=None, cache=None, fetcher=fetch, now=now,
                       spot_cache=None, spot_fetcher=lambda timeout: {'price': 4000})
assert view['manual_5m']['playbook']['available']
with patch.object(gold_view, 'build', return_value=view):
    with TestClient(dashboard.app) as client:
        r = client.get('/gold?tf=5m'); j = client.get('/api/gold?tf=5m').json()
assert r.status_code == 200
for snippet in ('Manual Gold CFD Risk Preview', 'gold-primary-entry', 'gold-ladder-spot',
                'gold-calc-contract', 'gold-calc-spread', 'gold-copy-primary', 'Entry zone'):
    assert snippet in r.text, snippet
assert j['manual_5m']['playbook']['price'] != j['spot_proxy']['price']
assert 'sizing' not in j['manual_5m']['playbook']['recommended']
offline = btc_view.build(tf='1h', live_fetch=False, data_dir=None, cache=None)
with patch.object(btc_view, 'build', return_value=offline):
    with TestClient(dashboard.app) as client:
        page = client.get('/btc').text
        assert '<h1>Bitcoin Price Movements</h1>' in page
        assert 'Gold Scalper Dashboard — Bitcoin Price Movements' not in page
    with patch.object(dashboard.config, 'SYMBOL', 'BTCUSD'), patch.object(dashboard, 'DASHBOARD_TITLE', 'Bitcoin Scalper Dashboard'):
        with TestClient(dashboard.app) as client:
            assert '<h1>Bitcoin Scalper Dashboard — Bitcoin Price Movements</h1>' in client.get('/btc').text
print('Gold manual page and BTC heading checks passed')
