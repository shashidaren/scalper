const { test } = require('node:test');
const assert = require('node:assert/strict');
const Beep = require('../../gold_bot/static/liquidity_beep.js');

function liq(level, sweeps = [], headline = '') {
  return {fresh: true, level, sweeps, headline: headline || `level ${level}`};
}

const sweepA = {kind: 'sweep_high', price: 101.0, extreme: 101.2, time: '2026-12-15T09:00:00'};
const sweepB = {kind: 'sweep_low', price: 99.0, extreme: 98.8, time: '2026-12-15T09:05:00'};

test('WATCH gets one soft ping; escalation to HIGH gets a distinct urgent double-tone', () => {
  assert.deepEqual(Beep.liquidityBeepDecision(liq('ok'), liq('watch')),
    {beeps: 1, kind: 'escalation', reason: 'level watch', urgent: false});
  assert.equal(Beep.liquidityBeepDecision(liq('ok'), liq('high')).beeps, 2);
  assert.equal(Beep.liquidityBeepDecision(liq('watch'), liq('high')).beeps, 2);
  assert.equal(Beep.liquidityBeepDecision(liq('watch'), liq('high')).kind, 'escalation');
  assert.equal(Beep.liquidityBeepDecision(liq('watch'), liq('high')).urgent, true);
});

test('Quick-test ready ping fires only on a fresh transition into ALL PRESENT', () => {
  const waiting = {fresh: true, state: 'waiting'};
  const ready = {fresh: true, state: 'context-present'};
  const withheld = {fresh: false, state: 'withheld'};
  assert.equal(Beep.quickTestBeepDecision(null, ready).beeps, 0);
  assert.equal(Beep.quickTestBeepDecision(withheld, ready).beeps, 0);
  assert.equal(Beep.quickTestBeepDecision(waiting, waiting).beeps, 0);
  const transition = Beep.quickTestBeepDecision(waiting, ready);
  assert.deepEqual(transition, {
    beeps: 1, kind: 'quick-test-ready',
    reason: 'All Quick-test ingredients present', urgent: false,
  });
  assert.equal(Beep.quickTestBeepDecision(ready, ready).beeps, 0);
  // If the conditions drop and later become true again, the new transition is audible.
  assert.equal(Beep.quickTestBeepDecision(waiting, ready).beeps, 1);
});

test('no beep without escalation, on de-escalation, or on the first snapshot', () => {
  assert.equal(Beep.liquidityBeepDecision(liq('watch'), liq('watch')).beeps, 0);
  assert.equal(Beep.liquidityBeepDecision(liq('high'), liq('high')).beeps, 0);
  assert.equal(Beep.liquidityBeepDecision(liq('high'), liq('watch')).beeps, 0);
  assert.equal(Beep.liquidityBeepDecision(liq('watch'), liq('ok')).beeps, 0);
  assert.equal(Beep.liquidityBeepDecision(liq('ok'), liq('ok')).beeps, 0);
  // First snapshot after load / reconnect: never beep for state we did not watch arrive.
  assert.equal(Beep.liquidityBeepDecision(null, liq('high')).beeps, 0);
  assert.equal(Beep.liquidityBeepDecision(undefined, liq('watch')).beeps, 0);
  assert.equal(Beep.liquidityBeepDecision({fresh: false, level: 'withheld'}, liq('high')).beeps, 0);
});

test('never beeps while the feed is withheld or the model is missing', () => {
  assert.equal(Beep.liquidityBeepDecision(liq('ok'), {fresh: false, level: 'withheld'}).beeps, 0);
  assert.equal(Beep.liquidityBeepDecision(liq('ok'), null).beeps, 0);
  assert.equal(Beep.liquidityBeepDecision(liq('ok'), {fresh: true, level: 'withheld'}).beeps, 0);
  assert.equal(Beep.liquidityBeepDecision(liq('ok'), {}).beeps, 0);
});

test('a new sweep beeps even when the level was already WATCH', () => {
  const prev = liq('watch', [sweepA]);
  const next = liq('watch', [sweepA, sweepB]);
  const d = Beep.liquidityBeepDecision(prev, next);
  assert.equal(d.beeps, 1);
  assert.equal(d.kind, 'sweep');
  assert.match(d.reason, /sweep_low/);
  // Same sweeps again: silent.
  assert.equal(Beep.liquidityBeepDecision(next, liq('watch', [sweepA, sweepB])).beeps, 0);
  // New sweep arriving with escalation to HIGH: the urgent double-tone wins.
  const hot = Beep.liquidityBeepDecision(liq('watch', [sweepA]), liq('high', [sweepA, sweepB]));
  assert.equal(hot.beeps, 2);
  assert.equal(hot.kind, 'escalation');
  assert.equal(hot.urgent, true);
});

