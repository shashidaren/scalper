"""Transparent, rule-based GOLD consensus and entry-guide calculations.

Seven technical rule groups vote BUY, SELL, or NEUTRAL on closed bars.
This module produces analysis and planning levels only; it never places orders.
"""
from __future__ import annotations

from datetime import timedelta

from . import entries, levels

VOTE_COUNT = 7
MIN_BARS = 60


def _ema(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (period + 1)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1 - alpha) * result
    return result


def _rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    changes = [closes[i] - closes[i - 1] for i in range(len(closes) - period, len(closes))]
    gains = sum(max(x, 0.0) for x in changes) / period
    losses = sum(max(-x, 0.0) for x in changes) / period
    if losses == 0:
        return 100.0 if gains else 50.0
    rs = gains / losses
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
        swing = window[-10:]
        raw_risk = (entry_ref - min(b["low"] for b in swing) + atr * 0.1
                    if side == "long" else max(b["high"] for b in swing) - entry_ref + atr * 0.1)
        risk = min(2.5 * atr, max(1.2 * atr, raw_risk))
        sign = 1 if side == "long" else -1
        levels_out = {
            "side": side, "entry": round(entry_ref, digits),
            "stop": round(entry_ref - sign * risk, digits), "risk": round(risk, digits),
            "targets": [round(entry_ref + sign * risk * mult, digits)
                        for mult in (1.0, 1.5, 2.0)],
            "basis": "live ask/bid reference" if quote else "last closed-bar reference",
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
        "atr": round(atr, 2), "levels": levels_out, "facts": facts,
        "last_candle": {"open": current["open"], "high": current["high"],
                        "low": current["low"], "close": current["close"]},
        "quote": quote,
    }


