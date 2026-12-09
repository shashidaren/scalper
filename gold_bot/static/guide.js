(function () {
  const $ = id => document.getElementById(id);
  const f = (x, d = 2) => x == null ? "—" : Number(x).toFixed(d);
  const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const MODE = {
    "mean-reversion": ["Fade the value edges", "wait"],
    "trend-long": ["Trend day UP — buy pullbacks", "long"],
    "trend-short": ["Trend day DOWN — sell rallies", "short"],
    "trend-failed": ["Gap trade failed — back to rotation", "wait"],
    "failed-breakout": ["Failed breakout — fade toward POC", "wait"],
    "wait": ["Wait — confirmation window open", "wait"],
    "pre-market": ["Pre-market — plan, don't trade yet", "wait"],
  };

  function toast(t) { const el = $("toast"); el.textContent = t; el.style.display = "block"; setTimeout(() => el.style.display = "none", 2500); }

  function render(g) {
    $("build").textContent = "build " + (g.build ? g.build.commit : "—");
    $("px").textContent = f(g.price);
    $("clock").textContent = g.time ? g.time.replace("T", " ") + " UTC" : "—";
    if (!g.ok) {
      $("mode").textContent = "Not enough history";
      $("mode").className = "mode wait";
      $("reasons").innerHTML = `<li>${esc(g.reason || "")}</li>`;
      $("zones").innerHTML = '<div class="muted">Guide unavailable — stand aside.</div>';
      $("pills").innerHTML = $("nofly").innerHTML = "";
      ["levels", "lvns"].forEach(id => $(id).querySelector("tbody").innerHTML = "");
      $("check").innerHTML = "";
      return;
    }
    $("meta").textContent = `bar ${g.idx + 1}/${g.total} · ATR ${f(g.atr)} · spread ${f(g.spread)} · session ${g.session.kind} ${g.session.date} · VWAP ${f(g.vwap)} · EMA20 ${f(g.ema20)} (${g.stretch_atr >= 0 ? "+" : ""}${f(g.stretch_atr, 2)}×ATR)`;
    const [label, cls] = MODE[g.mode] || [g.mode, "wait"];
    $("mode").textContent = label;
    $("mode").className = "mode " + cls;
    const r = g.regime, o = g.open;
    const rcls = r.name === "bullish" ? "bull" : r.name === "bearish" ? "bear" : "bal";
    $("pills").innerHTML =
      `<span class="pill ${rcls}">value ${esc(r.name)} · overlap ${Math.round(r.overlap * 100)}%</span>` +
      `<span class="pill">${esc(o.phase)} · ${o.open != null ? "open " + f(o.open) + " " : "price "}${esc(o.location)} prior value` +
      (o.confirmation ? " · 30-min hold: " + esc(o.confirmation) : "") + `</span>` +
      `<span class="pill">prev POC ${g.prev.poc_untouched ? "untouched → target" : "already traded"}</span>`;
    $("nofly").innerHTML = g.nofly.length
      ? `<div class="nofly"><b>NO-FLY ZONE</b> — ${g.nofly.map(esc).join("; ")}. No breakout or trend entries here.</div>` : "";
    $("reasons").innerHTML = g.reasons.map(x => `<li>${esc(x)}</li>`).join("");

    // zones
    $("zones").innerHTML = g.zones.length ? g.zones.map(z => {
      const dim = /invalid|weaker/.test(z.status);
      const go = /armed|first test/.test(z.status);
      const dist = z.entry - g.price;
      // A bounded, proportional price map; numerical labels remain visible even
      // when markers overlap. This is not a chart or an execution ladder.
      const points = [z.stop, z.lo, z.hi, z.t1, g.price];
      const min = Math.min(...points), max = Math.max(...points), span = max - min || 1;
      const pct = x => ((x - min) / span * 100).toFixed(2);
      const labels = {approach: "WAIT FOR PRICE", trigger: "WAIT FOR REJECTION", confirmed: "REJECTION OBSERVED", blocked: "STAND ASIDE"};
      return `<div class="zone ${z.side} ${dim ? "dim" : ""}">
        <div class="head">
          <div><b>${z.side === "long" ? "BUY" : "SELL"}</b> · ${esc(z.kind)}
            <span class="status ${go && !dim ? "go" : ""}">${esc(z.status)}</span></div>
          <div class="range">${f(z.lo)} – ${f(z.hi)}
            <span class="muted" style="font-size:11px">(${dist >= 0 ? "+" : ""}${f(dist)} from here)</span></div>
        </div>
        <div class="action ${esc(z.guidance_state || "blocked")}">
          <b>${esc(labels[z.guidance_state] || "WAIT")}</b> · ${esc(z.action || "Review the setup")}
        </div>
        <div class="price-map" aria-label="Price map, increasing left to right">
          <div class="map-track"><div class="map-zone" style="left:${pct(z.lo)}%;width:${pct(z.hi) - pct(z.lo)}%"></div>
            <i class="map-marker stop-marker" style="left:${pct(z.stop)}%"></i>
            <i class="map-marker target-marker" style="left:${pct(z.t1)}%"></i>
            <i class="map-marker now-marker" style="left:${pct(g.price)}%"></i></div>
          <div class="map-legend"><span>■ Zone ${f(z.lo)}–${f(z.hi)}</span><span class="neg">│ Stop ${f(z.stop)}</span><span class="pos">│ T1 ${f(z.t1)}</span><span class="now-label">│ Now ${f(g.price)}</span></div>
        </div>
        <div class="grid">
          <div><span>stop</span>${f(z.stop)}</div>
          <div><span>risk / oz</span>${f(z.risk)}</div>
          <div><span>target 1</span>${f(z.t1)} <small class="muted">(${f(z.rr1, 1)}R)</small></div>
          <div><span>target 2</span>${f(z.t2)} <small class="muted">(${f(z.rr2, 1)}R)</small></div>
          <div><span>target 3</span>${f(z.t3)} <small class="muted">(${f(z.rr3, 1)}R)</small></div>
          <div><span>size</span>${z.tradeable === false ? "—" : f(z.size_oz, 1) + " oz"}</div>
          <div><span>$ at risk</span>${z.tradeable === false ? "—" : f(z.risk_usd)}</div>
        </div>
        <div class="muted" style="margin-top:4px"><b style="color:var(--text)">${esc(z.order || "")}</b>
          ${z.ready ? '<span class="status go">rejection observed</span>' : ""}</div>
        <ul class="muted">${z.why.map(w => `<li>${esc(w)}</li>`).join("")}</ul>
        ${(z.missing && z.missing.length) ? `<div style="margin-top:4px"><b>Still to check:</b> ${z.missing.map(esc).join(" · ")}</div>` : ""}
        ${z.size_note ? `<div class="muted" style="margin-top:4px"><b>Size:</b> ${esc(z.size_note)}</div>` : ""}
      </div>`;
    }).join("") : `<div class="muted">No zones in this mode — stand aside.</div>`;

    // level ladder
    const L = [];
    const add = (n, p, tag) => p != null && L.push([n, p, tag || ""]);
    add("prev RTH high", g.prev.high); add("prev VAH", g.prev.vah, "sell edge");
    add("prev POC", g.prev.poc, g.prev.poc_untouched ? "untouched" : "");
    add("prev VAL", g.prev.val, "buy edge"); add("prev RTH low", g.prev.low);
    if (g.dev) { add("dev VAH", g.dev.vah); add("dev POC", g.dev.poc, "no-fly ±0.25 ATR"); add("dev VAL", g.dev.val); }
    add("session VWAP", g.vwap);
    (g.prev.hvn || []).slice(0, 6).forEach(h => add("HVN", h, "stop shelter"));
    if (g.two_ago) { add("2-days-ago VAH", g.two_ago.vah); add("2-days-ago VAL", g.two_ago.val); }
    L.push(["▶ price now", g.price, "here"]);
    L.sort((a, b) => b[1] - a[1]);
    $("levels").querySelector("tbody").innerHTML = L.map(([n, p, t]) =>
      `<tr class="${t === "here" ? "here" : ""}"><td>${esc(n)}</td><td class="${t === "here" ? "here" : ""}">${f(p)}</td>
       <td class="${p - g.price >= 0 ? "pos" : "neg"}">${t === "here" ? "" : (p - g.price >= 0 ? "+" : "") + f(p - g.price)}</td>
       <td class="muted">${esc(t === "here" ? "" : t)}</td></tr>`).join("");

    $("lvns").querySelector("tbody").innerHTML = g.lvns.length ? g.lvns.map(z =>
      `<tr><td>${f(z.lo)} – ${f(z.hi)}</td><td>${Math.round(z.share * 100)}%</td><td>${esc(z.position)}</td>
       <td>${z.tests}</td><td class="${z.valid ? "pos" : "neg"}">${z.valid ? "yes" : "burned"}</td></tr>`).join("")
      : `<tr><td colspan="5" class="muted">none in the prior session</td></tr>`;

    $("check").innerHTML = g.checklist.map(c => `<li class="${c.ok ? "ok" : "no"}">${esc(c.text)}</li>`).join("");
  }

  function renderAlerts(a) {
    const tg = a.telegram || {};
    const pill = $("tgpill");
    pill.textContent = tg.enabled ? `Telegram: on · ${tg.sent} sent · ${tg.timezone}` : "Telegram: not configured (.env)";
    pill.className = "pill " + (tg.enabled ? "bull" : "");
    if (tg.last_error) pill.textContent += " · last error: " + tg.last_error;
    const feed = a.feed || [];
    $("alerts").innerHTML = feed.length ? feed.slice(0, 25).map(x =>
      `<div class="alert ${esc(x.event)}"><span class="t">${esc(x.time.replace("T", " "))} UTC</span>
       ${x.sent ? "" : '<span class="t">(not sent)</span>'}
${esc(x.text.replace(/<[^>]+>/g, ""))}</div>`).join("")
      : `<div class="muted">no alerts yet — they start with the next new bar</div>`;
  }

  async function load() {
    try {
      const r = await fetch("/api/guide", {cache: "no-store"});
      render(await r.json());
      const a = await fetch("/api/alerts", {cache: "no-store"});
      renderAlerts(await a.json());
    } catch (e) { toast("guide unavailable: " + e.message); }
  }
  $("tgtest").onclick = async () => {
    const r = await fetch("/api/telegram/test", {method: "POST", body: "{}"});
    const d = await r.json();
    toast(d.ok ? "test message sent" : ("failed: " + (d.error || "unknown")));
  };
  load();
  setInterval(load, 5000);
})();
