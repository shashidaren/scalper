const { test } = require('node:test');
const assert = require('node:assert/strict');
const {summary, chartZones, structureMarks, pipeline, chochModel, londonZoneModel, zoneCallModel, tpLadderModel,
  zoneFreshness, withholdOldCall} = require('../../gold_bot/static/zone_visuals.js');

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

// ---- zone calls (two-step PAY ATTENTION -> IN ZONE -> BUY/SELL NOW) ----

function zoneCallBase() {
  return {
    live_status: {configured:true, active:true, connected:true, quote_fresh:true,
      market_data_stale:false, bid:100, ask:100.2, point_size:0.01,
      last_bar_utc:'2026-12-22T09:00:00'},
    zone_calls: {
      ready: true, state: 'WATCHING',
      headline: '👀 PAY ATTENTION — LOOKING FOR SELLs',
      sub: 'SELL zone 104.00–106.00 (Order block (M5)); price is 1.20 × ATR from the zone.',
      call_text: '👀 Looking for SELLs — pay attention\n\nSELL ZONE RANGE: 104.00 - 106.00\n\nWait for the SELL NOW text. Do not sell yet.',
      missing: ['Wait for price to tap 104.00–106.00 on a closed M5 bar'],
      counts: {watching:1, in_zone:0, confirmed:0, now:0, terminal:0},
      mid: 102.0, atr: 1.5,
      primary: {
        side:'short', source:'order_block', kind:'Order block (M5)',
        lo:104, hi:106, level:105, state:'WATCHING', plan:null,
        formed_at:'2026-12-22T08:30:00', detail:'test block',
        position:'below_zone', distance_atr:1.33, now:false, missed:false,
        confluence:[{key:'htf', label:'H1 bias aligned', passed:true, detail:'H1 is bearish'}],
      },
      candidates: [{
        side:'short', source:'order_block', kind:'Order block (M5)',
        lo:104, hi:106, state:'WATCHING', position:'below_zone', distance_atr:1.33,
        formed_at:'2026-12-22T08:30:00', now:false,
      }],
    },
  };
}

test('zoneCallModel: watching state lights step 1 only and formats the range', () => {
  const m = zoneCallModel(zoneCallBase());
  assert.equal(m.fresh, true);
  assert.equal(m.side, 'short');
  assert.equal(m.tone, 'SELL');
  assert.equal(m.now, false);
  assert.equal(m.steps[0].current, true);
  assert.equal(m.steps[1].current, false);
  assert.equal(m.steps[2].current, false);
  assert.match(m.callText, /SELL ZONE RANGE: 104\.00 - 106\.00/);
  assert.match(m.callText, /Wait for the SELL NOW text/);
  assert.equal(m.candidates[0].rangeText, '104.00–106.00');
  assert.equal(m.candidates[0].stateLabel, 'WATCHING');
  assert.equal(m.candidates[0].distanceText, '$2.00 away (1.33 × ATR)');
  assert.equal(m.progress, null); // no plan before confirmation
});

test('zoneCallModel: a waiting buy and sell zone show together and take no side', () => {
  const d = zoneCallBase();
  const sell = {...d.zone_calls.primary, id:'s1'};
  const buy = {...sell, id:'b1', side:'long', lo:94, hi:99, state:'IN_ZONE'};
  Object.assign(d.zone_calls, {pair:[sell, buy], candidates:[sell, buy], primary:sell});
  const m = zoneCallModel(d);
  assert.equal(m.tone, 'NEUTRAL');
  assert.deepEqual(m.pair.map(c => c.id), ['s1', 'b1']);
  assert.deepEqual(m.live.map(c => c.id), ['s1', 'b1']);
  assert.equal(m.live[1].stateLabel, 'TOUCHED'); // price has left it again
  Object.assign(d.zone_calls, {primary:buy, state:'IN_ZONE'});
  const swapped = zoneCallModel(d);
  assert.deepEqual(swapped.steps.map(s => s.current), m.steps.map(s => s.current));
  assert.equal(swapped.tone, 'NEUTRAL');
});