def entry_timing(result: dict, bars: list[dict], live: dict) -> dict:
    """Human-readable, rule-based timing gate; never a guarantee or order.

    Returns the headline status/reason (backward compatible) plus a `gates`
    list so the dashboard can show each check pass/fail. Gate evaluation is
    independent where possible so a trader can see everything that blocks
    entry, not just the first blocker.
    """
    gates: list[dict] = []

    def gate(id: str, label: str, ok: bool | None, detail: str, **extra):
        row = {"id": id, "label": label, "ok": ok, "detail": detail}
        row.update(extra)
        gates.append(row)
        return ok

    connected = bool(live.get("active") and live.get("connected"))
    gate("feed", "Live MT5 feed connected", connected,
         "Connected" if connected else "Live MT5 feed is not connected; no replay substitute is used.")
    fresh = connected and not live.get("market_data_stale") and bool(live.get("quote_fresh"))
    gate("fresh", "Quote and closed-bar feed fresh", fresh if connected else None,
         "Fresh" if fresh else ("Waiting for feed connection" if not connected
                                else "Live quote or closed-bar feed is stale. Wait for fresh MT5 data."))

    ready = bool(result.get("ready"))
    bars_used = result.get("bars_used")
    gate("warmup", f"{MIN_BARS} closed M5 bars ready", ready if connected else None,
         f"{bars_used} bars ready" if ready else result.get("reason", "Waiting for enough closed M5 bars."),
         bars_used=bars_used, bars_needed=MIN_BARS)

    indication = result.get("indication")
    buys = result.get("buy_votes")
    sells = result.get("sell_votes")
    majority = result.get("majority_required", VOTE_COUNT // 2 + 1)
    has_majority = ready and indication in ("BUY", "SELL")
    majority_detail = (f"{buys} BUY / {sells} SELL (need {majority} of {VOTE_COUNT})"
                       if buys is not None and sells is not None else "Waiting for votes")
    gate("majority", "4-of-7 vote majority", has_majority if ready else None,
         majority_detail if ready else "Waiting for warmup",
         buy_votes=buys, sell_votes=sells, majority_required=majority)

    side = indication if has_majority else None
    direction = ("long" if side == "BUY" else "short") if side else None
    opposing = ("bearish" if direction == "long" else "bullish") if direction else None

    facts = result.get("facts") or {}
    higher = facts.get("trend_1h") or {}
    h1_bars = higher.get("bars", 0)
    h1_dir = higher.get("direction")
    h1_known = h1_bars >= 50 and h1_dir in ("bullish", "bearish", "neutral")
    h1_conflict = bool(side and h1_known and h1_dir == opposing)
    h1_ok = h1_known and not h1_conflict
    if not ready or not has_majority:
        h1_detail = (f"1H {h1_dir} ({h1_bars} closed buckets)"
                     if h1_bars else "Waiting for 1H history")
        gate("h1", "1H context aligned", (h1_ok if h1_known else None) if ready else None,
             h1_detail if ready else "Waiting for warmup/direction",
             h1_direction=h1_dir, h1_bars=h1_bars)
    else:
        if not h1_known:
            h1_detail = "Completed 1H context is unavailable or incomplete; wait for reliable higher-timeframe data."
        elif h1_conflict:
            h1_detail = f"M5 majority conflicts with the {h1_dir} 1H trend; wait for alignment or a clear reversal."
        else:
            h1_detail = f"1H {h1_dir} ({h1_bars} closed buckets) — no conflict"
        gate("h1", "1H context aligned", h1_ok, h1_detail,
             h1_direction=h1_dir, h1_bars=h1_bars)

    quote = result.get("quote") or {}
    atr = float(result["atr"]) if result.get("atr") is not None else None
    spread = float(quote.get("ask", 0)) - float(quote.get("bid", 0)) if quote else 0.0
    spread_limit = (atr * 0.25) if atr is not None else None
    spread_ok = (atr is not None and spread > 0 and spread <= spread_limit)
    if atr is None:
        spread_detail = "Waiting for ATR"
    elif not quote:
        spread_detail = f"No live quote (spread unknown; limit ${spread_limit:.2f} = 0.25 × ATR ${atr:.2f})"
    else:
        spread_detail = f"Spread ${spread:.2f} vs limit ${spread_limit:.2f} (0.25 × ATR ${atr:.2f})"
    gate("spread", "Spread acceptable (≤ 0.25 × ATR)", spread_ok if (ready and atr is not None) else None,
         spread_detail, spread=round(spread, 4) if quote else None,
         spread_limit=round(spread_limit, 4) if spread_limit is not None else None,
         atr=round(atr, 4) if atr is not None else None)

    vwap = facts.get("vwap")
    vwap_limit = (atr * 1.5) if atr is not None else None
    live_price = None
    vwap_distance = None
    vwap_distance_atr = None
    if quote and direction:
        try:
            live_price = float(quote["ask"]) if direction == "long" else float(quote["bid"])
        except (KeyError, TypeError, ValueError):
            live_price = None
    if live_price is not None and vwap is not None and atr is not None:
        vwap_distance = live_price - float(vwap)
        vwap_distance_atr = vwap_distance / atr if atr else None
    if vwap is None:
        vwap_ok = True if (ready and has_majority) else None
        vwap_detail = "Session VWAP unavailable (not blocking)"
    elif live_price is None or atr is None:
        # Can't measure extension, but VWAP exists. Don't falsely fail.
        vwap_ok = None
        vwap_detail = f"VWAP ${float(vwap):.2f} available; waiting for directional quote/ATR"
    else:
        vwap_ok = abs(live_price - float(vwap)) <= atr * 1.5
        vwap_detail = (f"Price is {abs(vwap_distance):.2f} ({abs(vwap_distance_atr):.2f} ATR) from VWAP ${float(vwap):.2f}"
                       f" (limit 1.50 ATR = ${vwap_limit:.2f})")
    gate("vwap", "Not extended from VWAP (≤ 1.5 × ATR)", vwap_ok,
         vwap_detail, vwap=round(float(vwap), 4) if vwap is not None else None,
         vwap_distance=round(vwap_distance, 4) if vwap_distance is not None else None,
         vwap_distance_atr=round(vwap_distance_atr, 4) if vwap_distance_atr is not None else None,
         vwap_limit_atr=1.5)

    candle = result.get("last_candle") or {}
    close_position = facts.get("candle_close_position")
    confirms = None
    if ready and has_majority and candle and close_position is not None:
        confirms = ((direction == "long" and candle.get("close", 0) > candle.get("open", 0) and close_position >= 0.60) or
                    (direction == "short" and candle.get("close", 0) < candle.get("open", 0) and close_position <= 0.40))
    candle_detail = "Waiting for directional setup"
    if ready and has_majority and candle:
        if confirms:
            candle_detail = f"Last closed M5 candle confirms {side} (close position {close_position:.0%} of range)"
        elif close_position is not None:
            candle_detail = (f"Last closed M5 candle does not strongly confirm {side} "
                             f"(close position {close_position:.0%} of range)")
        else:
            candle_detail = "Candle confirmation unavailable"
    elif ready and not has_majority:
        candle_detail = "No directional majority to confirm"
    gate("candle", "Last M5 candle confirms direction", confirms,
         candle_detail, close_position=close_position)

    # Headline status preserves the original priority/wording.
    if not connected:
        status, headline_side, reason = ("NO TRADE", None,
                "Live MT5 feed is not connected; no replay substitute is used.")
    elif not fresh:
        status, headline_side, reason = ("NO TRADE", None,
                "Live quote or closed-bar feed is stale. Wait for fresh MT5 data.")
    elif not ready:
        status, headline_side, reason = ("WAIT", None,
                result.get("reason", "Waiting for enough closed M5 bars."))
    elif not has_majority:
        status, headline_side, reason = ("WAIT FOR ALIGNMENT", None,
                f"No 4-of-7 majority yet ({buys} BUY / {sells} SELL).")
    elif not h1_known:
        status, headline_side, reason = ("WAIT — 1H HISTORY", side,
                "Completed 1H context is unavailable or incomplete; wait for reliable higher-timeframe data.")
    elif h1_conflict:
        status, headline_side, reason = ("WAIT — 1H CONFLICT", side,
                f"M5 majority conflicts with the {h1_dir} 1H trend; wait for alignment or a clear reversal.")
    elif spread_ok is False:
        status, headline_side, reason = ("WAIT — SPREAD", side,
                f"Current quote spread ${spread:.2f} is too wide versus ATR ${atr:.2f} (rule limit 0.25 ATR).")
    elif vwap_ok is False:
        status, headline_side, reason = ("WAIT — EXTENDED", side,
                f"Price is more than 1.5 ATR from session VWAP ${float(vwap):.2f}; avoid chasing, wait for a pullback or reset.")
    elif not confirms:
        status, headline_side, reason = (f"WAIT — {side} CONFIRMATION", side,
                "Majority is present, but the last completed M5 candle did not close strongly in that direction.")
    else:
        status, headline_side, reason = (f"{side} ENTRY WINDOW", side,
                "4-of-7 majority, aligned closed M5 candle, fresh quote, acceptable spread, and no excessive VWAP extension. This is a checklist result, not an order.")

    return {
        "status": status,
        "side": headline_side,
        "reason": reason,
        "gates": gates,
        "context": {
            "spread": round(spread, 4) if spread is not None else None,
            "spread_limit": round(spread_limit, 4) if spread_limit is not None else None,
            "spread_atr_pct": round(spread / atr * 100, 2) if spread is not None and atr else None,
            "atr": round(atr, 4) if atr is not None else None,
            "vwap": round(float(vwap), 4) if vwap is not None else None,
            "vwap_distance": round(vwap_distance, 4) if vwap_distance is not None else None,
            "vwap_distance_atr": round(vwap_distance_atr, 4) if vwap_distance_atr is not None else None,
            "live_price": round(live_price, 4) if live_price is not None else None,
            "h1_direction": h1_dir,
            "h1_bars": h1_bars,
        },
    }