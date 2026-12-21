"""Conservative research harness for the live consensus checklist.

Run only on a named, broker-exported GOLD M5 file with a non-zero recorded
spread on every row::

    python -m gold_bot.consensus_eval --csv path/to/broker_m5.csv --provenance "Broker, account type, symbol, period, export date" --holdout-start 2025-01-01

This is a historical screen, not a claim of profitability. It uses the same
closed-bar consensus/timing rules, proxies the decision-time quote as close
plus/minus half the observed spread, enters no earlier than the next bar open,
charges that bar's spread plus adverse slippage, uses stop-first resolution
when stop and target are both inside one candle, and exits the entire position
at TP1 or the stop, with an explicit time exit. It never submits orders. OHLC candles cannot reveal
intrabar path, queue position, gaps between ticks, or exact broker fills.
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import consensus, engine, structure, validate as V
from .entries import _atr

MIN_SAMPLE_DAYS = 60
MIN_CLOSED_TRADES = 30
MIN_HOLDOUT_HALF_TRADES = 15
DEFAULT_MARKET_SLIP = engine.MKT_SLIP
DEFAULT_STOP_SLIP = engine.STOP_SLIP
MAX_HOLD_BARS = 12


@dataclass(frozen=True)
class TradeResult:
    signal_time: str
    entry_time: str
    exit_time: str
    side: str
    entry: float
    exit: float
    stop: float
    target: float
    r: float
    exit_reason: str
    bars_held: int
    fvg_confluence: bool = False


@dataclass
class RunResult:
    trades: list[TradeResult]
    skipped: dict[str, int]


def load_research_bars(path: str | Path, *, require_spread: bool = True) -> list[dict]:
    """Load canonical M5 CSV without silently inventing spread values.

    The repository's general-purpose loader substitutes a default spread when
    the CSV spread is zero or missing. Research must not disguise that
    assumption as broker-observed cost, so this loader rejects such rows.
    Canonical ``spread`` is in hundredths of a dollar (30 = $0.30).
    """
    bars: list[dict] = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        required = {"time", "open", "high", "low", "close", "tick_volume", "spread"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            missing = sorted(required - set(reader.fieldnames or []))
            raise ValueError("Missing canonical columns: " + ", ".join(missing))
        for row_no, row in enumerate(reader, 2):
            try:
                stamp = datetime.strptime(row["time"].strip(), "%Y-%m-%d %H:%M:%S")
                o, h, low, c, volume, spread_points = (
                    float(row[k]) for k in
                    ("open", "high", "low", "close", "tick_volume", "spread"))
            except (AttributeError, KeyError, TypeError, ValueError):
                raise ValueError(f"row {row_no}: malformed timestamp or numeric field") from None
            vals = (o, h, low, c, volume, spread_points)
            if not all(math.isfinite(v) for v in vals):
                raise ValueError(f"row {row_no}: non-finite numeric value")
            if min(o, h, low, c) <= 0 or h < max(o, c, low) or low > min(o, c, h):
                raise ValueError(f"row {row_no}: inconsistent OHLC")
            if volume < 0:
                raise ValueError(f"row {row_no}: negative tick volume")
            if spread_points <= 0 and require_spread:
                # `require_spread=False` exists only for detector diagnostics
                # (choch_eval --explore); it can never reach a cost estimate.
                raise ValueError(f"row {row_no}: spread must be observed and > 0; no fallback is used")
            if stamp.second or stamp.microsecond or stamp.minute % 5:
                raise ValueError(f"row {row_no}: timestamp is not aligned to a closed M5 bar")
            if bars and stamp <= bars[-1]["time"]:
                raise ValueError(f"row {row_no}: timestamps must be strictly increasing")
            bars.append({"time": stamp, "open": o, "high": h, "low": low,
                         "close": c, "volume": volume,
                         "spread": spread_points / 100.0})
    if not bars:
        raise ValueError("No usable M5 bars")
    return bars


def _entry_fill(bar: dict, side: str, slip: float, spread_mult: float) -> float:
    spread = bar["spread"] * spread_mult
    return bar["open"] + (spread / 2 + slip if side == "long"
                          else -spread / 2 - slip)


def _exit_fill(raw: float, bar: dict, side: str, slip: float,
               spread_mult: float) -> float:
    spread = bar["spread"] * spread_mult
    return raw + (-spread / 2 - slip if side == "long"
                  else spread / 2 + slip)


def _exit_on_bar(position: dict, bar: dict, slip: float,
                 spread_mult: float) -> tuple[float, str] | None:
    """Resolve one bar conservatively; stop wins if both levels are touched."""
    side = position["side"]
    stop, target = position["stop"], position["target"]
    if side == "long":
        stop_hit, target_hit = bar["low"] <= stop, bar["high"] >= target
        if stop_hit:
            raw = bar["open"] if bar["open"] <= stop else stop
            return _exit_fill(raw, bar, side, slip, spread_mult), "stop"
        if target_hit:
            return _exit_fill(target, bar, side, slip, spread_mult), "TP1"
    else:
        stop_hit, target_hit = bar["high"] >= stop, bar["low"] <= target
        if stop_hit:
            raw = bar["open"] if bar["open"] >= stop else stop
            return _exit_fill(raw, bar, side, slip, spread_mult), "stop"
        if target_hit:
            return _exit_fill(target, bar, side, slip, spread_mult), "TP1"
    return None


def fvg_confluence_at(bars: list[dict], index: int, side: str) -> bool:
    """Whether a live, same-direction FVG is being touched at decision close.

    This is a predeclared observational tag, not a trade filter: long signals
    need an unfilled bullish gap touched by the current candle; shorts need a
    touched bearish gap. ``structure.fvgs`` only scans through ``index`` so
    this cannot see future bars. A positive tag is FVG confluence, not proof
    that FVGs add predictive value.
    """
    if side not in ("long", "short") or not 0 <= index < len(bars):
        return False
    atr = _atr(bars[max(0, index - 80):index + 1])
    gaps = structure.fvgs(bars, index, atr)
    wanted = "bullish" if side == "long" else "bearish"
    bar = bars[index]
    return any(g["side"] == wanted and bar["low"] <= g["hi"]
               and bar["high"] >= g["lo"] for g in gaps)


def run(bars: list[dict], *, market_slip: float = DEFAULT_MARKET_SLIP,
        stop_slip: float = DEFAULT_STOP_SLIP, spread_multiplier: float = 1.0,
        from_time: datetime | None = None) -> RunResult:
    """Replay consensus timing rules with next-open, cost-adjusted fills.

    One position at a time. Each signal is assessed only on closed bar i; the
    assumed fill is at i+1 open. The account-level risk gate is deliberately
    NOT bypassed for live use: ``technical_checks_passed`` is read here only
    to study the technical rules. Trades are normalized in R, with no account
    balance or position-size inference.
    """
    if market_slip < 0 or stop_slip < 0 or spread_multiplier < 1:
        raise ValueError("slippage must be non-negative and spread multiplier >= 1")
    trades: list[TradeResult] = []
    skipped: dict[str, int] = {}
    start_i = consensus.MIN_BARS
    if from_time is not None:
        cutoff = (from_time.astimezone(timezone.utc).replace(tzinfo=None)
                  if from_time.tzinfo else from_time)
        while start_i < len(bars) and bars[start_i]["time"] < cutoff:
            start_i += 1
    i = start_i
    cooldown_until = i
    reopen_until = 0
    while i < len(bars) - 1:
        if i > 0:
            spacing = bars[i]["time"] - bars[i - 1]["time"]
            # Only inspect past and present timestamps. Do not call the
            # general engine gap helper here: it estimates cadence from the
            # entire dataset, which would leak future timestamps into history.
            if spacing > timedelta(minutes=engine.GAP_MINUTES):
                reopen_until = max(reopen_until, i + engine.GAP_COOLDOWN)
        if i < reopen_until:
            skipped["reopen cooldown"] = skipped.get("reopen cooldown", 0) + 1
            i += 1
            continue
        if engine.weekend_blocked(bars[i]["time"]):
            i += 1
            continue
        if i < cooldown_until:
            i += 1
            continue

        spread = bars[i]["spread"]
        close = bars[i]["close"]
        quote = {"bid": close - spread / 2, "ask": close + spread / 2,
                 "point_size": 0.01}
        analysis = consensus.analyze(bars, i, quote=quote)
        live = {"active": True, "connected": True, "quote_fresh": True,
                "market_data_stale": False}
        # entry_timing currently needs only its result/live flags; its legacy
        # bars parameter is unused. Avoid copying an O(i) prefix each step.
        timing = consensus.entry_timing(analysis, [], live)
        if not timing.get("technical_checks_passed"):
            skipped[timing.get("status", "no setup")] = skipped.get(
                timing.get("status", "no setup"), 0) + 1
            i += 1
            continue

        plan = analysis.get("levels")
        side = plan.get("side") if plan else None
        if side not in ("long", "short") or timing.get("side") != ("BUY" if side == "long" else "SELL"):
            skipped["invalid directional plan"] = skipped.get("invalid directional plan", 0) + 1
            i += 1
            continue

        entry_bar = bars[i + 1]
        if engine.weekend_blocked(entry_bar["time"]):
            skipped["weekend boundary"] = skipped.get("weekend boundary", 0) + 1
            i += 1
            continue
        if (entry_bar["time"] - bars[i]["time"]
                > timedelta(minutes=engine.GAP_MINUTES)):
            skipped["feed gap at the fill"] = skipped.get("feed gap at the fill", 0) + 1
            i += 1
            continue
        entry = _entry_fill(entry_bar, side, market_slip * spread_multiplier,
                            spread_multiplier)
        stop, target = float(plan["stop"]), float(plan["targets"][0])
        risk = entry - stop if side == "long" else stop - entry
        reward = target - entry if side == "long" else entry - target
        if risk <= 0 or reward <= 0:
            skipped["next-open gap invalidated plan"] = skipped.get(
                "next-open gap invalidated plan", 0) + 1
            i += 1
            continue

        pos = {"side": side, "entry": entry, "stop": stop, "target": target,
               "risk": risk, "entry_i": i + 1}
        exit_info = None
        exit_i = i + 1
        last_i = min(len(bars) - 1, i + MAX_HOLD_BARS)
        for j in range(i + 1, last_i + 1):
            b = bars[j]
            if (j > pos["entry_i"]
                    and b["time"] - bars[j - 1]["time"]
                    > timedelta(minutes=engine.GAP_MINUTES)):
                prior = bars[j - 1]
                exit_reason = "weekend flat" if prior["time"].weekday() == 4 else "gap flat"
                exit_info = (_exit_fill(prior["close"], prior, side,
                                        market_slip * spread_multiplier,
                                        spread_multiplier), exit_reason)
                exit_i = j - 1
                break
            if engine.weekend_blocked(b["time"]):
                # Flatten at the first unavailable-session bar's open; adverse
                # spread and market slippage are still charged.
                exit_info = (_exit_fill(b["open"], b, side,
                                        market_slip * spread_multiplier,
                                        spread_multiplier), "weekend flat")
                exit_i = j
                break
            exit_info = _exit_on_bar(pos, b, stop_slip * spread_multiplier,
                                     spread_multiplier)
            if exit_info:
                exit_i = j
                break
            if j - pos["entry_i"] + 1 >= MAX_HOLD_BARS:
                exit_info = (_exit_fill(b["close"], b, side,
                                        market_slip * spread_multiplier,
                                        spread_multiplier), "time exit")
                exit_i = j
                break
        if not exit_info:
            b = bars[last_i]
            exit_info = (_exit_fill(b["close"], b, side,
                                    market_slip * spread_multiplier,
                                    spread_multiplier), "end of data")
            exit_i = last_i

        exit_px, reason = exit_info
        pnl = exit_px - entry if side == "long" else entry - exit_px
        result_r = pnl / risk
        trades.append(TradeResult(
            signal_time=bars[i]["time"].isoformat(),
            entry_time=entry_bar["time"].isoformat(),
            exit_time=bars[exit_i]["time"].isoformat(),
            side=side, entry=entry, exit=exit_px, stop=stop, target=target,
            r=result_r, exit_reason=reason, bars_held=exit_i - (i + 1) + 1,
            fvg_confluence=fvg_confluence_at(bars, i, side)))
        cooldown_until = exit_i + engine.AUTO_COOLDOWN
        i = exit_i + 1
    return RunResult(trades, skipped)


def _report_run(name: str, result: RunResult) -> tuple[V.EdgeReport, V.SplitReport]:
    rs = [t.r for t in result.trades]
    edge = V.edge_report(rs)
    split = V.split_sample(rs)
    print(f"\n{name}: {len(rs)} closed trades")
    if edge.expectancy_r is None:
        print("  No estimate: no closed trades.")
    else:
        print(f"  net expectancy  {edge.expectancy_r:+.3f} R/trade")
        print(f"  95% CI          [{edge.ci95_r[0]:+.3f}, {edge.ci95_r[1]:+.3f}] R")
        print(f"  win rate        {edge.win_rate:.1%} "
              f"(95% interval {edge.win_rate_ci95[0]:.1%}–{edge.win_rate_ci95[1]:.1%})")
        print(f"  profit factor   {edge.profit_factor}")
        print(f"  split sample    {split.verdict}")
        if len(rs) >= 2:
            # Bootstrap in R with $1 per R and $100 initial equity: purely a
            # normalized 1%-risk illustration, never an account projection.
            print("  bootstrap       " + V.bootstrap(rs, 100.0, iters=2000).summary().replace("\n", " | "))
            print("                  normalized 1R=$1 / $100 start, IID resampling; not an account forecast")
    outcomes = dict(sorted(Counter(t.exit_reason for t in result.trades).items()))
    print("  exit outcomes  " + (str(outcomes) if outcomes else "none"))
    return edge, split


def _report_fvg_slices(result: RunResult, name: str) -> None:
    """Report matched trade outcomes split by decision-time FVG tag."""
    tagged = [t for t in result.trades if t.fvg_confluence]
    untagged = [t for t in result.trades if not t.fvg_confluence]
    print(f"\n{name} · FVG CONTEXT (same baseline trades; observational only)")
    print(f"  touched, direction-aligned unfilled FVG: {len(tagged)}/{len(result.trades)} signals")
    for label, rows in (("FVG-tagged", tagged), ("No FVG tag", untagged)):
        edge = V.edge_report([t.r for t in rows])
        if edge.expectancy_r is None:
            print(f"  {label}: n=0; no estimate")
        else:
            ci = edge.ci95_r
            ci_text = f"[{ci[0]:+.3f}, {ci[1]:+.3f}]" if ci else "unavailable"
            print(f"  {label}: n={len(rows)} · expectancy {edge.expectancy_r:+.3f}R "
                  f"(95% CI {ci_text}) · win rate {edge.win_rate:.1%}")
    print("  Tag: same-direction unfilled 3-bar FVG touched by the signal candle; "
          "levels use closed bars through signal time only.")
    print("  This is a post-hoc slice of the unchanged baseline, not an FVG-filter backtest.")


def evaluate(bars: list[dict], provenance: str | None,
             holdout_start: datetime | str,
             market_slip: float = DEFAULT_MARKET_SLIP,
             stop_slip: float = DEFAULT_STOP_SLIP) -> bool:
    """Evaluate only a predeclared chronological holdout, never tune on it."""
    try:
        cutoff = datetime.fromisoformat(holdout_start) if isinstance(holdout_start, str) else holdout_start
    except ValueError:
        raise ValueError("holdout start must be an ISO UTC date or timestamp") from None
    if cutoff.tzinfo:
        cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None)
    if not provenance or not provenance.strip():
        print("FATAL: describe the source and export; provenance is not independently authenticated.")
        return False
    audit = V.audit_bars(bars, provenance=provenance, expected_interval_min=5)
    first_oos = next((i for i, b in enumerate(bars) if b["time"] >= cutoff), len(bars))
    if first_oos == 0 or first_oos >= len(bars):
        print("FATAL: holdout start must leave both prior history and holdout bars.")
        return False
    oos_bars = bars[first_oos:]
    oos_audit = V.audit_bars(oos_bars, provenance=provenance,
                             expected_interval_min=5)
    train_days = (bars[first_oos - 1]["time"] - bars[0]["time"]).days
    print("FULL DATA AUDIT (provenance is user-supplied, not independently authenticated)")
    print(audit.summary())
    print(f"\nPREDECLARED HOLDOUT: {cutoff.isoformat()} UTC")
    print(f"  first available holdout bar {bars[first_oos]['time'].isoformat()} UTC")
    print(f"  preceding history {train_days} calendar days")
    print(oos_audit.summary())
    if any(b["spread"] <= 0 for b in bars):
        print("FATAL: at least one bar has no observed spread; refusing performance estimates.")
        return False

    base = run(bars, market_slip=market_slip, stop_slip=stop_slip,
               from_time=cutoff)
    edge, split = _report_run("HOLDOUT · BASE COSTS", base)
    _report_fvg_slices(base, "HOLDOUT · BASE COSTS")
    stress = run(bars, market_slip=market_slip, stop_slip=stop_slip,
                 spread_multiplier=2.0, from_time=cutoff)
    stress_edge, _ = _report_run("HOLDOUT · 2x COST STRESS", stress)
    print("\nSkipped holdout decision bars: " + str(dict(sorted(base.skipped.items()))))

    reasons = []
    if not audit.trustworthy or not oos_audit.trustworthy:
        reasons.append("data provenance missing or data audit fatal")
    if audit.zero_volume_bars:
        reasons.append(f"{audit.zero_volume_bars} zero-volume bars make the volume rules untrustworthy")
    if audit.weekend_bars:
        reasons.append(f"{audit.weekend_bars} weekend bars indicate invalid market timestamps")
    if train_days < MIN_SAMPLE_DAYS:
        reasons.append(f"need at least {MIN_SAMPLE_DAYS} days before holdout for history; have {train_days}")
    if oos_audit.days < MIN_SAMPLE_DAYS:
        reasons.append(f"need at least {MIN_SAMPLE_DAYS} holdout days; have {oos_audit.days}")
    if len(base.trades) < MIN_CLOSED_TRADES:
        reasons.append(f"need at least {MIN_CLOSED_TRADES} holdout trades; have {len(base.trades)}")
    half = len(base.trades) // 2
    if half < MIN_HOLDOUT_HALF_TRADES:
        reasons.append(f"each chronological holdout half needs {MIN_HOLDOUT_HALF_TRADES} trades; have {half}")
    if edge.ci95_r is None or edge.ci95_r[0] <= 0:
        reasons.append("holdout expectancy 95% CI does not clear zero")
    if split.first.expectancy_r is None or split.second.expectancy_r is None \
            or split.first.expectancy_r <= 0 or split.second.expectancy_r <= 0:
        reasons.append("chronological holdout halves are not both positive")
    if stress_edge.ci95_r is None or stress_edge.ci95_r[0] <= 0:
        reasons.append("2x holdout cost-stress expectancy 95% CI does not clear zero")

    print("\nSCREENING VERDICT")
    if reasons:
        print("  FAIL — not enough evidence to risk money")
        for reason in reasons:
            print("  - " + reason)
        return False
    print("  PASS — screening gates only; paper forward-test still required")
    return True


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.consensus_eval")
    ap.add_argument("--csv", required=True, help="canonical GOLD M5 broker export")
    ap.add_argument("--provenance", required=True,
                    help="broker, symbol, account/feed, date range and export date")
    ap.add_argument("--holdout-start", required=True,
                    help="predeclared OOS start date/time in UTC; do not choose after inspecting results")
    ap.add_argument("--market-slip", type=float, default=DEFAULT_MARKET_SLIP,
                    help="adverse price slippage per market fill, in USD (default: 0.05)")
    ap.add_argument("--stop-slip", type=float, default=DEFAULT_STOP_SLIP,
                    help="adverse price slippage per stop fill, in USD (default: 0.10)")
    a = ap.parse_args()
    try:
        bars = load_research_bars(a.csv)
    except (OSError, ValueError) as exc:
        print(f"Cannot evaluate data: {exc}", file=sys.stderr)
        raise SystemExit(2)
    try:
        passed = evaluate(bars, a.provenance, a.holdout_start,
                          a.market_slip, a.stop_slip)
    except ValueError as exc:
        print(f"Invalid evaluation settings: {exc}", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
