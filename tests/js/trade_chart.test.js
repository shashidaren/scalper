const { test } = require('node:test');
const assert = require('node:assert/strict');
const TC = require('../../gold_bot/static/trade_chart_helpers.js');

function base() {
  return {
    live_status: {configured:true, active:true, connected:true, quote_fresh:true, market_data_stale:false,
      bid:100, ask:100.2, spread:0.2, last_bar_utc:'2026-12-15T09:00:00', point_size:0.01},
    indication: 'BUY',
    ready: true,
    atr: 0.8,
    price: 100,
    levels: {side:'long', entry:100.2, stop:99.4, risk:0.8, targets:[101.0, 101.6, 102.2],
      status:'consensus', sl_source:'structure swing low', tp_sources:['structure','structure','2.0R']},
    chart: [
      {time:'2026-12-15T08:55:00', open:99.5, high:100.1, low:99.3, close:100},
      {time:'2026-12-15T09:00:00', open:100, high:101.1, low:99.9, close:101.0},
    ],
    structure: {ready:true, trend:'bullish', vote:'BUY', state:'BOS up at 100.50', choppy:false,
      swing_high:{price:100.9, time:'2026-12-15T08:55:00', confirmed:true},
      swing_low:{price:99.3, time:'2026-12-15T08:50:00', confirmed:true},
      events:[{kind:'bos', direction:'up', level:100.5, time:'2026-12-15T08:55:00', displacement:true}],
      fvgs:[{side:'bullish', lo:99.7, hi:99.9, time:'2026-12-15T08:50:00'}],
      order_blocks:[{side:'bullish', low:99.4, high:99.9, status:'active', break_kind:'bos',
        formed_at:'2026-12-15T08:55:00', time:'2026-12-15T08:45:00'}]},
    zone_guide: {ok:true, risk_verified:false, time:'2026-12-15T09:00:00', mode:'trend-long',
      regime:{name:'bullish'}, nofly:[],
      zones:[{side:'long', kind:'prev VAL', lo:99.0, hi:99.6, status:'armed', tradeable:true,
        ready:false, guidance_state:'approach'}]},
  };
}

function mockCtx() {
  const calls = [];
  const rec = name => function (...args) { calls.push({name, args, fillStyle: this.fillStyle, font: this.font}); };
  const ctx = {
    calls, fillStyle:'', strokeStyle:'', lineWidth:1, font:'', textBaseline:'', textAlign:'', globalAlpha:1,
    clearRect: rec('clearRect'), fillRect: rec('fillRect'), strokeRect: rec('strokeRect'),
    stroke: rec('stroke'), fill: rec('fill'), beginPath: rec('beginPath'), moveTo: rec('moveTo'),
    lineTo: rec('lineTo'), rect: rec('rect'), clip: rec('clip'), save: rec('save'), restore: rec('restore'),
    setLineDash: rec('setLineDash'), arc: rec('arc'), setTransform: rec('setTransform'),
    fillText(text, x, y) { calls.push({name:'fillText', text:String(text), x, y, fillStyle:this.fillStyle}); },
    measureText(text) { return {width: String(text).length * 6}; },
  };
  return ctx;
}

test('overlays are withheld when the live feed is stale, disconnected or unconfigured', () => {
  for (const patch of [
    {connected:false}, {active:false}, {quote_fresh:false}, {market_data_stale:true},
  ]) {
    const d = base(); Object.assign(d.live_status, patch);
    const m = TC.overlayModel(d);
    assert.equal(m.fresh, false);
    assert.equal(m.plan, null);
    assert.equal(TC.planModel(d), null);
    assert.deepEqual(TC.chartZones(d), []);
    assert.deepEqual(m.zones, []);
    assert.deepEqual(m.events, []);
    assert.deepEqual(m.orderBlocks, []);
    assert.deepEqual(m.fvgs, []);
    assert.equal(m.quote, null);
    assert.match(m.withheldReason, /stale|disconnected/i);
  }
  const d = base(); delete d.live_status.market_data_stale;
  assert.equal(TC.freshFeed(d), false);
});

