#!/usr/bin/env python3
"""Deterministic tests for `research/gold_consensus_accuracy.py`.

The accuracy replay is a *measurement* tool, so the thing worth pinning is not
its numbers (those move with the CSV) but its arithmetic and its look-ahead
safety:

  * `_walk_trade` books the TP1 scale-out correctly (half at +1.5R, half at
    breakeven or better) and never double-counts the first leg;
  * stop wins inside a bar (worst case), and an entry the tape never reaches is
    `unfilled`, not a win;
  * `_first_touch` agrees with `_walk_trade` on a 1.5R target in the simple case;
  * `resample_5m_to` refuses to publish a bucket with a hole in it;
  * `_closed_prefix` never returns a bar whose window had not closed yet.

No network, no MT5, no clock dependence. Run:
    python3 tests/test_gold_consensus_accuracy.py
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))

import gold_consensus_accuracy as acc  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))


def bar(minutes, o, h, l, c):
    stamp = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=minutes)
    return {"time": stamp.strftime("%Y-%m-%d %H:%M:%S"), "open": o, "high": h,
            "low": l, "close": c, "volume": 1.0}


def plan(side="BUY", entry=2400.0, sl=2390.0):
    risk = abs(entry - sl)
    sign = 1 if side == "BUY" else -1
    return {"side": side, "entry": entry, "stop_loss": sl,
            "tp1": entry + sign * 1.5 * risk,
            "tp2": entry + sign * 2.5 * risk,
            "tp3": entry + sign * 3.5 * risk}


def main():
    print("trade walk — TP1 scale-out accounting")
    # Entry 2400, SL 2390 (1R = 10 pts). Bar 0 is the signal bar.
    # Bar 1 fills at 2400 and also prints the 1.5R target (2415) -> tp1 leg.
    # Bar 2 prints the 2.5R target (2425) -> the runner pays (2.5-1.5)=1R more.
    tape = [bar(0, 2400, 2401, 2399, 2400),
            bar(5, 2400, 2416, 2399, 2412),
            bar(10, 2413, 2426, 2412, 2424)]
    out = acc._walk_trade(plan(), tape, 0, 60)
    check("TP1 then TP2 books 0.75R + 0.5 x (1.5 + 1.0)R = 2.0R",
          out["result"] == "tp2" and abs(out["r"] - 2.0) < 1e-9, str(out))

    # Same but the runner falls back to the entry: half banked 1.5R, half 0.
    tape2 = [bar(0, 2400, 2401, 2399, 2400),
             bar(5, 2400, 2416, 2399, 2412),
             bar(10, 2413, 2414, 2400, 2401)]
    out = acc._walk_trade(plan(), tape2, 0, 60)
    check("TP1 then breakeven books exactly 0.75R (no double-count)",
          out["result"] == "tp1" and abs(out["r"] - 0.75) < 1e-9, str(out))

    tape3 = [bar(0, 2400, 2401, 2399, 2400),
             bar(5, 2400, 2402, 2385, 2386)]
    out = acc._walk_trade(plan(), tape3, 0, 60)
    check("stop-out books -1R", out["result"] == "sl" and out["r"] == -1.0, str(out))

    tape4 = [bar(0, 2400, 2401, 2399, 2400), bar(5, 2430, 2431, 2429, 2430)]
    out = acc._walk_trade(plan(), tape4, 0, 60)
    check("an entry the tape never revisits is unfilled, never a win",
          out["result"] == "unfilled" and out["r"] == 0.0, str(out))

    tape5 = [bar(0, 2400, 2401, 2399, 2400),
             bar(5, 2400, 2416, 2385, 2386)]
    out = acc._walk_trade(plan(), tape5, 0, 60)
    check("stop and target in the same bar -> stop wins (worst case)",
          out["result"] == "sl" and out["r"] == -1.0, str(out))

    tape6 = [bar(0, 2400, 2401, 2399, 2400),
             bar(5, 2400, 2401, 2399, 2400),
             bar(10, 2400, 2401, 2399, 2400)]
    out = acc._walk_trade(plan(), tape6, 0, 60)
    check("open trade inside the hold window expires at 0R",
          out["result"] == "expired" and out["r"] == 0.0, str(out))

    print("trade walk — SELL mirror")
    sell = plan("SELL", 2400.0, 2410.0)
    tape7 = [bar(0, 2400, 2401, 2399, 2400),
             bar(5, 2400, 2401, 2384, 2388),
             bar(10, 2387, 2388, 2374, 2376)]
    out = acc._walk_trade(sell, tape7, 0, 60)
    check("SELL TP1 then TP2 books 2.0R",
          out["result"] == "tp2" and abs(out["r"] - 2.0) < 1e-9, str(out))

    print("first touch vs the fixed-R ladder")
    tape8 = [bar(0, 2400, 2401, 2399, 2400),
             bar(5, 2400, 2416, 2399, 2412),
             bar(10, 2413, 2414, 2400, 2401)]
    check("1.5R first touch is a target exactly when _walk_trade books TP1",
          acc._first_touch(plan(), tape8, 0, 1.5, 60) == "target"
          and acc._walk_trade(plan(), tape8, 0, 60)["result"] == "tp1")
    check("a 2.5R target is not touched on the same tape",
          acc._first_touch(plan(), tape8, 0, 2.5, 60) in ("open", "stop"))

    print("resampling and look-ahead")
    five = [bar(i * 5, 2400, 2401, 2399, 2400) for i in range(12)]
    fifteen = acc.resample_5m_to(five, 900)
    check("12 aligned 5m bars make 4 15m bars", len(fifteen) == 4, str(len(fifteen)))
    check("a 15m bucket carries the aggregate high/low/close",
          fifteen[0]["high"] == 2401 and fifteen[0]["close"] == 2400)
    holed = five[:2] + five[3:]          # drop the third 5m bar of bucket 0
    check("a bucket with a hole is skipped, never published partial",
          len(acc.resample_5m_to(holed, 900)) == 3,
          str(len(acc.resample_5m_to(holed, 900))))

    # Same predicate the replay uses: the cut is the bucket's CLOSE time, so at
    # 00:31 only the 00:00 and 00:15 buckets (closing 00:15 and 00:30) qualify.
    closes = [acc._dt(b["time"]) + timedelta(seconds=900) for b in fifteen]
    cutoff = datetime(2026, 12, 1, 0, 31, tzinfo=timezone.utc)
    closed = acc._closed_prefix(closes, fifteen, cutoff)
    check("_closed_prefix never returns a bar whose window is still open",
          len(closed) == 2, str(len(closed)))
    opens = [acc._dt(b["time"]) for b in fifteen]
    check("cutting on the open instead would leak the forming bucket "
          "(the bug this pins)",
          len(acc._closed_prefix(opens, fifteen, cutoff)) == 3)

    print()
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    if failed:
        for name in failed:
            print(f"FAILED: {name}")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