test('sweep identity is time + kind + price', () => {
  assert.equal(Beep.sweepKey(sweepA), '2026-12-15T09:00:00|sweep_high|101');
  assert.deepEqual(Beep.newSweeps(liq('ok', [sweepA]), liq('ok', [sweepA, sweepB])), [sweepB]);
  assert.deepEqual(Beep.newSweeps(null, liq('ok', [sweepA])), [sweepA]);
  assert.deepEqual(Beep.newSweeps(liq('ok'), liq('ok')), []);
  // A re-priced sweep at the same bar counts as new (different price).
  const moved = {...sweepA, price: 101.5};
  assert.equal(Beep.newSweeps(liq('ok', [sweepA]), liq('ok', [moved])).length, 1);
});

function fakeStorage(initial = {}) {
  const map = {...initial};
  return {
    getItem: k => (k in map ? map[k] : null),
    setItem: (k, v) => { map[k] = String(v); },
    map,
  };
}

function fakeAudioContext() {
  const calls = [];
  class FakeOsc {
    constructor() { this.type = ''; this.frequency = {value: 0}; }
    connect() { return this; }
    start(t) { calls.push({op: 'start', t, freq: this.frequency.value}); }
    stop(t) { calls.push({op: 'stop', t}); }
  }
  class FakeGain {
    constructor() { this.gain = {setValueAtTime() {}, exponentialRampToValueAtTime() {}}; }
    connect() { return this; }
  }
  class FakeAC {
    constructor() { this.state = 'running'; this.currentTime = 100; this.destination = {}; }
    createOscillator() { const o = new FakeOsc(); calls.push({op: 'osc', o}); return o; }
    createGain() { return new FakeGain(); }
    resume() { return Promise.resolve(); }
  }
  return {FakeAC, calls};
}

test('player is off by default, persists the choice, and respects cooldown except for HIGH escalation', () => {
  const storage = fakeStorage();
  const {FakeAC, calls} = fakeAudioContext();
  let now = 1000000;
  const player = Beep.createPlayer({storage, AudioContext: FakeAC, now: () => now, cooldownMs: 60000});
  assert.equal(player.isEnabled(), false);
  assert.equal(player.play(1), false); // disabled: silent

  player.setEnabled(true);
  assert.equal(player.isEnabled(), true);
  assert.equal(storage.map[Beep.STORAGE_KEY], '1');

  assert.equal(player.play(1), true);
  assert.equal(calls.filter(c => c.op === 'start').length, 1);
  assert.equal(calls.find(c => c.op === 'start').freq, 740); // softer WATCH ping
  assert.equal(player.play(1), false); // cooldown blocks a repeat sweep
  assert.equal(player.play(2, {urgent: true}), true); // HIGH escalation cuts through
  assert.deepEqual(calls.filter(c => c.op === 'start').slice(1).map(c => c.freq), [880, 1175]);
  assert.equal(player.play(2), false); // another non-urgent alert is still cooled down
  now += 60000;
  assert.equal(player.play(2), true);
  assert.equal(calls.filter(c => c.op === 'start').length, 5); // 1 + 2 + 2 tones

  // A fresh player over the same storage starts enabled.
  const again = Beep.createPlayer({storage, AudioContext: FakeAC, now: () => now});
  assert.equal(again.isEnabled(), true);
  again.setEnabled(false);
  assert.equal(storage.map[Beep.STORAGE_KEY], '0');
});

test('Quick-test ready ping is a distinct high note and shares the alert cooldown', () => {
  const storage = fakeStorage();
  const {FakeAC, calls} = fakeAudioContext();
  let now = 2000000;
  const player = Beep.createPlayer({storage, AudioContext: FakeAC, now: () => now, cooldownMs: 60000});
  assert.equal(player.playReady(), false); // disabled
  player.setEnabled(true);
  assert.equal(player.playReady(), true);
  assert.equal(calls.find(c => c.op === 'start').freq, 1046);
  assert.equal(player.play(1), false); // same cooldown suppresses duplicate alert
  now += 60000;
  assert.equal(player.playReady(), true);
  assert.equal(calls.filter(c => c.op === 'start').length, 2);
});

test('player test() previews one beep even while disabled', () => {
  const {FakeAC, calls} = fakeAudioContext();
  const player = Beep.createPlayer({storage: fakeStorage(), AudioContext: FakeAC, now: () => 0});
  assert.equal(player.isEnabled(), false);
  assert.equal(player.test(), true);
  assert.equal(calls.filter(c => c.op === 'start').length, 1);
  player.setEnabled(true);
  assert.equal(player.play(1), true); // preview did not consume live cooldown
});

test('player safely no-ops without Web Audio (Node / unsupported browser)', () => {
  const player = Beep.createPlayer({storage: fakeStorage(), AudioContext: null, now: () => 0});
  player.setEnabled(true);
  assert.equal(player.play(3), false);
  assert.equal(player.test(), false);
});
