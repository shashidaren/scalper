(() => {
  const $ = id => document.getElementById(id);
  let busy = false;
  const fmt = value => value == null || !Number.isFinite(Number(value)) ? "—" : Number(value).toFixed(2);
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));

  function render(data) {
    const stamp = data.time ? data.time.replace("T", " ").slice(0, 16) : "—";
    $("time").textContent = `${stamp} · bar ${data.idx == null ? "—" : data.idx + 1}/${data.total ?? "—"}`;
    $("refresh").textContent = data.ready ? `${data.bars_used} bars evaluated · ATR ${fmt(data.atr)}` : (data.reason || "Waiting for enough closed bars");
    if (!data.ready) {
      $("summary").innerHTML = `<div class="none"><b>Consensus not ready</b>${esc(data.reason || "Waiting for closed gold bars")}</div>`;
      $("plan").innerHTML = `<h2>Trade plan · SL &amp; targets</h2><div class="none"><b>Not available yet</b>Wait for the minimum history required by the indicators.</div>`;
      $("vote-list").innerHTML = "";
      $("vote-total").textContent = "";
      return;
    }
    const signalClass = data.indication === "BUY" ? "buy" : data.indication === "SELL" ? "sell" : "hold";
    const leanClass = data.lean === "BULLISH" ? "buy" : data.lean === "BEARISH" ? "sell" : "";
    const buy = data.buy_votes || 0, sell = data.sell_votes || 0, neutral = data.neutral_votes || 0;
    $("summary").innerHTML = `
      <div class="hero"><div><div class="caption">MAJORITY INDICATION · ${data.majority_required} OF ${data.total_votes} VOTES NEEDED</div>
      <div class="signal ${signalClass}">${esc(data.indication)}</div><div class="caption">Directional lean: <b class="lean ${leanClass}">${esc(data.lean)}</b> · ${data.agreement_pct}% strongest-side vote share</div></div>
      <div class="bigprice">${fmt(data.price)}<div class="caption">XAU/USD · replay price</div></div></div>
      <div class="score"><span class="pill buy">BUY ${buy}</span><span class="pill sell">SELL ${sell}</span><span class="pill neutral">NEUTRAL ${neutral}</span></div>
      <div class="meter" aria-label="Vote distribution"><i class="up" style="width:${buy / data.total_votes * 100}%"></i><i class="down" style="width:${sell / data.total_votes * 100}%"></i><i class="flat" style="width:${neutral / data.total_votes * 100}%"></i></div>
      <div class="caption" style="margin-top:9px">${data.indication === "HOLD" ? "No side has the required strict majority; wait for stronger alignment." : `${data.indication} has the required majority across the rule groups.`}</div>`;

    const plan = data.levels;
    if (!plan) {
      $("plan").innerHTML = `<h2>Trade plan · SL &amp; targets</h2><div class="none"><b>No clear directional lean</b>Votes are tied; there is no directional level set.</div>`;
    } else {
      const sideName = plan.side === "long" ? "BUY / LONG" : "SELL / SHORT";
      const status = plan.status === "consensus" ? "Majority-backed direction" : "Indicative only — no majority";
      $("plan").innerHTML = `<h2>Trade plan · ${sideName}</h2><div class="caption" style="margin:-5px 0 12px">${esc(status)} · entry reference ${fmt(plan.entry)} · risk ${fmt(plan.risk)} per oz</div>
        <div class="levelgrid"><div class="level"><label>Entry ref</label><b>${fmt(plan.entry)}</b></div><div class="level stop"><label>Stop loss</label><b>${fmt(plan.stop)}</b></div>
        <div class="level target"><label>Target 1 · 1R</label><b>${fmt(plan.targets[0])}</b></div><div class="level target"><label>Target 2 · 1.5R</label><b>${fmt(plan.targets[1])}</b></div><div class="level target"><label>Target 3 · 2R</label><b>${fmt(plan.targets[2])}</b></div></div>
        <div class="notice">${plan.status === "consensus" ? "Levels are a technical planning reference, not an order." : "The lean is not a majority signal. Treat these as a watch-plan only; standing aside is valid."} Stop distance is based on recent swing structure, bounded to 1.2–2.5 ATR.</div>`;
    }
    $("vote-total").textContent = `(${data.buy_votes} BUY · ${data.sell_votes} SELL · ${data.neutral_votes} NEUTRAL)`;
    $("vote-list").innerHTML = data.votes.map(v => `<article class="vote"><div class="name">${esc(v.name)}</div><span class="badge ${esc(v.vote)}">${esc(v.vote)}</span><div class="detail">${esc(v.detail)}</div></article>`).join("");
  }

  async function update() {
    if (busy) return;
    busy = true;
    try {
      const response = await fetch("/api/consensus", {cache:"no-store"});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      render(await response.json());
    } catch (error) {
      $("refresh").textContent = `Could not refresh: ${error.message}`;
      $("refresh").classList.add("error");
    } finally { busy = false; }
  }
  update();
  setInterval(update, 1000);
})();
