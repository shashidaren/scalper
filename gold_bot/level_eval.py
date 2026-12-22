"""Do these price levels turn price more often than random ones do?

    python3 -m gold_bot.level_eval                        # data/GOLD_1H.csv
    python3 -m gold_bot.level_eval --csv my_export.csv    # e.g. a capture export

Run this before any level or zone is given a signal (docs/research-notes.md).
Each kind of zone is compared with two random controls:

  shifted      the same zone moved 1.5-4 ATR up or down at the same moment
  other times  the same width and distance from price, at a random bar

A zone "held" when price moved K x ATR away from it before breaking through.
The positive control draws zones on a low that has not happened yet: it must
score far above random, or the test itself is broken.

Candles from MT5 are bid prices. The trade sample only subtracts one spread
per trade, which is fine for comparing with random but too kind as a real
result (a short exits on the ask).
"""
from __future__ import annotations

import argparse
import collections
import random
import statistics
from datetime import timedelta
from pathlib import Path

from . import engine, levels, structure, zone_calls

KINDS = ("order block", "gap (FVG)", "prev day high/low", "swing high/low")
SHIFTS = (-4, -3, -2, -1.5, 1.5, 2, 3, 4)  # ATRs
WARMUP = 100       # bars before the first zone
LIFE = 72          # bars a zone is watched
HOLD_BARS = 24     # bars after the first touch to move away
BREAK_ATR = 0.15   # this far beyond the far edge = broken


