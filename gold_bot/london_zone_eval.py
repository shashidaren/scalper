"""python -m gold_bot.london_zone_eval --csv ... --provenance "..." \\
    --validation-start 2025-07-01 --holdout-start 2025-10-01

Chronological evidence screen for the research-only London-zone
approximation in :mod:`gold_bot.london_zone`. It replays the *same*
detector the dashboard shows (candidate formation through
:func:`gold_bot.london_zone.collect_events`, no bespoke research detector)
and reports three chronological segments — train, validation and a
predeclared out-of-sample holdout — with spread and slippage charged.

Honesty rules, matching the other harnesses in this repo:

* **Predeclared splits.** ``--validation-start`` and ``--holdout-start``
  are required for a verdict run and are applied before anything is
  printed. The parameters in ``LondonZoneConfig`` are fixed in code; this
  harness never tunes them on any segment. If a future change tunes
  parameters after seeing a segment, that segment is spent and a new
  holdout must be reserved.
* **Closed bars, next-open fills.** The dashboard records its hypothetical
  entry reference at the confirmation close. For a *backtest* that close
  is not an available fill (it is only known at that close), so fills are
  taken at the next bar's open plus half the observed spread plus adverse
  slippage — strictly more conservative than the dashboard reference.
  Stops slip further; when one bar touches both stop and target the stop
  wins; unresolved positions flatten at the London session end, on gaps,
  at weekends, or at ``--max-hold`` bars.
* **One position at a time** within each segment.
* **No inventory of excuses.** Sample counts, win rate with its interval,
  expectancy with its 95% CI, profit factor and max drawdown (in R, and on
  a normalized $100 / $1-per-R curve) are printed per segment, plus a 2x
  cost stress on the holdout, plus the detector funnel (candidates,
  taps, confirmations, rejected plans and why).
* A file without an observed positive spread on every bar is refused for
  a verdict run. ``--explore`` may describe detector activity on such a
  file but omits every priced number and always exits 1.

Exit codes: 0 = every gate passed (still only a licence for paper
forward-testing, never proof of an edge), 1 = FAIL / explore, 2 = bad
input. Nothing here talks to MT5 and nothing places an order.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import engine, london_zone as lz, validate as V
from .consensus_eval import (DEFAULT_MARKET_SLIP, DEFAULT_STOP_SLIP,
                             _exit_fill, _exit_on_bar, load_research_bars)

MIN_TRAIN_DAYS = 60
MIN_VALIDATION_DAYS = 30
MIN_OOS_DAYS = 60
MIN_VALIDATION_TRADES = 15
MIN_OOS_TRADES = 30
MIN_OOS_HALF_TRADES = 15
MAX_HOLD_BARS = 48           # 4 h on M5; session-end flat usually binds first


@dataclass(frozen=True)
class SignalPlan:
    index: int               # confirmation bar index in the full bars list
    time: str                # confirmation bar time (UTC, naive ISO)
    stop: float
    target: float
    entry_anchor: float      # dashboard reference at the confirmation close
    rr: float | None
    candidate_id: str
    zone_lo: float
    zone_hi: float
    formed_at: str | None
    tapped_at: str | None


@dataclass(frozen=True)
class TradeResult:
    signal_time: str
    entry_time: str
    exit_time: str
    entry: float
    exit: float
    stop: float
    target: float
    r: float
    exit_reason: str
    bars_held: int
    candidate_id: str


@dataclass
class SegmentResult:
    name: str
    trades: list[TradeResult]
    skipped: dict[str, int]
    plans: list[SignalPlan]


def plans_from_events(events: list[dict]) -> list[SignalPlan]:
    """Valid confirmed plans only — rejected plans never enter a backtest."""
    out: list[SignalPlan] = []
    for event in events:
        if event.get("state") != lz.CONFIRMED:
            continue
        plan = event.get("plan") or {}
        if not plan.get("valid"):
            continue
        out.append(SignalPlan(
            index=int(event["confirmed_index"]), time=event["confirmed_at"],
            stop=float(plan["stop"]), target=float(plan["target"]),
            entry_anchor=float(plan["entry"]), rr=plan.get("rr"),
            candidate_id=str(event.get("id") or ""),
            zone_lo=float(event["lo"]), zone_hi=float(event["hi"]),
            formed_at=event.get("formed_at"), tapped_at=event.get("tapped_at")))
    out.sort(key=lambda p: p.index)
    return out


def resolve(plans: list[SignalPlan], bars: list[dict], *,
            config: lz.LondonZoneConfig | None = None,
            market_slip: float = DEFAULT_MARKET_SLIP,
            stop_slip: float = DEFAULT_STOP_SLIP,
            spread_multiplier: float = 1.0,
            max_hold: int = MAX_HOLD_BARS) -> tuple[list[TradeResult], dict[str, int]]:
    """Resolve plans with next-open fills, stop-first, one position at a time."""
    if market_slip < 0 or stop_slip < 0 or spread_multiplier < 1:
        raise ValueError("slippage must be non-negative and spread multiplier >= 1")
    cfg = config or lz.LondonZoneConfig()
    trades: list[TradeResult] = []
    skipped: Counter = Counter()
    busy_until = -1
    for plan in sorted(plans, key=lambda p: p.index):
        if plan.index <= busy_until:
            skipped["overlaps an open position"] += 1
            continue
        entry_i = plan.index + 1
        if entry_i >= len(bars):
            skipped["signal at end of data"] += 1
            continue
        entry_bar = bars[entry_i]
        signal_bar = bars[plan.index]
        if entry_bar["time"] - signal_bar["time"] != timedelta(minutes=5):
            skipped["feed gap at the fill"] += 1
            continue
        if not lz.in_session(entry_bar["time"], cfg):
            skipped["session ended before the fill"] += 1
            continue
        if engine.weekend_blocked(entry_bar["time"]):
            skipped["weekend boundary"] += 1
            continue
        spread = float(entry_bar["spread"]) * spread_multiplier
        entry = float(entry_bar["open"]) + spread / 2.0 \
            + market_slip * spread_multiplier
        risk = entry - plan.stop
        reward = plan.target - entry
        if risk <= 0 or reward <= 0:
            skipped["next-open gap invalidated plan"] += 1
            continue
        window = lz.session_window(signal_bar["time"], cfg)
        session_end = window["end"] if window else None
        position = {"side": "long", "entry": entry, "stop": plan.stop,
                    "target": plan.target, "risk": risk, "entry_i": entry_i}
        exit_info = None
        exit_i = entry_i
        last_i = min(len(bars) - 1, entry_i + max_hold - 1)
        for j in range(entry_i, last_i + 1):
            bar = bars[j]
            if j > entry_i:
                if session_end is not None and bar["time"] >= session_end:
                    prior = bars[j - 1]
                    exit_info = (_exit_fill(float(prior["close"]), prior, "long",
                                            market_slip * spread_multiplier,
                                            spread_multiplier), "session end")
                    exit_i = j - 1
                    break
                if bar["time"] - bars[j - 1]["time"] != timedelta(minutes=5):
                    prior = bars[j - 1]
                    exit_info = (_exit_fill(float(prior["close"]), prior, "long",
                                            market_slip * spread_multiplier,
                                            spread_multiplier), "gap flat")
                    exit_i = j - 1
                    break
            if engine.weekend_blocked(bar["time"]):
                exit_info = (_exit_fill(float(bar["open"]), bar, "long",
                                        market_slip * spread_multiplier,
                                        spread_multiplier), "weekend flat")
                exit_i = j
                break
            exit_info = _exit_on_bar(position, bar, stop_slip * spread_multiplier,
                                     spread_multiplier)
            if exit_info:
                exit_i = j
                break
            if j - entry_i + 1 >= max_hold:
                exit_info = (_exit_fill(float(bar["close"]), bar, "long",
                                        market_slip * spread_multiplier,
                                        spread_multiplier), "time exit")
                exit_i = j
                break
        if not exit_info:
            bar = bars[last_i]
            exit_info = (_exit_fill(float(bar["close"]), bar, "long",
                                    market_slip * spread_multiplier,
                                    spread_multiplier), "end of data")
            exit_i = last_i
        exit_px, reason = exit_info
        trades.append(TradeResult(
            signal_time=plan.time, entry_time=entry_bar["time"].isoformat(),
            exit_time=bars[exit_i]["time"].isoformat(), entry=entry,
            exit=float(exit_px), stop=plan.stop, target=plan.target,
            r=(float(exit_px) - entry) / risk, exit_reason=reason,
            bars_held=exit_i - entry_i + 1, candidate_id=plan.candidate_id))
        busy_until = exit_i
    return trades, dict(skipped)


def drawdown_stats(rs: list[float]) -> tuple[float, float]:
    """(max drawdown in R, max drawdown % on a normalized $100, $1-per-R curve)."""
    equity = 100.0
    peak = 100.0
    cum_r = 0.0
    peak_r = 0.0
    max_dd_r = 0.0
    max_dd_pct = 0.0
    for r in rs:
        cum_r += r
        equity += r
        peak_r = max(peak_r, cum_r)
        peak = max(peak, equity)
        max_dd_r = max(max_dd_r, peak_r - cum_r)
        max_dd_pct = max(max_dd_pct, (peak - equity) / peak * 100.0 if peak > 0 else 0.0)
    return round(max_dd_r, 3), round(max_dd_pct, 1)


def _parse_cutoff(value: str | datetime) -> datetime:
    try:
        cutoff = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        raise ValueError("split starts must be ISO dates/timestamps (UTC)") from None
    if cutoff.tzinfo:
        cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None)
    return cutoff


def _segment_name(when: datetime, validation_start: datetime,
                  holdout_start: datetime) -> str:
    if when >= holdout_start:
        return "oos"
    if when >= validation_start:
        return "validation"
    return "train"


def _segment_plans(plans: list[SignalPlan], validation_start: datetime,
                   holdout_start: datetime) -> dict[str, list[SignalPlan]]:
    out: dict[str, list[SignalPlan]] = {"train": [], "validation": [], "oos": []}
    for plan in plans:
        when = datetime.fromisoformat(plan.time)
        out[_segment_name(when, validation_start, holdout_start)].append(plan)
    return out


def _report_segment(name: str, result: SegmentResult) -> tuple[V.EdgeReport, V.SplitReport]:
    rs = [t.r for t in result.trades]
    edge = V.edge_report(rs)
    split = V.split_sample(rs)
    dd_r, dd_pct = drawdown_stats(rs)
    print(f"\n{name}: {len(result.plans)} valid signals -> {len(rs)} closed trades")
    if edge.expectancy_r is None:
        print("  No estimate: no closed trades.")
    else:
        print(f"  net expectancy  {edge.expectancy_r:+.3f} R/trade")
        print(f"  95% CI          [{edge.ci95_r[0]:+.3f}, {edge.ci95_r[1]:+.3f}] R")
        print(f"  win rate        {edge.win_rate:.1%} "
              f"(95% interval {edge.win_rate_ci95[0]:.1%}-"
              f"{edge.win_rate_ci95[1]:.1%})")
        print(f"  profit factor   {edge.profit_factor}")
        print(f"  max drawdown    {dd_r:.2f}R ({dd_pct:.1f}% on normalized "
              "$100 start, $1 per R; not an account forecast)")
        print(f"  split sample    {split.verdict}")
        if len(rs) >= 2:
            print("  bootstrap       "
                  + V.bootstrap(rs, 100.0, iters=2000).summary().replace("\n", " | "))
    outcomes = dict(sorted(Counter(t.exit_reason for t in result.trades).items()))
    print("  exit outcomes  " + (str(outcomes) if outcomes else "none"))
    if result.skipped:
        print("  skipped        " + str(dict(sorted(result.skipped.items()))))
    return edge, split


def _funnel(events: list[dict]) -> str:
    states = Counter(e.get("state") for e in events)
    reject_reasons: Counter = Counter()
    for event in events:
        plan = event.get("plan") or {}
        for reason in plan.get("reject_reasons") or []:
            reject_reasons[reason] += 1
    lines = [
        "DETECTOR FUNNEL (whole file)",
        f"  candidates formed (eligible)  {sum(1 for e in events if e.get('eligible'))}",
        f"  formation-rejected            {sum(1 for e in events if not e.get('eligible'))}",
        f"  taps                          {sum(1 for e in events if e.get('tapped_at'))}",
        f"  confirmation candles          {sum(1 for e in events if e.get('confirmed_at'))}",
        f"  valid plans                   {states.get(lz.CONFIRMED, 0)}",
        "  terminal states               "
        + (", ".join(f"{k}={v}" for k, v in sorted(states.items())) or "none"),
    ]
    if reject_reasons:
        lines.append("  plan rejections               "
                     + "; ".join(f"{k} x{v}" for k, v in reject_reasons.most_common()))
    return "\n".join(lines)


def _collect(bars: list[dict], config: lz.LondonZoneConfig):
    def progress(done: int, total: int) -> None:
        print(f"  ... {done * 100 // total}% of {total} bars", file=sys.stderr)
    print("\nReplaying the London-zone detector bar by bar ...", file=sys.stderr)
    return lz.collect_events(bars, config, progress=progress)


def evaluate(bars: list[dict], provenance: str | None,
             validation_start: str | datetime, holdout_start: str | datetime,
             config: lz.LondonZoneConfig | None = None,
             market_slip: float = DEFAULT_MARKET_SLIP,
             stop_slip: float = DEFAULT_STOP_SLIP,
             max_hold: int = MAX_HOLD_BARS) -> bool:
    """Screen on predeclared chronological train / validation / OOS splits."""
    cfg = config or lz.LondonZoneConfig()
    val_cutoff = _parse_cutoff(validation_start)
    oos_cutoff = _parse_cutoff(holdout_start)
    if val_cutoff >= oos_cutoff:
        raise ValueError("validation start must be before holdout start")
    if not provenance or not provenance.strip():
        print("FATAL: describe the source and export; provenance is not "
              "independently authenticated.")
        return False
    first_val = next((i for i, b in enumerate(bars) if b["time"] >= val_cutoff),
                     len(bars))
    first_oos = next((i for i, b in enumerate(bars) if b["time"] >= oos_cutoff),
                     len(bars))
    if first_val == 0 or first_oos <= first_val or first_oos >= len(bars):
        print("FATAL: split starts must leave train, validation and holdout bars.")
        return False
    audit = V.audit_bars(bars, provenance=provenance, expected_interval_min=5)
    seg_bars = {"train": bars[:first_val],
                "validation": bars[first_val:first_oos],
                "oos": bars[first_oos:]}
    audits = {name: V.audit_bars(rows, provenance=provenance,
                                 expected_interval_min=5)
              for name, rows in seg_bars.items()}
    print("FULL DATA AUDIT (provenance is user-supplied, not independently "
          "authenticated)")
    print(audit.summary())
    print(f"\nPREDECLARED SPLITS (UTC): validation {val_cutoff.isoformat()} · "
          f"out-of-sample {oos_cutoff.isoformat()}")
    for name in ("train", "validation", "oos"):
        print(f"\n{name.upper()} SEGMENT")
        print(audits[name].summary())
    if any(float(b["spread"]) <= 0 for b in bars):
        print("\nFATAL: at least one bar has no observed spread; refusing "
              "performance estimates. The bundled GOLD_M5.csv fixture is one "
              "of these files.")
        return False

    events = _collect(bars, cfg)
    print("\n" + _funnel(events))
    plans = plans_from_events(events)
    grouped = _segment_plans(plans, val_cutoff, oos_cutoff)
    results: dict[str, SegmentResult] = {}
    for name in ("train", "validation", "oos"):
        trades, skipped = resolve(grouped[name], bars, config=cfg,
                                  market_slip=market_slip, stop_slip=stop_slip,
                                  max_hold=max_hold)
        results[name] = SegmentResult(name, trades, skipped, grouped[name])
    edges: dict[str, V.EdgeReport] = {}
    splits: dict[str, V.SplitReport] = {}
    for name in ("train", "validation", "oos"):
        edges[name], splits[name] = _report_segment(
            f"{name.upper()} · BASE COSTS", results[name])
    stress_trades, stress_skipped = resolve(
        grouped["oos"], bars, config=cfg, market_slip=market_slip,
        stop_slip=stop_slip, spread_multiplier=2.0, max_hold=max_hold)
    stress_edge, _ = _report_segment(
        "OOS · 2x COST STRESS",
        SegmentResult("oos-stress", stress_trades, stress_skipped, grouped["oos"]))

    reasons: list[str] = []
    if not audit.trustworthy or not all(a.trustworthy for a in audits.values()):
        reasons.append("data provenance missing or data audit fatal")
    if audit.zero_volume_bars:
        reasons.append(f"{audit.zero_volume_bars} zero-volume bars make the "
                       "volume rules untrustworthy")
    if audit.weekend_bars:
        reasons.append(f"{audit.weekend_bars} weekend bars indicate invalid "
                       "market timestamps")
    if audits["train"].days < MIN_TRAIN_DAYS:
        reasons.append(f"need at least {MIN_TRAIN_DAYS} train days; "
                       f"have {audits['train'].days}")
    if audits["validation"].days < MIN_VALIDATION_DAYS:
        reasons.append(f"need at least {MIN_VALIDATION_DAYS} validation days; "
                       f"have {audits['validation'].days}")
    if audits["oos"].days < MIN_OOS_DAYS:
        reasons.append(f"need at least {MIN_OOS_DAYS} out-of-sample days; "
                       f"have {audits['oos'].days}")
    if len(results["validation"].trades) < MIN_VALIDATION_TRADES:
        reasons.append(f"need at least {MIN_VALIDATION_TRADES} validation "
                       f"trades; have {len(results['validation'].trades)}")
    if len(results["oos"].trades) < MIN_OOS_TRADES:
        reasons.append(f"need at least {MIN_OOS_TRADES} closed OOS trades; "
                       f"have {len(results['oos'].trades)}")
    half = len(results["oos"].trades) // 2
    if half < MIN_OOS_HALF_TRADES:
        reasons.append(f"each chronological OOS half needs "
                       f"{MIN_OOS_HALF_TRADES} trades; have {half}")
    val_edge = edges["validation"]
    if val_edge.expectancy_r is None or val_edge.expectancy_r <= 0:
        reasons.append("validation expectancy is not positive")
    oos_edge = edges["oos"]
    if oos_edge.ci95_r is None or oos_edge.ci95_r[0] <= 0:
        reasons.append("OOS expectancy 95% CI does not clear zero")
    oos_split = splits["oos"]
    if oos_split.first.expectancy_r is None or oos_split.second.expectancy_r is None \
            or oos_split.first.expectancy_r <= 0 \
            or oos_split.second.expectancy_r <= 0:
        reasons.append("chronological OOS halves are not both positive")
    if stress_edge.ci95_r is None or stress_edge.ci95_r[0] <= 0:
        reasons.append("2x OOS cost-stress expectancy 95% CI does not clear zero")

    print("\nSCREENING VERDICT")
    print("  Limitations: M5 OHLC cannot reveal intrabar path, queue position "
          "or real fills; the detector is an approximation, not the promoter's "
          "method; a PASS would only justify paper forward-testing.")
    if reasons:
        print("  FAIL — not enough evidence to risk money")
        for reason in reasons:
            print("  - " + reason)
        return False
    print("  PASS — screening gates only; a paper forward-test is still required")
    return True


def explore(bars: list[dict], provenance: str | None, *,
            config: lz.LondonZoneConfig | None = None,
            validation_start: str | datetime | None = None,
            holdout_start: str | datetime | None = None,
            market_slip: float = DEFAULT_MARKET_SLIP,
            stop_slip: float = DEFAULT_STOP_SLIP,
            max_hold: int = MAX_HOLD_BARS) -> bool:
    """Describe detector activity on the data that exists. Never a verdict."""
    cfg = config or lz.LondonZoneConfig()
    if not provenance or not provenance.strip():
        print("FATAL: describe the source and export; provenance is not "
              "independently authenticated.")
        return False
    if len(bars) < 300:
        print("FATAL: under 300 bars; there is nothing to describe.")
        return False
    audit = V.audit_bars(bars, provenance=provenance, expected_interval_min=5)
    span_days = (bars[-1]["time"] - bars[0]["time"]).total_seconds() / 86400.0
    print("EXPLORE MODE — DESCRIPTIVE ONLY, NOT EVIDENCE")
    print("  No verdict is possible in this mode and the CLI exits 1 regardless.")
    print("\nFULL DATA AUDIT (provenance is user-supplied, not independently "
          "authenticated)")
    print(audit.summary())
    print(f"\nrange {bars[0]['time'].isoformat()} -> "
          f"{bars[-1]['time'].isoformat()} UTC ({span_days:.1f} days)")
    priced = all(float(b["spread"]) > 0 for b in bars)
    if not priced:
        print("\nWARNING: this file has no observed spread on every bar, so "
              "no fill can be priced. Detector activity is reported; "
              "expectancy/costs are omitted entirely.")

    events = _collect(bars, cfg)
    print("\n" + _funnel(events))
    plans = plans_from_events(events)
    if plans and priced:
        if validation_start is not None and holdout_start is not None:
            val_cutoff = _parse_cutoff(validation_start)
            oos_cutoff = _parse_cutoff(holdout_start)
            grouped = _segment_plans(plans, val_cutoff, oos_cutoff)
        else:
            # Descriptive chronological thirds of the available range only.
            start_t, end_t = bars[0]["time"], bars[-1]["time"]
            third = (end_t - start_t) / 3
            grouped = _segment_plans(plans, start_t + third, start_t + 2 * third)
            print("\n(no split starts supplied: segments below are descriptive "
                  "chronological thirds, not a train/validation/OOS screen)")
        for name in ("train", "validation", "oos"):
            trades, skipped = resolve(grouped[name], bars, config=cfg,
                                      market_slip=market_slip,
                                      stop_slip=stop_slip, max_hold=max_hold)
            _report_segment(f"EXPLORE {name.upper()} · BASE COSTS",
                            SegmentResult(name, trades, skipped, grouped[name]))
    elif not priced:
        print(f"\n{len(plans)} valid plan(s) printed, but pricing was omitted "
              "because the file lacks observed spread."
              if plans else "\nNo valid plan was printed, so there is nothing "
                            "to price at all.")
    print("\nNOT A RESULT")
    print(f"  - the verdict screen needs >= {MIN_TRAIN_DAYS} train days, "
          f">= {MIN_VALIDATION_DAYS} validation days and >= {MIN_OOS_DAYS} "
          "OOS days with observed spreads and sufficient trades")
    print("  - keep capturing, predeclare split starts, then run without "
          "--explore for a verdict that is allowed to mean something")
    return False


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.london_zone_eval")
    ap.add_argument("--csv", required=True,
                    help="canonical GOLD M5 broker export with observed spread")
    ap.add_argument("--provenance", required=True,
                    help="broker, symbol, account/feed, date range, export date")
    ap.add_argument("--validation-start",
                    help="predeclared validation start (UTC date/timestamp); "
                         "required unless --explore")
    ap.add_argument("--holdout-start",
                    help="predeclared out-of-sample start (UTC); required "
                         "unless --explore")
    ap.add_argument("--explore", action="store_true",
                    help="describe detector activity; always exits 1")
    ap.add_argument("--session-start", help="London session start HH:MM (default 08:00)")
    ap.add_argument("--session-end", help="London session end HH:MM (default 17:00)")
    ap.add_argument("--market-slip", type=float, default=DEFAULT_MARKET_SLIP,
                    help="adverse slippage per market fill in $ (default 0.05)")
    ap.add_argument("--stop-slip", type=float, default=DEFAULT_STOP_SLIP,
                    help="adverse slippage per stop fill in $ (default 0.10)")
    ap.add_argument("--max-hold", type=int, default=MAX_HOLD_BARS,
                    help=f"max bars held (default {MAX_HOLD_BARS})")
    args = ap.parse_args()
    if not args.explore and not (args.validation_start and args.holdout_start):
        print("Invalid evaluation settings: --validation-start and "
              "--holdout-start are required unless --explore", file=sys.stderr)
        raise SystemExit(2)
    config = lz.LondonZoneConfig()
    if args.session_start or args.session_end:
        start = lz.parse_hhmm(args.session_start) \
            if args.session_start else config.session_start_minute
        end = lz.parse_hhmm(args.session_end) \
            if args.session_end else config.session_end_minute
        if start is None or end is None:
            print("Invalid evaluation settings: session bounds must be HH:MM",
                  file=sys.stderr)
            raise SystemExit(2)
        try:
            config = lz.LondonZoneConfig(session_start_minute=start,
                                         session_end_minute=end)
        except ValueError as exc:
            print(f"Invalid evaluation settings: {exc}", file=sys.stderr)
            raise SystemExit(2)
    try:
        bars = load_research_bars(args.csv, require_spread=not args.explore)
    except (OSError, ValueError) as exc:
        print(f"Cannot evaluate data: {exc}", file=sys.stderr)
        raise SystemExit(2)
    try:
        if args.explore:
            passed = explore(bars, args.provenance, config=config,
                             validation_start=args.validation_start,
                             holdout_start=args.holdout_start,
                             market_slip=args.market_slip,
                             stop_slip=args.stop_slip, max_hold=args.max_hold)
        else:
            passed = evaluate(bars, args.provenance, args.validation_start,
                              args.holdout_start, config=config,
                              market_slip=args.market_slip,
                              stop_slip=args.stop_slip, max_hold=args.max_hold)
    except ValueError as exc:
        print(f"Invalid evaluation settings: {exc}", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
