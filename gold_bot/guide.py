"""Manual-trading guide: where to buy, where to sell, and when to stand aside.

Built on the previous Regular-Trading-Hours (09:30–17:00 ET) volume profile
and the developing session, following the market-profile playbook:

Phase 1 — features
  prev_POC / prev_VAH / prev_VAL     previous RTH session value (70 % of volume
                                     around the POC, levels.profile)
  va_regime                          value-area migration vs. two days ago:
                                     bullish / bearish / balance (>50 % overlap)
  dev_POC / dev_VAH / dev_VAL        developing (current) session value
  session VWAP, ATR(14), spread

Phase 2 — gates (filters, not blind orders)
  no-fly zone     price within 0.25 ATR of prev_POC or dev_POC: no breakout /
                  trend entries (POC chop)
  open location   RTH open inside prior value -> mean-reversion only, fade
                  prev_VAH / prev_VAL after a rejection back inside;
                  open outside -> trend entries in the gap direction once price
                  has held outside for the first 30 min without failing back in
  targets / stops first target = untouched prev_POC or the opposite value
                  edge; stop beyond the nearest HVN / value edge with at least
                  0.5 ATR of buffer

Phase 3 — low-volume nodes
  prior session range cut into 25 equal bins; a bin under 30 % of the mean bin
  volume flanked by heavier bins is an LVN zone. In a bullish regime a pull-
  back into an LVN below price is a dip-buy on the FIRST test; three or more
  tests invalidate the zone (mirror for bearish).

Everything is a *guide*: zones carry an entry range, trigger, stop, two
targets, R multiple, position size for the account, and the reasons. The
human decides. Nothing here places orders.
"""
from __future__ import annotations

from datetime import datetime

from . import engine, entries, levels

NOFLY_ATR = 0.25          # buffer around a POC that is "chop"
STOP_BUFFER_ATR = 0.5     # minimum buffer beyond a level for a stop
MIN_RISK_ATR = 1.0        # a stop closer than 1 ATR to the entry is noise
HVN_REACH_ATR = 1.5       # how far past the level we look for an HVN to hide behind
LVN_BINS = 25             # equal bins across the prior session range
LVN_RATIO = 0.30          # bin volume < 30 % of the mean bin = LVN
LVN_MAX_TESTS = 3         # third test invalidates the zone
CONFIRM_BARS = 6          # 30 min of M5 after the RTH open
OVERLAP_BALANCE = 0.50    # > 50 % value-area overlap = balance / chop
T1_R, T2_R = entries.T1_R, entries.T2_R
T3_R = 4.0                # third target when no level is beyond t2
EMA_N = 20                # pullback reference (5m EMA-20)
STRETCH_ATR = 1.0         # close further than this from EMA-20 = do not chase


# ------------------------------------------------------------------ features

def _sessions(bars: list[dict], i: int) -> dict[tuple, list[int]]:
    """Session key -> bar indices (through bar i)."""
    groups: dict[tuple, list[int]] = {}
    for j in range(0, i + 1):
        k = levels.session_of(bars[j]["time"])
        if k:
            groups.setdefault(k, []).append(j)
    return groups


def va_regime(prev: dict, two_ago: dict) -> tuple[str, float]:
    """('bullish'|'bearish'|'balance'|'mixed', overlap share)."""
    lo, hi = max(prev["val"], two_ago["val"]), min(prev["vah"], two_ago["vah"])
    overlap = max(0.0, hi - lo)
    span = max(prev["vah"], two_ago["vah"]) - min(prev["val"], two_ago["val"])
    share = overlap / span if span > 0 else 1.0
    if share > OVERLAP_BALANCE:
        return "balance", share
    if prev["val"] > two_ago["val"] and prev["vah"] > two_ago["vah"]:
        return "bullish", share
    if prev["vah"] < two_ago["vah"] and prev["val"] < two_ago["val"]:
        return "bearish", share
    return "mixed", share


