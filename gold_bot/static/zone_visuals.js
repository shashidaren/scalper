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
    if (!t || (t.status !== 'BUY ENTRY WINDOW' && t.status !== 'SELL ENTRY WINDOW')) {
      return {state: 'wait', title: 'WAIT · CONSENSUS', reason: t?.reason || 'Waiting for a consensus entry window.'};
    }
    const side = t.status === 'BUY ENTRY WINDOW' ? 'long' : 'short';
    if (t.side !== (side === 'long' ? 'BUY' : 'SELL'))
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

  return {chartZones, summary, structureMarks};
});