test('plan model recalculates R and hypothetical target/SL state from live mid and closed bar', () => {
  const d = base();
  const m = TC.planModel(d);
  assert.equal(m.side, 'long');
  assert.ok(Math.abs(m.risk - 0.8) < 1e-9);
  assert.equal(m.status, 'majority');
  assert.equal(m.mid, 100.1);
  // TP1 101.0 was reached by the last closed bar's high 101.1, not by mid 100.1.
  assert.equal(m.tp[0].hitClosedBar, true);
  assert.equal(m.tp[0].hitQuote, false);
  assert.equal(m.tp[1].hitClosedBar, false);
  assert.ok(m.tp[1].distance > 0);
  assert.equal(m.sl.touchedClosedBar, false);
  assert.equal(m.sl.hitQuote, false);
  assert.ok(Math.abs(m.rNow - ((100.1 - 100.2) / 0.8)) < 1e-9);

  // Quote crossing a target flips it without needing a new closed bar.
  d.live_status.bid = 102.3; d.live_status.ask = 102.5;
  const hot = TC.planModel(d);
  assert.equal(hot.tp[0].hitQuote, true);
  assert.equal(hot.tp[2].hitQuote, true);
  assert.ok(hot.tp[2].distance < 0);

  // A short plan flips the direction of the distance tests.
  const sd = base();
  sd.levels = {side:'short', entry:100.0, stop:100.8, risk:0.8, targets:[99.2, 98.6, 98.0],
    status:'indicative only — no majority', tp_sources:['1.0R','1.5R','2.0R']};
  sd.live_status.bid = 98.5; sd.live_status.ask = 98.7;
  const sm = TC.planModel(sd);
  assert.equal(sm.status, 'lean');
  assert.equal(sm.tp[0].hitQuote, true);
  assert.equal(sm.tp[1].hitQuote, true);
  assert.equal(sm.tp[2].hitQuote, false);
  assert.equal(sm.sl.hitQuote, false);

  // Missing plan / degenerate risk returns null rather than dividing by zero.
  const none = base(); none.levels = null; assert.equal(TC.planModel(none), null);
  const flat = base(); flat.levels.stop = flat.levels.entry; assert.equal(TC.planModel(flat), null);
});

test('overlay model carries zones, structure boxes and the last confirmed swings', () => {
  const m = TC.overlayModel(base());
  assert.equal(m.fresh, true);
  assert.equal(m.zones.length, 1);
  assert.equal(m.zones[0].kind, 'prev VAL');
  assert.equal(m.orderBlocks.length, 1);
  assert.equal(m.orderBlocks[0].side, 'bullish');
  assert.equal(m.fvgs.length, 1);
  assert.equal(m.events.length, 1);
  assert.equal(m.swings.high.price, 100.9);
  assert.equal(m.structureReady, true);

  const d = base(); d.structure = {ready:false, reason:'warming up'};
  const m2 = TC.overlayModel(d);
  assert.equal(m2.structureReady, false);
  assert.deepEqual(m2.events, []);
  assert.deepEqual(m2.fvgs, []);
  assert.deepEqual(m2.orderBlocks, []);
  assert.equal(m2.plan.side, 'long'); // plan survives a missing structure read

  const d2 = base(); d2.structure.events.push({kind:'weird', direction:'up', level:1, time:'x'});
  assert.equal(TC.overlayModel(d2).events.length, 1); // unknown kinds are dropped
});

test('alert markers only land on visible chart bars and are capped', () => {
  const bars = base().chart;
  const feed = [
    {event:'TRIGGER', time:'2026-12-15T09:00:00', price:100.2, side:'long', kind:'prev VAL'},
    {event:'STALK', time:'2026-12-15T08:55:00', price:99.9, side:'long'},
    {event:'MODE', time:'2026-12-15T09:00:00', price:100},           // not a chart marker
    {event:'TARGET', time:'2026-12-14T00:00:00', price:101},          // off-chart
    {event:'TARGET', time:'2026-12-15T09:00:00', price:null},         // no price
  ];
  const marks = TC.alertMarkers(feed, bars);
  assert.equal(marks.length, 2);
  assert.equal(marks[0].event, 'STALK');
  assert.equal(marks[0].index, 0);
  assert.equal(marks[1].event, 'TRIGGER');
  assert.equal(marks[1].index, 1);

  const many = [];
  for (let i = 0; i < 30; i++) many.push({event:'STALK', time:'2026-12-15T09:00:00', price:100});
  assert.equal(TC.alertMarkers(many, bars).length, 10);
  assert.deepEqual(TC.alertMarkers(null, bars), []);
  assert.deepEqual(TC.alertMarkers(feed, []), []);
});

