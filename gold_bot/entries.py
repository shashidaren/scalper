"""Expert entry engine for gold (XAUUSD): volume-first confluence signals.

Five setups, each requiring a volume confirmation before it fires:

  1. value_breakout  -- acceptance beyond the rolling value area on volume,
                        driving through a low-volume node (fast travel).
  2. poc_pullback    -- trend pullback that tags the POC/value area and gets
                        bought back into the trend.
  3. vwap_reclaim    -- price reclaims session VWAP with volume behind it.
  4. climax_reversal -- volume climax (2x+ relative volume) at a 20-bar extreme
                        with an opposing close: exhaustion, fade the crowd.
  5. value_reversion -- price stretched beyond value on *fading* volume:
                        no conviction, mean-revert back to the POC.

Every signal carries entry / stop / 1.5R / 2.5R targets, a 0-100 confidence
and human-readable reasons. Decisions are made at the close of bar `i`.

Indicator windows are bounded (EMA seeded over the last 200 bars, rolling
value area over the last 60) so `signals_at` is cheap enough to call on
every replay step.
"""
from __future__ import annotations

from . import levels

WARMUP = 40          # bars before any signal
PROFILE_N = 60       # rolling value area window (5 h of M5)
EMA_F, EMA_S = 12, 26
EMA_SEED = 200       # EMA warm-up window
ATR_N = 14
RVOL_N = 20
SWING_N = 20         # climax extreme look-back
MIN_R_MULT = 0.15    # stop tighter than this * ATR is noise -> skip
MAX_R_MULT = 2.5     # stop wider than this * ATR is undisciplined -> skip
T1_R, T2_R = 1.5, 2.5


# ---------------------------------------------------------------- helpers

def _ema(vals: list[float], p: int) -> float:
    k = 2.0 / (p + 1)
    e = vals[0]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
    return e


