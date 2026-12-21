/* Liquidity beep: audible attention for liquidity warnings (browser only).
 *
 * Read-only decision support. The beep never places, modifies or closes an
 * order and is not trade approval. It fires only when the liquidity proxy
 * level escalates (WATCH = one soft ping, HIGH = two distinct ascending tones),
 * a new liquidity sweep completes, or Quick-test first reaches ALL PRESENT
 * (one distinct confirmation ping) — never on every poll, never on the first
 * snapshot after load/reconnect, and never while the feed is withheld.
 * A 60s cooldown prevents repeat/sweep spam; a genuine escalation to HIGH
 * bypasses it so a WATCH ping cannot mask a more urgent warning.
 *
 * Pure decision logic (liquidityBeepDecision) is unit-tested in Node; the
 * Web Audio player (createPlayer) is browser-only and safely no-ops in Node.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.GoldLiquidityBeep = factory();
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  const STORAGE_KEY = 'gold-liquidity-beep-enabled';
  const BEEP_COOLDOWN_MS = 60000;
  const LEVEL_RANK = {ok: 0, watch: 1, high: 2, withheld: -1};

  function isObject(v) { return v !== null && typeof v === 'object'; }

  function sweepKey(s) {
    if (!isObject(s)) return '';
    const t = typeof s.time === 'string' ? s.time : '';
    const k = typeof s.kind === 'string' ? s.kind : '';
    const p = s.price != null && Number.isFinite(Number(s.price)) ? String(Number(s.price)) : '';
    return `${t}|${k}|${p}`;
  }

  function sweepsOf(model) {
    return isObject(model) && Array.isArray(model.sweeps) ? model.sweeps : [];
  }

  function newSweeps(prev, next) {
    const seen = new Set(sweepsOf(prev).map(sweepKey).filter(Boolean));
    return sweepsOf(next).filter(s => {
      const key = sweepKey(s);
      return key && !seen.has(key);
    });
  }

  // Decide whether a quick-test transition deserves its one-time ready ping.
  // prev/next are quickTestModel() results. Initial snapshots and stale states
  // are silent; a fresh transition into `context-present` is the only trigger.
  function quickTestBeepDecision(prev, next) {
    const silent = {beeps: 0, kind: null, reason: null, urgent: false};
    if (!isObject(next) || next.fresh !== true || next.state !== 'context-present') return silent;
    if (!isObject(prev) || prev.fresh !== true || prev.state === 'context-present') return silent;
    return {beeps: 1, kind: 'quick-test-ready', reason: 'All Quick-test ingredients present', urgent: false};
  }

  // Decide whether a liquidity transition deserves a beep.
  // prev/next are liquidityModel() results ({fresh, level, sweeps, headline})
  // or null. Returns {beeps: 0|1|2, kind, reason, urgent}; urgent is only
  // true for an escalation into HIGH and lets that warning bypass cooldown.
  function liquidityBeepDecision(prev, next) {
    const silent = {beeps: 0, kind: null, reason: null, urgent: false};
    if (!isObject(next) || next.fresh !== true) return silent;
    // First snapshot / reconnect: never beep for state we did not watch arrive.
    if (!isObject(prev) || prev.fresh !== true) return silent;
    const prevRank = LEVEL_RANK[prev.level];
    const nextRank = LEVEL_RANK[next.level];
    if (nextRank == null || nextRank < 0) return silent;
    const prevR = prevRank == null ? -1 : prevRank;

    let beeps = 0;
    let kind = null;
    let reason = null;
    let urgent = false;
    if (nextRank > prevR) {
      beeps = next.level === 'high' ? 2 : 1;
      kind = 'escalation';
      urgent = next.level === 'high';
      reason = typeof next.headline === 'string' && next.headline ? next.headline : next.level;
    }
    const fresh = newSweeps(prev, next);
    if (fresh.length) {
      const sweepBeeps = next.level === 'high' ? 2 : 1;
      if (sweepBeeps > beeps) {
        beeps = sweepBeeps;
        if (!kind) kind = 'sweep';
        if (!reason) {
          const s = fresh[0];
          const label = s && typeof s.kind === 'string' ? s.kind : 'sweep';
          reason = `New ${label} sweep`;
        }
      } else if (!kind) {
        kind = 'sweep';
        const s = fresh[0];
        const label = s && typeof s.kind === 'string' ? s.kind : 'sweep';
        reason = `New ${label} sweep`;
      }
    }
    return {beeps, kind, reason, urgent};
  }

  function defaultStorage() {
    try {
      if (typeof localStorage !== 'undefined') return localStorage;
    } catch (_) { /* private mode / Node */ }
    return null;
  }

  function defaultAudioContextCtor() {
    try {
      if (typeof window !== 'undefined') {
        return window.AudioContext || window.webkitAudioContext || null;
      }
      if (typeof globalThis !== 'undefined') {
        return globalThis.AudioContext || globalThis.webkitAudioContext || null;
      }
    } catch (_) { /* ignore */ }
    return null;
  }

  // Browser beep player. Options (all optional, for tests):
  //   {storage, AudioContext, now, cooldownMs}
  function createPlayer(options) {
    const opts = isObject(options) ? options : {};
    const storage = opts.storage !== undefined ? opts.storage : defaultStorage();
    const AC = opts.AudioContext !== undefined ? opts.AudioContext : defaultAudioContextCtor();
    const nowFn = typeof opts.now === 'function' ? opts.now : () => Date.now();
    const cooldownMs = Number.isFinite(Number(opts.cooldownMs)) && Number(opts.cooldownMs) >= 0
      ? Number(opts.cooldownMs) : BEEP_COOLDOWN_MS;

    let enabled = false;
    try {
      enabled = storage ? storage.getItem(STORAGE_KEY) === '1' : false;
    } catch (_) { enabled = false; }

    let ctx = null;
    let lastBeepAt = null;

    function ensureContext() {
      if (!AC) return null;
      try {
        if (!ctx) ctx = new AC();
        if (ctx.state === 'suspended' && typeof ctx.resume === 'function') {
          const p = ctx.resume();
          if (p && typeof p.catch === 'function') p.catch(() => {});
        }
        return ctx;
      } catch (_) {
        return null;
      }
    }

    function tone(c, freq, start, dur) {
      const osc = c.createOscillator();
      const gain = c.createGain();
      osc.type = 'sine';
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(0.18, start + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + dur);
      osc.connect(gain);
      gain.connect(c.destination);
      osc.start(start);
      osc.stop(start + dur + 0.02);
    }

    function schedule(count) {
      const c = ensureContext();
      if (!c) return false;
      // Still suspended (no user gesture yet): stay silent rather than queue.
      if (c.state === 'suspended') return false;
      const pattern = count >= 2 ? [880, 1175] : [740];
      const t0 = c.currentTime + 0.02;
      pattern.forEach((freq, i) => tone(c, freq, t0 + i * 0.20, 0.12));
      return true;
    }

    function scheduleReady() {
      const c = ensureContext();
      if (!c || c.state === 'suspended') return false;
      tone(c, 1046, c.currentTime + 0.02, 0.16);
      return true;
    }

    return {
      isEnabled() { return enabled; },
      setEnabled(v) {
        enabled = !!v;
        try { if (storage) storage.setItem(STORAGE_KEY, enabled ? '1' : '0'); } catch (_) {}
        if (enabled) ensureContext(); // called from a click handler: unlocks audio
        return enabled;
      },
      // Play the WATCH ping or HIGH double-tone. Only an actual HIGH
      // escalation may bypass cooldown; repeat sweeps remain rate-limited.
      // Returns true only if sound was actually scheduled.
      play(count, options) {
        if (!enabled) return false;
        const n = count >= 2 ? 2 : 1;
        const urgent = isObject(options) && options.urgent === true;
        const now = nowFn();
        if (!urgent && lastBeepAt !== null && now - lastBeepAt < cooldownMs) return false;
        if (!schedule(n)) return false;
        lastBeepAt = now;
        return true;
      },
      // Separate higher confirmation tone for the Quick-test transition into
      // ALL PRESENT. It shares the 60s cooldown with warning/sweep alerts.
      playReady() {
        if (!enabled) return false;
        const now = nowFn();
        if (lastBeepAt !== null && now - lastBeepAt < cooldownMs) return false;
        if (!scheduleReady()) return false;
        lastBeepAt = now;
        return true;
      },
      // Preview beep for the Test button: plays 1 beep even while disabled
      // (so speakers can be checked before enabling), without consuming the
      // live-alert cooldown.
      test() {
        return schedule(1);
      },
      unlock() { if (enabled) ensureContext(); },
      lastBeepAt() { return lastBeepAt; },
    };
  }

  return {
    STORAGE_KEY, BEEP_COOLDOWN_MS, LEVEL_RANK,
    sweepKey, newSweeps, liquidityBeepDecision, quickTestBeepDecision, createPlayer,
  };
});
