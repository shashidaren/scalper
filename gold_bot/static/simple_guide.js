/* Manual Guide (/simple): renders /api/simple-guide, nothing else.
 *
 * Pure helpers are exported for tests (module.exports) and attached to the
 * page as window.GoldSimpleGuide. The page is read-only display: it never
 * posts, never places orders, and shows nothing but the session window, the
 * four key levels, the closed-M5 sweep trigger and the plan arithmetic.
 */
(function (root) {
  'use strict';

  var STATUS_META = {
    'BUY GUIDE': {cls: 'buy', word: 'BUY GUIDE'},
    'SELL GUIDE': {cls: 'sell', word: 'SELL GUIDE'},
    'WAIT': {cls: 'wait', word: 'WAIT'},
    'STALE': {cls: 'stale', word: 'STALE'}
  };

  function esc(value) {
    return String(value == null ? '—' : value).replace(/[&<>"']/g, function (ch) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch];
    });
  }

  function statusMeta(status) {
    return STATUS_META[status] || {cls: 'wait', word: String(status || 'WAIT')};
  }

  function priceText(value, pointSize) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    var point = Number(pointSize || 0.01);
    var text = point.toFixed(8).replace(/0+$/, '').replace(/\.$/, '');
    var digits = Math.max(0, Math.min(6, (text.split('.')[1] || '').length));
    return Number(value).toFixed(digits);
  }

  function distanceText(distance, price) {
    if (distance == null || !Number.isFinite(Number(distance)) || price == null) {
      return {text: '—', side: ''};
    }
    var d = Number(distance);
    var gap = Math.abs(d) < 1e-9;
    return {
      text: (gap ? 'at price' : priceText(Math.abs(d)) + (d > 0 ? ' above' : ' below')),
      side: gap ? '' : (d > 0 ? 'above' : 'below')
    };
  }

  function levelRows(levels, price, pointSize) {
    var names = ['pdh', 'pdl', 'prior_session_high', 'prior_session_low'];
    return names.map(function (key) {
      var entry = (levels || {})[key] || {};
      var dist = distanceText(entry.distance, price);
      return {
        name: entry.label || key.toUpperCase(),
        source: entry.source || '',
        date: entry.date || '',
        value: priceText(entry.value, pointSize),
        distance: dist.text,
        side: dist.side
      };
    });
  }

  function sessionLine(session) {
    if (!session) return '';
    var parts = [];
    var label = (session.window_myt
      ? session.label + ' · ' + session.window_myt
      : session.label);
    parts.push({k: 'MYT session', v: label, active: session.state === 'active'});
    parts.push({k: 'MYT now', v: (session.myt_time || '—') + ' · ' + (session.myt_date || '')});
    if (session.window_myt) {
      parts.push({k: 'trades against', v: session.prior_session_label || '—'});
    } else if (session.next) {
      parts.push({k: 'next window', v: session.next.label + ' at ' + session.next.starts_myt + ' MYT'});
      parts.push({k: 'then against', v: session.prior_session_label || '—'});
    }
    return parts;
  }

  function planRows(plan) {
    if (!plan) return [];
    var rows = [
      {label: 'Entry (reclaim close)', value: plan.entry, cls: 'entry'},
      {label: 'SL (wick + ATR buffer)', value: plan.stop, cls: 'stop'},
      {label: 'TP1 (1:2 R:R)', value: plan.tp1, cls: 'target'},
      {label: 'TP2', value: plan.tp2, cls: 'target'}
    ];
    return rows.map(function (row) {
      return {label: row.label, value: String(row.value), cls: row.cls};
    });
  }

  function planNotes(plan) {
    if (!plan) return '';
    var notes = [];
    notes.push('Swept <b>' + esc(plan.swept_level) + '</b> at ' + esc(plan.swept_value)
      + ' · risk ' + esc(plan.risk) + ' · ATR(14) ' + esc(plan.atr)
      + ' · stop buffer ' + esc(plan.stop_buffer) + ' · closed bar ' + esc(plan.bar_time));
    notes.push('TP2 basis: <b>' + esc(plan.tp2_basis) + '</b>'
      + (plan.tp2_note ? ' — ' + esc(plan.tp2_note) : ''));
    if (plan.mtf_verdict) {
      var warns = (plan.mtf_warnings || []).join(' ');
      notes.push('MTF verdict <b>' + esc(String(plan.mtf_verdict).replace(/_/g, ' '))
        + '</b>' + (warns ? ' — ' + esc(warns) : ''));
    }
    return notes.join('<br>');
  }

  // Multi-timeframe confirmation (M5/M15/H1/H4, closed candles only).
  // Pure view-model helpers, exported for tests like the rest of this file.
  var MTF_VERDICT_CLS = {
    aligned: 'ok', mixed: 'warn', counter_trend: 'warn', unknown: 'warn',
    no_trigger: 'flat', stale: 'bad', disabled: 'bad'
  };

  function mtfVerdict(mtf) {
    var verdict = (mtf || {}).verdict || 'disabled';
    var sideWord = (mtf || {}).side === 'buy' ? 'BUY'
      : (mtf || {}).side === 'sell' ? 'SELL' : '';
    var text;
    if (verdict === 'aligned') {
      text = 'ALIGNED · every known higher timeframe agrees with ' + sideWord;
    } else if (verdict === 'counter_trend') {
      text = 'COUNTER-TREND FADE · no higher timeframe agrees with ' + sideWord
        + ' yet — the M5 reclaim is the only confirmation';
    } else if (verdict === 'mixed') {
      text = 'MIXED · higher timeframes disagree on ' + sideWord + ' — lower conviction';
    } else if (verdict === 'unknown') {
      text = 'UNCONFIRMED · not enough closed M15/H1/H4 history — check those candles in MT5';
    } else if (verdict === 'no_trigger') {
      text = 'WAITING · directions shown for context; confirmation needs the M5 sweep trigger';
    } else if (verdict === 'stale') {
      text = 'STALE · confirmation withheld with the dead feed';
    } else {
      text = 'UNAVAILABLE · no closed-bar history yet';
    }
    return {verdict: verdict, text: text, cls: MTF_VERDICT_CLS[verdict] || 'flat'};
  }

  function mtfRows(mtf) {
    var rows = (mtf && mtf.timeframes) || [];
    return rows.map(function (r) {
      var status = r.status == null ? '' : String(r.status);
      return {
        key: r.key || '',
        label: r.label || r.key || '',
        role: r.role || '',
        direction: r.direction || 'unknown',
        statusText: status ? status.replace(/_/g, ' ').toUpperCase() : '—',
        statusCls: status,
        detail: r.detail || ''
      };
    });
  }

  function lotText(lot) {
    if (!lot) return {text: '', sub: ''};
    if (!lot.ok) {
      return {text: 'Indicative lot: withheld', sub: lot.reason || ''};
    }
    return {
      text: 'INDICATIVE ONLY · ' + lot.lots + ' lots (capped at ' + lot.max_lots + ')',
      sub: (lot.disclaimer || '') + (lot.risk_percent ? ' Basis: ' + lot.risk_percent + '% of equity.' : '')
    };
  }

  function zoneText(levels) {
    var zone = (levels || {}).middle_zone;
    if (!zone || zone.low == null) {
      return {text: 'No-trade middle zone unavailable until a completed session range exists.', inside: false};
    }
    var state = zone.contains_price ? 'price is INSIDE — no trade' : 'price is outside';
    return {
      text: 'No-trade middle zone (middle 50% of the active high/low): '
        + zone.low + ' – ' + zone.high + ' · ' + state + ' · ' + (zone.basis || ''),
      inside: !!zone.contains_price
    };
  }

  // ------------------------------------------------------------- browser
  function $(id) { return document.getElementById(id); }

  function render(model) {
    var meta = statusMeta(model.trigger && model.trigger.status);
    var card = $('sg-status-card');
    card.className = 'status-card ' + meta.cls;
    $('sg-status').textContent = meta.word;
    $('sg-headline').textContent = (model.trigger && model.trigger.headline) || '—';
    $('sg-reason').textContent = (model.trigger && model.trigger.reason) || '';

    var chips = sessionLine(model.session) || [];
    $('sg-session').innerHTML = chips.map(function (c) {
      return '<span class="chip' + (c.active ? ' active' : '') + '"><span class="k">'
        + esc(c.k) + '</span>' + esc(c.v) + '</span>';
    }).join('');

    var price = model.price || {};
    $('sg-levels').innerHTML = levelRows(model.levels || {}, price.mid, price.point_size).map(function (r) {
      return '<tr><td class="lv-name">' + esc(r.name)
        + (r.date || r.source ? '<small>' + esc(r.date || r.source) + '</small>' : '')
        + '</td><td class="lv-val">' + esc(r.value) + '</td>'
        + '<td class="lv-dist ' + r.side + '">' + esc(r.distance) + '</td></tr>';
    }).join('');

    var zone = zoneText(model.levels);
    var zoneEl = $('sg-zone');
    zoneEl.textContent = zone.text;
    zoneEl.className = 'zone-line' + (zone.inside ? ' inside' : '');

    var mtf = model.mtf || {};
    var verdict = mtfVerdict(mtf);
    var verdictEl = $('sg-mtf-verdict');
    if (verdictEl) {
      verdictEl.textContent = verdict.text;
      verdictEl.className = 'mtf-verdict ' + verdict.cls;
    }
    var mtfBody = $('sg-mtf-rows');
    if (mtfBody) {
      var rows = mtfRows(mtf);
      mtfBody.innerHTML = rows.length ? rows.map(function (r) {
        return '<tr><td class="lv-name">' + esc(r.label)
          + (r.role ? '<small>' + esc(r.role) + '</small>' : '') + '</td>'
          + '<td class="mtf-dir ' + esc(r.direction) + '">' + esc(r.direction.toUpperCase()) + '</td>'
          + '<td><span class="badge ' + esc(r.statusCls) + '">' + esc(r.statusText) + '</span></td>'
          + '<td class="lv-dist">' + esc(r.detail) + '</td></tr>';
      }).join('') : '<tr><td class="lv-name">—</td><td>—</td><td>—</td>'
        + '<td class="lv-dist">No multi-timeframe data.</td></tr>';
    }
    var warnsEl = $('sg-mtf-warnings');
    if (warnsEl) {
      var warns = mtf.warnings || [];
      warnsEl.innerHTML = warns.length
        ? warns.map(function (w) { return '<div>⚠ ' + esc(w) + '</div>'; }).join('')
        : '';
    }

    var plan = model.plan;
    if (plan) {
      $('sg-plan').innerHTML = '<div class="plan-grid">' + planRows(plan).map(function (r) {
        return '<div class="plan-box ' + r.cls + '"><label>' + esc(r.label) + '</label><b>'
          + esc(r.value) + '</b></div>';
      }).join('') + '</div>';
      $('sg-plan-notes').innerHTML = planNotes(plan);
    } else {
      var statusWord = (model.trigger && model.trigger.status) || 'WAIT';
      var why = statusWord === 'STALE'
        ? 'Trade numbers are withheld while the feed is stale or disconnected.'
        : 'Numbers appear only when the trigger fires on the latest closed M5 bar.';
      $('sg-plan').innerHTML = '<div class="empty"><b>No setup</b>' + esc(why) + '</div>';
      $('sg-plan-notes').textContent = '';
    }
    var lot = lotText(plan && plan.indicative_lot);
    $('sg-lot').textContent = lot.text;
    if (lot.sub) {
      var cap = document.createElement('span');
      cap.className = 'cap';
      cap.textContent = lot.sub;
      $('sg-lot').appendChild(cap);
    }

    $('sg-asof').textContent = price.time_utc
      ? 'Quote ' + String(price.time_utc).replace('T', ' ').slice(0, 19) + ' UTC'
      : 'Waiting for live MT5…';
    var feed = model.feed || {};
    var stale = price.stale !== false || feed.active !== true;
    $('sg-fresh').textContent = stale ? 'FEED STALE / DISCONNECTED' : 'Feed live · bid '
      + esc(price.bid) + ' / ask ' + esc(price.ask);

    var badge = $('status');
    var text = $('status-text');
    if (feed.active === true && feed.connected === true && !stale) {
      badge.className = 'status live';
      text.textContent = 'LIVE MT5';
    } else if (feed.active === true) {
      badge.className = 'status warn';
      text.textContent = 'FEED STALE';
    } else {
      badge.className = 'status bad';
      text.textContent = 'NO FEED';
    }
    if (model.build && model.build.commit) {
      $('sg-build').textContent = 'build ' + model.build.commit
        + (model.build.commit_date ? ' · ' + String(model.build.commit_date).slice(0, 10) : '');
    }
  }

  function renderError(message) {
    $('sg-fresh').innerHTML = '<span class="error">' + esc(message) + '</span>';
    $('status').className = 'status bad';
    $('status-text').textContent = 'UNAVAILABLE';
  }

  function start() {
    if (typeof document === 'undefined' || !$('sg-status-card')) return;
    var pollTimer = null;

    function update() {
      return fetch('/api/simple-guide', {cache: 'no-store'})
        .then(function (r) {
          if (!r.ok) throw new Error('guide unavailable');
          return r.json();
        })
        .then(render)
        .catch(function () { renderError('Guide unavailable; displayed data may be stale.'); });
    }

    function scheduleUpdate() {
      clearTimeout(pollTimer);
      pollTimer = setTimeout(function () {
        update().finally(scheduleUpdate);
      }, document.hidden ? 15000 : 2000);
    }

    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) update();
      scheduleUpdate();
    });
    update().finally(scheduleUpdate);
  }

  var api = {
    esc: esc, statusMeta: statusMeta, priceText: priceText,
    distanceText: distanceText, levelRows: levelRows,
    sessionLine: sessionLine, planRows: planRows, planNotes: planNotes,
    lotText: lotText, zoneText: zoneText, mtfRows: mtfRows,
    mtfVerdict: mtfVerdict
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.GoldSimpleGuide = api;

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', start);
    } else {
      start();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
