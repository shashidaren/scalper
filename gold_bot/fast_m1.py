"""Fast reactive M1 events: trade the change that just printed, not a forecast.

    python3 -m gold_bot.fast_m1 --csv m1_2017.csv m1_2018.csv ...

Research only. Rules, pass bar and results: docs/research-notes.md (2026-12-24,
"Fast reactive on M1"). No higher-timeframe bias is read; the event sets the side.

Two events on closed M1 bars, decided at the close of bar i, filled at i+1 open:
  E1 sweep and reclaim: bar i trades below the 30-bar low and closes back above it
     (a bullish candle closing in its top 40%). Mirror for shorts.
  E2 structure break: bar i closes more than 0.25 ATR beyond the 30-bar high with
     a bullish body of at least half its range. Mirror for shorts.
Each event passes a cost guard (risk at least 4 round trips of spread+slippage, and
0.3 to 2.0 ATR). Files are M1 bid bars as CSV: time,open,high,low,close,tick_volume
(time as "%Y-%m-%d %H:%M:%S", UTC). Spread is scaled with price as in the range test.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
from multiprocessing import Pool

from . import range_eval, rule_eval
from .rule_eval import Market, Signal, peek

LOOKBACK = 30              # M1 bars for the levels
BUFFER = 0.10              # dollars beyond the sweep wick
RR = 1.5                   # target as a multiple of the risk
HOLD = 15                  # M1 bars
CONFIRM_CLOSE = 0.40       # reclaim candle closes in its top/bottom 40%
BREAK_ATR = 0.25           # a structure break closes this far beyond the level
BODY_SHARE = 0.50          # ... with a body at least this share of the range
MIN_ATR, MAX_ATR = 0.3, 2.0
COST_MULT = 4              # risk must cover this many round trips of costs
SPREAD_AT_3675 = 0.51      # owner's broker median spread, scaled with price
SCALE_PRICE = 3675.0


def _risk_ok(risk: float, atr: float, spread: float) -> bool:
    if not MIN_ATR * atr <= risk <= MAX_ATR * atr:
        return False
    return risk >= COST_MULT * (spread + rule_eval.MKT_SLIP)


def find(m: Market) -> dict[str, list[Signal]]:
    out: dict[str, list[Signal]] = {"E1": [], "E2": []}
    for i, box in enumerate(range_eval.boxes(m.bars, LOOKBACK)):
        b, a = m.bars[i], m.atr[i]
        if not box or not a:
            continue
        lo, hi = box
        o, h, low, c = b["open"], b["high"], b["low"], b["close"]
        size = h - low
        if size <= 0:
            continue
        spread = b["spread"]

        # E1, longs: sweep below the low, reclaim above it.
        if low < lo and c > lo and c > o and h - c <= CONFIRM_CLOSE * size:
            stop = low - BUFFER
            risk = c - stop
            if _risk_ok(risk, a, spread):
                out["E1"].append(Signal(i, True, stop, c + RR * risk, HOLD, a))
        # E1, shorts: sweep above the high, reclaim below it.
        if h > hi and c < hi and c < o and c - low <= CONFIRM_CLOSE * size:
            stop = h + BUFFER
            risk = stop - c
            if _risk_ok(risk, a, spread):
                out["E1"].append(Signal(i, False, stop, c - RR * risk, HOLD, a))

        # E2, longs: close beyond the high, strong bullish body.
        if c > hi + BREAK_ATR * a and c > o and c - o >= BODY_SHARE * size:
            stop = hi - BREAK_ATR * a
            risk = c - stop
            if _risk_ok(risk, a, spread):
                out["E2"].append(Signal(i, True, stop, c + RR * risk, HOLD, a))
        # E2, shorts: close beyond the low, strong bearish body.
        if c < lo - BREAK_ATR * a and c < o and o - c >= BODY_SHARE * size:
            stop = lo + BREAK_ATR * a
            risk = stop - c
            if _risk_ok(risk, a, spread):
                out["E2"].append(Signal(i, False, stop, c - RR * risk, HOLD, a))
    return out


def read_csv(path: str) -> list[dict]:
    bars = []
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            close = float(r["close"])
            bars.append({"time": datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S"),
                         "open": float(r["open"]), "high": float(r["high"]),
                         "low": float(r["low"]), "close": close,
                         "volume": float(r["tick_volume"]),
                         "spread": SPREAD_AT_3675 * close / SCALE_PRICE})
    return bars


def one_file(job: tuple[str, float | None]) -> dict[str, list[tuple]]:
    """{event: [(time, R, random R, flip R)]} for one file. `peek` is the control."""
    path, scale = job
    bars = read_csv(path)
    if scale is not None:                  # diagnosis only: no trading costs
        rule_eval.MKT_SLIP = rule_eval.STOP_SLIP = 0.0
    m = Market(bars)
    signals = find(m)
    if scale is not None:
        for b in m.bars:
            b["spread"] *= scale
    else:
        signals["peek"] = peek(m)
    out = {}
    for name, found in signals.items():
        trades = m.take(found)
        out[name] = [(m.bars[s.i]["time"], r, c, range_eval.flipped(m, s))
                     for (s, r), c in zip(trades, m.controls(trades))]
    return out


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
    for name, rows in sorted(total.items()):
        rows.sort(key=lambda r: r[0])
        s = range_eval.report(rows, split)
        print(name, {k: (round(v, 4) if isinstance(v, float) else v) for k, v in s.items()})


if __name__ == "__main__":
    main()