test('zoneCallModel: NOW state labels step 3 with the side word and computes progress', () => {
  const d = zoneCallBase();
  d.zone_calls.state = 'CONFIRMED';
  d.zone_calls.headline = '🔴 SELL NOW 🔴';
  d.zone_calls.primary = {...d.zone_calls.primary, state:'CONFIRMED', now:true, missed:false,
    position:'inside_zone', distance_atr:0, current_r:0.4,
    plan:{side:'short', entry:105, entry_range:{lo:104.4, hi:105.6},
      stop:106.5, risk:1.5, targets:[103.5, 102.75, 102],
      target_sources:['structure swing','1.5R projection','2.0R projection'],
      stop_basis:'zone high + buffer', rr:[1, 1.5, 2], confirmed_close:104.6},
    confirmed_at:'2026-12-22T08:55:00', targets_touched:[]};
  d.zone_calls.mid = 104.4;
  const m = zoneCallModel(d);
  assert.equal(m.now, true);
  assert.equal(m.steps[2].current, true);
  assert.match(m.steps[2].label, /SELL NOW/);
  assert.equal(m.progress.currentR, 0.4);
  // Short: TP1 103.5 is 0.9 below mid 104.4; SL 106.5 is 2.1 above mid.
  assert.ok(Math.abs(m.progress.toTP1 - 0.9) < 1e-9);
  assert.ok(Math.abs(m.progress.toSL - 2.1) < 1e-9);
  assert.equal(m.progress.pastSL, false);
});

test('zoneCallModel: progress flags a live mid past the SL reference', () => {
  const d = zoneCallBase();
  d.zone_calls.primary = {...d.zone_calls.primary, state:'CONFIRMED', now:false, missed:true,
    current_r:-1.2,
    plan:{side:'short', entry:105, entry_range:{lo:104.4, hi:105.6},
      stop:106.5, risk:1.5, targets:[103.5, 102.75, 102], rr:[1,1.5,2]}};
  d.zone_calls.mid = 107.0; // beyond the 106.5 stop
  const m = zoneCallModel(d);
  assert.equal(m.missed, true);
  assert.equal(m.progress.pastSL, true);
});

test('zoneCallModel: missed and terminal states are not NOW', () => {
  const d = zoneCallBase();
  d.zone_calls.state = 'CONFIRMED';
  d.zone_calls.primary = {...d.zone_calls.primary, state:'CONFIRMED', now:false, missed:true};
  let m = zoneCallModel(d);
  assert.equal(m.now, false);
  assert.equal(m.missed, true);
  assert.equal(m.steps[2].current, true); // confirmation happened, price ran

  d.zone_calls.state = 'INVALIDATED';
  d.zone_calls.primary = {...d.zone_calls.primary, state:'INVALIDATED', now:false, missed:false};
  m = zoneCallModel(d);
  assert.equal(m.tone, 'NEUTRAL'); // a dead sell zone is not a buy signal
  // It died while still watching (never tapped/confirmed), so step 1 is the
  // dead step — not the confirmation step it never reached.
  assert.equal(m.steps[0].dead, true);
  assert.equal(m.steps[2].current, false);
});

test('zoneCallModel: missing block and stale feed fail closed to WAIT', () => {
  let m = zoneCallModel({live_status: {point_size: 0.01}});
  assert.equal(m.state, 'off');
  assert.equal(m.fresh, false);
  assert.match(m.headline, /UNAVAILABLE/);
  assert.equal(m.primary, null);

  const d = zoneCallBase();
  d.zone_calls = {ready:false, state:'STALE', headline:'⏳ WAIT · FEED STALE',
    sub:'withheld', call_text:'', primary:null, candidates:[], missing:['fresh data']};
  m = zoneCallModel(d);
  assert.equal(m.fresh, false);
  assert.equal(m.state, 'STALE');
  assert.equal(m.now, false);
  assert.match(m.headline, /FEED STALE/);
});

