const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { newHighModel } = require('../../gold_bot/static/zone_visuals.js');
const UI = require('../../gold_bot/static/ui_helpers.js');

// Shapes mirror gold_bot/new_high.py's _status()/evaluate() blocks exactly.
function readyBlock() {
  return {
    enabled: true, ready: true, state: true, trigger: true, status: 'trigger',
    side: 'long', day_bars: 276, lookback_days: 5, stop_atr: 1.5, target_atr: 3.0,
    max_hold_hours: 48, reason: null,
    entry: 4020.50, stop: 4007.25, target: 4047.00, atr_1h: 8.83,
    price: 4020.50, close: 4020.50, time: '2026-12-24T09:05:00',
  };
}
const watchingBlock = () => ({
  enabled: true, ready: false, state: true, trigger: false, status: 'watching',
  side: 'long', day_bars: 276, lookback_days: 5, stop_atr: 1.5, target_atr: 3.0,
  max_hold_hours: 48, reason: 'State already active (one trigger per state)',
  // A malformed/stale payload must never surface levels when not ready.
  entry: 4020.50, stop: 4007.25, target: 4047.00, atr_1h: 8.83,
  time: '2026-12-24T09:05:00',
});
const noStateBlock = () => ({
  enabled: true, ready: false, state: false, trigger: false, status: 'no-state',
  side: 'long', day_bars: 276, lookback_days: 5, stop_atr: 1.5, target_atr: 3.0,
  max_hold_hours: 48, reason: 'Not a five-day high yet',
});
const disabledBlock = () => ({
  enabled: false, ready: false, state: null, trigger: false, status: 'no-state',
  side: 'long', day_bars: 276, lookback_days: 5, stop_atr: 1.5, target_atr: 3.0,
  max_hold_hours: 48, reason: 'New-high signal is switched off (GOLD_NEW_HIGH=0)',
  entry: 4020.50, stop: 4007.25, target: 4047.00, atr_1h: 8.83,
  time: '2026-12-24T09:05:00',
});

test('newHighModel fails closed when the block is missing', () => {
  for (const data of [{}, {new_high: null}, {new_high: 'nope'}, null, undefined]) {
    const m = newHighModel(data);
    assert.equal(m.state, 'off');
    assert.equal(m.label, 'UNAVAILABLE');
    assert.equal(m.tone, 'NEUTRAL');
    assert.equal(m.ready, false);
    assert.equal(m.plan, null);
    assert.match(m.detail, /did not include a new_high block/);
    assert.deepEqual(m.steps.map(s => s.current), [false, false, false]);
  }
});

test('newHighModel keeps the disabled/stale reason and shows no plan', () => {
  let m = newHighModel({new_high: disabledBlock()});
  assert.equal(m.state, 'off');
  assert.equal(m.enabled, false);
  assert.equal(m.label, 'UNAVAILABLE');
  assert.equal(m.plan, null);
  assert.equal(m.reason, 'New-high signal is switched off (GOLD_NEW_HIGH=0)');
  assert.match(m.detail, /GOLD_NEW_HIGH=0/);

  const stale = {...disabledBlock(), enabled: true, status: 'no-state',
    reason: 'Feed not fresh; new-high block withheld.'};
  // enabled:true in the payload but the backend withheld it fail-closed via
  // ready:false + no trigger state; the reason still leads and no plan shows.
  stale.ready = false;
  m = newHighModel({new_high: stale});
  assert.equal(m.plan, null);
  assert.equal(m.ready, false);
  assert.match(m.detail, /Feed not fresh/);
});

test('newHighModel maps watching/no-state and never surfaces levels when not ready', () => {
  let m = newHighModel({new_high: watchingBlock()});
  assert.equal(m.state, 'watching');
  assert.equal(m.status, 'watching');
  assert.equal(m.label, 'WATCHING');
  assert.equal(m.tone, 'NEUTRAL');
  assert.equal(m.plan, null);
  assert.match(m.detail, /State already active/);
  assert.deepEqual(m.steps.map(s => s.done), [true, false, false]);
  assert.deepEqual(m.steps.map(s => s.current), [false, true, false]);

  m = newHighModel({new_high: noStateBlock()});
  assert.equal(m.state, 'no-state');
  assert.equal(m.label, 'NO-STATE');
  assert.equal(m.plan, null);
  assert.match(m.detail, /Not a five-day high yet/);
  assert.deepEqual(m.steps.map(s => s.current), [true, false, false]);

  // Unknown status is unavailable, not a fabricated state.
  m = newHighModel({new_high: {...noStateBlock(), status: 'banana'}});
  assert.equal(m.state, 'off');
  assert.equal(m.status, null);
  assert.equal(m.plan, null);
});

