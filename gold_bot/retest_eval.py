"""Does break -> retest -> confirm, with higher timeframes, beat random entries?

    python3 -m gold_bot.retest_eval --csv m5.csv        (about 10 minutes)

Research only: nothing here is shown, sent or traded. The rules, the pass bar
and the results are in docs/research-notes.md (2026-12-23). `m5.csv` is as for
`rule_eval`, which also fills the trades and draws the random entries.

Second control: fake zones, at random times in the same month and hour, with the
real zones' side, distance and height, put through the same steps.
"""
from __future__ import annotations

import argparse
import math
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from multiprocessing import Pool
from zoneinfo import ZoneInfo

from . import engine, structure
from .rule_eval import PASS_T, Market, Signal, _atr, _share, score
from . import rule_eval

STEPS = ("1 touch", "2 confirm", "3 trend", "4 killzone", "5 liquidity")
CHARTS = {5: (72, 48), 15: (216, 144)}   # minutes: (M5 bars to tap, to hold)
CONFIRM_BARS = 12
STRENGTH = structure.DEFAULT_STRENGTH
STOP_BUFFER = 0.15                       # these are multiples of the ATR
MIN_RISK, MAX_RISK = 0.5, 3.5
MIN_HEIGHT = 0.5
TARGET_R = 2.0
FAKE_DRAWS = 3
NEW_YORK, UTC = ZoneInfo("America/New_York"), ZoneInfo("UTC")
M5 = timedelta(minutes=5)


@dataclass(frozen=True)
class Zone:
    formed: int            # M5 bar at whose close the zone is known
    long: bool
    lo: float
    hi: float
    atr: float             # of the zone's chart, when it formed


