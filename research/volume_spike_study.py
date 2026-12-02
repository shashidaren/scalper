"""Exploratory event study: do intraday volume spikes at swing levels help Gold?

This is a *descriptive, in-sample* check of the volume-spike / stop-run notes
(drill to M5/M1, ~80% of spikes at a prior swing high/low, algo stop-runs at
channel breaks). It is deliberately NOT a research protocol, a parameter
search, a signal, or evidence of edge:

* It reads the existing ``data/GOLD_M5.csv`` only. That file is already spent
  for BREAKOUT-B (docs/research_plan_breakout_2026-10-24.md); nothing here is
  out-of-sample, prospectively reserved, or eligible to adopt a rule.
* Definitions are fixed in this file to mirror the claims, not tuned. The
  tolerance sweep exists only to show that the "80%" figure is
  definition-dependent; it is not a parameter selection.
* No look-ahead: the spike baseline uses the prior 50 bars only, the swing
  channel uses the prior 20 bars only, ATR uses bars up to the spike bar, and
  forward returns start at the spike bar's close.
* Gold here is broker spot/CFD **tick volume** (quote/activity proxy), not
  COMEX GC contract volume. Results do not transfer to another feed without
  re-testing on that feed.
* Forward returns are close-to-close in ATR(14) units, before spread. They are
  not a strategy replay and ignore the repo's execution/risk gates.

Usage (from repo root; stdlib only, writes nothing):

    python3 research/volume_spike_study.py
    python3 research/volume_spike_study.py --csv path/to/GOLD_M5.csv
"""
from __future__ import annotations

import argparse
import csv
import math
import statistics as st
from datetime import datetime
from pathlib import Path

SPIKE_LOOKBACK = 50       # prior bars for the rolling volume baseline
SPIKE_Z = 2.0             # volume > mean + 2 * population stdev
SWING_BARS = 20           # prior channel high/low (current bar excluded)
ATR_PERIOD = 14
FORWARD_BARS = (3, 6, 12)  # 15m / 30m / 60m on M5
TOLERANCES_ATR = (0.10, 0.25, 0.50, 1.00)
PRIMARY_TOLERANCE_ATR = 0.25


def load(path: Path) -> list[dict]:
    rows = list(csv.DictReader(path.open()))
    for row in rows:
        row["dt"] = datetime.fromisoformat(row["time"])
        for key in ("open", "high", "low", "close", "tick_volume"):
            row[key] = float(row[key])
    rows.sort(key=lambda r: r["dt"])
    return rows


def atr_series(rows: list[dict]) -> list[float | None]:
    trs = [0.0] * len(rows)
    for i in range(1, len(rows)):
        high, low = rows[i]["high"], rows[i]["low"]
        prev_close = rows[i - 1]["close"]
        trs[i] = max(high - low, abs(high - prev_close), abs(low - prev_close))
    out: list[float | None] = [None] * len(rows)
    for i in range(ATR_PERIOD - 1, len(rows)):
        out[i] = sum(trs[i - ATR_PERIOD + 1:i + 1]) / ATR_PERIOD
    return out


def classify(rows: list[dict], atr: list[float | None]) -> list[dict]:
    """One record per eligible bar; every feature uses prior bars only."""
    start = max(SPIKE_LOOKBACK, SWING_BARS, ATR_PERIOD) + 1
    records = []
    for i in range(start, len(rows)):
        a = atr[i]
        if not a or a <= 0:
            continue
        prior = rows[i - SWING_BARS:i]
        channel_high = max(r["high"] for r in prior)
        channel_low = min(r["low"] for r in prior)
        window = [r["tick_volume"] for r in rows[i - SPIKE_LOOKBACK:i]]
        mean = st.mean(window)
        sd = st.pstdev(window)
        z = (rows[i]["tick_volume"] - mean) / sd if sd > 0 else 0.0
        bar = rows[i]
        records.append({
            "i": i,
            "atr": a,
            "spike": z >= SPIKE_Z,
            "at_high": bar["high"] >= channel_high - PRIMARY_TOLERANCE_ATR * a,
            "at_low": bar["low"] <= channel_low + PRIMARY_TOLERANCE_ATR * a,
            "upthrust": bar["high"] > channel_high > bar["close"],
            "spring": bar["low"] < channel_low < bar["close"],
            "breakout": bar["close"] > channel_high,
            "breakdown": bar["close"] < channel_low,
        })
    return records


def forward_atr(rows: list[dict], atr: list[float | None], i: int, horizon: int):
    if i + horizon >= len(rows) or not atr[i]:
        return None
    return (rows[i + horizon]["close"] - rows[i]["close"]) / atr[i]


def describe(values) -> str:
    vals = [v for v in values if v is not None]
    if len(vals) < 5:
        return f"n={len(vals)} (too few)"
    mean = st.mean(vals)
    sd = st.pstdev(vals)
    t_stat = mean / (sd / math.sqrt(len(vals))) if sd > 0 else 0.0
    up = sum(1 for v in vals if v > 0) / len(vals) * 100
    return (f"n={len(vals):5d} mean={mean:+.3f} median={st.median(vals):+.3f} "
            f"t={t_stat:+.1f} up={up:.0f}%")


