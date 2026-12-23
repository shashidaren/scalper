const test = require('node:test');
const assert = require('node:assert/strict');
const Z = require('../../gold_bot/static/zone_compare.js');

const bar = (time, low, high) => ({time, open: low + 1, close: high - 1, low, high});
const DATA = {
  note: {time: '2026-12-15T13:20:00', side: 'long', lo: 98, hi: 99},
  price: 103, posted_index: 1, matched: true, luck: .4,
  bars: [bar('2026-12-15T13:10:00', 100, 104), bar('2026-12-15T13:15:00', 101, 105),
    bar('2026-12-15T13:20:00', 97, 103)],
  zones: [{side: 'long', lo: 98.5, hi: 100, kind: 'FVG (M5)', formed_at: '2026-12-15T13:10:00', match: true},
    {side: 'short', lo: 300, hi: 302, kind: 'FVG (M5)', formed_at: '2026-12-14T13:10:00', match: false}],
};

test('server times are shown in Malaysia time', () => {
  assert.equal(Z.clock('2026-12-15T13:20:00'), '21:20');
  assert.equal(Z.clock('2026-12-15T17:05:00'), '01:05');
  assert.equal(Z.day('2026-12-15T17:05:00'), '16 Dec');
});

test('the form becomes the note the server reads', () => {
  assert.equal(Z.noteText({time: '2026-12-23T14:30', side: 'long', lo: ' 3598 ', hi: '3600.5'}),
    '2026-12-23T14:30 buy 3598-3600.5');
  assert.equal(Z.noteText({time: '2026-12-23T14:30', side: 'short', lo: '3,598', hi: '3600'}),
    '2026-12-23T14:30 sell 3,598-3600');
});

test('unusable prices are caught before asking the server', () => {
  assert.equal(Z.problem({lo: '3,598', hi: '3600.5'}), '');
  for (const lo of ['', 'abc', '-5', '0']) assert.match(Z.problem({lo, hi: '3600'}), /as prices/);
  assert.match(Z.problem({lo: '3600', hi: '3600.0'}), /the same/);
});

test('totals put the overlaps beside luck and skip zones still being worked out', () => {
  assert.equal(Z.totals([]).text, 'No zones yet');
  assert.match(Z.totals([{matched: true, luck: null}]).text, /Working out/);
  const some = Z.totals([{matched: true, luck: .5}, {matched: false, luck: .25}, {matched: true, luck: null}]);
  assert.equal(some.text, 'Overlaps: 1 of 2');
  assert.match(some.sub, /about 0\.8 of 2\. Too few/);
  const many = Z.totals(Array.from({length: 30}, () => ({matched: true, luck: .5})));
  assert.equal(many.sub, 'By luck alone: about 15.0 of 30.');
});

test('the same zone entered twice counts once, newest first', () => {
  let notes = [];
  for (const [text, matched] of [['2026-12-15', false], ['2026-12-16', true], ['2026-12-15', true]]) {
    notes = Z.remember(notes, {text, matched});
  }
  assert.deepEqual(notes.map(n => n.text), ['2026-12-16', '2026-12-15']);
  assert.equal(notes[1].matched, true);
});

test('candles and his zone set the scale; a distant app zone stays off the chart', () => {
  const m = Z.layout(DATA, 800, 400);
  assert.ok(m.hi < 110 && m.lo < 97 && m.lo > 90);
  assert.ok(m.y(105) < m.y(97));
  assert.deepEqual(DATA.zones.map(m.onChart), [true, false]);
});

test('labels never overlap and stay inside the chart', () => {
  const ys = Z.spreadLabels([{y: 395}, {y: 396}, {y: 20}, {y: 394}], 10, 396, 16).map(l => l.y);
  assert.deepEqual(ys, [20, 364, 380, 396]);
});

test('drawing shows his zone and only the app zones on the chart', () => {
  const words = [], boxes = [];
  const ctx = new Proxy({}, {
    get: (_, k) => k === 'measureText' ? t => ({width: t.length * 7})
      : k === 'fillText' ? t => words.push(t)
        : k === 'strokeRect' ? (...r) => boxes.push(r) : () => {},
    set: () => true,
  });
  Z.draw(ctx, DATA, 800, 400);
  assert.equal(words.filter(w => w === 'HIS BUY').length, 1);
  assert.equal(words.filter(w => w === 'APP BUY').length, 1);
  assert.ok(!words.includes('APP SELL') && words.includes('posted 21:20'));
  assert.equal(boxes.length, 2);
  assert.ok(boxes.flat().every(Number.isFinite));
});

test('text from the server is escaped', () => {
  assert.equal(Z.esc('<b>"x"</b>'), '&lt;b&gt;&quot;x&quot;&lt;/b&gt;');
});
