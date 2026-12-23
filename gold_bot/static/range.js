/* Scalp range tab. The server finds and judges the range (scalp_range.py);
 * this page words it and draws it. It gives no buy or sell signal.
 */
(function () {
  'use strict';

  const UP = '#36d39a', DOWN = '#ff657a', PRICE = '#69a8ff', MUTED = '#93a1b2', MID = '#ffd76a';
  const node = typeof module !== 'undefined' && module.exports;
  const {clock, spreadLabels} = node ? require('./zone_chart.js') : window.GoldZoneChart;
  const price = v => Number(v).toFixed(2);
  const money = v => `$${Number(v).toFixed(2)}`;

  function headline(d) {
    const r = d.range, name = d.own ? 'Your range' : 'The range';
    const size = r && `${name} is ${money(r.height)} wide. A trade costs about ${money(r.cost)}.`;
    switch (d.state) {
      case 'no_range': return {kind: 'skip', text: 'NO CLEAR RANGE – SKIP',
        detail: 'Price has not gone back and forth between a top and a bottom in the last hour.'};
      case 'too_narrow': return {kind: 'skip', text: 'TOO NARROW – SKIP',
        detail: `${size} It needs to be at least ${money(r.needed)} wide.`};
      case 'broken': return {kind: 'skip', text: 'RANGE BROKEN – SKIP',
        detail: `Price is ${d.bid > r.hi ? 'above the top' : 'below the bottom'} of ${name.toLowerCase()}.`};
      case 'middle': return {kind: '', text: 'IN THE MIDDLE – NO TRADE', detail: size};
      case 'near_bottom': return {kind: 'edge', text: 'NEAR THE BOTTOM', detail: `${size} This is not a buy signal.`};
      case 'near_top': return {kind: 'edge', text: 'NEAR THE TOP', detail: `${size} This is not a sell signal.`};
      default: return {kind: '', text: 'WAITING FOR MT5', detail: d.reason || ''};
    }
  }

  function planRows(p) {
    return [
      [p.side === 'long' ? 'Entry area (bottom)' : 'Entry area (top)', `${price(p.from)} – ${price(p.to)}`],
      ['Stop', price(p.stop)], ['Target (middle)', price(p.target)],
      ['If it wins', `about +${money(p.win)} per oz`], ['If it loses', `about -${money(p.lose)} per oz`],
      ['Wins needed to break even', `${Math.round(p.break_even * 100)}%`],
    ];
  }

  // The candles and the range share the scale; stops join when there is a plan.
  function layout(d, width, height) {
    const pad = {l: 8, r: 104, t: 12, b: 24}, r = d.range;
    const values = d.bars.flatMap(b => [b.high, b.low]).concat(d.bid, r ? [r.lo, r.hi] : [], d.plans.map(p => p.stop));
    let hi = Math.max(...values), lo = Math.min(...values);
    const room = (hi - lo) * .05 || 1;
    hi += room; lo -= room;
    const right = width - pad.r, bottom = height - pad.b, step = (right - pad.l) / d.bars.length;
    return {pad, right, bottom, step, x: i => pad.l + (i + .5) * step,
      y: p => pad.t + (hi - p) / (hi - lo) * (bottom - pad.t)};
  }

  function draw(ctx, d, width, height) {
    ctx.clearRect(0, 0, width, height);
    if (!d.bars.length) return;
    const m = layout(d, width, height), {x, y, right} = m, r = d.range;
    const line = (x1, y1, x2, y2) => { ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke(); };
    const labels = [];
    const level = (p, text, color, dash, from) => {
      ctx.strokeStyle = color; ctx.setLineDash(dash);
      line(from, y(p), right, y(p));
      ctx.setLineDash([]);
      labels.push({y: y(p), h: 16, text: `${text} ${price(p)}`, color});
    };
    ctx.lineWidth = 1; ctx.textBaseline = 'middle';
    if (r) {
      const first = r.from ? d.bars.findIndex(b => b.time >= r.from) : 0;
      const from = m.pad.l + Math.max(0, first) * m.step;
      if (d.plans.length) {
        ctx.fillStyle = 'rgba(54,211,154,.14)';
        ctx.fillRect(from, y(r.buy_below), right - from, y(r.lo) - y(r.buy_below));
        ctx.fillStyle = 'rgba(255,101,122,.14)';
        ctx.fillRect(from, y(r.hi), right - from, y(r.sell_above) - y(r.hi));
        level(r.mid, 'Middle', MID, [5, 4], from);
        for (const p of d.plans) level(p.stop, 'Stop', MUTED, [2, 4], from);
      }
      level(r.hi, 'Top', DOWN, d.state === 'no_range' ? [4, 4] : [], from);
      level(r.lo, 'Bottom', UP, d.state === 'no_range' ? [4, 4] : [], from);
    }
    const w = Math.max(1.4, Math.min(9, m.step * .64));
    d.bars.forEach((b, i) => {
      ctx.strokeStyle = ctx.fillStyle = b.close >= b.open ? UP : DOWN;
      line(x(i), y(b.high), x(i), y(b.low));
      const top = y(Math.max(b.open, b.close));
      ctx.fillRect(x(i) - w / 2, top, w, Math.max(1, y(Math.min(b.open, b.close)) - top));
    });
    level(d.bid, 'Now', PRICE, [2, 3], x(d.bars.length - 1));
    ctx.font = '800 11px system-ui'; ctx.textAlign = 'left';
    for (const l of spreadLabels(labels, m.pad.t + 6, m.bottom - 6, 16)) {
      ctx.fillStyle = l.color;
      ctx.fillText(l.text, right + 6, l.y);
    }
    ctx.font = '11px system-ui'; ctx.textAlign = 'center'; ctx.fillStyle = MUTED;
    const every = Math.max(1, Math.round(80 / m.step));
    for (let i = Math.floor(every / 2); i < d.bars.length; i += every) ctx.fillText(clock(d.bars[i].time), x(i), height - 9);
  }

  if (node) { module.exports = {headline, planRows, layout, draw}; return; }

  const $ = id => document.getElementById(id);
  let shown = null, own = null, request = 0, asking = false;

  function paint() {
    const canvas = $('sr-chart');
    canvas.hidden = !shown?.bars.length;
    if (canvas.hidden) return;
    const box = canvas.getBoundingClientRect(), scale = window.devicePixelRatio || 1;
    canvas.width = box.width * scale; canvas.height = box.height * scale;
    const ctx = canvas.getContext('2d');
    ctx.scale(scale, scale);
    draw(ctx, shown, box.width, box.height);
  }

  function render(d) {
    shown = d;
    const h = headline(d);
    $('sr-state').className = `state ${h.kind}`;
    if ($('sr-state').textContent !== h.text) $('sr-state').textContent = h.text;
    $('sr-detail').textContent = h.detail;
    $('sr-quote').textContent = d.bid == null ? ''
      : `Sell ${price(d.bid)} · Buy ${price(d.ask)} · price is ${Math.max(0, d.quote_age_seconds)} s old`;
    $('sr-plans-card').hidden = !d.plans.length;
    // Values are numbers formatted here, so no text from outside enters the HTML.
    $('sr-plans').innerHTML = d.plans.map(p =>
      `<div class="${p.side}"><h3>${p.side === 'long' ? 'Bottom, buy side' : 'Top, sell side'}</h3><dl>` +
      planRows(p).map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('') + '</dl></div>').join('');
    $('sr-plans-note').textContent = `Counted from the middle of the entry area, after spread and slippage. Out after ${d.hold_minutes} minutes in the test.`;
    $('sr-auto').hidden = !d.own;
    paint();
  }

  // `next` is the range to try; it replaces the current one only if accepted.
  // Polling never stops for a refused range: old prices must not stay up.
  async function load(next, asked) {
    if (asking && !asked) return;
    const mine = ++request;
    asking = !!asked;
    try {
      const reply = await fetch('/api/scalp-range' + (next ? '?' + new URLSearchParams(next) : ''),
        {cache: 'no-store', signal: AbortSignal.timeout(8000)});
      const data = await reply.json();
      if (mine !== request) return;
      if (reply.status === 400) { $('sr-error').textContent = data.error; return; }
      if (!reply.ok) throw new Error('server');
      own = next;
      if (asked) $('sr-error').textContent = '';
      render(data);
    } catch (_) {
      if (mine === request) render({state: 'waiting', reason: 'No answer from the dashboard server.', plans: [], bars: [], own: !!own, bid: null});
    } finally {
      if (mine === request) asking = false;
    }
  }

  $('sr-form').addEventListener('submit', e => {
    e.preventDefault();
    load({lo: $('sr-lo').value, hi: $('sr-hi').value}, true);
  });
  $('sr-auto').addEventListener('click', () => { $('sr-lo').value = $('sr-hi').value = ''; load(null, true); });
  addEventListener('resize', paint);
  load(null);
  setInterval(() => load(own), 3000);
})();
