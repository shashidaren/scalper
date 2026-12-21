const { test } = require('node:test');
const assert = require('node:assert/strict');
const {summary, chartZones, structureMarks, pipeline, chochModel, londonZoneModel} = require('../../gold_bot/static/zone_visuals.js');

function base() {
  return {live_status: {configured:true, active:true, connected:true, quote_fresh:true, market_data_stale:false,
      bid:100, ask:100.2, last_bar_utc:'2026-12-09T09:00:00'},
    indication:'BUY',
    timing:{status:'WAIT — RISK NOT VERIFIED', side:'BUY', technical_checks_passed:true, reason:'Technical checks passed; verify risk independently.'},
    zone_guide:{ok:true, risk_verified:true, time:'2026-12-09T09:00:00', mode:'trend-long', nofly:[], zones:[
      {side:'long', kind:'VAL', lo:99, hi:101, status:'armed', tradeable:true, ready:true}]}};
}
test('requires agreement and current executable-side quote in confirmed zone', () => {
  const d=base(); assert.equal(summary(d).state,'aligned');
  d.live_status.ask=102; assert.match(summary(d).title,/OUTSIDE/);
  d.live_status.ask=null; assert.match(summary(d).title,/QUOTE/);
  d.live_status.ask=100; d.zone_guide.zones[0].ready=false;
  assert.match(summary(d).title,/ZONE CONFIRMATION/);
});
test('legacy entry-window responses fail closed in the browser', () => {
  const d = base();
  d.timing = {status:'BUY ENTRY WINDOW', side:'BUY'};
  assert.equal(summary(d).state, 'wait');
  assert.match(summary(d).title, /CONSENSUS/);
});
test('consensus, session, feed, no-fly and risk gates all fail closed', () => {
  let d=base();d.timing.status='WAIT — EXTENDED'; d.timing.technical_checks_passed=false; d.timing.reason='wait for pullback';
  assert.equal(summary(d).reason,'wait for pullback');
  d=base();d.timing.side='SELL'; assert.match(summary(d).title,/DIRECTION/);
  d=base();d.zone_guide.mode='pre-market'; assert.match(summary(d).title,/SESSION/);
  d=base();d.zone_guide.nofly=['POC']; assert.match(summary(d).title,/NO-FLY/);
  d=base();d.zone_guide.risk_verified=false;assert.match(summary(d).title,/RISK NOT VERIFIED/);
  d=base();delete d.zone_guide.risk_verified;assert.match(summary(d).title,/RISK NOT VERIFIED/);
  d=base();d.zone_guide.zones[0].tradeable=false; assert.match(summary(d).title,/ZONE CONFIRMATION/);
  d=base();d.live_status.market_data_stale=true;assert.match(summary(d).title,/FEED/); assert.deepEqual(chartZones(d),[]);
  d=base();delete d.live_status.market_data_stale;assert.match(summary(d).title,/FEED/);
  d=base();d.zone_guide.time='old';assert.match(summary(d).title,/ZONE GUIDE/);assert.deepEqual(chartZones(d),[]);
  d=base();d.zone_guide.ok=false;d.zone_guide.reason='Missing history';assert.equal(summary(d).reason,'Missing history');
});
test('opposing confirmed zone and invalid bands are not treated as agreement', () => {
  const d=base(); d.zone_guide.zones[0].side='short';
  assert.match(summary(d).reason,/opposite/);
  d.zone_guide.zones[0].status='price above — invalid until lost';
  assert.equal(chartZones(d).length,0); assert.equal(summary(d).state,'wait');
});
test('sell alignment checks bid rather than ask', () => {
  const d=base();d.indication='SELL';d.timing={status:'WAIT — RISK NOT VERIFIED',side:'SELL',technical_checks_passed:true};
  d.zone_guide.zones[0].side='short';d.live_status.bid=100;d.live_status.ask=110;
  assert.equal(summary(d).state,'aligned');
  d.live_status.bid=98;assert.match(summary(d).title,/OUTSIDE/);
});