test('bar-close countdown is anchored to the last closed bar time', () => {
  // A bar stamped 14:55 is closed at 15:00; the next close is 15:05.
  const last = '2026-12-15T14:55:00';
  const c = TC.countdown(last, Date.UTC(2026, 11, 15, 15, 4, 30), 5);
  assert.equal(c.ok, true);
  assert.equal(c.nextCloseUtc, '2026-12-15T15:05:00Z');
  assert.equal(c.remainingSeconds, 30);
  assert.equal(c.overdue, false);
  assert.equal(TC.formatCountdown(c), 'Next close in 0:30');

  const overdue = TC.countdown(last, Date.UTC(2026, 11, 15, 15, 5, 20), 5);
  assert.equal(overdue.overdue, true);
  assert.equal(TC.formatCountdown(overdue), 'Closed · waiting for bridge (20s)');
  const late = TC.countdown(last, Date.UTC(2026, 11, 15, 15, 8, 4), 5);
  assert.equal(TC.formatCountdown(late), 'Overdue by 3m 04s');

  const ancient = TC.countdown(last, Date.UTC(2026, 11, 15, 16, 0, 0), 5);
  assert.equal(ancient.overdue, true);
  assert.equal(TC.formatCountdown(ancient), 'Waiting for a fresh closed bar');
  assert.equal(TC.countdown(null, Date.now(), 5).ok, false);
  assert.equal(TC.countdown(last, Date.now(), 0).ok, false);
  assert.equal(TC.formatCountdown(null), '—');
});

test('right-axis tags stay inside the plot and never overlap', () => {
  const out = TC.layoutTags([
    {text:'ENTRY', y:100}, {text:'SL', y:101}, {text:'TP1', y:102}, {text:'MID', y:100.5},
  ], 20, 200, 15);
  assert.equal(out.length, 4);
  assert.deepEqual(out.map(t => t.text), ['ENTRY', 'SL', 'TP1', 'MID']); // order preserved
  assert.ok(out.every(t => t.y >= 20 && t.y <= 200));
  const ys = out.map(t => t.y).sort((a, b) => a - b);
  for (let i = 1; i < ys.length; i++) assert.ok(ys[i] - ys[i - 1] >= 15 - 1e-9);
  // Crowded at the edges clamps into the range instead of spilling out.
  const edge = TC.layoutTags([{text:'A', y:-50}, {text:'B', y:999}], 10, 110, 15);
  assert.ok(edge[0].y >= 10 && edge[1].y <= 110);
  assert.deepEqual(TC.layoutTags([], 0, 100, 15), []);
});

test('drawChart withholds every overlay on stale data and still draws candles', () => {
  const d = base(); d.live_status.quote_fresh = false;
  const ctx = mockCtx();
  const res = TC.drawChart(ctx, {width:800, height:560, bars:d.chart, model:TC.overlayModel(d),
    alertMarks:[{index:1, price:100.5, event:'TRIGGER'}], priceDigits:2});
  assert.ok(res && res.step > 0);
  const texts = ctx.calls.filter(c => c.name === 'fillText').map(c => c.text);
  assert.ok(!texts.some(t => /ENTRY|TP1|SL |MID|BUY ZONE|BOS|OB|FVG|TRIGGER/.test(t)),
    'no overlay text when the feed is stale: ' + texts.join(' | '));
  // Candles are still drawn (one fillRect body per bar plus wicks).
  assert.ok(ctx.calls.filter(c => c.name === 'fillRect').length >= d.chart.length);
});

test('drawChart draws the plan, zones, structure, target-hit badge and quote labels when fresh', () => {
  const d = base();
  const ctx = mockCtx();
  const res = TC.drawChart(ctx, {width:900, height:560, bars:d.chart, model:TC.overlayModel(d),
    alertMarks:TC.alertMarkers([{event:'TRIGGER', time:'2026-12-15T09:00:00', price:100.2}], d.chart),
    priceDigits:2});
  assert.ok(res.forward > 0 && res.candleAreaW > 0);
  const texts = ctx.calls.filter(c => c.name === 'fillText').map(c => c.text).join(' | ');
  assert.match(texts, /ENTRY 100\.20/);
  assert.match(texts, /SL 99\.40/);
  assert.match(texts, /TP1 101\.00/);
  assert.match(texts, /TP2 101\.60/);
  assert.match(texts, /MID 100\.10/);
  assert.match(texts, /BUY ZONE · prev VAL/);
  assert.match(texts, /BOS ▲/);
  assert.match(texts, /Swing high 100\.90/);
  assert.match(texts, /Bullish OB/);
  assert.match(texts, /FVG ▲/);
  assert.match(texts, /TP1 HIT · last closed bar/);
  assert.match(texts, /TRIGGER/);
  // The right-hand tags are clamped inside the plot: none may sit past the bottom.
  assert.ok(Number.isFinite(res.hi) && Number.isFinite(res.lo) && res.hi > res.lo);
});

