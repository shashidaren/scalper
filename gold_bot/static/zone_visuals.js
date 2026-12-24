/* Pure helpers shared by the live dashboard and tests. No trade execution. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.ZoneVisuals = factory();
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  function chartZones(data) {
    const s = data?.live_status, g = data?.zone_guide;
    if (s?.active !== true || s?.connected !== true || s?.quote_fresh !== true || s?.market_data_stale !== false || !g?.ok || !g.time || g.time !== s.last_bar_utc) return [];
    return (Array.isArray(g.zones) ? g.zones : []).filter(z =>
      (z.side === 'long' || z.side === 'short') && Number.isFinite(z.lo) && Number.isFinite(z.hi) && z.lo <= z.hi &&
      !/invalid|burned/i.test(z.status || ''));
  }

  function summary(data) {
    const s = data?.live_status, t = data?.timing, g = data?.zone_guide;
    if (s?.active !== true || s?.connected !== true || s?.quote_fresh !== true || s?.market_data_stale !== false) {
      return {state: 'wait', title: 'WAIT · LIVE FEED', reason: 'Fresh MT5 bars and quote are required.'};
    }
    if (!g?.ok) return {state: 'wait', title: 'WAIT · ZONE GUIDE', reason: g?.reason || 'Waiting for complete live session history.'};
    if (!g.time || g.time !== s.last_bar_utc || !Array.isArray(g.nofly))
      return {state: 'wait', title: 'WAIT · ZONE GUIDE', reason: 'Zone information is incomplete or not from the latest closed bar.'};
    if (g.mode === 'wait' || g.mode === 'pre-market')
      return {state: 'wait', title: 'WAIT · SESSION', reason: 'Wait for the RTH open and required confirmation.'};
    const technicalPass = t?.technical_checks_passed === true &&
      t?.status === 'WAIT — RISK NOT VERIFIED';
    if (!technicalPass) {
      return {state: 'wait', title: 'WAIT · CONSENSUS', reason: t?.reason || 'Waiting for technical checks.'};
    }
    const side = t.side === 'BUY' ? 'long' : 'short';
    if (t.side !== (side === 'long' ? 'BUY' : 'SELL') ||
        (data?.indication && data.indication !== t.side))
      return {state: 'wait', title: 'WAIT · DIRECTION', reason: 'Consensus direction is unavailable or inconsistent.'};
    if (Array.isArray(g.nofly) && g.nofly.length)
      return {state: 'wait', title: 'WAIT · NO-FLY ZONE', reason: 'Price is near a point of control; stand aside.'};
    const zones = chartZones(data);
    const confirmed = zones.filter(z => z.side === side && z.ready === true && z.tradeable === true);
    if (!confirmed.length) {
      const opposite = zones.some(z => z.side !== side && z.ready === true && z.tradeable === true);
      return {state: 'wait', title: 'WAIT · ZONE CONFIRMATION', reason: opposite
        ? 'The observed zone rejection is opposite to the consensus direction.'
        : `No tradeable ${side === 'long' ? 'buy' : 'sell'} zone has a confirmed rejection on the latest closed 5-minute bar.`};
    }
    const quote = side === 'long' ? s.ask : s.bid;
    if (!Number.isFinite(quote) || quote <= 0)
      return {state: 'wait', title: 'WAIT · LIVE QUOTE', reason: 'A valid executable-side quote is unavailable.'};
    const inZone = confirmed.find(z => quote >= z.lo && quote <= z.hi);
    if (!inZone) return {state: 'wait', title: 'WAIT · PRICE OUTSIDE ZONE', reason: 'The current executable-side quote is outside the confirmed zone; do not chase.'};
    if (g.risk_verified !== true)
      return {state: 'wait', title: 'WAIT · RISK NOT VERIFIED', reason: 'Technical conditions align, but account balance, broker contract and position sizing have not been verified. Do not use the model size as an order size.'};
    return {state: 'aligned', title: 'CHECKLISTS ALIGNED · ' + (side === 'long' ? 'BUY' : 'SELL'),
      reason: 'Consensus and a same-side zone rejection agree, with the current quote inside the zone. Review spread, stop and actual-fill risk; this is not an order or guarantee.'};
  }
  // Structure events (BOS / CHoCH) drawn on the visible chart. Levels older
  // than the visible window are dropped; they are labels, not orders.
  function structureMarks(data) {
    const s = data?.live_status, st = data?.structure, chart = data?.chart;
    if (s?.active !== true || s?.connected !== true || !st?.ready) return [];
    if (!Array.isArray(chart) || !chart.length) return [];
    const first = String(chart[0].time || '');
    return (Array.isArray(st.events) ? st.events : []).filter(e =>
      Number.isFinite(e.level) && typeof e.kind === 'string' && String(e.time || '') >= first);
  }

  function _priceDigits(pointSize) {
    const point = Number(pointSize || 0.01);
    if (!Number.isFinite(point) || point <= 0) return 2;
    const text = point.toFixed(8).replace(/0+$/, '').replace(/\.$/, '');
    return Math.max(0, Math.min(6, (text.split('.')[1] || '').length));
  }

  function _fmtPrice(v, digits = 2) {
    return Number.isFinite(v) ? Number(v).toFixed(digits) : '—';
  }

  function _structureStage(data) {
    const st = data?.structure;
    const digits = _priceDigits(data?.live_status?.point_size);
    if (!st || !st.ready) {
      return {id: 'structure', label: '1. Market structure', state: 'off',
        headline: 'Waiting for swings',
        detail: st?.reason || 'Needs enough closed bars to confirm swing highs/lows.'};
    }
    const last = st.last_event;
    let headline;
    if (last && last.kind === 'choch') headline = `CHoCH ${last.direction === 'up' ? 'up' : 'down'} @ ${_fmtPrice(last.level, digits)}`;
    else if (last && last.kind === 'bos') headline = `BOS ${last.direction === 'up' ? 'up' : 'down'} @ ${_fmtPrice(last.level, digits)}`;
    else if (st.trend === 'bullish') headline = 'Bullish sequence (HH/HL)';
    else if (st.trend === 'bearish') headline = 'Bearish sequence (LH/LL)';
    else headline = 'Ranging / mixed sequence';

    let state = 'warn';
    if (!st.choppy && (st.trend === 'bullish' || st.trend === 'bearish')) state = 'ok';
    if (st.choppy) state = 'warn';
    if (!last && st.trend === 'ranging') state = 'warn';

    const parts = [st.state];
    if (last) parts.push(last.displacement ? 'displacement confirmed' : 'small body (weak displacement)');
    if (st.choppy) parts.push('choppy: recent breaks flip direction');
    const sweeps = Array.isArray(st.sweeps) ? st.sweeps.length : 0;
    const fvgs = Array.isArray(st.fvgs) ? st.fvgs.length : 0;
    const extras = [];
    if (sweeps) extras.push(`${sweeps} liquidity sweep${sweeps === 1 ? '' : 's'}`);
    if (fvgs) extras.push(`${fvgs} open FVG${fvgs === 1 ? '' : 's'}`);
    if (extras.length) parts.push(extras.join(', '));
    parts.push('chart context / level anchor');
    return {id: 'structure', label: '1. Market structure', state, headline, detail: parts.join(' · '),
      bias: st.vote === 'BUY' ? 'bullish' : st.vote === 'SELL' ? 'bearish' : 'neutral'};
  }

  function _zoneStage(data) {
    const s = data?.live_status, g = data?.zone_guide, t = data?.timing;
    const digits = _priceDigits(s?.point_size);
    const liveOk = s?.active === true && s?.connected === true && s?.quote_fresh === true && s?.market_data_stale === false;
    if (!liveOk) return {id: 'zone', label: '2. Zone / location', state: 'off', headline: 'Feed not ready', detail: 'Needs fresh MT5 bars and quote.'};
    if (!g?.ok) return {id: 'zone', label: '2. Zone / location', state: 'off', headline: 'Zones unavailable', detail: g?.reason || 'Waiting for complete session history.'};
    if (g.mode === 'wait' || g.mode === 'pre-market') return {id: 'zone', label: '2. Zone / location', state: 'warn', headline: 'Session not ready', detail: 'Wait for the RTH open / confirmation window.'};

    const nofly = Array.isArray(g.nofly) && g.nofly.length > 0;
    const side = t?.side === 'BUY' ? 'long'
      : t?.side === 'SELL' ? 'short'
      : (data?.indication === 'BUY' ? 'long' : data?.indication === 'SELL' ? 'short' : null);
    const zones = chartZones(data);
    const relevant = side ? zones.filter(z => z.side === side) : zones;
    const confirmed = relevant.filter(z => z.ready === true && z.tradeable === true);
    const readyAny = relevant.filter(z => z.ready === true);
    const approaching = relevant.filter(z => z.guidance_state === 'approach' || z.guidance_state === 'trigger');
    const quote = side === 'long' ? s.ask : side === 'short' ? s.bid
      : (Number.isFinite(s.bid) && Number.isFinite(s.ask) ? (s.bid + s.ask) / 2 : null);
    const inConfirmed = Number.isFinite(quote) ? confirmed.find(z => quote >= z.lo && quote <= z.hi) : null;
    const inReady = Number.isFinite(quote) ? readyAny.find(z => quote >= z.lo && quote <= z.hi) : null;

    if (nofly) {
      return {id: 'zone', label: '2. Zone / location', state: 'warn', headline: 'In no-fly zone',
        detail: `Price near POC / no-fly area (${g.nofly.join('; ')}). Stand aside.`, side};
    }
    if (inConfirmed) {
      const zSide = inConfirmed.side === 'long' ? 'buy' : 'sell';
      return {id: 'zone', label: '2. Zone / location', state: 'ok',
        headline: `Inside ${zSide} zone`,
        detail: `${inConfirmed.kind} ${_fmtPrice(inConfirmed.lo, digits)}–${_fmtPrice(inConfirmed.hi, digits)} · rejection confirmed on last closed bar.`, side};
    }
    if (inReady) {
      const zSide = inReady.side === 'long' ? 'Buy' : 'Sell';
      return {id: 'zone', label: '2. Zone / location', state: 'warn',
        headline: `${zSide} zone confirmed (sizing blocked)`,
        detail: `${inReady.kind} ${_fmtPrice(inReady.lo, digits)}–${_fmtPrice(inReady.hi, digits)} · quote is inside the zone, but the model sizing filter blocked it.`, side};
    }
    if (confirmed.length) {
      return {id: 'zone', label: '2. Zone / location', state: 'warn',
        headline: 'Confirmed zone, price outside',
        detail: `${confirmed[0].kind} ${_fmtPrice(confirmed[0].lo, digits)}–${_fmtPrice(confirmed[0].hi, digits)} confirmed; wait for price to return to zone.`, side};
    }
    if (approaching.length) {
      const z = approaching[0];
      return {id: 'zone', label: '2. Zone / location', state: 'warn', headline: 'Approaching zone',
        detail: `${z.kind} ${_fmtPrice(z.lo, digits)}–${_fmtPrice(z.hi, digits)} · ${z.guidance_state === 'trigger' ? 'price in zone, waiting for rejection' : 'waiting for touch/rejection'}.`, side};
    }
    if (relevant.length) {
      const z = relevant[0];
      return {id: 'zone', label: '2. Zone / location', state: 'warn', headline: 'Zone identified',
        detail: `${z.kind} ${_fmtPrice(z.lo, digits)}–${_fmtPrice(z.hi, digits)} · ${z.action || 'no rejection confirmation yet'}.`, side};
    }
    if (zones.length) {
      return {id: 'zone', label: '2. Zone / location', state: 'off', headline: 'Opposite-side zones only',
        detail: 'Prior-value zones exist, but not on the current consensus side.', side};
    }
    return {id: 'zone', label: '2. Zone / location', state: 'off', headline: 'No active zone',
      detail: 'No valid prior-value zone is active right now.', side};
  }

  function _confirmationStage(data) {
    const t = data?.timing;
    const ready = data?.ready === true;
    const status = t?.status || '';
    if (!ready) {
      return {id: 'confirm', label: '3. Entry confirmation', state: 'off',
        headline: 'Waiting for analysis',
        detail: t?.reason || data?.reason || 'Needs enough closed bars for a stable read.'};
    }
    if (t?.technical_checks_passed === true) {
      const side = t.side === 'BUY' ? 'BUY' : 'SELL';
      return {id: 'confirm', label: '3. Technical checks', state: 'warn',
        headline: `${side} checks passed · not trade approval`,
        detail: t?.reason || 'Technical checks passed; account-level risk is not verified.'};
    }
    if (status.indexOf('CONFIRMATION') !== -1) {
      return {id: 'confirm', label: '3. Entry confirmation', state: 'warn',
        headline: 'Awaiting candle confirmation',
        detail: t?.reason || 'Majority exists but the last closed M5 candle did not confirm.'};
    }
    if (status.indexOf('WAIT FOR ALIGNMENT') !== -1 || status === 'WAIT') {
      return {id: 'confirm', label: '3. Entry confirmation', state: 'warn',
        headline: 'No clear trigger',
        detail: t?.reason || 'No 4-of-7 majority yet.'};
    }
    if (status.indexOf('EXTENDED') !== -1) {
      return {id: 'confirm', label: '3. Entry confirmation', state: 'warn',
        headline: 'Extended — no chase',
        detail: t?.reason || 'Price is too far from VWAP; wait for a pullback.'};
    }
    if (status.indexOf('CONFLICT') !== -1) {
      return {id: 'confirm', label: '3. Entry confirmation', state: 'warn',
        headline: 'Higher-TF conflict',
        detail: t?.reason || 'M5 signal conflicts with H1 trend.'};
    }
    if (status.indexOf('SPREAD') !== -1) {
      return {id: 'confirm', label: '3. Entry confirmation', state: 'warn',
        headline: 'Spread gate blocked',
        detail: t?.reason || 'Spread is too wide for the current ATR.'};
    }
    if (status.indexOf('HISTORY') !== -1) {
      return {id: 'confirm', label: '3. Entry confirmation', state: 'off',
        headline: 'Waiting for H1 history',
        detail: t?.reason || 'Completed 1H context is unavailable.'};
    }
    if (status === 'NO TRADE' || status.indexOf('NO TRADE') !== -1) {
      return {id: 'confirm', label: '3. Entry confirmation', state: 'bad',
        headline: 'No trade',
        detail: t?.reason || 'Entry conditions are not met.'};
    }
    return {id: 'confirm', label: '3. Entry confirmation', state: 'warn',
      headline: status || 'Waiting',
      detail: t?.reason || 'Waiting for a confirmed setup.'};
  }

  function _riskStage(data) {
    const s = data?.live_status || {};
    const g = data?.zone_guide || {};
    const t = data?.timing || {};
    if (!s.configured) {
      return {id: 'risk', label: '4. MT5 / risk gate', state: 'off',
        headline: 'Bridge not configured',
        detail: 'Set up the MT5 bridge to receive live data. Read-only; no orders are placed.'};
    }
    if (!s.active || !s.connected) {
      const disconnected = s.active && !s.connected;
      return {id: 'risk', label: '4. MT5 / risk gate', state: disconnected ? 'bad' : 'off',
        headline: disconnected ? 'Disconnected' : 'Waiting for MT5',
        detail: s.hint || 'Live MT5 feed is not connected. No orders are placed.'};
    }
    if (!s.quote_fresh || s.market_data_stale) {
      return {id: 'risk', label: '4. MT5 / risk gate', state: 'bad',
        headline: 'Stale data',
        detail: 'Quote or closed bars are stale. Stand aside until fresh MT5 data arrives.'};
    }
    // Feed is live. Check risk/spread readiness.
    const spreadWide = typeof t?.status === 'string' && t.status.indexOf('SPREAD') !== -1;
    const riskVerified = g.risk_verified === true;
    if (spreadWide) {
      return {id: 'risk', label: '4. MT5 / risk gate', state: 'warn',
        headline: 'Spread too wide',
        detail: t?.reason || 'Current spread is too wide versus ATR. Read-only; no orders are placed.'};
    }
    if (!riskVerified) {
      return {id: 'risk', label: '4. MT5 / risk gate', state: 'warn',
        headline: 'Feed live · risk unverified',
        detail: 'MT5 connected and data fresh. Account/broker sizing is NOT verified — do not use model size as an order size.'};
    }
    return {id: 'risk', label: '4. MT5 / risk gate', state: 'ok',
      headline: 'Feed live · risk verified',
      detail: 'MT5 connected, data fresh, risk model verified. Read-only dashboard — no orders are placed automatically.'};
  }

  // SMC pipeline gauge: maps the bot's real state onto the 4-stage
  // structure -> zone -> confirmation -> risk/execution checklist shown in
  // the SMC architecture diagram. Descriptive only; never an order.
  function pipeline(data) {
    const stages = [_structureStage(data), _zoneStage(data), _confirmationStage(data), _riskStage(data)];
    const readyCount = stages.filter(x => x.state === 'ok').length;
    const side = stages[1] && stages[1].side ? stages[1].side : null;
    return {stages, readyCount, side};
  }

  // CHoCH reversal lifecycle: a pure view model for the dashboard card. It
  // describes the read-only state machine (IDLE -> POI -> SWEPT -> CHoCH ->
  // RETEST) and never derives a trade, a size, or an order.
  const CHOCH_STEPS = [
    {key: 'IDLE', label: '1 · Idle'},
    {key: 'POI_TOUCHED', label: '2 · POI touched'},
    {key: 'SWEPT', label: '3 · Swept'},
    {key: 'CHOCH_CONFIRMED', label: '4 · CHoCH confirmed'},
    {key: 'RETEST_ZONE', label: '5 · Retest'},
  ];
  const CHOCH_CHECK_NAMES = {
    location: 'Location: after the sweep, at the POI',
    right_level: 'Right level: the external swing that made the last high/low',
    body_close: 'Body close beyond that level (not a wick)',
    displacement: 'Force: body ≥ displacement × ATR, or a fresh FVG',
  };

  function chochModel(data) {
    const c = data && data.choch;
    const digits = _priceDigits(data?.live_status?.point_size);
    const fmt = v => _fmtPrice(v, digits);
    const steps = CHOCH_STEPS.map(step => ({...step, done: false, current: false}));
    const base = {steps, checks: [], targets: [], missing: [], plan: null,
                  side: null, tone: 'NEUTRAL', alerts: null, alertText: '',
                  alertable: false, hint: '', price: fmt, headline: '', detail: ''};
    if (!c || typeof c.state !== 'string') {
      return {...base, state: 'off', step: -1, label: 'UNAVAILABLE',
        headline: 'CHoCH module not reporting',
        detail: 'The server did not include a CHoCH block; nothing is armed.'};
    }
    const state = c.state;
    const side = c.side === 'long' ? 'long' : c.side === 'short' ? 'short' : null;
    const terminal = state === 'INVALIDATED' || state === 'EXPIRED';
    const index = CHOCH_STEPS.findIndex(step => step.key === state);
    steps.forEach((step, i) => {
      step.done = index >= 0 && i <= index;
      step.current = index >= 0 && i === index;
    });
    const checks = Object.keys(CHOCH_CHECK_NAMES).map(key => ({
      key, name: CHOCH_CHECK_NAMES[key],
      passed: !!(c.checks && c.checks[key] === true),
    }));
    const targets = Array.isArray(c.targets)
      ? c.targets.map(t => ({price: t.price, basis: t.basis, r: t.r})).slice(0, 3) : [];
    const plan = c.entry_zone ? {
      lo: c.entry_zone.lo, hi: c.entry_zone.hi, mid: c.entry_zone.mid,
      kind: c.entry_zone.kind, retest: c.entry_zone.retest,
      stop: c.invalidation ? c.invalidation.price : null,
      stopBasis: c.invalidation ? c.invalidation.basis : null,
    } : null;
    // A direction only colours the badge while a setup is live. Idle and
    // terminal states stay neutral: a failed long is not a short.
    let tone = 'NEUTRAL';
    if (side && !terminal && state !== 'IDLE') tone = side === 'long' ? 'BUY' : 'SELL';
    const alerts = c.alerts || null;
    const events = alerts && Array.isArray(alerts.events) ? alerts.events : [];
    let headline, detail;
    if (state === 'IDLE') {
      headline = 'Not armed';
      detail = c.reason || 'No higher-timeframe point of interest in reach.';
    } else if (terminal) {
      headline = state === 'EXPIRED' ? 'Setup expired' : 'Setup invalidated';
      detail = (c.missing && c.missing[0]) || 'The lifecycle ended without a retest.';
    } else if (state === 'RETEST_ZONE') {
      headline = 'Retest zone reached';
      detail = `Price returned into ${fmt(plan && plan.lo)}–${fmt(plan && plan.hi)} and closed back inside.`;
    } else if (state === 'CHOCH_CONFIRMED') {
      headline = 'CHoCH confirmed · waiting for the retest';
      detail = `Body ${Number(c.choch && c.choch.body_atr || 0).toFixed(2)}× ATR closed beyond ${fmt(c.choch && c.choch.level)}`
        + (c.choch && c.choch.has_fvg ? ' and left a fresh FVG.' : '.');
    } else if (state === 'SWEPT') {
      headline = 'Liquidity swept · waiting for the CHoCH';
      detail = `${(c.sweep && c.sweep.source) || 'level'} ${fmt(c.sweep && c.sweep.level)} raided to `
        + `${fmt(c.sweep && c.sweep.extreme)}, closed back inside.`;
    } else {
      headline = 'POI touched · detector armed';
      detail = `${(c.poi && c.poi.tf) || ''} ${(c.poi && c.poi.kind) || ''} `
        + `${fmt(c.poi && c.poi.lo)}–${fmt(c.poi && c.poi.hi)} is in reach.`;
    }
    return {...base, state, step: index,
      label: terminal ? state : state.replace(/_/g, ' '),
      tone, headline, detail, checks, targets, plan, side, alerts,
      missing: Array.isArray(c.missing) ? c.missing.slice(0, 4) : [],
      alertable: c.alertable === true,
      alertText: alerts
        ? (alerts.enabled
            ? `Telegram: on (${events.length ? events.join(', ') : 'no events selected'})`
            : 'Telegram: off — set GOLD_CHOCH_ALERTS=1 to enable')
        : '',
      hint: c.hint || ''};
  }

  // London-zone research approximation: a pure view model over the
  // server's `london_zone` block. It only describes closed-bar states
  // (candidate -> tap -> confirmation -> valid plan); it never derives a
  // signal, a size, or an order, and it fails closed when the block is
  // missing, stale, or disabled.
  const LONDON_ZONE_STEPS = [
    {key: 'candidate', label: '1 · Candidate'},
    {key: 'tap', label: '2 · Tap'},
    {key: 'confirmation', label: '3 · Confirmation close'},
    {key: 'plan', label: '4 · Plan levels valid'},
  ];
  const LONDON_ZONE_CHECK_NAMES = {
    formed_in_london: 'Formed inside the London session window',
    tapped_closed_overlap: 'Tap: a later closed M5 bar overlapped the zone',
    tap_before_confirmation: 'The tap printed before the confirmation bar',
    bullish_confirmation: 'Confirmation candle is bullish (close > open)',
    closes_above_zone: 'Confirmation closes above the zone top',
    closes_above_prev_high: "Confirmation closes above the previous bar's high",
    confirmation_touches_zone: 'Confirmation candle still touches the zone (rejection)',
    contiguous_feed: 'No missing M5 bar while the candidate was live',
    in_session: 'Candidate is inside the London session',
    plan_levels_valid: 'Stop/target levels are valid (target is confirmed resistance)',
    risk_reward_ok: 'Reward/risk clears the configured gate',
  };

  function londonZoneModel(data) {
    const z = data && data.london_zone;
    const digits = _priceDigits(data?.live_status?.point_size);
    const fmt = v => _fmtPrice(v, digits);
    const steps = LONDON_ZONE_STEPS.map(step => ({...step, done: false, current: false}));
    const base = {steps, checks: [], missing: [], plan: null, candidate: null,
                  side: null, tone: 'NEUTRAL', headline: '', detail: '',
                  hint: '', label: 'UNAVAILABLE', step: -1, state: 'off',
                  sessionText: '', configText: '',
                  alertText: 'Telegram: off — dashboard-only research, no Telegram path'};
    const cfg = (z && z.config) || {};
    const session = (z && z.session) || {};
    const configText = cfg.timezone
      ? `${cfg.session_start}–${cfg.session_end} ${cfg.timezone} · min ${Number(cfg.min_r || 0).toFixed(1)}R`
        + ` · stop zone low − max($${Number(cfg.stop_buffer_abs || 0).toFixed(2)}, ${Number(cfg.stop_buffer_atr || 0).toFixed(2)}×ATR)`
        + ` · entry assumes spread ≥ $${Number(cfg.min_assumed_spread || 0).toFixed(2)} + $${Number(cfg.entry_slippage || 0).toFixed(2)} slippage`
      : '';
    const sessionText = session.date
      ? `${session.date} · ${session.in_session ? 'in session' : 'outside session'}`
        + (session.start_utc ? ` · ${fmtSessionUtc(session.start_utc)}–${fmtSessionUtc(session.end_utc)} UTC` : '')
      : '';
    function fmtSessionUtc(iso) {
      return String(iso || '').replace('T', ' ').slice(5, 16);
    }
    if (!z || typeof z.state !== 'string') {
      return {...base, configText, sessionText,
        headline: 'London-zone module not reporting',
        detail: 'The server did not include a london_zone block; nothing is tracked.'};
    }
    const candidate = z.candidate && typeof z.candidate === 'object' ? z.candidate : null;
    const plan = candidate && candidate.plan && typeof candidate.plan === 'object'
      ? candidate.plan : (z.plan && typeof z.plan === 'object' ? z.plan : null);
    const checks = Object.keys(LONDON_ZONE_CHECK_NAMES).map(key => ({
      key, name: LONDON_ZONE_CHECK_NAMES[key],
      passed: !!(candidate && candidate.checks && candidate.checks[key] === true),
    }));
    const state = z.state;
    const blocked = z.ready === false || state === 'STALE' || state === 'DISABLED'
      || cfg.enabled === false;
    const done = {
      candidate: !!candidate,
      tap: !!(candidate && candidate.tapped_at),
      confirmation: !!(candidate && candidate.confirmed_at),
      plan: !!(plan && plan.valid === true && state === 'CONFIRMED'),
    };
    const order = ['candidate', 'tap', 'confirmation', 'plan'];
    const currentKey = blocked ? null
      : (!done.candidate ? 'candidate'
        : !done.tap ? 'tap'
        : !done.confirmation ? 'confirmation'
        : !done.plan ? 'plan' : null);
    steps.forEach(step => {
      step.done = !!done[step.key];
      step.current = step.key === currentKey;
    });
    const stepIndex = order.findIndex(k => k === currentKey);
    const missing = Array.isArray(z.missing) ? z.missing.slice(0, 4)
      : (candidate && Array.isArray(candidate.missing) ? candidate.missing.slice(0, 4) : []);
    let headline, detail, tone = 'NEUTRAL';
    if (blocked) {
      headline = state === 'STALE' ? 'Withheld — stale feed' : 'Disabled / unavailable';
      detail = z.reason || 'The London-zone block is not available right now.';
    } else if (!candidate) {
      headline = state === 'NO_SESSION' ? 'Outside the London session' : 'No candidate';
      detail = z.reason || 'No eligible bullish London demand candidate today.';
    } else if (state === 'INVALIDATED') {
      headline = 'Candidate invalidated';
      detail = (candidate.terminal_reason || missing[0] || 'A closed bar closed below the zone low.');
    } else if (state === 'EXPIRED' || state === 'GAP_RESET') {
      headline = state === 'EXPIRED' ? 'Candidate expired' : 'Reset — feed gap';
      detail = candidate.terminal_reason || missing[0] || 'The candidate is no longer live.';
    } else if (state === 'REJECTED_PLAN') {
      headline = 'Confirmation candle — plan rejected';
      detail = plan && Array.isArray(plan.reject_reasons) && plan.reject_reasons.length
        ? plan.reject_reasons.join('; ')
        : 'Levels or reward/risk failed the gates; no entry is recorded.';
    } else if (state === 'CONFIRMED' && plan && plan.valid) {
      headline = 'Research confirmation — hypothetical plan only';
      detail = `Bullish rejection closed above ${fmt(candidate.hi)} and the previous high. `
        + `Reference entry ${fmt(plan.entry)} (confirmation close ${fmt(plan.entry_raw_close)} + assumed costs), `
        + `stop ${fmt(plan.stop)}, target ${fmt(plan.target)}. Not a fill and not a signal.`;
      tone = 'BUY';
    } else if (state === 'TAPPED') {
      headline = 'Tapped — waiting for the confirmation close';
      detail = `Closed bar overlapped ${fmt(candidate.lo)}–${fmt(candidate.hi)} at ${fmtSessionUtc(candidate.tapped_at)} UTC. `
        + 'No plan exists until a later bullish candle closes above the zone and the previous high.';
    } else {
      headline = 'Candidate formed — waiting for a tap';
      detail = `Bullish demand candidate ${fmt(candidate.lo)}–${fmt(candidate.hi)} formed ${fmtSessionUtc(candidate.formed_at)} UTC. `
        + 'Nothing is tracked until a closed M5 bar overlaps the zone.';
    }
    return {...base, state, label: blocked ? state : state.replace(/_/g, ' '),
      step: stepIndex, tone, headline, detail, checks, candidate, plan,
      side: candidate ? 'long' : null, missing, sessionText, configText,
      hint: z.hint || ''};
  }

  // New five-day-high frozen lead: a pure view model over the server's
  // `new_high` block (gold_bot/new_high.py). It only describes what that
  // block says — watching / no-state / trigger, or off/unavailable — and
  // fails closed: a missing block, `enabled: false`, or a non-ready read
  // never yields entry/stop/target levels, however malformed the payload.
  // Display only: excluded from the 4-of-7 majority, the timing gate and
  // the zone-call lifecycle, and on no order path.
  const NEW_HIGH_STEPS = [
    {key: 'no-state', label: '1 · No state'},
    {key: 'watching', label: '2 · Watching'},
    {key: 'trigger', label: '3 · Trigger'},
  ];
  const NEW_HIGH_HINT = 'Frozen lead, not a proven edge and not a trade approval: '
    + 'the nine-year backtest only held up if acted on within minutes of the trigger, '
    + 'and late/unseen samples were near or below zero (docs/research-notes.md, 2026-12-24). '
    + 'This card is display only — it is excluded from the 4-of-7 majority, the entry-timing '
    + 'gate, the zone-call lifecycle and any order path. The server-side signal is journaled '
    + 'and paper-eligible like the other reference signals; nothing here places an order.';

  function newHighModel(data) {
    const b = data && data.new_high && typeof data.new_high === 'object' ? data.new_high : null;
    const num = v => (v == null || v === '' || !Number.isFinite(Number(v)) ? null : Number(v));
    const steps = NEW_HIGH_STEPS.map(step => ({...step, done: false, current: false}));
    const base = {steps, state: 'off', status: null, label: 'UNAVAILABLE', tone: 'NEUTRAL',
      headline: '', detail: '', block: null, enabled: false, ready: false, reason: '',
      dayBars: null, lookbackDays: null, stopAtr: null, targetAtr: null,
      maxHoldHours: null, plan: null, configText: '', hint: NEW_HIGH_HINT};
    if (!b) {
      return {...base, headline: 'New five-day-high block unavailable',
        detail: 'The server did not include a new_high block; nothing is shown.'};
    }
    const dayBars = num(b.day_bars), lookbackDays = num(b.lookback_days);
    const stopAtr = num(b.stop_atr), targetAtr = num(b.target_atr);
    const maxHoldHours = num(b.max_hold_hours);
    const configParts = [];
    if (dayBars != null && lookbackDays != null)
      configParts.push(`${dayBars} M5 bars/day · ${lookbackDays} prior days`);
    if (stopAtr != null && targetAtr != null)
      configParts.push(`stop ${stopAtr.toFixed(2)}× H1 ATR · target ${targetAtr.toFixed(2)}× H1 ATR`);
    if (maxHoldHours != null) configParts.push(`max hold ${maxHoldHours}h`);
    const configText = configParts.join(' · ');
    const reason = typeof b.reason === 'string' ? b.reason : '';
    const common = {...base, block: b, reason, dayBars, lookbackDays, stopAtr,
      targetAtr, maxHoldHours, configText};
    if (b.enabled !== true) {
      return {...common, headline: 'New five-day-high block off / unavailable',
        detail: reason || 'The server did not give a reason; the block stays off.'};
    }
    const status = ['watching', 'no-state', 'trigger'].includes(b.status) ? b.status : null;
    const ready = b.ready === true;
    const plan = ready ? {
      entry: num(b.entry), stop: num(b.stop), target: num(b.target),
      atr1h: num(b.atr_1h != null ? b.atr_1h : b.atr1h),
      time: typeof b.time === 'string' && b.time ? b.time : null,
    } : null;
    if (!status) {
      return {...common, enabled: true,
        headline: 'New five-day-high block unavailable',
        detail: reason || 'The server sent no recognisable new_high state; nothing is shown.'};
    }
    const index = NEW_HIGH_STEPS.findIndex(step => step.key === status);
    steps.forEach((step, i) => {
      step.done = i < index;
      step.current = i === index;
    });
    let headline, detail, tone = 'NEUTRAL';
    if (status === 'trigger') {
      headline = ready ? 'Frozen lead triggered on the latest closed bar'
        : 'Frozen lead state reported — plan withheld';
      detail = reason || 'First M5 close in a new five-day high after a full day '
        + 'without the state. Reference only — not a trade approval.';
      tone = ready ? 'BUY' : 'NEUTRAL';
    } else if (status === 'watching') {
      headline = 'Watching — five-day-high state present, no fresh trigger';
      detail = reason || 'The state is already active; the frozen rule triggers once per state.';
    } else {
      headline = 'No five-day-high state';
      detail = reason || 'Not a five-day high yet.';
    }
    return {...common, enabled: true, ready, state: status, status, plan,
      label: status === 'trigger' ? 'TRIGGER' : status === 'watching' ? 'WATCHING' : 'NO-STATE',
      tone, headline, detail};
  }

  // Buy/sell zone calls: a pure view model over the server's `zone_calls`
  // block (the two-step PAY ATTENTION -> IN ZONE -> BUY/SELL NOW lifecycle).
  // The server owns the state, the plan and the Callisto-style call text;
  // this model only formats prices, builds the 3-step strip, lists the
  // other armed zones, and computes live progress (current R, distance to
  // TP1 / SL) from the live mid. It never derives a signal of its own and
  // fails closed to a WAIT model when the block is missing or stale.
  const ZONE_CALL_STEPS = [
    {key: 'WATCHING', label: '1 · Pay attention'},
    {key: 'IN_ZONE', label: '2 · In the zone — wait'},
    {key: 'CONFIRMED', label: '3 · Confirmation'},
  ];

  // The page can still show NOW after the market has moved on: a background
  // tab, a locked phone, or a bridge that stopped sending. Past these ages the
  // call is withheld until a fresh answer arrives.
  const MAX_ANSWER_AGE_S = 10;  // since the page asked for what it shows
  const MAX_PRICE_AGE_S = 45;   // since MT5 sent the price (every 10-30 s)

  function zoneFreshness(data, sinceRequestMs) {
    const silent = Math.max(0, Number(sinceRequestMs) || 0) / 1000;
    const sent = data?.live_status?.received_age_seconds;
    const age = sent === null || sent === undefined || !Number.isFinite(Number(sent))
      ? null : Number(sent) + silent;
    return {
      age: age === null ? null : Math.round(age),
      silent: Math.round(silent),
      silentTooLong: silent > MAX_ANSWER_AGE_S,
      old: silent > MAX_ANSWER_AGE_S || (age !== null && age > MAX_PRICE_AGE_S),
    };
  }

  // The payload with every NOW taken back, or unchanged when none is showing.
  function withholdOldCall(data) {
    const z = data?.zone_calls;
    const prim = z?.primary;
    if (!prim?.now && !(z?.candidates || []).some(c => c.now)) return data;
    const take = c => (c?.now ? {...c, now: false, old_price: true} : c);
    const calls = {...z, primary: take(prim), candidates: (z.candidates || []).map(take)};
    if (prim?.now) {
      const word = prim.side === 'short' ? 'SELL' : 'BUY';
      Object.assign(calls, {headline: '⏳ WAIT · PRICE IS OLD', call_text: '',
        sub: `The ${word} call was made on a price that is now too old to act on. Check MT5 and wait for this page to catch up.`});
    }
    return {...data, zone_calls: calls};
  }

  function zoneCallModel(data) {
    const z = data && data.zone_calls;
    const digits = _priceDigits(data?.live_status?.point_size ?? z?.digits);
    const fmt = v => _fmtPrice(v, digits);
    const steps = ZONE_CALL_STEPS.map(step => ({...step, done: false, current: false}));
    const base = {steps, primary: null, candidates: [], live: [], side: null, tone: 'NEUTRAL',
      state: 'off', now: false, missed: false, spent: null, held: false, fresh: false,
      oldPrice: false, pair: [], signalsOff: false,
      headline: '⏳ WAIT · ZONE CALLS UNAVAILABLE',
      sub: 'The server did not include a zone_calls block; nothing is armed.',
      callText: '', missing: [], checks: [], progress: null, hint: '', fmt};
    if (!z || typeof z.state !== 'string') return base;
    const prim = z.primary && typeof z.primary === 'object' ? z.primary : null;
    const side = prim && (prim.side === 'long' || prim.side === 'short') ? prim.side : null;
    const state = z.state;
    const terminal = ['INVALIDATED', 'EXPIRED', 'GAP_RESET', 'REJECTED_PLAN'].includes(state);
    const order = ['WATCHING', 'IN_ZONE', 'CONFIRMED'];
    // A buy and a sell zone waiting together: the page shows both and takes
    // no side, so nothing flips as price moves between them.
    const pair = Array.isArray(z.pair) && z.pair.length === 2 ? z.pair : [];
    const idx = pair.length
      ? Math.max(...pair.map(c => order.indexOf(c.state)))
      : order.indexOf(prim ? prim.state : state);
    // A terminal zone died at whatever stage it had reached: after a tap
    // (step 2) or after confirmation (step 3), else still at pay-attention.
    const effIdx = terminal
      ? (prim && prim.confirmed_at ? 2 : prim && prim.tapped_at ? 1 : (idx >= 0 ? idx : 0))
      : idx;
    steps.forEach((step, i) => {
      step.done = effIdx >= 0 && (terminal ? i < effIdx : i <= effIdx);
      step.current = idx >= 0 && i === idx && !terminal;
      step.dead = terminal && i === effIdx;
    });
    if (steps[2]) {
      const word = side === 'long' ? 'BUY' : side === 'short' ? 'SELL' : 'NOW';
      steps[2].label = prim && prim.now ? `3 · ${word} NOW` : '3 · Confirmation';
    }
    let tone = 'NEUTRAL';
    if (side && !terminal && !pair.length) tone = side === 'long' ? 'BUY' : 'SELL';
    const primMid = prim && prim.mid != null && Number.isFinite(Number(prim.mid))
      ? Number(prim.mid) : null;
    const mid = primMid !== null ? primMid
      : (z.mid != null && Number.isFinite(Number(z.mid)) ? Number(z.mid) : null);
    let progress = null;
    const plan = prim && prim.plan && typeof prim.plan === 'object' ? prim.plan : null;
    if (prim && plan && Number.isFinite(Number(plan.entry)) && mid !== null) {
      const sign = side === 'long' ? 1 : -1;
      const risk = Number(plan.risk);
      const entry = Number(plan.entry);
      const tp1 = Array.isArray(plan.targets) ? Number(plan.targets[0]) : NaN;
      const stop = Number(plan.stop);
      progress = {
        mid, entry,
        currentR: prim.current_r != null ? Number(prim.current_r)
          : (Number.isFinite(risk) && risk > 0 ? sign * (mid - entry) / risk : null),
        toTP1: Number.isFinite(tp1) ? sign * (tp1 - mid) : null,
        toSL: Number.isFinite(stop) ? sign * (mid - stop) : null,
        targetsTouched: Array.isArray(prim.targets_touched) ? prim.targets_touched : [],
        pastSL: Number.isFinite(stop) && sign * (mid - stop) <= 0,
      };
    }
    const describe = c => {
      const cSide = c.side === 'long' ? 'BUY' : c.side === 'short' ? 'SELL' : '—';
      const inside = c.position === 'inside_zone';
      const away = inside || mid === null ? 0 : Math.max(0, Number(c.lo) - mid, mid - Number(c.hi));
      return {...c, sideWord: cSide, inside, away,
        rangeText: `${fmt(c.lo)}–${fmt(c.hi)}`,
        stateLabel: c.now ? `${cSide} NOW`
          : c.old_price ? 'OLD PRICE'
          : c.spent === 'tp1' ? 'TP1 TRADED'
          : c.spent === 'opposed' ? 'STAND ASIDE'
          : c.spent === 'missed' ? 'MISSED'
          : c.held ? 'STAND ASIDE'
          : c.state === 'IN_ZONE' && !inside ? 'TOUCHED'
          : String(c.state || '').replace(/_/g, ' '),
        distanceText: inside ? 'price inside'
          : `$${away.toFixed(2)} away${c.distance_atr != null ? ` (${Number(c.distance_atr).toFixed(2)} × ATR)` : ''}`};
    };
    const candidates = (Array.isArray(z.candidates) ? z.candidates : []).map(describe);
    // Every zone still in play, highest price first: the chart and its list.
    const listed = new Set(candidates.map(c => c.id));
    const live = [...candidates, ...pair.filter(c => !listed.has(c.id)).map(describe)]
      .filter(c => order.includes(c.state)).sort((a, b) => b.hi - a.hi);
    return {...base, state, side, tone, primary: prim, plan, live, pair,
      signalsOff: z.signals === false,
      now: !!(prim && prim.now === true),
      missed: !!(prim && prim.missed === true),
      spent: prim && typeof prim.spent === 'string' ? prim.spent : null,
      held: !!(prim && prim.held === true),
      oldPrice: !!(prim && prim.old_price === true),
      fresh: z.ready === true,
      headline: z.headline || base.headline,
      sub: z.sub || '',
      callText: typeof z.call_text === 'string' ? z.call_text : '',
      missing: Array.isArray(z.missing) ? z.missing : [],
      checks: prim && Array.isArray(prim.confluence) ? prim.confluence : [],
      counts: z.counts || null,
      candidates, progress, hint: z.hint || '', fmt};
  }

  // TP / partial-close / breakeven ladder for a confirmed zone plan.
  // Pure view model over the frozen plan in `zone_calls` plus the user's
  // own volume inputs (default 0.08 lot, 0.01 step, 100 oz/lot): it splits
  // the position across TP1/TP2/TP3 (37.5% / 25% / 25%, step-rounded) with
  // a trailing runner, and says where the stop goes after each partial —
  // BE+buffer after TP1, the TP1 level after TP2, the TP2 level after TP3.
  // BE buffer = max(live spread, 5% of M5 ATR, $0.10) around the *reference*
  // entry; the trader must apply it around their actual fill in MT5. The
  // risk check compares the full-position stop risk at the chosen volume
  // with an optional user risk-$ budget and suggests a step-rounded volume
  // that fits. Read-only arithmetic: it places nothing and sizes nothing.
  function tpLadderModel(data, opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    const num = (v, dflt) => {
      const n = Number(v);
      return Number.isFinite(n) && n > 0 ? n : dflt;
    };
    const step = num(o.step, 0.01);
    const contractOz = num(o.contractOz, 100);
    const totalSteps = Math.max(0, Math.round(num(o.volume, 0.08) / step));
    const volume = Number((totalSteps * step).toFixed(8));
    const riskBudget = o.riskUsd != null && Number.isFinite(Number(o.riskUsd))
      && Number(o.riskUsd) > 0 ? Number(o.riskUsd) : null;
    const base = {ready: false, rows: [], volume, step, contractOz, totalSteps,
      riskBudgetUsd: riskBudget, fullRiskUsd: null, overRisk: false,
      suggestedVolume: null, beBuffer: null};
    const z = data && data.zone_calls;
    const prim = z && z.primary && typeof z.primary === 'object' ? z.primary : null;
    const plan = prim && prim.plan && typeof prim.plan === 'object' ? prim.plan : null;
    const targets = plan && Array.isArray(plan.targets)
      ? plan.targets.map(Number).filter(Number.isFinite) : [];
    const entryRef = plan ? Number(plan.entry) : NaN;
    const stop0 = plan ? Number(plan.stop) : NaN;
    if (!plan || !targets.length || !Number.isFinite(entryRef)
        || !Number.isFinite(stop0) || totalSteps < 1) return base;

    const sign = prim.side === 'short' ? -1 : 1;
    const riskDist = Math.abs(entryRef - stop0);
    const spread = z.spread != null && Number.isFinite(Number(z.spread)) ? Number(z.spread)
      : (data.live_status && Number.isFinite(Number(data.live_status.spread))
        ? Number(data.live_status.spread) : 0);
    const atr = z.atr != null && Number.isFinite(Number(z.atr)) ? Number(z.atr) : null;
    const beBuffer = Math.max(spread || 0, atr ? 0.05 * atr : 0, 0.10);
    const beStop = entryRef + sign * beBuffer;

    // Step allocation across TP closes; the remainder is the runner.
    let closeSteps;
    if (totalSteps === 1) closeSteps = [1];
    else if (totalSteps === 2) closeSteps = [1];
    else if (totalSteps === 3) closeSteps = [1, 1];
    else {
      closeSteps = [Math.max(1, Math.floor(totalSteps * 3 / 8)),
                    Math.max(1, Math.floor(totalSteps * 2 / 8)),
                    Math.max(1, Math.floor(totalSteps * 2 / 8))];
      let runnerSteps = totalSteps - closeSteps.reduce((a, b) => a + b, 0);
      while (runnerSteps < 1) {
        const i = closeSteps.indexOf(Math.max(...closeSteps));
        closeSteps[i] -= 1;
        runnerSteps += 1;
      }
    }
    const volOf = steps => Number((steps * step).toFixed(8));
    const touched = new Set(Array.isArray(prim.targets_touched) ? prim.targets_touched : []);
    const rows = [];
    let remainingSteps = totalSteps;
    let cumulative = 0;
    const stopAfter = i => {
      if (i === 0) return {price: beStop, label: 'BE + buffer'};
      const lock = targets[i - 1];
      return {price: lock, label: `lock at TP${i}`};
    };
    rows.push({stage: 'ENTRY',
      label: prim.now === true ? 'Enter (MT5 market, set SL now)'
        : 'Entry reference (no new entry now)',
      triggerPrice: entryRef, closeVolume: 0, remainingVolume: volume,
      newStop: stop0, newStopLabel: 'initial SL (printed plan)',
      estProfitUsd: null, cumulativeUsd: null, touched: false, isNext: false});
    let nextMarked = false;
    targets.forEach((tp, i) => {
      const cs = closeSteps[i] || 0;
      if (!cs) return;
      remainingSteps -= cs;
      const closeVol = volOf(cs);
      const profit = sign * (tp - entryRef) * closeVol * contractOz;
      cumulative += profit;
      const sa = stopAfter(i);
      const isTouched = touched.has(`TP${i + 1}`);
      rows.push({stage: `TP${i + 1}`, label: `Close part at TP${i + 1}`,
        triggerPrice: tp, closeVolume: closeVol,
        remainingVolume: volOf(remainingSteps),
        newStop: sa.price, newStopLabel: sa.label,
        estProfitUsd: profit, cumulativeUsd: cumulative,
        touched: isTouched, isNext: !isTouched && !nextMarked});
      if (!isTouched) nextMarked = true;
    });
    if (remainingSteps > 0) {
      const lock = targets.length >= 2 ? targets[targets.length - 2] : beStop;
      const swing = data.structure && data.structure.ready
        ? Number(sign > 0 ? data.structure.swing_low?.price : data.structure.swing_high?.price)
        : NaN;
      const trail = Number.isFinite(swing) ? (sign > 0 ? Math.max(lock, swing) : Math.min(lock, swing)) : lock;
      rows.push({stage: 'RUNNER', label: 'Trail the rest (close on structure break)',
        triggerPrice: null, closeVolume: volOf(remainingSteps), remainingVolume: 0,
        newStop: trail,
        newStopLabel: Number.isFinite(swing) ? 'trail behind last swing, never looser than lock' : 'lock level (no swing available)',
        estProfitUsd: null, cumulativeUsd: cumulative,
        touched: false, isNext: !nextMarked});
    }

    const fullRiskUsd = riskDist * volume * contractOz;
    let suggestedVolume = null;
    if (riskBudget !== null && riskDist > 0) {
      const s = Math.floor(riskBudget / (riskDist * contractOz) / step);
      suggestedVolume = s >= 1 ? volOf(s) : 0;
    }
    return {...base, ready: true, rows, targets, entryRef, sign,
      beBuffer, beStop, riskDist, fullRiskUsd,
      overRisk: riskBudget !== null && fullRiskUsd > riskBudget,
      suggestedVolume};
  }

  return {chartZones, summary, structureMarks, pipeline, chochModel, londonZoneModel, newHighModel, zoneCallModel, tpLadderModel,
    zoneFreshness, withholdOldCall};
});