test('chart draws visible bands behind candles and labels distant zones without rescaling', () => {
  const fs = require('node:fs'); const vm = require('node:vm');
  const script = fs.readFileSync('gold_bot/static/consensus.js', 'utf8');
  const draw = script.slice(script.indexOf('  function drawChart(data)'), script.indexOf('  function renderZones(data)'));
  const fills=[];
  const ctx={setTransform(){},clearRect(){},fillText(){},beginPath(){},moveTo(){},lineTo(){},stroke(){},
    save(){},restore(){},rect(){},clip(){},setLineDash(){},fillRect(...x){fills.push({args:x,style:this.fillStyle});}};
  const canvas={clientWidth:800,clientHeight:340,width:0,height:0,getContext:()=>ctx};
  const elements={};
  const $=id=>id==='chart'?canvas:(elements[id] ||= {innerHTML:'',textContent:'', setAttribute(){}});
  const legend=$('chart-zones');
  const scope={window:{devicePixelRatio:1}, $, chartTimeframe:'M5', timeText:v=>v,
    ZoneVisuals:{chartZones}, price:v=>Number(v).toFixed(2), priceDigits:()=>2, esc:String};
  vm.createContext(scope); vm.runInContext(draw,scope);
  const d=base(); d.chart=[{time:'2026-12-09T09:00:00',open:100,close:100,low:99,high:101}];
  d.zone_guide.zones.push({side:'short',kind:'Distant',lo:1000,hi:1001,status:'armed'});
  scope.drawChart(d);
  assert.ok(fills.some(f=>f.style==='rgba(54,211,154,.14)'));
  assert.ok(!fills.some(f=>f.style==='rgba(255,101,122,.14)'));
  assert.match(legend.innerHTML,/Distant.*outside chart view/);
  fills.length=0; d.live_status.quote_fresh=false; scope.drawChart(d);
  assert.ok(!fills.some(f=>String(f.style).includes('.14)')));
  scope.chartTimeframe='M1'; d.chart_m1=[]; d.m1_status={ready:false,reason:'Waiting for M1'};
  scope.drawChart(d); assert.equal($('chart-asof').textContent,'Waiting for M1');
  assert.match($('chart-timeframe-note').textContent,/remain based on 5-minute/);
  d.chart_m1=[{time:'2026-12-09T09:01:00',open:100,close:100,low:99,high:101}];
  d.m1_status={ready:true,gaps:1}; scope.drawChart(d);
  assert.match($('chart-asof').textContent,/M1 closed/);
  assert.match($('chart-timeframe-note').textContent,/Gaps/);
});

test('structure marks are shown only with a live feed and inside the chart window', () => {
  const d = base();
  d.chart = [{time:'2026-12-09T08:00:00'}, {time:'2026-12-09T09:00:00'}];
  d.structure = {ready:true, events:[
    {kind:'bos', direction:'up', level:101.5, time:'2026-12-09T08:30:00'},
    {kind:'choch', direction:'down', level:99.5, time:'2026-12-08T23:00:00'}]};
  assert.deepEqual(structureMarks(d).map(e=>e.kind), ['bos']);
  d.live_status.connected = false;
  assert.deepEqual(structureMarks(d), []);
  d.live_status.connected = true;
  d.structure.ready = false;
  assert.deepEqual(structureMarks(d), []);
});

function pipelineBase() {
  const d = base();
  d.ready = true;
  d.indication = 'BUY';
  d.structure = {ready:true, trend:'bullish', vote:'BUY', state:'BOS up at 100.50', choppy:false,
    last_event:{kind:'bos', direction:'up', level:100.5, displacement:true, bars_ago:2},
    sweeps:[], fvgs:[]};
  return d;
}

test('pipeline shows technical agreement as a warning, never as trade approval', () => {
  const d = pipelineBase();
  d.zone_guide.risk_verified = false; // live bridge has no broker-verified sizing
  const p = pipeline(d);
  assert.equal(p.stages.length, 4);
  assert.deepEqual(p.stages.map(s => s.id), ['structure', 'zone', 'confirm', 'risk']);
  assert.equal(p.stages[0].state, 'ok');
  assert.match(p.stages[0].headline, /BOS up/);
  assert.equal(p.stages[1].state, 'ok');
  assert.match(p.stages[1].headline, /buy zone/i);
  assert.equal(p.stages[2].state, 'warn');
  assert.match(p.stages[2].headline, /BUY checks passed · not trade approval/);
  assert.equal(p.stages[3].state, 'warn');
  assert.match(p.stages[3].headline, /risk unverified/i);
  assert.equal(p.readyCount, 2);
});

