const test = require('node:test');
const assert = require('node:assert/strict');
const R = require('../../gold_bot/static/range.js');

const plan = {side: 'long', from: 3995, to: 3997, stop: 3993, target: 4000, win: 3.4, lose: 3.6, break_even: .514};
const data = extra => ({state: 'middle', own: false, bid: 4000, plans: [plan], reason: '',
  range: {lo: 3995, hi: 4005, mid: 4000, height: 10, cost: .6, needed: 7.5, buy_below: 3997, sell_above: 4003,
    from: '2026-12-22T09:00:00'},
  bars: [0, 1, 2].map(i => ({time: `2026-12-22T09:0${i}:00`, open: 3996, close: 4003, high: 4005, low: 3995})), ...extra});

test('the edges are named but never called a signal', () => {
  for (const state of ['near_bottom', 'near_top', 'middle', 'no_range', 'too_narrow', 'broken']) {
    assert.doesNotMatch(R.headline(data({state})).text, /BUY|SELL/);
  }
  assert.match(R.headline(data({state: 'near_bottom'})).detail, /not a buy signal/);
  assert.match(R.headline(data({state: 'near_top'})).detail, /not a sell signal/);
});

test('reasons to skip say why', () => {
  assert.match(R.headline(data({state: 'too_narrow'})).detail, /\$10\.00 wide.*\$0\.60.*at least \$7\.50/);
  assert.match(R.headline(data({state: 'broken', bid: 4006})).detail, /above the top/);
  assert.match(R.headline(data({state: 'broken', bid: 3990, own: true})).detail, /below the bottom of your range/);
  assert.equal(R.headline({state: 'waiting', reason: 'No feed', plans: [], bars: []}).detail, 'No feed');
});

test('plan rows show results after costs', () => {
  const rows = Object.fromEntries(R.planRows(plan));
  assert.equal(rows['If it wins'], 'about +$3.40 per oz');
  assert.equal(rows['Wins needed to break even'], '51%');
});

test('the chart draws every state with finite numbers', () => {
  for (const d of [data(), data({plans: [], state: 'no_range'}), data({range: null, plans: []}), data({bars: []})]) {
    const words = [];
    const ctx = new Proxy({}, {set: () => true, get: (_, k) => (...a) => {
      assert.ok(a.filter(v => typeof v === 'number').every(Number.isFinite));
      if (k === 'fillText') words.push(a[0]);
    }});
    R.draw(ctx, d, 380, 300);
    assert.equal(words.includes('Now 4000.00'), d.bars.length > 0);
    assert.equal(words.includes('Top 4005.00'), !!d.range && d.bars.length > 0);
  }
});