test('drawChart omits structure layers on M1 and shows an honest empty state', () => {
  const d = base();
  const ctx = mockCtx();
  TC.drawChart(ctx, {width:800, height:420, bars:d.chart, model:TC.overlayModel(d),
    timeframe:'M1', show:{plan:true, zones:true, structure:true, alerts:true}, priceDigits:2});
  const texts = ctx.calls.filter(c => c.name === 'fillText').map(c => c.text).join(' | ');
  assert.ok(!/BOS|FVG|OB\b|Swing/.test(texts), 'structure hidden on M1: ' + texts);
  assert.match(texts, /ENTRY 100\.20/);

  const empty = mockCtx();
  assert.equal(TC.drawChart(empty, {width:800, height:420, bars:[], model:{fresh:false},
    emptyText:'Waiting for live MT5 closed bars…', priceDigits:2}), null);
  assert.ok(empty.calls.some(c => c.name === 'fillText' && /Waiting for live MT5/.test(c.text)));
});

test('layer toggles actually suppress their overlay group', () => {
  const d = base();
  d.chart_flow = Array.from({length: 2}, (_, i) => ({
    time: d.chart[i].time, volume: 120 + i * 30, spread: 0.15 + i * 0.05,
  }));
  d.structure.sweeps = [{kind:'sweep_high', direction:'down', price:100.9, extreme:101.1,
    time:'2026-12-15T09:00:00', detail:'raided high'}];
  const model = TC.overlayModel(d);
  const ctx = mockCtx();
  TC.drawChart(ctx, {width:800, height:420, bars:d.chart, model,
    show:{plan:false, zones:false, structure:false, ob:false, liquidity:false, alerts:false, quote:false},
    alertMarks:[{index:1, price:100.5, event:'TRIGGER'}], priceDigits:2});
  const texts = ctx.calls.filter(c => c.name === 'fillText').map(c => c.text).join(' | ');
  assert.ok(!/ENTRY|SL 99|TP1|MID |BUY ZONE|BOS|FVG|Bullish OB|TRIGGER|Swing|SWEEP|Tick vol/.test(texts),
    'all layers off should leave only candles/axes: ' + texts);
});

test('order-block layer toggles independently of the structure layer', () => {
  const d = base();
  const model = TC.overlayModel(d);
  // OB on, structure off: the OB overlay still draws (its own layer).
  const obOn = mockCtx();
  TC.drawChart(obOn, {width:800, height:420, bars:d.chart, model,
    show:{plan:false, zones:false, structure:false, ob:true, liquidity:false, alerts:false, quote:false},
    priceDigits:2});
  assert.match(obOn.calls.filter(c => c.name === 'fillText').map(c => c.text).join(' | '), /Bullish OB/);
  // OB off, structure on: no OB overlay text, but BOS still there.
  const obOff = mockCtx();
  TC.drawChart(obOff, {width:800, height:420, bars:d.chart, model,
    show:{plan:false, zones:false, structure:true, ob:false, liquidity:false, alerts:false, quote:false},
    priceDigits:2});
  const offTexts = obOff.calls.filter(c => c.name === 'fillText').map(c => c.text).join(' | ');
  assert.ok(!/Bullish OB/.test(offTexts), 'OB hidden when its own layer is off: ' + offTexts);
  assert.match(offTexts, /BOS/);
});

test('zone flash helpers fire once per guidance transition and decay over time', () => {
  const key = (lo, hi) => TC.zoneKey({side: 'long', kind: 'prev VAL', lo, hi});
  const zone = {side: 'long', kind: 'prev VAL', lo: 99.0, hi: 99.6, guidance: 'approach'};

  // No flash while a zone sits in the same state.
  let f = TC.zoneFlashUpdate([zone], 1000);
  assert.equal(f.get(key(99.0, 99.6)), undefined);

  // approach -> trigger fires a TAPPED flash exactly once.
  zone.guidance = 'trigger';
  f = TC.zoneFlashUpdate([zone], 2000);
  assert.equal(f.get(key(99.0, 99.6))?.state, 'tapped');
  assert.equal(f.get(key(99.0, 99.6))?.at, 2000);

  // Same state on the next update: no new flash, same timestamp.
  f = TC.zoneFlashUpdate([zone], 2500);
  assert.equal(f.get(key(99.0, 99.6))?.state, 'tapped');
  assert.equal(f.get(key(99.0, 99.6))?.at, 2000);

  // trigger -> confirmed fires a CONFIRMED flash with a fresh timestamp.
  zone.ready = true;
  zone.guidance = 'confirmed';
  f = TC.zoneFlashUpdate([zone], 3000);
  assert.equal(f.get(key(99.0, 99.6))?.state, 'confirmed');
  assert.equal(f.get(key(99.0, 99.6))?.at, 3000);

  // Intensity: full at the start, decaying, then zero after the window.
  assert.equal(TC.zoneFlashIntensity(f.get(key(99.0, 99.6)), 3000) > 0, true);
  assert.equal(TC.zoneFlashIntensity(f.get(key(99.0, 99.6)), 3000 + TC.zoneFlashMs), 0);
  // Fresh and stale flashes are independent across zone keys.
  const other = {side: 'short', kind: 'prev VAL', lo: 101.0, hi: 101.6, guidance: 'trigger'};
  assert.equal(TC.zoneFlashUpdate([other], 4000).get(TC.zoneKey(other))?.state, 'tapped');
});

