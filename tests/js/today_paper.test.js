const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

async function render(paper, feedFresh = true) {
  const html = fs.readFileSync(path.join(__dirname, '../../gold_bot/static/today.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements = {};
  const context = {
    Date, Number, String, Math, Object,
    document: {getElementById(id) {return elements[id] ||= {}; }},
    fetch(url) { return Promise.resolve({ok: true, json: async () =>
      url === '/api/live-alerts' ? {paper, feed_fresh: feedFresh} :
      {summary: {}, trades: [], journal_enabled: true, journal_exists: true}}); },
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
