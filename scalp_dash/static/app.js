(function () {
  const canvas = document.getElementById("chart");
  const ctx = canvas.getContext("2d");
  const statusEl = document.getElementById("status");
  const nSel = document.getElementById("n");
  const REFRESH_MS = 15000;
  let data = null;

  function fmt(x) { return x == null ? "—" : Number(x).toFixed(2); }

  function resize() {
    const dpr = window.devicePixelRatio || 1;
    const r = canvas.getBoundingClientRect();
    canvas.width = Math.floor(r.width * dpr);
    canvas.height = Math.floor(r.height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw();
  }

  function draw() {
    if (!data || !data.bars.length) return;
    const w = canvas.getBoundingClientRect().width;
    const h = canvas.getBoundingClientRect().height;
    ctx.clearRect(0, 0, w, h);
    const bars = data.bars;
    const padR = 118, padL = 10, padT = 10, padB = 24;
    const plotW = w - padL - padR, plotH = h - padT - padB;

    // price range including the levels of the most recent session
    let hi = Math.max(...bars.map(b => b.high));
    let lo = Math.min(...bars.map(b => b.low));
    const last = data.sessions[data.sessions.length - 1];
    if (last) { hi = Math.max(hi, last.vah); lo = Math.min(lo, last.val); }
    const pad = (hi - lo) * 0.05 || 1;
    hi += pad; lo -= pad;
    const y = p => padT + (hi - p) / (hi - lo) * plotH;

    // level lines
    const lines = [];
    data.sessions.forEach((s, i) => {
      const alpha = i === data.sessions.length - 1 ? 0.9 : 0.35;
      const tag = s.kind + " " + s.date.slice(5);
      lines.push([s.poc, `rgba(255,213,79,${alpha})`, tag + " POC"]);
      lines.push([s.vah, `rgba(79,195,247,${alpha})`, tag + " VAH"]);
      lines.push([s.val, `rgba(79,195,247,${alpha})`, tag + " VAL"]);
    });
    ctx.font = "11px system-ui, sans-serif";
    ctx.setLineDash([4, 4]);
    lines.forEach(([p, color, label]) => {
      const yy = y(p);
      ctx.strokeStyle = color; ctx.fillStyle = color;
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(w - padR, yy); ctx.stroke();
      ctx.fillText(p.toFixed(2) + " " + label, w - padR + 4, yy + 4);
    });
    ctx.setLineDash([]);

    // candles
    const step = plotW / bars.length;
    const bw = Math.max(1, step * 0.7);
    bars.forEach((b, i) => {
      const x = padL + i * step + step / 2;
      const up = b.close >= b.open;
      ctx.strokeStyle = ctx.fillStyle = up ? "#4caf50" : "#ef5350";
      ctx.beginPath(); ctx.moveTo(x, y(b.high)); ctx.lineTo(x, y(b.low)); ctx.stroke();
      const top = y(Math.max(b.open, b.close));
      const bot = y(Math.min(b.open, b.close));
      ctx.fillRect(x - bw / 2, top, bw, Math.max(1, bot - top));
    });

    // time labels
    ctx.fillStyle = "#888";
    const every = Math.max(1, Math.floor(bars.length / 6));
    for (let i = 0; i < bars.length; i += every) {
      const x = padL + i * step;
      ctx.fillText(bars[i].time.slice(5, 16).replace("T", " "), x, h - 8);
    }
  }

  function renderPanel() {
    const bias = document.getElementById("bias");
    const cls = data.bias ? (data.bias.startsWith("bull") ? "bull" : data.bias.startsWith("bear") ? "bear" : "bal") : "";
    bias.className = cls;
    bias.textContent = data.bias || "not enough sessions yet";

    const t = document.getElementById("levels");
    t.innerHTML = "<tr><th>Session</th><th>POC</th><th>VAH</th><th>VAL</th></tr>" +
      data.sessions.slice().reverse().map(s =>
        `<tr><td>${s.kind} ${s.date}</td><td>${fmt(s.poc)}</td><td>${fmt(s.vah)}</td><td>${fmt(s.val)}</td></tr>` +
        (s.hvn.length || s.lvn.length
          ? `<tr><td colspan="4" class="note">HVN ${s.hvn.map(fmt).join(", ") || "—"} · LVN ${s.lvn.map(fmt).join(", ") || "—"}</td></tr>`
          : "")
      ).join("");
  }

  async function load() {
    try {
      const r = await fetch(`/api/bars?n=${nSel.value}`, { cache: "no-store" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      data = await r.json();
      const last = data.bars[data.bars.length - 1];
      statusEl.textContent = `last bar ${last ? last.time : "—"} · close ${last ? fmt(last.close) : "—"} · updated ${new Date().toLocaleTimeString()}`;
      renderPanel();
      draw();
    } catch (e) {
      statusEl.textContent = "error: " + e.message;
    }
  }

  nSel.addEventListener("change", load);
  window.addEventListener("resize", resize);
  resize();
  load();
  setInterval(load, REFRESH_MS);
})();