function flowBars(count, baseTimeMs, stepMinutes, volumeFn, spreadFn) {
  const out = [];
  for (let i = 0; i < count; i++) {
    const t = new Date(baseTimeMs + i * stepMinutes * 60000).toISOString().slice(0, 19);
    out.push({time: t, volume: volumeFn(i), spread: spreadFn(i)});
  }
  return out;
}

test('liquidityModel withholds everything on stale or disconnected feeds', () => {
  const d = base();
  d.chart_flow = flowBars(12, Date.UTC(2026, 11, 15, 8, 5), 5, () => 100, () => 0.15);
  d.live_status.quote_fresh = false;
  const lm = TC.liquidityModel(d, 'M5');
  assert.equal(lm.fresh, false);
  assert.equal(lm.level, 'withheld');
  assert.deepEqual(lm.flags, []);
  assert.deepEqual(lm.sweeps, []);
  assert.equal(lm.metrics.spreadMedian, null);
  assert.deepEqual(lm.series, []);
});

test('liquidityModel flags spread gate, spread spike vs median, RVOL, sweeps and swing proximity', () => {
  const d = base();
  // Quiet baseline time (12:00 UTC / 07:00 ET Tuesday — outside transition windows).
  d.live_status.quote_time_utc = '2026-12-15T12:00:00';
  d.chart_flow = flowBars(12, Date.UTC(2026, 11, 15, 8, 5), 5, () => 100, () => 0.15);
  d.atr = 1.0;
  d.live_status.bid = 100.85;
  d.live_status.ask = 101.20; // spread 0.35 -> 0.35x ATR (>0.25) and 2.33x median (0.15)
  d.timing = {status: 'WAIT — SPREAD', reason: 'Spread too wide.'};
  d.facts = {relative_volume: 2.3};
  d.structure.sweeps = [{kind:'sweep_high', direction:'down', price:100.9, extreme:101.2,
    time:'2026-12-15T09:00:00', detail:'took swing high'}];
  const lm = TC.liquidityModel(d, 'M5');
  assert.equal(lm.fresh, true);
  assert.equal(lm.level, 'high');
  const ids = lm.flags.map(f => f.id);
  assert.ok(ids.includes('spread_gate'));
  assert.ok(ids.includes('spread_spike'));
  assert.ok(ids.includes('rvol_high'));
  assert.ok(ids.includes('recent_sweep'));
  assert.ok(ids.includes('swing_near')); // mid 101.025 is 0.125 ATR from swing high 100.9
  assert.equal(lm.metrics.spreadGateBlocked, true);
  assert.ok(Math.abs(lm.metrics.spreadMedian - 0.15) < 1e-9);
  assert.equal(lm.metrics.spreadSampleCount, 12);

  // Insufficient positive-spread bars (<10) leaves baseline null cleanly.
  const thin = base();
  thin.live_status.quote_time_utc = '2026-12-15T12:00:00';
  thin.live_status.bid = 100.0;
  thin.live_status.ask = 100.1;
  thin.atr = 2.0;
  thin.facts = {relative_volume: 1.0};
  thin.chart_flow = flowBars(6, Date.UTC(2026, 11, 15, 8, 35), 5, () => 100, () => 0.15);
  const tlm = TC.liquidityModel(thin, 'M5');
  assert.equal(tlm.level, 'ok');
  assert.equal(tlm.metrics.spreadMedian, null);
  assert.equal(tlm.metrics.spreadRatio, null);
  assert.equal(tlm.metrics.spreadSampleCount, 6);

  // Invalid zero spread triggers the spread gate flag with clear copy.
  const zero = base();
  zero.live_status.quote_time_utc = '2026-12-15T12:00:00';
  zero.live_status.bid = 100.0;
  zero.live_status.ask = 100.0;
  const zlm = TC.liquidityModel(zero, 'M5');
  assert.equal(zlm.metrics.spreadGateBlocked, true);
  assert.match(zlm.flags.find(f => f.id === 'spread_gate').detail, /zero or negative/i);

  // Watch band: spread 0.20x ATR (0.18-0.25) and 1.6x median, rvol 1.7x.
  const watch = base();
  watch.live_status.quote_time_utc = '2026-12-15T12:00:00';
  watch.live_status.bid = 100.0;
  watch.live_status.ask = 100.20;
  watch.atr = 1.0;
  watch.facts = {relative_volume: 1.7};
  watch.chart_flow = flowBars(12, Date.UTC(2026, 11, 15, 8, 5), 5, () => 100, () => 0.125);
  const wlm = TC.liquidityModel(watch, 'M5');
  assert.equal(wlm.level, 'watch');
  assert.ok(wlm.flags.some(f => f.id === 'spread_near_limit'));
  assert.ok(wlm.flags.some(f => f.id === 'spread_widening'));
  assert.ok(wlm.flags.some(f => f.id === 'rvol_watch'));
});

