(() => {
  const $ = id => document.getElementById(id);
  const UI = window.GoldUI;
  const Beep = window.GoldLiquidityBeep;
  let state = null, fetching = false, chartTimeframe = "M5";
  let prevSweepModel = null;
  const beepPlayer = Beep ? Beep.createPlayer() : null;
  const esc = UI.esc;
  const number = UI.number;
  const priceDigits = () => UI.priceDigits(state?.live_status?.point_size);
  const price = v => UI.formatPrice(v, state?.live_status?.point_size);
  const timeText = UI.timeText;

  function renderStatus(data) {
    const s = data.live_status || {};
    const pill = $("status");
    pill.className = "status";
    let label;
    if (!s.configured) { label = "SETUP REQUIRED"; pill.classList.add("bad"); }
    else if (!s.active || !s.connected) { label = s.active ? "DISCONNECTED" : "WAITING FOR MT5"; pill.classList.add(s.active ? "bad" : "warn"); }
    else if (!s.quote_fresh || s.market_data_stale) { label = "STALE DATA"; pill.classList.add("warn"); }
    else { label = "LIVE · READ ONLY"; pill.classList.add("live"); }
    $("status-text").textContent = label;
    $("last-bar").textContent = s.last_bar_utc ? `Last closed bar · ${timeText(s.last_bar_utc)} UTC` : "No live closed bar received";
    $("freshness").textContent = s.active
      ? `snapshot ${s.received_age_seconds}s ago · quote ${s.quote_age_seconds}s ago · ${s.bars} bars loaded`
      : s.configured ? `waiting for ${s.expected_symbol || "GOLD"} M5 bridge snapshot` : "live bridge is disabled on the server";
    const bridgeNote = $("bridge-note");
    if (bridgeNote) {
      const show = !(s.active === true && s.connected === true);
      bridgeNote.style.display = show ? "" : "none";
      if (show) {
        const parts = [];
        if (s.last_accepted_at) parts.push(`last accepted snapshot ${timeText(s.last_accepted_at)} UTC`);
        if (s.last_ingest_result === "rejected" && s.last_ingest_at)
          parts.push(`last attempt rejected ${timeText(s.last_ingest_at)} UTC: ${s.last_ingest_reason || "invalid request"}`);
        if (s.server_started_at) parts.push(`server started ${timeText(s.server_started_at)} UTC`);
        if (s.ingest_rejects_since_start)
          parts.push(`${s.ingest_rejects_since_start} rejected since start`);
        bridgeNote.textContent = (s.hint || "Waiting for the MT5 bridge snapshot.")
          + (parts.length ? ` · ${parts.join(" · ")}` : "");
      }
    }
    $("build").textContent = data.build?.commit ? `build ${data.build.commit}` : "Read-only · no orders";
  }

  function renderDecision(data) {
    const timing = data.timing || {status:"NO TRADE",reason:data.reason || "Waiting for MT5"};
    const s = data.live_status || {};
    const quote = data.quote || s;
    const status = timing.status || "NO TRADE";
    const ready = false; // Technical agreement is never presented as trade approval.
    const wait = status.startsWith("WAIT");
    $("timing-state").textContent = status;
    $("timing-state").className = `timing-state ${ready ? "ready" : wait ? "wait" : "no"}`;
    $("timing-reason").textContent = timing.reason || data.reason || "Waiting for a live setup.";
    $("direction").textContent = data.ready
      ? `${data.indication} LEAN ONLY · NOT TRADE APPROVAL`
      : "WAITING FOR LIVE MT5";
    $("direction").className = "signal hold";

    const bid = quote.bid, ask = quote.ask;
    const mid = bid != null && ask != null ? (Number(bid) + Number(ask)) / 2 : null;
    $("bid").textContent = price(bid);
    $("ask").textContent = price(ask);
    $("spread").textContent = bid != null && ask != null ? `$${price(Number(ask) - Number(bid))}` : "—";
    $("mid-price").innerHTML = `${price(mid)}<small>live bid/ask midpoint</small>`;
    $("closed-price").textContent = price(data.price);
    $("chart-asof").textContent = data.time ? `Last closed · ${timeText(data.time)} UTC` : "Waiting for closed candles";

    if (!data.ready) {
      $("vote-summary").innerHTML = "";
      $("vote-count").textContent = "";
      $("vote-list").innerHTML = `<div class="empty"><b>No live votes yet</b>${esc(data.reason || "The dashboard will not substitute bundled history.")}</div>`;
      $("plan").innerHTML = `<div class="empty"><b>Waiting for a valid live setup</b>Entry, stop and targets appear after the feed has enough closed bars and a directional lean.</div>`;
      $("metrics").innerHTML = `<div class="empty"><b>Waiting for data</b>Technical context appears after the live feed warms up.</div>`;
      return;
    }

    $("vote-summary").innerHTML = `<span class="pill buy">BUY ${data.buy_votes}</span><span class="pill sell">SELL ${data.sell_votes}</span><span class="pill neutral">NEUTRAL ${data.neutral_votes}</span><span class="pill">${data.majority_required}/${data.total_votes} for direction</span>`;
    $("vote-count").textContent = `· ${data.buy_votes} buy / ${data.sell_votes} sell / ${data.neutral_votes} neutral`;
    $("vote-list").innerHTML = (data.votes || []).map(v => `<article class="vote"><div class="name">${esc(v.name)}</div><span class="badge ${esc(v.vote)}">${esc(v.vote)}</span><div class="detail">${esc(v.detail)}</div></article>`).join("");
    renderPlan(data);
    renderMetrics(data);
  }

  function renderPlan(data) {
    const plan = data.levels;
    if (!plan) {
      $("plan").innerHTML = `<div class="empty"><b>No directional lean</b>The tools are split; there is no sensible SL/TP plan yet.</div>`;
      return;
    }
    const backed = plan.status === "consensus";
    const slLabel = plan.sl_source ? `Stop loss · ${plan.sl_source}` : "Stop loss · swing + ATR";
    const tpSrc = Array.isArray(plan.tp_sources) ? plan.tp_sources : ["1R", "1.5R", "2R"];
    const tpLabels = [0, 1, 2].map(i => {
      const src = tpSrc[i] || `${[1, 1.5, 2][i]}R`;
      return src === "structure" ? `TP${i + 1} · structure` : `TP${i + 1} · ${src}`;
    });
    $("plan").innerHTML = `<div class="planstatus">${backed ? "Technical majority only · not trade approval" : "Directional lean only · not a majority"} · reference uses live ${plan.side === "long" ? "ask" : "bid"} · risk ${price(plan.risk)}</div>
      <div class="levelgrid"><div class="level entry"><label>${plan.side === "long" ? "BUY entry reference" : "SELL entry reference"}</label><b>${price(plan.entry)}</b></div>
      <div class="level stop"><label>${esc(slLabel)}</label><b>${price(plan.stop)}</b></div>
      <div class="level target"><label>${esc(tpLabels[0])}</label><b>${price(plan.targets[0])}</b></div>
      <div class="level target"><label>${esc(tpLabels[1])}</label><b>${price(plan.targets[1])}</b></div>
      <div class="level target"><label>${esc(tpLabels[2])}</label><b>${price(plan.targets[2])}</b></div></div>
      <div class="caution">Planning guide only—not an order. SL/TP are anchored to confirmed chart structure when available (fallback: recent swing / ATR R-multiples). ${backed ? "Technical majority only; account-level risk is unverified and the dashboard deliberately remains WAIT." : "No majority: treat these as provisional levels and wait."}</div>`;
  }

  function metric(label, value, note = "") {
    return `<div class="metric"><label>${esc(label)}</label><strong>${esc(value)}</strong><small>${esc(note)}</small></div>`;
  }

  function renderMetrics(data) {
    const f = data.facts || {}, s = data.live_status || {}, session = data.session || {};
    const liveSpread = s.spread;
    const spreadAtr = liveSpread != null && data.atr ? Number(liveSpread) / Number(data.atr) : null;
    const trendName = t => t?.direction === "unknown" ? `warming · ${t.bars} bars`
      : `${t?.direction || "—"} · EMA20 ${price(t?.ema20)} / EMA50 ${price(t?.ema50)}`;
    const range = f.range_low_20 != null ? `${price(f.range_low_20)} — ${price(f.range_high_20)}` : "—";
    const value = f.poc != null ? `POC ${price(f.poc)} · VA ${price(f.val)}–${price(f.vah)}` : "—";
    const sessionTxt = session.name ? `${session.name} · ${session.date}` : "—";
    $("metrics").innerHTML = [
      metric("M5 trend", `${f.trend || "—"} · EMA20/50`, `${price(f.ema20)} / ${price(f.ema50)}`),
      metric("M15 context", trendName(f.trend_15m), f.trend_15m?.reason || "Completed, gap-free M15 buckets"),
      metric("H1 context", trendName(f.trend_1h), f.trend_1h?.direction === "unknown" ? (f.trend_1h?.reason || "More complete closed H1 bars needed") : "Completed, gap-free H1 buckets"),
      metric("RSI · momentum", f.rsi14 == null ? "—" : number(f.rsi14, 1), "14-bar relative strength"),
      metric("MACD · momentum", f.macd_histogram == null ? "—" : number(f.macd_histogram, 3), `line ${number(f.macd_line, 3)}`),
      metric("Session VWAP", price(f.vwap), f.vwap == null ? "unavailable" : `Δ price ${price(Number(data.price) - Number(f.vwap))}`),
      metric("Volume profile", value, "rolling POC / value area"),
      metric("Volatility · ATR", price(data.atr), "14 closed-bar ATR"),
      metric("20-bar range", range, "recent structure / breakout area"),
      metric("Volume activity", `${number(f.relative_volume, 2)}×`, "relative to prior 20 M5 bars"),
      metric("Live spread / ATR", liveSpread == null ? "—" : `$${number(liveSpread, 3)} · ${number(spreadAtr, 2)}×`, "entry timing limit: 0.25 ATR"),
      metric("Session", sessionTxt, `${session.bars || 0} bars · range ${price(session.low)}–${price(session.high)}`),
    ].join("");
  }

  function drawChart(data) {
    const cv = $("chart"), ctx = cv.getContext("2d"), dpr = window.devicePixelRatio || 1;
    const width = cv.clientWidth, height = cv.clientHeight;
    if (!width || !height) return;
    if (cv.width !== Math.round(width*dpr) || cv.height !== Math.round(height*dpr)) {
      cv.width = Math.round(width*dpr); cv.height = Math.round(height*dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0,0,width,height);
    const m1 = chartTimeframe === "M1";
    const bars = (m1 ? data?.chart_m1 : data?.chart) || [];
    const status = data?.m1_status;
    $("chart-title").textContent = "GOLD · " + chartTimeframe;
    $("chart-m5").setAttribute("aria-pressed", String(!m1));
    $("chart-m1").setAttribute("aria-pressed", String(m1));
    $("chart-timeframe-note").textContent = m1
      ? "1-minute closed candles for context only. The decision checklist, zones, levels and alerts remain based on 5-minute bars." + (status?.gaps ? " Gaps in M1 history: " + status.gaps + "." : "")
      : "Chart and checklist use closed 5-minute bars.";
    if (!bars.length) {
      $("chart-zones").textContent = "No live zones to display.";
      $("chart-asof").textContent = m1 ? (status?.reason || "Waiting for M1 from the updated MT5 bridge.") : "Waiting for closed M5 candles.";
      ctx.fillStyle = "#93a1b2";ctx.font="13px system-ui";ctx.fillText(m1 ? "M1 data unavailable — no replay substitute." : "Waiting for live MT5 closed bars…",18,32);return;
    }
    $("chart-asof").textContent = `Last ${chartTimeframe} closed · ${timeText(bars[bars.length-1].time)} UTC`;
    const pad={l:18,r:92,t:18,b:22}, plotW=width-pad.l-pad.r, plotH=height-pad.t-pad.b;
    let hi=Math.max(...bars.map(b=>b.high)), lo=Math.min(...bars.map(b=>b.low));
    const levels=[];
    const live = data.live_status || {};
    const m5Fresh = live.active === true && live.connected === true && live.quote_fresh === true && live.market_data_stale === false;
    if(data.levels && m5Fresh){levels.push({p:data.levels.entry,n:"ENTRY",c:"#f0b429"},{p:data.levels.stop,n:"SL",c:"#ff657a"},
      ...data.levels.targets.map((p,i)=>({p,n:`TP${i+1}`,c:"#36d39a"})));}
    const q=data.live_status||{}; if(q.quote_fresh === true && q.connected === true && q.bid!=null&&q.ask!=null) levels.push({p:(q.bid+q.ask)/2,n:"MID",c:"#69a8ff"});
    for(const item of levels){hi=Math.max(hi,item.p);lo=Math.min(lo,item.p);}
    // Do not stretch the price axis to distant zones: keep candles readable.
    const padP=(hi-lo)*.08||1;hi+=padP;lo-=padP;
    const y=p=>pad.t+(hi-p)/(hi-lo)*plotH, step=plotW/bars.length, candleW=Math.max(2,Math.min(9,step*.62));
    ctx.font="10px system-ui";ctx.textBaseline="middle";
    for(let k=0;k<=4;k++){
      const v=hi-(hi-lo)*k/4, yy=y(v);
      ctx.strokeStyle="rgba(255,255,255,.07)";ctx.beginPath();ctx.moveTo(pad.l,yy);ctx.lineTo(width-pad.r,yy);ctx.stroke();
      ctx.fillStyle="#93a1b2";ctx.fillText(v.toFixed(priceDigits()),width-pad.r+7,yy);
    }
    const chartZones = ZoneVisuals.chartZones(data);
    $("chart-zones").innerHTML = chartZones.length ? chartZones.map(z =>
      `<span><b style="color:${z.side === "long" ? "var(--up)" : "var(--down)"}">${z.side === "long" ? "BUY" : "SELL"}</b> ${esc(z.kind)} · ${price(z.lo)}–${price(z.hi)}${z.hi < lo || z.lo > hi ? " · outside chart view" : ""}</span>`
    ).join("") : '<span>No valid live zones to display.</span>';
    // Zones are drawn behind candles and clipped to the visible price range.
    ctx.save();ctx.beginPath();ctx.rect(pad.l,pad.t,plotW,plotH);ctx.clip();
    for (const z of chartZones) {
      if (z.hi < lo || z.lo > hi) continue;
      const top = y(Math.min(z.hi,hi)), bottom = y(Math.max(z.lo,lo));
      ctx.fillStyle = z.side === "long" ? "rgba(54,211,154,.14)" : "rgba(255,101,122,.14)";
      ctx.fillRect(pad.l,top,plotW,Math.max(1,bottom-top));
      ctx.strokeStyle = z.side === "long" ? "rgba(54,211,154,.55)" : "rgba(255,101,122,.55)";
      ctx.setLineDash([3,4]);
      for (const edge of [top,bottom]) { ctx.beginPath();ctx.moveTo(pad.l,edge);ctx.lineTo(pad.l+plotW,edge);ctx.stroke(); }
      ctx.setLineDash([]);
    }
    ctx.restore();
    bars.forEach((b,i)=>{
      const x=pad.l+i*step+step/2, up=b.close>=b.open, color=up?"#36d39a":"#ff657a";
      ctx.strokeStyle=color;ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(x,y(b.high));ctx.lineTo(x,y(b.low));ctx.stroke();
      ctx.fillStyle=color;const top=y(Math.max(b.open,b.close)), bottom=y(Math.min(b.open,b.close));
      ctx.fillRect(x-candleW/2,top,candleW,Math.max(1.5,bottom-top));
    });
    for(const item of levels){
      const yy=y(item.p);ctx.strokeStyle=item.c;ctx.globalAlpha=.65;ctx.setLineDash(item.n==="MID"?[2,4]:[5,4]);
      ctx.beginPath();ctx.moveTo(pad.l,yy);ctx.lineTo(width-pad.r,yy);ctx.stroke();ctx.setLineDash([]);ctx.globalAlpha=1;
      ctx.fillStyle=item.c;ctx.font="700 10px system-ui";ctx.fillText(`${item.n} ${item.p.toFixed(priceDigits())}`,width-pad.r+7,yy);
    }
    // Structure marks: BOS/CHoCH levels on the latest closed bar only, drawn
    // faintly so they never compete with the candles or the plan levels.
    for(const m of (ZoneVisuals.structureMarks ? ZoneVisuals.structureMarks(data) : [])){
      const yy=y(m.level); if(yy<pad.t||yy>pad.t+plotH)continue;
      ctx.strokeStyle=m.direction==="up"?"rgba(54,211,154,.45)":"rgba(255,101,122,.45)";
      ctx.setLineDash([1,3]);ctx.beginPath();ctx.moveTo(pad.l,yy);ctx.lineTo(pad.l+plotW,yy);ctx.stroke();ctx.setLineDash([]);
      ctx.fillStyle=m.direction==="up"?"rgba(54,211,154,.85)":"rgba(255,101,122,.85)";
      ctx.font="700 9px system-ui";
      ctx.fillText(`${m.kind==="choch"?"CHoCH":"BOS"} ${m.direction==="up"?"▲":"▼"}`,pad.l+3,yy-6);
    }
    ctx.fillStyle="#93a1b2";ctx.font="10px system-ui";
    ctx.fillText(bars[0].time.replace("T"," ").slice(5,16),pad.l,height-5);
    ctx.fillText(bars[bars.length-1].time.replace("T"," ").slice(5,16),Math.max(pad.l,width-pad.r-95),height-5);
  }

  function renderGauge(data) {
    const g = ZoneVisuals.pipeline ? ZoneVisuals.pipeline(data) : null;
    if (!g || !Array.isArray(g.stages)) {
      $("gauge-grid").innerHTML = '<div class="empty">Gauge unavailable.</div>';
      return;
    }
    const labels = {ok: 'READY', warn: 'WATCH', bad: 'BLOCKED', off: 'WAITING'};
    $("gauge-grid").innerHTML = g.stages.map(s => {
      const badge = labels[s.state] || 'WAITING';
      return `<article class="gauge-stage ${esc(s.state || 'off')}" aria-label="${esc(s.label)} ${esc(badge)}">`
        + `<div class="gauge-step">${esc(s.label)}</div>`
        + `<span class="gauge-badge">${esc(badge)}</span>`
        + `<div class="gauge-head">${esc(s.headline || '—')}</div>`
        + `<div class="gauge-detail">${esc(s.detail || '')}</div>`
        + `</article>`;
    }).join('');
  }

  function renderStructure(data) {
    const st = data.structure;
    if (!st || !st.ready) {
      $("structure-state").textContent = "";
      $("structure-note").textContent = st?.reason || "Waiting for enough closed bars to label swings.";
      $("structure-character").textContent = "Character unavailable until the structure read is ready.";
      $("structure-facts").innerHTML = "";
      $("structure-events").innerHTML = '<li>No confirmed break yet.</li>';
      $("structure-sweeps").innerHTML = '<li>None on the recent closed bars.</li>';
      $("structure-order-blocks").innerHTML = '<li>None confirmed on recent closed bars.</li>';
      $("structure-hint").textContent = "Structure needs a warm, closed-bar feed. Nothing here places an order.";
      return;
    }
    const vote = st.vote === "BUY" ? "buy" : st.vote === "SELL" ? "sell" : "neutral";
    $("structure-state").innerHTML = ` · <span class="badge ${vote}">${esc(st.vote)}</span> ${esc(st.trend)}${st.choppy ? " · choppy" : ""}`;
    const last = st.last_event;
    $("structure-note").textContent = last
      ? `${st.state} · last break ${last.bars_ago === 0 ? "on the latest closed bar" : last.bars_ago + " bars ago"}${last.displacement ? "" : " (small body, no displacement)"}`
      : "No break of a confirmed swing yet — the sequence is still building.";
    const character = st.character;
    const change = character?.last_change;
    $("structure-character").textContent = !character
      ? "Character unavailable."
      : `Character: ${character.current} (${character.basis}). ` +
        (change ? `Last CHoCH: ${change.from} → ${change.to}, ${change.bars_ago} bars ago at ${price(change.level)}${change.displacement ? " · displacement" : " · small body"}. `
                : "No change recorded in the current lookback. ") +
        (change ? (character.fresh ? "Recent change. " : "Last change is stale. ") : "") +
        (character.history?.length > 1 ? `${character.history.length} changes in this lookback. ` : "") +
        (character.choppy ? "Recent breaks alternate; the sequence is choppy. " : "") +
        "Descriptive context, not a reversal signal.";
    const sh = st.swing_high, sl = st.swing_low;
    $("structure-facts").innerHTML = [
      metric("Swing high", sh ? price(sh.price) : "—", sh ? `pivot ${timeText(sh.time)} UTC${sh.confirmed ? "" : " · unconfirmed"}` : "none confirmed"),
      metric("Swing low", sl ? price(sl.price) : "—", sl ? `pivot ${timeText(sl.time)} UTC${sl.confirmed ? "" : " · unconfirmed"}` : "none confirmed"),
      metric("Sequence", st.trend, `${esc(st.strength)}-bar pivots · vote ${st.vote}`),
      metric("Open gaps (FVG)", String((st.fvgs || []).length), "unfilled 3-bar imbalances"),
    ].join("");
    $("structure-events").innerHTML = (st.events || []).length
      ? st.events.slice().reverse().map(e => `<li class="${e.direction}"><b>${esc(e.kind.toUpperCase())} ${e.direction === "up" ? "▲" : "▼"} ${price(e.level)}</b> · ${esc(timeText(e.time))} UTC${e.displacement ? " · displacement" : " · small body"}</li>`).join("")
      : '<li>No confirmed break yet.</li>';
    const rows = [
      ...(st.sweeps || []).map(x => `<li class="${x.direction === "up" ? "up" : "down"}"><b>${x.kind === "sweep_high" ? "High raid" : "Low raid"}</b> ${price(x.price)} · extreme ${price(x.extreme)} · ${esc(timeText(x.time))} UTC</li>`),
      ...(st.fvgs || []).map(g => `<li class="dim"><b>${g.side === "bullish" ? "Bullish" : "Bearish"} FVG</b> ${price(g.lo)}–${price(g.hi)} · unfilled</li>`),
    ];
    $("structure-sweeps").innerHTML = rows.length ? rows.join("") : '<li>None on the recent closed bars.</li>';
    const blocks = st.order_blocks || [];
    $("structure-order-blocks").innerHTML = blocks.length
      ? blocks.map(block => `<li class="${block.side === "bullish" ? "up" : "down"}"><b>${block.side === "bullish" ? "Bullish" : "Bearish"} · ${price(block.low)}–${price(block.high)}</b> · ${esc(String(block.break_kind || "break").toUpperCase())} at ${esc(timeText(block.formed_at))} UTC · ${esc(block.status)} · ${block.displacement_atr}× ATR${block.retested_at ? " · retested" : ""}${block.invalidated_at ? " · invalidated" : ""}</li>`).join("")
      : '<li>None confirmed on recent closed bars.</li>';
    $("structure-hint").textContent = st.hint;
  }

  function renderChoch(data) {
    const model = ZoneVisuals.chochModel ? ZoneVisuals.chochModel(data) : null;
    if (!model) return;
    const c = data.choch || {};
    const terminal = model.state === "INVALIDATED" || model.state === "EXPIRED";
    const badge = $("choch-state");
    if (badge) {
      badge.className = `badge ${model.tone || "NEUTRAL"}`;
      badge.textContent = model.label || "IDLE";
    }
    $("choch-note").textContent = model.detail
      ? `${model.headline} · ${model.detail}` : model.headline;
    $("choch-steps").innerHTML = model.steps.map(step =>
      `<span class="choch-step${step.current ? " current" : step.done ? " done" : ""}${terminal ? " dead" : ""}">${esc(step.label)}</span>`
    ).join("");
    const plan = model.plan;
    const targets = model.targets || [];
    $("choch-facts").innerHTML = [
      metric("State", model.label || "—", model.side ? `${model.side.toUpperCase()} setup` : "no direction"),
      metric("POI", c.poi ? `${c.poi.tf} ${c.poi.kind}` : "—",
        c.poi ? `${price(c.poi.lo)}–${price(c.poi.hi)} · ${esc(c.poi.mitigation)} · ${esc(c.poi.age_bars)} bars old` : "none armed"),
      metric("Entry zone", plan ? `${price(plan.lo)}–${price(plan.hi)}` : "—",
        plan ? (plan.kind === "fvg" ? "fresh FVG from the CHoCH leg" : "broken CHoCH level") : "not confirmed"),
      metric("Invalidation", plan && plan.stop != null ? price(plan.stop) : "—",
        plan ? esc(plan.stopBasis || "beyond the sweep extreme") : "no setup"),
      metric("TP1", targets[0] ? price(targets[0].price) : "—",
        targets[0] ? `${esc(targets[0].basis)} · ${number(targets[0].r, 2)}R` : "no opposing liquidity"),
      metric("Bars to expiry", c.bars_to_expiry != null ? `${c.bars_to_expiry} M5 bars` : "—",
        c.expires_in_bars != null ? `lifecycle limit ${c.expires_in_bars} bars` : "no live setup"),
    ].join("");
    $("choch-checks").innerHTML = model.checks.length
      ? model.checks.map(check =>
          `<li class="${check.passed ? "up" : "dim"}"><b>${check.passed ? "✓" : "·"} ${esc(check.name)}</b></li>`).join("")
      : '<li>Not evaluated yet.</li>';
    const planRows = [];
    if (plan) {
      planRows.push(`<li class="${model.side === "long" ? "up" : "down"}"><b>Entry zone ${price(plan.lo)}–${price(plan.hi)}</b> · mid ${price(plan.mid)} · retest ${esc(plan.retest || "waiting")}</li>`);
      planRows.push(`<li><b>Stop ${plan.stop != null ? price(plan.stop) : "—"}</b> · ${esc(plan.stopBasis || "beyond the sweep extreme")}</li>`);
      targets.forEach((target, i) => planRows.push(
        `<li class="dim"><b>TP${i + 1} ${price(target.price)}</b> · ${esc(target.basis)} · ${number(target.r, 2)}R</li>`));
    }
    $("choch-plan").innerHTML = planRows.length ? planRows.join("")
      : '<li>No confirmed setup — nothing to plan.</li>';
    if (plan && !model.alertable) {
      $("choch-plan").innerHTML += '<li class="dim"><b>Not alertable</b> · TP1 is under the R gate, so this stays on the dashboard and is not pushed.</li>';
    }
    $("choch-missing").innerHTML = model.missing.length
      ? model.missing.map(item => `<li class="dim">${esc(item)}</li>`).join("")
      : '<li class="dim">Nothing missing for the current state.</li>';
    $("choch-hint").textContent = [model.hint, model.alertText].filter(Boolean).join(" ");
  }

  function renderLondonZone(data) {
    const note = $("london-zone-note");
    if (!note) return;
    const model = ZoneVisuals.londonZoneModel ? ZoneVisuals.londonZoneModel(data) : null;
    if (!model) return;
    const badge = $("london-zone-state");
    if (badge) {
      badge.className = `badge ${model.tone || "NEUTRAL"}`;
      badge.textContent = `RESEARCH ONLY · ${model.label || "UNAVAILABLE"}`;
    }
    note.textContent = model.detail
      ? `${model.headline} · ${model.detail}` : model.headline;
    const sessionEl = $("london-zone-session");
    if (sessionEl) {
      sessionEl.textContent = [model.sessionText, model.configText].filter(Boolean).join(" · ")
        || "Session —";
    }
    $("london-zone-steps").innerHTML = model.steps.map(step =>
      `<span class="choch-step${step.current ? " current" : step.done ? " done" : ""}">${esc(step.label)}</span>`
    ).join("");
    const cand = model.candidate;
    const plan = model.plan;
    const fmtTime = v => v ? `${timeText(v)} UTC` : "—";
    $("london-zone-facts").innerHTML = [
      metric("State", model.state === "off" ? "UNAVAILABLE" : model.label, "research only · not a signal"),
      metric("Bullish demand zone", cand ? `${price(cand.lo)}–${price(cand.hi)}` : "—",
        cand ? `formed ${fmtTime(cand.formed_at)} · width ${price(cand.zone_width)}` : "no candidate today"),
      metric("Tap (closed overlap)", cand && cand.tapped_at ? fmtTime(cand.tapped_at) : "—",
        cand && cand.tapped_at ? `${cand.tap_count || 1} tap bar(s)` : "waiting for a closed M5 overlap"),
      metric("Confirmation close", cand && cand.confirmed_at ? fmtTime(cand.confirmed_at) : "—",
        cand && cand.confirmed_at ? "later bullish rejection close" : "no plan before this close"),
      metric("Hypothetical entry", plan ? price(plan.entry) : "—",
        plan ? `close ${price(plan.entry_raw_close)} + spread ${price(plan.assumed_spread)}/2 + slip ${price(plan.entry_slippage)}` : "reference only, not a fill"),
      metric("Stop (below zone + buffer)", plan ? price(plan.stop) : "—",
        plan ? esc(plan.stop_basis || "") : "zone low − buffer at confirmation"),
      metric("Target (confirmed resistance)", plan && plan.target != null ? price(plan.target) : "—",
        plan ? esc(plan.target_basis || "") : "no invented target"),
      metric("Risk / reward", plan && plan.risk != null ? `${number(plan.rr, 2)}R` : "—",
        plan ? `risk ${price(plan.risk)}${plan.reward != null ? ` · reward ${price(plan.reward)}` : ""}` : "levels pending"),
    ].join("");
    $("london-zone-checks").innerHTML = model.checks.length
      ? model.checks.map(check =>
          `<li class="${check.passed ? "up" : "dim"}"><b>${check.passed ? "✓" : "·"} ${esc(check.name)}</b></li>`).join("")
      : '<li>Not evaluated yet.</li>';
    const planRows = [];
    if (cand) {
      planRows.push(`<li class="up"><b>Zone ${price(cand.lo)}–${price(cand.hi)}</b> · bullish order-block candidate · formed ${fmtTime(cand.formed_at)}</li>`);
      if (cand.tapped_at) planRows.push(`<li><b>Tap ${fmtTime(cand.tapped_at)}</b> · closed M5 overlap (close held at/above zone low)</li>`);
      if (cand.invalidated_at) planRows.push(`<li class="down"><b>Invalidated ${fmtTime(cand.invalidated_at)}</b> · closed below the zone low</li>`);
    }
    if (plan) {
      planRows.push(`<li><b>Entry reference ${price(plan.entry)}</b> · confirmation close ${price(plan.entry_raw_close)} + assumed spread ${price(plan.assumed_spread)}/2 + slippage ${price(plan.entry_slippage)} (not a fill)</li>`);
      planRows.push(`<li><b>Stop ${price(plan.stop)}</b> · ${esc(plan.stop_basis || "below zone plus buffer")}</li>`);
      planRows.push(`<li><b>Target ${plan.target != null ? price(plan.target) : "— none invented —"}</b> · ${esc(plan.target_basis || "")}${plan.rr != null ? ` · ${number(plan.rr, 2)}R` : ""}</li>`);
      if (plan.valid === false) planRows.push('<li class="down"><b>Plan rejected</b> · no hypothetical entry is recorded.</li>');
    }
    $("london-zone-plan").innerHTML = planRows.length ? planRows.join("")
      : '<li>No confirmed candidate — nothing to plan.</li>';
    $("london-zone-missing").innerHTML = model.missing.length
      ? model.missing.map(item => `<li class="dim">${esc(item)}</li>`).join("")
      : '<li class="dim">Nothing missing for the current state.</li>';
    const hint = $("london-zone-hint");
    if (hint) hint.textContent = [model.hint, model.alertText].filter(Boolean).join(" ");
  }

  function renderNewHigh(data) {
    const note = $("new-high-note");
    if (!note) return;
    const model = ZoneVisuals.newHighModel ? ZoneVisuals.newHighModel(data) : null;
    if (!model) return;
    const badge = $("new-high-state");
    if (badge) {
      badge.className = `badge ${model.tone || "NEUTRAL"}`;
      badge.textContent = `RESEARCH ONLY · FROZEN LEAD · ${model.label || "UNAVAILABLE"}`;
    }
    note.textContent = model.detail
      ? `${model.headline} · ${model.detail}` : model.headline;
    const configEl = $("new-high-config");
    if (configEl) {
      configEl.textContent = model.configText
        ? `Frozen rule · ${model.configText}`
        : "Frozen rule — configuration not reported by the server.";
    }
    const stepsEl = $("new-high-steps");
    if (stepsEl) {
      stepsEl.innerHTML = model.steps.map(step =>
        `<span class="choch-step${step.current ? " current" : step.done ? " done" : ""}">${esc(step.label)}</span>`
      ).join("");
    }
    const plan = model.plan;
    const fmtTime = v => v ? `${timeText(v)} UTC` : "—";
    const mult = v => v == null ? "—" : `${number(v, 2)}× H1 ATR`;
    const windowText = model.dayBars != null && model.lookbackDays != null
      ? `${number(model.dayBars, 0)} M5 bars/day · ${number(model.lookbackDays, 0)} prior days` : "—";
    $("new-high-facts").innerHTML = [
      metric("State", model.status || model.label,
        model.enabled ? "frozen lead · not a trade approval" : "off / unavailable"),
      metric("Reason", model.ready ? "trigger bar" : (model.reason || "—"),
        model.ready ? "latest closed M5 bar is the trigger" : "as reported by the server"),
      metric("Rule window", windowText, "last day vs prior days"),
      metric("Stop multiple", mult(model.stopAtr), "× H1 ATR below entry"),
      metric("Target multiple", mult(model.targetAtr), "× H1 ATR above entry"),
      metric("Max hold", model.maxHoldHours != null ? `${number(model.maxHoldHours, 0)}h` : "—", "frozen rule"),
      metric("Entry reference", plan ? price(plan.entry) : "—",
        plan ? "next bar open approx. · reference only, not a fill" : "no trigger — no entry invented"),
      metric("Stop", plan ? price(plan.stop) : "—",
        plan ? "entry − stop multiple × H1 ATR" : "no trigger — no stop invented"),
      metric("Target", plan ? price(plan.target) : "—",
        plan ? "entry + target multiple × H1 ATR" : "no trigger — no target invented"),
      metric("H1 ATR", plan ? price(plan.atr1h) : "—",
        plan ? "H1 ATR reported with the trigger" : "reported only with a trigger"),
      metric("Trigger time", plan ? fmtTime(plan.time) : "—",
        plan ? "trigger close (UTC)" : "no trigger bar"),
    ].join("");
    const planRows = [];
    if (plan) {
      planRows.push(`<li class="up"><b>Entry reference ${price(plan.entry)}</b> · next bar open approx. · reference only, not a fill</li>`);
      planRows.push(`<li><b>Stop ${price(plan.stop)}</b>${model.stopAtr != null ? ` · ${mult(model.stopAtr)} below entry` : ""}</li>`);
      planRows.push(`<li><b>Target ${price(plan.target)}</b>${model.targetAtr != null ? ` · ${mult(model.targetAtr)} above entry` : ""}</li>`);
      planRows.push(`<li class="dim"><b>H1 ATR ${price(plan.atr1h)}</b> · trigger ${esc(fmtTime(plan.time))}</li>`);
    }
    $("new-high-plan").innerHTML = planRows.length ? planRows.join("")
      : '<li>No frozen-lead trigger — no entry, stop or target is shown.</li>';
    $("new-high-missing").innerHTML = model.ready
      ? '<li class="dim">Nothing missing for the trigger bar.</li>'
      : `<li class="dim">${esc(model.reason || "No reason reported by the server.")}</li>`;
    const hint = $("new-high-hint");
    if (hint) hint.textContent = model.hint || "";
  }

  function renderZones(data) {
    const g = data.zone_guide;
    if (!g || !g.ok) {
      $("zone-guide").innerHTML = `<div class="empty">${esc(g?.reason || "Waiting for connected, fresh MT5 history.")}</div>`;
      return;
    }
    const model = g.risk_model || {};
    const targetType = key => key === "level" ? "market level" : key === "projection" ? "projection" : "unverified";
    const zones = (g.zones || []).map(z => {
      const vals = [g.price, z.lo, z.hi, z.stop, z.t1];
      const lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1;
      const pct = v => Math.max(0, Math.min(100, (v - lo) / span * 100));
      const labels = {approach:"WAIT FOR PRICE", trigger:"WAIT FOR REJECTION", confirmed:"REJECTION OBSERVED", blocked:"STAND ASIDE"};
      return `<div class="zone-card ${z.side === "long" ? "long" : "short"}">
        <b>${z.side === "long" ? "BUY" : "SELL"} · ${esc(z.kind)}</b><div class="zone-meta">${esc(z.status)} · ${price(z.lo)}–${price(z.hi)}</div>
        <div class="zone-action">${esc(labels[z.guidance_state] || "WAIT")} · ${esc(z.action)}</div>
        <div class="zone-track" aria-label="Price scale, increasing left to right"><div class="zone-band" style="left:${pct(z.lo)}%;width:${pct(z.hi)-pct(z.lo)}%"></div><i class="zone-mark" style="left:${pct(z.stop)}%;background:var(--down)"></i><i class="zone-mark" style="left:${pct(z.t1)}%;background:var(--up)"></i><i class="zone-mark" style="left:${pct(g.price)}%;background:var(--gold2)"></i></div>
        <div class="zone-legend"><span>Zone ${price(z.lo)}–${price(z.hi)}</span><span>Stop ${price(z.stop)}</span><span>T1 ${price(z.t1)} (${number(z.rr1,1)}R · ${targetType(z.t1_source)})</span><span>Close ${price(g.price)}</span></div>
        <p class="zone-meta">T2 ${price(z.t2)} (${targetType(z.t2_source)}) · T3 ${price(z.t3)} (${targetType(z.t3_source)}) · Midpoint ${price(z.entry)} · ${z.tradeable ? "model sizing filter passed; actual risk unverified" : "model sizing filter blocked; actual risk unverified"}</p>
        <ul class="zone-missing">${(z.missing || []).map(m => `<li>${esc(m)}</li>`).join("")}</ul>
      </div>`;
    }).join("");
    $("zone-guide").innerHTML = `<div class="zone-note">Mode: ${esc(g.mode)} · value: ${esc(g.regime.name)} · last M5 close ${esc(g.time)} UTC${g.nofly.length ? " · NO-FLY: " + g.nofly.map(esc).join("; ") : ""} · planning model $${number(model.planning_balance_usd)} / ${number(model.risk_pct, 1)}% (not live account)</div><div class="zone-wrap">${zones || '<div class="empty">No zones — stand aside.</div>'}</div>`;
  }

  async function updateAlerts() {
    try {
      const r = await fetch("/api/live-alerts", {cache:"no-store"});
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const a = await r.json();
      $("alert-status").textContent = `${a.telegram_enabled ? "Telegram enabled" : a.telegram_opt_in ? "Telegram not configured" : "Telegram off (opt-in required)"} · ${a.feed_fresh ? "feed fresh" : "feed unavailable or stale"} · last processed ${a.last_processed || "none"}${a.warning ? " · " + a.warning : ""}`;
      $("live-alert-feed").innerHTML = (a.feed || []).slice(0, 5).map(e => `<div class="alert-line">${esc(e.time)} UTC · ${esc(e.text.replace(/<[^>]+>/g, ""))}${e.sent ? " · sent" : " · not sent"}</div>`).join("") || '<div class="zone-note">No live alerts yet.</div>';
    } catch (_) { $("alert-status").textContent = "Alert status unavailable"; }
  }

  // Liquidity beep on this page: 1 beep when a new sweep completes.
  // Shares the same on/off choice as /chart (same localStorage key).
  function renderBeepControls() {
    const toggle = $("beep-toggle");
    const status = $("beep-status");
    if (!toggle || !status) return;
    const on = !!(beepPlayer && beepPlayer.isEnabled());
    toggle.setAttribute("aria-pressed", String(on));
    toggle.textContent = on ? "🔔 Beep: On" : "🔔 Beep: Off";
    status.textContent = on
      ? "On · new sweep = soft ping · HIGH escalation = ascending double-tone"
      : "Off · click to enable · new sweep = soft ping · HIGH = ascending double-tone";
  }

  function maybeBeepSweep(data) {
    const st = data && data.structure;
    const sweeps = st && st.ready && Array.isArray(st.sweeps) ? st.sweeps : [];
    const next = {fresh: !!(st && st.ready), level: sweeps.length ? "watch" : "ok", sweeps, headline: ""};
    if (Beep && beepPlayer) {
      const decision = Beep.liquidityBeepDecision(prevSweepModel, next);
      if (decision.beeps > 0) beepPlayer.play(decision.beeps, {urgent: decision.urgent});
    }
    prevSweepModel = next;
  }

  function render(data) {
    state = data;
    const combined = ZoneVisuals.summary(data);
    $("combined-card").className = "card combined " + combined.state;
    $("combined-title").textContent = combined.title;
    $("combined-reason").textContent = combined.reason;
    renderGauge(data);
    renderStatus(data);
    renderDecision(data);
    renderZones(data);
    renderStructure(data);
    renderChoch(data);
    renderLondonZone(data);
    renderNewHigh(data);
    maybeBeepSweep(data);
    drawChart(data);
  }

  async function update() {
    if(fetching)return;fetching=true;
    try{
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 8000);
      let data;
      try {
        const response = await fetch("/api/consensus",{cache:"no-store",signal:controller.signal});
        if(!response.ok)throw new Error(`HTTP ${response.status}`);
        data = await response.json();
      } finally { clearTimeout(timeout); }
      render(data);
    }catch(error){
      console.error("Live consensus dashboard update failed:", error);
      $("status").className="status bad";$("status-text").textContent="DASHBOARD ERROR";
      $("timing-state").textContent="NO TRADE";$("timing-reason").textContent=error.message;
      $("zone-guide").innerHTML = '<div class="empty">Dashboard unavailable — stand aside.</div>';
      renderStructure({structure: null});
      renderChoch({choch: null});
      renderLondonZone({london_zone: null});
      renderNewHigh({new_high: null});
      renderGauge({live_status:{configured:true, active:false, connected:false, quote_fresh:false, market_data_stale:true},
                   timing:{status:"NO TRADE", reason:error.message},
                   zone_guide:{ok:false, reason:"Dashboard unavailable."},
                   structure:null, ready:false, reason:"Dashboard unavailable."});
      $("combined-card").className = "card combined wait";
      $("combined-title").textContent = "WAIT · DASHBOARD UNAVAILABLE";
      $("combined-reason").textContent = "Cannot verify fresh data or either checklist.";
      state = null;
      prevSweepModel = null; // reconnect must not beep for state we did not watch arrive
      drawChart({chart: []});
    }finally{fetching=false;}
  }
  let riskRequest = 0, riskClearTimer;
  $("risk-refresh").onclick = async () => {
    const id = ++riskRequest, output = $("risk-result");
    clearTimeout(riskClearTimer);
    output.textContent = "Checking current private estimate…";
    const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
    if (location.protocol !== "https:" && !local) {
      output.textContent = "Private access requires HTTPS (or a local browser connection).";
      return;
    }
    const key = $("risk-key").value;
    if (!key) { output.textContent = "Enter the separate private risk-access key."; return; }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch("/api/private-risk-estimate", {cache:"no-store", credentials:"omit",
        headers:{Authorization: `Bearer ${key}`}, signal:controller.signal});
      const data = await response.json();
      if (id !== riskRequest) return;
      if (!response.ok || !data.ok) {
        output.textContent = data.reason || data.error || "Private estimate unavailable.";
        return;
      }
      output.textContent = `INDICATIVE ONLY · ${data.side.toUpperCase()} ${data.lots} lots · estimated loss ${data.estimated_loss} ${data.currency} · budget ${data.budget} ${data.currency} (${data.risk_percent}% of equity; max ${data.max_lots} lots) · quote ${data.entry_quote}, stop ${data.stop} · quote time ${data.quote_time_utc} UTC. Not an order or risk verification.`;
      riskClearTimer = setTimeout(() => {
        if (id === riskRequest) output.textContent = "Estimate expired — request a fresh estimate.";
      }, 10000);
    } catch (_) {
      if (id === riskRequest) output.textContent = "Private estimate unavailable — stand aside.";
    } finally { clearTimeout(timeout); }
  };

  let pollTimer = null;
  function scheduleUpdate() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      await update();
      scheduleUpdate();
    }, document.hidden ? 15000 : 2000);
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) { update(); updateAlerts(); }
    scheduleUpdate();
  });

  $("chart-m5").onclick = () => { chartTimeframe = "M5"; drawChart(state || {}); };
  $("chart-m1").onclick = () => { chartTimeframe = "M1"; drawChart(state || {}); };

  const beepToggle = $("beep-toggle");
  if (beepToggle) {
    beepToggle.addEventListener("click", () => {
      if (!beepPlayer) return;
      beepPlayer.setEnabled(!beepPlayer.isEnabled());
      renderBeepControls();
    });
  }
  const beepTest = $("beep-test");
  if (beepTest) {
    beepTest.addEventListener("click", () => {
      if (beepPlayer) beepPlayer.test();
    });
  }
  // Browsers keep AudioContext suspended until a gesture: unlock on any
  // first interaction when the beep was left enabled from a previous visit.
  document.addEventListener("pointerdown", () => { if (beepPlayer) beepPlayer.unlock(); }, {passive: true});
  renderBeepControls();

  window.addEventListener("resize", () => state && drawChart(state));
  update().finally(scheduleUpdate);
  updateAlerts();
  setInterval(updateAlerts, 10000);
})();
