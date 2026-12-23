const { test } = require('node:test');
const assert = require('node:assert/strict');
const api = require('../../gold_bot/static/simple_guide.js');

test('statusMeta maps the four guide states to distinct high-contrast cards', () => {
  assert.equal(api.statusMeta('BUY GUIDE').cls, 'buy');
  assert.equal(api.statusMeta('SELL GUIDE').cls, 'sell');
  assert.equal(api.statusMeta('WAIT').cls, 'wait');
  assert.equal(api.statusMeta('STALE').cls, 'stale');
  assert.equal(api.statusMeta('BUY GUIDE').word, 'BUY GUIDE');
  assert.equal(api.statusMeta(undefined).cls, 'wait');
});

test('priceText honours the point size digits and missing values', () => {
  assert.equal(api.priceText(4012.25, 0.01), '4012.25');
  assert.equal(api.priceText(4012.125, 0.001), '4012.125');
  assert.equal(api.priceText(null, 0.01), '—');
  assert.equal(api.priceText(NaN, 0.01), '—');
});

test('distanceText says above, below or at price', () => {
  assert.deepEqual(api.distanceText(12.3, 4000), {text: '12.30 above', side: 'above'});
  assert.deepEqual(api.distanceText(-4.2, 4000), {text: '4.20 below', side: 'below'});
  assert.deepEqual(api.distanceText(0, 4000), {text: 'at price', side: ''});
  assert.deepEqual(api.distanceText(null, 4000), {text: '—', side: ''});
});

test('levelRows lists the four key levels with distance from price', () => {
  const levels = {
    pdh: {label: 'PDH', value: 4024.8, distance: 12.3, date: '2026-07-15'},
    pdl: {label: 'PDL', value: 4009.0, distance: -3.5},
    prior_session_high: {label: 'PRIOR SESSION HIGH', value: 4019.0, distance: 6.5},
    prior_session_low: {label: 'PRIOR SESSION LOW', value: 4015.2, distance: 2.7}
  };
  const rows = api.levelRows(levels, 4012.5, 0.01);
  assert.deepEqual(rows.map(r => r.name),
    ['PDH', 'PDL', 'PRIOR SESSION HIGH', 'PRIOR SESSION LOW']);
  assert.equal(rows[0].value, '4024.80');
  assert.equal(rows[0].distance, '12.30 above');
  assert.equal(rows[1].distance, '3.50 below');
  assert.equal(rows[0].date, '2026-07-15');
});

test('levelRows degrades to dashes when levels are withheld', () => {
  const rows = api.levelRows(null, null, 0.01);
  assert.equal(rows.length, 4);
  assert.ok(rows.every(r => r.value === '—' && r.distance === '—'));
});

test('sessionLine shows the MYT window and what the session trades against', () => {
  const winter = api.sessionLine({
    state: 'active', label: 'ACTIVE — London–NY Overlap',
    window_myt: '21:00–01:00 MYT', myt_time: '22:10', myt_date: '2026-01-15',
    prior_session_label: 'completed Asia'
  });
  assert.ok(winter[0].active);
  assert.match(winter[0].v, /21:00–01:00 MYT/);
  assert.ok(winter.some(c => /completed Asia/.test(c.v)));

  const off = api.sessionLine({
    state: 'off', label: 'OFF-SESSION · WAIT', window_myt: null,
    myt_time: '06:30', myt_date: '2026-01-15', prior_session_label: 'overnight NY',
    next: {label: 'ACTIVE — Asia Morning', starts_myt: '08:00'}
  });
  assert.equal(off[0].active, false);
  assert.ok(off.some(c => /Asia Morning at 08:00 MYT/.test(c.v)));
});

test('planRows carry entry, SL and both targets in order', () => {
  const rows = api.planRows({
    entry: 4011, stop: 4005.53, tp1: 4021.94, tp2: 4024.8
  });
  assert.deepEqual(rows.map(r => r.label),
    ['Entry (reclaim close)', 'SL (wick + ATR buffer)', 'TP1 (1:2 R:R)', 'TP2']);
  assert.deepEqual(rows.map(r => r.value), ['4011', '4005.53', '4021.94', '4024.8']);
  assert.deepEqual(rows.map(r => r.cls), ['entry', 'stop', 'target', 'target']);
  assert.deepEqual(api.planRows(null), []);
});