test('sessionLiquidityWindow flags transition windows in ET/UTC accurately', () => {
  // Quiet Tuesday 12:00 UTC (07:00 ET in Dec EST).
  assert.deepEqual(TC.sessionLiquidityWindow(Date.UTC(2026, 11, 15, 12, 0)), []);
  // Tuesday 08:30 ET in EST = 13:30 UTC.
  assert.ok(TC.sessionLiquidityWindow(Date.UTC(2026, 11, 15, 13, 30)).some(w => w.id === 'us_macro_clock'));
  // Tuesday 09:30 ET in EST = 14:30 UTC.
  assert.ok(TC.sessionLiquidityWindow(Date.UTC(2026, 11, 15, 14, 30)).some(w => w.id === 'rth_open'));
  // Tuesday 17:05 ET in EST = 22:05 UTC (COMEX halt/rollover).
  assert.ok(TC.sessionLiquidityWindow(Date.UTC(2026, 11, 15, 22, 5)).some(w => w.id === 'rollover'));
  // Summer EDT (July): 09:30 ET = 13:30 UTC.
  assert.ok(TC.sessionLiquidityWindow(Date.UTC(2026, 6, 14, 13, 30)).some(w => w.id === 'rth_open'));
  // Friday 20:30 UTC (weekend gap window).
  assert.ok(TC.sessionLiquidityWindow(Date.UTC(2026, 11, 18, 20, 30)).some(w => w.id === 'weekend_close'));
  // Invalid input returns empty.
  assert.deepEqual(TC.sessionLiquidityWindow(NaN), []);
});