test('zone calls page wires the banner, copy button, beep and chart canvas', () => {
  const fs = require('node:fs');
  const html = fs.readFileSync('gold_bot/static/zone_calls.html', 'utf8');
  const js = fs.readFileSync('gold_bot/static/zone_calls.js', 'utf8');
  for (const id of ['zc-banner','zc-headline','zc-sub','zc-steps','zc-call-text','zc-copy',
                    'zc-click-note','zc-beep-toggle','zc-beep-test','zc-chart','zc-plan','zc-missing',
                    'zc-checks','zc-candidates','zc-status']) {
    assert.match(html, new RegExp(`id="${id}"`), id);
  }
  assert.match(html, /href="\/zones" aria-current="page"/);
  assert.match(js, /\/api\/consensus/);
  assert.match(js, /zoneCallModel/);
  assert.match(js, /playReady\(\)/);           // beep once on the NOW transition
  assert.match(js, /clipboard\.writeText/);    // copyable Callisto-style call text
  assert.match(js, /MISSED|past SL/);          // no-chase guard is visible
  // The MT5 click guidance: market-click is sanctioned only inside
  // NOW (inside the range), and explicitly forbidden before confirmation.
  assert.match(js, /zc-click-note/);
  assert.match(js, /may market/);
  assert.match(js, /Do not click in MT5 yet/);
  assert.match(js, /treat it as missed/);
});

test('tpLadderModel: 0.08 ladder splits 0.03/0.02/0.02 with a 0.01 runner and BE after TP1', () => {
  const d = zoneCallBase();
  d.zone_calls.state = 'CONFIRMED';
  d.zone_calls.spread = 0.2; d.zone_calls.atr = 2.0;
  d.zone_calls.primary = {...d.zone_calls.primary, state:'CONFIRMED', now:true, missed:false,
    targets_touched:['TP1'],
    plan:{side:'short', entry:105, stop:106.5, risk:1.5, entry_range:{lo:104.4, hi:105.6},
      targets:[103.5, 102.75, 102], target_sources:['structure swing','level','level'],
      rr:[1, 1.5, 2], confirmed_close:104.6}};
  d.structure = {ready:true, swing_high:{price:106.9}, swing_low:{price:100}};
  const lad = tpLadderModel(d, {volume:0.08, step:0.01, contractOz:100});
  assert.equal(lad.ready, true);
  assert.equal(lad.totalSteps, 8);
  // BE buffer = max(spread .2, 5% ATR .1, .1) = .2 -> short BE = 105 - .2
  assert.equal(lad.beBuffer, 0.2);
  assert.equal(lad.beStop, 104.8);
  const byStage = Object.fromEntries(lad.rows.map(r => [r.stage, r]));
  assert.equal(byStage.ENTRY.remainingVolume, 0.08);
  assert.equal(byStage.ENTRY.newStop, 106.5);
  assert.equal(byStage.TP1.closeVolume, 0.03);
  assert.equal(byStage.TP1.remainingVolume, 0.05);
  assert.equal(byStage.TP1.newStop, 104.8);          // BE + buffer
  assert.equal(byStage.TP1.touched, true);
  assert.equal(byStage.TP1.estProfitUsd, 4.5);       // (105-103.5)*3oz
  assert.equal(byStage.TP2.closeVolume, 0.02);
  assert.equal(byStage.TP2.remainingVolume, 0.03);
  assert.equal(byStage.TP2.newStop, 103.5);          // lock at TP1
  assert.equal(byStage.TP2.isNext, true);
  assert.equal(byStage.TP3.closeVolume, 0.02);
  assert.equal(byStage.TP3.newStop, 102.75);         // lock at TP2
  assert.equal(byStage.RUNNER.closeVolume, 0.01);
  assert.equal(byStage.RUNNER.remainingVolume, 0);
  // Short runner: min(lock TP2 102.75, swing high 106.9) = 102.75
  assert.equal(byStage.RUNNER.newStop, 102.75);
  assert.equal(lad.fullRiskUsd, 12);                 // 1.5 * 8oz
});

