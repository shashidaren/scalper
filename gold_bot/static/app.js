(function () {
  if (typeof CanvasRenderingContext2D !== "undefined" &&
      !CanvasRenderingContext2D.prototype.roundRect) {
    CanvasRenderingContext2D.prototype.roundRect = function (x, y, w, h, r) {
      r = Math.min(r, w / 2, h / 2);
      this.moveTo(x + r, y);
      this.arcTo(x + w, y, x + w, y + h, r);
      this.arcTo(x + w, y + h, x, y + h, r);
      this.arcTo(x, y + h, x, y, r);
      this.arcTo(x, y, x + w, y, r);
      this.closePath();
      return this;
    };
  }
  const $ = id => document.getElementById(id);
  const CSS = getComputedStyle(document.documentElement);
  const C = {
    gold: CSS.getPropertyValue("--gold").trim() || "#f0b429",
    gold2: CSS.getPropertyValue("--gold2").trim() || "#ffd54f",
    cyan: CSS.getPropertyValue("--cyan").trim() || "#4dd0e1",
    up: CSS.getPropertyValue("--up").trim() || "#3ddc84",
    down: CSS.getPropertyValue("--down").trim() || "#ff5c7a",
    text: CSS.getPropertyValue("--text").trim() || "#eae5da",
    muted: CSS.getPropertyValue("--muted").trim() || "#9a917f",
    line: CSS.getPropertyValue("--line").trim() || "#2a2620",
  };
  let st = null, mouse = null, timer = null, poll = null;

  const fmt = (x, d = 2) => x == null ? "—" : Number(x).toFixed(d);
  const usd = x => (x >= 0 ? "+" : "") + Number(x).toFixed(2);
  const cls = x => x >= 0 ? "pos-num" : "neg-num";

  function toast(msg) {
    const t = $("toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(t._h);
    t._h = setTimeout(() => t.classList.remove("show"), 2600);
  }

  async function api(path, body) {
    const opt = body === undefined ? undefined : {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    };
    const r = await fetch(path, opt);
    if (!r.ok) throw new Error("HTTP " + r.status);
    const d = await r.json();
    if (d.error) throw new Error(d.error);
    return d;
  }

  function apply(s) {
    st = s;
    if (s.feed) $("feedTag").textContent = s.feed.kind === "mt5"
      ? `MT5 · ${s.feed.symbol}` : "bot · $200 dummy · CSV";
    $("speed").value = String(s.cfg.speed);
    $("risk").value = String(s.cfg.risk_pct);
    $("auto").checked = s.cfg.auto;
    $("play").textContent = s.cfg.playing ? "⏸ Pause" : "▶ Play";
    $("backtest").disabled = s.cfg.backtesting;
    $("backtest").textContent = s.cfg.backtesting ? "⚡ Running…" : "⚡ Full backtest";
    $("px").textContent = fmt(s.price);
    $("px").style.color = s.position ? C.gold2 : C.text;
    $("clock").textContent = (s.clock ? s.clock.replace("T", " ") : "—") +
      (s.cfg.playing ? "  ▶" : "  ‖");
    $("dateLabel").textContent = s.bars.length
      ? s.bars[0].t + "  →  " + s.bars[s.bars.length - 1].t +
        "   ·   bar " + (s.idx + 1) + "/" + s.total
      : "no bars yet — press Play";
    if (s.build) {
      const d = s.build.commit_date ? " · " + s.build.commit_date.slice(0, 16).replace("T", " ") : "";
      $("build").textContent = "build " + s.build.commit + d +
        (s.cfg.autorun ? " · autorun" : "");
    }
    renderStatus(); renderWL(); renderPos(); renderSignals();
    renderBlotter(); renderLog(); drawChart(); drawEquity();
    if (s.cfg.backtesting) startPoll(); else stopPoll();
  }

  // ------------------------------------------------------------ status

  function renderStatus() {
    const pill = $("statusPill"), txt = $("statusTxt");
    pill.className = "status-pill";
    if (st.cfg.backtesting) {
      pill.classList.add("live");
      txt.textContent = "BACKTESTING " + Math.round(100 * st.idx / st.total) + "%";
    } else if (st.position) {
      pill.classList.add("live");
      txt.textContent = "IN POSITION · " + st.position.side.toUpperCase();
    } else if (st.bot.blocked) {
      pill.classList.add("blocked");
      txt.textContent = st.bot.blocked;
    } else if (st.cfg.playing) {
      pill.classList.add("live");
      txt.textContent = "SCALPING";
    } else {
      txt.textContent = "PAUSED";
    }
  }

  // ------------------------------------------------------------ W/L panel

  function renderWL() {
    const s = st.stats;
    const tiles = [
      ["Balance", fmt(s.balance), ""],
      ["Equity", fmt(s.equity), ""],
      ["Open P&L", usd(s.open_pnl), cls(s.open_pnl)],
      ["Total P&L", usd(s.total_pnl), cls(s.total_pnl)],
      ["Return", (s.return_pct >= 0 ? "+" : "") + s.return_pct + "%",
        cls(s.return_pct)],
      ["Profit factor", s.profit_factor == null ? "—" : s.profit_factor,
        s.profit_factor >= 1 ? "pos-num" : (s.profit_factor ? "neg-num" : "")],
      ["Expectancy", s.expectancy_r == null ? "—" : s.expectancy_r + "R",
        cls(s.expectancy_r ?? 1)],
      ["Max DD", s.max_dd_pct + "%", "neg-num"],
      ["Best trade", usd(s.best), "pos-num"],
      ["Worst trade", usd(s.worst), "neg-num"],
    ];
    $("wlPanel").innerHTML =
      `<div class="tile wl-hero">
         <div class="k">Win / Lose record</div>
         <div class="score"><span class="w">${s.wins}W</span> · <span class="l">${s.losses}L</span></div>
         <div class="rate">win rate <b>${s.win_rate == null ? "—" : s.win_rate + "%"}</b>
           · ${s.trades} trades${s.scratches ? " · " + s.scratches + " scratch" : ""}</div>
       </div>` +
      tiles.map(([k, v, c]) =>
        `<div class="tile"><div class="k">${k}</div><div class="v ${c}">${v}</div></div>`
      ).join("");
  }

  // ------------------------------------------------------------ position

  function renderPos() {
    const p = st.position, body = $("posBody");
    if (!p) {
      const sug = st.suggest;
      body.innerHTML =
        `<div class="empty" style="margin-bottom:4px">Flat — the bot is watching
          for ≥ 70% setups${st.bot.blocked ? " · <b style='color:var(--gold2)'>" +
            st.bot.blocked + "</b>" : ""}`
          + (st.bot.trading_day ? `<div class="muted" style="margin-top:4px">trading day ` +
             st.bot.trading_day + ` (rolls ${st.bot.day_roll_utc} UTC) · ` +
             st.bot.trades_today + `/10 trades · day P&L ` +
             (st.bot.day_pnl >= 0 ? "+" : "") + st.bot.day_pnl.toFixed(2) + `</div>` : "")
          + `</div>
         <div class="actions">
           <button class="btn-long" id="buyBtn">BUY @ market</button>
           <button class="btn-short" id="sellBtn">SELL @ market</button>
         </div>
         <div style="color:var(--muted);font-size:11px;margin-top:7px">
           ${sug ? `manual stop ±${fmt(sug.atr * 1.5)} (1.5×ATR) · targets 1.5R / 2.5R`
                 : "step the replay to get a suggested stop"}
         </div>`;
      const send = side => {
        if (!sug) return toast("no bar yet — press Play first");
        const q = sug[side];
        api("/api/order", { side, stop: q.stop, targets: q.targets,
                            kind: "manual", note: "1.5×ATR structure stop" })
          .then(apply).catch(e => toast(e.message));
      };
      $("buyBtn").onclick = () => send("long");
      $("sellBtn").onclick = () => send("short");
      return;
    }
    const risk = Math.abs(p.entry - p.stop0);
    const progress = Math.max(0, Math.min(100, (p.r / 2.5) * 100));
    body.innerHTML = `
      <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
        <span class="side-badge ${p.side}">${p.side.toUpperCase()}</span>
        <b>${p.qty} oz</b>
        <span style="color:var(--muted);font-size:11px">${p.kind}</span>
        <span class="pnl-big ${cls(p.pnl)}" style="margin-left:auto">${usd(p.pnl)}</span>
      </div>
      <div style="color:var(--muted);font-size:11px;margin-bottom:8px">${p.note || ""}</div>
      <div class="pos-rows">
        <div>Entry <b>${fmt(p.entry)}</b></div>
        <div>Stop <b style="color:var(--down)">${fmt(p.stop)}${p.took_t1 ? " ·BE" : ""}</b></div>
        <div>Target 1 <b style="color:var(--up)">${fmt(p.t1)}</b></div>
        <div>Target 2 <b style="color:var(--up)">${fmt(p.t2)}</b></div>
        <div>Risk <b>${fmt(risk)} / oz</b></div>
        <div>R <b class="${cls(p.r)}">${p.r >= 0 ? "+" : ""}${fmt(p.r)}R</b></div>
      </div>
      <div class="rbar" title="progress toward 2.5R">
        <i style="width:${progress}%"></i><u style="left:60%"></u>
      </div>
      <div class="actions"><button id="closeBtn"
        style="background:rgba(240,180,41,.12);border-color:rgba(240,180,41,.5);
        color:var(--gold2)">CLOSE @ market</button></div>`;
    $("closeBtn").onclick = () =>
      api("/api/order", { action: "close" }).then(apply).catch(e => toast(e.message));
  }

  const KIND_LABEL = {
    value_breakout: "Value breakout · LVN drive",
    poc_pullback: "POC pullback",
    vwap_reclaim: "VWAP reclaim",
    climax_reversal: "Volume climax reversal",
    value_reversion: "Value reversion",
  };

  function renderSignals() {
    const box = $("signals");
    if (!st.signals.length) {
      box.innerHTML = `<div class="empty"><span class="pulse"></span>
        watching volume… setups print on the close of each bar</div>`;
      return;
    }
    box.innerHTML = st.signals.map(s => {
      const long = s.direction === "long";
      const risk = Math.abs(s.entry - s.stop);
      const taken = s.confidence >= st.cfg.threshold;
      return `<div class="sig">
        <div class="row1">
          <span class="side-badge ${s.direction}">${long ? "LONG" : "SHORT"}</span>
          <span class="kind">${KIND_LABEL[s.kind] || s.kind}</span>
          <span class="conf">${s.confidence}%${taken ? " · TAKEN" : ""}</span>
        </div>
        <div class="confbar"><i style="width:${s.confidence}%"></i></div>
        <div class="why">${s.reasons.join(" · ")}</div>
        <div class="lv">
          <span>entry <b>${fmt(s.entry)}</b></span>
          <span>SL <b style="color:var(--down)">${fmt(s.stop)}</b></span>
          <span>TP <b style="color:var(--up)">${fmt(s.targets[0])}</b></span>
          <span>1:${s.rr}</span><span>risk <b>${fmt(risk)}</b></span>
        </div>
      </div>`;
    }).join("");
  }

  function renderBlotter() {
    const tb = $("blotter").querySelector("tbody");
    if (!st.trades.length) {
      tb.innerHTML = `<tr><td colspan="8" style="color:var(--muted);
        text-align:center;padding:10px 0">no closed trades yet — press Play or ⚡ Full backtest</td></tr>`;
      return;
    }
    tb.innerHTML = st.trades.map(t => {
      const badge = t.pnl > 0 ? `<span class="wl-badge w">WIN</span>`
        : t.pnl < 0 ? `<span class="wl-badge l">LOSS</span>`
        : `<span class="wl-badge s">SCRATCH</span>`;
      return `<tr>
      <td>${t.closed_at.slice(5, 16).replace("T", " ")}</td>
      <td>${badge}</td>
      <td class="${t.side === "long" ? "pos-num" : "neg-num"}">
        ${t.side === "long" ? "L" : "S"}</td>
      <td>${t.qty}</td>
      <td>${fmt(t.entry)}→${fmt(t.exit)}</td>
      <td class="${cls(t.pnl)}">${usd(t.pnl)}</td>
      <td class="${cls(t.r)}">${t.r >= 0 ? "+" : ""}${fmt(t.r, 1)}</td>
      <td><span class="how">${t.how}</span></td></tr>`;
    }).join("");
  }

  function renderLog() {
    $("log").innerHTML = st.log.length
      ? st.log.map(l => `<div><b>${l.time.slice(11, 16)}</b> ${l.text}</div>`).join("")
      : `<div>—</div>`;
  }

  // ------------------------------------------------------------- chart

  function fit(cv) {
    const dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth, h = cv.clientHeight;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
      cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
    }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function niceStep(range, target) {
    const raw = range / target;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    for (const m of [1, 2, 2.5, 5, 10]) if (raw <= m * mag) return m * mag;
    return 10 * mag;
  }

  function chip(ctx, x, y, text, color, align = "left") {
    ctx.font = "600 10.5px system-ui, sans-serif";
    const w = ctx.measureText(text).width + 12;
    const px = align === "left" ? x : x - w;
    ctx.fillStyle = "rgba(12,11,9,.85)";
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.roundRect(px, y - 8, w, 16, 4);
    ctx.fill(); ctx.stroke();
    ctx.fillStyle = color;
    ctx.fillText(text, px + 6, y + 4);
  }

  function drawChart() {
    const { ctx, w, h } = fit($("chart"));
    ctx.clearRect(0, 0, w, h);
    if (!st || !st.bars.length) {
      ctx.fillStyle = C.muted;
      ctx.font = "13px system-ui";
      ctx.fillText("press ▶ Play — the bot scalps on its own", 18, 30);
      return;
    }
    const bars = st.bars;
    const padL = 8, padR = 66, padT = 12, axisH = 20;
    const volH = Math.max(44, Math.round(h * 0.17)), gap = 10;
    const priceH = h - padT - volH - gap - axisH;
    const plotW = w - padL - padR;
    const volTop = padT + priceH + gap;

    let hi = -Infinity, lo = Infinity, maxV = 0;
    bars.forEach(b => {
      hi = Math.max(hi, b.h); lo = Math.min(lo, b.l);
      maxV = Math.max(maxV, b.v);
    });
    const extras = [];
    if (st.position) extras.push(st.position.stop, st.position.t1,
      st.position.t2, st.position.entry);
    if (st.profile) extras.push(st.profile.poc, st.profile.vah, st.profile.val);
    extras.forEach(v => { if (v != null) { hi = Math.max(hi, v); lo = Math.min(lo, v); } });
    const pad = (hi - lo) * 0.06 || 1;
    hi += pad; lo -= pad;
    const y = p => padT + (hi - p) / (hi - lo) * priceH;
    const step = plotW / bars.length;
    const bw = Math.max(1.5, Math.min(14, step * 0.66));
    const xAt = i => padL + i * step + step / 2;

    const gstep = niceStep(hi - lo, 6);
    ctx.font = "10.5px system-ui, sans-serif";
    ctx.textBaseline = "middle";
    for (let p = Math.ceil(lo / gstep) * gstep; p <= hi; p += gstep) {
      const yy = y(p);
      ctx.strokeStyle = "rgba(255,255,255,.045)";
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(w - padR, yy); ctx.stroke();
      ctx.fillStyle = C.muted;
      ctx.fillText(p.toFixed(2), w - padR + 7, yy);
    }
    ctx.textBaseline = "alphabetic";

    if (st.profile) {
      const { vah, val, poc } = st.profile;
      const yh = y(vah), yl = y(val);
      ctx.fillStyle = "rgba(240,180,41,.07)";
      ctx.fillRect(padL, yh, plotW, yl - yh);
      ctx.setLineDash([5, 4]);
      ctx.lineWidth = 1;
      [[yh, "VAH " + fmt(vah), "rgba(240,180,41,.55)"],
       [yl, "VAL " + fmt(val), "rgba(240,180,41,.55)"],
       [y(poc), "POC " + fmt(poc), C.gold]].forEach(([yy, label, col]) => {
        ctx.strokeStyle = col;
        ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(w - padR, yy); ctx.stroke();
        ctx.fillStyle = col;
        ctx.fillText(label, padL + 6, yy - 3);
      });
      ctx.setLineDash([]);
    }

    if (st.profile && st.profile.vwap != null) {
      const yy = y(st.profile.vwap);
      ctx.strokeStyle = C.cyan;
      ctx.lineWidth = 1.4;
      ctx.setLineDash([2, 3]);
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(w - padR, yy); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = C.cyan;
      ctx.fillText("VWAP " + fmt(st.profile.vwap), padL + 6, yy + 11);
    }

    ctx.fillStyle = "rgba(255,255,255,.02)";
    ctx.fillRect(padL, volTop, plotW, volH);
    bars.forEach((b, i) => {
      const bh = Math.max(1, (b.v / (maxV || 1)) * (volH - 4));
      ctx.fillStyle = b.c >= b.o ? "rgba(61,220,132,.42)" : "rgba(255,92,122,.42)";
      ctx.fillRect(xAt(i) - bw / 2, volTop + volH - bh, bw, bh);
    });

    bars.forEach((b, i) => {
      const up = b.c >= b.o;
      const col = up ? C.up : C.down;
      const x = xAt(i);
      ctx.strokeStyle = col;
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, y(b.h)); ctx.lineTo(x, y(b.l)); ctx.stroke();
      const top = y(Math.max(b.o, b.c)), bot = y(Math.min(b.o, b.c));
      ctx.fillStyle = col;
      ctx.fillRect(x - bw / 2, top, bw, Math.max(1.2, bot - top));
    });

    bars.forEach((b, i) => {
      if (!b.s) return;
      b.s.forEach(s => {
        const long = s.d === "long";
        const a = 0.35 + s.c / 160;
        const x = xAt(i);
        const yy = long ? y(b.l) + 16 : y(b.h) - 16;
        ctx.fillStyle = long ? `rgba(61,220,132,${a})` : `rgba(255,92,122,${a})`;
        ctx.beginPath();
        if (long) { ctx.moveTo(x, yy - 7); ctx.lineTo(x - 5.5, yy + 3);
                    ctx.lineTo(x + 5.5, yy + 3); }
        else { ctx.moveTo(x, yy + 7); ctx.lineTo(x - 5.5, yy - 3);
               ctx.lineTo(x + 5.5, yy - 3); }
        ctx.closePath(); ctx.fill();
        if (s.c >= 75) {
          ctx.strokeStyle = long ? "rgba(61,220,132,.7)" : "rgba(255,92,122,.7)";
          ctx.beginPath(); ctx.arc(x, yy, 9, 0, Math.PI * 2); ctx.stroke();
        }
      });
    });

    if (st.position) {
      const p = st.position;
      const drawLvl = (price, col, label, dash) => {
        const yy = y(price);
        ctx.setLineDash(dash);
        ctx.strokeStyle = col; ctx.lineWidth = 1.2;
        ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(w - padR, yy); ctx.stroke();
        ctx.setLineDash([]);
        chip(ctx, w - padR - 4, yy, label, col, "right");
      };
      const long = p.side === "long";
      const ye = y(p.entry), ys = y(p.stop), y1 = y(p.t1);
      ctx.fillStyle = "rgba(255,92,122,.07)";
      ctx.fillRect(padL, Math.min(ye, ys), plotW, Math.abs(ys - ye));
      ctx.fillStyle = "rgba(61,220,132,.05)";
      ctx.fillRect(padL, Math.min(ye, y1), plotW, Math.abs(y1 - ye));
      drawLvl(p.entry, C.gold,
        `${long ? "LONG" : "SHORT"} ${p.qty}oz @ ${fmt(p.entry)}`, []);
      drawLvl(p.stop, C.down, `SL ${fmt(p.stop)}`, [6, 4]);
      drawLvl(p.t1, C.up, `TP1 ${fmt(p.t1)}`, [3, 3]);
      drawLvl(p.t2, C.up, `TP2 ${fmt(p.t2)}`, [3, 3]);
    }

    ctx.fillStyle = C.muted;
    ctx.font = "10.5px system-ui, sans-serif";
    const every = Math.max(1, Math.ceil(bars.length / 7));
    for (let i = 0; i < bars.length; i += every) {
      ctx.fillText(bars[i].t, xAt(i) - 22, h - 6);
    }

    const last = bars[bars.length - 1];
    chip(ctx, w - padR + 4, y(last.c), fmt(last.c),
      last.c >= last.o ? C.up : C.down, "left");

    if (mouse && mouse.x > padL && mouse.x < w - padR && mouse.y < h - axisH) {
      const i = Math.max(0, Math.min(bars.length - 1,
        Math.floor((mouse.x - padL) / step)));
      const b = bars[i];
      const x = xAt(i);
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(255,255,255,.28)";
      ctx.beginPath();
      ctx.moveTo(x, padT); ctx.lineTo(x, volTop + volH);
      ctx.moveTo(padL, mouse.y); ctx.lineTo(w - padR, mouse.y);
      ctx.stroke();
      ctx.setLineDash([]);
      const priceAt = hi - ((mouse.y - padT) / priceH) * (hi - lo);
      chip(ctx, w - padR + 4, mouse.y, priceAt.toFixed(2), C.gold2, "left");
      const txt = `${b.t}   O ${fmt(b.o)}  H ${fmt(b.h)}  L ${fmt(b.l)}  ` +
                  `C ${fmt(b.c)}  V ${Math.round(b.v)}`;
      ctx.font = "11px ui-monospace, Menlo, monospace";
      const tw = ctx.measureText(txt).width + 14;
      const bx = Math.min(x + 10, w - padR - tw - 4);
      ctx.fillStyle = "rgba(12,11,9,.9)";
      ctx.strokeStyle = C.line;
      ctx.beginPath(); ctx.roundRect(bx, padT + 4, tw, 20, 5);
      ctx.fill(); ctx.stroke();
      ctx.fillStyle = C.text;
      ctx.fillText(txt, bx + 7, padT + 18);
    }
  }

  function drawEquity() {
    const { ctx, w, h } = fit($("equity"));
    ctx.clearRect(0, 0, w, h);
    const curve = st ? st.equity_curve : [];
    if (curve.length < 2) {
      ctx.fillStyle = C.muted;
      ctx.font = "11.5px system-ui";
      ctx.fillText("equity curve builds as the bot trades", 14, h / 2 + 4);
      return;
    }
    const padL = 8, padR = 66, padT = 10, padB = 16;
    const plotW = w - padL - padR, plotH = h - padT - padB;
    const vals = curve.map(p => p[1]);
    const start = st.cfg.balance0;
    let hi = Math.max(...vals, start), lo = Math.min(...vals, start);
    const pad = (hi - lo) * 0.15 || 1;
    hi += pad; lo -= pad;
    const x = i => padL + (i / (curve.length - 1)) * plotW;
    const y = v => padT + (hi - v) / (hi - lo) * plotH;

    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "rgba(255,255,255,.18)";
    ctx.beginPath(); ctx.moveTo(padL, y(start)); ctx.lineTo(w - padR, y(start));
    ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = C.muted;
    ctx.font = "10px system-ui";
    ctx.fillText("start " + start.toFixed(0), padL + 4, y(start) - 4);
    ctx.fillText("equity", w - padR + 7, y(vals[vals.length - 1]) + 4);
    ctx.fillStyle = vals[vals.length - 1] >= start ? C.up : C.down;
    ctx.fillText(vals[vals.length - 1].toFixed(2), w - padR + 7,
      y(vals[vals.length - 1]) - 8);

    const grad = ctx.createLinearGradient(0, padT, 0, h - padB);
    const col = vals[vals.length - 1] >= start ? "61,220,132" : "255,92,122";
    grad.addColorStop(0, `rgba(${col},.32)`);
    grad.addColorStop(1, `rgba(${col},.02)`);
    ctx.beginPath();
    ctx.moveTo(x(0), y(vals[0]));
    vals.forEach((v, i) => ctx.lineTo(x(i), y(v)));
    ctx.lineTo(x(vals.length - 1), h - padB);
    ctx.lineTo(x(0), h - padB);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    ctx.beginPath();
    vals.forEach((v, i) => i ? ctx.lineTo(x(i), y(v)) : ctx.moveTo(x(i), y(v)));
    ctx.strokeStyle = `rgb(${col})`;
    ctx.lineWidth = 1.8;
    ctx.stroke();

    const lx = x(vals.length - 1), ly = y(vals[vals.length - 1]);
    ctx.beginPath(); ctx.arc(lx, ly, 3.5, 0, Math.PI * 2);
    ctx.fillStyle = `rgb(${col})`; ctx.fill();
    ctx.beginPath(); ctx.arc(lx, ly, 7, 0, Math.PI * 2);
    ctx.strokeStyle = `rgba(${col},.4)`; ctx.stroke();
  }

  // ------------------------------------------------------------ controls

  function control(action, value) {
    return api("/api/control", { action, value }).then(apply);
  }

  function loop() {
    if (!st || !st.cfg.playing) return;
    const per = Math.max(1, Math.round(st.cfg.speed / 4));
    control("step", per).then(s => {
      if (s.idx >= s.total - 1) {
        s.cfg.playing = false;
        apply(s);
        toast("End of data — reset to run again");
        return;
      }
      if (s.cfg.playing) timer = setTimeout(loop, 250);
    }).catch(e => {
      toast(e.message);
      if (st) st.cfg.playing = false;
      $("play").textContent = "▶ Play";
    });
  }

  function startPoll() {
    if (poll) return;
    poll = setInterval(() => {
      api("/api/state").then(s => {
        apply(s);
        if (!s.cfg.backtesting) {
          stopPoll();
          toast(`Backtest done: ${s.stats.win_loss} · win rate ` +
            (s.stats.win_rate == null ? "—" : s.stats.win_rate + "%") +
            ` · P&L ${usd(s.stats.total_pnl)}`);
        }
      }).catch(() => {});
    }, 800);
  }
  function stopPoll() { clearInterval(poll); poll = null; }

  $("play").onclick = () => {
    if (!st) return;
    control(st.cfg.playing ? "pause" : "play").then(s => {
      clearTimeout(timer);
      if (s.cfg.playing) loop();
    });
  };
  $("step").onclick = () => { clearTimeout(timer); control("step", 1); };
  $("backtest").onclick = () => {
    clearTimeout(timer);
    control("backtest").then(() => toast("backtest running — bot scalping the full dataset…"));
  };
  $("reset").onclick = () => {
    clearTimeout(timer);
    control("reset").then(apply);
    toast("bot reset — $200 dummy, fresh record");
  };
  $("speed").onchange = e => control("speed", +e.target.value);
  $("risk").onchange = e => control("risk", +e.target.value);
  $("auto").onchange = e => {
    control("auto", e.target.checked).then(() =>
      toast(e.target.checked ? "auto-scalp ON — bot takes ≥ 70% setups"
                             : "auto-scalp off — manual only"));
  };
  document.addEventListener("keydown", e => {
    if (e.target.tagName === "SELECT" || e.target.tagName === "INPUT") return;
    if (e.code === "Space") { e.preventDefault(); $("play").onclick(); }
    if (e.code === "ArrowRight") { e.preventDefault(); $("step").onclick(); }
  });

  const cv = $("chart");
  cv.addEventListener("mousemove", e => {
    const r = cv.getBoundingClientRect();
    mouse = { x: e.clientX - r.left, y: e.clientY - r.top };
    drawChart();
  });
  cv.addEventListener("mouseleave", () => { mouse = null; drawChart(); });
  window.addEventListener("resize", () => { drawChart(); drawEquity(); });

  api("/api/state").then(apply).catch(e => toast("cannot reach bot: " + e.message));
})();