test('quickTestModel lists ingredients and only reports context when all align', () => {
  const d = base();
  d.live_status.quote_time_utc = '2026-12-15T09:11:00';
  d.live_status.bid = 100.0; d.live_status.ask = 100.10; // spread 0.10 on ATR 1.0 via below
  d.atr = 1.0;
  d.indication = 'BUY'; d.buy_votes = 5; d.sell_votes = 1;
  d.timing = {status: 'WAIT — RISK NOT VERIFIED', technical_checks_passed: true};
  d.structure.sweeps = [{kind:'sweep_low', direction:'up', price:99.0, extreme:98.8,
    time:'2026-12-15T09:00:00', detail:'took the 99.00 low'}];
  d.chart_flow = flowBars(12, Date.UTC(2026, 11, 15, 8, 5), 5, () => 100, () => 0.15);
  // Sweep bar opened 09:00, closed 09:05; "now" 09:11 -> 6 minutes since close.
  const now = Date.UTC(2026, 11, 15, 9, 11);
  const qt = TC.quickTestModel(d, TC.liquidityModel(d, 'M5'), now);
  assert.equal(qt.fresh, true);
  assert.equal(qt.state, 'context-present');
  assert.equal(qt.latestSweep.sideContext, 'buy-side');
  assert.equal(qt.potentialShort, 'Potential BUY-side');
  assert.match(qt.potentialLabel, /Potential buy-side reaction/);
  assert.equal(qt.latestSweep.sideVote, 'BUY');
  assert.equal(qt.latestSweep.ageMin, 6);
  assert.ok(qt.checks.every(c => c.ok), JSON.stringify(qt.checks));
  assert.match(qt.countdownText, /Next close|Overdue|Closed/);

  // HIGH liquidity risk blocks the test window even with sweep+consensus+timing.
  const hot = JSON.parse(JSON.stringify(d));
  hot.live_status.bid = 100.0; hot.live_status.ask = 100.35; // 0.35x ATR -> spread gate
  hot.timing = {status: 'WAIT — SPREAD'};
  const hqt = TC.quickTestModel(hot, TC.liquidityModel(hot, 'M5'), now);
  assert.equal(hqt.state, 'blocked-high');
  assert.equal(hqt.checks.find(c => c.id === 'level_not_high').ok, false);

  // No recent sweep -> waiting, with the missing ingredient named.
  const calm = base();
  calm.atr = 1.0;
  calm.live_status.bid = 100.0; calm.live_status.ask = 100.10;
  calm.live_status.quote_time_utc = '2026-12-15T12:00:00';
  calm.indication = 'HOLD'; calm.buy_votes = 3; calm.sell_votes = 3;
  calm.timing = {status: 'WAIT FOR ALIGNMENT'};
  calm.chart_flow = flowBars(12, Date.UTC(2026, 11, 15, 8, 5), 5, () => 100, () => 0.15);
  const cqt = TC.quickTestModel(calm, TC.liquidityModel(calm, 'M5'), Date.UTC(2026, 11, 15, 12, 0));
  assert.equal(cqt.state, 'waiting');
  assert.match(cqt.headline, /missing:/);
  assert.equal(cqt.checks.find(c => c.id === 'sweep_recent').ok, false);
  assert.equal(cqt.potentialShort, 'No buy/sell potential');

  // Stale feed withholds everything.
  const stale = base();
  stale.live_status.quote_fresh = false;
  assert.equal(TC.quickTestModel(stale, null, now).state, 'withheld');
});

test('quickTestModel mirrors sell-side context for a high sweep', () => {
  const d = base();
  d.live_status.quote_time_utc = '2026-12-15T09:08:00';
  d.live_status.bid = 100.0; d.live_status.ask = 100.10;
  d.atr = 1.0;
  d.indication = 'SELL'; d.buy_votes = 1; d.sell_votes = 6;
  d.timing = {status: 'WAIT — RISK NOT VERIFIED', technical_checks_passed: true};
  d.structure.sweeps = [{kind:'sweep_high', direction:'down', price:101.0, extreme:101.3,
    time:'2026-12-15T09:00:00', detail:'took the 101.00 high'}];
  d.chart_flow = flowBars(12, Date.UTC(2026, 11, 15, 8, 5), 5, () => 100, () => 0.15);
  const qt = TC.quickTestModel(d, TC.liquidityModel(d, 'M5'), Date.UTC(2026, 11, 15, 9, 8));
  assert.equal(qt.state, 'context-present');
  assert.equal(qt.latestSweep.sideContext, 'sell-side');
  assert.equal(qt.potentialShort, 'Potential SELL-side');
  assert.match(qt.potentialLabel, /Potential sell-side reaction/);
  assert.equal(qt.latestSweep.ageMin, 3);
});

