"""The sideways range of the last hour, for the Scalp range tab (`/range`).

Reads closed M1 candles and the live quote. It draws a range, says whether it is
wide enough to pay the spread, and where price sits in it. It is not a signal:
the test of trading it is `range_eval`, results in docs/research-notes.md.
Both use the functions here, so the tab shows what was tested.
"""
from __future__ import annotations

import math
from datetime import timedelta

from .engine import MKT_SLIP

WINDOW = 60            # closed M1 candles that make the range
SLACK = 5              # minutes that may be missing from them
EDGE = 0.20            # the outer part of the range, at the top and the bottom
VISITS = 3             # bottom-top-bottom or top-bottom-top, at least
STOP_BEYOND = 0.20     # stop this far outside the range, in range heights
MAX_COST_SHARE = 0.20  # the round trip may cost this much of the target
HOLD = 15              # minutes
MAX_QUOTE_AGE = 45     # seconds; the bridge sends about every 10
CHART_BARS = 90


def parse_range(lo: str, hi: str) -> tuple[float, float] | None:
    """The owner's own range, or None when neither box is filled."""
    if not lo.strip() and not hi.strip():
        return None
    try:
        a, b = (float(v.replace(",", "")) for v in (lo, hi))
    except ValueError:
        raise ValueError("Type both the low and the high as prices.") from None
    if not (math.isfinite(a) and math.isfinite(b) and 0 < a < b < 1e6):
        raise ValueError("The low must be a price below the high.")
    return a, b


def visits(candles: list[dict], lo: float, hi: float) -> int:
    """How many times price went from one end of the range to the other, plus
    one. A candle that spans both ends tells no order and is skipped."""
    top, bottom = hi - EDGE * (hi - lo), lo + EDGE * (hi - lo)
    count, last = 0, 0
    for b in candles:
        here = (b["high"] >= top) - (b["low"] <= bottom)
        if here and here != last:
            count, last = count + 1, here
    return count


def unbroken(candles: list[dict]) -> bool:
    """No session gap inside the candles."""
    return (candles[-1]["time"] - candles[0]["time"]
            < timedelta(minutes=len(candles) + SLACK))


def round_trip(spread: float) -> float:
    return spread + 2 * MKT_SLIP


def wide_enough(height: float, spread: float) -> bool:
    return round_trip(spread) <= MAX_COST_SHARE * height * (0.5 - EDGE / 2)


def levels(lo: float, hi: float, long: bool) -> tuple[float, float]:
    """(stop, target): beyond the near edge, and the middle of the range."""
    h = hi - lo
    return (lo - STOP_BEYOND * h if long else hi + STOP_BEYOND * h), (lo + hi) / 2


def read(m1: list[dict], status: dict, m1_status: dict,
         own: tuple[float, float] | None = None) -> dict:
    """What the tab shows. No price, range or plan without a current feed."""
    out = {"state": "waiting", "reason": "", "own": own is not None,
           "range": None, "plans": [], "bars": [], "hold_minutes": HOLD,
           "bid": None, "ask": None, "quote_age_seconds": status.get("quote_age_seconds")}
    age = status.get("quote_age_seconds")
    if not m1_status.get("ready"):
        return {**out, "reason": m1_status.get("reason") or "Waiting for M1 candles."}
    if age is None or age > MAX_QUOTE_AGE:
        return {**out, "reason": "The last MT5 price is too old for a scalp."}
    bid, ask = status["bid"], status["ask"]
    out.update(bid=bid, ask=ask, bars=[
        {"time": b["time"].isoformat(), **{k: b[k] for k in ("open", "high", "low", "close")}}
        for b in m1[-CHART_BARS:]])
    candles = m1[-WINDOW:]
    if own is None and (len(candles) < WINDOW or not unbroken(candles)):
        return {**out, "reason": f"Needs {WINDOW} one-minute candles in a row; "
                                 "the market may have just reopened."}
    lo, hi = own or (min(b["low"] for b in candles), max(b["high"] for b in candles))
    h, spread = hi - lo, ask - bid
    if h <= 0:
        return {**out, "reason": "Price has not moved in the last hour."}
    cost = round_trip(spread)
    out["range"] = {
        "lo": lo, "hi": hi, "mid": (lo + hi) / 2, "height": h,
        "buy_below": lo + EDGE * h, "sell_above": hi - EDGE * h,
        "from": None if own else candles[0]["time"].isoformat(),
        "cost": cost, "needed": cost / (MAX_COST_SHARE * (0.5 - EDGE / 2)),
        "visits": visits(candles, lo, hi)}
    if own is None and out["range"]["visits"] < VISITS:
        return {**out, "state": "no_range"}
    if not wide_enough(h, spread):
        return {**out, "state": "too_narrow"}
    if not lo <= bid <= hi:
        return {**out, "state": "broken"}
    at = (bid - lo) / h
    out["state"] = ("near_bottom" if at <= EDGE else
                    "near_top" if at >= 1 - EDGE else "middle")
    for long in (True, False):
        stop, target = levels(lo, hi, long)
        entry = lo + EDGE / 2 * h if long else hi - EDGE / 2 * h
        win, lose = abs(target - entry) - cost, abs(entry - stop) + cost
        out["plans"].append({
            "side": "long" if long else "short",
            "from": lo if long else hi - EDGE * h, "to": lo + EDGE * h if long else hi,
            "stop": stop, "target": target, "win": win, "lose": lose,
            "break_even": lose / (win + lose)})
    return out
