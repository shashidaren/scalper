"""The sideways range of the last hour, for the Scalp range tab (`/range`).

Reads closed M1 candles and the live quote. It draws a range, says whether it is
wide enough to pay the spread, and where price sits in it. It is not a signal:
the test of trading it is `range_eval`, results in docs/research-notes.md.
Both use the functions here, so the tab shows what was tested.
"""
from __future__ import annotations

from datetime import timedelta

from .engine import MKT_SLIP

WINDOW = 60            # closed M1 candles that make the range
SLACK = 5              # minutes that may be missing from them
EDGE = 0.20            # the outer part of the range, at the top and the bottom
VISITS = 3             # bottom-top-bottom or top-bottom-top, at least
STOP_BEYOND = 0.20     # stop this far outside the range, in range heights
MAX_COST_SHARE = 0.20  # the round trip may cost this much of the target
HOLD = 15              # minutes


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
