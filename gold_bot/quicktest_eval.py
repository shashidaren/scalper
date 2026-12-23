"""python -m gold_bot.quicktest_eval --csv ... --provenance "..." --explore

Does the quick-test panel's "all ingredients present" state actually pay,
on dummy money, after spread costs?

Built for the screen-reaction quick-trade idea behind the `/chart`
Quick-test timing panel: a sweep side-context (potential buy-/sell-side),
a consensus majority agreeing with it, the timing gate's technical checks
passed, and liquidity risk not HIGH — all at once, on a closed M5 bar.

How it stays honest:

* **The panel is the panel.** Ingredients are recomputed with the live
  modules (`structure.read`, `consensus.analyze`/`entry_timing`,
  `liquidity.evaluate`) on the same rolling window the server uses, with
  the quote synthesised from the bar's own recorded spread (close ± half).
  No bespoke research detector, and no parameter is tuned on any holdout.
* **Closed bars only, next-open fill.** Bar *i* decides; the earliest
  honest fill is bar *i+1*'s open for half the spread plus adverse
  slippage. This simulates the *confirmed* (post-close) version of the
  idea. It cannot simulate reacting to a live intrabar wick — nothing in
  M5 OHLC data can — so a screen-watcher's edge, if any, is untested here.
* **Predeclared quick exits.** Stop beyond the sweep wick extreme
  (+0.10×ATR buffer), target +1R, time exit after 6 bars (30 min),
  stop-first on ambiguous bars, one position at a time. Stops whose
  distance falls outside 0.20–3.0×ATR are skipped, not rescued.
* **Costs are charged, not inherited**, and a 2× spread/slip stress run
  must also clear zero for a pass. Dummy-money translation is fixed-risk
  (default $2/trade on a $200 dummy balance, no compounding) and is
  reported in R first — dollars are just R × risk.
* **Predeclared holdout + sample gates** mirroring `choch_eval`
  (20d warm-up, 20d holdout, ≥30 trades, both halves positive, CI > 0).
  The timing-ready ingredient makes signals rare, so failing the sample
  gate is the expected honest outcome until a long captured file exists.

Exit code 0 = screening gates pass (paper forward-test still required),
1 = fail / explore, 2 = bad input. ``--explore`` describes what the
conditions printed on the range that exists (never a verdict, always
exits 1); on a file with no observed spread it reports detector activity
only and omits every priced number, exactly like `choch_eval --explore`.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import consensus, engine, liquidity, structure, validate as V
from .consensus_eval import (DEFAULT_MARKET_SLIP, DEFAULT_STOP_SLIP,
                             _entry_fill, _exit_fill, _exit_on_bar,
                             load_research_bars)

MIN_TRAIN_DAYS = 20
MIN_HOLDOUT_DAYS = 20
MIN_CLOSED_TRADES = 30
MIN_HALF_TRADES = 15
HISTORY_BARS = 1500          # live signals read consensus.SIGNAL_BARS (1,200)
MAX_HOLD_BARS = 6            # 30 minutes: a quick scalp that has not worked by then is over
TARGET_R = 1.0
STOP_BUFFER_ATR = 0.10       # stop sits this far beyond the sweep wick extreme
MIN_RISK_ATR = 0.20
MAX_RISK_ATR = 3.0
SWEEP_WINDOW_MIN = 15        # panel's "recent sweep" window, in minutes since its bar closed
DEFAULT_BALANCE = 200.0      # dummy funds, for the $ translation only
DEFAULT_RISK_USD = 2.0       # 1% of the dummy balance, fixed per trade


@dataclass(frozen=True)
class Plan:
    """One rising-edge "all ingredients present" bar, with frozen levels."""

    index: int
    time: str
    side: str                # long (buy-side sweep) / short (sell-side sweep)
    sweep_level: float
    sweep_extreme: float
    atr: float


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


@dataclass
class RunResult:
    trades: list[TradeResult]
    plans: list[Plan]
    stats: dict[str, int]
    skipped: dict[str, int]


def panel_ingredients(liq_model: dict | None, result: dict | None,
                      timing: dict | None, *, sweep_age_min: float | None) -> tuple[bool, str | None]:
    """The panel's five ingredients as a pure predicate. Returns (present, side).

    Mirrors JS `quickTestModel.checks`: fresh feed, liquidity risk not HIGH,
    a recent sweep (≤15 min since its bar closed), a consensus majority
    agreeing with the sweep side, and timing technical checks passed.
    """
    if not liq_model or not liq_model.get("fresh") or liq_model.get("level") in (None, "withheld", "high"):
        return False, None
    sweeps = liq_model.get("sweeps") or []
    if not sweeps or sweep_age_min is None or not -1 <= sweep_age_min <= SWEEP_WINDOW_MIN:
        return False, None
    latest = sweeps[-1]
    side = {"sweep_low": "long", "sweep_high": "short"}.get(latest.get("kind"))
    vote = {"long": "BUY", "short": "SELL"}.get(side or "")
    if side is None or not result or result.get("indication") != vote:
        return False, None
    votes = result.get("buy_votes") if vote == "BUY" else result.get("sell_votes")
    if not isinstance(votes, (int, float)) or votes < 4:
        return False, None
    if not timing or timing.get("technical_checks_passed") is not True:
        return False, None
    return True, side


def _synthetic_status(bar: dict) -> dict:
    half = float(bar.get("spread") or 0.0) / 2
    close = float(bar["close"])
    quote_time = (bar["time"] + timedelta(minutes=5)).isoformat()
    status = {"bid": close - half, "ask": close + half, "point_size": 0.01,
              "quote_time_utc": quote_time, "active": True, "connected": True,
              "quote_fresh": True, "market_data_stale": False}
    return status


def _ingredients_at(window_bars: list[dict], local: int, bar: dict,
                    structure_result: dict) -> tuple[bool, str | None, int, float | None, dict | None]:
    """(present, side, funnel_stage, atr, latest_sweep) for one closed bar.

    funnel_stage counts gates passed in order: 1 recent sweep, 2 consensus
    agrees, 3 timing ready, 4 liquidity not HIGH (present). Stages 1–3 are
    counted even when stage 4 blocks, so an unpriced explore file still
    shows how far the conditions got.
    """
    sweeps = (structure_result or {}).get("sweeps") or []
    if not (structure_result or {}).get("ready") or not sweeps:
        return False, None, 0, None, None
    latest = sweeps[-1]
    try:
        sweep_open = datetime.fromisoformat(str(latest["time"]))
    except (KeyError, ValueError):
        return False, None, 0, None, None
    age_min = (bar["time"] - sweep_open).total_seconds() / 60.0
    if not -1 <= age_min <= SWEEP_WINDOW_MIN:
        return False, None, 0, None, None
    status = _synthetic_status(bar)
    result = consensus.analyze(window_bars, local, quote=status)
    if not result.get("ready"):
        return False, None, 1, None, latest
    side = {"sweep_low": "long", "sweep_high": "short"}.get(latest.get("kind"))
    vote = {"long": "BUY", "short": "SELL"}.get(side or "")
    votes = result.get("buy_votes") if vote == "BUY" else result.get("sell_votes")
    if side is None or result.get("indication") != vote or not isinstance(votes, (int, float)) or votes < 4:
        return False, None, 1, result.get("atr"), latest
    timing = consensus.entry_timing(result, window_bars, status)
    if timing.get("technical_checks_passed") is not True:
        return False, None, 2, result.get("atr"), latest
    liq = liquidity.evaluate(window_bars, status, result=result,
                             structure_result=structure_result,
                             timing_status=str(timing.get("status") or ""))
    present, present_side = panel_ingredients(
        liq, result, timing, sweep_age_min=age_min)
    return present, present_side, (4 if present else 3), result.get("atr"), latest


def collect_signals(bars: list[dict], *, window: int = HISTORY_BARS,
                    progress=None) -> tuple[list[Plan], dict[str, int]]:
    """Replay bar by bar; return rising-edge all-present signals + funnel.

    Rising edge only: while the panel stays all-present across consecutive
    bars that is one setup, not three entries. A feed gap resets the edge,
    mirroring the live monitor's tracking resets.
    """
    stats: Counter[str] = Counter()
    plans: list[Plan] = []
    prev_present = False
    previous = None
    total = len(bars)
    report_every = max(1, total // 10)
    for i, bar in enumerate(bars):
        if progress is not None and total >= 500 and i and i % report_every == 0:
            progress(i, total)
        if previous is not None and bar["time"] - previous > timedelta(minutes=engine.GAP_MINUTES):
            prev_present = False
        previous = bar["time"]
        stats["bars"] += 1
        window_bars = bars[max(0, i - window + 1):i + 1]
        local = len(window_bars) - 1
        structure_result = structure.read(window_bars, local)
        present, side, stage, atr, latest = _ingredients_at(
            window_bars, local, bar, structure_result)
        for stage_no, key in ((1, "recent_sweep"), (2, "consensus_agrees"),
                              (3, "timing_ready"), (4, "all_present")):
            if stage >= stage_no:
                stats[key] += 1
        if present and not prev_present and side and latest and atr:
            try:
                level = float(latest["price"])
                extreme = float(latest["extreme"])
            except (KeyError, TypeError, ValueError):
                level = extreme = None
            if level is not None and extreme is not None:
                plans.append(Plan(index=i, time=bar["time"].isoformat(), side=side,
                                  sweep_level=level, sweep_extreme=extreme,
                                  atr=float(atr)))
        prev_present = present
    return plans, dict(stats)


def resolve(plans: list[Plan], bars: list[dict], *,
            market_slip: float = DEFAULT_MARKET_SLIP,
            stop_slip: float = DEFAULT_STOP_SLIP,
            spread_multiplier: float = 1.0,
            max_hold: int = MAX_HOLD_BARS) -> tuple[list[TradeResult], dict[str, int]]:
    """Resolve plans at next-bar open: stop beyond the wick, +1R target, time exit."""
    if market_slip < 0 or stop_slip < 0 or spread_multiplier < 1:
        raise ValueError("slippage must be non-negative and spread multiplier >= 1")
    trades: list[TradeResult] = []
    skipped: Counter[str] = Counter()
    busy_until = -1
    for plan in sorted(plans, key=lambda p: p.index):
        entry_i = plan.index + 1
        if entry_i <= busy_until:
            skipped["overlaps an open position"] += 1
            continue
        if entry_i >= len(bars):
            skipped["signal at end of data"] += 1
            continue
        entry_bar = bars[entry_i]
        if engine.weekend_blocked(entry_bar["time"]):
            skipped["weekend boundary"] += 1
            continue
        if entry_bar["time"] - bars[plan.index]["time"] > timedelta(minutes=engine.GAP_MINUTES):
            skipped["feed gap at the fill"] += 1
            continue
        entry = _entry_fill(entry_bar, plan.side, market_slip * spread_multiplier,
                            spread_multiplier)
        sign = 1 if plan.side == "long" else -1
        stop = plan.sweep_extreme - sign * STOP_BUFFER_ATR * plan.atr \
            if plan.side == "long" else plan.sweep_extreme + STOP_BUFFER_ATR * plan.atr
        risk = (entry - stop) if plan.side == "long" else (stop - entry)
        if risk <= 0:
            skipped["next-open gap invalidated plan"] += 1
            continue
        if not MIN_RISK_ATR * plan.atr <= risk <= MAX_RISK_ATR * plan.atr:
            skipped["stop distance out of scalp bounds"] += 1
            continue
        target = entry + sign * TARGET_R * risk
        position = {"side": plan.side, "entry": entry, "stop": stop,
                    "target": target, "risk": risk, "entry_i": entry_i}
        exit_info = None
        exit_i = entry_i
        last_i = min(len(bars) - 1, entry_i + max_hold - 1)
        for j in range(entry_i, last_i + 1):
            bar = bars[j]
            if j > entry_i and bar["time"] - bars[j - 1]["time"] > timedelta(minutes=engine.GAP_MINUTES):
                prior = bars[j - 1]
                exit_info = (_exit_fill(prior["close"], prior, plan.side,
                                        market_slip * spread_multiplier,
                                        spread_multiplier), "gap flat")
                exit_i = j - 1
                break
            if engine.weekend_blocked(bar["time"]):
                exit_info = (_exit_fill(bar["open"], bar, plan.side,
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
                exit_info = (_exit_fill(bar["close"], bar, plan.side,
                                        market_slip * spread_multiplier,
                                        spread_multiplier), "time exit")
                exit_i = j
                break
        if not exit_info:
            bar = bars[last_i]
            exit_info = (_exit_fill(bar["close"], bar, plan.side,
                                    market_slip * spread_multiplier,
                                    spread_multiplier), "end of data")
            exit_i = last_i
        exit_px, reason = exit_info
        pnl = exit_px - entry if plan.side == "long" else entry - exit_px
        trades.append(TradeResult(
            signal_time=plan.time, entry_time=entry_bar["time"].isoformat(),
            exit_time=bars[exit_i]["time"].isoformat(), side=plan.side,
            entry=entry, exit=exit_px, stop=stop, target=target,
            r=pnl / risk, exit_reason=reason,
            bars_held=exit_i - entry_i + 1))
        busy_until = exit_i
    return trades, dict(skipped)


def _holdout_plans(plans: list[Plan], cutoff: datetime) -> list[Plan]:
    return [p for p in plans if datetime.fromisoformat(p.time) >= cutoff]


def run(bars: list[dict], *, market_slip: float = DEFAULT_MARKET_SLIP,
        stop_slip: float = DEFAULT_STOP_SLIP, spread_multiplier: float = 1.0,
        max_hold: int = MAX_HOLD_BARS, from_time: datetime | None = None,
        progress=None, plans: list[Plan] | None = None,
        stats: dict[str, int] | None = None) -> RunResult:
    if plans is None:
        plans, stats = collect_signals(bars, progress=progress)
    if from_time is not None:
        cutoff = (from_time.astimezone(timezone.utc).replace(tzinfo=None)
                  if from_time.tzinfo else from_time)
        plans = _holdout_plans(plans, cutoff)
    trades, skipped = resolve(plans, bars, market_slip=market_slip,
                              stop_slip=stop_slip,
                              spread_multiplier=spread_multiplier,
                              max_hold=max_hold)
    return RunResult(trades, plans, stats or {}, skipped)


def _report(name: str, result: RunResult, *, balance: float,
            risk_usd: float) -> tuple[V.EdgeReport, V.SplitReport]:
    rs = [t.r for t in result.trades]
    edge = V.edge_report(rs)
    split = V.split_sample(rs)
    print(f"\n{name}: {len(rs)} closed trades from {len(result.plans)} signals")
    if edge.expectancy_r is None:
        print("  No estimate: no closed trades.")
    else:
        print(f"  net expectancy  {edge.expectancy_r:+.3f} R/trade")
        print(f"  95% CI          [{edge.ci95_r[0]:+.3f}, {edge.ci95_r[1]:+.3f}] R")
        print(f"  win rate        {edge.win_rate:.1%} "
              f"(95% interval {edge.win_rate_ci95[0]:.1%}–{edge.win_rate_ci95[1]:.1%})")
        print(f"  profit factor   {edge.profit_factor}")
        print(f"  split sample    {split.verdict}")
        dummy = sum(rs) * risk_usd
        print(f"  dummy funds     ${balance:,.2f} start, ${risk_usd:,.2f} fixed risk/trade "
              f"(no compounding) → ${balance + dummy:,.2f} end ({dummy:+,.2f})")
        if len(rs) >= 2:
            print("  bootstrap       "
                  + V.bootstrap(rs, 100.0, iters=2000).summary().replace("\n", " | "))
    outcomes = dict(sorted(Counter(t.exit_reason for t in result.trades).items()))
    print("  exit outcomes  " + (str(outcomes) if outcomes else "none"))
    return edge, split


def _funnel(stats: dict[str, int]) -> None:
    order = (("bars", "bars replayed"), ("recent_sweep", "recent sweep ≤15m"),
             ("consensus_agrees", "+ consensus majority agrees"),
             ("timing_ready", "+ timing technical checks pass"),
             ("all_present", "+ liquidity risk not HIGH (all-present bars)"))
    print("  " + " · ".join(f"{label} {stats.get(key, 0)}" for key, label in order))


def _cutoff(value: datetime | str) -> datetime:
    try:
        cutoff = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        raise ValueError("holdout start must be an ISO UTC date or timestamp") from None
    if cutoff.tzinfo:
        cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None)
    return cutoff


def evaluate(bars: list[dict], provenance: str | None,
             holdout_start: datetime | str,
             market_slip: float = DEFAULT_MARKET_SLIP,
             stop_slip: float = DEFAULT_STOP_SLIP,
             *, balance: float = DEFAULT_BALANCE,
             risk_usd: float = DEFAULT_RISK_USD) -> bool:
    """Screen the panel conditions on a predeclared chronological holdout."""
    cutoff = _cutoff(holdout_start)
    if not provenance or not provenance.strip():
        print("FATAL: describe the source and export; provenance is not "
              "independently authenticated.")
        return False
    audit = V.audit_bars(bars, provenance=provenance, expected_interval_min=5)
    first_oos = next((i for i, b in enumerate(bars) if b["time"] >= cutoff), len(bars))
    if first_oos == 0 or first_oos >= len(bars):
        print("FATAL: holdout start must leave both prior history and holdout bars.")
        return False
    oos_bars = bars[first_oos:]
    oos_audit = V.audit_bars(oos_bars, provenance=provenance, expected_interval_min=5)
    train_days = (bars[first_oos - 1]["time"] - bars[0]["time"]).days
    print("FULL DATA AUDIT (provenance is user-supplied, not independently authenticated)")
    print(audit.summary())
    print(f"\nPREDECLARED HOLDOUT: {cutoff.isoformat()} UTC")
    print(f"  first available holdout bar {bars[first_oos]['time'].isoformat()} UTC")
    print(f"  preceding history {train_days} calendar days")
    print(oos_audit.summary())
    if any(b["spread"] <= 0 for b in bars):
        print("FATAL: at least one bar has no observed spread; refusing performance "
              "estimates. The bundled GOLD_M5.csv fixture is one of these files.")
        return False

    def progress(done: int, total: int) -> None:
        print(f"  ... {done * 100 // total}% of {total} bars", file=sys.stderr)

    print("\nReplaying the live ingredients bar by bar ...", file=sys.stderr)
    plans, stats = collect_signals(bars, progress=progress)
    base = run(bars, market_slip=market_slip, stop_slip=stop_slip,
               from_time=cutoff, plans=plans, stats=stats)
    print("\nINGREDIENT FUNNEL (whole file)")
    _funnel(stats)
    edge, split = _report("HOLDOUT · BASE COSTS (dummy funds)", base,
                          balance=balance, risk_usd=risk_usd)
    print("\nSKIPPED SIGNALS (base costs): "
          + (str(dict(sorted(base.skipped.items()))) if base.skipped else "none"))
    stress = run(bars, market_slip=market_slip, stop_slip=stop_slip,
                 spread_multiplier=2.0, from_time=cutoff, plans=plans, stats=stats)
    stress_edge, _ = _report("HOLDOUT · 2x COST STRESS (dummy funds)", stress,
                             balance=balance, risk_usd=risk_usd)

    reasons = []
    if not audit.trustworthy or not oos_audit.trustworthy:
        reasons.append("data provenance missing or data audit fatal")
    if audit.zero_volume_bars:
        reasons.append(f"{audit.zero_volume_bars} zero-volume bars make the volume "
                       "rules untrustworthy")
    if audit.weekend_bars:
        reasons.append(f"{audit.weekend_bars} weekend bars indicate invalid market "
                       "timestamps")
    if train_days < MIN_TRAIN_DAYS:
        reasons.append(f"need at least {MIN_TRAIN_DAYS} days of history before the "
                       f"holdout; have {train_days}")
    if oos_audit.days < MIN_HOLDOUT_DAYS:
        reasons.append(f"need at least {MIN_HOLDOUT_DAYS} holdout days; have {oos_audit.days}")
    if len(base.trades) < MIN_CLOSED_TRADES:
        reasons.append(f"need at least {MIN_CLOSED_TRADES} closed trades; "
                       f"have {len(base.trades)} (the timing-ready ingredient is rare)")
    half = len(base.trades) // 2
    if half < MIN_HALF_TRADES:
        reasons.append(f"each chronological holdout half needs {MIN_HALF_TRADES} "
                       f"trades; have {half}")
    if edge.ci95_r is None or edge.ci95_r[0] <= 0:
        reasons.append("holdout expectancy 95% CI does not clear zero")
    if (split.first.expectancy_r is None or split.second.expectancy_r is None
            or split.first.expectancy_r <= 0 or split.second.expectancy_r <= 0):
        reasons.append("chronological holdout halves are not both positive")
    if stress_edge.ci95_r is None or stress_edge.ci95_r[0] <= 0:
        reasons.append("2x holdout cost-stress expectancy 95% CI does not clear zero")

    print("\nSCREENING VERDICT")
    if reasons:
        print("  FAIL — not enough evidence to risk money")
        for reason in reasons:
            print("  - " + reason)
        return False
    print("  PASS — screening gates only; a paper forward-test is still required")
    return True


def explore(bars: list[dict], provenance: str | None, *,
            market_slip: float = DEFAULT_MARKET_SLIP,
            stop_slip: float = DEFAULT_STOP_SLIP,
            balance: float = DEFAULT_BALANCE,
            risk_usd: float = DEFAULT_RISK_USD) -> bool:
    """Describe what the conditions printed on the data that exists. Never a verdict."""
    if not provenance or not provenance.strip():
        print("FATAL: describe the source and export; provenance is not "
              "independently authenticated.")
        return False
    if len(bars) < 300:
        print("FATAL: under 300 bars; there is nothing to describe.")
        return False
    audit = V.audit_bars(bars, provenance=provenance, expected_interval_min=5)
    span = (bars[-1]["time"] - bars[0]["time"]).total_seconds() / 86400.0
    print("EXPLORE MODE — DESCRIPTIVE ONLY, NOT EVIDENCE")
    print("  No holdout, no predeclaration, no verdict. These numbers describe")
    print("  this exact range/on this exact file; the CLI exits 1 regardless.")
    print("\nFULL DATA AUDIT (provenance is user-supplied, not independently authenticated)")
    print(audit.summary())
    print(f"\nrange {bars[0]['time'].isoformat()} → {bars[-1]['time'].isoformat()} UTC "
          f"({span:.1f} days)")
    priced = all(b["spread"] > 0 for b in bars)
    if not priced:
        print("\nWARNING: this file has no observed spread, so no fill can be priced "
              "honestly — dummy-fund P&L is omitted entirely, exactly as in")
        print("  choch_eval --explore. Ingredient activity is still reported.")
        print("  Use a tick-derived canonical file (data/GOLD_M5_TICKS.csv from")
        print("  tick_import, or research_capture output) to price the dummy run.")

    def progress(done: int, total: int) -> None:
        print(f"  ... {done * 100 // total}% of {total} bars", file=sys.stderr)

    print("\nReplaying the live ingredients bar by bar ...", file=sys.stderr)
    plans, stats = collect_signals(bars, progress=progress)
    print("\nINGREDIENT FUNNEL")
    _funnel(stats)
    print(f"  rising-edge all-present signals: {len(plans)}")
    if priced and plans:
        result = run(bars, market_slip=market_slip, stop_slip=stop_slip,
                     plans=plans, stats=stats)
        _report("EXPLORE · BASE COSTS (dummy funds)", result,
                balance=balance, risk_usd=risk_usd)
        print("\nSKIPPED SIGNALS: "
              + (str(dict(sorted(result.skipped.items()))) if result.skipped else "none"))
        stress = run(bars, market_slip=market_slip, stop_slip=stop_slip,
                     spread_multiplier=2.0, plans=plans, stats=stats)
        _report("EXPLORE · 2x COST STRESS (dummy funds)", stress,
                balance=balance, risk_usd=risk_usd)
    elif not priced:
        print("\nNo dummy-fund P&L is quoted for an unpriced file (see warning above).")

    print("\nNOT A RESULT")
    if span < MIN_TRAIN_DAYS + MIN_HOLDOUT_DAYS:
        print(f"  - the range is {span:.1f} days; the screen needs "
              f"{MIN_TRAIN_DAYS + MIN_HOLDOUT_DAYS}+ days (warm-up + holdout)")
    print("  - this simulates the closed-bar confirmed version only; a live")
    print("    screen reaction inside the bar cannot be replayed from M5 OHLC")
    print("  - keep capturing tick-derived bars, predeclare a holdout date, then")
    print("    run without --explore for a verdict that is allowed to mean something")
    return False


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.quicktest_eval")
    ap.add_argument("--csv", required=True,
                    help="canonical GOLD M5 export with an observed spread on every row")
    ap.add_argument("--provenance", required=True,
                    help="broker, symbol, account/feed, date range and export date")
    ap.add_argument("--holdout-start",
                    help="predeclared OOS start date/time in UTC (required unless --explore)")
    ap.add_argument("--explore", action="store_true",
                    help="describe what the conditions printed; never a verdict, exits 1")
    ap.add_argument("--market-slip", type=float, default=DEFAULT_MARKET_SLIP,
                    help="adverse price slippage per market fill, in USD (default: 0.05)")
    ap.add_argument("--stop-slip", type=float, default=DEFAULT_STOP_SLIP,
                    help="adverse price slippage per stop fill, in USD (default: 0.10)")
    ap.add_argument("--balance", type=float, default=DEFAULT_BALANCE,
                    help="dummy starting balance for the $ translation (default: 200)")
    ap.add_argument("--risk-usd", type=float, default=DEFAULT_RISK_USD,
                    help="fixed dummy risk per trade in USD (default: 2, i.e. 1%% of 200)")
    a = ap.parse_args()
    if a.balance <= 0 or a.risk_usd <= 0:
        print("Invalid evaluation settings: --balance and --risk-usd must be positive",
              file=sys.stderr)
        raise SystemExit(2)
    if not a.explore and not a.holdout_start:
        print("Invalid evaluation settings: --holdout-start is required unless "
              "--explore is given", file=sys.stderr)
        raise SystemExit(2)
    try:
        bars = load_research_bars(a.csv, require_spread=not a.explore)
    except (OSError, ValueError) as exc:
        print(f"Cannot evaluate data: {exc}", file=sys.stderr)
        raise SystemExit(2)
    try:
        if a.explore:
            passed = explore(bars, a.provenance, market_slip=a.market_slip,
                             stop_slip=a.stop_slip, balance=a.balance,
                             risk_usd=a.risk_usd)
        else:
            passed = evaluate(bars, a.provenance, a.holdout_start,
                              a.market_slip, a.stop_slip,
                              balance=a.balance, risk_usd=a.risk_usd)
    except ValueError as exc:
        print(f"Invalid evaluation settings: {exc}", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