def buckets(bars: list[dict], minutes: int) -> list[dict]:
    """Higher-timeframe candles. `known` is the M5 bar whose close reveals one:
    its last bar, or the next bar if the end of the candle is missing."""
    out: list[dict] = []
    for i, b in enumerate(bars):
        t = b["time"]
        minute = (t.hour * 60 + t.minute) // minutes * minutes
        start = t.replace(hour=minute // 60, minute=minute % 60)
        if not out or out[-1]["time"] != start:
            out.append({"time": start, "open": b["open"], "high": b["high"],
                        "low": b["low"], "close": b["close"], "known": i + 1})
        else:
            c = out[-1]
            c["high"], c["low"] = max(c["high"], b["high"]), min(c["low"], b["low"])
            c["close"], c["known"] = b["close"], i + 1
        if t + M5 >= start + timedelta(minutes=minutes):
            out[-1]["known"] = i
    return out


def spread_over(candles: list[dict], values: list, n: int) -> list:
    """`values`, one per candle, as known at the close of each M5 bar."""
    out, current, k = [None] * n, None, 0
    for i in range(n):
        while k < len(candles) and candles[k]["known"] <= i:
            current, k = values[k], k + 1
        out[i] = current
    return out


def trends(candles: list[dict]) -> list[int]:
    """1 bullish, -1 bearish, 0 neither: `consensus._timeframe_trend`'s read."""
    out, fast, slow = [], candles[0]["close"], candles[0]["close"]
    for n, c in enumerate(candles, 1):
        fast += (c["close"] - fast) * 2 / 21
        slow += (c["close"] - slow) * 2 / 51
        out.append(0 if n < 50 else 1 if c["close"] > fast > slow
                   else -1 if c["close"] < fast < slow else 0)
    return out


class Context:
    """What each M5 bar knows about the higher timeframes and the sessions."""

    def __init__(self, m: Market):
        bars, n = m.bars, len(m.bars)
        h1, h4 = (spread_over(c, trends(c), n)
                  for c in (buckets(bars, 60), buckets(bars, 240)))
        self.trend = [a if a and a == b else 0 for a, b in zip(h1, h4)]
        self.killzone = [False] * n
        self.highs: list[tuple] = [()] * n        # untraded session highs
        self.lows: list[tuple] = [()] * n
        building: dict = {}
        live: dict = {}
        for i, b in enumerate(bars):
            t = b["time"].replace(tzinfo=UTC).astimezone(NEW_YORK)
            self.killzone[i] = 2 <= t.hour < 5 or 8 <= t.hour < 12
            day = (t + timedelta(hours=6)).date()         # the day starts at 18:00
            now = {"day": day, "asia": day if t.hour >= 20 else None,
                   "london": day if 2 <= t.hour < 5 else None}
            for name, key in now.items():
                old = building.get(name)
                if old and old[0] != key:                 # that session is over
                    live[name] = [old[1], old[2]]
                    old = building[name] = None
                if key is not None:
                    building[name] = (
                        key, max(old[1], b["high"]) if old else b["high"],
                        min(old[2], b["low"]) if old else b["low"])
            for level in live.values():
                if level[0] is not None and b["high"] >= level[0]:
                    level[0] = None
                if level[1] is not None and b["low"] <= level[1]:
                    level[1] = None
            self.highs[i] = tuple(v[0] for v in live.values() if v[0] is not None)
            self.lows[i] = tuple(v[1] for v in live.values() if v[1] is not None)


def find_zones(m: Market, minutes: int) -> list[Zone]:
    """The broken swing and the gap of every displaced break on this chart."""
    candles = ([{**b, "known": i} for i, b in enumerate(m.bars)] if minutes == 5
               else buckets(m.bars, minutes))
    atr = _atr(candles)
    pivots, p = structure.swings(candles, STRENGTH), 0
    last: dict = {}
    zones = []
    for k, c in enumerate(candles):
        while p < len(pivots) and pivots[p]["confirmed_at"] <= k:
            last[pivots[p]["kind"]] = pivots[p]["index"]
            p += 1
        a = atr[k]
        if not a:
            continue
        for kind, long in (("high", True), ("low", False)):
            at = last.get(kind)
            if at is None:
                continue
            s = candles[at]
            if not (c["close"] > s["high"] if long else c["close"] < s["low"]):
                continue
            del last[kind]                                # the first close only
            if abs(c["close"] - c["open"]) < structure.DISPLACEMENT_ATR * a:
                continue
            if long:
                lo = min(max(s["open"], s["close"]), s["high"] - MIN_HEIGHT * a)
                zones.append(Zone(c["known"], True, lo, s["high"], a))
            else:
                hi = max(min(s["open"], s["close"]), s["low"] + MIN_HEIGHT * a)
                zones.append(Zone(c["known"], False, s["low"], hi, a))
            for j in (k, k + 1):
                gap = structure.gap_at(candles, j, atr[j]) if j < len(candles) else None
                if gap and (gap["side"] == "bullish") == long:
                    zones.append(Zone(candles[j]["known"], long, gap["lo"],
                                      gap["hi"], atr[j]))
                    break
    return [z for z in zones if z.formed < len(m.bars)]


def fake_zones(m: Market, zones: list[Zone], minutes: int, seed: int) -> list[Zone]:
    candles = buckets(m.bars, minutes)
    atr = m.atr if minutes == 5 else spread_over(candles, _atr(candles), len(m.bars))
    pools: dict = defaultdict(list)
    for i, b in enumerate(m.bars):
        if atr[i] and i not in m.reopen and m.fillable(i):
            t = b["time"]
            pools[(t.year, t.month, t.hour)].append(i)
    rng, out = random.Random(seed), []
    for z in zones:
        t, close = m.bars[z.formed]["time"], m.bars[z.formed]["close"]
        pool = pools.get((t.year, t.month, t.hour))
        if pool:
            i = rng.choice(pool)
            scale = atr[i] / z.atr
            at = m.bars[i]["close"]
            out.append(Zone(i, z.long, at + (z.lo - close) * scale,
                            at + (z.hi - close) * scale, atr[i]))
    return out


def signals(m: Market, ctx: Context, zones: list[Zone], minutes: int) -> dict:
    """The entries of every step, decided on closed M5 bars only."""
    bars, (wait, hold) = m.bars, CHARTS[minutes]
    out: dict = {step: [] for step in STEPS}

    def add(step: str, z: Zone, i: int, extreme: float, liquidity: bool = False):
        close, sign = bars[i]["close"], 1 if z.long else -1
        stop = extreme - sign * STOP_BUFFER * z.atr
        risk = sign * (close - stop)
        if not m.atr[i] or not MIN_RISK * z.atr <= risk <= MAX_RISK * z.atr:
            return
        target = close + sign * TARGET_R * risk
        if liquidity:
            far = [x for x in (ctx.highs[i] if z.long else ctx.lows[i])
                   if sign * (x - close) >= risk]
            if not far:
                return
            target = min(far) if z.long else max(far)
        out[step].append(Signal(i, z.long, stop, target, hold, m.atr[i]))

    for z in zones:
        tap, extreme, mid = None, z.lo if z.long else z.hi, (z.lo + z.hi) / 2
        for i in range(z.formed + 1, len(bars)):
            if i > (z.formed + wait if tap is None else tap + CONFIRM_BARS):
                break
            b = bars[i]
            high, low, close = b["high"], b["low"], b["close"]
            if close < z.lo if z.long else close > z.hi:
                break
            if tap is None:
                if low <= z.hi and high >= z.lo:
                    tap = i
                    add("1 touch", z, i, extreme)
                    extreme = min(extreme, low) if z.long else max(extreme, high)
                continue
            extreme = min(extreme, low) if z.long else max(extreme, high)
            size = high - low
            if z.long:
                good = low < mid < close and close > b["open"] \
                    and close >= low + 0.6 * size
            else:
                good = high > mid > close and close < b["open"] \
                    and close <= low + 0.4 * size
            if not good:
                continue
            add("2 confirm", z, i, extreme)
            if ctx.trend[i] == (1 if z.long else -1):
                add("3 trend", z, i, extreme)
                if ctx.killzone[i]:
                    add("4 killzone", z, i, extreme)
                    add("5 liquidity", z, i, extreme, liquidity=True)
            break
    return out


# ------------------------------------------------------------------ report

def _against(real: dict, fake: dict) -> float:
    """Standard errors between the real and the fake zones, each measured
    against its own random entries."""
    def gap(s):
        d = s["r"] - s["control"]
        return d, (d / s["t"]) ** 2 if s["t"] else 0.0
    (a, va), (b, vb) = gap(real), gap(fake)
    return (a - b) / math.sqrt(va + vb) if va + vb else 0.0


_CONTEXT: Context | None = None


def _start(m: Market, ctx: Context) -> None:
    global _CONTEXT
    _share(m)
    _CONTEXT = ctx


def _run(job: tuple) -> list[tuple]:
    minutes, split = job
    m, ctx = rule_eval._SHARED, _CONTEXT
    zones = find_zones(m, minutes)
    real = signals(m, ctx, zones, minutes)
    fakes = [signals(m, ctx, fake_zones(m, zones, minutes, seed), minutes)
             for seed in range(1, FAKE_DRAWS + 1)]
    rows = []
    for step in STEPS:
        trades = m.take(real[step])
        s = score(m, trades, m.controls(trades), split)
        fake = [t for f in fakes for t in m.take(f[step])]
        f = score(m, fake, m.controls(fake, per_trade=5), split)
        z = _against(s, f)
        rows.append((minutes, step, s, f, z, s["passes"] and z > PASS_T))
    return rows


def evaluate(m: Market, split: datetime, workers: int = 2) -> list[tuple]:
    jobs = [(minutes, split) for minutes in CHARTS]
    with Pool(workers, initializer=_start, initargs=(m, Context(m))) as pool:
        return [row for rows in pool.map(_run, jobs, chunksize=1) for row in rows]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--csv", required=True, help="M5 bid bars")
    ap.add_argument("--spread", type=float, help="dollars; default: the file's")
    ap.add_argument("--split", help="start of the second half (default: middle)")
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args(argv)
    m = Market(engine.load_bars(args.csv), args.spread)
    first, last = m.bars[0]["time"], m.bars[-1]["time"]
    split = (datetime.fromisoformat(args.split) if args.split
             else first + (last - first) / 2)
    print(f"{len(m.bars)} bars {first} to {last}; halves split {split:%Y-%m-%d}")
    print("zones  step         trades   win       R  random      t |  fake zones:"
          "      R  random  real-fake t | halves R")
    for minutes, step, s, f, z, ok in evaluate(m, split, args.workers):
        halves = " ".join(f"{h['r']:+.3f}/{h['control']:+.3f} ({h['n']})"
                          for h in s["halves"])
        print(f"M{minutes:<4}  {step:11} {s['n']:7} {s['win']:5.1f} {s['r']:+7.3f} "
              f"{s['control']:+7.3f} {s['t']:+6.1f} | {f['n']:10} {f['r']:+7.3f} "
              f"{f['control']:+7.3f} {z:+12.1f} | {halves}  "
              f"{'PASS' if ok else 'fail'}")


if __name__ == "__main__":
    main()
