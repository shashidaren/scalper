// Hermetic client-side checks for /btc/consensus 3-beep away-from-desk alerts.
// Run: node tools/check_btc_consensus_alerts.js
// Mirrors tools/check_gold_consensus_alerts.js against the Bitcoin contract:
// storage key scalper_btc_consensus_alerts_v1, poll target /api/btc/consensus,
// 15m-anchored validity naming, market labels (24/7 — never a session block)
// and a browser that never sends anything: the Telegram line only renders the
// server-side notifier's masked state (tools/btc_consensus_telegram.py).
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('templates/_btc_consensus_alerts.js.html', 'utf8');

// The card sender is server-side — the alerts JS must stay browser-only: no
// Bot API call and no environment block, only the masked status it is handed.
assert(!/api\.telegram\.org/.test(source), 'no Telegram transport in the BTC alerts JS');
assert(!/TELEGRAM_/.test(source), 'no Telegram env block in the BTC alerts JS');
assert(source.includes("'/api/btc/consensus'"), 'polls the Bitcoin consensus JSON');
assert(source.includes('scalper_btc_consensus_alerts_v1'), 'Bitcoin storage key');
assert(source.includes('renderTelegramStatus(data.telegram)'), 'renders the server-side Telegram status');

function makeSetup(overrides = {}) {
  const side = overrides.side !== undefined ? overrides.side : 'BUY';
  const statusCode = overrides.status_code || 'wait';
  const status = statusCode === 'actionable' ? 'A+ SETUP READY'
    : statusCode === 'stalking' ? 'WAIT FOR ENTRY / PULLBACK'
    : statusCode === 'unavailable' ? 'UNAVAILABLE'
    : 'WAIT FOR GOOD CONDITIONS';
  const anchor = overrides.anchor_closed_at || '2026-12-03 12:00';
  const plan = {
    side: side || 'BUY',
    order_type: (side || 'BUY') + ' LIMIT / VALUE ZONE',
    entry: 91140.0,
    entry_zone_low: 91087.0,
    entry_zone_high: 91173.0,
    stop_loss: side === 'SELL' ? 91371.0 : 90909.0,
    risk_distance: 231.0,
    sl_atr_mult: 1.75,
    tp1: side === 'SELL' ? 90793.5 : 91486.5,
    tp1_r: 1.5,
    tp1_distance: 346.5,
    be_lock_price: side === 'SELL' ? 91120.0 : 91160.0,
    tp2: side === 'SELL' ? 90562.5 : 91717.5,
    tp2_r: 2.5,
    tp2_distance: 577.5,
    tp3: side === 'SELL' ? 90331.5 : 91948.5,
    tp3_r: 3.5,
    tp3_distance: 808.5,
    reference_close: 91116.0,
    trigger: 'Enter inside the 15m EMA(20) value zone on a 5m pullback close.',
    sl_basis: '1.75x ATR swing stop + 0.30x ATR buffer (1.75-2.75x 15m ATR band)',
    management: 'Take partial at TP1 and move SL to BE.',
    invalidation: 'Cancel if SL breached on a 15m close.',
    ladder: {sl_pct: 5, entry_pct: 30, tp1_pct: 55, tp2_pct: 75, tp3_pct: 95, close_pct: 32}
  };
  return {
    available: overrides.available !== undefined ? overrides.available : true,
    symbol: 'BTC-USD',
    status,
    status_code: statusCode,
    status_badge: statusCode === 'actionable' ? 'up-strong' : 'flat',
    actionable: statusCode === 'actionable',
    side: statusCode === 'wait' ? null : side,
    headline: status + ' headline',
    wait_reason: 'Gate check text',
    primary: statusCode === 'wait' || statusCode === 'unavailable' ? null : plan,
    scenarios: {buy: plan, sell: {...plan, side: 'SELL'}},
    checklist: [{label: '1. Multi-timeframe consensus aligned', passed: statusCode !== 'wait', detail: 'ok'}],
    gates_passed: statusCode === 'actionable' ? 6 : 3,
    gates_total: 6,
    validity: {
      valid_bars: 6,
      window_minutes: 90,
      anchor_closed_at: anchor,
      expires_at: '2026-12-03 13:30',
      remaining_seconds: 5370,
      remaining_minutes: 89.5,
      next_close_reeval_at: '2026-12-03 12:15',
      expired: Boolean(overrides.expired),
      summary: 'Valid for 6 closed 15m candles',
      invalidation_rules: ['Time expiry after 90 minutes']
    },
    market: {
      open: true,
      weekend_thin: false,
      window: '24/7 — Bitcoin trades around the clock (no session gate)',
      name: 'Deep-Liquidity Hours (EU / US)',
      detail: 'Bitcoin trades 24/7 regardless.'
    }
  };
}