def lvn_zones(session_bars: list[dict], nbins: int = LVN_BINS,
              ratio: float = LVN_RATIO) -> list[dict]:
    """Equal-bin LVNs of a session: [{lo, hi, share}] (share = vol / mean)."""
    if not session_bars:
        return []
    lo = min(b["low"] for b in session_bars)
    hi = max(b["high"] for b in session_bars)
    if hi <= lo:
        return []
    w = (hi - lo) / nbins
    vol = [0.0] * nbins
    for b in session_bars:
        a = max(0, min(nbins - 1, int((b["low"] - lo) // w)))
        z = max(a, min(nbins - 1, int((b["high"] - lo) // w)))
        share = b["volume"] / (z - a + 1)
        for k in range(a, z + 1):
            vol[k] += share
    mean = sum(vol) / nbins
    if mean <= 0:
        return []
    # contiguous runs of thin bins, flanked on BOTH sides by non-thin bins
    # (a run touching the range edge is just the tail of the day, not a node)
    thin = [v < ratio * mean for v in vol]
    out: list[dict] = []
    k = 0
    while k < nbins:
        if not thin[k]:
            k += 1
            continue
        j = k
        while j + 1 < nbins and thin[j + 1]:
            j += 1
        if k > 0 and j < nbins - 1:
            out.append({"lo": round(lo + k * w, 2), "hi": round(lo + (j + 1) * w, 2),
                        "share": round(min(vol[k:j + 1]) / mean, 2)})
        k = j + 1
    return out


def _touches(bars: list[dict], idxs: list[int], lo: float, hi: float) -> int:
    return sum(1 for j in idxs if bars[j]["low"] <= hi and bars[j]["high"] >= lo)


def _crossed(bars: list[dict], idxs: list[int], level: float) -> bool:
    return any(bars[j]["low"] <= level <= bars[j]["high"] for j in idxs)


# ------------------------------------------------------------------ zones

def _stop_long(zone_lo: float, hvn: list[float], atr: float) -> float:
    """Stop for a long bought down to `zone_lo`: below the nearest HVN under
    it (within reach), else below the zone; >= 0.5 ATR buffer beyond that."""
    below = [h for h in hvn if zone_lo - HVN_REACH_ATR * atr <= h < zone_lo]
    anchor = max(below) if below else zone_lo
    return round(min(anchor, zone_lo) - STOP_BUFFER_ATR * atr, 2)


def _stop_short(zone_hi: float, hvn: list[float], atr: float) -> float:
    above = [h for h in hvn if zone_hi < h <= zone_hi + HVN_REACH_ATR * atr]
    anchor = min(above) if above else zone_hi
    return round(max(anchor, zone_hi) + STOP_BUFFER_ATR * atr, 2)


def _zone(side: str, kind: str, lo: float, hi: float, stop: float,
          targets: list[float], atr: float, balance: float, risk_pct: float,
          why: list[str], status: str = "armed", level: float | None = None) -> dict:
    entry = (lo + hi) / 2
    level = entry if level is None else level
    sgn = 1.0 if side == "long" else -1.0
    risk = sgn * (entry - stop)
    if risk < MIN_RISK_ATR * atr:            # ATR is the floor, not a suggestion
        risk = MIN_RISK_ATR * atr
        stop = round(entry - sgn * risk, 2)
    # Choose each subsequent level strictly beyond the previous target.
    # Fallbacks are illustrative R projections, not observed market levels.
    lv = sorted({round(t, 2) for t in targets if sgn * (t - entry) > 0},
                key=lambda t: sgn * (t - entry))
    t1_level = next((t for t in lv if sgn * (t - entry) / risk >= 0.8), None)
    t1 = t1_level if t1_level is not None else round(entry + sgn * T1_R * risk, 2)
    t2_level = next((t for t in lv if sgn * (t - t1) > 0 and
                     sgn * (t - entry) / risk >= T2_R * 0.8), None)
    t2 = t2_level if t2_level is not None else round(
        entry + sgn * max(T2_R * risk, sgn * (t1 - entry) + max(risk, 0.01)), 2)
    # Round-off at very small risk must not create equal targets.
    if sgn * (t2 - t1) <= 0:
        t2 = round(t1 + sgn * 0.01, 2)
    t3_level = next((t for t in lv if sgn * (t - t2) > 0 and
                     sgn * (t - entry) / risk >= T3_R * 0.8), None)
    t3 = t3_level if t3_level is not None else round(
        entry + sgn * max(T3_R * risk, sgn * (t2 - entry) + max(risk, 0.01)), 2)
    if sgn * (t3 - t2) <= 0:
        t3 = round(t2 + sgn * 0.01, 2)
    size = entries.position_size(balance, risk_pct, risk)
    size = min(size, 2.0)
    # a zone whose 0.1 oz venue floor would over-risk is not tradeable as a
    # guide entry on this account — say so instead of printing a size that
    # silently breaks the risk rule (CORRECTED 2026-12-08)
    risk_cap = balance * risk_pct / 100.0
    size_note = None
    if size <= 0.0:
        size_note = (f"no trade: a {risk:.2f} stop needs less than the 0.1 oz "
                     f"minimum (0.1 oz would risk ${0.1 * risk:.2f} vs the "
                     f"${risk_cap:.2f} cap)")
    return {
        "side": side, "kind": kind, "status": status, "level": round(level, 2),
        "lo": round(lo, 2), "hi": round(hi, 2), "entry": round(entry, 2),
        "stop": round(stop, 2), "t1": round(t1, 2), "t2": round(t2, 2),
        "t3": round(t3, 2),
        "t1_source": "level" if t1_level is not None else "projection",
        "t2_source": "level" if t2_level is not None else "projection",
        "t3_source": "level" if t3_level is not None else "projection",
        "risk": round(risk, 2),
        "rr1": round(sgn * (t1 - entry) / risk, 2),
        "rr2": round(sgn * (t2 - entry) / risk, 2),
        "rr3": round(sgn * (t3 - entry) / risk, 2),
        "size_oz": size, "risk_usd": round(size * risk, 2),
        "tradeable": size > 0.0, "size_note": size_note,
        "why": why,
    }


def _position_guidance(z: dict, bar: dict, atr: float, stretch: float,
                       nofly: list, mode: str) -> None:
    """Describe the next step for a zone, based only on the closed bar.

    A rejection is a zone touch, a wick through its reference level, and a
    close back across that level. This is a heuristic, not an execution signal.
    """
    price = bar["close"]
    long = z["side"] == "long"
    level = z["level"]
    touch = bar["low"] <= z["hi"] and bar["high"] >= z["lo"]
    rejection = touch and ((bar["low"] < level < price and bar["low"] < min(bar["open"], price))
                           if long else
                           (bar["high"] > level > price and bar["high"] > max(bar["open"], price)))
    approaching = price > z["hi"] if long else price < z["lo"]
    inside = z["lo"] <= price <= z["hi"]
    invalid = "invalid" in z["status"] or "burned" in z["status"]
    stretched = stretch > STRETCH_ATR if long else stretch < -STRETCH_ATR
    stop_touched = bar["low"] <= z["stop"] if long else bar["high"] >= z["stop"]
    too_far = price > z["hi"] + 0.5 * atr if long else price < z["lo"] - 0.5 * atr
    missing = []
    if stop_touched:
        missing.append("The latest bar touched the stop; the intrabar sequence is unknown")
    if rejection and too_far:
        missing.append("The close is over 0.5 ATR beyond the zone; do not chase")
    if invalid:
        missing.append("Zone invalid: " + z["status"])
    if not z.get("tradeable"):
        missing.append(z.get("size_note") or "Position exceeds the risk cap")
    if mode in ("wait", "pre-market"):
        missing.append("Wait for the RTH open and any required 30-minute confirmation")
    if nofly:
        missing.append("Price is in a POC no-fly zone; stand aside")
    if stretched:
        missing.append(f"Price is stretched {stretch:+.2f} ATR from EMA20; do not chase")
    if not rejection:
        missing.append(f"Wait for a 5m zone touch and rejection wick through {level:.2f}, "
                       f"closing back {'above' if long else 'below'} that level")
    blocked = invalid or not z.get("tradeable") or mode in ("wait", "pre-market") or bool(nofly) or stretched or stop_touched or too_far
    if invalid or not z.get("tradeable"):
        state, action = "blocked", "Stand aside — this setup is not tradeable"
    elif mode in ("wait", "pre-market") or nofly:
        state, action = "blocked", "Stand aside — wait for the market gate to clear"
    elif stop_touched:
        state, action = "blocked", "Stand aside — the latest bar touched the stop"
    elif rejection and too_far:
        state, action = "blocked", "Rejection closed too far beyond the zone — do not chase"
    elif rejection and not stretched:
        state, action = "confirmed", "Rejection seen on the latest closed 5m bar — review risk before acting"
    elif approaching:
        distance = price - z["hi"] if long else z["lo"] - price
        state = "approach"
        action = (f"Wait for a {'pullback' if long else 'rally'} into {z['lo']:.2f}–{z['hi']:.2f} "
                  f"({distance:.2f} / {distance / atr:.2f} ATR away); do not chase")
    elif inside:
        state, action = "trigger", "Price is in the zone — wait for a 5m rejection close"
    else:
        state, action = "blocked", "Price is past the zone — wait for a reclaim; do not chase"
    z.update({"guidance_state": state, "action": action, "missing": missing,
              "ready": state == "confirmed" and not blocked,
              "order": ("Review the closed-bar setup; no order placed" if state == "confirmed"
                        else "Wait for confirmation; no resting order")})


# ------------------------------------------------------------------ main

def compute(bars: list[dict], i: int, balance: float = 200.0,
            risk_pct: float = 1.0) -> dict:
    """The guide at the close of bar i."""
    if i < 1 or i >= len(bars):
        return {"ok": False, "reason": "no bars"}
    b = bars[i]
    price = b["close"]
    atr = entries._atr(bars[max(0, i - entries.ATR_N): i + 1]) or 1.0
    ema20 = entries._ema([x["close"] for x in bars[max(0, i - 120): i + 1]], EMA_N)
    stretch = (price - ema20) / atr            # +: above EMA, in ATRs
    groups = _sessions(bars, i)
    cur_key = levels.session_of(b["time"])
    today = cur_key[1] if cur_key else b["time"].date()

    rth_keys = sorted(k for k in groups if k[0] == "RTH" and k[1] < today)
    if cur_key and cur_key[0] == "ON":
        # overnight for date D: the prior RTH is D-1 or earlier -> already < today
        pass
    if not rth_keys:
        return {"ok": False, "reason": "no completed RTH session yet — "
                                       "need at least one prior 09:30–17:00 ET day",
                "price": price, "atr": round(atr, 2),
                "time": b["time"].isoformat()}
    prev_key = rth_keys[-1]
    prev_bars = [bars[j] for j in groups[prev_key]]
    prev = levels.profile(prev_bars)
    two = levels.profile([bars[j] for j in groups[rth_keys[-2]]]) \
        if len(rth_keys) >= 2 else None
    prev_hi = max(x["high"] for x in prev_bars)
    prev_lo = min(x["low"] for x in prev_bars)

    regime, overlap = (va_regime(prev, two) if two else ("unknown", 0.0))

    # developing session
    cur_idx = groups.get(cur_key, []) if cur_key else []
    dev = levels.profile([bars[j] for j in cur_idx]) if len(cur_idx) >= 3 else None
    vwap, _ = entries.session_vwap(bars, i)

    # -- open location gate (RTH of today) ------------------------------
    rth_today = groups.get(("RTH", today), [])
    if rth_today:
        o = bars[rth_today[0]]["open"]
        if prev["val"] <= o <= prev["vah"]:
            open_loc = "inside"
        else:
            open_loc = "above" if o > prev["vah"] else "below"
        held = None
        if open_loc != "inside":
            window = rth_today[:CONFIRM_BARS]
            edge = prev["vah"] if open_loc == "above" else prev["val"]
            fails = [j for j in window
                     if (bars[j]["close"] < edge if open_loc == "above"
                         else bars[j]["close"] > edge)]
            if len(window) < CONFIRM_BARS:
                held = "pending"
            else:
                held = "held" if not fails else "failed"
        open_info = {"phase": "RTH", "open": round(o, 2), "location": open_loc,
                     "confirmation": held,
                     "bars_in": len(rth_today)}
    else:
        loc = "inside" if prev["val"] <= price <= prev["vah"] \
            else ("above" if price > prev["vah"] else "below")
        open_info = {"phase": "pre-RTH" if cur_key else "break",
                     "open": None, "location": loc, "confirmation": None,
                     "bars_in": 0}
        open_loc, held = loc, None

    # -- no-fly zone -----------------------------------------------------
    nofly = []
    if abs(price - prev["poc"]) <= NOFLY_ATR * atr:
        nofly.append(f"within {NOFLY_ATR} ATR of prev POC {prev['poc']:.2f}")
    if dev and abs(price - dev["poc"]) <= NOFLY_ATR * atr:
        nofly.append(f"within {NOFLY_ATR} ATR of developing POC {dev['poc']:.2f}")

    # -- untouched levels (targets) --------------------------------------
    session_idx = cur_idx
    poc_untouched = not _crossed(bars, session_idx, prev["poc"])

    # -- LVN zones with test counts ---------------------------------------
    lvns = []
    for z in lvn_zones(prev_bars):
        tests = _touches(bars, session_idx, z["lo"], z["hi"])
        side = "below" if z["hi"] < price else ("above" if z["lo"] > price else "at")
        lvns.append({**z, "tests": tests, "position": side,
                     "valid": tests < LVN_MAX_TESTS})

    # -- mode ------------------------------------------------------------
    reasons: list[str] = []
    if not rth_today:
        mode = "pre-market"
        reasons.append(f"before the RTH open (09:30 ET), price {open_loc} prior "
                       f"value: fade the edges only on clear rejections; the "
                       f"day's mode is set by the open")
    elif open_loc == "inside":
        mode = "mean-reversion"
        reasons.append("opened / trading inside prior value: fade the value "
                       "edges, no breakouts")
    elif held == "held":
        back_in = (price <= prev["vah"]) if open_loc == "above" else (price >= prev["val"])
        if back_in:
            mode = "trend-failed"
            reasons.append(f"opened {open_loc} prior value and held the first "
                           f"{CONFIRM_BARS * 5} min, but price is now back "
                           f"{'inside' if prev['val'] <= price <= prev['vah'] else 'through'} "
                           f"prior value: the gap trade is over — treat as "
                           f"mean-reversion, do NOT chase the original direction")
        else:
            mode = "trend-long" if open_loc == "above" else "trend-short"
            reasons.append(f"opened {open_loc} prior value and held outside for "
                           f"the first {CONFIRM_BARS * 5} min: trade with the gap")
    elif held == "failed":
        mode = "failed-breakout"
        reasons.append(f"opened {open_loc} prior value but fell back inside: "
                       f"fade toward prev POC")
    elif held == "pending":
        mode = "wait"
        reasons.append(f"opened {open_loc} prior value — wait for the "
                       f"{CONFIRM_BARS * 5}-min confirmation window")
    else:
        mode = "wait"
        reasons.append("waiting for the first bars of RTH")
    if regime == "balance":
        reasons.append(f"value areas overlap {overlap:.0%}: balance day — "
                       f"expect rotation, take profits at the POC")
    elif regime in ("bullish", "bearish"):
        reasons.append(f"value migrating {regime} vs. two days ago")
    if nofly:
        reasons.append("NO-FLY: " + "; ".join(nofly) + " — stand aside for "
                       "breakouts/trend entries until price leaves the POC")

    # -- zones -----------------------------------------------------------
    hvn = prev["hvn"]
    zones: list[dict] = []
    k = dict(atr=atr, balance=balance, risk_pct=risk_pct)
    buf = NOFLY_ATR * atr

    def tgt_long():
        t = [prev["vah"], prev_hi]
        if poc_untouched and prev["poc"] > price:
            t.insert(0, prev["poc"])
        return t

    def tgt_short():
        t = [prev["val"], prev_lo]
        if poc_untouched and prev["poc"] < price:
            t.insert(0, prev["poc"])
        return t

    near = [x for x in ([dev["poc"], dev["vah"], dev["val"]] if dev else []) + [vwap]
            if x is not None]
    allow_fade = mode in ("mean-reversion", "failed-breakout", "trend-failed",
                          "pre-market", "wait")
    allow_trend = mode in ("trend-long", "trend-short") and not nofly

    if allow_fade or mode == "trend-long":
        # long at prev VAL (support) — fade or trend-pullback
        zones.append(_zone(
            "long", "prev VAL", prev["val"] - buf, prev["val"] + buf,
            _stop_long(prev["val"] - buf, hvn, atr),
            near + [prev["poc"], prev["vah"], prev_hi], level=prev["val"],
            why=["prev VAL = lower edge of yesterday's value",
                 "trigger: rejection candle closing back above VAL "
                 "(wick below, close above)",
                 "POC is a possible target" + (" (untouched today)" if poc_untouched else "")],
            status="armed" if price > prev["val"] - buf else "price below — invalid until reclaimed",
            **k))
    if allow_fade or mode == "trend-short":
        zones.append(_zone(
            "short", "prev VAH", prev["vah"] - buf, prev["vah"] + buf,
            _stop_short(prev["vah"] + buf, hvn, atr),
            near + [prev["poc"], prev["val"], prev_lo], level=prev["vah"],
            why=["prev VAH = upper edge of yesterday's value",
                 "trigger: rejection candle closing back below VAH "
                 "(wick above, close below)",
                 "POC is a possible target" + (" (untouched today)" if poc_untouched else "")],
            status="armed" if price < prev["vah"] + buf else "price above — invalid until lost",
            **k))
    if allow_trend and mode == "trend-long":
        # acceptance retest of prev VAH from above
        zones.append(_zone(
            "long", "VAH retest (acceptance)", prev["vah"] - buf, prev["vah"] + buf,
            _stop_long(prev["vah"] - buf, hvn, atr),
            [prev_hi], level=prev["vah"], why=[
                "price accepted above yesterday's value; old VAH = new support",
                "trigger: pullback holds VAH and closes back up",
                "invalid if a 5-min close back inside value"], **k))
    if allow_trend and mode == "trend-short":
        zones.append(_zone(
            "short", "VAL retest (acceptance)", prev["val"] - buf, prev["val"] + buf,
            _stop_short(prev["val"] + buf, hvn, atr),
            [prev_lo], level=prev["val"], why=[
                "price accepted below yesterday's value; old VAL = new resistance",
                "trigger: pullback holds VAL and closes back down",
                "invalid if a 5-min close back inside value"], **k))
    # LVN dip-buy / rip-sell per regime
    for z in lvns:
        if not z["valid"]:
            continue
        if regime == "bullish" and z["position"] == "below" and not nofly:
            zones.append(_zone(
                "long", f"LVN dip-buy ({z['tests']} test)",
                z["lo"], z["hi"], round(z["lo"] - STOP_BUFFER_ATR * atr, 2),
                tgt_long(), level=(z["lo"] + z["hi"]) / 2, why=[
                    f"low-volume node {z['lo']:.2f}–{z['hi']:.2f} "
                    f"({z['share']:.0%} of mean bin volume): price should bounce fast",
                    "bullish value migration: buy the first dip into it",
                    f"tested {z['tests']}x today — invalid at {LVN_MAX_TESTS}"],
                status="first test — watch" if z["tests"] <= 1 else
                       f"tested {z['tests']}x — weaker", **k))
        if regime == "bearish" and z["position"] == "above" and not nofly:
            zones.append(_zone(
                "short", f"LVN rip-sell ({z['tests']} test)",
                z["lo"], z["hi"], round(z["hi"] + STOP_BUFFER_ATR * atr, 2),
                tgt_short(), level=(z["lo"] + z["hi"]) / 2, why=[
                    f"low-volume node {z['lo']:.2f}–{z['hi']:.2f} "
                    f"({z['share']:.0%} of mean bin volume): price should reject fast",
                    "bearish value migration: sell the first rally into it",
                    f"tested {z['tests']}x today — invalid at {LVN_MAX_TESTS}"],
                status="first test — watch" if z["tests"] <= 1 else
                       f"tested {z['tests']}x — weaker", **k))

    # nearest zones first
    zones.sort(key=lambda z: abs(z["entry"] - price))

    # Explain what to wait for using the latest closed bar, not just the
    # location of its close. A zone is never a recommendation to rest an order.
    for z in zones:
        _position_guidance(z, b, atr, stretch, nofly, mode)

    # CORRECTED 2026-12-08: this used to be four facts and three hardcoded
    # {"ok": True} lines — a "checklist" that could never fail. It now checks
    # the actual armed zones; with no tradeable zone the last three are false.
    armed = [z for z in zones if "invalid" not in z["status"] and z.get("tradeable")]
    buf_ok = all(abs(abs(z["entry"] - z["stop"]) - z["risk"]) < 0.02
                 and z["risk"] >= STOP_BUFFER_ATR * atr - 1e-6 for z in armed)
    lvl_ok = any(z["rr1"] >= 0.8 and z["t1_source"] == "level" for z in armed)
    size_ok = all(z["risk_usd"] <= balance * risk_pct / 100.0 + 1e-6 for z in armed)
    checklist = [
        {"ok": not nofly, "text": "Price is NOT within 0.25 ATR of a POC (no-fly zone)"},
        {"ok": open_loc != "inside" or mode == "mean-reversion",
         "text": "Trade type matches the open: inside value = fade edges only; "
                 "outside value = trend only after 30-min hold"},
        {"ok": regime != "balance", "text": "Not a balance day (value overlap "
                                           f"{overlap:.0%}) — if it is, target the POC and size down"},
        {"ok": bool(armed) and buf_ok,
         "text": "Stop sits beyond an HVN / value edge with ≥ 0.5 ATR buffer"},
        {"ok": bool(armed) and lvl_ok,
         "text": "First target is a real level (untouched POC or opposite edge) paying ≥ 0.8R"},
        {"ok": bool(armed) and size_ok,
         "text": f"Size = {risk_pct:.1f}% of ${balance:.0f} / stop distance, max 2 oz "
                 f"(0.1 oz floor respected)"},
        {"ok": not engine.weekend_blocked(b["time"]),
         "text": "Not inside weekend flat window (Fri 20:00 - Sun 22:00 UTC)"},
    ]
    return {
        "ok": True,
        "time": b["time"].isoformat(),
        "price": price, "atr": round(atr, 2), "spread": round(b["spread"], 2),
        "vwap": round(vwap, 2) if vwap else None,
        "ema20": round(ema20, 2), "stretch_atr": round(stretch, 2),
        "session": {"kind": cur_key[0] if cur_key else "break",
                    "date": today.isoformat()},
        "prev": {"date": prev_key[1].isoformat(), "poc": prev["poc"],
                 "vah": prev["vah"], "val": prev["val"], "high": prev_hi,
                 "low": prev_lo, "hvn": hvn, "poc_untouched": poc_untouched},
        "two_ago": ({"date": rth_keys[-2][1].isoformat(), "poc": two["poc"],
                     "vah": two["vah"], "val": two["val"]} if two else None),
        "dev": ({"poc": dev["poc"], "vah": dev["vah"], "val": dev["val"]}
                if dev else None),
        "regime": {"name": regime, "overlap": round(overlap, 2)},
        "open": open_info,
        "nofly": nofly,
        "mode": mode,
        "reasons": reasons,
        "lvns": lvns,
        "zones": zones,
        "checklist": checklist,
    }
