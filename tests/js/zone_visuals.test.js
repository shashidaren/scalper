const { test } = require('node:test');
const assert = require('node:assert/strict');
const {summary, chartZones, structureMarks, pipeline} = require('../../gold_bot/static/zone_visuals.js');

function base() {
  return {live_status: {configured:true, active:true, connected:true, quote_fresh:true, market_data_stale:false,
      bid:100, ask:100.2, last_bar_utc:'2026-12-09T09:00:00'},
    timing:{status:'BUY ENTRY WINDOW', side:'BUY', reason:'Consensus passes'},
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
test('consensus, session, feed, no-fly and risk gates all fail closed', () => {
  let d=base();d.timing.status='WAIT — EXTENDED'; d.timing.reason='wait for pullback';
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
  const d=base();d.timing={status:'SELL ENTRY WINDOW',side:'SELL'};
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

test('pipeline maps a ready aligned setup into four SMC stages', () => {
  const d = pipelineBase();
  d.zone_guide.risk_verified = false; // live bridge has no broker-verified sizing
  const p = pipeline(d);
  assert.equal(p.stages.length, 4);
  assert.deepEqual(p.stages.map(s => s.id), ['structure', 'zone', 'confirm', 'risk']);
  assert.equal(p.stages[0].state, 'ok');
  assert.match(p.stages[0].headline, /BOS up/);
  assert.equal(p.stages[1].state, 'ok');
  assert.match(p.stages[1].headline, /buy zone/i);
  assert.equal(p.stages[2].state, 'ok');
  assert.match(p.stages[2].headline, /BUY entry window/);
  assert.equal(p.stages[3].state, 'warn');
  assert.match(p.stages[3].headline, /risk unverified/i);
  assert.equal(p.readyCount, 3);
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

// ------------------------------------------------------ change of character

test('pipeline structure stage names the character transition', () => {
  const d = pipelineBase();
  d.structure.character = {current:'bullish', trend:'bullish', changes:1,
    fresh:true, stale:false, confirmed:true, quality:'confirmed',
    last_change:{from:'bearish', to:'bullish', direction:'up', kind:'choch',
      level:100.5, displacement:true, bars_ago:0}};
  const p = pipeline(d);
  assert.match(p.stages[0].detail, /character bearish → bullish/);
  assert.match(p.stages[0].detail, /fresh/);
});

test('pipeline structure stage reports the character when no change has happened', () => {
  const d = pipelineBase();
  d.structure.character = {current:'bearish', trend:'bearish', changes:0,
    fresh:false, stale:false, confirmed:false, quality:null, last_change:null};
  const p = pipeline(d);
  assert.match(p.stages[0].detail, /character bearish/);
  assert.doesNotMatch(p.stages[0].detail, /→/);
});

test('pipeline structure stage marks a stale character change as such', () => {
  const d = pipelineBase();
  d.structure.character = {current:'bullish', trend:'bullish', changes:1,
    fresh:false, stale:true, confirmed:false, quality:'weak',
    last_change:{from:'bearish', to:'bullish', direction:'up', kind:'choch',
      level:100.5, displacement:false, bars_ago:40}};
  const p = pipeline(d);
  assert.match(p.stages[0].detail, /stale/);
});

test('change-of-character card shows the before/after character honestly', () => {
  const fs = require('node:fs'); const vm = require('node:vm');
  const script = fs.readFileSync('gold_bot/static/consensus.js', 'utf8');
  const start = script.indexOf('  const CHAR_LABEL');
  const end = script.indexOf('  function renderZones(data)');
  assert.ok(start > 0 && end > start, 'renderCharacter must be present');
  const code = script.slice(start, end);
  const elements = {};
  const $ = id => {
    if (!elements[id]) {
      const el = {innerHTML:'', textContent:'', style:{}};
      el.querySelector = () => (el._b ||= {textContent:''});
      elements[id] = el;
    }
    return elements[id];
  };
  const scope = {window:{devicePixelRatio:1}, $, price:v=>Number(v).toFixed(2), priceDigits:()=>2,
    esc:v=>String(v ?? '—'), timeText:v=>v?String(v).replace('T',' ').slice(0,19):'—',
    metric:(l,v,n='')=>`<div><label>${l}</label><strong>${v}</strong><small>${n}</small></div>`};
  vm.createContext(scope); vm.runInContext(code, scope);

  scope.renderCharacter({structure:{ready:true, character:{
    current:'bullish', trend:'bullish', changes:1, fresh:true, stale:false,
    confirmed:true, quality:'confirmed',
    last_change:{from:'bearish', to:'bullish', direction:'up', kind:'choch',
      level:100.5, displacement:true, bars_ago:0, time:'2026-12-09T09:00:00'},
    history:[{from:'bearish', to:'bullish', direction:'up', kind:'choch',
      level:100.5, displacement:true, time:'2026-12-09T09:00:00'}]}}});
  assert.match($('character-before').querySelector('b').textContent, /Bearish/);
  assert.match($('character-after').querySelector('b').textContent, /Bullish/);
  assert.match($('character-state').innerHTML, /FRESH/);
  assert.match($('character-note').textContent, /Bearish → Bullish/);
  assert.match($('character-note').textContent, /displacement/);
  assert.match($('character-history').innerHTML, /Bearish → Bullish/);
  // the hint must not read as a trade instruction
  assert.match($('character-hint').textContent, /not a reversal signal/);

  // no change yet: it must say so instead of inventing one
  scope.renderCharacter({structure:{ready:true, character:{
    current:'ranging', trend:'ranging', changes:0, fresh:false, stale:false,
    confirmed:false, quality:null, last_change:null, history:[]}}});
  assert.match($('character-note').textContent, /No character change has been confirmed/);
  assert.match($('character-history').innerHTML, /No character change recorded/);

  // not ready: it must stand aside
  scope.renderCharacter({structure:{ready:false, reason:'Need 13 closed bars'}});
  assert.match($('character-note').textContent, /Need 13 closed bars/);
});