const ids = [
  'consensus-alert-data', 'consensus-alert-toggle', 'consensus-alert-mute',
  'consensus-alert-volume', 'consensus-alert-test', 'consensus-alert-notify',
  'consensus-check-now', 'consensus-trigger-ready', 'consensus-trigger-stalking',
  'consensus-trigger-repeat', 'consensus-alert-status', 'consensus-alert-last',
  'consensus-trade-setup', 'consensus-setup-headline', 'consensus-setup-wait-reason',
  'consensus-setup-body', 'consensus-setup-checklist', 'consensus-setup-validity-box',
  'consensus-pause', 'refresh-status', 'refreshed-at', 'consensus-telegram-status'
];

const els = Object.fromEntries(ids.map(id => [id, {
  textContent: '', innerHTML: '', value: '85', checked: false,
  hidden: false, disabled: false, className: '', style: {},
  setAttribute(k, v) { this[k] = v; }
}]));
els['consensus-trigger-ready'].checked = true;
els['consensus-alert-data'].textContent = JSON.stringify({
  symbol: 'BTC-USD',
  source_label: 'BTC-USD candles (mock multi-feed aggregator)',
  trade_setup: makeSetup({status_code: 'wait'})
});

let storage = {}, apiSetup = makeSetup({status_code: 'wait'}), apiAvailable = true, failFetch = false;
let fetches = 0, fetchedUrls = [], tones = 0, frequencies = [], starts = [], pauses = 0, resumes = 0, notifications = [], timerResets = 0;

class FakeAudio {
  constructor() {
    this.state = 'running';
    this.currentTime = 10;
    this.destination = {};
  }
  async resume() { this.state = 'running'; }
  createOscillator() {
    tones++;
    const osc = {
      type: 'sine',
      frequency: {value: 0},
      connect() {},
      start(t) { frequencies.push(osc.frequency.value); starts.push(t); },
      stop() {}
    };
    return osc;
  }
  createGain() {
    return {
      gain: {setValueAtTime() {}, exponentialRampToValueAtTime() {}},
      connect() {}
    };
  }
}

class FakeNotification {
  constructor(title, opts) { notifications.push({title, body: opts && opts.body}); }
  static async requestPermission() { return 'granted'; }
}
FakeNotification.permission = 'granted';

const win = {
  AudioContext: FakeAudio,
  Notification: FakeNotification,
  __btcConsensusRefreshCtrl: {
    pause() { pauses++; },
    resume() { resumes++; },
    isPaused: () => pauses > resumes
  },
  __btcConsensusResetTimers() { timerResets++; }
};

const context = {
  document: {getElementById: id => els[id]},
  window: win,
  Notification: FakeNotification,
  localStorage: {getItem: k => storage[k], setItem: (k, v) => { storage[k] = v; }},
  fetch: async (url) => {
    fetches++;
    fetchedUrls.push(String(url));
    if (failFetch) throw new Error('network error');
    return {
      ok: true,
      json: async () => ({
        available: apiAvailable,
        generated_at: '2026-12-03 12:05:05 UTC',
        trade_setup: apiSetup
      })
    };
  },
  AbortController,
  setTimeout: () => 1,
  clearTimeout() {},
  setInterval: () => 2,
  clearInterval() {},
  Date, Math, Number, Boolean, Array, JSON, String
};

vm.runInNewContext(source, context);

