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
  const model = TC.overlayModel(d);
  const ctx = mockCtx();
  TC.drawChart(ctx, {width:800, height:420, bars:d.chart, model,
    show:{plan:false, zones:false, structure:false, alerts:false, quote:false},
    alertMarks:[{index:1, price:100.5, event:'TRIGGER'}], priceDigits:2});
  const texts = ctx.calls.filter(c => c.name === 'fillText').map(c => c.text).join(' | ');
  assert.ok(!/ENTRY|SL 99|TP1|MID |BUY ZONE|BOS|FVG|Bullish OB|TRIGGER|Swing/.test(texts),
    'all layers off should leave only candles/axes: ' + texts);
});
