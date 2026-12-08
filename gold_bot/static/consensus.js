(() => {
  const $ = id => document.getElementById(id);
  let busy = false, pending = null;
  const fmt = value => value == null || !Number.isFinite(Number(value)) ? "—" : Number(value).toFixed(2);
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));

  function render(data) {
    const stamp = data.time ? data.time.replace("T", " ").slice(0, 16) : "—";
    $("time").textContent = `${stamp} · bar ${data.idx == null ? "—" : data.idx + 1}/${data.total ?? "—"}`;
    $("refresh").textContent = data.ready ? `${data.bars_used} bars evaluated · ATR ${fmt(data.atr)}` : (data.reason || "Waiting for enough closed bars");
    const feed = data.feed || {};
    $("active-feed").textContent = feed.kind === "mt5"
      ? `ACTIVE · ${feed.symbol || "MT5"} · ${feed.rows || ""} bars`
      : feed.kind === "live_mt5" ? `ACTIVE · LIVE ${feed.symbol} ${feed.timeframe}`
      : `ACTIVE · ${feed.label || "original CSV"}`;
    $("mt5-restore").hidden = feed.kind !== "mt5";
    const live = data.live_status || {};
    let bridgeText = !live.configured
      ? "Bridge disabled · configure GOLD_MT5_INGEST_TOKEN on the dashboard server."
      : !live.active ? `Token configured · waiting for an authenticated ${live.expected_symbol || "GOLD"} M5 snapshot from the EA.`
      : !live.connected ? `EA disconnected · last snapshot ${live.received_age_seconds}s ago; consensus still displays the most recently received bars.`
      : `EA connected · ${live.symbol} ${live.timeframe} · ${live.bars} bars · last closed ${live.last_bar_utc} UTC · offset ${live.utc_offset_minutes} min · point ${live.point_size}.`;
    if (live.active && live.market_data_stale) bridgeText += " Market bars are stale; check whether the market is closed or the feed stopped.";
    $("bridge-status").textContent = bridgeText;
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

  async function post(path, body) {
    const response = await fetch(path, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (data.error) throw new Error(data.error);
    return data;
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

  function setResult(message, error = false) {
    const node = $("mt5-result");
    node.textContent = message;
    node.classList.toggle("error", error);
  }

  async function selectedPayload() {
    const file = $("mt5-file").files[0];
    if (!file) throw new Error("Choose an MT5 CSV file first");
    if (file.size > 20 * 1024 * 1024) throw new Error("File exceeds the 20 MB import limit");
    const zone = $("mt5-timezone").value.trim();
    if (!zone) throw new Error("Enter the timezone used by the export, such as UTC or +02:00");
    const symbol = $("mt5-symbol").value.trim();
    if (!symbol) throw new Error("Enter the broker symbol");
    return {csv:await file.text(), symbol, timezone:zone, point_size:Number($("mt5-point").value)};
  }

  $("mt5-file").addEventListener("change", () => {
    pending = null;
    $("mt5-activate").disabled = true;
    setResult("File selected. Validate it before activation.");
  });

  $("mt5-preview").onclick = async () => {
    const button = $("mt5-preview");
    button.disabled = true;
    $("mt5-activate").disabled = true;
    try {
      setResult("Reading and validating export…");
      const payload = await selectedPayload();
      const result = await post("/api/mt5/preview", payload);
      const r = result.report;
      pending = payload;
      const mins = r.interval_seconds ? `${Math.round(r.interval_seconds / 60)} min` : "unknown cadence";
      const sorted = r.source_order === "reverse chronological (sorted for replay)"
        ? " · reverse ordered (normalized)"
        : r.source_order === "mixed order (sorted for replay)"
          ? ` · sorted ${r.out_of_order_rows_sorted} out-of-order rows` : "";
      const summary = `Valid MT5 export · ${r.symbol}\n${r.closed_bars} closed bars usable (${r.rows} parsed) · cadence ${mins}${sorted}\nSchema: ${r.header_mode}\n${r.from.replace("T", " ")} → ${(r.last_closed || r.to).replace("T", " ")} · normalized as UTC\nTimezone: ${r.timezone} · ${r.spread_assumption}\nSpread median / p99 / max: $${Number(r.spread_median_price).toFixed(3)} / $${Number(r.spread_p99_price).toFixed(3)} / $${Number(r.spread_max_price).toFixed(3)} · tick volume median / max: ${Number(r.volume_median).toFixed(0)} / ${Number(r.volume_max).toFixed(0)}`;
      setResult(summary + (r.warning ? `\n⚠ ${r.warning}` : "\nReady to activate. Activation resets the dummy ledger and switches the replay source."));
      $("mt5-activate").disabled = !r.consensus_ready;
    } catch (error) {
      pending = null;
      setResult(error.message, true);
    } finally { button.disabled = false; }
  };

  $("mt5-activate").onclick = async () => {
    if (!pending) return;
    if (!confirm("Activate this MT5 export? The active replay will switch datasets and the dummy trade ledger will reset. The original CSV file will remain unchanged.")) return;
    const button = $("mt5-activate");
    button.disabled = true;
    try {
      setResult("Activating normalized MT5 bars…");
      const result = await post("/api/mt5/import", pending);
      pending = null;
      setResult(`Active feed: ${result.feed.symbol} · ${result.feed.rows} closed bars. The dummy ledger was reset.${result.backtesting ? " Full replay is running." : ""}`);
      await update();
    } catch (error) {
      setResult(error.message, true);
      button.disabled = false;
    }
  };

  $("mt5-restore").onclick = async () => {
    if (!confirm("Switch back to the original CSV replay? This resets the dummy ledger again.")) return;
    const button = $("mt5-restore");
    button.disabled = true;
    try {
      const result = await post("/api/mt5/restore", {});
      setResult(`Restored ${result.feed.label}. The original MT5 import remains saved in data/mt5_import.csv.`);
      pending = null;
      await update();
    } catch (error) { setResult(error.message, true); }
    finally { button.disabled = false; }
  };

  update();
  setInterval(update, 1000);
})();