test('tpLadderModel: risk budget warning suggests a step-rounded smaller volume', () => {
  const d = zoneCallBase();
  d.zone_calls.primary = {...d.zone_calls.primary, state:'CONFIRMED',
    plan:{side:'short', entry:105, stop:106.5, targets:[103.5,102.75,102]}};
  const lad = tpLadderModel(d, {volume:0.08, step:0.01, contractOz:100, riskUsd:10});
  assert.equal(lad.overRisk, true);
  assert.equal(lad.suggestedVolume, 0.06); // floor(10/(1.5*100)/0.01)*0.01
  const tiny = tpLadderModel(d, {volume:0.08, step:0.01, contractOz:100, riskUsd:1});
  assert.equal(tiny.suggestedVolume, 0);   // below one step: skip-the-setup case
});

test('tpLadderModel: allocation generalises and degenerates safely', () => {
  const d = zoneCallBase();
  d.zone_calls.primary = {...d.zone_calls.primary, side:'long', state:'CONFIRMED',
    plan:{side:'long', entry:100, stop:98.5, targets:[101.5,102.25,103]}};
  let lad = tpLadderModel(d, {volume:0.20, step:0.01, contractOz:100});
  let closes = lad.rows.filter(r => r.stage.startsWith('TP')).map(r => r.closeVolume);
  assert.deepEqual(closes, [0.07, 0.05, 0.05]);
  assert.equal(lad.rows.at(-1).stage, 'RUNNER');
  assert.equal(lad.rows.at(-1).closeVolume, 0.03);
  lad = tpLadderModel(d, {volume:0.02, step:0.01, contractOz:100});
  closes = lad.rows.filter(r => r.stage.startsWith('TP')).map(r => r.closeVolume);
  assert.deepEqual(closes, [0.01]); // TP1 part, then runner rides
  assert.equal(lad.rows.at(-1).closeVolume, 0.01);
  // Long BE sits ABOVE entry (stop below price).
  assert.ok(lad.rows.find(r => r.stage === 'TP1').newStop > 100);
});

test('tpLadderModel: no confirmed plan means no ladder', () => {
  const lad = tpLadderModel(zoneCallBase(), {volume:0.08});
  assert.equal(lad.ready, false);
  assert.deepEqual(lad.rows, []);
  assert.equal(tpLadderModel({}, {volume:0.08}).ready, false);
});

test('zone calls page wires the ladder controls and persistence', () => {
  const fs = require('node:fs');
  const html = fs.readFileSync('gold_bot/static/zone_calls.html', 'utf8');
  const js = fs.readFileSync('gold_bot/static/zone_calls.js', 'utf8');
  for (const id of ['zc-ladder','zc-ladder-volume','zc-ladder-step','zc-ladder-contract','zc-ladder-risk']) {
    assert.match(html, new RegExp(`id="${id}"`), id);
  }
  assert.match(html, /value="0\.08"/);            // 0.08 default volume
  assert.match(js, /tpLadderModel/);
  assert.match(js, /gold-zone-ladder/);          // remembered on this device
  assert.match(js, /BE \+ buffer|breakeven/i);
  assert.match(js, /netting/);
});

// ---- zone calls: closed calls, the armed-zone list, and a dead server ----

const zonePlan = () => ({side:'long', entry:100, entry_range:{lo:99.4, hi:100.6, basis:'inner 60%'},
  stop:98.5, stop_basis:'zone low + buffer', risk:1.5, targets:[101.5, 102.25, 103],
  target_sources:['level','level','level'], rr:[1, 1.5, 2], confirmed_close:100.4});

function zoneNowPayload() {
  const d = zoneCallBase();
  const primary = {id:'ob|long', side:'long', source:'order_block', kind:'Order block (M5)',
    lo:99, hi:101, state:'CONFIRMED', now:true, missed:false, spent:null, held:false,
    plan:zonePlan(), targets_touched:[], formed_at:'2026-12-22T08:00:00',
    confirmed_at:'2026-12-22T08:55:00', position:'inside_zone', distance_atr:0, confluence:[]};
  d.zone_calls = {ready:true, state:'CONFIRMED', headline:'🟢 BUY NOW 🟢', sub:'in range',
    call_text:'BUY NOW', missing:[], mid:100, atr:1.5, primary, candidates:[primary]};
  return d;
}