// The Telegram line lives inside the page's IIFE, so lift the two functions
// (and the escaper they use) straight out of the source and run them against
// a fake element. Nothing here is a copy: the checked code is the shipped code.
(function checkTelegramStatusLine() {
  function grab(fn) {
    const from = source.indexOf('function ' + fn + '(');
    assert.ok(from >= 0, fn + ' is in the alerts JS');
    return source.slice(from, source.indexOf('\n  }\n', from) + 5);
  }
  const escFrom = source.indexOf('const esc = s =>');
  const escTo = source.indexOf("');", source.indexOf("&quot;'", escFrom)) + 3;
  assert.ok(escFrom >= 0 && escTo > escFrom, 'escaper found');
  const lineEl = {innerHTML: ''};
  const sandbox = {document: {getElementById: id => id === 'consensus-telegram-status' ? lineEl : null}};
  vm.runInNewContext("'use strict';\nconst $ = id => document.getElementById(id);\n" +
    source.slice(escFrom, escTo) + '\n' +
    grab('telegramLastCheckHtml') + '\n' + grab('renderTelegramStatus') +
    '\nthis.render = renderTelegramStatus;', sandbox);
  const tg = {lineEl, render: sandbox.render};
  // The line is a read-only rendering of the server-side notifier: its masked
  // state, plus the last evaluation and why it stayed quiet (or sent).
  const el = tg.lineEl;
  const base = {configured: true, enabled: true, chat_masked: '•••••4505', token_masked: '8706787487…5QE'};
  tg.render({...base, last_sent_at: '2026-12-02T15:05:16Z', last_kind: 'stand_down',
    last_side: 'BUY', last_error: null,
    last_check: {at: '2026-12-03T12:38:15Z', status_code: 'wait', action: 'skip',
                 reason: 'no active setup (WAIT FOR GOOD CONDITIONS); nothing to say'}});
  assert.match(el.innerHTML, /Telegram: armed/);
  assert.match(el.innerHTML, /last sent 2026-12-02T15:05:16Z \(stand_down BUY\)/);
  assert.match(el.innerHTML, /Last check <span class="mono">2026-12-03T12:38:15Z<\/span>: <span class="mono">wait<\/span> — no active setup \(WAIT FOR GOOD CONDITIONS\); nothing to say/);
  tg.render({...base, last_sent_at: '2026-12-03T12:00:30Z', last_kind: 'ready',
    last_side: 'BUY', last_error: null,
    last_check: {at: '2026-12-03T12:00:30Z', status_code: 'actionable', action: 'send', kind: 'ready', side: 'BUY'}});
  assert.match(el.innerHTML, /Last check <span class="mono">2026-12-03T12:00:30Z<\/span>: sent ready BUY/);
  tg.render({...base});          // never evaluated yet
  assert.match(el.innerHTML, /no card sent yet/);
  assert.ok(!/Last check/.test(el.innerHTML), 'no invented last check');
  tg.render({...base, last_error: {description: 'Unauthorized'}});
  assert.match(el.innerHTML, /last attempt failed: Unauthorized/);
  assert.ok(!/TELEGRAM_|api\.telegram\.org/.test(el.innerHTML), 'the rendered line leaks nothing');
  tg.render({configured: true, enabled: false});
  assert.match(el.innerHTML, /Telegram: off for Bitcoin/);
  tg.render({configured: false});
  assert.match(el.innerHTML, /Telegram: not configured/);
})();
const flush = () => new Promise(resolve => setImmediate(resolve));
const click = id => els[id].onclick();

