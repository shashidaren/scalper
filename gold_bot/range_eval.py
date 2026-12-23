"""Does fading the edges of a one-hour range on M1 beat random entries?

    python3 -m gold_bot.range_eval --csv m1_2017.csv m1_2018.csv ...

Research only. Rules, pass bar and results: docs/research-notes.md (2026-12-23,
"Short range scalps"). Files are M1 bid bars with their spread, one per year to
keep memory small. `rule_eval` fills the trades and draws the random entries.
Second control, `flip`: the opposite trade at the same moment, same distances.
"""
from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime
from multiprocessing import Pool

from . import engine, rule_eval, scalp_range as R
from .rule_eval import PASS_T, Market, Signal, peek

WINDOWS = (60, 30)
STEPS = ("price", "confirm")
CONFIRM_ZONE = 0.35        # a confirming candle may close this far into the range
CONFIRM_CLOSE = 0.40       # and closes in this outer part of its own height


def boxes(bars: list[dict], window: int) -> list[tuple[float, float] | None]:
    """Low and high of the `window` candles before each bar."""
    out: list = [None] * len(bars)
    highs, lows = deque(), deque()
    for i, b in enumerate(bars):
        while highs and highs[0] < i - window:
            highs.popleft()
        while lows and lows[0] < i - window:
            lows.popleft()
        if i >= window:
            out[i] = bars[lows[0]]["low"], bars[highs[0]]["high"]
        while highs and bars[highs[-1]]["high"] <= b["high"]:
            highs.pop()
        while lows and bars[lows[-1]]["low"] >= b["low"]:
            lows.pop()
        highs.append(i)
        lows.append(i)
    return out


def confirms(b: dict, long: bool) -> bool:
    """The candle turned back from the edge."""
    size = b["high"] - b["low"]
    if long:
        return b["close"] > b["open"] and b["high"] - b["close"] <= CONFIRM_CLOSE * size
    return b["close"] < b["open"] and b["close"] - b["low"] <= CONFIRM_CLOSE * size


def find(m: Market, window: int) -> dict[str, list[Signal]]:
    out: dict[str, list[Signal]] = {s: [] for s in STEPS}
    for i, box in enumerate(boxes(m.bars, window)):
        b, a = m.bars[i], m.atr[i]
        if not box or not a:
            continue
        lo, hi = box
        h = hi - lo
        if h <= 0 or not lo <= b["close"] <= hi or not R.wide_enough(h, b["spread"]):
            continue
        at = (b["close"] - lo) / h
        long = at < 0.5
        depth = at if long else 1 - at
        if depth > CONFIRM_ZONE:
            continue
        stop, target = R.levels(lo, hi, long)
        reached = b["low"] <= lo + R.EDGE * h if long else b["high"] >= hi - R.EDGE * h
        if not reached or (b["low"] <= stop if long else b["high"] >= stop):
            continue
        before = m.bars[i - window:i]
        if not R.unbroken(before + [b]) or R.visits(before, lo, hi) < R.VISITS:
            continue
        signal = Signal(i, long, stop, target, R.HOLD, a)
        if depth <= R.EDGE:
            out["price"].append(signal)
        if confirms(b, long):
            out["confirm"].append(signal)
    return out


def flipped(m: Market, s: Signal) -> float | None:
    c = m.bars[s.i]["close"]
    done = m.resolve(Signal(s.i, not s.long, 2 * c - s.stop, 2 * c - s.target,
                            s.hold, s.atr))
    return done[0] if done else None


def one_file(job: tuple[str, float | None]) -> dict[str, list[tuple]]:
    """{test: [(time, R, random R, flip R)]} for one file. `peek` is the
    positive control."""
    path, scale = job
    bars = engine.load_bars(path)
    if scale is not None:                  # diagnosis only: no trading costs
        rule_eval.MKT_SLIP = rule_eval.STOP_SLIP = 0.0
    m = Market(bars)
    signals = {f"{w} {s}": found for w in WINDOWS for s, found in find(m, w).items()}
    if scale is not None:
        for b in m.bars:
            b["spread"] *= scale
    else:
        signals["peek"] = peek(m)
    out = {}
    for name, found in signals.items():
        trades = m.take(found)
        out[name] = [(m.bars[s.i]["time"], r, c, flipped(m, s))
                     for (s, r), c in zip(trades, m.controls(trades))]
    return out


def report(rows: list[tuple], split: datetime) -> dict:
    """`rule_eval.score` against random, and the gap to the flipped trade."""
    class Rows:                            # score() only asks for the times
        bars = [{"time": r[0]} for r in rows]
    trades = [(Signal(n, True, 0, 0, 0, 0), r[1]) for n, r in enumerate(rows)]
    s = rule_eval.score(Rows, trades, [r[2] for r in rows], split)
    flip = rule_eval.score(Rows, trades,
                           [r[1] if r[3] is None else r[3] for r in rows], split)
    s["flip"], s["flip_t"] = flip["control"], flip["t"]
    s["passes"] = s["passes"] and flip["t"] > PASS_T
    return s


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--csv", nargs="+", required=True, help="M1 bid bars, one file a year")
    ap.add_argument("--split", default="2022-01-01", help="start of the second half")
    ap.add_argument("--no-costs", action="store_true", help="diagnosis, not the test")
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args(argv)
    jobs = [(p, 0.0 if args.no_costs else None) for p in args.csv]
    total: dict[str, list] = {}
    with Pool(args.workers, maxtasksperchild=1) as pool:
        for part in pool.imap(one_file, jobs, chunksize=1):
            for name, rows in part.items():
                total.setdefault(name, []).extend(rows)
    split = datetime.fromisoformat(args.split)
    for name, rows in total.items():
        s = report(rows, split)
        halves = "  ".join(f"{h['r']:+.3f}/{h['control']:+.3f} ({h['n']})"
                           for h in s["halves"])
        verdict = (("seen" if s["t"] > PASS_T else "NOT SEEN: test is broken")
                   if name == "peek" else "diagnosis" if args.no_costs
                   else "PASS" if s["passes"] else "fail")
        print(f"{name:11} {s['n']:6} trades  win {s['win']:4.1f}%  R {s['r']:+.3f}  "
              f"random {s['control']:+.3f} t {s['t']:+5.1f}  flip {s['flip']:+.3f} "
              f"t {s['flip_t']:+5.1f}  halves {halves}  {verdict}", flush=True)


if __name__ == "__main__":
    main()
