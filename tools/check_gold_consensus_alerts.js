// Hermetic client-side checks for /gold/consensus 3-beep away-from-desk alerts.
// Run: node tools/check_gold_consensus_alerts.js
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('templates/_gold_consensus_alerts.js.html', 'utf8');

function makeSetup(overrides = {}) {
  const side = overrides.side !== undefined ? overrides.side : 'BUY';
  const statusCode = overrides.status_code || 'wait';
  const status = statusCode === 'actionable' ? 'A+ SETUP READY'
    : statusCode === 'stalking' ? 'STALKING ENTRY ZONE'
    : 'WAIT FOR GOOD CONDITIONS';
  const anchor = overrides.anchor_closed_at || '2026-12-01 13:30';
  const plan = {
    side: side || 'BUY',
    order_type: (side || 'BUY') + ' LIMIT / VALUE ZONE',
    entry: 3650.0,
    entry_zone_low: 3648.5,
    entry_zone_high: 3651.5,
    stop_loss: side === 'SELL' ? 3665.0 : 3635.0,
    risk_distance: 15.0,
    sl_atr_mult: 1.5,
    tp1: side === 'SELL' ? 3627.5 : 3672.5,
    tp1_r: 1.5,
    tp1_distance: 22.5,
    be_lock_price: side === 'SELL' ? 3649.0 : 3651.0,
    tp2: side === 'SELL' ? 3612.5 : 3687.5,
    tp2_r: 2.5,
    tp2_distance: 37.5,
    tp3: side === 'SELL' ? 3590.0 : 3710.0,
    tp3_r: 4.0,
    tp3_distance: 60.0,
    reference_close: 3650.2,
    trigger: 'Enter inside value zone.',
    sl_basis: '1.5x ATR swing stop',
    management: 'Take partial at TP1 and move SL to BE.',
    invalidation: 'Cancel if SL breached on 5m close.',
    ladder: {sl_pct: 5, entry_pct: 30, tp1_pct: 55, tp2_pct: 75, tp3_pct: 95, close_pct: 32}
  };
  return {
    available: overrides.available !== undefined ? overrides.available : true,
    symbol: 'GOLD',
    status,
    status_code: statusCode,
    status_badge: statusCode === 'actionable' ? 'up-strong' : 'flat',
    actionable: statusCode === 'actionable',
    side: statusCode === 'wait' ? null : side,
    headline: status + ' headline',
    wait_reason: 'Gate check text',
    primary: statusCode === 'wait' ? null : plan,
    scenarios: {buy: plan, sell: {...plan, side: 'SELL'}},
    checklist: [{label: '1. Multi-timeframe consensus aligned', passed: statusCode !== 'wait', detail: 'ok'}],
    gates_passed: statusCode === 'actionable' ? 6 : 3,
    gates_total: 6,
    validity: {
      valid_bars_5m: 6,
      window_minutes: 30,
      anchor_closed_at: anchor,
      expires_at: '2026-12-01 14:00',
      remaining_seconds: 1500,
      remaining_minutes: 25.0,
      next_5m_reeval_at: '2026-12-01 13:35',
      next_5m_in_seconds: 180,
      expired: Boolean(overrides.expired),
      summary: 'Valid for 6 closed 5m candles',
      invalidation_rules: ['Time expiry after 30 minutes']
    },
    session: {in_session: true, name: 'London / New York Overlap', window: '07:00-20:00 UTC'}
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
  symbol: 'GOLD',
  source_label: 'MT5 broker OHLC (GOLD)',
  trade_setup: makeSetup({status_code: 'wait'})
});

let storage = {}, apiSetup = makeSetup({status_code: 'wait'}), apiAvailable = true, failFetch = false;
let fetches = 0, tones = 0, frequencies = [], starts = [], pauses = 0, resumes = 0, notifications = [], timerResets = 0;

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
  __goldConsensusRefreshCtrl: {
    pause() { pauses++; },
    resume() { resumes++; },
    isPaused: () => pauses > resumes
  },
  __goldConsensusResetTimers() { timerResets++; }
};