test('lotText reports the capped lot or the withhold reason', () => {
  const ok = api.lotText({ok: true, lots: '0.01', max_lots: '0.01',
    risk_percent: '1.0', disclaimer: 'Indicative only.'});
  assert.match(ok.text, /0\.01 lots \(capped at 0\.01\)/);
  assert.match(ok.sub, /of equity/);
  const withheld = api.lotText({ok: false, reason: 'needs the opt-in snapshot'});
  assert.match(withheld.text, /withheld/);
  assert.match(withheld.sub, /opt-in snapshot/);
});

test('zoneText flags when price sits in the no-trade middle zone', () => {
  const inside = api.zoneText({middle_zone: {
    low: 4020.45, high: 4023.35, contains_price: true,
    basis: 'middle 50% of the overnight NY high/low range (2026-07-15)'
  }});
  assert.ok(inside.inside);
  assert.match(inside.text, /4020\.45 – 4023\.35/);
  assert.match(inside.text, /INSIDE — no trade/);
  const missing = api.zoneText(null);
  assert.equal(missing.inside, false);
  assert.match(missing.text, /unavailable/);
});

test('mtfRows lists H4/H1/M15/M5 top-down with vs-guide badges', () => {
  const rows = api.mtfRows({verdict: 'counter_trend', side: 'buy', timeframes: [
    {key: 'H4', label: 'H4 · 4h', role: 'regime', direction: 'unknown', status: 'unknown', detail: 'Need 50 buckets (18 available).'},
    {key: 'H1', label: 'H1 · 1h', role: 'trend', direction: 'neutral', status: 'neutral', detail: 'close vs EMA20 4020.49 / EMA50 4016.78 over 72 closed buckets'},
    {key: 'M15', label: 'M15 · 15m', role: 'structure', direction: 'bearish', status: 'opposed', detail: 'close vs EMA20 4021.15 / EMA50 4021.56 over 288 closed buckets'},
    {key: 'M5', label: 'M5 · 5m', role: 'trigger', direction: 'bullish', status: 'trigger', detail: 'latest closed candle is bullish'}
  ]});
  assert.deepEqual(rows.map(r => r.key), ['H4', 'H1', 'M15', 'M5']);
  assert.equal(rows[0].statusText, 'UNKNOWN');
  assert.equal(rows[1].statusCls, 'neutral');
  assert.equal(rows[2].statusText, 'OPPOSED');
  assert.equal(rows[3].statusText, 'TRIGGER');
  assert.deepEqual(api.mtfRows(null), []);
  assert.deepEqual(api.mtfRows({}), []);
});

test('mtfVerdict words the confirmation outcome for each state', () => {
  const aligned = api.mtfVerdict({verdict: 'aligned', side: 'buy'});
  assert.equal(aligned.cls, 'ok');
  assert.match(aligned.text, /ALIGNED.*BUY/);
  const counter = api.mtfVerdict({verdict: 'counter_trend', side: 'sell'});
  assert.equal(counter.cls, 'warn');
  assert.match(counter.text, /COUNTER-TREND FADE.*SELL/);
  assert.match(counter.text, /M5 reclaim is the only confirmation/);
  assert.match(api.mtfVerdict({verdict: 'mixed', side: 'buy'}).text, /MIXED/);
  assert.match(api.mtfVerdict({verdict: 'unknown'}).text, /UNCONFIRMED/);
  assert.match(api.mtfVerdict({verdict: 'no_trigger'}).text, /WAITING/);
  assert.equal(api.mtfVerdict({verdict: 'stale'}).cls, 'bad');
  assert.match(api.mtfVerdict(null).text, /UNAVAILABLE/);
});

test('planNotes surface the MTF verdict and warnings when present', () => {
  const notes = api.planNotes({
    entry: 4011, stop: 4005, tp1: 4023, tp2: 4024.8, swept_level: 'PDL',
    swept_value: 4009, risk: 5.47, atr: 3.1, stop_buffer: 0.47,
    bar_time: '2026-07-15T23:55:00', tp2_basis: 'midpoint of the range',
    mtf_verdict: 'counter_trend', mtf_warnings: ['M15 is bearish — against this BUY guide.']
  });
  assert.match(notes, /MTF verdict <b>counter trend<\/b>/);
  assert.match(notes, /M15 is bearish/);
});

test('esc neutralises markup before anything reaches the DOM', () => {
  assert.equal(api.esc('<b>4000</b>'), '&lt;b&gt;4000&lt;/b&gt;');
  assert.equal(api.esc(null), '—');
});
