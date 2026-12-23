/* Compare zones tab: another trader's zone drawn over the app's own.
 *
 * Pure helpers are exported for tests. The notes live in this browser's
 * localStorage; the server answers one note at a time and stores nothing.
 */
(function () {
  'use strict';

  const UP = '#36d39a', DOWN = '#ff657a', HIS = '#ffd76a', MUTED = '#93a1b2';
  const RGB = {long: '54,211,154', short: '255,101,122'};
  const ENOUGH = 30;
  const word = side => side === 'long' ? 'BUY' : 'SELL';
  const price = v => Number(v).toFixed(2);
  const range = z => `${price(z.lo)} – ${price(z.hi)}`;

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g,
      c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  }

  // UTC time from the server, shown as Malaysia time (UTC+8 all year).
  function myt(iso) {
    return new Date(Date.parse(`${iso.slice(0, 19)}Z`) + 8 * 3600e3).toISOString();
  }
  const clock = iso => myt(iso).slice(11, 16);
  const day = iso => new Date(`${myt(iso).slice(0, 10)}T00:00Z`)
    .toLocaleDateString('en-GB', {day: 'numeric', month: 'short', timeZone: 'UTC'});

  function noteText(form) {
    return `${form.time} ${form.side === 'short' ? 'sell' : 'buy'} ` +
      `${String(form.lo).trim()}-${String(form.hi).trim()}`;
  }

  // What is wrong with the typed prices, or '' when they can be sent.
  function problem(form) {
    const [lo, hi] = [form.lo, form.hi].map(v => Number(String(v).replace(/,/g, '').trim() || NaN));
    if (!(lo > 0 && hi > 0)) return 'Type the low and the high as prices, like 3598 and 3600.5.';
    return lo === hi ? 'The low and the high are the same. A zone needs both edges.' : '';
  }

  function luckText(luck) {
    return luck == null ? 'Working out how often luck alone would match it. About a minute.'
      : `By luck alone, a zone like this overlaps about ${Math.round(luck * 100)}% of the time.`;
  }

  // "Overlaps: 3 of 7", next to what luck alone would give for those seven.
  function totals(notes) {
    const known = notes.filter(n => n.luck != null);
    const matched = known.filter(n => n.matched).length;
    const luck = known.reduce((sum, n) => sum + n.luck, 0);
    if (!notes.length) return {text: 'No zones yet', sub: ''};
    if (!known.length) return {text: 'Working out the luck figure', sub: 'About a minute.'};
    return {
      text: `Overlaps: ${matched} of ${known.length}`,
      sub: `By luck alone: about ${luck.toFixed(1)} of ${known.length}.` +
        (known.length < ENOUGH ? ` Too few to tell. Aim for ${ENOUGH} or more.` : ''),
    };
  }

  // Newest first, one entry per zone.
  function remember(notes, entry) {
    return [entry, ...notes.filter(n => n.text !== entry.text)]
      .sort((a, b) => a.text < b.text ? 1 : -1);
  }

  // Candles and his zone set the scale; a distant app zone must not squash them.
  function layout(data, width, height) {
    const pad = {l: 10, r: 62, t: 14, b: 24};
    const plotW = Math.max(20, width - pad.l - pad.r);
    const plotH = Math.max(20, height - pad.t - pad.b);
    let hi = Math.max(data.note.hi, ...data.bars.map(b => b.high));
    let lo = Math.min(data.note.lo, ...data.bars.map(b => b.low));
    const room = (hi - lo) * .08 || 1;
    hi += room; lo -= room;
    const step = plotW / data.bars.length;
    return {
      pad, plotW, plotH, hi, lo, step, right: pad.l + plotW,
      x: i => pad.l + (i + .5) * step,
      y: p => pad.t + (hi - p) / (hi - lo) * plotH,
      onChart: z => z.lo < hi && z.hi > lo,
    };
  }

  // Keep the labels at least `gap` apart, in price order, inside the chart.
  function spreadLabels(labels, top, bottom, gap) {
    const out = [...labels].sort((a, b) => a.y - b.y);
    out.forEach((l, i) => {
      l.y = Math.max(l.y, i ? out[i - 1].y + gap : top);
    });
    for (let i = out.length - 1; i >= 0; i--) {
      out[i].y = Math.min(out[i].y, i === out.length - 1 ? bottom : out[i + 1].y - gap);
    }
    return out;
  }

  function draw(ctx, data, width, height) {
    const m = layout(data, width, height), {pad, x, y} = m;
    const edge = (price, inside) => Math.max(pad.t, Math.min(pad.t + m.plotH, y(price)));
    ctx.clearRect(0, 0, width, height);
    ctx.textBaseline = 'middle';
    ctx.lineWidth = 1;

    ctx.font = '11px system-ui';
    ctx.textAlign = 'left';
    for (let k = 0; k <= 5; k++) {
      const v = m.hi - (m.hi - m.lo) * k / 5;
      ctx.strokeStyle = 'rgba(255,255,255,.06)';
      ctx.beginPath(); ctx.moveTo(pad.l, y(v)); ctx.lineTo(m.right, y(v)); ctx.stroke();
      ctx.fillStyle = MUTED;
      ctx.fillText(price(v), m.right + 6, y(v));
    }
    ctx.textAlign = 'center';
    const every = Math.max(1, Math.round(74 / m.step));
    for (let i = Math.floor(every / 2); i < data.bars.length; i += every) {
      ctx.fillText(clock(data.bars[i].time), x(i), height - 9);
    }

    const box = (z, from, rgb, fill, line) => {
      const top = edge(z.hi), h = Math.max(2, edge(z.lo) - top);
      ctx.fillStyle = `rgba(${rgb},${fill})`;
      ctx.fillRect(from, top, m.right - from, h);
      ctx.strokeStyle = `rgba(${rgb},.9)`;
      ctx.lineWidth = line;
      ctx.strokeRect(from, top, m.right - from, h);
      ctx.lineWidth = 1;
      return top + h / 2;
    };
    const labels = [];
    for (const z of data.zones.filter(m.onChart)) {
      const formed = data.bars.findIndex(b => b.time.slice(0, 16) >= String(z.formed_at).slice(0, 16));
      const mid = box(z, formed < 0 ? pad.l : x(formed), RGB[z.side], .13, 1);
      labels.push({y: mid, text: `APP ${word(z.side)}`, color: z.side === 'long' ? UP : DOWN});
    }

    data.bars.forEach((b, i) => {
      const up = b.close >= b.open, w = Math.max(1.5, Math.min(10, m.step * .62));
      ctx.globalAlpha = i > data.posted_index ? .4 : 1;
      ctx.strokeStyle = ctx.fillStyle = up ? UP : DOWN;
      ctx.beginPath(); ctx.moveTo(x(i), y(b.high)); ctx.lineTo(x(i), y(b.low)); ctx.stroke();
      const top = y(Math.max(b.open, b.close));
      ctx.fillRect(x(i) - w / 2, top, w, Math.max(1, y(Math.min(b.open, b.close)) - top));
    });
    ctx.globalAlpha = 1;

    const posted = pad.l + (data.posted_index + 1) * m.step;
    ctx.strokeStyle = HIS;
    ctx.setLineDash([4, 4]);
    ctx.beginPath(); ctx.moveTo(posted, pad.t); ctx.lineTo(posted, pad.t + m.plotH); ctx.stroke();
    ctx.setLineDash([]);
    const from = Math.min(posted, m.right - 46);
    const mid = box(data.note, from, '255,215,106', .22, 2);
    labels.push({y: mid, text: `HIS ${word(data.note.side)}`, color: HIS});

    // The labels stay clear of the candles, in the strip his zone starts from.
    ctx.font = '800 11px system-ui';
    ctx.textAlign = 'right';
    for (const l of spreadLabels(labels, pad.t + 8, pad.t + m.plotH - 8, 16)) {
      const w = ctx.measureText(l.text).width;
      ctx.fillStyle = 'rgba(11,14,18,.86)';
      ctx.fillRect(m.right - w - 12, l.y - 8, w + 10, 16);
      ctx.fillStyle = l.color;
      ctx.fillText(l.text, m.right - 7, l.y + .5);
    }
    ctx.textAlign = 'center';
    ctx.font = '700 11px system-ui';
    const tag = `posted ${clock(data.note.time)}`, half = ctx.measureText(tag).width / 2 + 5;
    const at = Math.max(pad.l + half, Math.min(m.right - half, posted));
    ctx.fillStyle = 'rgba(11,14,18,.86)';
    ctx.fillRect(at - half, pad.t - 8, half * 2, 16);
    ctx.fillStyle = HIS;
    ctx.fillText(tag, at, pad.t);
  }

  const api = {esc, clock, day, noteText, problem, luckText, totals, remember, layout, spreadLabels, draw};
  if (typeof module !== 'undefined' && module.exports) { module.exports = api; return; }

  // ------------------------------------------------------------------ page

  const $ = id => document.getElementById(id);
  const KEY = 'gold-compare-zones';
  let side = 'long', shown = null, timer = null, request = 0;
  let notes = [];
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) || '[]');
    if (Array.isArray(saved)) notes = saved.filter(n => n && typeof n.text === 'string' && n.note);
  } catch (_) { /* private mode: the list lasts until the page closes */ }

  function save() {
    try { localStorage.setItem(KEY, JSON.stringify(notes)); } catch (_) { /* as above */ }
    renderNotes();
  }

  async function ask(text) {
    const response = await fetch(`/api/zone-compare?note=${encodeURIComponent(text)}`, {cache: 'no-store'});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `The server answered ${response.status}.`);
    return data;
  }

  function setSide(value) {
    side = value;
    $('cz-buy').setAttribute('aria-pressed', String(side === 'long'));
    $('cz-sell').setAttribute('aria-pressed', String(side === 'short'));
  }

  function paint() {
    if (!shown) return;
    const cv = $('cz-chart'), dpr = window.devicePixelRatio || 1;
    const width = cv.clientWidth, height = cv.clientHeight;
    if (!width || !height) return;
    cv.width = Math.round(width * dpr); cv.height = Math.round(height * dpr);
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw(ctx, shown, width, height);
  }

  function renderResult() {
    const d = shown, same = d.zones.find(z => z.match);
    $('cz-result').hidden = false;
    $('cz-verdict').className = same ? 'verdict same' : 'verdict';
    $('cz-verdict').textContent = same
      ? `The app had a zone there too: ${word(same.side)} ${range(same)}`
      : `The app had no ${word(d.note.side)} zone there`;
    $('cz-luck').textContent = luckText(d.luck) +
      (d.short_history ? ' The server had little history before this, so its zones may be incomplete.' : '');
    const m = layout(d, 400, 400);
    $('cz-zones').innerHTML = `<li><b>His ${word(d.note.side)}</b> ${range(d.note)}` +
      `<span class="muted">price then ${price(d.price)}</span></li>` + d.zones.map(z =>
      `<li><b class="${z.side === 'long' ? 'buy' : 'sell'}">App ${word(z.side)}</b> ${range(z)}` +
      `<span class="muted">${esc(z.kind)}${m.onChart(z) ? '' : ' · off the chart'}</span>` +
      `${z.match ? '<span class="same">overlaps his</span>' : ''}</li>`).join('');
    paint();
  }

  function renderNotes() {
    const t = totals(notes);
    $('cz-total').textContent = t.text;
    $('cz-total-sub').textContent = t.sub;
    $('cz-notes').innerHTML = notes.map((n, i) =>
      `<li><span class="muted">${esc(day(n.note.time))} ${esc(clock(n.note.time))}</span>` +
      `<b class="${n.note.side === 'long' ? 'buy' : 'sell'}">${word(n.note.side)}</b> ${esc(range(n.note))}` +
      `${n.matched ? '<span class="same">overlap</span>' : '<span class="muted">no overlap</span>'}` +
      `<span class="end"><button type="button" class="small" data-view="${i}">View</button>` +
      `<button type="button" class="small" data-remove="${i}">Remove</button></span></li>`).join('');
  }

  async function show(text) {
    const mine = ++request;
    clearTimeout(timer);
    $('cz-error').textContent = '';
    $('cz-show').disabled = true;
    try {
      const data = await ask(text);
      if (mine !== request) return;
      shown = data;
      notes = remember(notes, {text, note: data.note, matched: data.matched, luck: data.luck});
      save();
      renderResult();
      if (data.luck == null) timer = setTimeout(() => show(text), 5000);
    } catch (error) {
      if (mine !== request) return;
      shown = null;
      $('cz-result').hidden = true;
      $('cz-error').textContent = error instanceof TypeError
        ? 'No answer from the dashboard server. Try again.' : error.message;
    } finally {
      if (mine === request) $('cz-show').disabled = false;
    }
  }

  function fill(note) {
    $('cz-time').value = myt(note.time).slice(0, 16);
    $('cz-lo').value = note.lo;
    $('cz-hi').value = note.hi;
    setSide(note.side);
  }

  $('cz-time').value = myt(new Date().toISOString()).slice(0, 16);
  $('cz-buy').addEventListener('click', () => setSide('long'));
  $('cz-sell').addEventListener('click', () => setSide('short'));
  $('cz-form').addEventListener('submit', event => {
    event.preventDefault();
    const form = {time: $('cz-time').value, side, lo: $('cz-lo').value, hi: $('cz-hi').value};
    const wrong = problem(form);
    if (wrong) $('cz-error').textContent = wrong; else show(noteText(form));
  });
  $('cz-notes').addEventListener('click', event => {
    const {view, remove} = event.target.dataset;
    if (view != null) { fill(notes[view].note); show(notes[view].text); scrollTo(0, 0); }
    if (remove != null) { notes.splice(Number(remove), 1); save(); }
  });
  addEventListener('resize', paint);
  renderNotes();
  // A page closed too early leaves the luck figure open: ask once more.
  (async () => {
    for (const n of notes.filter(n => n.luck == null)) {
      try { n.luck = (await ask(n.text)).luck; } catch (_) { /* candles gone */ }
    }
    save();
  })();
})();
