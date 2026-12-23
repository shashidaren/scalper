"""Transparent, rule-based GOLD consensus and entry-guide calculations.

Seven technical rule groups vote BUY, SELL, or NEUTRAL on closed bars.
This module produces analysis and planning levels only; it never places orders.
"""
from __future__ import annotations

from datetime import timedelta

from . import entries, levels, structure

VOTE_COUNT = 7
MIN_BARS = 60
# Closed M5 bars every live signal reads (consensus, zones, CHoCH, alerts,
# journal). The bridge sends more so /simple can build H4; the extra bars stay
# out of the signals, whose targets and H1 zones would otherwise change
# (docs/research-notes.md, 2026-12-23).
SIGNAL_BARS = 1200


def _ema(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (period + 1)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1 - alpha) * result
    return result


def _rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder's smoothed RSI over the available close history."""
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    avg_gain = sum(max(x, 0.0) for x in deltas[:period]) / period
    avg_loss = sum(max(-x, 0.0) for x in deltas[:period]) / period
    for delta in deltas[period:]:
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def _macd(closes: list[float]) -> tuple[float, float] | None:
    """Return latest MACD line and histogram using bounded EMA history."""
    if len(closes) < 35:
        return None
    alpha_fast, alpha_slow, alpha_signal = 2 / 13, 2 / 27, 2 / 10
    fast = slow = closes[0]
    signal = 0.0
    hist = 0.0
    for i, value in enumerate(closes):
        if i:
            fast = alpha_fast * value + (1 - alpha_fast) * fast
            slow = alpha_slow * value + (1 - alpha_slow) * slow
        line = fast - slow
        signal = line if i == 0 else alpha_signal * line + (1 - alpha_signal) * signal
        hist = line - signal
    return line, hist


def _vote(name: str, direction: str, detail: str) -> dict:
    return {"name": name, "vote": direction, "detail": detail}


