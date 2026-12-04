#!/usr/bin/env python3
"""Measure the read-only Gold Consensus read against the repo's own M5 history.

WHAT THIS IS
------------
`research/` is hypothesis-generating, never a gate. This tool replays
`gold_consensus`'s *existing, unmodified* family/vote/picture rules over a
candle file, then scores each read at several fixed horizons. It changes no
strategy parameter, writes no engine state, and reads only a CSV.

WHY IT EXISTS
-------------
`/gold/consensus` is descriptive and was never scored. Before anyone "improves
accuracy" we need the baseline: how often does a BULLISH 5m read get followed
by a higher close, does requiring 15m/1h alignment (ALIGNED) beat 5m alone, and
is the A+ card's gate stack selective or just rare. A change is only defensible
if it beats this baseline out of sample (pre-registered, cold window).

METHOD (pre-registered here, before looking at any output)
----------------------------------------------------------
* Data: `data/GOLD_M5.csv` (inspectable/spent history, 2026-07-15 → 2026-10-23).
  This is a **baseline measurement on done data**, not cold OOS and not edge
  evidence. Any tuned rule must be re-scored on a fresh, unseen pull.
* Walk forward: at each closed 5m bar `i` the families see only
  `bars[:i+1]` (no look-ahead). 15m and 1h are resampled from the same M5
  series, so a 15m/1h bucket is only visible once its window has closed.
* Horizons: 1, 3, 6, 12 closed 5m bars (5, 15, 30, 60 min).
* Outcome for a directional read: sign(close[i+h] - close[i]).
* Baseline: always-long at the same bars (the unconditional drift), so a
  "win rate" can be read against the drift instead of in a vacuum.
* Score buckets: 5m BULLISH/BEARISH alone, `ALIGNED`, `CONFLICT`,
  `SINGLE TIMEFRAME`, and the two things a trader actually acts on:
  - **next-bar-return accuracy** (does the read predict the direction of the
    next h closed candles), and
  - **the A+ card's own geometry**: `_build_side_plan()` produces Entry / SL /
    TP1–TP3 from closed candles only, and the trade is walked forward bar by
    bar with SL checked before TP inside the same bar (worst case). That
    measures whether the card's *levels* are right, not just its direction:
    TP1 hit rate, stop-out rate, and the resulting R expectancy with a
    TP1 scale-out to breakeven and a TP2 runner.
* Bars are always scored from the close of the signal candle; nothing reads a
  bar that has not closed yet.
* Reported per bucket: n, directional hit rate, mean signed return (in 5m
  ATR(14) units at the decision bar), and a binomial z vs 0.5.

Run:  python3 research/gold_consensus_accuracy.py            # full report
      python3 research/gold_consensus_accuracy.py --tf 5m    # one series only
Stdlib only; no network, no MT5, no writes.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import gold_consensus as gc          # noqa: E402  the rules under test
import gold_view as gv               # noqa: E402  resampling helper (pure)

HORIZONS = (1, 3, 6, 12)
MAX_HOLD_BARS = 60              # 5 hours; a setup that has not resolved is dropped
WARMUP_BARS = 300               # the longest indicator run + a margin
# Fixed-R exits tested against the card's own stop distance. The card itself
# uses 1.5/2.5/3.5R with a TP1 scale-out to breakeven; this table answers
# "would a nearer single target have had a better hit rate?".
LADDER_R = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5)


def load_m5(path: Path) -> list[dict]:
    bars = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            try:
                bars.append({
                    "time": row["time"].strip(),
                    "open": float(row["open"]), "high": float(row["high"]),
                    "low": float(row["low"]), "close": float(row["close"]),
                    "volume": float(row.get("tick_volume") or 0.0),
                })
            except (KeyError, TypeError, ValueError):
                continue
    bars.sort(key=lambda b: b["time"])
    return bars


def _dt(text: str) -> datetime:
    return gv._parse_utc(text)          # noqa: SLF001 — the canonical parser


def resample_5m_to(bars: list[dict], bucket_seconds: int) -> list[dict]:
    """Aggregate 5m bars into fixed UTC buckets of `bucket_seconds`.

    A bucket is emitted only if every 5m bar inside it is present: a bucket
    with a hole in it (session break, missing history) is skipped rather than
    published as a partial candle. This mirrors the "no repair" rule the view
    follows, and it is why 15m/1h bars lag the 5m series by at most one bucket.
    """
    expected = bucket_seconds // 300
    buckets: dict[int, list[dict]] = defaultdict(list)
    for bar in bars:
        stamp = int(_dt(bar["time"]).timestamp())
        buckets[stamp - (stamp % bucket_seconds)].append(bar)
    out = []
    for start in sorted(buckets):
        group = buckets[start]
        if len(group) != expected:
            continue
        out.append({
            "time": datetime.fromtimestamp(start, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "open": group[0]["open"],
            "high": max(b["high"] for b in group),
            "low": min(b["low"] for b in group),
            "close": group[-1]["close"],
            "volume": sum(b.get("volume") or 0.0 for b in group),
        })
    return out


def _closed_prefix(starts: list[datetime], series: list[dict],
                   cutoff: datetime) -> list[dict]:
    """Bars of `series` whose window ended at or before `cutoff` (no look-ahead)."""
    keep = bisect.bisect_left(starts, cutoff)
    return series[:keep] if keep else []


def _families_outcome(closed: list[dict]) -> tuple[str, dict]:
    if len(closed) < max(gc.FAMILY_MIN_CLOSED_BARS.values()):
        return gc.OUTCOME_INSUFFICIENT, gc.combine_votes(
            [_abstain_all()])[2]
    families = gc.evaluate_families(closed)
    outcome, _reason, tally = gc.combine_votes(families)
    return outcome, tally


def _abstain_all():
    return {"family": "trend", "label": "Trend", "vote": gc.VOTE_ABSTAIN,
            "weight": 1.0, "reason": "", "checks": [], "indicators": {}}


def _side(outcome: str) -> int:
    if outcome == gc.OUTCOME_BULLISH:
        return 1
    if outcome == gc.OUTCOME_BEARISH:
        return -1
    return 0


def _picture(primary: str, higher: list[str]) -> str:
    """Same rules as `gold_consensus.cross_timeframe`, applied to 3 outcomes."""
    by_tf = {gc.PRIMARY_TF: {"outcome": primary}}
    for tf, outcome in zip(gc.HIGHER_TFS, higher):
        by_tf[tf] = {"outcome": outcome}
    by_tf[gc.FAST_TF] = {"outcome": gc.OUTCOME_INSUFFICIENT}
    return gc.cross_timeframe(by_tf)["picture"]


class Bucket:
    __slots__ = ("n", "wins", "signed_atr")

    def __init__(self):
        self.n = 0
        self.wins = 0
        self.signed_atr = 0.0

    def add(self, correct: bool, move_atr: float):
        self.n += 1
        self.wins += 1 if correct else 0
        self.signed_atr += move_atr

    @property
    def hit(self) -> float:
        return self.wins / self.n if self.n else float("nan")

    @property
    def mean_atr(self) -> float:
        return self.signed_atr / self.n if self.n else float("nan")

    @property
    def z(self) -> float:
        if not self.n:
            return float("nan")
        p = self.hit
        return (p - 0.5) / math.sqrt(0.25 / self.n)


def _walk_trade(plan: dict, bars: list[dict], i: int, max_hold: int) -> dict | None:
    """Walk one card's Entry/SL/TP forward from the signal close.

    Worst case inside a bar: stop before target. Entry is the card's entry
    price; a limit/stop entry that price never reaches inside the holding window
    is reported as `unfilled` rather than scored as a win.
    """
    if not plan or not plan.get("entry") or not plan.get("stop_loss"):
        return None
    entry = float(plan["entry"])
    sl = float(plan["stop_loss"])
    tp1, tp2 = float(plan["tp1"]), float(plan["tp2"])
    side = plan["side"]
    risk = abs(entry - sl)
    if risk <= 0:
        return None

    def _tp1_book(extra_r: float) -> float:
        """Half banked at +1.5R (+0.75R on the whole position) and half run on.

        `extra_r` is what the remaining half earns from entry after the stop
        moves to breakeven: 0 for a scratch, or `tp2_r` for a runner that
        reaches TP2. The total position risk is 1R, so each leg is weighted by
        its half and the TP1 leg is counted once.
        """
        return 0.5 * gc.SETUP_TP1_R + 0.5 * extra_r

    filled = False
    for j in range(i + 1, min(i + 1 + max_hold, len(bars))):
        bar = bars[j]
        if not filled:
            touches = (bar["low"] <= entry <= bar["high"])
            if touches:
                filled = True
            else:
                continue
        hi, lo = bar["high"], bar["low"]
        if side == "BUY":
            if lo <= sl:
                return {"result": "sl", "r": -1.0}
            if hi >= tp2:
                return {"result": "tp2", "r": tp2_r(plan, risk)}
            if hi >= tp1:
                # TP1 banked at +1.5R and the stop moves to breakeven; the rest
                # of the position is then scored against the run to TP2 or BE.
                rest = 0.0
                for k in range(j + 1, min(i + 1 + max_hold, len(bars))):
                    b2 = bars[k]
                    if b2["low"] <= entry:
                        rest = 0.0
                        break
                    if b2["high"] >= tp2:
                        rest = tp2_r(plan, risk)
                        break
                # A runner that reached TP2 is reported as TP2 so the report's
                # ladder column counts every run that got there.
                return {"result": "tp2" if rest > 0 else "tp1", "r": _tp1_book(rest)}
        else:
            if hi >= sl:
                return {"result": "sl", "r": -1.0}
            if lo <= tp2:
                return {"result": "tp2", "r": tp2_r(plan, risk)}
            if lo <= tp1:
                rest = 0.0
                for k in range(j + 1, min(i + 1 + max_hold, len(bars))):
                    b2 = bars[k]
                    if b2["high"] >= entry:
                        rest = 0.0
                        break
                    if b2["low"] <= tp2:
                        rest = tp2_r(plan, risk)
                        break
                # A runner that reached TP2 is reported as TP2 so the report's
                # ladder column counts every run that got there.
                return {"result": "tp2" if rest > 0 else "tp1", "r": _tp1_book(rest)}
    return {"result": "unfilled" if not filled else "expired", "r": 0.0}


def _first_touch(plan: dict, bars: list[dict], i: int, target_r: float,
                 max_hold: int) -> str | None:
    """Which came first — a target at `target_r` or the card's stop?

    Used for the ladder sensitivity table: it asks what a *single* fixed-R exit
    would have done with the card's own stop distance, instead of the
    scale-out-and-breathe-even ladder. Fill-then-first-touch, worst case inside
    a bar (stop wins ties), same as `_walk_trade`.
    """
    if not plan or not plan.get("entry") or not plan.get("stop_loss"):
        return None
    entry, sl = float(plan["entry"]), float(plan["stop_loss"])
    risk = abs(entry - sl)
    if risk <= 0:
        return None
    target = entry + (target_r * risk if plan["side"] == "BUY" else -target_r * risk)
    filled = False
    for j in range(i + 1, min(i + 1 + max_hold, len(bars))):
        bar = bars[j]
        if not filled:
            if bar["low"] <= entry <= bar["high"]:
                filled = True
            else:
                continue
        if plan["side"] == "BUY":
            if bar["low"] <= sl:
                return "stop"
            if bar["high"] >= target:
                return "target"
        else:
            if bar["high"] >= sl:
                return "stop"
            if bar["low"] <= target:
                return "target"
    return "open" if filled else "unfilled"


def tp2_r(plan: dict, risk: float) -> float:
    return abs(float(plan["tp2"]) - float(plan["entry"])) / risk


def _session_ok(dt: datetime) -> bool:
    """Gate 3 exactly as `_session_gate` scores it (07:00–20:00 UTC, Mon–Fri)."""
    return gc._session_gate(dt)["in_session"] and not gc._session_gate(dt)["weekend_blocked"]


def run(path: Path) -> dict:
    m5 = load_m5(path)
    if len(m5) < WARMUP_BARS + 60:
        raise SystemExit(f"{path} has {len(m5)} bars; {WARMUP_BARS + 60}+ are required")
    m15 = resample_5m_to(m5, 900)
    m60 = resample_5m_to(m5, 3600)
    # Indicator series are computed once over the whole file. The value at bar
    # `i` depends only on bars 0..i (EMA/RSI/ATR are causal recursions), so
    # indexing them is identical to recomputing on the prefix — and far faster.
    closes_all = [b["close"] for b in m5]
    atr_series = gv._indicators.atr_series(m5, gc.ATR_PERIOD)  # noqa: SLF001
    ema20_series = gv._indicators.ema_series(closes_all, gc.EMA_FAST)  # noqa: SLF001
    ema50_series = gv._indicators.ema_series(closes_all, gc.EMA_SLOW)  # noqa: SLF001
    rsi_all = gv._indicators.rsi_series(closes_all, gc.RSI_PERIOD)  # noqa: SLF001
    m5_ts = [_dt(b["time"]) for b in m5]
    # Cut the higher timeframes on their CLOSE, never their open: a 15m bar that
    # opens at 00:15 must not be visible until 00:30, or the replay would read a
    # partially-formed aggregate and flatter every ALIGNED result.
    m15_ts = [_dt(b["time"]) + timedelta(seconds=900) for b in m15]
    m60_ts = [_dt(b["time"]) + timedelta(seconds=3600) for b in m60]
    m5_close_ts = [ts + timedelta(seconds=300) for ts in m5_ts]

    buckets: dict[str, dict[int, Bucket]] = defaultdict(lambda: defaultdict(Bucket))
    trades: dict[str, list[dict]] = defaultdict(list)
    ladder: dict[str, dict[float, list[str]]] = defaultdict(lambda: defaultdict(list))
    # Why the A+ card rarely fires: how extended price is at the moment the
    # consensus turns directional. Gate 5 wants price back inside ±0.65 ATR of
    # the 5m EMA(20); this measures how far away it actually is when the read
    # turns bullish/bearish.
    stretch: dict[str, list[float]] = defaultdict(list)
    reach = {"aligned_bars": 0, "in_zone": 0, "stop_too_wide": 0}
    counts: dict[str, int] = defaultdict(int)

    for i in range(WARMUP_BARS, len(m5) - MAX_HOLD_BARS):
        bar = m5[i]
        # A bar is only visible once its own window has closed, so the 15m/1h
        # series are cut on their *close* time, not their open time.
        anchor_close_time = m5_close_ts[i]
        closed_5m = m5[:i + 1]
        closed_15m = _closed_prefix(m15_ts, m15, anchor_close_time)
        closed_60m = _closed_prefix(m60_ts, m60, anchor_close_time)
        atr = atr_series[i]
        if not atr or atr <= 0:
            continue

        # 300 closed bars is more than every indicator's warm-up (EMA(50), the
        # 20-candle range and the 50-bar ATR mean), so a 300-bar window votes
        # exactly like the full prefix. Verified against full-prefix runs.
        out_5m, tally_5m = _families_outcome(closed_5m[-WARMUP_BARS:])
        out_15m = (_families_outcome(closed_15m[-WARMUP_BARS:])[0]
                   if closed_15m else gc.OUTCOME_INSUFFICIENT)
        out_60m = (_families_outcome(closed_60m[-WARMUP_BARS:])[0]
                   if closed_60m else gc.OUTCOME_INSUFFICIENT)
        counts["bars"] += 1
        for name, outcome in (("5m", out_5m), ("15m", out_15m), ("1h", out_60m)):
            counts[f"{name}:{gc._outcome_code(outcome)}"] += 1

        picture = _picture(out_5m, [out_15m, out_60m])
        counts[f"picture:{picture}"] += 1

        base_side = _side(out_5m)
        agree_n = tally_5m.get("bullish" if base_side > 0 else "bearish", 0) if base_side else 0
        aligned_side = base_side if picture == gc.PICTURE_ALIGNED else 0
        session_side = aligned_side if _session_ok(m5_close_ts[i]) else 0
        # Stricter-than-shipped variants, measured so "make it more accurate"
        # has a number attached: both higher timeframes agree (instead of ≥1).
        both_htf = all(_side(o) == base_side for o in (out_15m, out_60m)) and base_side != 0
        aligned_both = base_side if both_htf else 0

        # --- return-accuracy buckets (does the direction predict the next h bars)
        for stretch_label, stretch_side in (
            ("5m read 2/3 families", base_side if agree_n == 2 else 0),
            ("5m read 3/3 families", base_side if agree_n == 3 else 0),
            ("ALIGNED 2/3", aligned_side if agree_n == 2 else 0),
            ("ALIGNED 3/3", aligned_side if agree_n == 3 else 0),
        ):
            if stretch_side:
                stretch[stretch_label].append(
                    stretch_side * (bar["close"] - ema20_series[i]) / atr)

        if aligned_side:
            reach["aligned_bars"] += 1

        for horizon in HORIZONS:
            move = m5[i + horizon]["close"] - bar["close"]
            move_atr = move / atr
            for label, side in (("5m_read", base_side), ("aligned", aligned_side),
                                ("aligned_session", session_side),
                                ("conflict", base_side if picture == gc.PICTURE_CONFLICT else 0),
                                ("single", base_side if picture == gc.PICTURE_SINGLE else 0),
                                ("agree2", base_side if agree_n == 2 else 0),
                                ("agree3", base_side if agree_n == 3 else 0),
                                ("single_unanimous3", base_side if picture == gc.PICTURE_SINGLE and agree_n == 3 else 0),
                                ("aligned_both_htf", aligned_both),
                                ("aligned_agree2", aligned_side if agree_n == 2 else 0),
                                ("aligned_agree3", aligned_side if agree_n == 3 else 0)):
                if side:
                    buckets[label][horizon].add(correct=(move > 0) == (side > 0),
                                                move_atr=side * move_atr)
                    # Robustness: the same bucket, split by calendar month, so a
                    # single trending month cannot masquerade as an edge.
                    key = f"month:{m5_ts[i].strftime('%Y-%m')}|{label}"
                    buckets[key][horizon].add(correct=(move > 0) == (side > 0),
                                              move_atr=side * move_atr)
            buckets["always_long"][horizon].add(correct=move > 0, move_atr=move / atr)

        if not aligned_side:
            continue

        # --- A+ card geometry, replayed from the same functions the page uses
        side = "BUY" if aligned_side > 0 else "SELL"
        plan = gc._build_side_plan(side=side, closed_5m=closed_5m[-WARMUP_BARS:],
                                   ema20=ema20_series[i], ema50=ema50_series[i],
                                   atr14=atr, rsi14=rsi_all[i], active=True)
        counts[f"plan:{side}"] += 1
        if plan["stop_too_wide"]:
            counts["plan:stop_too_wide"] += 1
            if aligned_side:
                reach["stop_too_wide"] += 1
            continue
        if aligned_side and plan["in_entry_zone"] and not plan["stretched"]:
            reach["in_zone"] += 1
        if plan["stretched"] or not plan["in_entry_zone"]:
            counts["plan:not_in_zone"] += 1
            trades["aplus_core_near_entry"].append(_walk_trade(plan, m5, i, MAX_HOLD_BARS))
            continue
        counts["plan:in_zone"] += 1
        trades["aplus_core"].append(_walk_trade(plan, m5, i, MAX_HOLD_BARS))
        for target_r in LADDER_R:
            outcome = _first_touch(plan, m5, i, target_r, MAX_HOLD_BARS)
            if outcome:
                ladder["aplus_core"][target_r].append(outcome)
        if session_side:
            counts["plan:in_zone_in_session"] += 1
            trades["aplus_core_session"].append(_walk_trade(plan, m5, i, MAX_HOLD_BARS))
            compressed = gc.volatility_caution("5m", closed_5m)
            if not (compressed and "compressed" in compressed["label"].lower()) and atr >= 0.50:
                counts["plan:in_zone_session_atr"] += 1
                trades["aplus_core_session_atr"].append(_walk_trade(plan, m5, i, MAX_HOLD_BARS))
                for target_r in LADDER_R:
                    outcome = _first_touch(plan, m5, i, target_r, MAX_HOLD_BARS)
                    if outcome:
                        ladder["aplus_core_session_atr"][target_r].append(outcome)

    for label in trades:
        trades[label] = [t for t in trades[label] if t]
    return {"bars": m5, "buckets": buckets, "trades": trades, "counts": counts,
            "ladder": {k: dict(v) for k, v in ladder.items()},
            "stretch": {k: {"n": len(v), "mean_atr": sum(v) / len(v)}
                        for k, v in stretch.items() if v},
            "reach": reach,
            "months": sorted({k.split("|")[0].split(":")[1] for k in buckets
                              if k.startswith("month:")})}


def _ladder_summary(outcomes: list[str]) -> dict:
    n = len(outcomes)
    if not n:
        return {"n": 0}
    hit, stop = outcomes.count("target"), outcomes.count("stop")
    return {"n": n, "hit": hit / n, "stop": stop / n,
            "open": (outcomes.count("open") + outcomes.count("unfilled")) / n}


def _trade_summary(rows: list[dict]) -> dict:
    scored = [r for r in rows if r["result"] in ("sl", "tp1", "tp2", "expired")]
    n = len(scored)
    if not n:
        return {"n": 0}
    wins = sum(1 for r in scored if r["r"] > 0)
    total_r = sum(r["r"] for r in scored)
    return {
        "n": n,
        "unfilled": sum(1 for r in rows if r["result"] == "unfilled"),
        "win_rate": wins / n,
        "tp1_or_better": sum(1 for r in scored if r["result"] in ("tp1", "tp2")) / n,
        "tp2": sum(1 for r in scored if r["result"] == "tp2") / n,
        "sl": sum(1 for r in scored if r["result"] == "sl") / n,
        "expired": sum(1 for r in scored if r["result"] == "expired") / n,
        "expectancy_r": total_r / n,
        "total_r": total_r,
    }


LABELS = {
    "5m_read": "5m read (BULLISH/BEARISH as published)",
    "aligned": "5m read + ALIGNED picture (A+ gates 1+2)",
    "aligned_session": "…plus prime session (gates 1+2+3)",
    "conflict": "5m read while picture = CONFLICT",
    "single": "5m read while picture = SINGLE TIMEFRAME",
    "always_long": "baseline: always long at the same bars",
    "agree2": "5m read where exactly 2 of 3 families agree",
    "agree3": "5m read where all 3 families agree",
    "single_unanimous3": "3/3 families agree but no HTF direction (SINGLE)",
    "aligned_both_htf": "ALIGNED with BOTH 15m and 1h agreeing (stricter than shipped)",
    "aligned_agree2": "ALIGNED with exactly 2 of 3 5m families",
    "aligned_agree3": "ALIGNED with all 3 5m families",
}

TRADE_LABELS = {
    "aplus_core": "A+ card, entry zone reached (gates 1+2, in zone, stop inside cap)",
    "aplus_core_session": "…plus prime session (1+2+3)",
    "aplus_core_session_atr": "…plus healthy ATR (1+2+3+4) ≈ `A+ SETUP READY` minus the 1m gate",
    "aplus_core_near_entry": "A+ core but entry zone NOT reached (limit working)",
}


def report(result: dict) -> None:
    print("# Gold Consensus accuracy baseline — read-only replay\n")
    print("Rules under test: `gold_consensus` as committed. No parameter is "
          "changed by this tool.\n")
    print("Data: `data/GOLD_M5.csv` (spent/inspected history). **Baseline only — "
          "not cold OOS, not edge evidence.**\n")
    counts = result["counts"]
    print(f"Walk-forward bars scored: {counts.get('bars', 0)}\n")
    print("## Read distribution (5m families, equal weights, ≥2 to agree)\n")
    for name in ("5m", "15m", "1h"):
        row = ", ".join(f"{code} {counts.get(f'{name}:{code}', 0)}"
                        for code in ("bullish", "bearish", "no_consensus", "insufficient"))
        print(f"- {name}: {row}")
    for picture in (gc.PICTURE_ALIGNED, gc.PICTURE_CONFLICT, gc.PICTURE_SINGLE,
                    gc.PICTURE_NO_DIRECTION, gc.PICTURE_INSUFFICIENT):
        print(f"- picture {picture}: {counts.get(f'picture:{picture}', 0)}")
    print()
    print("## Where does the read land (5m)?\n")
    total = counts.get("bars", 0) or 1
    print("| 5m outcome | bars | share |")
    print("|---|---|---|")
    for code in ("bullish", "bearish", "no_consensus", "insufficient"):
        n = counts.get(f"5m:{code}", 0)
        print(f"| {code} | {n} | {n / total * 100:.1f}% |")
    print()
    print("## Directional hit rate and mean signed move (in 5m ATR(14))\n")
    header = "| bucket | h (5m bars) | n | hit rate | mean signed ATR | z vs 0.5 |"
    print(header)
    print("|---|---|---|---|---|---|")
    for label in ("5m_read", "agree2", "agree3", "aligned", "aligned_agree2",
                  "aligned_agree3", "aligned_both_htf", "aligned_session",
                  "single", "single_unanimous3", "conflict", "always_long"):
        for horizon in HORIZONS:
            cell = result["buckets"].get(label, {}).get(horizon)
            if not cell or not cell.n:
                print(f"| {LABELS[label]} | {horizon} | 0 | — | — | — |")
                continue
            print(f"| {LABELS[label]} | {horizon} | {cell.n} | "
                  f"{cell.hit * 100:.1f}% | {cell.mean_atr:+.3f} | {cell.z:+.2f} |")
    print()
    print("## Is the aligned read robust, or one trending month? (h = 6 bars / 30 min)\n")
    months = result.get("months") or []
    print("| month | aligned n | aligned hit | aligned mean ATR | 5m-read n | 5m-read hit |")
    print("|---|---|---|---|---|---|")
    for month in months:
        a = result["buckets"].get(f"month:{month}|aligned", {}).get(6)
        m = result["buckets"].get(f"month:{month}|5m_read", {}).get(6)
        print(f"| {month} | {a.n if a else 0} | "
              f"{f'{a.hit * 100:.1f}%' if a else '—'} | "
              f"{f'{a.mean_atr:+.3f}' if a else '—'} | {m.n if m else 0} | "
              f"{f'{m.hit * 100:.1f}%' if m else '—'} |")
    print()
    print("## The A+ card's own levels: Entry / SL / TP1–TP3 walked forward\n")
    print("Worst case inside each bar (stop before target). TP1 banks half at +1.5R "
          "and moves the stop to breakeven; the other half then runs to TP2 or is "
          "scratched at breakeven. Max hold 60 × 5m bars (5 h).\n")
    print("| bucket | signals | filled | TP1+ | TP2 | SL | expired | win rate | expectancy (R) | total R |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for label in ("aplus_core", "aplus_core_session", "aplus_core_session_atr",
                  "aplus_core_near_entry"):
        rows = result["trades"].get(label) or []
        summary = _trade_summary(rows)
        if not summary["n"]:
            print(f"| {TRADE_LABELS[label]} | {len(rows)} | 0 | — | — | — | — | — | — | — |")
            continue
        print(f"| {TRADE_LABELS[label]} | {len(rows)} | {summary['n']} | "
              f"{summary['tp1_or_better'] * 100:.1f}% | {summary['tp2'] * 100:.1f}% | "
              f"{summary['sl'] * 100:.1f}% | {summary['expired'] * 100:.1f}% | "
              f"{summary['win_rate'] * 100:.1f}% | {summary['expectancy_r']:+.3f} | "
              f"{summary['total_r']:+.1f} |")
    print("## Does the consensus conflict with its own entry gate?\n")
    print("Mean signed distance from the 5m EMA(20), in 5m ATR(14), measured at the "
          "signal bar. Gate 5 only accepts price within roughly ±0.65×ATR of that "
          "EMA (otherwise it stalks a limit pullback).\n")
    print("| read | n | mean distance from EMA(20) |")
    print("|---|---|---|")
    for label in ("5m read 2/3 families", "5m read 3/3 families", "ALIGNED 2/3", "ALIGNED 3/3"):
        item = (result.get("stretch") or {}).get(label)
        if item:
            print(f"| {label} | {item['n']} | {item['mean_atr']:+.2f} ATR |")
    reach = result.get("reach") or {}
    if reach.get("aligned_bars"):
        total = reach["aligned_bars"]
        print()
        print(f"Of {total} ALIGNED bars, {reach['in_zone']} "
              f"({reach['in_zone'] / total * 100:.1f}%) also had price inside the A+ "
              f"entry zone with an unstretched EMA read, and {reach['stop_too_wide']} "
              f"({reach['stop_too_wide'] / total * 100:.1f}%) had a structural stop "
              f"wider than the {gc.SETUP_SL_MAX_ATR:g}×ATR cap.")
    print()
    print("## Would a nearer single target be more accurate? (first touch vs the card's stop)\n")
    print("Each row is the same A+ signals, exited in full at a fixed R instead of the "
          "1.5R scale-out. `open` means neither level was touched inside 5 h; that is "
          "booked as 0R and flatters the wider targets.\n")
    print("| bucket | target R | target hit | stop | open | expectancy (R) |")
    print("|---|---|---|---|---|---|")
    for bucket in ("aplus_core", "aplus_core_session_atr"):
        for target_r, outcomes in sorted((result.get("ladder") or {}).get(bucket, {}).items(),
                                         key=lambda kv: float(kv[0])):
            n = len(outcomes)
            hit = outcomes.count("target")
            stop = outcomes.count("stop")
            opened = outcomes.count("open") + outcomes.count("unfilled")
            expectancy = (hit * float(target_r) - stop * 1.0) / n if n else 0.0
            print(f"| {TRADE_LABELS[bucket]} | {float(target_r):g} | "
                  f"{hit / n * 100:.1f}% | {stop / n * 100:.1f}% | "
                  f"{opened / n * 100:.1f}% | {expectancy:+.3f} |")
    print()
    print("Reading it: `z` is a plain binomial z against a coin flip. On the same "
          "bars, compare each bucket with `always_long` — a directional read is "
          "only interesting if it beats the drift, not if it merely wins >50%.")
    print()
    print("**Do not read a single |z| > 2 row as a finding.** This report scores "
          "~14 buckets x 4 horizons; at that many comparisons, |z| > 3 arises by "
          "chance about one time in a hundred. Horizons also overlap (h=12 shares "
          "11 bars with its neighbour), so the effective sample is far smaller "
          "than `n`. Treat these as description, and require a pre-registered "
          "rule plus a cold window before believing any of it.")
    print("The A+ card's remaining four gates (session window, ATR regime, value-zone "
          "stretch, 1m confirmation) need 1m candles and a wall clock that this CSV "
          "cannot provide, so they are outside this replay. A separate replay over a "
          "1m file is the honest way to score `A+ SETUP READY` itself.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--csv", default=str(ROOT / "data" / "GOLD_M5.csv"))
    parser.add_argument("--json", action="store_true", help="machine-readable summary")
    args = parser.parse_args(argv)
    result = run(Path(args.csv))
    if args.json:
        import json
        payload = {label: {str(h): {"n": b.n, "hit": round(b.hit, 4),
                                    "mean_atr": round(b.mean_atr, 4)}
                           for h, b in per_h.items() if b.n}
                   for label, per_h in result["buckets"].items()}
        print(json.dumps({"bars": result["counts"].get("bars", 0),
                          "counts": result["counts"], "buckets": payload,
                          "trades": {label: _trade_summary(rows)
                                     for label, rows in result["trades"].items()},
                          "ladder": {label: {str(target_r): _ladder_summary(outcomes)
                                             for target_r, outcomes in per_r.items()}
                                     for label, per_r in (result.get("ladder") or {}).items()}},
                         indent=2))
        return 0
    report(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