(async () => {
  // 1. Default state: Alerts OFF, full-page auto-refresh active.
  assert.equal(els['consensus-alert-toggle'].textContent, 'Alerts: OFF');
  assert.equal(resumes, 1, 'Alerts OFF keeps full-page auto-refresh active');
  assert.equal(pauses, 0);
  assert.equal(els['refresh-status'].textContent, 'Auto-refresh every 60s');

  // 2. Test 3 Beeps button unlocks audio and plays EXACTLY 3 spaced beeps.
  tones = 0; frequencies = []; starts = [];
  await click('consensus-alert-test');
  assert.equal(tones, 3, 'Test 3 Beeps must schedule exactly 3 oscillator tones');
  assert.equal(frequencies.length, 3);
  assert(starts[1] > starts[0] && starts[2] > starts[1], '3 beeps must be spaced sequentially in time');
  assert.match(els['consensus-alert-status'].textContent, /Played 3 test beeps/);

  // 3. Turning Alerts ON pauses full-page reload (preserving AudioContext) & polls /api/btc/consensus.
  tones = 0;
  click('consensus-alert-toggle');
  await flush();
  assert.equal(els['consensus-alert-toggle'].textContent, 'Alerts: ON (3 Beeps)');
  assert.equal(pauses, 1, 'Alerts ON pauses full-screen reload so away-from-desk audio stays unlocked');
  assert.match(els['refresh-status'].textContent, /full-screen reload paused/);
  assert.equal(fetches, 1);
  assert.deepEqual(fetchedUrls, ['/api/btc/consensus']);
  assert.equal(tones, 0, 'WAIT FOR GOOD CONDITIONS must not beep');
  assert.equal(els['refreshed-at'].textContent, '2026-12-03 12:05:05 UTC');
  assert.match(els['consensus-alert-status'].textContent, /15m close/);
  assert(timerResets >= 1, 'setup countdown timer re-synced after poll');

  // 4. Transition to A+ BUY SETUP READY fires 3 beeps + updates DOM card + desktop notification when enabled.
  await click('consensus-alert-notify');
  apiSetup = makeSetup({status_code: 'actionable', side: 'BUY', anchor_closed_at: '2026-12-03 12:15'});
  tones = 0; frequencies = [];
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 3, 'A+ BUY SETUP READY must fire 3 beeps');
  assert(frequencies[2] > frequencies[0], 'BUY 3-beep chime ascends');
  assert.match(els['consensus-alert-last'].textContent, /A\+ BUY SETUP READY/);
  assert.match(els['consensus-trade-setup'].className, /ready-buy/);
  assert.match(els['consensus-setup-body'].innerHTML, /91,140\.00/);
  assert.match(els['consensus-setup-body'].innerHTML, /× 15m/, 'validity is 15m-anchored');
  assert.equal(notifications.length, 1);

  // 5. Same 15m anchor does NOT spam 3 beeps on repeated 30s polls when Repeat is OFF.
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Same A+ setup on same 15m anchor is deduplicated');

  // 6. Enabling Repeat fires 3 beeps on a new 15m candle anchor while A+ remains active.
  els['consensus-trigger-repeat'].checked = true;
  els['consensus-trigger-repeat'].onchange({target: els['consensus-trigger-repeat']});
  apiSetup = makeSetup({status_code: 'actionable', side: 'BUY', anchor_closed_at: '2026-12-03 12:30'});
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 3, 'Repeat mode plays 3 beeps on a new 15m close anchor while A+ stays active');

  // Same 12:30 anchor still deduplicates within that 15m window.
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Repeat mode still deduplicates within the same 15m candle');

  // 7. A+ SELL SETUP READY plays 3 descending beeps.
  apiSetup = makeSetup({status_code: 'actionable', side: 'SELL', anchor_closed_at: '2026-12-03 12:45'});
  tones = 0; frequencies = [];
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 3, 'A+ SELL SETUP READY must fire 3 beeps');
  assert(frequencies[2] < frequencies[0], 'SELL 3-beep chime descends');
  assert.match(els['consensus-trade-setup'].className, /ready-sell/);

  // 8. STALKING fires once per side/anchor when the stalking trigger is on.
  els['consensus-trigger-stalking'].checked = true;
  els['consensus-trigger-stalking'].onchange({target: els['consensus-trigger-stalking']});
  apiSetup = makeSetup({status_code: 'stalking', side: 'BUY', anchor_closed_at: '2026-12-03 13:00'});
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 3, 'Stalking entry zone must fire 3 beeps on transition');
  assert.match(els['consensus-alert-last'].textContent, /BUY STALKING ENTRY ZONE/);
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Stalking alert is deduplicated per side and anchor');

  // 9. Mute suppresses sound tones while still updating the visual alert banner.
  click('consensus-alert-mute');
  assert.equal(els['consensus-alert-mute'].textContent, 'Sound: Muted');
  apiSetup = makeSetup({status_code: 'actionable', side: 'BUY', anchor_closed_at: '2026-12-03 13:15'});
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Muted mode suppresses oscillator tones');
  assert.match(els['consensus-alert-last'].textContent, /A\+ BUY SETUP READY/);

  // 10. Unavailable feed fails closed without false beeps.
  click('consensus-alert-mute'); // unmute
  apiAvailable = false;
  apiSetup = {available: false, status: 'UNAVAILABLE', status_code: 'unavailable'};
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Unavailable BTC-USD feed never fires beeps');
  assert.match(els['consensus-alert-status'].textContent, /paused waiting for verified closed BTC-USD candles/);

  // 10b. The same failure under the XM source names the CFD, not the spot pair.
  // The label comes from the polled payload, so no page reload is needed.
  apiSetup = {available: false, symbol: 'BTCUSD', status: 'UNAVAILABLE', status_code: 'unavailable'};
  els['consensus-setup-checklist'].innerHTML = '';
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Unavailable XM feed never fires beeps');
  assert.match(els['consensus-alert-status'].textContent, /paused waiting for verified closed BTCUSD candles/);
  assert.ok(!/BTC-USD/.test(els['consensus-alert-status'].textContent),
    'An XM CFD page never says BTC-USD');
  assert.match(els['consensus-setup-checklist'].innerHTML, /15m BTCUSD candles/);

  // 11. Turning Alerts OFF resumes standard 60s full-page refresh and stops polling.
  click('consensus-alert-toggle');
  const prevFetches = fetches;
  click('consensus-check-now');
  await flush();
  assert.equal(fetches, prevFetches);
  assert.equal(resumes, 2, 'Turning Alerts OFF resumes 60s full-screen auto-refresh');

  // 12. Dedup state persists under the Bitcoin storage key.
  const saved = JSON.parse(storage['scalper_btc_consensus_alerts_v1']);
  assert(Array.isArray(saved.fired) && saved.fired.length >= 3, 'fired dedup keys persisted');

  console.log('Bitcoin Consensus 3-beep alert checks passed');
})().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