test('pipeline reports disconnected feed as blocked/off stages', () => {
  const d = pipelineBase();
  d.live_status.active = false;
  d.live_status.connected = false;
  d.structure = null;
  d.ready = false;
  d.timing = {status:'NO TRADE', reason:'Live MT5 feed is not connected.'};
  const p = pipeline(d);
  assert.equal(p.stages[0].state, 'off');
  assert.equal(p.stages[1].state, 'off');
  assert.equal(p.stages[2].state, 'off');
  assert.equal(p.stages[3].state, 'off');
  assert.match(p.stages[3].headline, /Waiting for MT5/);

  // Was connected before, now dropped -> bad (needs attention).
  const d2 = pipelineBase();
  d2.live_status.active = true;
  d2.live_status.connected = false;
  const p2 = pipeline(d2);
  assert.equal(p2.stages[3].state, 'bad');
  assert.match(p2.stages[3].headline, /Disconnected/);
});

test('pipeline structure stage flags CHoCH, chop and missing structure honestly', () => {
  let d = pipelineBase();
  d.structure.last_event = {kind:'choch', direction:'down', level:99.2, displacement:false, bars_ago:1};
  d.structure.trend = 'bearish'; d.structure.vote = 'SELL'; d.structure.state = 'CHoCH down at 99.20';
  let p = pipeline(d);
  assert.match(p.stages[0].headline, /CHoCH down/);
  assert.match(p.stages[0].detail, /small body/);

  d = pipelineBase();
  d.structure.choppy = true;
  p = pipeline(d);
  assert.equal(p.stages[0].state, 'warn');
  assert.match(p.stages[0].detail, /choppy/);

  d = pipelineBase();
  d.structure = {ready:false, reason:'Need 13 closed bars for a stable swing read (5 available)'};
  p = pipeline(d);
  assert.equal(p.stages[0].state, 'off');
  assert.match(p.stages[0].detail, /Need 13 closed bars/);
});

test('pipeline zone stage distinguishes no-fly, approaching, confirmed-outside and missing zones', () => {
  let d = pipelineBase();
  d.zone_guide.nofly = ['near prev_POC 100.00'];
  let p = pipeline(d);
  assert.equal(p.stages[1].state, 'warn');
  assert.match(p.stages[1].headline, /no-fly/i);

  d = pipelineBase();
  d.zone_guide.zones[0].ready = false;
  d.zone_guide.zones[0].guidance_state = 'approach';
  d.zone_guide.zones[0].action = 'Wait for a pullback into 99.00–101.00';
  p = pipeline(d);
  assert.equal(p.stages[1].state, 'warn');
  assert.match(p.stages[1].headline, /Approaching/i);

  d = pipelineBase();
  d.zone_guide.zones[0].ready = true;
  d.live_status.ask = 102;
  p = pipeline(d);
  assert.equal(p.stages[1].state, 'warn');
  assert.match(p.stages[1].headline, /price outside/i);

  d = pipelineBase();
  d.zone_guide.zones = [];
  p = pipeline(d);
  assert.equal(p.stages[1].state, 'off');
  assert.match(p.stages[1].headline, /No active zone/i);
});

test('pipeline confirmation stage reflects timing gate reason', () => {
  let d = pipelineBase();
  d.timing = {status:'WAIT — BUY CONFIRMATION', side:'BUY', reason:'Majority is present, but the last completed M5 candle did not close strongly in that direction.'};
  let p = pipeline(d);
  assert.equal(p.stages[2].state, 'warn');
  assert.match(p.stages[2].headline, /Awaiting candle confirmation/);

  d = pipelineBase();
  d.timing = {status:'WAIT FOR ALIGNMENT', side:null, reason:'No 4-of-7 majority yet (3 BUY / 2 SELL).'};
  p = pipeline(d);
  assert.equal(p.stages[2].state, 'warn');
  assert.match(p.stages[2].headline, /No clear trigger/);

  d = pipelineBase();
  d.timing = {status:'WAIT — EXTENDED', side:'BUY', reason:'Price is more than 1.5 ATR from session VWAP $100.00; avoid chasing, wait for a pullback or reset.'};
  p = pipeline(d);
  assert.match(p.stages[2].headline, /Extended/);

  d = pipelineBase();
  d.timing = {status:'NO TRADE', side:null, reason:'Live MT5 feed is not connected.'};
  d.ready = true;
  p = pipeline(d);
  assert.equal(p.stages[2].state, 'bad');
  assert.match(p.stages[2].headline, /No trade/);
});