test('newHighModel passes a ready trigger through verbatim and says frozen lead', () => {
  const m = newHighModel({new_high: readyBlock()});
  assert.equal(m.state, 'trigger');
  assert.equal(m.label, 'TRIGGER');
  assert.equal(m.tone, 'BUY');
  assert.equal(m.ready, true);
  assert.deepEqual(m.plan, {
    entry: 4020.50, stop: 4007.25, target: 4047.00, atr1h: 8.83,
    time: '2026-12-24T09:05:00',
  });
  assert.equal(m.dayBars, 276);
  assert.equal(m.lookbackDays, 5);
  assert.equal(m.stopAtr, 1.5);
  assert.equal(m.targetAtr, 3.0);
  assert.match(m.configText, /276 M5 bars\/day · 5 prior days/);
  assert.match(m.configText, /stop 1\.50× H1 ATR · target 3\.00× H1 ATR/);
  assert.match(m.configText, /max hold 48h/);
  assert.deepEqual(m.steps.map(s => s.done), [true, true, false]);
  assert.deepEqual(m.steps.map(s => s.current), [false, false, true]);
  assert.match(m.hint, /Frozen lead, not a proven edge/);
  assert.match(m.hint, /not a trade approval/);
  assert.match(m.hint, /excluded from the 4-of-7 majority/);
  assert.match(m.hint, /zone-call lifecycle and any order path/);
  assert.match(m.hint, /journaled and paper-eligible/);

  // Malformed numbers become null (renderer shows —), never NaN prices.
  const bad = newHighModel({new_high: {...readyBlock(), entry: 'soon', atr_1h: null}});
  assert.equal(bad.plan.entry, null);
  assert.equal(bad.plan.atr1h, null);
});

// Drive the real renderNewHigh from consensus.js against a stub DOM, the
// same way zone_visuals.test.js drives renderLondonZone.
function renderHarness() {
  const script = fs.readFileSync('gold_bot/static/consensus.js', 'utf8');
  const render = script.slice(script.indexOf('  function renderNewHigh(data)'),
    script.indexOf('  function renderZones(data)'));
  assert.ok(render.length > 0, 'renderNewHigh extraction');
  const elements = {};
  const $ = id => (elements[id] ||= {innerHTML: '', textContent: '', className: ''});
  const metric = (label, value, note = '') =>
    `<div class="metric"><label>${UI.esc(label)}</label><strong>${UI.esc(value)}</strong><small>${UI.esc(note)}</small></div>`;
  const scope = {
    $, esc: UI.esc, number: UI.number, timeText: UI.timeText, metric,
    price: v => UI.formatPrice(v, 0.01),
    ZoneVisuals: {newHighModel},
  };
  vm.createContext(scope);
  vm.runInContext(render, scope);
  return {renderNewHigh: scope.renderNewHigh, $};
}

test('renderNewHigh shows the frozen-lead trigger plan only when ready', () => {
  const {renderNewHigh, $} = renderHarness();
  renderNewHigh({new_high: readyBlock()});
  assert.match($('new-high-state').textContent, /^RESEARCH ONLY · FROZEN LEAD · TRIGGER$/);
  assert.equal($('new-high-state').className, 'badge BUY');
  assert.match($('new-high-note').textContent, /not a trade approval/);
  assert.match($('new-high-config').textContent, /276 M5 bars\/day · 5 prior days/);
  assert.match($('new-high-config').textContent, /stop 1\.50× H1 ATR/);
  const facts = $('new-high-facts').innerHTML;
  assert.match(facts, /watching|trigger/);
  assert.match(facts, /4020\.50/);            // entry
  assert.match(facts, /4007\.25/);            // stop
  assert.match(facts, /4047\.00/);            // target
  assert.match(facts, /8\.83/);               // H1 ATR
  assert.match(facts, /2026-12-24 09:05:00 UTC/); // trigger time
  assert.match(facts, /1\.50× H1 ATR/);
  assert.match(facts, /3\.00× H1 ATR/);
  assert.match($('new-high-plan').innerHTML, /Entry reference 4020\.50/);
  assert.match($('new-high-plan').innerHTML, /Stop 4007\.25/);
  assert.match($('new-high-plan').innerHTML, /Target 4047\.00/);
  assert.match($('new-high-hint').textContent, /not a proven edge/);
  assert.match($('new-high-hint').textContent, /not a trade approval/);
  assert.doesNotMatch($('new-high-note').textContent, /BUY NOW|trade approval — enter/i);
});

