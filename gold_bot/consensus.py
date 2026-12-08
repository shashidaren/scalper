"""Transparent, rule-based XAUUSD consensus snapshot.

This is an educational confluence dashboard, not an order engine. Each of
seven distinct technical rule groups casts one BUY, SELL, or NEUTRAL vote on
the current *closed replay bar*. A strict majority is required for an
indication; targets are ATR-based planning levels, never promises.
"""
from __future__ import annotations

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
    """Return latest MACD histogram and line using a bounded EMA history."""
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


def analyze(bars: list[dict], index: int) -> dict:
    """Analyze bars through `index`; never reads a future bar."""
    index = min(index, len(bars) - 1)
    if index < 0 or not bars:
        return {"ready": False, "reason": "Waiting for closed gold bars", "votes": []}

    window = bars[max(0, index - 119):index + 1]
    current = bars[index]
    close = current["close"]
    closes = [b["close"] for b in window]
    atr = entries._atr(window[-(entries.ATR_N + 1):])
    if len(window) < MIN_BARS or atr is None:
        return {"ready": False,
                "reason": f"Need {MIN_BARS} closed bars for a stable consensus ({len(window)} available)",
                "price": round(close, 2), "time": current["time"].isoformat(),
                "bars_used": len(window), "votes": []}

    votes: list[dict] = []

    # Trend: alignment and price location must agree, not just an EMA cross.
    fast = _ema(closes, 20)
    slow = _ema(closes, 50)
    if close > fast and fast > slow:
        d = "BUY"
    elif close < fast and fast < slow:
        d = "SELL"
    else:
        d = "NEUTRAL"
    votes.append(_vote("EMA trend", d,
                       f"EMA20 {fast:.2f} · EMA50 {slow:.2f} · close {close:.2f}"))

    # RSI: use a dead band to avoid voting on small/noisy oscillations.
    rsi = _rsi(closes)
    d = "BUY" if rsi is not None and rsi >= 55 else "SELL" if rsi is not None and rsi <= 45 else "NEUTRAL"
    votes.append(_vote("RSI momentum", d, f"RSI(14) {rsi:.1f}" if rsi is not None else "RSI warming up"))

    # MACD momentum: histogram sign, with an ATR-scaled no-vote zone.
    macd = _macd(closes)
    if macd:
        line, hist = macd
        threshold = atr * 0.015
        d = "BUY" if hist > threshold else "SELL" if hist < -threshold else "NEUTRAL"
        detail = f"MACD {line:+.3f} · histogram {hist:+.3f}"
    else:
        d, detail = "NEUTRAL", "MACD warming up"
    votes.append(_vote("MACD momentum", d, detail))

    # Session VWAP: require meaningful separation from VWAP.
    vwap, _ = entries.session_vwap(bars, index)
    if vwap is None:
        d, detail = "NEUTRAL", "session VWAP unavailable"
    else:
        band = atr * 0.08
        d = "BUY" if close > vwap + band else "SELL" if close < vwap - band else "NEUTRAL"
        detail = f"close {close:.2f} · VWAP {vwap:.2f}"
    votes.append(_vote("Session VWAP", d, detail))

    # Volume profile location, using the same value-area model as the bot.
    prof = levels.profile(window[-entries.PROFILE_N:])
    if prof:
        band = atr * 0.08
        d = "BUY" if close > prof["poc"] + band else "SELL" if close < prof["poc"] - band else "NEUTRAL"
        detail = f"POC {prof['poc']:.2f} · VAH {prof['vah']:.2f} · VAL {prof['val']:.2f}"
    else:
        d, detail = "NEUTRAL", "volume profile unavailable"
    votes.append(_vote("Volume profile", d, detail))

    # 20-bar structure: breakout gets a vote; otherwise require price to be
    # away from the range midpoint to avoid manufacturing a weak signal.
    prior = window[-21:-1]
    prior_high = max(b["high"] for b in prior)
    prior_low = min(b["low"] for b in prior)
    midpoint = (prior_high + prior_low) / 2
    if close > prior_high:
        d, detail = "BUY", f"close broke above 20-bar high {prior_high:.2f}"
    elif close < prior_low:
        d, detail = "SELL", f"close broke below 20-bar low {prior_low:.2f}"
    elif close > midpoint + atr * 0.2:
        d, detail = "BUY", f"upper half of 20-bar range · midpoint {midpoint:.2f}"
    elif close < midpoint - atr * 0.2:
        d, detail = "SELL", f"lower half of 20-bar range · midpoint {midpoint:.2f}"
    else:
        d, detail = "NEUTRAL", f"inside balanced 20-bar range · midpoint {midpoint:.2f}"
    votes.append(_vote("20-bar structure", d, detail))

    # Participation check: only directional when volume expands and the
    # candle closes with its body in the matching half of its range.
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
    votes.append(_vote("Volume impulse", d, f"relative volume {rvol:.2f}x · close in {body_position:.0%} of range"))

    buys = sum(v["vote"] == "BUY" for v in votes)
    sells = sum(v["vote"] == "SELL" for v in votes)
    neutral = VOTE_COUNT - buys - sells
    majority = VOTE_COUNT // 2 + 1
    indication = "BUY" if buys >= majority else "SELL" if sells >= majority else "HOLD"
    lean = "BULLISH" if buys > sells else "BEARISH" if sells > buys else "MIXED"

    # Planning levels only. Select the lean, but clearly flag that without a
    # strict majority this is a watch-plan, not a consensus indication.
    side = "long" if buys > sells else "short" if sells > buys else None
    levels_out = None
    if side:
        swing = window[-10:]
        raw_risk = (close - min(b["low"] for b in swing) + atr * 0.1
                    if side == "long" else max(b["high"] for b in swing) - close + atr * 0.1)
        risk = min(2.5 * atr, max(1.2 * atr, raw_risk))
        stop = close - risk if side == "long" else close + risk
        sgn = 1 if side == "long" else -1
        levels_out = {
            "side": side, "entry": round(close, 2), "stop": round(stop, 2),
            "risk": round(risk, 2), "targets": [
                round(close + sgn * risk, 2),
                round(close + sgn * risk * 1.5, 2),
                round(close + sgn * risk * 2, 2)],
            "basis": "1R / 1.5R / 2R from current closed-bar price",
            "status": "consensus" if indication == ("BUY" if side == "long" else "SELL") else "indicative only — no majority",
        }

    return {
        "ready": True, "price": round(close, 2),
        "time": current["time"].isoformat(), "bars_used": len(window),
        "votes": votes, "buy_votes": buys, "sell_votes": sells,
        "neutral_votes": neutral, "total_votes": VOTE_COUNT,
        "majority_required": majority, "indication": indication, "lean": lean,
        "agreement_pct": round(max(buys, sells) / VOTE_COUNT * 100),
        "atr": round(atr, 2), "levels": levels_out,
    }