test('zoneCallModel: every zone in play is listed once, highest price first', () => {
  const d = zoneNowPayload();
  const row = (id, extra) => ({...d.zone_calls.primary, id, now:false, ...extra});
  d.zone_calls.candidates = [d.zone_calls.primary,
    row('a', {state:'WATCHING'}), row('b', {state:'IN_ZONE'}),
    row('c', {spent:'tp1'}), row('d', {spent:'missed', missed:true}), row('e', {held:true}),
    row('f', {state:'INVALIDATED'}), row('g', {state:'EXPIRED'}),
    row('h', {state:'GAP_RESET'}), row('i', {state:'REJECTED_PLAN'})];
  d.zone_calls.pair = [row('a', {state:'WATCHING'}), row('p', {state:'WATCHING', side:'short', lo:110, hi:112, position:'below_zone', distance_atr:null})];
  const m = zoneCallModel(d);
  assert.deepEqual(m.live.map(c => c.id), ['p','ob|long','a','b','c','d','e']);
  assert.deepEqual(m.live.map(c => c.stateLabel),
    ['WATCHING','BUY NOW','WATCHING','IN ZONE','TP1 TRADED','MISSED','STAND ASIDE']);
  assert.equal(m.live[0].distanceText, '$10.00 away');
  assert.equal(m.live[1].distanceText, 'price inside');
});

test('a call that is closed to new entries never says to enter', () => {
  for (const closed of [{spent:'tp1'}, {spent:'missed', missed:true}, {held:true}]) {
    const d = zoneNowPayload();
    Object.assign(d.zone_calls.primary, {now:false}, closed);
    const m = zoneCallModel(d);
    assert.equal(m.spent, closed.spent || null);
    assert.equal(m.held, !!closed.held);
    assert.doesNotMatch(tpLadderModel(d, {}).rows[0].label, /^Enter/);
  }
  assert.match(tpLadderModel(zoneNowPayload(), {}).rows[0].label, /^Enter/);
});

// Run the real /zones scripts against a stub DOM with hand-driven timers.
function zonePage(storage = {}) {
  const fs = require('node:fs'), vm = require('node:vm');
  const elements = {}, listeners = {}, timers = [];
  const element = () => ({textContent:'', innerHTML:'', className:'', value:'', disabled:false,
    clientWidth:0, clientHeight:0, on:{}, classList:{add() {}}, setAttribute() {}, getContext: () => ({}),
    addEventListener(type, fn) { this.on[type] = fn; }});
  const page = {payload: zoneNowPayload(), server: 'up', fetches: 0, audioContexts: 0, beeps: 0,
    intervals: {}, now: Date.parse('2026-12-22T09:00:00Z'), hidden: false};
  const scope = {
    console: {error() {}}, AbortController,
    Date: class extends Date { static now() { return page.now; } },
    document: {getElementById: id => (elements[id] ||= element()),
      get hidden() { return page.hidden; },
      addEventListener: (type, fn) => { listeners[type] = fn; }},
    localStorage: {getItem: k => storage[k] ?? null, setItem: (k, v) => { storage[k] = v; }},
    addEventListener() {},
    setInterval: (fn, ms) => { page.intervals[ms] = fn; },
    setTimeout: (fn, ms) => { const t = {fn, ms, cleared:false}; timers.push(t); return t; },
    clearTimeout: t => { if (t) t.cleared = true; },
    AudioContext: class { constructor() { page.audioContexts += 1; this.state = 'running'; } },
    fetch: (url, {signal}) => {
      page.fetches += 1;
      if (page.server === 'down') return Promise.reject(new Error('ECONNREFUSED'));
      if (page.server === 'hung') {
        return new Promise((_, reject) => signal.addEventListener('abort', () => reject(new Error('aborted'))));
      }
      return Promise.resolve({ok:true, json: () => Promise.resolve(page.payload)});
    },
  };
  scope.window = scope;
  vm.createContext(scope);
  for (const file of ['ui_helpers.js', 'zone_visuals.js', 'zone_chart.js', 'liquidity_beep.js', 'zone_calls.js']) {
    if (file === 'zone_calls.js') {
      const create = scope.GoldLiquidityBeep.createPlayer;
      scope.GoldLiquidityBeep = {...scope.GoldLiquidityBeep,
        createPlayer: () => ({...create(), playReady: () => { page.beeps += 1; }})};
    }
    vm.runInContext(fs.readFileSync(`gold_bot/static/${file}`, 'utf8'), scope);
  }
  const settle = () => new Promise(resolve => setImmediate(resolve));
  return Object.assign(page, {$: id => elements[id], listeners, timers, settle,
    async tick() { page.intervals[3000](); await settle(); },
    // `ms` pass with no answer arriving, then the once-a-second timer runs.
    wait(ms) { page.now += ms; page.intervals[1000](); }});
}

