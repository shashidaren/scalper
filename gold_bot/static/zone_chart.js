/* The running chart on the Buy/Sell zone calls tab: every live zone over the
 * M5 candles, with the candle still forming. Drawing only; it decides nothing.
 */
(function (root) {
  'use strict';

  const UP = '#36d39a', DOWN = '#ff657a', PRICE = '#69a8ff', MUTED = '#93a1b2', DARK = 'rgba(11,14,18,.88)';
  const RGB = {long: '54,211,154', short: '255,101,122'};
  const STRETCH = 2.2;        // how far zones may stretch the candles' own range
  const M5_SECONDS = 300;

  // UTC time from the server, shown as Malaysia time (UTC+8 all year).
  const myt = iso => new Date(Date.parse(`${String(iso).slice(0, 19)}Z`) + 8 * 3600e3);
  const clock = iso => myt(iso).toISOString().slice(11, 16);
  const day = iso => myt(iso).toLocaleDateString('en-GB', {day: 'numeric', month: 'short', timeZone: 'UTC'});

  // Until the open candle closes, by the server's clock: this device's own
  // clock may be wrong.
  function countdown(status, sinceAnswerMs) {
    const age = status?.bar_age_seconds;
    if (!status?.active || !status.connected || status.market_data_stale || age == null) return '';
    const left = Math.ceil(M5_SECONDS - Number(age) - Math.max(0, sinceAnswerMs) / 1000);
    return left > 0 ? `Candle closes in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`
      : 'Candle closed · waiting for MT5';
  }

  const TREND = {bullish: 'up', bearish: 'down', neutral: 'sideways'};
  function trendText(facts) {
    const word = f => TREND[f?.direction] || 'not enough candles';
    return `1-hour trend: ${word(facts?.trend_1h)} · 15-minute: ${word(facts?.trend_15m)}`;
  }

  // How a zone sits against the bigger trend; '' when that trend is unclear.
  function withTrend(side, facts) {
    const want = {bullish: 'long', bearish: 'short'}[facts?.trend_1h?.direction];
    return !want ? '' : want === side ? 'with the 1-hour trend' : 'against the 1-hour trend';
  }

  // Keep labels apart by their height, in price order, inside the chart. A
  // crowd spreads both ways first, so each label stays near its own price.
  function spreadLabels(labels, top, bottom, gap) {
    const out = [...labels].sort((a, b) => a.y - b.y);
    const apart = (a, b) => ((a.h || gap) + (b.h || gap)) / 2;
    for (let round = 0; round < 40; round++) {
      for (let i = 1; i < out.length; i++) {
        const push = (apart(out[i - 1], out[i]) - (out[i].y - out[i - 1].y)) / 2;
        if (push > 0) { out[i - 1].y -= push; out[i].y += push; }
      }
    }
    out.forEach((l, i) => {
      l.y = Math.max(l.y, i ? out[i - 1].y + apart(out[i - 1], l) : top);
    });
    for (let i = out.length - 1; i >= 0; i--) {
      out[i].y = Math.min(out[i].y, i === out.length - 1 ? bottom : out[i + 1].y - apart(out[i], out[i + 1]));
    }
    return out;
  }

  const finished = z => !!(z.spent || z.held || z.old_price);

  // Everything the chart shows. Zones and plan levels need a live, current
  // price; a call that is over keeps its levels in the plan below, not here.
  function scene(data, model, live) {
    const bars = (data?.chart_wide?.length ? data.chart_wide : data?.chart) || [];
    const forming = live && data.forming && bars.length && data.forming.time > bars[bars.length - 1].time
      ? data.forming : null;
    const plan = live && model.plan && !finished(model.primary) ? model.plan : null;
    return {
      live, bars: forming ? [...bars, forming] : bars,
      price: live ? data.zone_calls.mid : null,
      zones: live ? model.live : [],
      range: plan ? {...plan.entry_range, side: model.side} : null,
      lines: plan ? [{p: plan.stop, text: 'SL', color: DOWN},
        ...(plan.targets || []).map((p, i) => ({p, text: `TP${i + 1}`, color: UP}))] : [],
    };
  }

  // The candles set the scale. Zones and plan levels join it nearest first,
  // while the candles stay readable; the rest are named at the chart's edge.
  function layout(sc, width, height) {
    const small = width < 560, gutter = small ? 94 : 164;
    const pad = {l: 8, r: 58, t: 12, b: 24};
    const right = width - pad.r, plotW = Math.max(40, right - gutter - pad.l);
    const plotH = Math.max(40, height - pad.t - pad.b);
    const count = Math.max(72, Math.min(240, Math.floor(plotW / (small ? 3.4 : 5))));
    const bars = sc.bars.slice(-count);
    let hi = Math.max(...bars.map(b => b.high)), lo = Math.min(...bars.map(b => b.low));
    const most = (hi - lo || 1) * STRETCH;
    const spans = [...sc.zones.map(z => [z.lo, z.hi]), ...sc.lines.map(l => [l.p, l.p])]
      .map(([a, b]) => ({a, b, far: Math.max(0, a - hi, lo - b)})).sort((x, y) => x.far - y.far);
    for (const s of spans) {
      const top = Math.max(hi, s.b), bottom = Math.min(lo, s.a);
      if (top - bottom <= most) { hi = top; lo = bottom; }
    }
    const room = (hi - lo) * .06 || 1;
    hi += room; lo -= room;
    const step = plotW / Math.max(bars.length, 1);
    return {
      small, pad, right, plotH, bars, hi, lo, step, bottom: pad.t + plotH, candlesEnd: pad.l + plotW,
      x: i => pad.l + (i + .5) * step,
      y: p => pad.t + (hi - p) / (hi - lo) * plotH,
      off: (a, b) => a >= hi ? 'above' : b <= lo ? 'below' : '',
    };
  }

  // Two short lines per zone; the list under the chart has the rest.
  function zoneLabel(z, small, off) {
    const arrow = off === 'above' ? '▲ ' : off === 'below' ? '▼ ' : '';
    const state = z.stateLabel.toLowerCase(), away = z.inside ? 'price inside' : `$${z.away.toFixed(z.away < 100 ? 2 : 0)} away`;
    if (z.now) return [`${arrow}${z.sideWord} NOW`, small ? 'price inside' : z.rangeText];
    return small ? [`${arrow}${z.sideWord}`, away]
      : [`${arrow}${z.sideWord} ${z.rangeText}`, `${state} · ${away}`];
  }

  function draw(ctx, sc, width, height, digits = 2) {
    ctx.clearRect(0, 0, width, height);
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    ctx.lineWidth = 1;
    if (!sc.bars.length) {
      ctx.fillStyle = MUTED; ctx.font = '13px system-ui';
      ctx.fillText('Waiting for live candles from MT5…', 18, 32);
      return;
    }
    const m = layout(sc, width, height), {pad, x, y} = m;
    const edge = p => Math.max(pad.t, Math.min(m.bottom, y(p)));
    const line = (x1, y1, x2, y2) => { ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke(); };

    ctx.font = '11px system-ui';
    for (let k = 0; k <= 5; k++) {
      const v = m.hi - (m.hi - m.lo) * k / 5;
      ctx.strokeStyle = 'rgba(255,255,255,.06)';
      line(pad.l, y(v), m.right, y(v));
      ctx.fillStyle = MUTED;
      ctx.fillText(v.toFixed(digits), m.right + 6, y(v));
    }
    ctx.textAlign = 'center';
    const every = Math.max(1, Math.round((m.small ? 62 : 84) / m.step));
    for (let i = Math.floor(every / 2); i < m.bars.length; i += every) {
      ctx.fillStyle = MUTED;
      ctx.fillText(clock(m.bars[i].time), x(i), height - 9);
    }

    const labels = [];
    const box = (z, from, fill) => {
      const top = edge(z.hi), h = Math.max(2, edge(z.lo) - top);
      ctx.fillStyle = `rgba(${RGB[z.side]},${fill})`;
      ctx.fillRect(from, top, m.right - from, h);
      return {top, h};
    };
    for (const z of sc.zones) {
      const off = m.off(z.lo, z.hi), color = finished(z) ? MUTED : z.side === 'long' ? UP : DOWN;
      const [head, sub] = zoneLabel(z, m.small, off);
      let at = off === 'above' ? pad.t : m.bottom;
      if (!off) {
        const formed = m.bars.findIndex(b => b.time.slice(0, 16) >= String(z.formed_at).slice(0, 16));
        const from = formed < 0 ? pad.l : x(formed);
        const {top, h} = box(z, from, finished(z) ? .06 : z.state === 'WATCHING' ? .12 : .24);
        ctx.strokeStyle = `rgba(${RGB[z.side]},${finished(z) ? .35 : .85})`;
        ctx.lineWidth = z.now ? 2.5 : 1;
        ctx.setLineDash(z.state === 'WATCHING' ? [4, 4] : []);
        ctx.strokeRect(from, top, m.right - from, h);
        ctx.setLineDash([]); ctx.lineWidth = 1;
        at = top + h / 2;
      }
      labels.push({y: at, at: off ? null : at, h: 31, head, sub, color});
    }
    if (sc.range) box(sc.range, m.candlesEnd, .3);
    for (const l of sc.lines) {
      const off = m.off(l.p, l.p), at = edge(l.p);
      if (!off) {
        ctx.strokeStyle = l.color; ctx.setLineDash([6, 4]);
        line(pad.l, at, m.right, at);
        ctx.setLineDash([]);
      }
      labels.push({y: at, at: off ? null : at, h: 17, color: l.color,
        head: `${off === 'above' ? '▲ ' : off === 'below' ? '▼ ' : ''}${l.text} ${Number(l.p).toFixed(digits)}`});
    }

    const w = Math.max(1.4, Math.min(11, m.step * .64));
    m.bars.forEach((b, i) => {
      ctx.strokeStyle = ctx.fillStyle = b.close >= b.open ? UP : DOWN;
      line(x(i), y(b.high), x(i), y(b.low));
      const top = y(Math.max(b.open, b.close));
      ctx.fillRect(x(i) - w / 2, top, w, Math.max(1, y(Math.min(b.open, b.close)) - top));
    });

    if (sc.price != null) {
      ctx.strokeStyle = PRICE; ctx.setLineDash([2, 3]);
      line(x(m.bars.length - 1), y(sc.price), m.right, y(sc.price));
      ctx.setLineDash([]);
    }

    // Labels sit in the empty strip right of the newest candle, never on it.
    const left = m.candlesEnd + 14;
    ctx.textAlign = 'left';
    for (const l of spreadLabels(labels, pad.t + 16, m.bottom - 16, 17)) {
      ctx.font = '800 11px system-ui';
      const wide = Math.max(ctx.measureText(l.head).width, l.sub ? ctx.measureText(l.sub).width : 0) + 12;
      ctx.fillStyle = DARK;
      ctx.fillRect(left, l.y - l.h / 2 + 1, Math.min(wide, m.right - left - 2), l.h - 2);
      ctx.fillStyle = ctx.strokeStyle = l.color;
      ctx.fillRect(left, l.y - l.h / 2 + 1, 3, l.h - 2);
      if (l.at != null && Math.abs(l.at - l.y) > 4) line(m.candlesEnd + 2, l.at, left, l.y);
      ctx.fillText(l.head, left + 8, l.sub ? l.y - 6 : l.y);
      if (l.sub) {
        ctx.font = '11px system-ui'; ctx.fillStyle = '#c4cedb';
        ctx.fillText(l.sub, left + 8, l.y + 7);
      }
    }

    if (sc.price != null) {
      ctx.font = '800 11px system-ui';
      ctx.fillStyle = PRICE;
      ctx.fillRect(m.right + 1, y(sc.price) - 9, pad.r - 1, 18);
      ctx.fillStyle = '#07111f';
      ctx.fillText(Number(sc.price).toFixed(digits), m.right + 6, y(sc.price) + .5);
    }
  }

  const api = {clock, day, countdown, trendText, withTrend, spreadLabels, scene, layout, zoneLabel, draw};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.GoldZoneChart = api;
})(typeof window !== 'undefined' ? window : globalThis);