test('pipeline risk stage reports configured/fresh/risk states', () => {
  let d = pipelineBase();
  d.live_status.configured = false;
  let p = pipeline(d);
  assert.equal(p.stages[3].state, 'off');
  assert.match(p.stages[3].headline, /not configured/i);

  d = pipelineBase();
  d.live_status.market_data_stale = true;
  p = pipeline(d);
  assert.equal(p.stages[3].state, 'bad');
  assert.match(p.stages[3].headline, /Stale/);

  d = pipelineBase();
  d.timing = {status:'WAIT — SPREAD', side:'BUY', reason:'Current quote spread $5.00 is too wide versus ATR $2.00 (rule limit 0.25 ATR).'};
  p = pipeline(d);
  assert.equal(p.stages[3].state, 'warn');
  assert.match(p.stages[3].headline, /Spread too wide/);

  d = pipelineBase();
  d.zone_guide.risk_verified = true;
  p = pipeline(d);
  assert.equal(p.stages[3].state, 'ok');
  assert.match(p.stages[3].headline, /risk verified/i);
});


// --- CHoCH reversal card model -------------------------------------------

function chochBase() {
  return {
    live_status: {point_size: 0.01, active: true, connected: true, quote_fresh: true, market_data_stale: false},
    choch: {
      ready: true, state: 'CHOCH_CONFIRMED', direction: 'up', side: 'long',
      poi: {id: 'x', tf: 'H1', kind: 'fvg', side: 'bullish', lo: 4008, hi: 4012, mitigation: 'touched', age_bars: 11},
      sweep: {level: 3999.5, extreme: 3999, source: 'external swing low'},
      choch: {level: 4012.5, body_atr: 2.95, has_fvg: true, bars_after_sweep: 1},
      entry_zone: {kind: 'fvg', lo: 4008.5, hi: 4011, mid: 4009.75, retest: 'waiting'},
      invalidation: {price: 3998.39, basis: 'sweep extreme - 0.15 ATR'},
      targets: [{price: 4020.5, basis: 'opposing swing high', r: 0.95}],
      checks: {location: true, right_level: true, body_close: true, displacement: true},
      missing: [], alertable: true, bars_to_expiry: 40,
      alerts: {enabled: false, events: ['CHOCH_CONFIRMED']},
    },
  };
}

test('choch model reports an unavailable block as off, never as ready', () => {
  const m = chochModel({});
  assert.equal(m.state, 'off');
  assert.equal(m.step, -1);
  assert.match(m.headline, /not reporting/);
  assert.deepEqual(m.checks, []);
});

test('choch model maps the lifecycle onto five steps', () => {
  const d = chochBase();
  let m = chochModel(d);
  assert.equal(m.step, 3);
  assert.equal(m.tone, 'BUY');
  assert.equal(m.label, 'CHOCH CONFIRMED');
  assert.deepEqual(m.steps.map(s => s.done), [true, true, true, true, false]);
  assert.deepEqual(m.steps.map(s => s.current), [false, false, false, true, false]);
  assert.equal(m.checks.length, 4);
  assert.ok(m.checks.every(c => c.passed));
  assert.equal(m.plan.stop, 3998.39);
  assert.equal(m.targets[0].r, 0.95);
  assert.match(m.detail, /2\.95× ATR/);
  assert.match(m.alertText, /off/);

  d.choch.state = 'RETEST_ZONE';
  m = chochModel(d);
  assert.equal(m.step, 4);
  assert.match(m.detail, /returned into/);
});

test('choch model fails closed on idle, invalid and missing checks', () => {
  const d = chochBase();
  d.choch.state = 'IDLE';
  d.choch.reason = 'No higher-timeframe point of interest within reach.';
  let m = chochModel(d);
  assert.equal(m.step, 0);
  assert.equal(m.tone, 'NEUTRAL');
  assert.match(m.detail, /point of interest/);

  d.choch.state = 'INVALIDATED';
  d.choch.missing = ['closed through the sweep extreme'];
  m = chochModel(d);
  assert.equal(m.tone, 'NEUTRAL');
  assert.match(m.headline, /invalidated/);

  d.choch = {...chochBase().choch, state: 'SWEPT', checks: {}};
  d.choch.sweep = {level: 3999.5, extreme: 3999, source: 'prior london low'};
  m = chochModel(d);
  assert.ok(m.checks.every(c => !c.passed));
  assert.match(m.detail, /prior london low/);
});