test('zone calls page withdraws the NOW banner when the server stops answering', async () => {
  const page = zonePage();
  await page.settle();
  assert.match(page.$('zc-banner').className, /now-buy/);

  page.server = 'down';
  await page.tick();
  assert.match(page.$('zc-banner').className, /\boff\b/);
  assert.match(page.$('zc-headline').textContent, /DASHBOARD UNAVAILABLE/);
  assert.equal(page.$('zc-status-text').textContent, 'DASHBOARD ERROR');
  assert.equal(page.$('zc-call-text').textContent, '—');
  assert.equal(page.$('zc-copy').disabled, true);
  assert.match(page.$('zc-click-note').textContent, /do not click/i);
  assert.doesNotMatch(page.$('zc-plan').innerHTML, /98\.50/);

  page.server = 'up';
  await page.tick();
  assert.match(page.$('zc-banner').className, /now-buy/);

  // A hung request is abandoned after 8 s and polling carries on.
  page.server = 'hung';
  await page.tick();
  const before = page.fetches;
  await page.tick();
  assert.equal(page.fetches, before);
  page.timers.find(t => t.ms === 8000 && !t.cleared).fn();
  await page.settle();
  assert.match(page.$('zc-headline').textContent, /DASHBOARD UNAVAILABLE/);
  await page.tick();
  assert.equal(page.fetches, before + 1);
});

test('zone calls page shows the beep setting and arms sound on the first tap', async () => {
  const page = zonePage({'gold-liquidity-beep-enabled': '1'});
  await page.settle();
  assert.equal(page.$('zc-beep-toggle').textContent, '🔔 Beep: On');
  assert.match(page.$('zc-beep-status').textContent, /^On /);
  assert.equal(page.audioContexts, 0);
  page.listeners.pointerdown();
  assert.equal(page.audioContexts, 1);
  page.$('zc-beep-toggle').on.click();
  assert.match(page.$('zc-beep-status').textContent, /^Off /);
});

test('zone calls page explains a closed call and lists no dead zones', async () => {
  const page = zonePage();
  Object.assign(page.payload.zone_calls.primary, {now:false, spent:'tp1'});
  page.payload.zone_calls.candidates.push(
    {...page.payload.zone_calls.primary, id:'dead', state:'EXPIRED'});
  await page.settle();
  assert.match(page.$('zc-banner').className, /missed/);
  assert.match(page.$('zc-click-note').innerHTML, /Do not click in MT5\..*TP1 has already traded/);
  assert.deepEqual(page.$('zc-candidates').innerHTML.match(/TP1 TRADED|EXPIRED/g), ['TP1 TRADED']);
});

// ---- a NOW the page has held too long ----