def run(path: str | Path, *, seed: int = 3, spread: float = 0.5,
        limit: int | None = None) -> dict:
    """Score the zones in `path` against random ones. `limit` = first N bars."""
    bars = engine.load_bars(path)[:limit]
    step = statistics.median(b["time"] - a["time"] for a, b in zip(bars, bars[1:]))
    # Drop rows with no trading, and on hourly data the part-formed last bar.
    bars = [b for b in bars if b["volume"] > 0
            and (step < timedelta(hours=1) or b["time"].minute == 0)]
    n = len(bars)
    if n < 4 * WARMUP:
        raise ValueError(f"need at least {4 * WARMUP} bars, got {n}")
    atr = [zone_calls._atr_at(bars, i) if i >= 20 else None for i in range(n)]
    rng = random.Random(seed)
    zones = _find_zones(bars, atr, step)

    def reach(z):
        for k in range(z["first"] + 1, min(z["first"] + z["life"] + 1, n)):
            p = bars[k - 1]["close"]
            if (p > z["hi"] and bars[k]["low"] <= z["hi"]) if z["side"] == "long" \
                    else (p < z["lo"] and bars[k]["high"] >= z["lo"]):
                return k
        return None

    def held(z, k_atr):
        k = reach(z)
        if k is None:
            return None
        a = atr[k]
        long = z["side"] == "long"
        for j in range(k, min(k + HOLD_BARS, n)):
            b = bars[j]
            if long:
                if b["low"] <= z["lo"] - BREAK_ATR * a:
                    return "broke"
                if (b["high"] if j > k else b["close"]) >= z["hi"] + k_atr * a:
                    return "held"
            else:
                if b["high"] >= z["hi"] + BREAK_ATR * a:
                    return "broke"
                if (b["low"] if j > k else b["close"]) <= z["lo"] - k_atr * a:
                    return "held"
        return "neither"

    def trade(z, rr):
        """Rejection candle after the touch, stop beyond the zone: result in R."""
        k = reach(z)
        if k is None:
            return None
        long = z["side"] == "long"
        mid = (z["lo"] + z["hi"]) / 2
        for j in range(k, min(k + 13, n - 1)):
            b = bars[j]
            if (b["close"] < z["lo"]) if long else (b["close"] > z["hi"]):
                return None
            rng_ = b["high"] - b["low"]
            if j == k or rng_ <= 0 or b["low"] > z["hi"] or b["high"] < z["lo"]:
                continue
            pos = (b["close"] - b["low"]) / rng_
            ok = (b["low"] < mid < b["close"] and b["close"] > b["open"] and pos >= 0.6) if long \
                else (b["high"] > mid > b["close"] and b["close"] < b["open"] and pos <= 0.4)
            if not ok:
                continue
            entry, a = b["close"], atr[j]
            stop = z["lo"] - BREAK_ATR * a if long else z["hi"] + BREAK_ATR * a
            risk = abs(entry - stop)
            if not 0.5 * a <= risk <= 3.5 * a:
                return None
            tp = entry + rr * risk if long else entry - rr * risk
            cost = spread / risk
            for x in bars[j + 1:]:
                if (x["low"] <= stop) if long else (x["high"] >= stop):
                    return -1.0 - cost  # stop wins when both are in one bar
                if (x["high"] >= tp) if long else (x["low"] <= tp):
                    return rr - cost
            return None
        return None

    def shifted(z, s):
        a = atr[z["first"]] * s
        return {**z, "lo": z["lo"] + a, "hi": z["hi"] + a}

    def other_time(z):
        off = z["lo"] - bars[z["first"]]["close"]
        i = rng.randrange(WARMUP, n - WARMUP)
        close, scale = bars[i]["close"], atr[i] / atr[z["first"]]
        lo = close + off * scale
        return {**z, "first": i, "lo": lo, "hi": lo + (z["hi"] - z["lo"]) * scale}

    controls = (zones,
                [shifted(z, s) for z in zones for s in SHIFTS],
                [other_time(z) for z in zones for _ in range(8)])

    def share(rows):
        rows = [r for r in rows if r]
        return (100 * sum(r == "held" for r in rows) / len(rows) if rows else 0.0,
                len(rows))

    held_rows = []
    for k_atr in (1, 2):
        for kind in KINDS + ("all",):
            for period, first, last in (("all", 0, n), ("first half", 0, n // 2),
                                        ("second half", n // 2, n)):
                (a, visits), (b, _), (c, _) = (
                    share([held(z, k_atr) for z in group
                           if kind in ("all", z["kind"]) and first <= z["first"] < last])
                    for group in controls)
                noise = 2 * (b * (100 - b) / visits) ** 0.5 if visits else 100.0
                held_rows.append({"atr": k_atr, "kind": kind, "period": period,
                                  "visits": visits, "zones": a, "shifted": b,
                                  "other": c, "noise": noise})

    trade_rows = []
    for rr in (1, 2):
        for kind in KINDS + ("all",):
            results = [[r for z in group if kind in ("all", z["kind"])
                        and (r := trade(z, rr)) is not None] for group in controls]
            means = [statistics.mean(v) if v else None for v in results]
            trade_rows.append({"rr": rr, "kind": kind, "trades": len(results[0]),
                               "zones": means[0], "shifted": means[1],
                               "other": means[2]})

    def cheat(frac):
        out = []
        for i in range(WARMUP, n - 80, 12):
            j = min(range(i + 2, i + 48), key=lambda k: bars[k]["low"])
            low = bars[j]["low"]
            level = low if rng.random() < frac else \
                low - rng.choice((-1, 1)) * rng.uniform(1.5, 4) * atr[i]
            out.append({"side": "long", "lo": level - 0.25 * atr[i],
                        "hi": level + 0.25 * atr[i], "first": i, "life": LIFE})
        return out

    control = {frac: share([held(z, 1) for z in cheat(frac)])[0]
               for frac in (0.0, 0.2, 1.0)}
    return {"bars": n, "first": bars[0]["time"], "last": bars[-1]["time"],
            "atr": statistics.median(a for a in atr if a), "held": held_rows,
            "trades": trade_rows, "positive_control": control}


def _find_zones(bars: list[dict], atr: list, step: timedelta) -> list[dict]:
    """Every zone, known only from bars closed before it can be touched."""
    n, zones = len(bars), {}

    def add(kind, side, lo, hi, first, life=LIFE):
        zones.setdefault((kind, side, round(lo, 2), round(hi, 2)),
                         {"kind": kind, "side": side, "lo": lo, "hi": hi,
                          "first": first, "life": life})

    # Order blocks and fair-value gaps, as the app finds them.
    for i in range(WARMUP, n):
        window = bars[max(0, i - 299):i + 1]
        offset = i - len(window) + 1
        for ob in structure.read(window, len(window) - 1).get("order_blocks") or []:
            if ob["formed_index"] + offset >= i - 3 and ob.get("status") != "invalidated":
                add("order block", "long" if ob["side"] == "bullish" else "short",
                    ob["low"], ob["high"], i)
        contiguous = bars[i]["time"] - bars[i - 2]["time"] <= 4 * step
        gap = structure.gap_at(bars, i, atr[i]) if contiguous else None
        if gap:
            add("gap (FVG)", "long" if gap["side"] == "bullish" else "short",
                gap["lo"], gap["hi"], i)
    # The previous day's high and low, watched for one day.
    days = collections.OrderedDict()
    for i, b in enumerate(bars):
        days.setdefault(levels.session_of(b["time"])[1], []).append(i)
    day_life = max(1, round(timedelta(hours=23) / step))
    keys = list(days)
    for prev, cur in zip(keys, keys[1:]):
        i = days[cur][0]
        if i < WARMUP:
            continue
        hi = max(bars[j]["high"] for j in days[prev])
        lo = min(bars[j]["low"] for j in days[prev])
        w = 0.25 * atr[i]
        add("prev day high/low", "short", hi - w, hi + w, i, life=day_life)
        add("prev day high/low", "long", lo - w, lo + w, i, life=day_life)
    # Swing highs and lows (3 bars either side), known once the third closes.
    for p in range(WARMUP, n - 3):
        segment = bars[p - 3:p + 4]
        w = 0.25 * atr[p + 3]
        high, low = bars[p]["high"], bars[p]["low"]
        if high == max(b["high"] for b in segment):
            add("swing high/low", "short", high - w, high + w, p + 3)
        if low == min(b["low"] for b in segment):
            add("swing high/low", "long", low - w, low + w, p + 3)
    return list(zones.values())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--csv", default=str(engine.ROOT / "data" / "GOLD_1H.csv"))
    parser.add_argument("--seed", type=int, default=3)
    parser.add_argument("--spread", type=float, default=0.5, help="$ per trade")
    args = parser.parse_args(argv)
    r = run(args.csv, seed=args.seed, spread=args.spread)
    print(f"{r['bars']} bars {r['first']:%Y-%m-%d} to {r['last']:%Y-%m-%d}, "
          f"median ATR ${r['atr']:.2f}")
    for k_atr in (1, 2):
        print(f"\nheld = moved {k_atr} x ATR away before breaking through")
        for row in (x for x in r["held"] if x["atr"] == k_atr):
            print(f"  {row['kind']:18} {row['period']:11} visits {row['visits']:5}  "
                  f"zones {row['zones']:3.0f}%   random: shifted {row['shifted']:3.0f}%, "
                  f"other times {row['other']:3.0f}%   (noise +-{row['noise']:.0f})")
    print("\nrejection candle, stop beyond the zone")
    def r_text(value):
        return "  -  " if value is None else f"{value:+.2f}"

    for row in r["trades"]:
        print(f"  target {row['rr']}R {row['kind']:18} {row['trades']:5} trades  "
              f"zones {r_text(row['zones'])} R   random: shifted {r_text(row['shifted'])} R, "
              f"other times {r_text(row['other'])} R")
    print("\npositive control (share of zones put on a future low -> held)")
    for frac, value in r["positive_control"].items():
        print(f"  {frac:4.0%} -> {value:.0f}%")
    print("\nverdict")
    for row in (x for x in r["held"] if x["period"] == "all"):
        if row["visits"] < 100:
            verdict = "too few visits to tell"
        elif row["zones"] - max(row["shifted"], row["other"]) > row["noise"]:
            verdict = "BETTER than random - confirm on new data"
        else:
            verdict = "no better than random"
        print(f"  {row['kind']:18} {row['atr']} x ATR: {verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