def location_enrichment(rows: list[dict], atr: list[float | None]) -> None:
    """The '~80% at a swing level' claim vs the unconditional base rate."""
    start = max(SPIKE_LOOKBACK, SWING_BARS, ATR_PERIOD) + 1
    print("Location of volume spikes (prior 20-bar channel, current bar excluded)")
    for tol in TOLERANCES_ATR:
        base = spike = spike_at = 0
        for i in range(start, len(rows)):
            a = atr[i]
            if not a or a <= 0:
                continue
            prior = rows[i - SWING_BARS:i]
            high = max(r["high"] for r in prior)
            low = min(r["low"] for r in prior)
            bar = rows[i]
            at_level = (bar["high"] >= high - tol * a
                        or bar["low"] <= low + tol * a)
            window = [r["tick_volume"] for r in rows[i - SPIKE_LOOKBACK:i]]
            mean = st.mean(window)
            sd = st.pstdev(window)
            z = (bar["tick_volume"] - mean) / sd if sd > 0 else 0.0
            base += int(at_level)
            if z >= SPIKE_Z:
                spike += 1
                spike_at += int(at_level)
        eligible = len(rows) - start
        print(f"  tolerance {tol:>4.2f} ATR: any bar at level={base / eligible * 100:4.1f}%  "
              f"spike at level={spike_at / spike * 100:4.1f}%  (spikes={spike})")
    print("  -> the '80%' figure moves with tolerance; compare it with the base rate,")
    print("     not with zero. Enrichment is real here, but it is not a signal by itself.")


def forward_block(rows, atr, records, title: str, predicate) -> None:
    subset = [r for r in records if predicate(r)]
    print(f"\n{title}: {len(subset)} bars")
    for horizon in FORWARD_BARS:
        values = [forward_atr(rows, atr, r["i"], horizon) for r in subset]
        print(f"  forward {horizon:>2d} bars: {describe(values)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path,
                        default=Path(__file__).resolve().parents[1] / "data" / "GOLD_M5.csv")
    args = parser.parse_args()
    rows = load(args.csv)
    atr = atr_series(rows)
    records = classify(rows, atr)
    spikes = sum(1 for r in records if r["spike"])
    print(f"Source: {args.csv}  bars={len(rows)}  "
          f"{rows[0]['dt']} -> {rows[-1]['dt']}  (tick volume, not COMEX contracts)")
    print(f"Spike rule: volume > mean(prior {SPIKE_LOOKBACK}) + {SPIKE_Z:g} * stdev(prior "
          f"{SPIKE_LOOKBACK}); {spikes}/{len(records)} eligible bars "
          f"({spikes / len(records) * 100:.1f}%)\n")

    location_enrichment(rows, atr)

    print("\nMatched location comparison (forward close-to-close return in ATR units)")
    forward_block(rows, atr, records, "AT prior 20-bar HIGH + spike",
                  lambda r: r["at_high"] and not r["at_low"] and r["spike"])
    forward_block(rows, atr, records, "AT prior 20-bar HIGH, no spike",
                  lambda r: r["at_high"] and not r["at_low"] and not r["spike"])
    forward_block(rows, atr, records, "AT prior 20-bar LOW + spike",
                  lambda r: r["at_low"] and not r["at_high"] and r["spike"])
    forward_block(rows, atr, records, "AT prior 20-bar LOW, no spike",
                  lambda r: r["at_low"] and not r["at_high"] and not r["spike"])

    print("\nStop-run / channel-break patterns (with vs without the volume spike)")
    for name, key in (("upthrust: high pierces prior high, close back below", "upthrust"),
                      ("spring: low pierces prior low, close back above", "spring"),
                      ("breakout: close above prior channel high", "breakout"),
                      ("breakdown: close below prior channel low", "breakdown")):
        forward_block(rows, atr, records, f"{name} + spike",
                      lambda r, k=key: r[k] and r["spike"])
        forward_block(rows, atr, records, f"{name}, no spike",
                      lambda r, k=key: r[k] and not r["spike"])

    print("\nHalf-split sign check (mean forward 6-bar return, ATR units)")
    middle = (records[0]["i"] + records[-1]["i"]) // 2
    for label, predicate in (
            ("spike at HIGH", lambda r: r["at_high"] and not r["at_low"] and r["spike"]),
            ("spike at LOW", lambda r: r["at_low"] and not r["at_high"] and r["spike"]),
            ("upthrust + spike", lambda r: r["upthrust"] and r["spike"]),
            ("breakdown + spike", lambda r: r["breakdown"] and r["spike"])):
        for half, (lo, hi) in enumerate(((records[0]["i"], middle),
                                         (middle, records[-1]["i"] + 1)), start=1):
            subset = [r for r in records if lo <= r["i"] < hi and predicate(r)]
            values = [forward_atr(rows, atr, r["i"], 6) for r in subset]
            print(f"  {label:18s} half {half}: {describe(values)}")

    print("\nRead this as: descriptive context only. Small t-statistics, one broker feed,")
    print("one ~3-month window, no spread/execution model, many comparisons. Any use in")
    print("the A+ card needs a pre-registered protocol, prospective OOS data, and the")
    print("repo's existing adoption gates; the consensus page stays read-only.")


if __name__ == "__main__":
    main()