test('zoneFreshness: a call is old once the answer or the MT5 price is', () => {
  const at = age => ({live_status: {received_age_seconds: age}});
  assert.deepEqual(zoneFreshness(at(8), 1000),
    {age: 9, silent: 1, silentTooLong: false, old: false});
  assert.equal(zoneFreshness(at(33), 3000).old, false);   // normal 30 s bridge
  assert.equal(zoneFreshness(at(46), 0).old, true);       // MT5 stopped sending
  assert.equal(zoneFreshness(at(2), 11000).silentTooLong, true);
  assert.equal(zoneFreshness(at(2), 11000).old, true);    // page was asleep
  assert.equal(zoneFreshness({}, 0).age, null);
  assert.equal(zoneFreshness({}, 0).old, false);
});

test('withholdOldCall: takes back NOW and nothing else', () => {
  const data = zoneNowPayload();
  const old = withholdOldCall(data);
  const model = zoneCallModel(old);
  assert.equal(model.now, false);
  assert.equal(model.oldPrice, true);
  assert.match(model.headline, /WAIT · PRICE IS OLD/);
  assert.match(model.sub, /BUY call/);
  assert.equal(model.callText, '');
  assert.match(model.steps[2].label, /Confirmation/);
  assert.match(tpLadderModel(old, {}).rows[0].label, /no new entry/);
  assert.equal(data.zone_calls.primary.now, true);   // the server's answer is kept
  const quiet = zoneNowPayload();
  quiet.zone_calls.primary.now = false;
  quiet.zone_calls.candidates = [quiet.zone_calls.primary];
  assert.equal(withholdOldCall(quiet), quiet);
});

test('zone calls page withholds a NOW it has held too long and rechecks on return', async () => {
  const page = zonePage();
  page.payload.live_status.received_age_seconds = 4;
  await page.tick();
  assert.match(page.$('zc-banner').className, /now-buy/);
  assert.equal(page.$('zc-age').textContent, 'Price from MT5: 4 s ago');
  page.wait(2000);
  assert.equal(page.$('zc-age').textContent, 'Price from MT5: 6 s ago');

  // Phone locked for a minute: no polls ran.
  page.now += 60000;
  page.server = 'hung';
  page.listeners.visibilitychange();
  assert.match(page.$('zc-banner').className, /\boff\b/);
  assert.match(page.$('zc-headline').textContent, /PRICE IS OLD/);
  assert.match(page.$('zc-click-note').innerHTML, /Do not click/);
  assert.equal(page.$('zc-call-text').textContent, '—');
  assert.equal(page.$('zc-copy').disabled, true);
  assert.match(page.$('zc-age').textContent, /last updated \d+ s ago/);

  page.server = 'up';
  page.now += 3000;
  page.listeners.visibilitychange();   // replaces the request that hung
  await page.settle();
  assert.match(page.$('zc-banner').className, /now-buy/);
  assert.equal(page.beeps, 0);         // same call: ageing out and back is silent
});

test('zone calls page never shows NOW on a price MT5 sent long ago', async () => {
  const page = zonePage();
  page.payload.live_status.received_age_seconds = 70;
  await page.tick();
  assert.match(page.$('zc-headline').textContent, /PRICE IS OLD/);
  assert.equal(page.$('zc-age').textContent, 'Price from MT5: 70 s ago · too old to act on');
  assert.match(page.$('zc-candidates').innerHTML, /Zones are hidden/);
});

test('zone calls page ignores a hidden-tab event and still beeps on a new NOW', async () => {
  const page = zonePage();
  await page.settle();
  const now = page.payload;
  page.payload = zoneNowPayload();
  page.payload.zone_calls.primary.now = false;
  await page.tick();
  page.hidden = true;
  const before = page.fetches;
  page.listeners.visibilitychange();
  assert.equal(page.fetches, before);
  page.payload = now;
  await page.tick();
  assert.equal(page.beeps, 1);
});

test('signals off is carried into the view model, with no plan', () => {
  const data = zoneCallBase();
  assert.equal(zoneCallModel(data).signalsOff, false);
  data.zone_calls.signals = false;
  data.zone_calls.primary = {...data.zone_calls.primary, now: false, plan: null};
  const model = zoneCallModel(data);
  assert.equal(model.signalsOff, true);
  assert.equal(model.now, false);
  assert.equal(model.plan, null);
});