test('renderNewHigh fails closed: disabled reason verbatim, no fabricated levels', () => {
  const {renderNewHigh, $} = renderHarness();
  renderNewHigh({new_high: disabledBlock()});
  assert.match($('new-high-state').textContent, /RESEARCH ONLY · FROZEN LEAD · UNAVAILABLE/);
  assert.equal($('new-high-state').className, 'badge NEUTRAL');
  assert.match($('new-high-note').textContent, /New-high signal is switched off \(GOLD_NEW_HIGH=0\)/);
  assert.match($('new-high-missing').innerHTML, /GOLD_NEW_HIGH=0/);
  // Even though the payload carried entry/stop/target, nothing is shown.
  assert.doesNotMatch($('new-high-facts').innerHTML, /4020\.50|4007\.25|4047\.00/);
  assert.doesNotMatch($('new-high-plan').innerHTML, /4020\.50|4007\.25|4047\.00/);
  assert.match($('new-high-plan').innerHTML, /no entry, stop or target is shown/);

  renderNewHigh({new_high: watchingBlock()});
  assert.match($('new-high-state').textContent, /FROZEN LEAD · WATCHING/);
  assert.match($('new-high-missing').innerHTML, /State already active/);
  assert.doesNotMatch($('new-high-plan').innerHTML, /4020\.50/);

  renderNewHigh({new_high: null});
  assert.match($('new-high-state').textContent, /UNAVAILABLE/);
  assert.match($('new-high-note').textContent, /did not include a new_high block/);
  assert.doesNotMatch($('new-high-facts').innerHTML, /4020\.50/);
});

test('renderNewHigh escapes server-supplied reason text', () => {
  const {renderNewHigh, $} = renderHarness();
  renderNewHigh({new_high: {...noStateBlock(), reason: '<script>alert(1)</script>'}});
  assert.doesNotMatch($('new-high-missing').innerHTML, /<script>/);
  assert.match($('new-high-missing').innerHTML, /&lt;script&gt;/);
  assert.match($('new-high-facts').innerHTML, /&lt;script&gt;/);
});

test('consensus page wires the new-high card next to London zone with bumped assets', () => {
  const html = fs.readFileSync('gold_bot/static/consensus.html', 'utf8');
  const js = fs.readFileSync('gold_bot/static/consensus.js', 'utf8');
  for (const id of ['new-high-state', 'new-high-note', 'new-high-config', 'new-high-steps',
                    'new-high-facts', 'new-high-plan', 'new-high-missing', 'new-high-hint']) {
    assert.match(html, new RegExp(`id="${id}"`), id);
  }
  assert.match(html, /<h2>New five-day high <span id="new-high-state" class="badge NEUTRAL">RESEARCH ONLY · FROZEN LEAD/);
  // Honesty text is present in the static HTML, before any JS runs.
  assert.match(html, /Frozen lead, not a proven edge and not a trade approval/);
  assert.match(html, /excluded from the 4-of-7 majority, the entry-timing gate, the zone-call lifecycle and any order path/);
  // Order: after the London-zone card, before the "How to read" card.
  assert.ok(html.indexOf('id="london-zone-note"') < html.indexOf('id="new-high-note"'));
  assert.ok(html.indexOf('id="new-high-note"') < html.indexOf('How to read this guide'));
  // Cache-busting, and the renderer is on both the live and error paths.
  assert.match(html, /consensus\.js\?v=20261224-new-high/);
  assert.match(html, /zone_visuals\.js\?v=20261224-new-high/);
  assert.match(js, /renderNewHigh\(data\)/);
  assert.match(js, /renderNewHigh\(\{new_high: null\}\)/);
  assert.match(js, /data\.new_high|newHighModel\(data\)/);
});