const context = {
  document: {getElementById: id => els[id]},
  window: win,
  Notification: FakeNotification,
  localStorage: {getItem: k => storage[k], setItem: (k, v) => { storage[k] = v; }},
  fetch: async () => {
    fetches++;
    if (failFetch) throw new Error('network error');
    return {
      ok: true,
      json: async () => ({
        available: apiAvailable,
        generated_at: '2026-12-01 13:35:05 UTC',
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
  const base = {configured: true, chat_masked: '•••••4505', token_masked: '8706787487…5QE'};
  tg.render({...base, last_sent_at: '2026-12-02T15:05:16Z', last_kind: 'stand_down',
    last_side: 'BUY', last_error: null,
    last_check: {at: '2026-12-03T06:28:15Z', status_code: 'wait', action: 'skip',
                 reason: 'no active setup (WAIT FOR GOOD CONDITIONS); nothing to say'}});
  assert.match(el.innerHTML, /Telegram: armed/);
  assert.match(el.innerHTML, /last sent 2026-12-02T15:05:16Z \(stand_down BUY\)/);
  assert.match(el.innerHTML, /Last check <span class="mono">2026-12-03T06:28:15Z<\/span>: <span class="mono">wait<\/span> — no active setup \(WAIT FOR GOOD CONDITIONS\); nothing to say/);
  tg.render({...base, last_sent_at: '2026-12-03T06:28:15Z', last_kind: 'ready',
    last_side: 'SELL', last_error: null,
    last_check: {at: '2026-12-03T06:28:15Z', status_code: 'actionable', action: 'send', kind: 'ready', side: 'SELL'}});
  assert.match(el.innerHTML, /Last check <span class="mono">2026-12-03T06:28:15Z<\/span>: sent ready SELL/);
  tg.render({...base});          // never evaluated yet
  assert.match(el.innerHTML, /no card sent yet/);
  assert.ok(!/Last check/.test(el.innerHTML), 'no invented last check');
  tg.render({...base, last_error: {description: 'Unauthorized'}});
  assert.match(el.innerHTML, /last attempt failed: Unauthorized/);
  assert.ok(!/TELEGRAM_|api\.telegram\.org/.test(el.innerHTML), 'the rendered line leaks nothing');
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

  // 2. Test 3 Beeps button unlocks audio and plays EXACTLY 3 ascending beeps.
  tones = 0; frequencies = []; starts = [];
  await click('consensus-alert-test');
  assert.equal(tones, 3, 'Test 3 Beeps must schedule exactly 3 oscillator tones');
  assert.equal(frequencies.length, 3);
  assert(starts[1] > starts[0] && starts[2] > starts[1], '3 beeps must be spaced sequentially in time');
  assert.match(els['consensus-alert-status'].textContent, /Played 3 test beeps/);

  // 3. Turning Alerts ON pauses full-page reload (preserving AudioContext) & polls /api/gold/consensus.
  tones = 0;
  click('consensus-alert-toggle');
  await flush();
  assert.equal(els['consensus-alert-toggle'].textContent, 'Alerts: ON (3 Beeps)');
  assert.equal(pauses, 1, 'Alerts ON pauses full-screen reload so away-from-desk audio stays unlocked');
  assert.match(els['refresh-status'].textContent, /full-screen reload paused/);
  assert.equal(fetches, 1);
  assert.equal(tones, 0, 'WAIT FOR GOOD CONDITIONS must not beep');
  assert.equal(els['refreshed-at'].textContent, '2026-12-01 13:35:05 UTC');
  assert(timerResets >= 1, 'setup countdown timer re-synced after poll');

  // 4. Transition to A+ BUY SETUP READY fires 3 beeps + updates DOM card + desktop notification when enabled.
  await click('consensus-alert-notify');
  apiSetup = makeSetup({status_code: 'actionable', side: 'BUY', anchor_closed_at: '2026-12-01 13:35'});
  tones = 0; frequencies = [];
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 3, 'A+ BUY SETUP READY must fire 3 beeps');
  assert(frequencies[2] > frequencies[0], 'BUY 3-beep chime ascends');
  assert.match(els['consensus-alert-last'].textContent, /A\+ BUY SETUP READY/);
  assert.match(els['consensus-trade-setup'].className, /ready-buy/);
  assert.match(els['consensus-setup-body'].innerHTML, /3,650\.00/);
  assert.equal(notifications.length, 1);

  // 5. Same 5m anchor does NOT spam 3 beeps on repeated 30s polls when Repeat is OFF.
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Same A+ setup on same 5m anchor is deduplicated');

  // 6. Enabling Repeat every 5m close fires 3 beeps on a new 5m candle anchor while A+ remains active.
  els['consensus-trigger-repeat'].checked = true;
  els['consensus-trigger-repeat'].onchange({target: els['consensus-trigger-repeat']});
  apiSetup = makeSetup({status_code: 'actionable', side: 'BUY', anchor_closed_at: '2026-12-01 13:40'});
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 3, 'Repeat mode plays 3 beeps on a new 5m close anchor while A+ stays active');

  // Same 13:40 anchor still deduplicates within that 5m window!
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Repeat mode still deduplicates within the same 5m candle');

  // 7. A+ SELL SETUP READY plays 3 descending beeps.
  apiSetup = makeSetup({status_code: 'actionable', side: 'SELL', anchor_closed_at: '2026-12-01 13:45'});
  tones = 0; frequencies = [];
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 3, 'A+ SELL SETUP READY must fire 3 beeps');
  assert(frequencies[2] < frequencies[0], 'SELL 3-beep chime descends');
  assert.match(els['consensus-trade-setup'].className, /ready-sell/);

  // 8. Mute suppresses sound tones while still updating the visual alert banner.
  click('consensus-alert-mute');
  assert.equal(els['consensus-alert-mute'].textContent, 'Sound: Muted');
  apiSetup = makeSetup({status_code: 'actionable', side: 'BUY', anchor_closed_at: '2026-12-01 13:50'});
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Muted mode suppresses oscillator tones');
  assert.match(els['consensus-alert-last'].textContent, /A\+ BUY SETUP READY/);

  // 9. Unavailable feed fails closed without false beeps.
  click('consensus-alert-mute'); // unmute
  apiAvailable = false;
  apiSetup = {available: false, status: 'UNAVAILABLE', status_code: 'unavailable'};
  tones = 0;
  click('consensus-check-now');
  await flush();
  assert.equal(tones, 0, 'Unavailable MT5 feed never fires beeps');
  assert.match(els['consensus-alert-status'].textContent, /paused waiting for verified closed MT5 Gold candles/);

  // 10. Turning Alerts OFF resumes standard 60s full-page refresh and stops polling.
  click('consensus-alert-toggle');
  const prevFetches = fetches;
  click('consensus-check-now');
  await flush();
  assert.equal(fetches, prevFetches);
  assert.equal(resumes, 2, 'Turning Alerts OFF resumes 60s full-screen auto-refresh');

  console.log('Gold Consensus 3-beep alert checks passed');
})().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