test('drawChart renders liquidity sub-pane and sweep markers when fresh and hides them on stale/M1', () => {
  const d = base();
  d.live_status.quote_time_utc = '2026-12-15T12:00:00';
  const flow = flowBars(12, Date.UTC(2026, 11, 15, 8, 5), 5, i => i === 11 ? 300 : 100, i => i === 11 ? 0.40 : 0.15);
  d.chart_flow = flow;
  d.structure.sweeps = [{kind:'sweep_high', direction:'down', price:100.9, extreme:101.1,
    time:'2026-12-15T09:00:00', detail:'raided swing high'}];

  const ctx = mockCtx();
  const res = TC.drawChart(ctx, {width:900, height:620, bars:d.chart, model:TC.overlayModel(d),
    liquidity:TC.liquidityModel(d, 'M5'), hover:{x:300, y:200}, priceDigits:2});
  assert.ok(res.subH > 0);
  const texts = ctx.calls.filter(c => c.name === 'fillText').map(c => c.text).join(' | ');
  assert.match(texts, /Tick vol \(bars\) · Spread \(line\)/);
  assert.match(texts, /SWEEP ▼/);
  assert.match(texts, /Vol 300\s+Sprd \$0\.40/);

  // On M1, M5 sweep markers are suppressed while M1 flow sub-pane still renders when present.
  d.chart_m1_flow = [
    {time:'2026-12-15T08:55:00', volume:50, spread:0.12},
    {time:'2026-12-15T09:00:00', volume:80, spread:0.18},
  ];
  const m1Ctx = mockCtx();
  const m1Res = TC.drawChart(m1Ctx, {width:900, height:620, bars:d.chart, model:TC.overlayModel(d),
    liquidity:TC.liquidityModel(d, 'M1'), timeframe:'M1', priceDigits:2});
  assert.ok(m1Res.subH > 0);
  const m1Texts = m1Ctx.calls.filter(c => c.name === 'fillText').map(c => c.text).join(' | ');
  assert.ok(!/SWEEP/.test(m1Texts), 'M5 sweep marker must stay hidden on M1');
  assert.match(m1Texts, /Tick vol \(bars\) · Spread \(line\)/);

  // On stale feed, sub-pane and sweep markers are completely withheld.
  d.live_status.quote_fresh = false;
  const staleCtx = mockCtx();
  const staleRes = TC.drawChart(staleCtx, {width:900, height:620, bars:d.chart, model:TC.overlayModel(d),
    liquidity:TC.liquidityModel(d, 'M5'), priceDigits:2});
  assert.equal(staleRes.subH, 0);
  const staleTexts = staleCtx.calls.filter(c => c.name === 'fillText').map(c => c.text).join(' | ');
  assert.ok(!/Tick vol|SWEEP/.test(staleTexts));
});

test('alertMarkers align accurately on chart_wide and drawChart resolves by timestamp', () => {
  const UI = require('../../gold_bot/static/ui_helpers.js');
  const ZV = require('../../gold_bot/static/zone_visuals.js');
  assert.equal(UI.esc('<a&"b">'), '&lt;a&amp;&quot;b&quot;&gt;');
  assert.equal(UI.priceDigits(0.001), 3);
  assert.equal(UI.formatPrice(2650.1234, 0.001), '2650.123');
  assert.equal(UI.signed(1.5, 2), '+1.50');

  const wide = [];
  for (let i = 0; i < 240; i++) {
    const t = new Date(Date.UTC(2026, 11, 14, 12, 0) + i * 5 * 60000).toISOString().slice(0, 19);
    wide.push({time: t, open: 2650, high: 2652, low: 2648, close: 2651});
  }
  const shortChart = wide.slice(-90);
  const targetBar = wide[200];
  const feed = [{event: 'TRIGGER', time: targetBar.time, price: 2651, side: 'long', kind: 'POC'}];

  // With chart_wide passed directly, index points to bar 200 (not shifted to 50).
  const marksWide = TC.alertMarkers(feed, wide);
  assert.equal(marksWide.length, 1);
  assert.equal(marksWide[0].index, 200);
  assert.equal(marksWide[0].time, targetBar.time);

  // Even if someone passes markers built from the shorter chart slice, drawChart
  // resolves by `a.time` so the rendered pill lands on bar 200's x coordinate.
  const marksShort = TC.alertMarkers(feed, shortChart);
  assert.equal(marksShort[0].index, 50);
  const ctxWide = mockCtx();
  const ctxMisaligned = mockCtx();
  const d = base();
  const model = TC.overlayModel(d);
  const show = {plan: false, zones: false, structure: false, liquidity: false, alerts: true, quote: false};
  TC.drawChart(ctxWide, {width: 900, height: 420, bars: wide, model, show, alertMarks: marksWide, priceDigits: 2});
  TC.drawChart(ctxMisaligned, {width: 900, height: 420, bars: wide, model, show, alertMarks: marksShort, priceDigits: 2});
  const xWide = ctxWide.calls.find(c => c.name === 'fillText' && c.text === 'TRIGGER')?.x;
  const xMis = ctxMisaligned.calls.find(c => c.name === 'fillText' && c.text === 'TRIGGER')?.x;
  assert.ok(Number.isFinite(xWide));
  assert.equal(xWide, xMis);

  // zone_visuals formats structure levels using live_status.point_size digits.
  const pipe = ZV.pipeline({
    live_status: {active: true, connected: true, quote_fresh: true, market_data_stale: false, point_size: 0.001, bid: 2650.1, ask: 2650.2},
    structure: {ready: true, trend: 'bullish', choppy: false, state: 'uptrend', last_event: {kind: 'bos', direction: 'up', level: 2651.234, displacement: true}},
  });
  const stStage = pipe.stages.find(s => s.id === 'structure');
  assert.match(stStage.headline, /2651\.234/);
});

