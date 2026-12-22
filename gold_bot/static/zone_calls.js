(() => {
  const $ = id => document.getElementById(id);
  const UI = window.GoldUI;
  const ZoneVisuals = window.ZoneVisuals;
  const Beep = window.GoldLiquidityBeep;
  let prevModel = null;
  let lastCallText = "";
  let signals;              // what the server last said; false hides every call
  const beepPlayer = Beep ? Beep.createPlayer() : null;
  const esc = UI.esc;
  const number = UI.number;
  const priceDigits = () => UI.priceDigits(state?.live_status?.point_size);
  const price = v => UI.formatPrice(v, state?.live_status?.point_size);
  const timeText = UI.timeText;
  let state = null;
  let dataAt = 0;          // when the request behind `state` was sent
  let shownOld = false;

  const STEP_CLASS = {WATCHING: "current-watch", IN_ZONE: "current-watch", CONFIRMED: "current-now"};

  function renderStatus(data) {
    const s = data.live_status || {};
    const pill = $("zc-status");
    pill.className = "status";
    let label;
    if (!s.configured) { label = "SETUP REQUIRED"; pill.classList.add("bad"); }
    else if (!s.active || !s.connected) { label = s.active ? "DISCONNECTED" : "WAITING FOR MT5"; pill.classList.add(s.active ? "bad" : "warn"); }
    else if (!s.quote_fresh || s.market_data_stale) { label = "STALE DATA"; pill.classList.add("warn"); }
    else { label = "LIVE · READ ONLY"; pill.classList.add("live"); }
    $("zc-status-text").textContent = label;
    $("zc-last-bar").textContent = s.last_bar_utc ? `Last closed bar · ${timeText(s.last_bar_utc)} UTC` : "No live closed bar received";
    $("zc-freshness").textContent = s.active
      ? `snapshot ${s.received_age_seconds}s ago · quote ${s.quote_age_seconds}s ago · ${s.bars} bars loaded`
      : s.configured ? `waiting for ${s.expected_symbol || "GOLD"} M5 bridge snapshot` : "live bridge is disabled on the server";
    $("zc-build").textContent = data.build?.commit ? `build ${data.build.commit}` : "Read-only · no orders";
  }

  function bannerClass(model) {
    if (!model.fresh || model.oldPrice || model.signalsOff || model.state === "off" || model.state === "STALE" || model.state === "DISABLED") return "off";
    if (model.now) return model.side === "long" ? "now-buy" : "now-sell";
    if (model.pair.length) return "watch";
    if (model.missed || model.spent || model.held) return "missed";
    if (model.state === "CONFIRMED") return "inzone";
    if (model.state === "IN_ZONE") return "inzone";
    if (model.state === "WATCHING") return "watch";
    if (["INVALIDATED", "EXPIRED", "GAP_RESET", "REJECTED_PLAN"].includes(model.state)) return "terminal";
    return "off";
  }

  function renderSteps(model) {
    const sell = model.side === "short";
    $("zc-steps").innerHTML = model.steps.map(step => {
      let cls = "step";
      if (step.dead) cls += " dead";
      else if (step.current) cls += " " + (STEP_CLASS[step.key] || "");
      else if (step.done) cls += " done";
      if (step.current && step.key === "CONFIRMED" && sell) cls += " sell";
      return `<span class="${cls}">${esc(step.label)}</span>`;
    }).join('<span aria-hidden="true" style="color:var(--muted)">→</span>');
  }

  function rrText(plan, i) {
    const r = plan.rr && plan.rr[i];
    return r != null ? ` · ${number(r, 2)}R` : "";
  }

  function renderPlan(model) {
    const prim = model.primary;
    const plan = model.plan;
    if (!prim) {
      $("zc-plan").innerHTML = `<div class="empty"><b>No zone armed</b>${esc(model.sub || "Stand by for a prior-value, order-block or FVG zone near price.")}</div>`;
      $("zc-missing").innerHTML = (model.missing || []).map(m => `<li><span class="mark">○</span><span>${esc(m)}</span></li>`).join("") || "<li>No zone armed.</li>";
      $("zc-checks").innerHTML = "<li>Waiting for an armed zone.</li>";
      return;
    }
    const sideWord = model.side === "long" ? "BUY" : model.side === "short" ? "SELL" : "—";
    const touched = model.progress ? model.progress.targetsTouched : [];
    const tpBox = i => {
      const hit = touched.includes(`TP${i + 1}`);
      return `<div class="level target"><label>TP${i + 1}${plan ? ` · ${esc((plan.target_sources || [])[i] || "")}` : ""}${hit ? " · touched" : ""}</label><b>${plan ? price(plan.targets[i]) : "—"}</b><small>${plan ? rrText(plan, i) : ""}</small></div>`;
    };
    let head;
    if (model.signalsOff) {
      // Zones only: no entry, stop or targets to act on.
      head = `<div class="levelgrid">${(model.pair.length ? model.pair : [prim]).map(c => `
        <div class="level wide entry"><label>${c.side === "long" ? "BUY" : "SELL"} zone</label><b>${price(c.lo)} – ${price(c.hi)}</b><small>${esc(c.kind)} · formed ${esc(timeText(c.formed_at))} UTC · reference only</small></div>`).join("")}
      </div>`;
    } else if (model.pair.length) {
      head = `<div class="levelgrid">${model.pair.map(c => `
        <div class="level wide entry"><label>${c.side === "long" ? "BUY" : "SELL"} zone range (watch)</label><b>${price(c.lo)} – ${price(c.hi)}</b><small>${esc(c.kind)} · formed ${esc(timeText(c.formed_at))} UTC</small></div>`).join("")}
      </div>
      <p class="note" style="margin-top:8px">No stop or targets until one of these confirms. Wait for BUY NOW or SELL NOW.</p>`;
    } else if (plan) {
      const er = plan.entry_range;
      head = `<div class="planstatus note">${esc(prim.kind)} · ${esc(prim.source.replace(/_/g, " "))} · formed ${esc(timeText(prim.formed_at))} UTC · ${esc(prim.detail || "")}</div>
      <div class="levelgrid">
        <div class="level wide entry"><label>${sideWord} zone range (watch)</label><b>${price(prim.lo)} – ${price(prim.hi)}</b><small>first message: pay attention, do not act yet</small></div>
        <div class="level wide entry"><label>${sideWord} range (entry)</label><b>${price(er.lo)} – ${price(er.hi)}</b><small>${esc(er.basis)}</small></div>
        <div class="level stop"><label>Stop loss</label><b>${price(plan.stop)}</b><small>${esc(plan.stop_basis)}</small></div>
        ${tpBox(0)}${tpBox(1)}${tpBox(2)}
      </div>
      <div class="planstatus note" style="margin-top:8px">Reference entry ${price(plan.entry)} (zone midpoint) · risk ${price(plan.risk)} · targets: ${(plan.target_sources || []).map(esc).join(", ")} · confirmation close ${price(plan.confirmed_close)} at ${esc(timeText(prim.confirmed_at))} UTC. Reference levels only — not a fill, not an order.</div>`;
    } else {
      head = `<div class="planstatus note">${esc(prim.kind)} · ${esc(prim.source.replace(/_/g, " "))} · formed ${esc(timeText(prim.formed_at))} UTC</div>
      <div class="levelgrid">
        <div class="level wide entry"><label>${sideWord} zone range (watch)</label><b>${price(prim.lo)} – ${price(prim.hi)}</b><small>pay attention — no plan exists until a rejection candle confirms</small></div>
        <div class="level stop"><label>Stop loss</label><b>—</b><small>set only at confirmation (beyond the far edge + buffer)</small></div>
        <div class="level target"><label>TP1</label><b>—</b></div>
        <div class="level target"><label>TP2</label><b>—</b></div>
      </div>
      <p class="note" style="margin-top:8px">No stop/targets are printed before confirmation — inventing them early is how entries get run. SL/TPs freeze at the confirmation close.</p>`;
    }
    // Live progress against the frozen plan, so a running trade is tracked
    // in R instead of guessed from the flashing quote.
    if (model.progress) {
      const p = model.progress;
      const rCls = p.currentR == null ? "" : p.currentR >= 0 ? "good" : "bad";
      head += `<div class="progress">
        <div class="pbox"><label>Live mid</label><b>${price(p.mid)}</b></div>
        <div class="pbox"><label>From reference entry</label><b class="${rCls}">${p.currentR == null ? "—" : `${p.currentR >= 0 ? "+" : ""}${number(p.currentR, 2)}R`}</b></div>
        <div class="pbox"><label>Distance to TP1</label><b>${p.toTP1 == null ? "—" : price(Math.abs(p.toTP1))}</b></div>
        <div class="pbox"><label>Distance to SL</label><b class="${p.pastSL ? "bad" : ""}">${p.toSL == null ? "—" : price(Math.abs(p.toSL))}${p.pastSL ? " · past SL" : ""}</b></div>
      </div>
      ${p.pastSL ? '<p class="note" style="margin-top:8px"><b style="color:var(--down)">Live mid is beyond the SL reference.</b> The plan is dead on price — do not widen the stop to fit hope.</p>' : ""}`;
    }
    $("zc-plan").innerHTML = head;
    $("zc-missing").innerHTML = (model.missing || []).length
      ? model.missing.map(m => `<li><span class="mark">○</span><span>${esc(m)}</span></li>`).join("")
      : `<li class="ok"><span class="mark">✓</span><span>Nothing missing on the zone lifecycle — the remaining gates are the confluence checks and your own risk verification below.</span></li>`;
    $("zc-checks").innerHTML = (model.checks || []).length
      ? (model.pair.length ? `<li><span class="mark">ℹ</span><span class="detail">These checks are for the ${sideWord} zone only.</span></li>` : "")
        + model.checks.map(c => `<li class="${c.passed ? "ok" : "no"}"><span class="mark">${c.passed ? "✓" : "○"}</span><span><b>${esc(c.label)}</b><br><span class="detail">${esc(c.detail)}</span></span></li>`).join("")
      : "<li>Waiting for an armed zone.</li>";
  }

  // TP/partial/BE ladder: user's own volume inputs (remembered on this
  // device), rendered from the frozen plan by ZoneVisuals.tpLadderModel.
  const LADDER_KEY = "gold-zone-ladder";
  let ladderOpts = {volume: 0.08, step: 0.01, contractOz: 100, riskUsd: null};
  try {
    const saved = JSON.parse(localStorage.getItem(LADDER_KEY) || "null");
    if (saved && typeof saved === "object") ladderOpts = {...ladderOpts, ...saved};
  } catch (_) { /* private mode: defaults */ }
  function fmtVol(v) {
    if (v == null || !Number.isFinite(Number(v))) return "—";
    const step = Number(ladderOpts.step) || 0.01;
    const digits = Math.max(0, Math.min(4, String(step).split(".")[1]?.length || 2));
    return Number(v).toFixed(digits);
  }
  function syncLadderInputs() {
    $("zc-ladder-volume").value = ladderOpts.volume;
    $("zc-ladder-step").value = ladderOpts.step;
    $("zc-ladder-contract").value = ladderOpts.contractOz;
    $("zc-ladder-risk").value = ladderOpts.riskUsd ?? "";
  }
  function readLadderInputs() {
    const num = id => { const v = Number($(id).value); return Number.isFinite(v) ? v : NaN; };
    ladderOpts = {
      volume: num("zc-ladder-volume") || 0.08,
      step: num("zc-ladder-step") || 0.01,
      contractOz: num("zc-ladder-contract") || 100,
      riskUsd: num("zc-ladder-risk") > 0 ? num("zc-ladder-risk") : null,
    };
    try { localStorage.setItem(LADDER_KEY, JSON.stringify(ladderOpts)); } catch (_) {}
  }
  ["zc-ladder-volume", "zc-ladder-step", "zc-ladder-contract", "zc-ladder-risk"].forEach(id => {
    $(id).addEventListener("input", () => { readLadderInputs(); if (state) render(state); });
  });
  syncLadderInputs();

  function renderLadder(data, model) {
    const box = $("zc-ladder");
    if (!model.plan || !model.primary) {
      box.innerHTML = `<div class="empty">No ladder yet — it arms at confirmation from the frozen plan: partials at TP1/TP2/TP3, SL to breakeven after TP1, then locked at each prior TP, last slice trails.</div>`;
      return;
    }
    const lad = ZoneVisuals.tpLadderModel(data, ladderOpts);
    if (!lad.ready) {
      box.innerHTML = `<div class="empty">Ladder unavailable for these inputs — check volume/step are positive.</div>`;
      return;
    }
    const money = v => v == null || !Number.isFinite(Number(v)) ? "—" : `$${number(Math.abs(Number(v)), 2)}`;
    const signedMoney = v => v == null || !Number.isFinite(Number(v)) ? "—"
      : `${Number(v) >= 0 ? "+" : "−"}$${number(Math.abs(Number(v)), 2)}`;
    const rows = lad.rows.map(r => {
      const cls = r.touched ? "done" : r.isNext ? "next" : "";
      const trigger = r.triggerPrice == null ? '<span class="meta">trail</span>' : price(r.triggerPrice);
      const close = r.closeVolume ? fmtVol(r.closeVolume) : "—";
      const stopTxt = r.newStop == null ? "—" : `${price(r.newStop)}<br><span class="meta">${esc(r.newStopLabel)}</span>`;
      return `<tr class="${cls}"><td class="st">${r.touched ? "✓ " : ""}${esc(r.stage)}</td><td>${trigger}</td><td>${close}</td><td>${fmtVol(r.remainingVolume)}</td><td>${stopTxt}</td><td>${signedMoney(r.estProfitUsd)}${r.cumulativeUsd != null ? `<br><span class="meta">banked ${signedMoney(r.cumulativeUsd)}</span>` : ""}</td></tr>`;
    }).join("");
    const warn = lad.overRisk
      ? `<div class="ladder-warn"><b>⚠ Size check failed:</b> at ${fmtVol(lad.volume)} lot the full stop (${price(lad.entryRef)} → ${price(model.plan.stop)}) risks <b>${money(lad.fullRiskUsd)}</b>, above your ${money(lad.riskBudgetUsd)} budget. Suggested volume: <b>${lad.suggestedVolume > 0 ? fmtVol(lad.suggestedVolume) : "below one step — skip this setup or widen your budget"}</b>. Do not force the full size into a wide zone.</div>`
      : `<p class="note" style="margin-top:8px">Full-position stop risk at ${fmtVol(lad.volume)} lot ≈ <b>${money(lad.fullRiskUsd)}</b>${lad.riskBudgetUsd ? ` (budget ${money(lad.riskBudgetUsd)})` : ""} at the reference entry — before any partials.</p>`;
    box.innerHTML = `
      <table class="ladder-table" aria-label="TP partial close and breakeven ladder">
        <thead><tr><th>Stage</th><th>Price</th><th>Close (lot)</th><th>Left (lot)</th><th>SL after</th><th>≈ P/L on close*</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>${warn}
      <p class="note" style="margin-top:8px">*At the reference entry ${price(lad.entryRef)}, ${lad.contractOz} oz/lot, before swaps/fees; your fill differs. BE buffer $${number(lad.beBuffer, 2)} = max(spread, 5%×ATR, $0.10) around the reference — in MT5 apply BE around <b>your actual fill</b>. On a netting account, do the same ladder as partial closes on the one position.</p>`;
  }

  function renderCandidates(model) {
    const rows = model.others || [];
    if (!rows.length) {
      $("zc-candidates").innerHTML = `<div class="empty">No other buy/sell zone is armed right now. Zones arm themselves from prior-day value, M5 order blocks and unfilled FVGs as price approaches them.</div>`;
      return;
    }
    $("zc-candidates").innerHTML = rows.map(c => {
      const chipCls = c.now ? (c.side === "long" ? "now-buy" : "now-sell")
        : c.state === "WATCHING" || c.state === "IN_ZONE" ? "watch"
        : c.side === "long" ? "side-buy" : c.side === "short" ? "side-sell" : "";
      return `<div class="zone-row">
        <span class="chip ${chipCls}">${esc(c.stateLabel)}</span>
        <span><b>${esc(c.sideWord)} zone ${esc(c.rangeText)}</b> · ${esc(c.kind)}</span>
        <span class="meta">${esc(c.distanceText)} · formed ${esc(timeText(c.formed_at))} UTC · ${esc(String(c.source || "").replace(/_/g, " "))}</span>
      </div>`;
    }).join("");
  }

  function drawChart(data, model) {
    const cv = $("zc-chart"), ctx = cv.getContext("2d"), dpr = window.devicePixelRatio || 1;
    const width = cv.clientWidth, height = cv.clientHeight;
    if (!width || !height) return;
    if (cv.width !== Math.round(width * dpr) || cv.height !== Math.round(height * dpr)) {
      cv.width = Math.round(width * dpr); cv.height = Math.round(height * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const bars = data?.chart || [];
    const prim = model.primary;
    const zones = model.pair.length ? model.pair : prim ? [prim] : [];
    const word = z => z.side === "long" ? "BUY" : "SELL";
    $("zc-chart-title").textContent = `GOLD · M5${zones.map(z => ` · ${word(z)} zone ${price(z.lo)}–${price(z.hi)}`).join("")}`;
    if (!bars.length) {
      ctx.fillStyle = "#93a1b2"; ctx.font = "13px system-ui";
      ctx.fillText("Waiting for live MT5 closed bars…", 18, 32);
      $("zc-chart-note").textContent = "No live candles yet — replay data is never substituted.";
      return;
    }
    const pad = {l: 18, r: 96, t: 16, b: 22}, plotW = width - pad.l - pad.r, plotH = height - pad.t - pad.b;
    let hi = Math.max(...bars.map(b => b.high)), lo = Math.min(...bars.map(b => b.low));
    const lines = [];
    const live = data.live_status || {};
    const fresh = live.active === true && live.connected === true && live.quote_fresh === true && live.market_data_stale === false;
    zones.forEach(z => { hi = Math.max(hi, z.hi); lo = Math.min(lo, z.lo); });
    if (prim) {
      if (model.plan) {
        lines.push({p: model.plan.stop, n: "SL", c: "#ff657a"});
        (model.plan.targets || []).forEach((t, i) => lines.push({p: t, n: `TP${i + 1}`, c: "#36d39a"}));
        hi = Math.max(hi, ...lines.map(l => l.p)); lo = Math.min(lo, ...lines.map(l => l.p));
      }
    }
    if (fresh && live.bid != null && live.ask != null) lines.push({p: (Number(live.bid) + Number(live.ask)) / 2, n: "MID", c: "#69a8ff"});
    const padP = (hi - lo) * .08 || 1; hi += padP; lo -= padP;
    const y = p => pad.t + (hi - p) / (hi - lo) * plotH;
    const step = plotW / bars.length, candleW = Math.max(2, Math.min(9, step * .62));
    ctx.font = "10px system-ui"; ctx.textBaseline = "middle";
    for (let k = 0; k <= 4; k++) {
      const v = hi - (hi - lo) * k / 4, yy = y(v);
      ctx.strokeStyle = "rgba(255,255,255,.07)"; ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(width - pad.r, yy); ctx.stroke();
      ctx.fillStyle = "#93a1b2"; ctx.fillText(v.toFixed(priceDigits()), width - pad.r + 7, yy);
    }
    ctx.save(); ctx.beginPath(); ctx.rect(pad.l, pad.t, plotW, plotH); ctx.clip();
    if (fresh) zones.forEach(z => {
      const buy = z.side === "long";
      const top = y(Math.min(z.hi, hi)), bottom = y(Math.max(z.lo, lo));
      ctx.fillStyle = buy ? "rgba(54,211,154,.13)" : "rgba(255,101,122,.13)";
      ctx.fillRect(pad.l, top, plotW, Math.max(1, bottom - top));
      ctx.strokeStyle = buy ? "rgba(54,211,154,.6)" : "rgba(255,101,122,.6)";
      ctx.setLineDash([3, 4]);
      for (const edge of [top, bottom]) { ctx.beginPath(); ctx.moveTo(pad.l, edge); ctx.lineTo(pad.l + plotW, edge); ctx.stroke(); }
      ctx.setLineDash([]);
      ctx.fillStyle = buy ? "#36d39a" : "#ff657a"; ctx.font = "700 10px system-ui";
      ctx.fillText(`${buy ? "BUY" : "SELL"} ZONE ${price(z.lo)}–${price(z.hi)}`, pad.l + 6, Math.max(pad.t + 8, top - 8));
      if (model.plan && model.plan.entry_range) {
        const er = model.plan.entry_range;
        const et = y(Math.min(er.hi, hi)), eb = y(Math.max(er.lo, lo));
        ctx.fillStyle = buy ? "rgba(54,211,154,.28)" : "rgba(255,101,122,.28)";
        ctx.fillRect(pad.l, et, plotW, Math.max(1, eb - et));
        ctx.fillStyle = buy ? "#36d39a" : "#ff657a";
        ctx.fillText(`${buy ? "BUY" : "SELL"} RANGE ${price(er.lo)}–${price(er.hi)}`, pad.l + 6, Math.min(pad.t + plotH - 8, eb + 8));
      }
    });
    bars.forEach((b, i) => {
      const x = pad.l + i * step + step / 2, up = b.close >= b.open, color = up ? "#36d39a" : "#ff657a";
      ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(x, y(b.high)); ctx.lineTo(x, y(b.low)); ctx.stroke();
      ctx.fillStyle = color; const top = y(Math.max(b.open, b.close)), bottom = y(Math.min(b.open, b.close));
      ctx.fillRect(x - candleW / 2, top, candleW, Math.max(1.5, bottom - top));
    });
    ctx.restore();
    for (const item of lines) {
      const yy = y(item.p); if (yy < pad.t || yy > pad.t + plotH) continue;
      ctx.strokeStyle = item.c; ctx.globalAlpha = .7; ctx.setLineDash(item.n === "MID" ? [2, 4] : [5, 4]);
      ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(width - pad.r, yy); ctx.stroke(); ctx.setLineDash([]); ctx.globalAlpha = 1;
      ctx.fillStyle = item.c; ctx.font = "700 10px system-ui";
      ctx.fillText(`${item.n} ${item.p.toFixed(priceDigits())}`, width - pad.r + 7, yy);
    }
    ctx.fillStyle = "#93a1b2"; ctx.font = "10px system-ui";
    ctx.fillText(bars[0].time.replace("T", " ").slice(5, 16), pad.l, height - 5);
    ctx.fillText(bars[bars.length - 1].time.replace("T", " ").slice(5, 16), Math.max(pad.l, width - pad.r - 95), height - 5);
    $("zc-chart-note").textContent = model.signalsOff
      ? "Closed M5 candles. Shaded bands are reference zones, shown only on a fresh live feed."
      : prim && fresh
      ? `Closed M5 candles · ${model.pair.length ? "green band = buy zone, red band = sell zone" : `${model.side === "long" ? "BUY" : "SELL"} zone band with the frozen plan levels`}. Bands/lines withheld when the feed is stale.`
      : "Closed M5 candles. Zone band and plan lines appear only on a fresh live feed.";
  }

  function renderChoch(data) {
    const model = ZoneVisuals.chochModel ? ZoneVisuals.chochModel(data) : null;
    if (!model) return;
    const c = data.choch || {};
    const terminal = model.state === "INVALIDATED" || model.state === "EXPIRED";
    const badge = $("zc-choch-state");
    if (badge) {
      badge.className = `badge ${model.tone || "NEUTRAL"}`;
      badge.textContent = model.label || "IDLE";
    }
    $("zc-choch-note").textContent = model.detail
      ? `${model.headline} · ${model.detail}` : model.headline;
    $("zc-choch-steps").innerHTML = model.steps.map(step =>
      `<span class="choch-step${step.current ? " current" : step.done ? " done" : ""}${terminal ? " dead" : ""}">${esc(step.label)}</span>`
    ).join("");
    const plan = model.plan;
    const targets = model.targets || [];
    const metric = (label, val, sub) =>
      `<div class="metric"><span class="mlabel">${label}</span><span class="mval">${val}</span>${sub ? `<span class="msub">${sub}</span>` : ""}</div>`;
    $("zc-choch-facts").innerHTML = [
      metric("State", model.label || "—", model.side ? `${model.side.toUpperCase()} setup` : "no direction"),
      metric("POI", c.poi ? `${c.poi.tf} ${c.poi.kind}` : "—",
        c.poi ? `${price(c.poi.lo)}–${price(c.poi.hi)} · ${esc(c.poi.mitigation || "")} · ${esc(c.poi.age_bars || "?")} bars old` : "none armed"),
      metric("Entry zone", plan ? `${price(plan.lo)}–${price(plan.hi)}` : "—",
        plan ? (plan.kind === "fvg" ? "fresh FVG from the CHoCH leg" : "broken CHoCH level") : "not confirmed"),
      metric("Stop", plan && plan.stop != null ? price(plan.stop) : "—",
        plan ? esc(plan.stopBasis || "beyond the sweep extreme") : "no setup"),
      metric("TP1", targets[0] ? price(targets[0].price) : "—",
        targets[0] ? `${esc(targets[0].basis)} · ${number(targets[0].r, 2)}R` : "no opposing liquidity"),
      metric("Bars to expiry", c.bars_to_expiry != null ? `${c.bars_to_expiry} M5 bars` : "—",
        c.expires_in_bars != null ? `lifecycle limit ${c.expires_in_bars} bars` : "no live setup"),
    ].join("");
    $("zc-choch-checks").innerHTML = model.checks.length
      ? model.checks.map(check =>
          `<li class="${check.passed ? "up" : "dim"}"><b>${check.passed ? "✓" : "·"} ${esc(check.name)}</b></li>`).join("")
      : '<li class="dim">Not evaluated yet.</li>';
    const planRows = [];
    if (plan) {
      planRows.push(`<li class="${model.side === "long" ? "up" : "down"}"><b>Entry zone ${price(plan.lo)}–${price(plan.hi)}</b> · mid ${price(plan.mid)} · retest ${esc(plan.retest || "waiting")}</li>`);
      planRows.push(`<li><b>Stop ${plan.stop != null ? price(plan.stop) : "—"}</b> · ${esc(plan.stopBasis || "beyond the sweep extreme")}</li>`);
      targets.forEach((target, i) => planRows.push(
        `<li class="dim"><b>TP${i + 1} ${price(target.price)}</b> · ${esc(target.basis)} · ${number(target.r, 2)}R</li>`));
    }
    $("zc-choch-plan").innerHTML = planRows.length ? planRows.join("")
      : '<li class="dim">No confirmed setup — nothing to plan.</li>';
    if (plan && !model.alertable) {
      $("zc-choch-plan").innerHTML += '<li class="dim"><b>Not alertable</b> · TP1 is under the R gate, so this stays on the dashboard and is not pushed.</li>';
    }
  }


  function paintAge(fresh) {
    const line = $("zc-age");
    line.className = fresh.old ? "age old" : "age";
    line.textContent = fresh.silentTooLong
      ? `This page last updated ${fresh.silent} s ago · updating…`
      : fresh.age === null ? ""
      : `Price from MT5: ${fresh.age} s ago${fresh.old ? " · too old to act on" : ""}`;
  }

  function render(data) {
    state = data;
    const fresh = ZoneVisuals.zoneFreshness(data, Date.now() - dataAt);
    shownOld = fresh.old;
    const shown = fresh.old ? ZoneVisuals.withholdOldCall(data) : data;
    renderStatus(data);
    const model = ZoneVisuals.zoneCallModel(shown);
    if (typeof data?.zone_calls?.signals === "boolean") {
      signals = data.zone_calls.signals;
      document.body?.classList.toggle("signals-off", !signals);
    }
    paintAge(fresh);
    const banner = $("zc-banner");
    banner.className = "banner " + bannerClass(model);
    $("zc-headline").textContent = model.headline;
    $("zc-sub").textContent = model.sub;
    lastCallText = model.callText || "";
    $("zc-call-text").textContent = lastCallText || "—";
    // The click itself, in MT5 (this dashboard has no trade buttons and
    // never will): on NOW, a market click inside the entry range is the
    // intended execution — the exact tick inside the range matters far
    // less than zone + confirmation + stop. Outside NOW, don't click.
    const clickNote = $("zc-click-note");
    if (model.oldPrice) {
      clickNote.innerHTML = `⛔ <b>Do not click in MT5.</b> The price behind this call is too old. Check MT5 and wait for this page to catch up.`;
    } else if (model.now && model.plan) {
      const word = model.side === "long" ? "BUY" : "SELL";
      clickNote.innerHTML = `👉 <b>In MT5 you may market ${word} now</b> — while the live mid stays inside the range (${price(model.plan.entry_range.lo)}–${price(model.plan.entry_range.hi)}), the exact entry tick matters little; zone + confirmation + stop are the trade. Immediately set SL ${price(model.plan.stop)} and the TPs (${(model.plan.targets || []).map(t => price(t)).join(" / ")}), and size from the stop distance (risk $ ÷ distance). If price leaves the range before your fill, treat it as missed — do not chase, do not average down.`;
    } else if (model.state === "CONFIRMED" && (model.spent || model.held)) {
      const why = model.spent === "tp1" ? "TP1 has already traded"
        : model.spent === "opposed" ? `a ${model.side === "long" ? "SELL" : "BUY"} also confirmed within the hour`
        : model.spent === "missed" ? "price already ran past the entry range"
        : "the prior-value guide no longer offers this zone";
      clickNote.innerHTML = `⛔ <b>Do not click in MT5.</b> No new entry on this call: ${why}. Wait for a fresh zone.`;
    } else if (model.state === "CONFIRMED" && model.plan) {
      clickNote.innerHTML = `⛔ <b>Do not click in MT5 yet.</b> Confirmation closed, but live price is outside the entry range — clicking now is chasing. Wait for a return into ${price(model.plan.entry_range.lo)}–${price(model.plan.entry_range.hi)} or a fresh zone.`;
    } else if (model.state === "WATCHING" || model.state === "IN_ZONE") {
      clickNote.innerHTML = `⛔ <b>Do not click in MT5 yet.</b> Wait for the BUY/SELL NOW banner (rejection confirmation + price still in range). Clicking early is how entries get run.`;
    } else if (["INVALIDATED", "EXPIRED", "GAP_RESET", "REJECTED_PLAN"].includes(model.state)) {
      clickNote.innerHTML = `⛔ <b>This zone is dead — do not click.</b> Wait for a fresh PAY ATTENTION zone.`;
    } else {
      clickNote.textContent = "Waiting for a zone — do not click BUY/SELL in MT5 yet. This dashboard is read-only and has no trade buttons; any click happens in MT5, only on a NOW call.";
      if (!model.fresh) clickNote.textContent = "Feed not fresh — do not click anything on this page's say-so. Wait for a fresh NOW call.";
    }
    $("zc-copy").disabled = !lastCallText;
    renderSteps(model);
    renderPlan(model);
    renderLadder(shown, model);
    renderCandidates(model);
    renderChoch(data);
    drawChart(data, model);
    // Beep once on the fresh transition into BUY/SELL NOW — never on the
    // first snapshot after (re)load, never while stale, shared 60s cooldown.
    // Judged on the server's own answer, so ageing out and back is silent.
    const answer = shown === data ? model : ZoneVisuals.zoneCallModel(data);
    if (beepPlayer && prevModel && prevModel.fresh && !prevModel.now && answer.now && answer.fresh && model.now) {
      beepPlayer.playReady();
    }
    prevModel = answer;
  }

  // Runs every second: ages the price line, and withholds a NOW that has gone
  // old even when no new answer has arrived.
  function tick() {
    if (!state) return;
    const fresh = ZoneVisuals.zoneFreshness(state, Date.now() - dataAt);
    if (fresh.old !== shownOld) render(state);
    else paintAge(fresh);
  }

  function syncBeepUI() {
    if (!beepPlayer) return;
    const on = beepPlayer.isEnabled();
    $("zc-beep-toggle").textContent = on ? "🔔 Beep: On" : "🔔 Beep: Off";
    $("zc-beep-toggle").setAttribute("aria-pressed", String(on));
    $("zc-beep-status").textContent = `${on
      ? "On (after a reload, click anywhere once so the browser allows sound)"
      : "Off · click to enable"} · beeps once when a call first reaches BUY/SELL NOW (shared with the other tabs)`;
  }

  $("zc-beep-toggle").addEventListener("click", () => {
    if (!beepPlayer) return;
    beepPlayer.setEnabled(!beepPlayer.isEnabled());
    syncBeepUI();
  });
  $("zc-beep-test").addEventListener("click", () => { if (beepPlayer) beepPlayer.test(); });
  $("zc-copy").addEventListener("click", async () => {
    if (!lastCallText) return;
    try {
      await navigator.clipboard.writeText(lastCallText);
      $("zc-copy").textContent = "Copied ✓";
    } catch (_) {
      $("zc-copy").textContent = "Copy failed — select the text";
    }
    setTimeout(() => { $("zc-copy").textContent = "Copy call text"; }, 2000);
  });
  // Browsers keep AudioContext suspended until a gesture: unlock on any
  // first interaction when the beep was left enabled from a previous visit.
  document.addEventListener("pointerdown", () => { if (beepPlayer) beepPlayer.unlock(); }, {passive: true});
  syncBeepUI();

  // No answer from the server: withdraw whatever was on screen. A NOW banner
  // that outlives its data is the one thing this page must never show.
  function renderOffline() {
    const sub = "No answer from the dashboard server — stand aside. Do not act on anything this page showed before.";
    render({
      live_status: {configured: true, active: false, connected: false, quote_fresh: false, market_data_stale: true},
      zone_calls: {state: "STALE", ready: false, signals, headline: "⏳ WAIT · DASHBOARD UNAVAILABLE",
        sub, call_text: "", primary: null, candidates: [], missing: [sub]},
      chart: [],
    });
    $("zc-status").className = "status bad";
    $("zc-status-text").textContent = "DASHBOARD ERROR";
    $("zc-freshness").textContent = "no answer from the server · retrying";
    $("zc-age").textContent = "";
    $("zc-plan").innerHTML = `<div class="empty"><b>Dashboard unavailable</b>${esc(sub)}</div>`;
    $("zc-candidates").innerHTML = `<div class="empty">Dashboard unavailable — stand aside.</div>`;
    state = null;
    prevModel = null; // reconnect must not beep for state we did not watch arrive
  }

  let pending = null, requests = 0;
  async function load(resumed = false) {
    // After a pause, replace a request that may have been frozen with the tab
    // instead of waiting for it.
    if (pending && !(resumed && Date.now() - pending.at > 2000)) return;
    const request = {id: ++requests, at: Date.now()};
    pending = request;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch("/api/consensus", {cache: "no-store", signal: controller.signal});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      if (request.id !== requests) return;  // a newer request replaced it
      dataAt = request.at;
      render(data);
    } catch (error) {
      if (request.id !== requests) return;
      console.error("Zone calls update failed:", error);
      renderOffline();
    } finally {
      clearTimeout(timeout);
      if (pending === request) pending = null;
    }
  }
  // Back from the background or a locked screen: withhold an old call at once,
  // then ask again without waiting for the next poll.
  function resume() {
    if (document.hidden) return;
    tick();
    load(true);
  }
  document.addEventListener("visibilitychange", resume);
  ["pageshow", "focus", "online"].forEach(type => window.addEventListener(type, resume));
  window.addEventListener("resize", () => { if (state) drawChart(state, ZoneVisuals.zoneCallModel(state)); });
  load();
  setInterval(() => load(), 3000);
  setInterval(tick, 1000);
})();