test('choch model exposes alert switches without inventing a signal', () => {
  const d = chochBase();
  d.choch.alerts = {enabled: true, events: ['CHOCH_CONFIRMED', 'CHOCH_RETEST']};
  const m = chochModel(d);
  assert.match(m.alertText, /on/);
  assert.match(m.alertText, /CHOCH_CONFIRMED/);
  assert.equal(m.alertable, true);
  assert.ok(!('direction' in m) || typeof m.side === 'string');
});

test('pipeline zone stage reports inside-zone sizing block honestly and uses zone side when consensus is neutral', () => {
  let d = pipelineBase();
  d.zone_guide.zones[0].tradeable = false;
  let p = pipeline(d);
  assert.equal(p.stages[1].state, 'warn');
  assert.match(p.stages[1].headline, /sizing blocked/i);
  assert.match(p.stages[1].detail, /inside the zone/i);

  d = pipelineBase();
  d.indication = 'NEUTRAL';
  d.timing = {status: 'WAIT FOR ALIGNMENT', side: null};
  d.zone_guide.zones[0].side = 'long';
  p = pipeline(d);
  assert.equal(p.stages[1].state, 'ok');
  assert.match(p.stages[1].headline, /Inside buy zone/);
});

test('structure character names the last transition and clears on unavailable feed', () => {
  const fs = require('node:fs'), vm = require('node:vm');
  const script = fs.readFileSync('gold_bot/static/consensus.js', 'utf8');
  const render = script.slice(script.indexOf('  function renderStructure(data)'), script.indexOf('  function renderChoch(data)'));
  const elements = {};
  const $ = id => (elements[id] ||= {innerHTML:'', textContent:''});
  const scope = {$, esc:String, price:n=>Number(n).toFixed(2), timeText:String, metric:()=>''};
  vm.createContext(scope); vm.runInContext(render, scope);
  scope.renderStructure({structure:{ready:true, vote:'BUY', trend:'bullish', strength:3,
    state:'CHoCH up', last_event:{bars_ago:1,displacement:true}, fvgs:[], events:[],
    character:{current:'bullish',basis:'break sequence',choppy:true,
      last_change:{from:'bearish',to:'bullish',bars_ago:1,level:100,displacement:true}}}});
  assert.match($('structure-character').textContent, /bearish → bullish/);
  assert.match($('structure-character').textContent, /choppy/);
  scope.renderStructure({structure:null});
  assert.match($('structure-character').textContent, /unavailable/);
  assert.doesNotMatch($('structure-character').textContent, /bearish/);
});

// --- London-zone research card model ----------------------------------------

function londonZoneBase() {
  return {
    live_status: {point_size: 0.01, active: true, connected: true, quote_fresh: true, market_data_stale: false},
    london_zone: {
      ready: true, state: 'CONFIRMED', research_only: true,
      config: {enabled: true, timezone: 'Europe/London', session_start: '08:00',
        session_end: '17:00', min_r: 1.2, stop_buffer_abs: 0.10, stop_buffer_atr: 0.15,
        min_assumed_spread: 0.30, entry_slippage: 0.05},
      session: {date: '2026-01-15', in_session: true,
        start_utc: '2026-01-15T08:00:00', end_utc: '2026-01-15T17:00:00'},
      candidate: {lo: 4000, hi: 4005, zone_width: 5, formed_at: '2026-01-15T09:00:00',
        tapped_at: '2026-01-15T10:00:00', tap_count: 1, confirmed_at: '2026-01-15T10:05:00',
        checks: {formed_in_london: true, tapped_closed_overlap: true,
          tap_before_confirmation: true, bullish_confirmation: true,
          closes_above_zone: true, closes_above_prev_high: true,
          confirmation_touches_zone: true, contiguous_feed: true, in_session: true,
          plan_levels_valid: true, risk_reward_ok: true},
        plan: {valid: true, entry: 4020.20, entry_raw_close: 4020,
          assumed_spread: 0.30, entry_slippage: 0.05,
          stop: 3998.70, stop_basis: 'zone low 4000.00 - max(0.10, 0.15 x ATR)',
          target: 4100, target_basis: 'next confirmed swing high',
          risk: 21.5, reward: 79.8, rr: 3.71, reject_reasons: []}},
      plan: null, missing: [],
      alerts: {enabled: false, telegram: false},
      hint: 'Research-only approximation.',
    },
  };
}

test('london zone model fails closed when the block is missing', () => {
  const m = londonZoneModel({});
  assert.equal(m.state, 'off');
  assert.equal(m.step, -1);
  assert.match(m.headline, /not reporting/);
  assert.deepEqual(m.checks, []);
  assert.equal(m.plan, null);
});

