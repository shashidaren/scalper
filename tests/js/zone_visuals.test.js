const { test } = require('node:test');
const assert = require('node:assert/strict');
const {summary, chartZones, structureMarks} = require('../../gold_bot/static/zone_visuals.js');

function base() {
  return {live_status: {active:true, connected:true, quote_fresh:true, market_data_stale:false,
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
