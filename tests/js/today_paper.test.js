const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

async function render(paper, feedFresh = true, today = null) {
  const html = fs.readFileSync(path.join(__dirname, '../../gold_bot/static/today.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements = {};
  const context = {
    Date, Number, String, Math, Object,
    document: {getElementById(id) {return elements[id] ||= {}; }},
    fetch(url) { return Promise.resolve({ok: true, json: async () =>
      url === '/api/live-alerts' ? {paper, feed_fresh: feedFresh} :
      (today || {summary: {}, trades: [], journal_enabled: true, journal_exists: true})}); },
    setInterval() {},
  };
  vm.runInNewContext(script, context);
  await new Promise(resolve => setImmediate(resolve));
  return elements;
}

test('renders dummy balance and escapes paper source', async () => {
  const time = new Date().toISOString().replace(/Z$/, '');
  const e = await render({enabled: true, balance: 201.5, last_quote: time, open: true,
    trades: [{entry_time: time, side: 'long', source: '<script>', entry: 100,
              stop: 99, target: 102}]});
  assert.equal(e['paper-state'].textContent, 'Running on sampled live quotes.');
  assert.equal(e['paper-balance'].textContent, '$201.50');
  assert.equal(e['paper-open'].textContent, 'Open');
  assert.match(e['paper-rows'].innerHTML, /&lt;script&gt;/);
});

test('warns on stale feed, off or unknown balance', async () => {
  const time = new Date().toISOString().replace(/Z$/, '');
  let e = await render({enabled: true, balance: 200, last_quote: time, trades: []}, false);
  assert.match(e['paper-state'].textContent, /Waiting for fresh quotes/);
  e = await render({enabled: false, balance: 200, trades: []});
  assert.match(e['paper-state'].textContent, /Simulation is off/);
  e = await render({enabled: true, halted: true, balance: null, warning: 'Unknown outcome', trades: []});
  assert.equal(e['paper-state'].textContent, 'Unknown outcome');
  assert.equal(e['paper-balance'].textContent, 'Unknown');
});

test('renders unknown journal close reasons, escapes text, and shows dash for null net R', async () => {
  const e = await render({enabled: false, trades: []}, true, {
    date: '2026-12-21',
    journal_enabled: true,
    journal_exists: true,
    summary: {opened: 5, closed: 5, still_open: 0, net_r: null},
    trades: [
      {time: '2026-12-21T00:05:00', side: 'long', source: 'CONSENSUS_READY',
       entry: 3673.27, stop: 3668.01, tp1: 3677.79, status: 'unknown_gap',
       r: null, bars_held: 0, reason: 'Service restarted; bars during downtime are unobserved'},
      {time: '2026-12-21T01:15:00', side: 'short', source: 'CONSENSUS_READY',
       entry: 3670.88, stop: 3677.06, tp1: 3664.47, status: 'unknown_gap',
       r: null, bars_held: 0, reason: 'Feed gap or stale feed; outcome is unknown'},
      {time: '2026-12-21T02:00:00', side: 'long', source: 'CONSENSUS_READY',
       entry: 3670, stop: 3665, tp1: 3675, status: 'unknown_gap',
       r: null, bars_held: 0, reason: 'Alert queue overflow; bars were missed'},
      {time: '2026-12-21T02:30:00', side: 'short', source: 'CONSENSUS_READY',
       entry: 3670, stop: 3675, tp1: 3665, status: 'unknown_gap',
       r: null, bars_held: 0, reason: 'Alert processing error (<script>); outcome unknown'},
      {time: '2026-12-21T03:00:00', side: 'long', source: 'CONSENSUS_READY',
       entry: 3670, stop: 3665, tp1: 3675, status: 'unknown_gap',
       r: null, bars_held: 0, reason: null},
    ],
  });
  assert.equal(e['m-net-r'].textContent, '—');
  assert.equal(e['m-net-r'].className, '');
  assert.match(e['rows'].innerHTML, /⚪ Unknown \(restart\)/);
  assert.match(e['rows'].innerHTML, /Service restarted; bars during downtime are unobserved/);
  assert.match(e['rows'].innerHTML, /⚪ Unknown \(gap\)/);
  assert.match(e['rows'].innerHTML, /⚪ Unknown \(overflow\)/);
  assert.match(e['rows'].innerHTML, /⚪ Unknown \(error\)/);
  assert.match(e['rows'].innerHTML, /&lt;script&gt;/);
  assert.doesNotMatch(e['rows'].innerHTML, /<script>/);
  assert.match(e['rows'].innerHTML, /<td>⚪ Unknown<\/td>/);
});

test('an older zone signal shows as not counted', async () => {
  const row = {time: '2026-12-23T03:00:00', side: 'long', source: 'ZONE_CALL', entry: 3600,
    stop: 3595, tp1: 3606, status: 'tp1', bars_held: 2};
  const e = await render({enabled: false, trades: []}, true, {
    date: '2026-12-23', journal_enabled: true, journal_exists: true,
    summary: {opened: 2, closed: 2, still_open: 0, net_r: 0.67},
    trades: [{...row, r: null, old_booking: true}, {...row, r: 0.67, old_booking: false}],
  });
  assert.equal(e['rows'].innerHTML.match(/not counted/g).length, 1);
  assert.match(e['rows'].innerHTML, /\+0\.67R/);
});
