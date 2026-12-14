(() => {
  const $ = id => document.getElementById(id);
  let state = null, fetching = false, chartTimeframe = "M5";
  const esc = v => String(v ?? "—").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));
  const number = (v, d = 2) => v == null || !Number.isFinite(Number(v)) ? "—" : Number(v).toFixed(d);
  const priceDigits = () => {
    const point = Number(state?.live_status?.point_size || 0.01);
    const text = point.toFixed(8).replace(/0+$/, "").replace(/\.$/, "");
    return Math.max(0, Math.min(6, (text.split(".")[1] || "").length));
  };
  const price = v => v == null || !Number.isFinite(Number(v)) ? "—" : Number(v).toFixed(priceDigits());
  const timeText = v => v ? String(v).replace("T", " ").slice(0, 19) : "—";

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
    const ready = status.includes("ENTRY WINDOW");
    const wait = status.startsWith("WAIT");
    $("timing-state").textContent = status;
    $("timing-state").className = `timing-state ${ready ? "ready" : wait ? "wait" : "no"}`;
    $("timing-reason").textContent = timing.reason || data.reason || "Waiting for a live setup.";
    $("direction").textContent = data.ready
      ? `${data.indication} · LEAN ${data.lean}`
      : "WAITING FOR LIVE MT5";
    $("direction").className = `signal ${data.indication === "BUY" ? "buy" : data.indication === "SELL" ? "sell" : "hold"}`;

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
    $("plan").innerHTML = `<div class="planstatus">${backed ? "4-of-7 majority-backed guide" : "Directional lean only · not a majority"} · reference uses live ${plan.side === "long" ? "ask" : "bid"} · risk ${price(plan.risk)}</div>
      <div class="levelgrid"><div class="level entry"><label>${plan.side === "long" ? "BUY entry reference" : "SELL entry reference"}</label><b>${price(plan.entry)}</b></div>
      <div class="level stop"><label>${esc(slLabel)}</label><b>${price(plan.stop)}</b></div>
      <div class="level target"><label>${esc(tpLabels[0])}</label><b>${price(plan.targets[0])}</b></div>
      <div class="level target"><label>${esc(tpLabels[1])}</label><b>${price(plan.targets[1])}</b></div>
      <div class="level target"><label>${esc(tpLabels[2])}</label><b>${price(plan.targets[2])}</b></div></div>
      <div class="caution">Planning guide only—not an order. SL/TP are anchored to confirmed chart structure when available (fallback: recent swing / ATR R-multiples). ${backed ? "The entry window is still governed by live-feed freshness, candle confirmation, spread and higher-timeframe checks." : "No majority: treat these as provisional levels and wait."}</div>`;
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
      $("structure-facts").innerHTML = "";
      $("structure-events").innerHTML = '<li>No confirmed break yet.</li>';
      $("structure-sweeps").innerHTML = '<li>None on the recent closed bars.</li>';
      $("structure-hint").textContent = "Structure needs a warm, closed-bar feed. Nothing here places an order.";
      return;
    }
    const vote = st.vote === "BUY" ? "buy" : st.vote === "SELL" ? "sell" : "neutral";
    $("structure-state").innerHTML = ` · <span class="badge ${vote}">${esc(st.vote)}</span> ${esc(st.trend)}${st.choppy ? " · choppy" : ""}`;
    const last = st.last_event;
    $("structure-note").textContent = last
      ? `${st.state} · last break ${last.bars_ago === 0 ? "on the latest closed bar" : last.bars_ago + " bars ago"}${last.displacement ? "" : " (small body, no displacement)"}`
      : "No break of a confirmed swing yet — the sequence is still building.";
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
    $("structure-hint").textContent = st.hint;
  }

  // Change of character: what the market's character was, what it is now,
  // and how fresh that transition is. Descriptive only — it never touches the
  // 4-of-7 majority or the entry window.
  const CHAR_LABEL = {bullish: "Bullish", bearish: "Bearish", ranging: "Ranging"};

  function renderCharacter(data) {
    const st = data.structure;
    const ch = st && st.ready ? st.character : null;
    if (!ch) {
      $("character-state").textContent = "";
      $("character-note").textContent = (st && st.reason) || "Waiting for enough closed bars to read the character.";
      $("character-facts").innerHTML = "";
      $("character-history").innerHTML = '<li>No character change recorded yet.</li>';
      $("character-shift").style.display = "none";
      $("character-hint").textContent = "A character change is a hypothesis about how price has been behaving, not a reversal signal and not a prediction that the new character holds. It is excluded from the 4-of-7 majority and does not open the entry window.";
      return;
    }
    $("character-shift").style.display = "";
    const last = ch.last_change;
    const before = last ? last.from : null;
    const after = ch.current;
    const badge = ch.fresh ? '<span class="char-fresh">FRESH</span>'
      : (ch.stale ? '<span class="char-fresh stale">STALE</span>' : "");
    $("character-state").innerHTML = ` · ${esc(CHAR_LABEL[after] || after)}${badge}`;

    const beforeBox = $("character-before"), afterBox = $("character-after");
    beforeBox.className = "char-box" + (before ? " " + before : "");
    afterBox.className = "char-box " + (after || "ranging");
    beforeBox.querySelector("b").textContent = before ? (CHAR_LABEL[before] || before) : "—";
    afterBox.querySelector("b").textContent = CHAR_LABEL[after] || after || "—";
    const arrow = $("character-arrow");
    arrow.className = "char-arrow" + (last ? " " + last.direction : "");
    arrow.textContent = last ? (last.direction === "up" ? "→" : "←") : "→";

    if (!last) {
      $("character-note").textContent = `Character reads as ${CHAR_LABEL[after] || after}. No character change has been confirmed yet — the sequence is still building.`;
    } else {
      const ago = last.bars_ago === 0 ? "on the latest closed bar" : `${last.bars_ago} bars ago`;
      $("character-note").textContent =
        `Character changed ${CHAR_LABEL[last.from] || last.from} → ${CHAR_LABEL[last.to] || last.to} ${ago} `
        + `by a ${last.kind === "choch" ? "CHoCH" : "break"} at ${price(last.level)}`
        + (last.displacement ? " with displacement" : " on a small body (no displacement)")
        + (ch.fresh ? ". This is a recent change; the new character is still unproven."
                     : ". This change is old enough to be background context, not a fresh signal.");
    }

    $("character-facts").innerHTML = [
      metric("Current character", CHAR_LABEL[after] || after, "read from confirmed swing sequence"),
      metric("Character changes", String(ch.changes ?? 0), "transitions in the read window"),
      metric("Last change", last ? (last.direction === "up" ? "▲ up" : "▼ down") : "—",
        last ? `${last.kind === "choch" ? "CHoCH" : "break"} · ${last.bars_ago} bars ago` : "none recorded"),
      metric("Displacement", last ? (last.displacement ? "Confirmed" : "Weak") : "—",
        last ? (last.displacement ? "body ≥ 0.25 ATR" : "small body — weaker break") : "no recent change"),
    ].join("");

    const hist = Array.isArray(ch.history) ? ch.history : [];
    $("character-history").innerHTML = hist.length
      ? hist.slice().reverse().map(c => {
          const dir = c.direction === "up" ? "up" : "down";
          return `<li class="${dir}"><b>${esc(CHAR_LABEL[c.from] || c.from)} → ${esc(CHAR_LABEL[c.to] || c.to)}</b> `
            + `· ${esc(c.kind === "choch" ? "CHoCH" : "break")} ${c.direction === "up" ? "▲" : "▼"} ${price(c.level)}`
            + ` · ${esc(timeText(c.time))} UTC${c.displacement ? " · displacement" : " · small body"}</li>`;
        }).join("")
      : '<li>No character change recorded yet.</li>';

    const hint = $("character-hint");
    hint.textContent = (last && ch.fresh)
      ? "A fresh character change is a hypothesis that the old character has ended — it is not a reversal signal, not a prediction that the new character holds, and it does not open the entry window. It is excluded from the 4-of-7 majority."
      : "A character change is a hypothesis about how price has been behaving, not a reversal signal and not a prediction that the new character holds. It is excluded from the 4-of-7 majority and does not open the entry window.";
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
      const EVENT_LABEL = {STALK:"STALK", TRIGGER:"REJECTION", STOP:"STOP", TARGET:"TARGET",
        INVALID:"INVALID", CANCEL:"CANCEL", MODE:"MODE", CHARACTER:"CHARACTER"};
      $("live-alert-feed").innerHTML = (a.feed || []).slice(0, 5).map(e => `<div class="alert-line"><b>${esc(EVENT_LABEL[e.event] || e.event)}</b> · ${esc(e.time)} UTC · ${esc(e.text.replace(/<[^>]+>/g, ""))}${e.sent ? " · sent" : " · not sent"}</div>`).join("") || '<div class="zone-note">No live alerts yet.</div>';
    } catch (_) { $("alert-status").textContent = "Alert status unavailable"; }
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
    renderCharacter(data);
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
      renderCharacter({structure: null});
      renderGauge({live_status:{configured:true, active:false, connected:false, quote_fresh:false, market_data_stale:true},
                   timing:{status:"NO TRADE", reason:error.message},
                   zone_guide:{ok:false, reason:"Dashboard unavailable."},
                   structure:null, ready:false, reason:"Dashboard unavailable."});
      $("combined-card").className = "card combined wait";
      $("combined-title").textContent = "WAIT · DASHBOARD UNAVAILABLE";
      $("combined-reason").textContent = "Cannot verify fresh data or either checklist.";
      state = null;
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

  $("chart-m5").onclick = () => { chartTimeframe = "M5"; drawChart(state || {}); };
  $("chart-m1").onclick = () => { chartTimeframe = "M1"; drawChart(state || {}); };
  window.addEventListener("resize",()=>state&&drawChart(state));
  update();setInterval(update,2000); updateAlerts();setInterval(updateAlerts,10000);
})();