def _aggregate(bars: list[dict], minutes: int) -> list[dict]:
    """Aggregate only complete, closed buckets with every expected M5 bar.

    The latest constituent is itself a closed M5 bar; a bucket is complete
    only when all of its aligned M5 timestamps are present. This excludes a
    developing higher timeframe candle and gaps within a bucket.
    """
    groups: dict[object, list[dict]] = {}
    for bar in bars:
        t = bar["time"]
        minute_of_day = t.hour * 60 + t.minute
        start = (minute_of_day // minutes) * minutes
        bucket = t.replace(hour=start // 60, minute=start % 60, second=0, microsecond=0)
        groups.setdefault(bucket, []).append(bar)
    out = []
    for start, group in sorted(groups.items()):
        group = sorted(group, key=lambda b: b["time"])
        expected = [start + timedelta(minutes=step) for step in range(0, minutes, 5)]
        if [b["time"] for b in group] != expected:
            continue
        out.append({"time": start, "open": group[0]["open"],
                    "high": max(b["high"] for b in group),
                    "low": min(b["low"] for b in group),
                    "close": group[-1]["close"],
                    "volume": sum(b["volume"] for b in group)})
    return out


def aggregate_closed(bars: list[dict], minutes: int) -> list[dict]:
    """Public alias for `_aggregate`: complete, closed buckets only.

    Shared with `gold_bot.poi` so higher-timeframe point-of-interest detection
    uses the exact same completeness rule as the 15m/1H trend context — a
    forming higher-timeframe candle can never leak into a structure read.
    """
    return _aggregate(bars, minutes)


def _timeframe_trend(bars: list[dict], minutes: int) -> dict:
    grouped = _aggregate(bars, minutes)
    if len(grouped) < 50:
        return {"direction": "unknown", "bars": len(grouped),
                "ema20": None, "ema50": None, "reason": "Need 50 complete closed buckets"}
    asof = bars[-1]["time"] + timedelta(minutes=5)
    minute = (asof.hour * 60 + asof.minute) // minutes * minutes
    bucket_end = asof.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
    if grouped[-1]["time"] != bucket_end - timedelta(minutes=minutes):
        return {"direction": "unknown", "bars": len(grouped), "ema20": None, "ema50": None,
                "reason": "Most recent closed bucket is incomplete or missing"}
    closes = [b["close"] for b in grouped]
    fast, slow, close = _ema(closes, 20), _ema(closes, 50), closes[-1]
    direction = ("bullish" if close > fast and fast > slow else
                 "bearish" if close < fast and fast < slow else "neutral")
    return {"direction": direction, "bars": len(grouped),
            "ema20": round(fast, 2), "ema50": round(slow, 2)}


def _structure_plan(bars: list[dict], index: int, side: str, entry: float,
                    atr: float, digits: int, window: list[dict]) -> dict:
    """Anchor SL/TP to confirmed chart-structure swings when available.

    Prefers the nearest confirmed protective swing for SL and opposing swing
    liquidity levels for TP (SMC-style: SL beyond structure, TP at opposing
    structure). Falls back to the existing recent-swing / R-multiple plan when
    structure gives no usable level. Descriptive chart anchoring — not a
    validated edge.
    """
    sign = 1 if side == "long" else -1
    # Recent-swing fallback (original behaviour).
    recent = window[-10:]
    if side == "long":
        fallback_stop = min(b["low"] for b in recent) - atr * 0.1
    else:
        fallback_stop = max(b["high"] for b in recent) + atr * 0.1
    fallback_risk = abs(entry - fallback_stop)
    fallback_risk = min(2.5 * atr, max(1.2 * atr, fallback_risk))
    fallback_stop = entry - sign * fallback_risk

    pivots = structure.swings(window, strength=structure.DEFAULT_STRENGTH)
    confirmed = [p for p in pivots if p["confirmed_at"] <= len(window) - 1]

    stop = fallback_stop
    sl_source = "recent swing"
    if side == "long":
        candidates = [p["price"] for p in confirmed
                      if p["kind"] == "low" and p["price"] < entry]
        if candidates:
            swing_level = max(candidates)  # nearest protective swing below entry
            struct_stop = swing_level - 0.15 * atr
            risk = entry - struct_stop
            if 0.8 * atr <= risk <= 3.5 * atr:
                stop, sl_source = struct_stop, "structure swing low"
            elif 0 < risk < 0.8 * atr:
                stop = entry - 1.2 * atr  # ATR floor; still beyond the structure swing
                sl_source = "structure swing low (ATR floor)"
            # risk > 3.5*ATR or invalid: keep fallback clamp
    else:
        candidates = [p["price"] for p in confirmed
                      if p["kind"] == "high" and p["price"] > entry]
        if candidates:
            swing_level = min(candidates)  # nearest protective swing above entry
            struct_stop = swing_level + 0.15 * atr
            risk = struct_stop - entry
            if 0.8 * atr <= risk <= 3.5 * atr:
                stop, sl_source = struct_stop, "structure swing high"
            elif 0 < risk < 0.8 * atr:
                stop = entry + 1.2 * atr
                sl_source = "structure swing high (ATR floor)"

    risk = abs(entry - stop)
    if risk <= 0:
        risk = 1.2 * atr
        stop = entry - sign * risk

    # TP targets: prefer opposing structure swings, then R-multiples.
    if side == "long":
        opp = sorted({round(p["price"], 6) for p in confirmed
                      if p["kind"] == "high" and p["price"] > entry})
    else:
        opp = sorted({round(p["price"], 6) for p in confirmed
                      if p["kind"] == "low" and p["price"] < entry}, reverse=True)

    def rr(price: float) -> float:
        return (price - entry) * sign / risk

    targets: list[float] = []
    tp_sources: list[str] = []

    t1 = next((p for p in opp if rr(p) >= 0.8), None)
    if t1 is None:
        t1 = entry + sign * 1.0 * risk
        tp_sources.append("1.0R")
    else:
        tp_sources.append("structure")
    targets.append(t1)

    t2 = next((p for p in opp if (p - targets[-1]) * sign > 0 and rr(p) >= 1.3), None)
    if t2 is None:
        t2 = max(entry + sign * 1.5 * risk, targets[-1] + sign * max(risk * 0.25, atr * 0.05),
                 key=lambda x: x * sign)
        tp_sources.append("1.5R")
    else:
        tp_sources.append("structure")
    targets.append(t2)

    t3 = next((p for p in opp if (p - targets[-1]) * sign > 0 and rr(p) >= 2.0), None)
    if t3 is None:
        t3 = max(entry + sign * 2.0 * risk, targets[-1] + sign * max(risk * 0.25, atr * 0.05),
                 key=lambda x: x * sign)
        tp_sources.append("2.0R")
    else:
        tp_sources.append("structure")
    targets.append(t3)

    out: list[float] = []
    last = entry
    for t in targets:
        v = t
        if (v - last) * sign <= 0:
            v = last + sign * max(risk * 0.5, atr * 0.1)
        out.append(round(v, digits))
        last = v

    return {
        "stop": round(stop, digits),
        "risk": round(risk, digits),
        "targets": out,
        "sl_source": sl_source,
        "tp_sources": tp_sources,
    }


def analyze(bars: list[dict], index: int, quote: dict | None = None) -> dict:
    """Analyze closed bars through `index`; quote prices guide only levels."""
    index = min(index, len(bars) - 1)
    if index < 0 or not bars:
        return {"ready": False, "reason": "Waiting for live closed GOLD bars", "votes": []}

    window = bars[max(0, index - 1499):index + 1]
    current = bars[index]
    close = current["close"]
    closes = [b["close"] for b in window]
    atr = entries._atr(window[-(entries.ATR_N + 1):])
    if len(window) < MIN_BARS or atr is None:
        return {"ready": False,
                "reason": f"Need {MIN_BARS} closed bars for a stable read ({len(window)} available)",
                "price": round(close, 2), "time": current["time"].isoformat(),
                "bars_used": len(window), "votes": []}

    votes: list[dict] = []

    fast = _ema(closes, 20)
    slow = _ema(closes, 50)
    trend = ("up" if fast > slow and close > fast else
             "down" if fast < slow and close < fast else "sideways")
    d = "BUY" if trend == "up" else "SELL" if trend == "down" else "NEUTRAL"
    votes.append(_vote("EMA trend", d,
                       f"EMA20 {fast:.2f} · EMA50 {slow:.2f} · close {close:.2f}"))

    rsi = _rsi(closes)
    d = "BUY" if rsi is not None and rsi >= 55 else "SELL" if rsi is not None and rsi <= 45 else "NEUTRAL"
    votes.append(_vote("RSI momentum", d, f"RSI(14) {rsi:.1f}" if rsi is not None else "warming up"))

    macd = _macd(closes)
    line = hist = None
    if macd:
        line, hist = macd
        threshold = atr * 0.015
        d = "BUY" if hist > threshold else "SELL" if hist < -threshold else "NEUTRAL"
        detail = f"line {line:+.3f} · histogram {hist:+.3f}"
    else:
        d, detail = "NEUTRAL", "warming up"
    votes.append(_vote("MACD momentum", d, detail))

    vwap, _ = entries.session_vwap(bars, index)
    if vwap is None:
        d, detail = "NEUTRAL", "session VWAP unavailable"
    else:
        band = atr * 0.08
        d = "BUY" if close > vwap + band else "SELL" if close < vwap - band else "NEUTRAL"
        detail = f"close {close:.2f} · VWAP {vwap:.2f}"
    votes.append(_vote("Session VWAP", d, detail))

    prof = levels.profile(window[-entries.PROFILE_N:])
    if prof:
        band = atr * 0.08
        d = "BUY" if close > prof["poc"] + band else "SELL" if close < prof["poc"] - band else "NEUTRAL"
        detail = f"POC {prof['poc']:.2f} · VAH {prof['vah']:.2f} · VAL {prof['val']:.2f}"
    else:
        d, detail = "NEUTRAL", "profile unavailable"
    votes.append(_vote("Volume profile", d, detail))

    prior = window[-21:-1]
    prior_high = max(b["high"] for b in prior)
    prior_low = min(b["low"] for b in prior)
    midpoint = (prior_high + prior_low) / 2
    if close > prior_high:
        d, detail = "BUY", f"broke above 20-bar high {prior_high:.2f}"
    elif close < prior_low:
        d, detail = "SELL", f"broke below 20-bar low {prior_low:.2f}"
    elif close > midpoint + atr * 0.2:
        d, detail = "BUY", f"upper half of 20-bar range · mid {midpoint:.2f}"
    elif close < midpoint - atr * 0.2:
        d, detail = "SELL", f"lower half of 20-bar range · mid {midpoint:.2f}"
    else:
        d, detail = "NEUTRAL", f"balanced 20-bar range · mid {midpoint:.2f}"
    votes.append(_vote("20-bar structure", d, detail))

    prior_vol = [b["volume"] for b in window[-21:-1]]
    avg_vol = sum(prior_vol) / len(prior_vol) if prior_vol else 0
    rvol = current["volume"] / avg_vol if avg_vol else 1.0
    candle_range = max(current["high"] - current["low"], 1e-9)
    body_position = (close - current["low"]) / candle_range
    if rvol >= 1.2 and body_position >= 0.65:
        d = "BUY"
    elif rvol >= 1.2 and body_position <= 0.35:
        d = "SELL"
    else:
        d = "NEUTRAL"
    votes.append(_vote("Volume impulse", d,
                       f"relative volume {rvol:.2f}x · close in {body_position:.0%} of range"))

    buys = sum(v["vote"] == "BUY" for v in votes)
    sells = sum(v["vote"] == "SELL" for v in votes)
    neutral = VOTE_COUNT - buys - sells
    majority = VOTE_COUNT // 2 + 1
    indication = "BUY" if buys >= majority else "SELL" if sells >= majority else "HOLD"
    lean = "BULLISH" if buys > sells else "BEARISH" if sells > buys else "MIXED"

    side = "long" if buys > sells else "short" if sells > buys else None
    entry_ref = close
    digits = 2
    if quote:
        point_text = f"{float(quote.get('point_size', 0.01)):.8f}".rstrip("0").rstrip(".")
        digits = max(0, min(6, len(point_text.partition(".")[2])))
    if quote and side:
        entry_ref = float(quote["ask"] if side == "long" else quote["bid"])
    levels_out = None
    if side:
        plan = _structure_plan(bars, index, side, entry_ref, atr, digits, window)
        ref = "live ask/bid reference" if quote else "last closed-bar reference"
        basis = f"{ref} · SL {plan['sl_source']} · TP structure/R-multiple"
        levels_out = {
            "side": side, "entry": round(entry_ref, digits),
            "stop": plan["stop"], "risk": plan["risk"],
            "targets": plan["targets"],
            "basis": basis,
            "sl_source": plan["sl_source"],
            "tp_sources": plan["tp_sources"],
            "status": "consensus" if indication == ("BUY" if side == "long" else "SELL")
                      else "indicative only — no majority",
        }

    trend_15m = _timeframe_trend(window, 15)
    trend_1h = _timeframe_trend(window, 60)
    facts = {
        "trend": trend, "ema20": round(fast, 2), "ema50": round(slow, 2),
        "trend_15m": trend_15m, "trend_1h": trend_1h,
        "rsi14": round(rsi, 1) if rsi is not None else None,
        "macd_line": round(line, 4) if line is not None else None,
        "macd_histogram": round(hist, 4) if hist is not None else None,
        "vwap": round(vwap, 2) if vwap is not None else None,
        "poc": prof["poc"] if prof else None,
        "vah": prof["vah"] if prof else None,
        "val": prof["val"] if prof else None,
        "range_high_20": round(prior_high, 2),
        "range_low_20": round(prior_low, 2),
        "relative_volume": round(rvol, 2),
        "candle_close_position": round(body_position, 3),
        "candle_direction": "up" if current["close"] > current["open"] else
                            "down" if current["close"] < current["open"] else "flat",
    }
    return {
        "ready": True, "price": round(close, digits),
        "time": current["time"].isoformat(), "bars_used": len(window),
        "votes": votes, "buy_votes": buys, "sell_votes": sells,
        "neutral_votes": neutral, "total_votes": VOTE_COUNT,
        "majority_required": majority, "indication": indication, "lean": lean,
        "agreement_pct": round(max(buys, sells) / VOTE_COUNT * 100),
        "atr": round(atr, max(2, digits)), "levels": levels_out, "facts": facts,
        "last_candle": {"open": current["open"], "high": current["high"],
                        "low": current["low"], "close": current["close"]},
        "quote": quote,
    }


def entry_timing(result: dict, bars: list[dict], live: dict) -> dict:
    """Human-readable, rule-based timing gate; never a guarantee or order."""
    if not live.get("active") or not live.get("connected"):
        return {"status": "NO TRADE", "side": None,
                "reason": "Live MT5 feed is not connected; no replay substitute is used."}
    if live.get("market_data_stale") or not live.get("quote_fresh"):
        return {"status": "NO TRADE", "side": None,
                "reason": "Live quote or closed-bar feed is stale. Wait for fresh MT5 data."}
    if not result.get("ready"):
        return {"status": "WAIT", "side": None,
                "reason": result.get("reason", "Waiting for enough closed M5 bars.")}
    if result["indication"] == "HOLD":
        return {"status": "WAIT FOR ALIGNMENT", "side": None,
                "reason": f"No 4-of-7 majority yet ({result['buy_votes']} BUY / {result['sell_votes']} SELL)."}

    side = result["indication"]
    direction = "long" if side == "BUY" else "short"
    higher = result["facts"].get("trend_1h", {})
    opposing = "bearish" if direction == "long" else "bullish"
    if higher.get("bars", 0) < 50 or higher.get("direction") not in ("bullish", "bearish", "neutral"):
        return {"status": "WAIT — 1H HISTORY", "side": side,
                "reason": "Completed 1H context is unavailable or incomplete; wait for reliable higher-timeframe data."}
    if higher.get("direction") == opposing:
        return {"status": "WAIT — 1H CONFLICT", "side": side,
                "reason": f"M5 majority conflicts with the {higher['direction']} 1H trend; wait for alignment or a clear reversal."}
    quote = result.get("quote") or {}
    if quote.get("bid") is None or quote.get("ask") is None:
        return {"status": "WAIT — QUOTE UNAVAILABLE", "side": side,
                "reason": "Live bid/ask quote is unavailable."}
    spread = float(quote["ask"]) - float(quote["bid"])
    atr = float(result["atr"])
    if spread <= 0 or spread > atr * 0.25:
        return {"status": "WAIT — SPREAD", "side": side,
                "reason": f"Current quote spread ${spread:.2f} is too wide versus ATR ${atr:.2f} (rule limit 0.25 ATR)."}

    facts = result["facts"]
    vwap = facts.get("vwap")
    live_price = (float(quote["ask"]) if direction == "long" else float(quote["bid"]))
    if vwap and abs(live_price - vwap) > atr * 1.5:
        return {"status": "WAIT — EXTENDED", "side": side,
                "reason": f"Price is more than 1.5 ATR from session VWAP ${vwap:.2f}; avoid chasing, wait for a pullback or reset."}

    candle = result["last_candle"]
    close_position = facts["candle_close_position"]
    confirms = ((direction == "long" and candle["close"] > candle["open"] and close_position >= 0.60) or
                (direction == "short" and candle["close"] < candle["open"] and close_position <= 0.40))
    if not confirms:
        return {"status": f"WAIT — {side} CONFIRMATION", "side": side,
                "reason": "Majority is present, but the last completed M5 candle did not close strongly in that direction."}

    return {"status": "WAIT — RISK NOT VERIFIED", "side": side,
            "technical_checks_passed": True,
            "reason": ("Technical timing checks passed (4-of-7 majority, aligned closed M5 candle, "
                       "fresh quote, acceptable spread, and no excessive VWAP extension), "
                       "but this read-only dashboard cannot verify your account equity, open exposure, "
                       "broker contract, or actual-fill risk. Do not treat this as trade approval; "
                       "verify risk independently and stand aside if uncertain.")}
