const test = require('node:test');
const assert = require('node:assert/strict');
const C = require('../../gold_bot/static/zone_chart.js');

const bar = (time, low, high) => ({time, open: low + 1, close: high - 1, low, high});
const zone = (extra) => ({id: 'z', side: 'long', sideWord: 'BUY', lo: 98, hi: 99, rangeText: '98.00–99.00',
  state: 'WATCHING', stateLabel: 'WATCHING', inside: false, away: 3, formed_at: '2026-12-15T13:10:00', ...extra});
const plan = {entry_range: {lo: 98.2, hi: 98.8}, stop: 97, targets: [103, 104]};
const data = () => ({chart_wide: [bar('2026-12-15T13:10:00', 100, 104), bar('2026-12-15T13:15:00', 101, 105)],
  forming: bar('2026-12-15T13:20:00', 101, 103), zone_calls: {mid: 102.1}, live_status: {}});
const model = (extra) => ({live: [zone()], plan: null, side: 'long', primary: zone(), ...extra});

function record(sc, width = 900, height = 500) {
  const words = [], boxes = [];
  const ctx = new Proxy({}, {
    get: (_, k) => k === 'measureText' ? t => ({width: t.length * 6})
      : k === 'fillText' ? (...a) => words.push(a)
        : k === 'strokeRect' ? (...r) => boxes.push(r) : () => {},
    set: () => true,
  });
  C.draw(ctx, sc, width, height);
  assert.ok([...words.map(w => w.slice(1)), ...boxes].flat().every(Number.isFinite));
  return {words: words.map(w => w[0]), at: words, boxes};
}

test('server times are shown in Malaysia time', () => {
  assert.equal(C.clock('2026-12-15T13:20:00'), '21:20');
  assert.equal(C.clock('2026-12-15T17:05:00'), '01:05');
  assert.equal(C.day('2026-12-15T17:05:00'), '16 Dec');
});

test('the countdown follows the server clock and stops with the feed', () => {
  const live = {active: true, connected: true, market_data_stale: false, bar_age_seconds: 100};
  assert.equal(C.countdown(live, 0), 'Candle closes in 3:20');
  assert.equal(C.countdown(live, 15500), 'Candle closes in 3:05');
  assert.match(C.countdown(live, 200000), /waiting for MT5/);
  assert.equal(C.countdown({...live, market_data_stale: true}, 0), '');
  assert.equal(C.countdown({...live, connected: false}, 0), '');
  assert.equal(C.countdown(undefined, 0), '');
});

test('the bigger trend is named, and unknown is not a direction', () => {
  const facts = {trend_1h: {direction: 'bearish'}, trend_15m: {direction: 'unknown'}};
  assert.equal(C.trendText(facts), '1-hour trend: down · 15-minute: not enough candles');
  assert.equal(C.withTrend('short', facts), 'with the 1-hour trend');
  assert.equal(C.withTrend('long', facts), 'against the 1-hour trend');
  assert.equal(C.withTrend('long', {trend_1h: {direction: 'neutral'}}), '');
  assert.equal(C.withTrend('long', undefined), '');
});

test('the forming candle joins the closed ones only while live and newer', () => {
  assert.equal(C.scene(data(), model(), true).bars.length, 3);
  assert.equal(C.scene(data(), model(), false).bars.length, 2);
  const late = data(); late.forming.time = '2026-12-15T13:15:00';
  assert.equal(C.scene(late, model(), true).bars.length, 2);
});

test('no zone, plan level or price is drawn from an old feed', () => {
  const old = C.scene(data(), model({plan}), false);
  assert.deepEqual([old.zones, old.lines, old.range, old.price], [[], [], null, null]);
  const {words, boxes} = record(old);
  assert.ok(!words.some(w => /BUY|SL|TP/.test(w)) && !boxes.length);
});

test('plan levels are drawn for an open call and not for a finished one', () => {
  assert.deepEqual(C.scene(data(), model({plan}), true).lines.map(l => l.text), ['SL', 'TP1', 'TP2']);
  for (const over of [{spent: 'tp1'}, {held: true}, {old_price: true}]) {
    assert.deepEqual(C.scene(data(), model({plan, primary: zone(over)}), true).lines, []);
  }
});

test('every zone is named; one too far to draw is named at the edge', () => {
  const live = [zone({id: 'a', side: 'short', sideWord: 'SELL', lo: 300, hi: 302, rangeText: '300.00–302.00', away: 198}),
    zone(), zone({id: 'n', now: true, inside: true, state: 'CONFIRMED', stateLabel: 'BUY NOW', lo: 101, hi: 103, rangeText: '101.00–103.00'})];
  const {words, boxes} = record(C.scene(data(), model({live}), true));
  for (const w of ['▲ SELL 300.00–302.00', 'watching · $198 away', 'BUY 98.00–99.00', 'watching · $3.00 away',
    'BUY NOW', '101.00–103.00', '102.10']) assert.ok(words.includes(w), w);
  assert.equal(boxes.length, 2);
});

test('labels stay right of the newest candle, on a phone too', () => {
  for (const width of [320, 900]) {
    const sc = C.scene(data(), model(), true), m = C.layout(sc, width, 420);
    const label = record(sc, width, 420).at.find(w => /^BUY/.test(w[0]));
    assert.ok(label[1] > m.x(m.bars.length - 1) + m.step / 2 - 1);
    assert.equal(/98\.00/.test(label[0]), width === 900);
  }
});

test('labels of different heights never overlap and stay inside the chart', () => {
  const out = C.spreadLabels([{y: 395}, {y: 396, h: 31}, {y: 20}, {y: 394}], 10, 396, 17);
  const top = out.map(l => l.y - (l.h || 17) / 2), end = out.map(l => l.y + (l.h || 17) / 2);
  assert.ok(top.slice(1).every((t, i) => t >= end[i] - 1e-6));
  assert.ok(out[0].y >= 10 && out[3].y <= 396);
  // Three on one price: the middle one stays on it.
  const [a, b, c] = C.spreadLabels([{y: 200}, {y: 200}, {y: 200}], 10, 396, 17).map(l => l.y);
  assert.ok(Math.abs(b - 200) < 3 && b - a >= 17 - 1e-6 && c - b >= 17 - 1e-6);
});

test('no candles yet is said, not drawn', () => {
  assert.match(record(C.scene({}, model(), false)).words[0], /Waiting for live candles/);
});
