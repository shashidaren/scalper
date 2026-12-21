/* Pure helpers and canvas renderer for the live GOLD trade-chart tab.
 *
 * Read-only decision support. Nothing here places, modifies or closes an
 * order, and nothing here is trade approval. Every overlay is derived from
 * the existing /api/consensus live-MT5 payload and is withheld whenever the
 * live quote/closed bars are stale or disconnected.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TradeChart = factory();
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  const UP = '#36d39a';
  const DOWN = '#ff657a';
  const GOLD = '#f0b429';
  const BLUE = '#69a8ff';
  const CYAN = '#53cce0';
  const MUTED = '#93a1b2';
  const TEXT = '#e8edf4';
  const LINE = '#253140';
  const SPREAD_GATE_ATR = 0.25;      // mirrors consensus.py entry_timing spread gate
  const SPREAD_WATCH_ATR = 0.18;     // early heads-up approaching the 0.25 ATR limit
  const SPREAD_MEDIAN_MIN_BARS = 10; // need enough positive-spread bars for a baseline
  const SPREAD_MEDIAN_WATCH = 1.5;
  const SPREAD_MEDIAN_HIGH = 2.0;
  const RVOL_WATCH = 1.5;
  const RVOL_HIGH = 2.0;             // mirrors entries.py climax threshold
  const SWING_NEAR_ATR = 0.35;
  const FLOW_WINDOW = 60;
  const ALERT_STYLE = {
    TRIGGER: {label: 'TRIGGER', color: GOLD},
    TARGET: {label: 'TARGET HIT', color: UP},
    STOP: {label: 'STOP', color: DOWN},
    INVALID: {label: 'INVALID', color: '#ff8f9f'},
    CANCEL: {label: 'CANCEL', color: MUTED},
    STALK: {label: 'STALK', color: BLUE},
  };

  const isObject = v => v !== null && typeof v === 'object';
  const isNum = v => v !== null && v !== undefined && v !== '' && Number.isFinite(Number(v));
  const num = v => Number(v);
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  function isoMs(value) {
    if (typeof value !== 'string' || !value) return NaN;
    const zoned = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value);
    return Date.parse(zoned ? value : value + 'Z');
  }

  function median(values) {
    const pos = (Array.isArray(values) ? values : [])
      .filter(v => isNum(v) && num(v) > 0)
      .map(num)
      .sort((a, b) => a - b);
    if (!pos.length) return null;
    const mid = pos.length >> 1;
    return pos.length % 2 === 1 ? pos[mid] : (pos[mid - 1] + pos[mid]) / 2;
  }

  function nyParts(ms) {
    try {
      const fmt = new Intl.DateTimeFormat('en-US', {
        timeZone: 'America/New_York',
        weekday: 'short',
        hour: '2-digit',
        minute: '2-digit',
        hourCycle: 'h23',
      });
      const out = {};
      for (const p of fmt.formatToParts(new Date(ms))) {
        if (p.type === 'weekday' || p.type === 'hour' || p.type === 'minute') out[p.type] = p.value;
      }
      const hour = Number(out.hour) === 24 ? 0 : Number(out.hour);
      const minute = Number(out.minute);
      if (!Number.isFinite(hour) || !Number.isFinite(minute) || !out.weekday) return null;
      return {weekday: out.weekday, minutesOfDay: hour * 60 + minute};
    } catch (_) {
      return null;
    }
  }

  // Static session-clock liquidity transition windows (NOT a live news calendar).
  function sessionLiquidityWindow(ms) {
    if (!Number.isFinite(Number(ms))) return [];
    const t = Number(ms);
    const out = [];
    const dt = new Date(t);
    const utcDay = dt.getUTCDay();
    const utcHour = dt.getUTCHours();
    if (utcDay === 5 && utcHour >= 20) {
      out.push({
        id: 'weekend_close',
        severity: 'watch',
        label: 'Late Friday UTC',
        detail: 'After 20:00 UTC Friday — thinning liquidity and weekend gap risk.',
      });
    }
    const ny = nyParts(t);
    if (ny) {
      const tod = ny.minutesOfDay;
      const monThu = ny.weekday === 'Mon' || ny.weekday === 'Tue' || ny.weekday === 'Wed' || ny.weekday === 'Thu';
      const monFri = monThu || ny.weekday === 'Fri';
      const rollover = (monThu && tod >= 16 * 60 + 55 && tod < 18 * 60 + 10) ||
        (ny.weekday === 'Sun' && tod >= 17 * 60 + 50 && tod < 18 * 60 + 10);
      if (rollover) {
        out.push({
          id: 'rollover',
          severity: 'watch',
          label: 'COMEX halt / rollover',
          detail: '16:55–18:10 ET transition — liquidity is typically thinner and spreads often widen.',
        });
      }
      if (monFri && tod >= 9 * 60 + 25 && tod < 9 * 60 + 45) {
        out.push({
          id: 'rth_open',
          severity: 'watch',
          label: 'NY RTH open window',
          detail: '09:25–09:45 ET — opening volatility and wider spreads are common.',
        });
      }
      if (monFri && tod >= 8 * 60 + 25 && tod < 8 * 60 + 40) {
        out.push({
          id: 'us_macro_clock',
          severity: 'watch',
          label: '08:30 ET data slot',
          detail: 'Typical US macro release window (static clock note — verify news calendar separately).',
        });
      }
    }
    return out;
  }

  function sanitizeFlow(rows) {
    if (!Array.isArray(rows)) return [];
    return rows.filter(r => isObject(r) && typeof r.time === 'string' &&
      (isNum(r.volume) || isNum(r.spread)))
      .map(r => ({
        time: r.time,
        volume: isNum(r.volume) && num(r.volume) >= 0 ? num(r.volume) : 0,
        spread: isNum(r.spread) && num(r.spread) >= 0 ? num(r.spread) : 0,
      }));
  }

  function alignFlowSeries(bars, flow) {
    if (!Array.isArray(bars) || !bars.length) return [];
    const byTime = new Map();
    for (const r of sanitizeFlow(flow)) byTime.set(r.time, r);
    return bars.map(b => (b && typeof b.time === 'string' && byTime.has(b.time))
      ? byTime.get(b.time) : null);
  }

  function flowSummary(flow, lookback) {
    const clean = sanitizeFlow(flow);
    const n = lookback == null ? FLOW_WINDOW : Math.max(1, Math.trunc(Number(lookback) || FLOW_WINDOW));
    const slice = clean.slice(-n);
    const spreads = slice.map(r => r.spread).filter(v => v > 0);
    const volumes = slice.map(r => r.volume).filter(v => v > 0);
    const spreadMedian = spreads.length >= SPREAD_MEDIAN_MIN_BARS ? median(spreads) : null;
    const volumeMedian = volumes.length >= SPREAD_MEDIAN_MIN_BARS ? median(volumes) : null;
    const last = clean.length ? clean[clean.length - 1] : null;
    return {
      bars: clean.length,
      spreadCount: spreads.length,
      volumeCount: volumes.length,
      spreadMedian,
      volumeMedian,
      spreadAlert: spreadMedian != null ? spreadMedian * SPREAD_MEDIAN_HIGH : null,
      volumeAlert: volumeMedian != null ? volumeMedian * RVOL_HIGH : null,
      lastSpread: last ? last.spread : null,
      lastVolume: last ? last.volume : null,
    };
  }

  // Honest liquidity-risk proxy model built strictly from existing live MT5 data.
  // Cannot predict sudden unscheduled spikes before they start (no DOM, ticks, or news feed).
  function liquidityModel(data, timeframe, nowMs) {
    const emptyMetrics = {
      spread: null, spreadAtr: null, spreadMedian: null, spreadRatio: null,
      spreadSampleCount: 0, spreadGateBlocked: false, rvol: null, sweepCount: 0,
      nearLevel: null, sessionWindows: [], flowBaseline: null,
    };
    if (!freshFeed(data)) {
      return {
        fresh: false,
        level: 'withheld',
        headline: 'Withheld — stale feed',
        flags: [],
        sweeps: [],
        metrics: emptyMetrics,
        series: [],
        seriesStats: flowSummary([], FLOW_WINDOW),
      };
    }

    const s = data.live_status || {};
    const quote = isNum(s.bid) && isNum(s.ask)
      ? {bid: num(s.bid), ask: num(s.ask), mid: (num(s.bid) + num(s.ask)) / 2,
         spread: num(s.ask) - num(s.bid)}
      : null;
    const atr = isNum(data.atr) && num(data.atr) > 0 ? num(data.atr) : null;
    const spread = quote ? quote.spread : null;
    const spreadAtr = spread != null && atr ? spread / atr : null;
    const timingStatus = typeof data.timing?.status === 'string' ? data.timing.status : '';
    const spreadGateBlocked = timingStatus.includes('SPREAD') ||
      (spread != null && atr != null && (spread <= 0 || spread > atr * SPREAD_GATE_ATR));

    // Status baseline uses M5 closed-bar flow (same timeframe as consensus gates).
    const m5Flow = sanitizeFlow(data.chart_flow);
    const m5Stats = flowSummary(m5Flow, FLOW_WINDOW);
    const isM1 = timeframe === 'M1';
    const series = isM1 ? sanitizeFlow(data.chart_m1_flow) : m5Flow;
    const seriesStats = isM1 ? flowSummary(series, FLOW_WINDOW) : m5Stats;
    const spreadMedian = m5Stats.spreadMedian;
    const spreadRatio = spread != null && spreadMedian != null && spreadMedian > 0
      ? spread / spreadMedian : null;

    const rvol = isNum(data.facts?.relative_volume) ? num(data.facts.relative_volume) : null;
    const st = data.structure;
    const sweeps = st && st.ready && Array.isArray(st.sweeps)
      ? st.sweeps.filter(x => x && (x.kind === 'sweep_high' || x.kind === 'sweep_low') &&
          isNum(x.price) && isNum(x.extreme) && typeof x.time === 'string')
        .map(x => ({
          kind: x.kind,
          direction: x.direction === 'up' || x.direction === 'down'
            ? x.direction : (x.kind === 'sweep_low' ? 'up' : 'down'),
          price: num(x.price),
          extreme: num(x.extreme),
          time: x.time,
          detail: typeof x.detail === 'string' ? x.detail : '',
        }))
      : [];

    let nearLevel = null;
    if (st && st.ready && quote && atr) {
      const candidates = [];
      if (st.swing_high && st.swing_high.confirmed === true && isNum(st.swing_high.price)) {
        const p = num(st.swing_high.price);
        candidates.push({kind: 'swing high', price: p, dist: Math.abs(p - quote.mid)});
      }
      if (st.swing_low && st.swing_low.confirmed === true && isNum(st.swing_low.price)) {
        const p = num(st.swing_low.price);
        candidates.push({kind: 'swing low', price: p, dist: Math.abs(p - quote.mid)});
      }
      candidates.sort((a, b) => a.dist - b.dist);
      if (candidates.length && candidates[0].dist <= atr * SWING_NEAR_ATR) {
        nearLevel = {
          kind: candidates[0].kind,
          price: candidates[0].price,
          distance: candidates[0].dist,
          distanceAtr: candidates[0].dist / atr,
        };
      }
    }

    const qMs = isoMs(s.quote_time_utc);
    const refMs = Number.isFinite(qMs) ? qMs : (isNum(nowMs) ? num(nowMs) : NaN);
    const sessionWindows = sessionLiquidityWindow(refMs);

    const flags = [];
    if (spreadGateBlocked) {
      flags.push({
        id: 'spread_gate',
        severity: 'high',
        label: 'Spread gate blocked',
        detail: spread != null && spread <= 0
          ? 'Live spread is zero or negative (invalid quote) — timing rule blocks trading.'
          : spread != null && atr != null
          ? `Live spread ${spread.toFixed(3)} is ${(spreadAtr || 0).toFixed(2)}× ATR (rule limit ${SPREAD_GATE_ATR.toFixed(2)}× ATR).`
          : (data.timing?.reason || 'Live spread exceeds the timing rule limit.'),
      });
    } else if (spreadAtr != null && spreadAtr >= SPREAD_WATCH_ATR) {
      flags.push({
        id: 'spread_near_limit',
        severity: 'watch',
        label: 'Spread nearing ATR limit',
        detail: `Live spread is ${spreadAtr.toFixed(2)}× ATR (limit ${SPREAD_GATE_ATR.toFixed(2)}× ATR).`,
      });
    }

    if (spreadRatio != null && spreadRatio >= SPREAD_MEDIAN_HIGH) {
      flags.push({
        id: 'spread_spike',
        severity: 'high',
        label: `Spread ${spreadRatio.toFixed(1)}× median`,
        detail: `Live spread exceeds ${SPREAD_MEDIAN_HIGH.toFixed(1)}× recent M5 median (${spreadMedian.toFixed(3)}).`,
      });
    } else if (spreadRatio != null && spreadRatio >= SPREAD_MEDIAN_WATCH) {
      flags.push({
        id: 'spread_widening',
        severity: 'watch',
        label: `Spread ${spreadRatio.toFixed(1)}× median`,
        detail: `Live spread is widening above recent M5 median (${spreadMedian.toFixed(3)}).`,
      });
    }

    if (rvol != null && rvol >= RVOL_HIGH) {
      flags.push({
        id: 'rvol_high',
        severity: 'high',
        label: `Tick vol ${rvol.toFixed(2)}×`,
        detail: 'Broker tick volume spike (≥2.0× prior 20 M5 bars) — volatility often clusters after spikes.',
      });
    } else if (rvol != null && rvol >= RVOL_WATCH) {
      flags.push({
        id: 'rvol_watch',
        severity: 'watch',
        label: `Tick vol ${rvol.toFixed(2)}×`,
        detail: 'Above-normal broker tick volume (1.5–2.0× prior 20 M5 bars).',
      });
    }

    if (sweeps.length) {
      const latest = sweeps[sweeps.length - 1];
      flags.push({
        id: 'recent_sweep',
        severity: 'watch',
        label: latest.kind === 'sweep_high' ? 'Recent high sweep' : 'Recent low sweep',
        detail: `${sweeps.length} raid${sweeps.length === 1 ? '' : 's'} completed on recent closed M5 bars (reactive, not a pre-warning).`,
      });
    }

    if (nearLevel) {
      flags.push({
        id: 'swing_near',
        severity: 'watch',
        label: `Near ${nearLevel.kind}`,
        detail: `Live mid is ${nearLevel.distanceAtr.toFixed(2)} ATR from confirmed ${nearLevel.kind} ${nearLevel.price.toFixed(2)} (potential stop cluster).`,
      });
    }

    for (const w of sessionWindows) {
      flags.push({id: w.id, severity: w.severity, label: w.label, detail: w.detail});
    }

    const highFlags = flags.filter(f => f.severity === 'high');
    const watchFlags = flags.filter(f => f.severity === 'watch');
    const level = highFlags.length ? 'high' : watchFlags.length ? 'watch' : 'ok';
    let headline = 'Normal · no elevated proxy flags';
    if (highFlags.length) {
      headline = `HIGH · ${highFlags[0].label}` + (flags.length > 1 ? ` (+${flags.length - 1} more)` : '');
    } else if (watchFlags.length) {
      headline = `WATCH · ${watchFlags[0].label}` + (watchFlags.length > 1 ? ` (+${watchFlags.length - 1} more)` : '');
    }

    return {
      fresh: true,
      level,
      headline,
      flags,
      sweeps,
      metrics: {
        spread,
        spreadAtr,
        spreadMedian,
        spreadRatio,
        spreadSampleCount: m5Stats.spreadCount,
        spreadGateBlocked,
        rvol,
        sweepCount: sweeps.length,
        nearLevel,
        sessionWindows,
        flowBaseline: spreadMedian != null ? `last ${Math.min(FLOW_WINDOW, m5Stats.spreadCount)} M5 bars` : null,
      },
      series,
      seriesStats,
    };
  }

  // Quick-test timing model: the ingredients a screen-based quick-reaction
  // idea claims to use, shown side by side with the bar-close countdown so the
  // idea can be tested and logged honestly. This is NOT a buy/sell trigger and
  // cannot know the "most profitable" moment — no closed-bar model can. It
  // never says "press buy/sell"; at most it reports that every listed
  // ingredient happens to be present right now, with the usual disclaimer
  // that entries still need confirmation and independently verified risk.
  // `liq` is a liquidityModel() result (pass the renderer's, or null to compute).
  const QUICK_TEST_SWEEP_WINDOW_MIN = 15;
  function quickTestModel(data, liq, nowMs) {
    const model = isObject(liq) ? liq : liquidityModel(data, 'M5');
    const now = isNum(nowMs) ? num(nowMs) : NaN;
    const s = (data && data.live_status) || {};
    const cd = countdown(s.last_bar_utc, now, 5);
    const fresh = freshFeed(data) && model.fresh === true && model.level !== 'withheld';
    const metrics = isObject(model.metrics) ? model.metrics : {};
    const sweeps = Array.isArray(model.sweeps) ? model.sweeps : [];
    const latest = sweeps.length ? sweeps[sweeps.length - 1] : null;
    let sideContext = null;
    let sideVote = null;
    let sweepAgeMin = null;
    if (latest) {
      if (latest.kind === 'sweep_low') { sideContext = 'buy-side'; sideVote = 'BUY'; }
      else if (latest.kind === 'sweep_high') { sideContext = 'sell-side'; sideVote = 'SELL'; }
      const closeMs = isoMs(latest.time) + 5 * 60000;
      if (Number.isFinite(closeMs) && Number.isFinite(now)) {
        sweepAgeMin = Math.round(((now - closeMs) / 60000) * 10) / 10;
      }
    }
    const indication = typeof data?.indication === 'string' ? data.indication : null;
    const votesFor = sideVote === 'BUY' ? data?.buy_votes : sideVote === 'SELL' ? data?.sell_votes : null;
    const timing = isObject(data?.timing) ? data.timing : {};
    const sweepRecent = sweepAgeMin != null && sweepAgeMin >= -1 &&
      sweepAgeMin <= QUICK_TEST_SWEEP_WINDOW_MIN;
    const checks = [
      {id: 'fresh_feed', label: 'Fresh live feed', ok: fresh},
      {id: 'level_not_high', label: 'Liquidity risk not HIGH (HIGH = thin/wide — stand aside)', ok: fresh && model.level !== 'high'},
      {id: 'sweep_recent', label: sideContext
        ? `Recent ${sideContext} sweep (≤${QUICK_TEST_SWEEP_WINDOW_MIN} min since its bar closed)`
        : 'Recent sweep (buy-side or sell-side)', ok: fresh && sweepRecent},
      {id: 'consensus_agrees', label: 'Consensus majority agrees with the sweep side',
       ok: fresh && sideVote != null && indication === sideVote && isNum(votesFor) && num(votesFor) >= 4},
      {id: 'timing_ready', label: 'Timing gate: technical checks passed (still risk-not-verified)',
       ok: fresh && timing.technical_checks_passed === true},
    ];
    // Plain-language side label for non-technical scanning: "potential
    // buy-side/sell-side reaction" says what a sweep contextually favours in
    // everyday words, without ever becoming a buy/sell instruction (the
    // render always pairs it with "not a signal").
    const potentialShort = sideContext === 'buy-side' ? 'Potential BUY-side'
      : sideContext === 'sell-side' ? 'Potential SELL-side' : 'No buy/sell potential';
    const potentialLabel = sideContext === 'buy-side'
      ? 'Potential buy-side reaction — low swept & reclaimed'
      : sideContext === 'sell-side'
        ? 'Potential sell-side reaction — high swept & rejected'
        : 'No buy/sell potential right now';
    let state;
    let headline;
    if (!fresh) {
      state = 'withheld';
      headline = 'Withheld — stale feed; no timing read';
    } else if (model.level === 'high') {
      state = 'blocked-high';
      headline = 'NO-TEST WINDOW · liquidity risk HIGH (thin/wide) — wait';
    } else if (checks.every(c => c.ok)) {
      state = 'context-present';
      headline = 'All test ingredients present right now — your hypothesis to log, not an instruction';
    } else {
      state = 'waiting';
      const missing = checks.filter(c => !c.ok).map(c => c.label);
      headline = `Waiting — missing: ${missing.join('; ')}`;
    }
    return {
      fresh, state, headline, checks,
      countdown: cd, countdownText: formatCountdown(cd),
      level: model.level || 'withheld',
      spreadGateBlocked: metrics.spreadGateBlocked === true,
      latestSweep: latest ? {
        kind: latest.kind, time: latest.time, price: latest.price,
        extreme: latest.extreme, sideContext, sideVote, ageMin: sweepAgeMin,
      } : null,
      sweepWindowMin: QUICK_TEST_SWEEP_WINDOW_MIN,
      potentialShort, potentialLabel,
      indication, votesFor: isNum(votesFor) ? num(votesFor) : null,
      timingStatus: typeof timing.status === 'string' ? timing.status : null,
    };
  }

  // Same freshness gate as ZoneVisuals.chartZones / the guide chart: overlays
  // are only visible when the authenticated live MT5 feed is live and fresh.
  function freshFeed(data) {
    const s = data && data.live_status;
    return !!(s && s.active === true && s.connected === true &&
      s.quote_fresh === true && s.market_data_stale === false);
  }

  function chartZones(data) {
    const s = data && data.live_status;
    const g = data && data.zone_guide;
    if (!freshFeed(data) || !g || !g.ok || !g.time || g.time !== s.last_bar_utc) return [];
    return (Array.isArray(g.zones) ? g.zones : []).filter(z =>
      z && (z.side === 'long' || z.side === 'short') &&
      isNum(z.lo) && isNum(z.hi) && num(z.lo) <= num(z.hi) &&
      !/invalid|burned/i.test(z.status || ''));
  }

  // Reference plan metrics relative to the live quote and last closed bar.
  // This is a live recalculation, not a tracked position or a fill.
  function planModel(data) {
    if (!freshFeed(data)) return null;
    const plan = data.levels;
    if (!isObject(plan) || (plan.side !== 'long' && plan.side !== 'short')) return null;
    if (!isNum(plan.entry) || !isNum(plan.stop)) return null;
    const entry = num(plan.entry);
    const stop = num(plan.stop);
    if (entry === stop) return null;
    const risk = Math.abs(entry - stop);
    const sign = plan.side === 'long' ? 1 : -1;
    const s = data.live_status || {};
    const mid = isNum(s.bid) && isNum(s.ask) ? (num(s.bid) + num(s.ask)) / 2 : null;
    const wide = Array.isArray(data.chart_wide) && data.chart_wide.length
      ? data.chart_wide
      : (Array.isArray(data.chart) ? data.chart : []);
    const last = wide.length ? wide[wide.length - 1] : null;
    const targets = (Array.isArray(plan.targets) ? plan.targets : []).filter(isNum).map(num);

    const tp = targets.map((price, i) => {
      const hitClosedBar = last && isNum(last.high) && isNum(last.low)
        ? (sign > 0 ? num(last.high) >= price : num(last.low) <= price)
        : false;
      const hitQuote = mid == null ? null : (sign > 0 ? mid >= price : mid <= price);
      const distance = mid == null ? null : (price - mid) * sign;  // >0 still ahead
      return {
        label: `TP${i + 1}`, price, hitClosedBar, hitQuote,
        distance, distanceR: distance == null ? null : distance / risk,
      };
    });

    const sl = {
      label: 'SL', price: stop,
      touchedClosedBar: last && isNum(last.high) && isNum(last.low)
        ? (sign > 0 ? num(last.low) <= stop : num(last.high) >= stop)
        : false,
      hitQuote: mid == null ? null : (sign > 0 ? mid <= stop : mid >= stop),
      distance: mid == null ? null : (mid - stop) * sign,  // buffer in trade direction
      distanceR: mid == null ? null : ((mid - stop) * sign) / risk,
    };

    return {
      side: plan.side, entry, stop, risk, targets, tp, sl, mid,
      status: plan.status === 'consensus' ? 'majority' : 'lean',
      slSource: plan.sl_source || null,
      tpSources: Array.isArray(plan.tp_sources) ? plan.tp_sources.slice() : [],
      rNow: mid == null ? null : ((mid - entry) * sign) / risk,
      entryGap: mid == null ? null : mid - entry,
      entryGapR: mid == null ? null : Math.abs(mid - entry) / risk,
      atr: isNum(data.atr) ? num(data.atr) : null,
    };
  }

  function overlayModel(data) {
    const fresh = freshFeed(data);
    const s = (data && data.live_status) || {};
    const quote = fresh && isNum(s.bid) && isNum(s.ask)
      ? {bid: num(s.bid), ask: num(s.ask), mid: (num(s.bid) + num(s.ask)) / 2,
         spread: num(s.ask) - num(s.bid)}
      : null;
    const st = data && data.structure;
    const ready = !!(fresh && st && st.ready);

    const events = ready ? (Array.isArray(st.events) ? st.events : [])
      .filter(e => e && (e.kind === 'bos' || e.kind === 'choch') &&
        (e.direction === 'up' || e.direction === 'down') &&
        isNum(e.level) && typeof e.time === 'string')
      .map(e => ({kind: e.kind, direction: e.direction, level: num(e.level),
                  time: e.time, displacement: e.displacement === true})) : [];

    const fvgs = ready ? (Array.isArray(st.fvgs) ? st.fvgs : [])
      .filter(g => g && (g.side === 'bullish' || g.side === 'bearish') &&
        isNum(g.lo) && isNum(g.hi) && num(g.lo) < num(g.hi))
      .map(g => ({side: g.side, lo: num(g.lo), hi: num(g.hi),
                  time: typeof g.time === 'string' ? g.time : null})) : [];

    const orderBlocks = ready ? (Array.isArray(st.order_blocks) ? st.order_blocks : [])
      .filter(b => b && (b.side === 'bullish' || b.side === 'bearish') &&
        isNum(b.low) && isNum(b.high) && num(b.low) < num(b.high))
      .map(b => ({
        side: b.side, lo: num(b.low), hi: num(b.high),
        status: typeof b.status === 'string' ? b.status : 'unknown',
        invalid: b.status === 'invalidated',
        formedAt: typeof b.formed_at === 'string' ? b.formed_at : null,
        time: typeof b.time === 'string' ? b.time : null,
        breakKind: b.break_kind || 'break',
      })) : [];

    const zones = fresh ? chartZones(data).map(z => ({
      side: z.side, kind: String(z.kind || 'zone'), lo: num(z.lo), hi: num(z.hi),
      status: z.status || '', ready: z.ready === true,
      tradeable: z.tradeable === true, guidance: z.guidance_state || null,
    })) : [];

    const swings = ready ? {
      high: st.swing_high && isNum(st.swing_high.price)
        ? {price: num(st.swing_high.price), time: st.swing_high.time || null,
           confirmed: st.swing_high.confirmed === true} : null,
      low: st.swing_low && isNum(st.swing_low.price)
        ? {price: num(st.swing_low.price), time: st.swing_low.time || null,
           confirmed: st.swing_low.confirmed === true} : null,
    } : {high: null, low: null};

    return {
      fresh,
      withheldReason: fresh ? null
        : 'Live MT5 quote or closed bars are stale/disconnected; overlays withheld.',
      quote,
      plan: planModel(data),
      zones,
      orderBlocks,
      fvgs,
      events,
      swings,
      liquidity: liquidityModel(data, 'M5'),
      structureReady: ready,
      structureState: ready ? (st.state || '') : null,
      structureTrend: ready ? (st.trend || null) : null,
    };
  }

  // Recent live-alert events that land on one of the visible chart bars.
  // Descriptive markers only: the feed is the same one shown in the alert card.
  function alertMarkers(feed, bars) {
    if (!Array.isArray(feed) || !Array.isArray(bars) || !bars.length) return [];
    const byTime = new Map();
    bars.forEach((b, i) => {
      if (b && typeof b.time === 'string') byTime.set(b.time, i);
    });
    const out = [];
    for (const e of feed) {
      if (!e || !ALERT_STYLE[e.event]) continue;
      if (!isNum(e.price) || typeof e.time !== 'string') continue;
      if (!byTime.has(e.time)) continue;
      out.push({
        index: byTime.get(e.time), time: e.time, price: num(e.price),
        event: e.event,
        side: e.side === 'long' || e.side === 'short' ? e.side : null,
        kind: typeof e.kind === 'string' ? e.kind : null,
      });
    }
    out.sort((a, b) => a.index - b.index);
    return out.length > 10 ? out.slice(out.length - 10) : out;
  }

  // A bar stamped 14:55 (open time) covers 14:55-15:00 and is closed at 15:00.
  // The next M5 bar closes at lastBar + 10 minutes (one interval for the
  // already-closed bar and one for the bar that is now forming).
  function countdown(lastBarUtc, nowMs, intervalMinutes) {
    const t = isoMs(lastBarUtc);
    const step = (intervalMinutes == null ? 5 : Number(intervalMinutes)) * 60000;
    if (!Number.isFinite(t) || !Number.isFinite(Number(nowMs)) || !(step > 0)) {
      return {ok: false, remainingSeconds: null, overdue: false,
              nextCloseUtc: null, nextCloseMs: null};
    }
    const nextCloseMs = t + 2 * step;
    const remaining = Math.ceil((nextCloseMs - Number(nowMs)) / 1000);
    return {
      ok: true, remainingSeconds: remaining, overdue: remaining <= 0,
      nextCloseUtc: new Date(nextCloseMs).toISOString().replace(/\.\d{3}Z$/, 'Z'),
      nextCloseMs,
    };
  }

  function formatCountdown(c) {
    if (!c || !c.ok || c.remainingSeconds == null) return '—';
    const r = c.remainingSeconds;
    if (r > 0) {
      const m = Math.floor(r / 60), s = r % 60;
      // A very late/stale snapshot must not render a huge misleading countdown.
      if (r > 900) return 'Waiting for a fresh closed bar';
      return `Next close in ${m}:${String(s).padStart(2, '0')}`;
    }
    const late = -r;
    if (late <= 90) return `Closed · waiting for bridge (${late}s)`;
    if (late > 900) return 'Waiting for a fresh closed bar';
    const m = Math.floor(late / 60), s = late % 60;
    return `Overdue by ${m}m ${String(s).padStart(2, '0')}s`;
  }

  // Right-axis tag collision avoidance: keep every tag inside [minY, maxY]
  // and at least `gap` pixels apart, preserving the caller's tag order.
  function layoutTags(tags, minY, maxY, gap) {
    const items = (Array.isArray(tags) ? tags : []).map(t => Object.assign({}, t));
    if (!items.length) return items;
    const g = gap == null ? 15 : gap;
    const mid = (minY + maxY) / 2;
    const order = items.map((t, i) => ({
      i, y: Number.isFinite(Number(t.y)) ? clamp(num(t.y), minY, maxY) : mid,
    }));
    order.sort((a, b) => a.y - b.y);
    const sorted = order.map(o => Object.assign({}, items[o.i], {y: o.y}));
    if (sorted.length > 1) {
      for (let i = 0; i < sorted.length; i++) {
        const low = i === 0 ? minY : sorted[i - 1].y + g;
        if (sorted[i].y < low) sorted[i].y = low;
      }
      for (let i = sorted.length - 1; i >= 0; i--) {
        const high = i === sorted.length - 1 ? maxY : sorted[i + 1].y - g;
        if (sorted[i].y > high) sorted[i].y = high;
      }
      for (let i = 0; i < sorted.length; i++) {
        const low = i === 0 ? minY : sorted[i - 1].y + g;
        if (sorted[i].y < low) sorted[i].y = low;
      }
    }
    const out = new Array(items.length);
    sorted.forEach((t, k) => { out[order[k].i] = t; });
    return out;
  }

  // ---------------------------------------------------------------- renderer

  function fitText(ctx, text, maxWidth) {
    const s = String(text == null ? '' : text);
    if (!(maxWidth > 0) || typeof ctx.measureText !== 'function') return s;
    if (ctx.measureText(s).width <= maxWidth) return s;
    let cut = s;
    while (cut.length > 1 && ctx.measureText(cut + '…').width > maxWidth) cut = cut.slice(0, -1);
    return cut + '…';
  }

  function drawPill(ctx, text, x, y, style) {
    const st = style || {};
    ctx.font = st.font || '700 9px system-ui';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    const padX = st.padX == null ? 5 : st.padX;
    const width = Math.ceil(ctx.measureText(text).width) + padX * 2;
    const height = 15;
    const align = st.align || 'left';
    const left = align === 'right' ? x - width : align === 'center' ? x - width / 2 : x;
    const top = y - height / 2;
    ctx.fillStyle = st.bg || 'rgba(10,15,21,.9)';
    ctx.fillRect(left, top, width, height);
    if (st.border) {
      ctx.strokeStyle = st.border;
      ctx.lineWidth = 1;
      ctx.strokeRect(left + 0.5, top + 0.5, width - 1, height - 1);
    }
    ctx.fillStyle = st.fg || TEXT;
    ctx.fillText(text, left + padX, y + 0.5);
    return {left, top, width, height};
  }

  // Zone tap / confirmation flash tracking (descriptive only, never a signal).
  // Flashes fire on a zone guidance lifecycle transition: approach -> trigger
  // means price tapped the zone; -> confirmed means the rejection close was
  // seen. State is remembered per zone key so the same transition is only
  // flashed once, and each flash decays over a fixed window.
  const ZONE_FLASH_MS = 4500;
  const zoneGuidanceSeen = new Map(); // zone key -> last guidance string
  const zoneFlashes = new Map();      // zone key -> {state, at}
  function zoneKey(z) {
    return `${z.side}:${z.kind || "zone"}:${num(z.lo)}-${num(z.hi)}`;
  }
  function zoneFlashUpdate(zones, now) {
    const out = new Map();
    const seen = new Set();
    for (const z of zones || []) {
      if (!z || (z.side !== "long" && z.side !== "short")) continue;
      if (!isNum(z.lo) || !isNum(z.hi)) continue;
      const key = zoneKey(z);
      seen.add(key);
      const cur = z.ready === true ? "confirmed"
        : (typeof z.guidance === "string" ? z.guidance : null);
      const last = zoneGuidanceSeen.get(key);
      if (last !== cur) {
        let state = null;
        if (cur === "trigger") state = "tapped";
        else if (cur === "confirmed") state = "confirmed";
        if (state) zoneFlashes.set(key, {state, at: now});
        zoneGuidanceSeen.set(key, cur);
      }
      const fl = zoneFlashes.get(key);
      if (fl) out.set(key, fl);
    }
    for (const [k, fl] of zoneFlashes) {
      if (now - fl.at > ZONE_FLASH_MS) zoneFlashes.delete(k);
    }
    return out;
  }
  function zoneFlashIntensity(fl, now) {
    if (!fl) return 0;
    const elapsed = now - fl.at;
    if (elapsed >= ZONE_FLASH_MS) return 0;
    const t = 1 - elapsed / ZONE_FLASH_MS;
    const pulse = 0.5 + 0.5 * Math.sin((elapsed / ZONE_FLASH_MS) * Math.PI * 5);
    return Math.max(0, Math.min(1, t * pulse));
  }

  function drawChart(ctx, spec) {
    spec = spec || {};
    const width = Math.max(1, Number(spec.width) || 0);
    const height = Math.max(1, Number(spec.height) || 0);
    const rawBars = Array.isArray(spec.bars) ? spec.bars : [];
    const bars = rawBars.filter(b => isObject(b) && isNum(b.open) && isNum(b.high) &&
      isNum(b.low) && isNum(b.close) && typeof b.time === 'string');
    const model = isObject(spec.model) ? spec.model : {};
    const show = Object.assign({plan: true, zones: true, structure: true, ob: true, alerts: true, liquidity: true},
      isObject(spec.show) ? spec.show : {});
    const digits = clamp(Number.isFinite(Number(spec.priceDigits))
      ? Math.trunc(Number(spec.priceDigits)) : 2, 0, 6);
    const fmt = v => isNum(v) ? Number(v).toFixed(digits) : '—';
    const isM1 = spec.timeframe === 'M1';
    const fresh = model.fresh === true;
    const liq = isObject(spec.liquidity) ? spec.liquidity
      : (isObject(model.liquidity) ? model.liquidity : null);
    const flowRows = fresh && show.liquidity !== false && liq && Array.isArray(liq.series)
      ? alignFlowSeries(bars, liq.series) : [];
    const hasFlow = flowRows.some(r => r && (r.volume > 0 || r.spread > 0));
    const showSub = fresh && show.liquidity !== false && hasFlow && height >= 300;

    ctx.clearRect(0, 0, width, height);
    if (!bars.length) {
      ctx.fillStyle = MUTED;
      ctx.font = '13px system-ui';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'alphabetic';
      ctx.fillText(String(spec.emptyText || 'Waiting for live MT5 closed bars…'), 18, 32);
      return null;
    }

    const pad = {l: 12, r: width < 560 ? 86 : 98, t: 16, b: 24};
    const subGap = showSub ? 14 : 0;
    const subH = showSub ? Math.round(clamp(height * 0.17, 74, 96)) : 0;
    const plotW = Math.max(20, width - pad.l - pad.r);
    const plotH = Math.max(20, height - pad.t - pad.b - subH - subGap);
    const subTop = pad.t + plotH + subGap;
    const forward = Math.min(plotW * 0.4, Math.max(72, plotW * 0.28));
    const candleAreaW = Math.max(10, plotW - forward);
    const step = candleAreaW / bars.length;
    const xEnd = pad.l + plotW;
    const xCenter = i => pad.l + i * step + step / 2;
    const candleW = Math.max(2, Math.min(10, step * 0.62));

    // Price range: candles + live quote + the reference plan when fresh.
    // Zones/OB/FVG never stretch the axis to distant levels.
    let hi = -Infinity, lo = Infinity;
    for (const b of bars) {
      hi = Math.max(hi, num(b.high));
      lo = Math.min(lo, num(b.low));
    }
    const plan = fresh && show.plan !== false && model.plan ? model.plan : null;
    const planAxis = fresh && model.plan ? model.plan : null;
    if (planAxis) {
      hi = Math.max(hi, num(planAxis.entry));
      lo = Math.min(lo, num(planAxis.entry));
      if (show.plan !== false) {
        for (const p of [plan.stop].concat(plan.targets || [])) {
          if (isNum(p)) { hi = Math.max(hi, num(p)); lo = Math.min(lo, num(p)); }
        }
      }
    }
    const showQuote = fresh && show.quote !== false;
    if (showQuote && model.quote && isNum(model.quote.mid)) {
      hi = Math.max(hi, num(model.quote.mid));
      lo = Math.min(lo, num(model.quote.mid));
    }
    if (!Number.isFinite(hi) || !Number.isFinite(lo)) return null;
    let span = hi - lo;
    if (span <= 0) span = Math.max(1e-6, Math.abs(hi) * 0.001);
    hi += span * 0.07;
    lo -= span * 0.07;
    const y = p => pad.t + (hi - num(p)) / (hi - lo) * plotH;

    const byTime = new Map();
    bars.forEach((b, i) => byTime.set(b.time, i));
    const indexForTime = t => {
      const s = String(t || '');
      if (!s) return 0;
      if (byTime.has(s)) return byTime.get(s);
      if (s <= bars[0].time) return 0;
      if (s >= bars[bars.length - 1].time) return bars.length - 1;
      let a = 0, b = bars.length - 1;
      while (a < b) {
        const m = (a + b) >> 1;
        if (bars[m].time < s) a = m + 1; else b = m;
      }
      return a;
    };

    // ---- background grid ----
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    ctx.font = '11px system-ui';
    ctx.lineWidth = 1;
    for (let k = 0; k <= 5; k++) {
      const v = hi - (hi - lo) * k / 5;
      const yy = pad.t + (hi - v) / (hi - lo) * plotH;
      ctx.strokeStyle = 'rgba(255,255,255,.06)';
      ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(xEnd, yy); ctx.stroke();
      ctx.fillStyle = MUTED;
      ctx.fillText(fmt(v), xEnd + 8, yy);
    }
    const every = Math.max(1, Math.round(90 / step));
    for (let i = every; i < bars.length; i += every) {
      const xx = xCenter(i);
      ctx.strokeStyle = 'rgba(255,255,255,.045)';
      ctx.beginPath(); ctx.moveTo(xx, pad.t); ctx.lineTo(xx, pad.t + plotH); ctx.stroke();
      if (xx < pad.l + candleAreaW - 24) {
        ctx.fillStyle = '#7f8c9d';
        ctx.font = '11px system-ui';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'alphabetic';
        ctx.fillText(String(bars[i].time).replace('T', ' ').slice(5, 16), xx, height - 6);
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        ctx.font = '11px system-ui';
      }
    }

    // ---- clipped plotting area ----
    ctx.save();
    ctx.beginPath();
    ctx.rect(pad.l, pad.t, plotW, plotH);
    ctx.clip();

    // Prior-value zones: wide price bands in the right-hand part of the chart.
    if (fresh && show.zones && Array.isArray(model.zones)) {
      const zx = pad.l + candleAreaW * 0.55;
      const zw = Math.max(1, xEnd - zx);
      const drawNow = Date.now();
      const flashes = zoneFlashUpdate(model.zones, drawNow);
      for (const z of model.zones) {
        if (!z || !isNum(z.lo) || !isNum(z.hi)) continue;
        if (num(z.hi) < lo || num(z.lo) > hi) continue;
        const top = y(Math.min(num(z.hi), hi));
        const bottom = y(Math.max(num(z.lo), lo));
        const h = Math.max(1, bottom - top);
        const rgb = z.side === 'long' ? '54,211,154' : '255,101,122';
        const flash = flashes.get(zoneKey(z));
        const intensity = flash ? zoneFlashIntensity(flash, drawNow) : 0;
        ctx.fillStyle = `rgba(${rgb},${0.12 + 0.22 * intensity})`;
        ctx.fillRect(zx, top, zw, h);
        ctx.strokeStyle = `rgba(${rgb},${0.62 + 0.35 * intensity})`;
        ctx.setLineDash([4, 4]);
        ctx.strokeRect(zx + 0.5, top + 0.5, Math.max(1, zw - 1), Math.max(1, h - 1));
        ctx.setLineDash([]);
        // Pulsing halo on the flash window: TAPPED pulses once per cycle,
        // CONFIRMED glows stronger (descriptive, never a trade signal).
        if (intensity > 0.02) {
          ctx.strokeStyle = `rgba(${rgb},${0.5 * intensity})`;
          ctx.lineWidth = 2.5;
          ctx.setLineDash([]);
          ctx.strokeRect(zx - 2, top - 2, Math.max(2, zw + 4), Math.max(2, h + 4));
          ctx.lineWidth = 1;
        }
        ctx.font = '700 11px system-ui';
        ctx.fillStyle = `rgba(${rgb},${0.95 + 0.05 * intensity})`;
        const suffix = flash ? (flash.state === 'confirmed' ? ' · CONFIRMED' : ' · TAPPED')
          : (z.ready ? ' ✓' : '');
        const label = fitText(ctx,
          `${z.side === 'long' ? 'BUY ZONE' : 'SELL ZONE'} · ${z.kind}${suffix}`,
          Math.max(22, zw - 12));
        const ly = h >= 20 ? top + 10 : Math.max(pad.t + 10, top - 5);
        ctx.fillText(label, zx + 6, ly);
      }
    }

    // Unfilled fair value gaps.
    if (fresh && show.structure && !isM1 && Array.isArray(model.fvgs)) {
      for (const g of model.fvgs) {
        if (!g || !isNum(g.lo) || !isNum(g.hi)) continue;
        if (num(g.hi) < lo || num(g.lo) > hi) continue;
        const i0 = indexForTime(g.time);
        const x0 = Math.max(pad.l, pad.l + i0 * step);
        const top = y(Math.min(num(g.hi), hi));
        const bottom = y(Math.max(num(g.lo), lo));
        const h = Math.max(1, bottom - top);
        const rgb = g.side === 'bullish' ? '54,211,154' : '255,101,122';
        ctx.fillStyle = `rgba(${rgb},.07)`;
        ctx.fillRect(x0, top, Math.max(1, xEnd - x0), h);
        ctx.strokeStyle = `rgba(${rgb},.42)`;
        ctx.setLineDash([2, 3]);
        ctx.strokeRect(x0 + 0.5, top + 0.5, Math.max(1, xEnd - x0 - 1), Math.max(1, h - 1));
        ctx.setLineDash([]);
        ctx.font = '700 11px system-ui';
        ctx.fillStyle = `rgba(${rgb},.85)`;
        const ly = h >= 20 ? top + 10 : Math.max(pad.t + 10, top - 5);
        ctx.fillText(g.side === 'bullish' ? 'FVG ▲' : 'FVG ▼', x0 + 4, ly);
      }
    }

    // Order-block candidates (descriptive, never signals).
    if (fresh && show.ob !== false && !isM1 && Array.isArray(model.orderBlocks)) {
      for (const b of model.orderBlocks) {
        if (!b || !isNum(b.lo) || !isNum(b.hi)) continue;
        if (num(b.hi) < lo || num(b.lo) > hi) continue;
        const i0 = indexForTime(b.time || b.formedAt);
        const x0 = Math.max(pad.l, pad.l + i0 * step);
        const top = y(Math.min(num(b.hi), hi));
        const bottom = y(Math.max(num(b.lo), lo));
        const h = Math.max(1, bottom - top);
        const rgb = b.side === 'bullish' ? '54,211,154' : '255,101,122';
        const invalid = b.invalid === true;
        ctx.fillStyle = `rgba(${rgb},${invalid ? '.07' : '.18'})`;
        ctx.fillRect(x0, top, Math.max(1, xEnd - x0), h);
        ctx.strokeStyle = `rgba(${rgb},${invalid ? '.35' : '.85'})`;
        ctx.lineWidth = 1.5;
        ctx.setLineDash(invalid ? [2, 4] : []);
        ctx.strokeRect(x0 + 0.5, top + 0.5, Math.max(1, xEnd - x0 - 1), Math.max(1, h - 1));
        ctx.setLineDash([]);
        ctx.lineWidth = 1;
        ctx.font = '700 11px system-ui';
        ctx.fillStyle = `rgba(${rgb},${invalid ? '.6' : '.95'})`;
        const suffix = b.status && b.status !== 'active' ? ` · ${b.status}` : '';
        const label = fitText(ctx,
          `${b.side === 'bullish' ? 'Bullish' : 'Bearish'} OB${suffix}`,
          Math.max(24, xEnd - x0 - 8));
        const ly = h >= 20 ? top + 10 : Math.max(pad.t + 10, top - 5);
        ctx.fillText(label, x0 + 4, ly);
      }
    }

    // Reference plan: risk / reward boxes in the forward area.
    if (plan) {
      const x0 = pad.l + candleAreaW;
      const yEntry = y(plan.entry);
      const yStop = y(plan.stop);
      const riskTop = Math.min(yEntry, yStop);
      const riskBot = Math.max(yEntry, yStop);
      ctx.fillStyle = 'rgba(255,101,122,.13)';
      ctx.fillRect(x0, riskTop, Math.max(1, xEnd - x0), Math.max(1, riskBot - riskTop));
      ctx.strokeStyle = 'rgba(255,101,122,.45)';
      ctx.setLineDash([5, 4]);
      ctx.strokeRect(x0 + 0.5, riskTop + 0.5, Math.max(1, xEnd - x0 - 1), Math.max(1, riskBot - riskTop - 1));
      ctx.setLineDash([]);
      const targets = (plan.targets || []).filter(isNum).map(num);
      const farthest = targets.length ? targets[targets.length - 1] : null;
      if (farthest !== null && farthest !== plan.entry) {
        const yT = y(farthest);
        const rewTop = Math.min(yEntry, yT);
        const rewBot = Math.max(yEntry, yT);
        ctx.fillStyle = 'rgba(54,211,154,.10)';
        ctx.fillRect(x0, rewTop, Math.max(1, xEnd - x0), Math.max(1, rewBot - rewTop));
        ctx.strokeStyle = 'rgba(54,211,154,.42)';
        ctx.setLineDash([5, 4]);
        ctx.strokeRect(x0 + 0.5, rewTop + 0.5, Math.max(1, xEnd - x0 - 1), Math.max(1, rewBot - rewTop - 1));
        ctx.setLineDash([]);
      }
      ctx.font = '700 12px system-ui';
      ctx.fillStyle = GOLD;
      ctx.textAlign = 'left';
      const capLines = [
        `${plan.side === 'long' ? 'BUY' : 'SELL'} reference`,
        plan.status === 'majority' ? 'majority · not approval' : 'lean only · provisional',
      ];
      const baseY = plan.side === 'long'
        ? clamp(yEntry - 30, pad.t + 16, pad.t + plotH - 16)
        : clamp(yEntry + 30, pad.t + 16, pad.t + plotH - 16);
      const capX = Math.min(x0 + 8, xEnd - 8);
      for (let k = 0; k < capLines.length; k++) {
        ctx.fillText(fitText(ctx, capLines[k], Math.max(20, xEnd - capX - 8)),
          capX, baseY + k * 14);
      }
    }

    // Candles.
    for (let i = 0; i < bars.length; i++) {
      const b = bars[i];
      const x = xCenter(i);
      const up = num(b.close) >= num(b.open);
      const color = up ? UP : DOWN;
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, y(b.high)); ctx.lineTo(x, y(b.low)); ctx.stroke();
      ctx.fillStyle = color;
      const top = y(Math.max(num(b.open), num(b.close)));
      const bottom = y(Math.min(num(b.open), num(b.close)));
      ctx.fillRect(x - candleW / 2, top, candleW, Math.max(1.5, bottom - top));
    }

    // Plan level lines.
    if (plan) {
      const line = (price, color, dash, alpha) => {
        if (!isNum(price)) return;
        const yy = y(price);
        ctx.strokeStyle = color;
        ctx.globalAlpha = alpha;
        ctx.lineWidth = 1;
        ctx.setLineDash(dash);
        ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(xEnd, yy); ctx.stroke();
        ctx.setLineDash([]);
        ctx.globalAlpha = 1;
      };
      line(plan.stop, DOWN, [5, 4], 0.7);
      (plan.targets || []).forEach(p => line(p, UP, [3, 4], 0.72));
      line(plan.entry, GOLD, [7, 3], 0.8);
    }
    if (showQuote && model.quote && isNum(model.quote.mid)) {
      const yy = y(model.quote.mid);
      ctx.strokeStyle = BLUE;
      ctx.globalAlpha = 0.6;
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 4]);
      ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(xEnd, yy); ctx.stroke();
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;
    }

    // Structure: BOS/CHoCH levels and the last confirmed swings.
    if (fresh && show.structure && !isM1) {
      const events = Array.isArray(model.events) ? model.events : [];
      for (const e of events) {
        if (!e || !isNum(e.level)) continue;
        if (num(e.level) < lo || num(e.level) > hi) continue;
        const i0 = indexForTime(e.time);
        const x0 = Math.max(pad.l, pad.l + i0 * step + step / 2);
        const yy = y(e.level);
        const up = e.direction === 'up';
        ctx.strokeStyle = up ? 'rgba(54,211,154,.55)' : 'rgba(255,101,122,.55)';
        ctx.setLineDash([2, 3]);
        ctx.beginPath(); ctx.moveTo(x0, yy); ctx.lineTo(xEnd, yy); ctx.stroke();
        ctx.setLineDash([]);
        ctx.font = '700 11px system-ui';
        ctx.fillStyle = up ? 'rgba(54,211,154,.9)' : 'rgba(255,101,122,.9)';
        const label = fitText(ctx,
          `${e.kind === 'choch' ? 'CHoCH' : 'BOS'} ${up ? '▲' : '▼'} ${fmt(e.level)}`,
          Math.max(30, xEnd - x0 - 6));
        ctx.fillText(label, x0 + 4, clamp(yy - 7, pad.t + 9, pad.t + plotH - 9));
      }
      const swings = model.swings || {};
      for (const pair of [['high', 'Swing high'], ['low', 'Swing low']]) {
        const s = swings[pair[0]];
        if (!s || !isNum(s.price)) continue;
        if (num(s.price) < lo || num(s.price) > hi) continue;
        const yy = y(s.price);
        ctx.strokeStyle = 'rgba(147,161,178,.32)';
        ctx.setLineDash([1, 4]);
        ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(xEnd, yy); ctx.stroke();
        ctx.setLineDash([]);
        ctx.font = '700 11px system-ui';
        ctx.fillStyle = 'rgba(147,161,178,.75)';
        ctx.fillText(fitText(ctx, `${pair[1]} ${fmt(s.price)}`, 140),
          pad.l + 4, clamp(yy + 8, pad.t + 9, pad.t + plotH - 9));
      }
    }

    // "TP HIT"-style badges on the latest closed bar (factual, not a fill).
    if (plan) {
      for (const t of plan.tp || []) {
        if (!t || t.hitClosedBar !== true || !isNum(t.price)) continue;
        const yy = clamp(y(t.price) - 12, pad.t + 9, pad.t + plotH - 9);
        drawPill(ctx, `${t.label} HIT · last closed bar`, xEnd - 6, yy,
          {align: 'right', bg: 'rgba(8,36,25,.92)', fg: UP, border: UP});
      }
      if (plan.sl && plan.sl.touchedClosedBar === true) {
        const yy = clamp(y(plan.stop) + (plan.side === 'long' ? 12 : -12),
          pad.t + 9, pad.t + plotH - 9);
        drawPill(ctx, 'SL touched · last closed bar', xEnd - 6, yy,
          {align: 'right', bg: 'rgba(44,13,20,.92)', fg: DOWN, border: DOWN});
      }
    }

    // Recent live-alert markers on their closed M5 bars (resolved by timestamp
    // when available so markers never shift if the caller passes a wider slice).
    if (fresh && show.alerts && !isM1 && Array.isArray(spec.alertMarks)) {
      const indexByTime = new Map();
      bars.forEach((b, i) => {
        if (b && typeof b.time === 'string') indexByTime.set(b.time, i);
      });
      for (const a of spec.alertMarks) {
        if (!a) continue;
        const idx = (typeof a.time === 'string' && indexByTime.has(a.time))
          ? indexByTime.get(a.time)
          : (typeof a.time === 'string' ? -1 : a.index);
        if (!Number.isInteger(idx) || idx < 0 || idx >= bars.length) continue;
        if (!isNum(a.price) || num(a.price) < lo || num(a.price) > hi) continue;
        const style = ALERT_STYLE[a.event] || {label: String(a.event || 'ALERT'), color: GOLD};
        const x = xCenter(idx);
        const yy = y(a.price);
        ctx.fillStyle = style.color;
        ctx.beginPath();
        if (typeof ctx.arc === 'function') ctx.arc(x, yy, 3.2, 0, Math.PI * 2);
        ctx.fill();
        const ly = clamp(yy - 15, pad.t + 9, pad.t + plotH - 9);
        drawPill(ctx, style.label, x, ly,
          {align: 'center', bg: 'rgba(9,13,19,.88)', fg: style.color, border: style.color});
      }
    }

    // Recent closed-bar liquidity sweeps (reactive raid markers, M5 only).
    if (fresh && show.liquidity !== false && !isM1 && liq && Array.isArray(liq.sweeps)) {
      for (const sw of liq.sweeps) {
        if (!sw || typeof sw.time !== 'string' || !byTime.has(sw.time)) continue;
        const idx = byTime.get(sw.time);
        const px = isNum(sw.extreme) ? num(sw.extreme) : num(sw.price);
        if (!Number.isFinite(px) || px < lo || px > hi) continue;
        const x = xCenter(idx);
        const yy = y(px);
        const highRaid = sw.kind === 'sweep_high';
        ctx.strokeStyle = CYAN;
        ctx.lineWidth = 1.25;
        ctx.beginPath();
        if (typeof ctx.arc === 'function') ctx.arc(x, yy, 4.2, 0, Math.PI * 2);
        ctx.stroke();
        const ly = clamp(yy + (highRaid ? -15 : 15), pad.t + 9, pad.t + plotH - 9);
        drawPill(ctx, highRaid ? 'SWEEP ▼' : 'SWEEP ▲', x, ly,
          {align: 'center', bg: 'rgba(9,24,32,.92)', fg: CYAN, border: CYAN});
      }
    }
    ctx.restore();

    // ---- lower tick-volume & bar-spread sub-pane ----
    if (showSub) {
      const stats = liq.seriesStats || flowSummary(liq.series, FLOW_WINDOW);
      const maxVol = Math.max(0, ...flowRows.map(r => (r && r.volume > 0 ? r.volume : 0)));
      const spreads = flowRows.map(r => (r && r.spread > 0 ? r.spread : 0)).filter(v => v > 0);
      const spreadAlert = stats.spreadAlert;
      const volAlert = stats.volumeAlert;
      const maxSpread = Math.max(
        spreadAlert != null ? spreadAlert * 1.15 : 0,
        ...spreads
      );
      const spreadTop = maxSpread > 0 ? maxSpread * 1.08 : 0;

      ctx.strokeStyle = 'rgba(255,255,255,.08)';
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(pad.l, subTop); ctx.lineTo(xEnd, subTop); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(pad.l, subTop + subH); ctx.lineTo(xEnd, subTop + subH); ctx.stroke();

      ctx.save();
      ctx.beginPath();
      ctx.rect(pad.l, subTop, plotW, subH);
      ctx.clip();

      // Tick-volume histogram bars aligned under each candle.
      if (maxVol > 0) {
        const bw = Math.max(1.5, candleW * 0.85);
        for (let i = 0; i < bars.length; i++) {
          const r = flowRows[i];
          if (!r || !(r.volume > 0)) continue;
          const bh = Math.max(1, (r.volume / maxVol) * (subH - 16));
          const up = num(bars[i].close) >= num(bars[i].open);
          const spike = volAlert != null && r.volume >= volAlert;
          ctx.fillStyle = spike
            ? 'rgba(240,180,41,.78)'
            : (up ? 'rgba(54,211,154,.24)' : 'rgba(255,101,122,.24)');
          ctx.fillRect(xCenter(i) - bw / 2, subTop + subH - bh, bw, bh);
        }
      }

      // 2× median spread reference line when enough history exists.
      if (spreadTop > 0 && spreadAlert != null && spreadAlert > 0) {
        const yAlert = subTop + subH - (spreadAlert / spreadTop) * (subH - 16);
        ctx.strokeStyle = 'rgba(255,101,122,.48)';
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath(); ctx.moveTo(pad.l, yAlert); ctx.lineTo(xEnd, yAlert); ctx.stroke();
        ctx.setLineDash([]);
      }

      // Bar spread line (cyan) with red highlight dots on 2× median spikes.
      if (spreadTop > 0 && spreads.length) {
        ctx.strokeStyle = CYAN;
        ctx.lineWidth = 1.25;
        ctx.beginPath();
        let started = false;
        for (let i = 0; i < bars.length; i++) {
          const r = flowRows[i];
          if (!r || !(r.spread > 0)) { started = false; continue; }
          const x = xCenter(i);
          const sy = subTop + subH - (r.spread / spreadTop) * (subH - 16);
          if (!started) { ctx.moveTo(x, sy); started = true; }
          else ctx.lineTo(x, sy);
        }
        ctx.stroke();

        if (spreadAlert != null) {
          for (let i = 0; i < bars.length; i++) {
            const r = flowRows[i];
            if (!r || r.spread < spreadAlert) continue;
            const x = xCenter(i);
            const sy = subTop + subH - (r.spread / spreadTop) * (subH - 16);
            ctx.fillStyle = DOWN;
            ctx.beginPath();
            if (typeof ctx.arc === 'function') ctx.arc(x, sy, 2.4, 0, Math.PI * 2);
            ctx.fill();
          }
        }
      }

      ctx.font = '700 10px system-ui';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      ctx.fillStyle = MUTED;
      const parts = ['Tick vol (bars) · Spread (line)'];
      if (stats.spreadMedian != null) parts.push(`med $${fmt(stats.spreadMedian)}`);
      if (spreadAlert != null) parts.push(`2× $${fmt(spreadAlert)}`);
      ctx.fillText(fitText(ctx, parts.join(' · '), Math.max(40, plotW - 12)), pad.l + 4, subTop + 3);
      ctx.restore();

      ctx.font = '10px system-ui';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      if (spreadTop > 0) {
        ctx.fillStyle = CYAN;
        ctx.fillText(`$${fmt(spreadTop)}`, xEnd + 8, subTop + 9);
      }
      if (maxVol > 0) {
        ctx.fillStyle = MUTED;
        ctx.fillText(`vol ${Math.round(maxVol)}`, xEnd + 8, subTop + subH - 8);
      }
    }

    // ---- right-axis tags ----
    let hoverPrice = null;
    const hv = spec.hover;
    const hovering = isObject(hv) && isNum(hv.x) && isNum(hv.y) &&
      num(hv.x) >= pad.l && num(hv.x) <= xEnd &&
      num(hv.y) >= pad.t && num(hv.y) <= pad.t + plotH;
    if (hovering) hoverPrice = hi - (num(hv.y) - pad.t) / plotH * (hi - lo);

    const tags = [];
    if (plan) {
      tags.push({price: plan.entry, text: `ENTRY ${fmt(plan.entry)}`, color: GOLD});
      tags.push({price: plan.stop, text: `SL ${fmt(plan.stop)}`, color: DOWN});
      (plan.targets || []).forEach((p, i) => {
        if (isNum(p)) tags.push({price: p, text: `TP${i + 1} ${fmt(p)}`, color: UP});
      });
    }
    if (showQuote && model.quote && isNum(model.quote.mid)) {
      tags.push({price: model.quote.mid, text: `MID ${fmt(model.quote.mid)}`, color: BLUE});
    }
    if (hoverPrice !== null) tags.push({price: hoverPrice, text: fmt(hoverPrice), color: '#cbd5e1'});
    const placed = layoutTags(tags.map(t => Object.assign({}, t, {y: y(t.price)})),
      pad.t + 9, pad.t + plotH - 9, 17);
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    for (const t of placed) {
      const tx = xEnd + 4;
      const tw = width - tx - 4;
      if (tw < 20) continue;
      ctx.fillStyle = 'rgba(10,15,21,.94)';
      ctx.fillRect(tx, t.y - 9, tw, 18);
      ctx.font = '700 11px system-ui';
      ctx.fillStyle = t.color;
      ctx.fillText(fitText(ctx, t.text, tw - 8), tx + 4, t.y + 0.5);
      const trueY = y(t.price);
      ctx.fillStyle = t.color;
      ctx.fillRect(xEnd - 2, trueY - 1, 4, 2);
    }

    // ---- hover crosshair + OHLC readout ----
    if (hoverPrice !== null) {
      const hx = num(hv.x), hy = num(hv.y);
      const i = clamp(Math.floor((hx - pad.l) / step), 0, bars.length - 1);
      const xsnap = xCenter(i);
      const flowBar = showSub ? flowRows[i] : null;
      ctx.save();
      ctx.beginPath();
      ctx.rect(pad.l, pad.t, plotW, showSub ? subTop + subH - pad.t : plotH);
      ctx.clip();
      ctx.strokeStyle = 'rgba(232,237,244,.35)';
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(xsnap, pad.t); ctx.lineTo(xsnap, showSub ? subTop + subH : pad.t + plotH); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(pad.l, hy); ctx.lineTo(xEnd, hy); ctx.stroke();
      ctx.setLineDash([]);
      const b = bars[i];
      const lines = [
        `${String(b.time).replace('T', ' ').slice(0, 16)} UTC`,
        `O ${fmt(b.open)}  H ${fmt(b.high)}`,
        `L ${fmt(b.low)}  C ${fmt(b.close)}`,
      ];
      if (flowBar) {
        lines.push(`Vol ${Math.round(flowBar.volume)}  Sprd $${fmt(flowBar.spread)}`);
      }
      const bx = pad.l + 10, by = pad.t + 10, bw = 210, bh = lines.length > 3 ? 76 : 62;
      ctx.fillStyle = 'rgba(8,12,17,.93)';
      ctx.fillRect(bx, by, bw, bh);
      ctx.strokeStyle = LINE;
      ctx.strokeRect(bx + 0.5, by + 0.5, bw - 1, bh - 1);
      ctx.font = '11px system-ui';
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'left';
      ctx.fillStyle = TEXT;
      ctx.fillText(lines[0], bx + 10, by + 13);
      ctx.fillStyle = MUTED;
      ctx.fillText(lines[1], bx + 10, by + 29);
      ctx.fillText(lines[2], bx + 10, by + 45);
      if (lines[3]) {
        ctx.fillStyle = CYAN;
        ctx.fillText(lines[3], bx + 10, by + 61);
      }
      ctx.restore();
    }

    return {pad, plotW, plotH, subTop, subH, hi, lo, step, candleAreaW, forward, xEnd};
  }

  return {
    freshFeed, chartZones, planModel, overlayModel, alertMarkers,
    median, sessionLiquidityWindow, alignFlowSeries, flowSummary, liquidityModel,
    countdown, formatCountdown, layoutTags, drawChart, quickTestModel,
    zoneKey, zoneFlashUpdate, zoneFlashIntensity, zoneFlashMs: ZONE_FLASH_MS,
  };
});