test('london zone model walks candidate -> tap -> confirmation -> valid plan', () => {
  const m = londonZoneModel(londonZoneBase());
  assert.equal(m.state, 'CONFIRMED');
  assert.equal(m.tone, 'BUY');
  assert.match(m.headline, /hypothetical plan only/);
  assert.match(m.detail, /Not a fill and not a signal/);
  assert.deepEqual(m.steps.map(s => s.done), [true, true, true, true]);
  assert.ok(m.checks.length >= 10 && m.checks.every(c => c.passed));
  assert.equal(m.plan.target, 4100);
  assert.match(m.sessionText, /2026-01-15/);
  assert.match(m.configText, /Europe\/London/);
  assert.match(m.alertText, /no Telegram path/);
});

test('london zone model shows tapped and rejected states honestly', () => {
  let d = londonZoneBase();
  d.london_zone.state = 'TAPPED';
  d.london_zone.candidate.confirmed_at = null;
  d.london_zone.candidate.plan = null;
  let m = londonZoneModel(d);
  assert.deepEqual(m.steps.map(s => s.done), [true, true, false, false]);
  assert.deepEqual(m.steps.map(s => s.current), [false, false, true, false]);
  assert.match(m.headline, /waiting for the confirmation close/);
  assert.equal(m.plan, null);

  d = londonZoneBase();
  d.london_zone.state = 'REJECTED_PLAN';
  d.london_zone.candidate.plan.valid = false;
  d.london_zone.candidate.plan.reject_reasons = ['reward/risk 0.40R is below the 1.2R gate'];
  d.london_zone.missing = ['reward/risk 0.40R is below the 1.2R gate'];
  m = londonZoneModel(d);
  assert.match(m.headline, /plan rejected/);
  assert.equal(m.steps[3].done, false);
  assert.match(m.detail, /reward\/risk/);
});

test('london zone model withholds stale/disabled blocks and invalidated candidates', () => {
  let d = londonZoneBase();
  d.london_zone = {ready: false, state: 'STALE', reason: 'Live M5 feed is stale.',
    config: d.london_zone.config, session: d.london_zone.session,
    candidates: [], candidate: null, plan: null, checks: {}, missing: ['fresh bars']};
  let m = londonZoneModel(d);
  assert.match(m.headline, /stale/i);
  assert.equal(m.tone, 'NEUTRAL');
  assert.deepEqual(m.steps.map(s => s.done), [false, false, false, false]);

  d = londonZoneBase();
  d.london_zone.config.enabled = false;
  d.london_zone.state = 'DISABLED';
  d.london_zone.candidate = null;
  m = londonZoneModel(d);
  assert.match(m.headline, /Disabled/);

  d = londonZoneBase();
  d.london_zone.state = 'INVALIDATED';
  d.london_zone.candidate.terminal_reason = 'closed below the zone low before confirmation';
  m = londonZoneModel(d);
  assert.match(m.headline, /invalidated/);
  assert.match(m.detail, /below the zone low/);
});

test('london zone card renders research-only wording and the plan rows', () => {
  const fs = require('node:fs'), vm = require('node:vm');
  const script = fs.readFileSync('gold_bot/static/consensus.js', 'utf8');
  const render = script.slice(script.indexOf('  function renderLondonZone(data)'),
    script.indexOf('  function renderZones(data)'));
  const elements = {};
  const $ = id => (elements[id] ||= {innerHTML: '', textContent: '', className: ''});
  const scope = {$, esc: String, price: v => (v == null ? '—' : Number(v).toFixed(2)),
    timeText: String, number: (v, d) => Number(v).toFixed(d), metric: () => '',
    ZoneVisuals: {londonZoneModel}};
  vm.createContext(scope); vm.runInContext(render, scope);
  scope.renderLondonZone(londonZoneBase());
  assert.match($('london-zone-state').textContent, /RESEARCH ONLY/);
  assert.match($('london-zone-note').textContent, /hypothetical plan only/);
  assert.doesNotMatch($('london-zone-note').textContent, /trade approval|BUY NOW/);
  assert.match($('london-zone-plan').innerHTML, /Entry reference/);
  assert.match($('london-zone-plan').innerHTML, /Stop/);
  assert.match($('london-zone-checks').innerHTML, /✓/);
  scope.renderLondonZone({london_zone: null});
  assert.match($('london-zone-note').textContent, /not reporting/);
});