def _atr(win: list[dict], p: int = ATR_N) -> float | None:
    if len(win) < 2:
        return None
    trs = []
    for j in range(1, len(win)):
        h, l, pc = win[j]["high"], win[j]["low"], win[j - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if not trs:
        return None
    n = min(p, len(trs))
    a = sum(trs[-n:]) / n
    return a if a > 0 else None


def _rvol(bars: list[dict], i: int) -> float:
    lo = max(0, i - RVOL_N)
    prior = [b["volume"] for b in bars[lo:i]]
    if not prior:
        return 1.0
    m = sum(prior) / len(prior)
    return bars[i]["volume"] / m if m > 0 else 1.0


def _skey(b: dict):
    return levels.session_of(b["time"]) or ("gap",)


def _vwap_pair(bars: list[dict], i: int) -> tuple[float | None, float | None]:
    """(vwap including bar i, vwap ending at bar i-1) for the same session."""
    if i < 1:
        return None, None
    key = _skey(bars[i])
    j = i
    while j > 0 and i - j < 600 and _skey(bars[j - 1]) == key:
        j -= 1
    sv = svw = 0.0
    prev = None
    for x in range(j, i + 1):
        b = bars[x]
        svw += ((b["high"] + b["low"] + b["close"]) / 3) * b["volume"]
        sv += b["volume"]
        if x == i - 1 and sv > 0:
            prev = svw / sv
    return (svw / sv if sv > 0 else None), prev


def session_vwap(bars: list[dict], i: int) -> tuple[float | None, float | None]:
    """Public alias: (vwap through bar i, vwap through bar i-1)."""
    return _vwap_pair(bars, i)


def _mk(kind: str, direction: str, entry: float, stop: float, conf: float,
        reasons: list[str], i: int, bars: list[dict], atr: float,
        t1_override: float | None = None) -> dict | None:
    risk = abs(entry - stop)
    if risk <= 0 or not (MIN_R_MULT * atr <= risk <= MAX_R_MULT * atr):
        return None
    sgn = 1.0 if direction == "long" else -1.0
    t1 = t1_override if t1_override is not None else entry + sgn * T1_R * risk
    # keep an override honest: at least 0.8R, at most 3R
    if t1_override is not None:
        rr = (t1 - entry) * sgn / risk
        if not (0.8 <= rr <= 3.0):
            t1 = entry + sgn * T1_R * risk
            rr = T1_R
    else:
        rr = T1_R
    t2 = entry + sgn * T2_R * risk
    return {
        "kind": kind,
        "direction": direction,
        "entry": round(entry, 2),
        "stop": round(stop, 2),
        "targets": [round(t1, 2), round(t2, 2)],
        "rr": round(rr, 2),
        "rr2": T2_R,
        "confidence": int(max(40, min(92, conf))),
        "reasons": reasons,
        "bar": i,
        "time": bars[i]["time"].isoformat(),
    }


# ---------------------------------------------------------------- signals

def signals_at(bars: list[dict], i: int) -> list[dict]:
    """All setup candidates decided at the close of bar `i`."""
    if i < WARMUP or i >= len(bars):
        return []
    b, prev = bars[i], bars[i - 1]
    atr = _atr(bars[max(0, i - ATR_N): i + 1])
    if not atr:
        return []
    rvol = _rvol(bars, i)
    win = bars[max(0, i - EMA_SEED): i + 1]
    closes = [x["close"] for x in win]
    ef, es = _ema(closes, EMA_F), _ema(closes, EMA_S)
    close, open_, hi, lo = b["close"], b["open"], b["high"], b["low"]
    rng = hi - lo or atr
    trend = ("up" if ef > es and close > ef
             else "down" if ef < es and close < ef else "flat")
    vwap, vwap_prev = _vwap_pair(bars, i)
    prof = levels.profile(bars[max(0, i - PROFILE_N + 1): i + 1])
    if not prof or vwap is None:
        return []
    poc, vah, val = prof["poc"], prof["vah"], prof["val"]
    out: list[dict] = []

    # -- 1. value breakout / LVN drive -----------------------------------
    if close > open_ and close > vah and prev["close"] <= vah and rvol >= 1.25:
        lvn_fast = any(vah < x <= vah + 2 * atr for x in prof["lvn"])
        conf = 55 + min(20, (rvol - 1.25) * 20)
        conf += 10 if trend == "up" else 0
        conf += 8 if lvn_fast else 0
        s = _mk(
            "value_breakout", "long", close, min(lo, vah) - 0.25 * atr, conf,
            [f"close {close:.2f} accepted above VAH {vah:.2f}",
             f"relative volume {rvol:.1f}x",
             "LVN overhead -> fast travel" if lvn_fast else "value acceptance",
             f"{trend} trend"], i, bars, atr)
        if s:
            out.append(s)
    if close < open_ and close < val and prev["close"] >= val and rvol >= 1.25:
        lvn_fast = any(val - 2 * atr <= x < val for x in prof["lvn"])
        conf = 55 + min(20, (rvol - 1.25) * 20)
        conf += 10 if trend == "down" else 0
        conf += 8 if lvn_fast else 0
        s = _mk(
            "value_breakout", "short", close, max(hi, val) + 0.25 * atr, conf,
            [f"close {close:.2f} accepted below VAL {val:.2f}",
             f"relative volume {rvol:.1f}x",
             "LVN below -> fast travel" if lvn_fast else "value acceptance",
             f"{trend} trend"], i, bars, atr)
        if s:
            out.append(s)

    # -- 2. POC pullback (trend continuation) -----------------------------
    pullback = lo <= poc and close > val and close > open_
    if pullback and rvol >= 1.0 and trend != "down" and ef > es:
        conf = 50 + (10 if close > ef else 0)
        conf += min(15, (rvol - 1.0) * 12)
        conf += 8 if prev["close"] < prev["open"] else 0
        s = _mk(
            "poc_pullback", "long", close, min(lo, val) - 0.25 * atr, conf,
            [f"pullback tagged POC {poc:.2f} inside value",
             f"held above VAL {val:.2f}, closed back up",
             f"relative volume {rvol:.1f}x", "uptrend continuation"],
            i, bars, atr)
        if s:
            out.append(s)
    if hi >= poc and close < val and close < open_ and rvol >= 1.0 \
            and trend != "up" and ef < es:
        conf = 50 + (10 if close < ef else 0)
        conf += min(15, (rvol - 1.0) * 12)
        conf += 8 if prev["close"] > prev["open"] else 0
        s = _mk(
            "poc_pullback", "short", close, max(hi, val) + 0.25 * atr, conf,
            [f"pullback tagged POC {poc:.2f} inside value",
             f"held below VAH {vah:.2f}, closed back down",
             f"relative volume {rvol:.1f}x", "downtrend continuation"],
            i, bars, atr)
        if s:
            out.append(s)

    # -- 3. VWAP reclaim --------------------------------------------------
    if vwap_prev is not None and prev["close"] < vwap_prev \
            and close > vwap and close > open_ and rvol >= 1.15:
        conf = 50 + min(15, (rvol - 1.15) * 15)
        conf += 12 if trend == "up" else 0
        conf += 8 if close > vah else 0
        s = _mk(
            "vwap_reclaim", "long", close, min(lo, vwap) - 0.25 * atr, conf,
            [f"reclaimed session VWAP {vwap:.2f}",
             f"relative volume {rvol:.1f}x",
             "above value area" if close > vah else "back inside value",
             f"{trend} trend"], i, bars, atr)
        if s:
            out.append(s)
    if vwap_prev is not None and prev["close"] > vwap_prev \
            and close < vwap and close < open_ and rvol >= 1.15:
        conf = 50 + min(15, (rvol - 1.15) * 15)
        conf += 12 if trend == "down" else 0
        conf += 8 if close < val else 0
        s = _mk(
            "vwap_reclaim", "short", close, max(hi, vwap) + 0.25 * atr, conf,
            [f"lost session VWAP {vwap:.2f}",
             f"relative volume {rvol:.1f}x",
             "below value area" if close < val else "back inside value",
             f"{trend} trend"], i, bars, atr)
        if s:
            out.append(s)

    # -- 4. volume climax reversal ---------------------------------------
    prior = bars[max(0, i - SWING_N): i]
    if rvol >= 2.0 and prior:
        plow = min(x["low"] for x in prior)
        phigh = max(x["high"] for x in prior)
        body_pos = (close - lo) / rng           # 0 = at low, 1 = at high
        if lo <= plow and body_pos >= 0.55 and (vwap_prev is None or prev["close"] < vwap_prev):
            conf = 55 + min(20, (rvol - 2.0) * 12)
            conf += 8 if close > val else 0
            s = _mk(
                "climax_reversal", "long", close, lo - 0.2 * atr, conf,
                [f"selling climax: {rvol:.1f}x volume at 20-bar low",
                 f"close in upper {body_pos:.0%} of range (rejection)",
                 f"relative volume {rvol:.1f}x"], i, bars, atr)
            if s:
                out.append(s)
        if hi >= phigh and body_pos <= 0.45 and (vwap_prev is None or prev["close"] > vwap_prev):
            conf = 55 + min(20, (rvol - 2.0) * 12)
            conf += 8 if close < vah else 0
            s = _mk(
                "climax_reversal", "short", close, hi + 0.2 * atr, conf,
                [f"buying climax: {rvol:.1f}x volume at 20-bar high",
                 f"close in lower {1 - body_pos:.0%} of range (rejection)",
                 f"relative volume {rvol:.1f}x"], i, bars, atr)
            if s:
                out.append(s)

    # -- 5. value reversion (extension on fading volume) ------------------
    if close > vah + 1.0 * atr and rvol < 0.9 and close < open_:
        conf = 45 + (10 if trend == "down" else 0)
        conf += 10 if close > vah + 1.5 * atr else 0
        conf += 8 if hi > vah + 1.5 * atr else 0
        t1 = poc if (0.8 <= (close - poc) / abs(close - (hi + 0.3 * atr)) <= 3.0) else None
        s = _mk(
            "value_reversion", "short", close, hi + 0.3 * atr, conf,
            [f"stretched {((close - vah) / atr):.1f} ATR above VAH {vah:.2f}",
             f"volume fading ({rvol:.1f}x) -> no conviction",
             "fade back to the POC"], i, bars, atr, t1_override=t1)
        if s:
            out.append(s)
    if close < val - 1.0 * atr and rvol < 0.9 and close > open_:
        conf = 45 + (10 if trend == "up" else 0)
        conf += 10 if close < val - 1.5 * atr else 0
        conf += 8 if lo < val - 1.5 * atr else 0
        t1 = poc if (0.8 <= (poc - close) / abs((lo - 0.3 * atr) - close) <= 3.0) else None
        s = _mk(
            "value_reversion", "long", close, lo - 0.3 * atr, conf,
            [f"stretched {((val - close) / atr):.1f} ATR below VAL {val:.2f}",
             f"volume fading ({rvol:.1f}x) -> no conviction",
             "fade back to the POC"], i, bars, atr, t1_override=t1)
        if s:
            out.append(s)

    return out


def evaluate_window(bars: list[dict], start: int | None = None,
                    end: int | None = None) -> list[dict]:
    """Signals for bars[start:end]; keeps the strongest of each kind when
    duplicates fire within 3 bars (one idea, one signal)."""
    end = len(bars) if end is None else end
    start = max(WARMUP, 0 if start is None else start)
    raw: list[dict] = []
    for i in range(start, end):
        raw.extend(signals_at(bars, i))
    kept: list[dict] = []
    for s in raw:
        dup = False
        for k in range(len(kept) - 1, -1, -1):
            if s["bar"] - kept[k]["bar"] > 3:
                break
            if kept[k]["kind"] == s["kind"] and kept[k]["direction"] == s["direction"]:
                dup = True
                if s["confidence"] > kept[k]["confidence"]:
                    kept[k] = s
                break
        if not dup:
            kept.append(s)
    return kept


def position_size(balance: float, risk_pct: float, stop_distance: float) -> float:
    """Ounces of gold to risk `risk_pct`% of `balance` across `stop_distance`.

    Floored to 0.1 oz so the size never *exceeds* the plan when the plan is
    reachable. When the ideal size is under the 0.1 oz venue minimum the
    0.1 oz floor would risk more than allowed — so the honest answer there
    is 0.0 (no trade), not 0.1. Callers that want the venue minimum anyway
    must ask for it explicitly; the engine refuses over-risk trades.
    """
    if stop_distance <= 0 or balance <= 0:
        return 0.0
    qty = (balance * risk_pct / 100.0) / stop_distance
    floored = int(qty * 10 + 1e-9) / 10.0      # round DOWN to 0.1 oz
    return floored if floored >= 0.1 else 0.0
