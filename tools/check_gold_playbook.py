#!/usr/bin/env python3
"""Hermetic gold adaptation checks; no feed, engine or order connection."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import btc_view
import gold_view

now = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
def bars(minutes, n=100):
    return [{"time": (now - timedelta(minutes=minutes * (n - i - 1))).strftime("%Y-%m-%d %H:%M"),
             "open": 3000+i*.25, "high": 3002+i*.25, "low": 2999+i*.25,
             "close": 3001+i*.25, "volume": 10+i%4} for i in range(n)]
fetched = {tf: {"ok": True, "bars": bars(minutes), "source": "test GC=F"}
           for tf, minutes in (("5m", 5), ("15m", 15), ("1h", 60))}
base = gold_view.compute_manual_5m_guide(fetched['5m'], now)
p = gold_view.compute_gold_playbook(fetched, base, now)
assert p['available'] and p['spread_check']['label'] == 'Unknown'
assert p['spread_check']['ref_spread_usd'] is None
assert all('sizing' not in p[k] for k in ('pullback','breakout','sell_reference','recommended','alternate'))
assert p['radar']['available'] and 'history' not in p['radar']
rows = {tf: btc_view.analyze_timeframe(r['bars'], tf=tf, source=r['source'], symbol='GC=F', name='Gold') for tf, r in fetched.items()}
original = btc_view.compute_manual_5m_guide(fetched['5m']['bars'], rows, radar=p['radar'], reference_spread=None)
for k in ('status', 'recommended_key', 'confluence_passed'):
    assert p[k] == original[k]
for k in ('pullback','breakout','sell_reference'):
    for field in ('entry', 'zone_low', 'zone_high', 'sl', 'tp1', 'tp2'):
        assert p[k][field] == original[k][field]
for tf in ('5m', '15m', '1h'):
    absent = dict(fetched); absent[tf] = {'ok': False}
    assert not gold_view.compute_gold_playbook(absent, base, now)['available']
    old = dict(fetched); old[tf] = {**fetched[tf], 'bars': bars({'5m': 5, '15m': 15, '1h': 60}[tf])[:-10]}
    assert not gold_view.compute_gold_playbook(old, base, now)['available']
assert not gold_view.compute_gold_playbook(fetched, {'available': False, 'reason': 'stale'}, now)['available']
# The public spot overlay is applied after this calculation, never to the playbook.
def fetch(tf):
    return fetched.get(tf, fetched['5m'])
view = gold_view.build(data_dir=None, cache=None, fetcher=fetch, now=now,
                       spot_cache=None, spot_fetcher=lambda timeout: {'price': 4000})
assert view['manual_5m']['playbook']['price'] == p['price']
assert view['spot_proxy']['price'] == 4000
print('Gold playbook checks passed')
