(() => {
  const $ = id => document.getElementById(id);
  const TC = window.TradeChart;
  const UI = window.GoldUI;
  const Beep = window.GoldLiquidityBeep;
  let state = null, alertsState = null, fetching = false, alertsFetching = false;
  let pollTimer = null;
  let timeframe = "M5";
  let hover = null;
  let raf = 0;
  let prevLiq = null;
  let prevQuickTest = null;
  const beepPlayer = Beep ? Beep.createPlayer() : null;
  const show = {plan: true, zones: true, structure: true, ob: true, liquidity: true, alerts: true, quote: true};

  const esc = UI.esc;
  const number = UI.number;
  const priceDigits = () => UI.priceDigits(state?.live_status?.point_size);
  const price = v => UI.formatPrice(v, state?.live_status?.point_size);
  const timeText = UI.timeText;
  const signed = UI.signed;
  const sourceLabel = s => s === "structure" ? "structure" : (s || "R-multiple");
  const guidanceLabels = {
    approach: "WAIT FOR PRICE", trigger: "WAIT FOR REJECTION",
    confirmed: "REJECTION OBSERVED", blocked: "STAND ASIDE",
  };
  const alertLabels = {
    TRIGGER: "TRIGGER", TARGET: "TARGET HIT", STOP: "STOP",
    INVALID: "INVALID", CANCEL: "CANCEL", STALK: "STALK", MODE: "MODE", ORDER_BLOCK: "ORDER BLOCK",
    CONSENSUS_READY: "CONSENSUS READY", CONSENSUS_WAIT: "CONSENSUS WAIT", CONSENSUS_INVALID: "CONSENSUS INVALID",
  };

  // ---------------------------------------------------------------- header

  function renderStatus(data) {
    const s = data?.live_status || {};
    const pill = $("tc-status");
    pill.className = "status";
    let label;
    if (!s.configured) { label = "SETUP REQUIRED"; pill.classList.add("bad"); }
    else if (!s.active || !s.connected) { label = s.active ? "DISCONNECTED" : "WAITING FOR MT5"; pill.classList.add(s.active ? "bad" : "warn"); }
    else if (!s.quote_fresh || s.market_data_stale) { label = "STALE DATA"; pill.classList.add("warn"); }
    else { label = "LIVE · READ ONLY"; pill.classList.add("live"); }
    $("tc-status-text").textContent = label;
    $("tc-last-bar").textContent = s.last_bar_utc ? `Last closed bar · ${timeText(s.last_bar_utc)} UTC` : "No live closed bar received";
    $("tc-freshness").textContent = s.active
      ? `snapshot ${s.received_age_seconds}s ago · quote ${s.quote_age_seconds}s ago · ${s.bars} bars loaded`
      : s.configured ? `waiting for ${s.expected_symbol || "GOLD"} M5 bridge snapshot` : "live bridge is disabled on the server";
    $("tc-build").textContent = data?.build?.commit ? `build ${data.build.commit}` : "Read-only · no orders";
  }

  function renderQuotes(data, model, liq) {
    const q = model.quote;
    $("tc-mid").textContent = q ? price(q.mid) : "—";
    $("tc-bid").textContent = q ? price(q.bid) : "—";
    $("tc-ask").textContent = q ? price(q.ask) : "—";
    const spEl = $("tc-spread");
    spEl.textContent = q ? `$${price(q.spread)}` : "—";
    spEl.className = liq?.metrics?.spreadGateBlocked ? "down"
      : (liq?.metrics?.spreadAtr != null && liq.metrics.spreadAtr >= 0.18 ? "gold" : "");
    const parts = [];
    if (liq?.fresh) {
      if (liq.metrics.spreadAtr != null) parts.push(`${number(liq.metrics.spreadAtr, 2)}× ATR`);
      if (liq.metrics.spreadRatio != null) parts.push(`${number(liq.metrics.spreadRatio, 1)}× med`);
      if (!parts.length) parts.push("limit 0.25× ATR");
    } else {
      parts.push("limit 0.25× ATR");
    }
    $("tc-spread-meta").textContent = parts.join(" · ");
    $("tc-close").textContent = price(data?.price);
  }

  function renderAsOf(data) {
    const bars = canvasBars(data);
    if (bars.length) {
      $("tc-asof").textContent = `Last ${timeframe} closed · ${timeText(bars[bars.length - 1].time)} UTC`;
      return;
    }
    $("tc-asof").textContent = timeframe === "M1"
      ? (data?.m1_status?.reason || "Waiting for M1 from the updated MT5 bridge.")
      : "Waiting for closed M5 candles.";
  }

  function renderOverlayNote(data, model) {
    const note = $("tc-overlay-note");
    if (!model.fresh) {
      note.className = "note warn";
      note.textContent = `Overlays withheld — ${model.withheldReason}`;
      return;
    }
    const parts = ["Plan, zones and structure are derived from the latest closed M5 bar and live bid/ask."];
    if (!model.structureReady) parts.push("Structure overlays are waiting for enough closed bars.");
    if (!model.plan) parts.push("No directional reference plan yet — no entry/SL/TP drawn.");
    note.className = "note";
    note.textContent = parts.join(" ");
  }

  function renderTimeframeNote(data) {
    const s = data?.m1_status;
    $("tc-m5").setAttribute("aria-pressed", String(timeframe !== "M1"));
    $("tc-m1").setAttribute("aria-pressed", String(timeframe === "M1"));
    $("tc-chart-title").textContent = "GOLD · " + timeframe;
    $("tc-timeframe-note").textContent = timeframe === "M1"
      ? "1-minute closed candles are context only. The reference plan, zones, structure and checklists remain M5-based; structure overlays are hidden on M1." + (s?.gaps ? ` Gaps in M1 history: ${s.gaps}.` : "")
      : "Chart and overlays use closed 5-minute bars; the quote is the live bid/ask midpoint.";
  }

  // ------------------------------------------------------------ side panels

  function renderPlanSide(data, model) {
    const plan = model.plan;
    if (!plan) {
      $("tc-plan").innerHTML = `<div class="empty"><b>No reference plan</b>${esc(model.fresh ? "The tools are split — no directional lean, so there is no sensible SL/TP reference yet." : "Waiting for a fresh live MT5 feed.")}</div>`;
      $("tc-tracker").innerHTML = '<div class="empty">No reference plan yet.</div>';
      return;
    }
    const sideLabel = plan.side === "long" ? "BUY reference" : "SELL reference";
    const entrySource = plan.side === "long" ? "live ask" : "live bid";
    const majority = plan.status === "majority";
    const gapR = plan.entryGapR;
    const rows = [];
    rows.push(`<div class="rrow entry"><span class="tag-l">ENTRY</span><span class="px">${price(plan.entry)}</span><span class="meta">${entrySource} · live mid ${price(plan.mid)} (${plan.entryGap == null ? "—" : signed(plan.entryGap)} / ${number(gapR, 2)}R away)</span></div>`);
    const slBreached = plan.sl.hitQuote === true;
    rows.push(`<div class="rrow stop"><span class="tag-l">SL</span><span class="px">${price(plan.stop)}</span><span class="meta">${slBreached ? "breached at current quote · " : `buffer ${price(plan.sl.distance)} (${number(plan.sl.distanceR, 2)}R) · `}${esc(plan.slSource || "swing + ATR")}${plan.sl.touchedClosedBar ? " · touched by last closed bar" : ""}</span></div>`);
    plan.tp.forEach(t => {
      const parts = [];
      if (t.hitQuote === true) parts.push("reached at current quote");
      else if (t.hitQuote === false) parts.push(`${price(t.distance)} ahead (${number(t.distanceR, 2)}R)`);
      parts.push(sourceLabel(plan.tpSources[plan.tp.indexOf(t)]));
      if (t.hitClosedBar) parts.push("last closed bar reached ✓");
      rows.push(`<div class="rrow target"><span class="tag-l">${esc(t.label)}</span><span class="px">${price(t.price)}</span><span class="meta">${esc(parts.join(" · "))}</span></div>`);
    });
    $("tc-plan").innerHTML = `
      <div class="plan-side">
        <span class="side-pill ${plan.side}">${sideLabel}</span>
        <span class="note">${majority ? "Technical majority only · not trade approval" : "Directional lean only · not a majority · provisional"}</span>
      </div>
      <dl class="kv">
        <dt>Risk / oz</dt><dd>${price(plan.risk)} · ATR ${price(plan.atr)}</dd>
        <dt>Mid vs entry</dt><dd>${plan.rNow == null ? "—" : `${signed(plan.rNow)}R`} <span class="note">(reference only, not a fill)</span></dd>
      </dl>
      ${rows.join("")}
      <div class="note" style="margin-top:8px">Levels are recalculated from the latest closed bar and live quote. They are a planning reference, not an order; actual fills, spread and slippage differ.</div>`;

    const tracker = [];
    plan.tp.forEach(t => {
      let cls = "state-open", txt = "not reached yet";
      if (t.hitQuote === true) { cls = "state-hit"; txt = "reached at current quote"; }
      else if (t.hitClosedBar) { cls = "state-hit"; txt = "reached on the last closed bar"; }
      tracker.push(`<div class="rrow target"><span class="tag-l">${esc(t.label)}</span><span class="px">${price(t.price)}</span><span class="meta"><span class="${cls}">${esc(txt)}</span></span></div>`);
    });
    const sl = plan.sl;
    let slTxt = "not touched", slCls = "state-open";
    if (sl.hitQuote === true) { slTxt = "breached at current quote"; slCls = "state-sl"; }
    else if (sl.touchedClosedBar) { slTxt = "touched by last closed bar"; slCls = "state-sl"; }
    tracker.push(`<div class="rrow stop"><span class="tag-l">SL</span><span class="px">${price(sl.price)}</span><span class="meta"><span class="${slCls}">${esc(slTxt)}</span> · buffer ${price(sl.distance)} (${number(sl.distanceR, 2)}R)</span></div>`);
    $("tc-tracker").innerHTML = `
      <div class="note" style="margin-bottom:4px">Hypothetical tracking of the reference levels against the latest closed bar and live mid — not your actual position or fills.</div>
      ${tracker.join("")}
      <div class="note" style="margin-top:8px">A level counts as reached only when the closed bar range or the live mid crosses it. Bars can hit stop and target in the same candle; ordering is unknown.</div>`;
  }

  function renderZonesSide(data, model) {
    if (!model.fresh) {
      $("tc-zones").innerHTML = `<div class="empty">${esc(model.withheldReason || "Waiting for fresh live data.")}</div>`;
      return;
    }
    if (!data?.zone_guide?.ok) {
      $("tc-zones").innerHTML = `<div class="empty">${esc(data?.zone_guide?.reason || "Waiting for connected, fresh MT5 session history.")}</div>`;
      return;
    }
    if (!model.zones.length) {
      $("tc-zones").innerHTML = '<div class="empty">No active prior-value zones — stand aside.</div>';
      return;
    }
    const mid = model.quote?.mid;
    const atr = model.plan?.atr ?? (Number.isFinite(Number(data.atr)) ? Number(data.atr) : null);
    const g = data.zone_guide;
    const flashes = TC.zoneFlashUpdate(model.zones, Date.now());
    const items = model.zones.map(z => {
      const center = (z.lo + z.hi) / 2;
      let dist = "—", where = "";
      if (mid != null) {
        if (mid >= z.lo && mid <= z.hi) { dist = "inside zone"; where = ""; }
        else {
          const d = center - mid;
          dist = `${signed(d)} away`;
          where = atr ? ` · ${number(Math.abs(d) / atr, 2)} ATR` : "";
        }
      }
      const flash = flashes.get(TC.zoneKey(z));
      const flashCls = flash ? (flash.state === "confirmed" ? " zone-flash-confirmed" : " zone-flash-tapped") : "";
      let chipText = "WAITING", chipCls = "chip-wait";
      if (z.guidance === "confirmed" || z.ready) { chipText = "CONFIRMED"; chipCls = "chip-confirmed"; }
      else if (z.guidance === "trigger") { chipText = "TAPPED"; chipCls = "chip-tapped"; }
      else if (z.guidance === "blocked") { chipText = "BLOCKED"; chipCls = "chip-blocked"; }
      return `<div class="zone-item ${z.side}${flashCls}">
        <b>${z.side === "long" ? "BUY" : "SELL"} · ${esc(z.kind)}</b> · ${price(z.lo)}–${price(z.hi)} <span class="zone-chip ${chipCls}">${chipText}</span>
        <div class="meta">${esc(guidanceLabels[z.guidance] || "WAIT")}${z.ready ? " · rejection observed" : ""} · ${esc(dist)}${esc(where)}</div>
        <div class="meta">${esc(z.status || "")}</div>
      </div>`;
    }).join("");
    $("tc-zones").innerHTML = `
      <div class="note" style="margin-bottom:4px">Mode: ${esc(g.mode)} · value: ${esc(g.regime?.name || "—")} · no-fly: ${g.nofly?.length ? esc(g.nofly.join("; ")) : "none"} · last M5 close ${esc(timeText(g.time))} UTC</div>
      ${items}
      <div class="note" style="margin-top:8px">Zones use prior-session tick-volume profiles (closed bars), separate from the consensus votes. Check both; if they disagree, wait. A zone flashes <b>TAPPED</b> when price enters it and <b>CONFIRMED</b> on the rejection close — descriptive context, not a trade signal.</div>`;
  }

  function renderLiquiditySide(data, model, liq) {
    const strip = $("tc-liq-strip");
    const box = $("tc-liquidity");
    if (!liq || !liq.fresh) {
      strip.className = "liq-strip withheld";
      strip.innerHTML = `<span class="liq-dot"></span><span><b>LIQUIDITY PROXIES</b> · withheld (${esc(model.withheldReason || "waiting for fresh live MT5 feed")})</span>`;
      box.innerHTML = `<div class="empty">${esc(model.withheldReason || "Waiting for fresh live MT5 data.")}</div>`;
      return;
    }
    const levelLabel = liq.level === "high" ? "HIGH RISK" : liq.level === "watch" ? "WATCH" : "NORMAL";
    strip.className = `liq-strip ${liq.level}`;
    strip.innerHTML = `<span class="liq-dot"></span><span><b>LIQUIDITY ${esc(levelLabel)}</b> · ${esc(liq.headline)}</span>`;

    const m = liq.metrics;
    const spreadAtrTxt = m.spreadAtr != null ? `${number(m.spreadAtr, 2)}× ATR (limit 0.25×)` : "—";
    const spreadMedTxt = m.spreadRatio != null
      ? `${number(m.spreadRatio, 1)}× median ($${number(m.spreadMedian, priceDigits())}; ${esc(m.flowBaseline || "M5")})`
      : (m.spreadSampleCount > 0 ? `building M5 baseline (${m.spreadSampleCount}/10 bars)` : "awaiting bar-spread history");
    const rvolTxt = m.rvol != null ? `${number(m.rvol, 2)}× prior 20 M5 bars` : "—";
    const sweepTxt = m.sweepCount ? `${m.sweepCount} recent closed-bar raid${m.sweepCount === 1 ? "" : "s"}` : "none recent";
    const quick = TC.quickTestModel(data, liq, Date.now());
    const recentSweep = quick.checks.find(c => c.id === "sweep_recent")?.ok && quick.latestSweep?.sideVote;
    const consensusAgrees = quick.checks.find(c => c.id === "consensus_agrees")?.ok === true;
    const directionHtml = recentSweep
      ? `<b style="color:${quick.latestSweep.sideVote === "BUY" ? "var(--up)" : "var(--down)"}">${esc(quick.latestSweep.sideVote === "BUY" ? "Potential BUY reaction" : "Potential SELL reaction")}</b> · ${esc(quick.latestSweep.sideContext)} sweep${quick.latestSweep.ageMin != null ? ` · ${number(Math.max(0, quick.latestSweep.ageMin), 1)} min ago` : ""} · consensus ${consensusAgrees ? "agrees" : "not confirmed"} · context only, not a signal`
      : "No current directional read — waiting for a recent sweep";
    const nearTxt = m.nearLevel
      ? `${m.nearLevel.kind} ${price(m.nearLevel.price)} (${number(m.nearLevel.distanceAtr, 2)} ATR)`
      : "none within 0.35 ATR";
    const winTxt = m.sessionWindows?.length ? m.sessionWindows.map(w => w.label).join(", ") : "outside transition windows";
    const flagsHtml = liq.flags.length
      ? liq.flags.map(f => `<div class="liq-flag ${esc(f.severity)}"><b>${esc(f.severity === "high" ? "HIGH" : "WATCH")} · ${esc(f.label)}</b><br>${esc(f.detail)}</div>`).join("")
      : '<div class="note">No elevated spread, tick-volume, sweep, swing-proximity or session-window flags right now.</div>';
    box.innerHTML = `
      <div style="margin-bottom:8px"><span class="liq-pill ${esc(liq.level)}">${esc(levelLabel)}</span> <span class="note">${esc(liq.flags.length ? `${liq.flags.length} active flag${liq.flags.length === 1 ? "" : "s"}` : "calm proxy reading")}</span></div>
      <dl class="kv">
        <dt>Spread / ATR</dt><dd>${esc(spreadAtrTxt)}</dd>
        <dt>Spread vs med</dt><dd>${esc(spreadMedTxt)}</dd>
        <dt>Tick volume</dt><dd>${esc(rvolTxt)}</dd>
        <dt>Sweeps</dt><dd>${esc(sweepTxt)}</dd>
        <dt>Directional context</dt><dd>${directionHtml}</dd>
        <dt>Swing cluster</dt><dd>${esc(nearTxt)}</dd>
        <dt>Clock window</dt><dd>${esc(winTxt)}</dd>
      </dl>
      <div style="margin-top:8px">${flagsHtml}</div>
      <div class="note" style="margin-top:8px">Proxies only — cannot warn before sudden unscheduled spikes (no order book/DOM, tick stream, or live news calendar from MT5). Uses broker tick volume, not exchange volume.</div>`;
  }

  function renderStructureSide(data, model) {
    if (!model.fresh) {
      $("tc-structure").innerHTML = `<div class="empty">${esc(model.withheldReason || "Waiting for fresh live data.")}</div>`;
      return;
    }
    if (!model.structureReady) {
      $("tc-structure").innerHTML = `<div class="empty">${esc(data?.structure?.reason || "Waiting for enough closed bars to label swings.")}</div>`;
      return;
    }
    const st = data.structure;
    const events = model.events.slice(-4).reverse().map(e =>
      `<div class="alert-row"><b>${esc(String(e.kind).toUpperCase())} ${e.direction === "up" ? "▲" : "▼"} ${price(e.level)}</b> · ${esc(timeText(e.time))} UTC${e.displacement ? " · displacement" : " · small body"}</div>`
    ).join("") || '<div class="empty">No confirmed break yet.</div>';
    const fvg = model.fvgs.slice(0, 3).map(g =>
      `<div class="alert-row"><b>${g.side === "bullish" ? "Bullish" : "Bearish"} FVG</b> ${price(g.lo)}–${price(g.hi)} · unfilled</div>`
    ).join("");
    const ob = model.orderBlocks.slice(0, 3).map(b =>
      `<div class="alert-row"><b>${b.side === "bullish" ? "Bullish" : "Bearish"} OB ${price(b.lo)}–${price(b.hi)}</b> · ${esc(b.status)}${b.invalid ? " · invalidated" : ""}</div>`
    ).join("");
    $("tc-structure").innerHTML = `
      <div class="kv">
        <dt>State</dt><dd>${esc(st.state)}</dd>
        <dt>Sequence</dt><dd>${esc(st.trend)} · vote ${esc(st.vote)}${st.choppy ? " · choppy" : ""}</dd>
        <dt>Swing high</dt><dd>${model.swings.high ? price(model.swings.high.price) : "—"}</dd>
        <dt>Swing low</dt><dd>${model.swings.low ? price(model.swings.low.price) : "—"}</dd>
      </div>
      <div style="margin-top:8px">${events}</div>
      ${fvg ? `<div style="margin-top:4px">${fvg}</div>` : ""}
      ${ob ? `<div style="margin-top:4px">${ob}</div>` : ""}
      <div class="note" style="margin-top:8px">Descriptive closed-bar context only — excluded from the 4-of-7 vote majority and not a validated edge. A CHoCH is a hypothesis, not a reversal signal.</div>`;
  }

  function renderAlertsSide() {
    const a = alertsState;
    if (!a) {
      $("tc-alert-status").textContent = "Alert status unavailable.";
      return;
    }
    $("tc-alert-status").textContent = `${a.telegram_enabled ? "Telegram enabled" : a.telegram_opt_in ? "Telegram not configured" : "Telegram off (opt-in required)"} · ${a.feed_fresh ? "feed fresh" : "feed unavailable or stale"} · last processed ${a.last_processed || "none"}${a.warning ? " · " + a.warning : ""}`;
    const feed = (a.feed || []).slice(0, 6);
    $("tc-alerts").innerHTML = feed.length ? feed.map(e => {
      const label = alertLabels[e.event] || e.event || "ALERT";
      const side = e.side === "long" ? "BUY" : e.side === "short" ? "SELL" : "";
      const text = String(e.text || "").replace(/<[^>]+>/g, "").split("\n")[0];
      const hasPrice = e.price != null && e.price !== "" && Number.isFinite(Number(e.price));
      return `<div class="alert-row"><b>${esc(label)}</b> · ${esc(timeText(e.time))} UTC${hasPrice ? ` · ${price(e.price)}` : ""}${side ? ` · ${side}` : ""}${e.kind ? ` · ${esc(e.kind)}` : ""}${e.sent ? " · sent" : ""}${text ? `<br>${esc(text)}` : ""}</div>`;
    }).join("") : '<div class="empty">No live alerts yet.</div>';
  }

  // ---------------------------------------------------------------- canvas

  function canvasBars(data) {
    if (timeframe === "M1") return Array.isArray(data?.chart_m1) ? data.chart_m1 : [];
    const wide = Array.isArray(data?.chart_wide) && data.chart_wide.length ? data.chart_wide : data?.chart;
    return Array.isArray(wide) ? wide : [];
  }

  function redraw() {
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      draw();
    });
  }

  function draw() {
    const cv = $("trade-chart");
    const ctx = cv.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const width = cv.clientWidth, height = cv.clientHeight;
    if (!width || !height) return;
    if (cv.width !== Math.round(width * dpr) || cv.height !== Math.round(height * dpr)) {
      cv.width = Math.round(width * dpr);
      cv.height = Math.round(height * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const data = state;
    const bars = canvasBars(data);
    const model = data ? TC.overlayModel(data) : {fresh: false, withheldReason: "Live data unavailable — stand aside."};
    const liq = data ? TC.liquidityModel(data, timeframe) : null;
    let emptyText = "Waiting for live MT5 closed bars…";
    if (timeframe === "M1" && !bars.length) emptyText = "M1 data unavailable — no replay substitute.";
    if (data && timeframe === "M5" && !bars.length) emptyText = "Waiting for closed M5 candles.";
    const alertMarks = (model.fresh && timeframe === "M5")
      ? TC.alertMarkers(alertsState?.feed, bars)
      : [];
    TC.drawChart(ctx, {
      width, height, bars, model, liquidity: liq, show, alertMarks,
      priceDigits: priceDigits(),
      timeframe,
      hover,
      emptyText,
    });
  }

  // ------------------------------------------------------- liquidity beep

  function renderBeepControls() {
    const toggle = $("tc-beep-toggle");
    const status = $("tc-beep-status");
    if (!toggle || !status) return;
    const on = !!(beepPlayer && beepPlayer.isEnabled());
    toggle.setAttribute("aria-pressed", String(on));
    toggle.textContent = on ? "🔔 Beep: On" : "🔔 Beep: Off";
    status.textContent = on
      ? "On · WATCH = soft ping · HIGH = ascending double-tone · ALL PRESENT = confirmation ping"
      : "Off · click to enable · WATCH = soft ping · HIGH = ascending double-tone · ALL PRESENT = confirmation ping";
  }

  function maybeBeepLiquidity(nextLiq) {
    if (!nextLiq) { prevLiq = null; return; }
    if (Beep && beepPlayer) {
      const decision = Beep.liquidityBeepDecision(prevLiq, nextLiq);
      if (decision.beeps > 0 && beepPlayer.play(decision.beeps, {urgent: decision.urgent})) {
        const strip = $("tc-liq-strip");
        if (strip) {
          strip.classList.remove("beep-flash");
          void strip.offsetWidth; // restart the flash animation
          strip.classList.add("beep-flash");
          setTimeout(() => strip.classList.remove("beep-flash"), 1200);
        }
      }
    }
    prevLiq = nextLiq;
  }

  function maybeBeepQuickTest(data, liq) {
    const next = TC.quickTestModel(data, liq, Date.now());
    if (Beep && beepPlayer) {
      const decision = Beep.quickTestBeepDecision(prevQuickTest, next);
      if (decision.beeps > 0 && beepPlayer.playReady()) {
        const box = $("tc-quick-test");
        if (box) {
          box.classList.remove("beep-flash");
          void box.offsetWidth;
          box.classList.add("beep-flash");
          setTimeout(() => box.classList.remove("beep-flash"), 1200);
        }
      }
    }
    // Do not beep on the first fresh snapshot after page load/reconnect.
    prevQuickTest = next.fresh ? next : null;
  }

  // ---------------------------------------------------------------- update

  function renderQuickTest(data, liq) {
    const box = $("tc-quick-test");
    if (!box) return;
    const qt = TC.quickTestModel(data, liq, Date.now());
    box.className = `quick-test ${qt.state}`;
    if (!qt.fresh) {
      box.innerHTML = `<span class="note">🧪 Quick-test · ${esc(qt.headline)}</span>`;
      return;
    }
    // One-glance layout for fast scanning: big state word + countdown first,
    // everything else compressed to single lines. Detail stays in the
    // Liquidity card above; this panel is only the at-a-glance summary.
    const shortName = {fresh_feed: "Feed", level_not_high: "Risk", sweep_recent: "Sweep",
                       consensus_agrees: "Vote", timing_ready: "Timing"};
    const missing = qt.checks.filter(c => !c.ok).map(c => shortName[c.id] || c.id);
    const big = qt.state === "context-present" ? `🧪 ALL PRESENT · ${qt.potentialShort} — log your test`
      : qt.state === "blocked-high" ? "🛑 NO-TEST · HIGH risk — wait"
      : `⏳ WAIT — missing ${missing.join(", ")}`;
    const compact = qt.checks.map(c => `${c.ok ? "✓" : "✗"} ${esc(shortName[c.id] || c.id)}`).join(" · ");
    const sw = qt.latestSweep;
    const sweepTxt = sw
      ? `${esc(sw.sideContext || sw.kind)} · ${price(sw.price)} · wick ${price(sw.extreme)} · ${sw.ageMin != null ? `${number(sw.ageMin, 1)} min ago` : "—"}`
      : "no recent sweep";
    const plain = qt.latestSweep && qt.potentialShort.startsWith("Potential")
      ? `${qt.potentialLabel} — not a ${qt.latestSweep.sideContext === "buy-side" ? "buy" : "sell"} signal`
      : "No buy/sell potential right now";
    box.innerHTML = `
      <div style="font-size:16px;font-weight:800;margin-bottom:2px">${esc(big)}</div>
      <div style="font-size:14px;font-weight:700;margin-bottom:2px">👉 ${esc(plain)}</div>
      <div style="font-size:13px;margin-bottom:4px">Next M5 close: <b><span id="tc-quick-countdown">${esc(qt.countdownText)}</span></b></div>
      <div>${compact}</div>
      <div class="note" style="margin-top:2px">Sweep: ${sweepTxt} · Consensus: ${esc(qt.indication || "—")}${qt.votesFor != null ? ` (${qt.votesFor}/7)` : ""} · Risk: ${esc(qt.level === "high" ? "HIGH (thin/wide)" : qt.level)}</div>
      <div class="note">Hypothesis to log — not a buy/sell signal. Missing/HIGH = wait.</div>`;
  }

  function render() {
    const data = state || {};
    const model = data.live_status ? TC.overlayModel(data) : {fresh: false, withheldReason: "Waiting for the live MT5 feed.", plan: null, zones: [], orderBlocks: [], fvgs: [], events: [], swings: {high: null, low: null}, structureReady: false};
    const liq = data.live_status ? TC.liquidityModel(data, timeframe) : null;
    renderStatus(data);
    renderQuotes(data, model, liq);
    renderOverlayNote(data, model);
    renderTimeframeNote(data);
    renderAsOf(data);
    renderPlanSide(data, model);
    renderLiquiditySide(data, model, liq);
    renderQuickTest(data, liq);
    maybeBeepQuickTest(data, liq);
    maybeBeepLiquidity(liq);
    renderZonesSide(data, model);
    renderStructureSide(data, model);
    tick();
    redraw();
  }

  function tick() {
    const s = state?.live_status;
    const el = $("tc-countdown");
    const c = TC.countdown(s?.last_bar_utc, Date.now(), 5);
    el.textContent = s?.last_bar_utc ? TC.formatCountdown(c) : "Next close —";
    el.classList.toggle("overdue", !!(c.ok && c.overdue));
    const quickEl = $("tc-quick-countdown");
    if (quickEl) quickEl.textContent = s?.last_bar_utc ? TC.formatCountdown(c) : "—";
  }

  async function update() {
    if (fetching) return;
    fetching = true;
    try {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 8000);
      let data;
      try {
        const response = await fetch("/api/consensus", {cache: "no-store", signal: controller.signal});
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        data = await response.json();
      } finally { clearTimeout(timeout); }
      state = data;
      render();
    } catch (error) {
      console.error("Live trade chart update failed:", error);
      $("tc-status").className = "status bad";
      $("tc-status-text").textContent = "DASHBOARD ERROR";
      $("tc-overlay-note").className = "note warn";
      $("tc-overlay-note").textContent = "Dashboard unavailable — overlays withheld; stand aside.";
      state = null;
      prevLiq = null; // reconnect must not beep for state we did not watch arrive
      prevQuickTest = null;
      $("tc-plan").innerHTML = '<div class="empty"><b>Dashboard unavailable</b>Stand aside.</div>';
      $("tc-tracker").innerHTML = '<div class="empty">No reference plan.</div>';
      $("tc-liq-strip").className = "liq-strip withheld";
      $("tc-liq-strip").innerHTML = '<span class="liq-dot"></span><span><b>LIQUIDITY PROXIES</b> · withheld (dashboard unavailable)</span>';
      $("tc-liquidity").innerHTML = '<div class="empty">Dashboard unavailable.</div>';
      { const q = $("tc-quick-test"); if (q) { q.className = "quick-test withheld"; q.innerHTML = '<span class="note">🧪 Quick-test · dashboard unavailable</span>'; } }
      $("tc-zones").innerHTML = '<div class="empty">Dashboard unavailable.</div>';
      $("tc-structure").innerHTML = '<div class="empty">Dashboard unavailable.</div>';
      redraw();
    } finally { fetching = false; }
  }

  async function updateAlerts() {
    if (alertsFetching) return;
    alertsFetching = true;
    try {
      const r = await fetch("/api/live-alerts", {cache: "no-store"});
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      alertsState = await r.json();
    } catch (_) {
      alertsState = null;
    } finally {
      alertsFetching = false;
      renderAlertsSide();
      redraw();
    }
  }

  // ---------------------------------------------------------------- events

  function setHover(event) {
    const cv = $("trade-chart");
    const rect = cv.getBoundingClientRect();
    hover = {x: event.clientX - rect.left, y: event.clientY - rect.top};
    redraw();
  }
  $("trade-chart").addEventListener("mousemove", setHover);
  $("trade-chart").addEventListener("mouseleave", () => { hover = null; redraw(); });
  $("trade-chart").addEventListener("touchstart", e => { if (e.touches[0]) { setHover(e.touches[0]); e.preventDefault(); } }, {passive: false});
  $("trade-chart").addEventListener("touchmove", e => { if (e.touches[0]) { setHover(e.touches[0]); e.preventDefault(); } }, {passive: false});
  $("trade-chart").addEventListener("touchend", () => { hover = null; redraw(); });

  $("tc-m5").onclick = () => { timeframe = "M5"; render(); };
  $("tc-m1").onclick = () => { timeframe = "M1"; render(); };

  const beepToggle = $("tc-beep-toggle");
  if (beepToggle) {
    beepToggle.addEventListener("click", () => {
      if (!beepPlayer) return;
      beepPlayer.setEnabled(!beepPlayer.isEnabled());
      renderBeepControls();
    });
  }
  const beepTest = $("tc-beep-test");
  if (beepTest) {
    beepTest.addEventListener("click", () => {
      if (beepPlayer) beepPlayer.test();
    });
  }
  // Browsers keep AudioContext suspended until a gesture: unlock on any
  // first interaction when the beep was left enabled from a previous visit.
  document.addEventListener("pointerdown", () => { if (beepPlayer) beepPlayer.unlock(); }, {passive: true});
  renderBeepControls();

  document.querySelectorAll(".toggle[data-layer]").forEach(btn => {
    btn.addEventListener("click", () => {
      const layer = btn.dataset.layer;
      show[layer] = !show[layer];
      btn.setAttribute("aria-pressed", String(show[layer]));
      redraw();
    });
  });

  window.addEventListener("resize", redraw);
  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(redraw);
    ro.observe($("trade-chart"));
  }
  function scheduleUpdate() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      await update();
      scheduleUpdate();
    }, document.hidden ? 15000 : 2000);
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      update();
      updateAlerts();
      tick();
    }
    scheduleUpdate();
  });

  tick();
  update().finally(scheduleUpdate);
  updateAlerts();
  setInterval(tick, 1000);
  setInterval(updateAlerts, 10000);
})();
