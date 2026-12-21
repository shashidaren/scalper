"""python -m gold_bot.choch_eval --csv ... --provenance "..." --holdout-start 2026-01-01

Does the CHoCH reversal lifecycle actually pay for itself?

This is the evidence half of the CHoCH-reversal work (PR G in
``docs/choch-reversal-plan.md``). The detector, the dashboard card and the
Telegram contract all shipped first; none of them prove the setup is worth
watching. This harness answers the only question that matters — *if you had
taken every retest the state machine printed, with costs charged, would the
expectancy clear zero on a holdout you did not choose after seeing the results?*

How it stays honest:

* **Predeclared holdout.** ``--holdout-start`` is required and is applied before
  anything is printed. Nothing here tunes a parameter on the holdout.
* **The machine is the machine.** Every bar is passed to
  ``choch.evaluate()`` exactly as ``live_alerts`` does, on a rolling window of
  the same size the live server holds (1,500 M5 bars) and with the same
  reset-on-gap rule. No bespoke "research" detector.
* **Closed bars only.** Bar *i* decides; the fill is bar *i+1*'s open, never
  the bar that produced the signal.
* **Costs are charged, not inherited.** Half the observed spread plus adverse
  slippage on entry, spread plus stop slippage on exit, and stop-first
  resolution when a bar touches both levels. A 2× cost stress run must also
  clear zero.
* **One position at a time**, so overlapping plans cannot inflate the sample.
* **No order path.** Nothing here talks to the bridge, and the bridge stays
  read-only; this is a report.

Exit code is 0 when the evidence passes, 1 when it does not, 2 for bad input —
so it can gate a deploy, exactly like ``consensus_eval``.

``--explore`` describes what the detector printed on whatever range you have
(useful while a capture is still short of the 20+20 day gate). It prints the same
report under a banner saying it is not evidence, and always exits 1.

Runtime: the replay is ~30 ms per M5 bar with the default 1,500-bar window
(the cost is the same per-bar work the live server does), so a 2-month export
takes a few minutes and a 6-month one closer to twenty. ``--window`` trades
fidelity for speed if you are only interested in whether the detector fires at
all; the holdout verdict should always be produced at the default.

Honest limitation: OHLC bars cannot reveal intrabar path, queue position or
your broker's actual fills. A PASS here is a licence to paper-forward-test, not
a promise that the setup works.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import choch, engine, poi, validate as V
from .consensus_eval import (DEFAULT_MARKET_SLIP, DEFAULT_STOP_SLIP,
                             _entry_fill, _exit_fill, _exit_on_bar,
                             load_research_bars)

# Predeclared before any data was inspected. They are deliberately conservative:
# a 20-day M5 holdout is ~5,700 bars, which is the smallest sample in which a
# dozen retests could plausibly mean anything.
MIN_HOLDOUT_DAYS = 20
MIN_CLOSED_TRADES = 30
MIN_HALF_TRADES = 15
MAX_HOLD_BARS = 48          # 4 hours on M5; a reversal that has not worked by then is dead
HISTORY_BARS = 1500         # the live server's own cap, so the replay matches the card


@dataclass(frozen=True)
class Plan:
    """One retest the state machine printed, with its frozen levels."""

    index: int
    time: str
    side: str
    stop: float
    target: float
    poi_id: str | None
    tf: str | None
    kind: str | None
    alertable: bool
    best_r: float | None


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
    alertable: bool
    poi_id: str | None


@dataclass
class RunResult:
    trades: list[TradeResult]
    plans: list[Plan]
    stats: dict[str, int]
    skipped: dict[str, int]


def _blank_stats() -> Counter:
    return Counter({"touch": 0, "sweeps": 0, "confirmed": 0, "retests": 0,
                    "invalidated": 0, "expired": 0, "gap resets": 0})


CHECK_KEYS = ("location", "right_level", "body_close", "displacement")


def _death(setup: dict, index: int, bar_time, state: str, reason: str,
           checks: dict, armed_at: int | None) -> dict:
    poi = setup.get("poi") or {}
    return {"index": index, "time": bar_time.isoformat(), "state": state,
            "reason": reason, "poi_id": poi.get("id"), "tf": poi.get("tf"),
            "kind": poi.get("kind"), "side": setup.get("side"),
            "checks": dict(checks),
            "bars": (index - armed_at) if armed_at is not None else None}


def collect_plans(bars: list[dict], *, window: int = HISTORY_BARS,
                  min_r: float = choch.MIN_R,
                  displacement: float = choch.DISPLACEMENT_STRONG,
                  poi_provider=None, progress=None,
                  explain: bool = False) -> tuple[list[Plan], dict[str, int], list[dict]]:
    """Replay the live loop bar by bar; return every retest it printed.

    `poi_provider` exists so tests can supply a fixed POI snapshot; production
    passes `poi.build`, which is what `live_alerts` uses.

    `explain` additionally returns one record per lifecycle that ended without a
    retest, carrying which of the four checks ever passed. Without it, a run that
    printed nothing is indistinguishable from a run that was never armed, and
    that ambiguity is what makes a "0 confirmations" result hard to trust.

    The loop is deliberately the live one, minus `ChochObserver`'s
    "same index never evaluates twice" guard: a rolling window keeps the array
    length constant, so index-based de-duplication would freeze the replay.
    """
    provider = poi_provider or poi.build
    stats = _blank_stats()
    plans: list[Plan] = []
    deaths: list[dict] = []
    seen: set[str] = set()
    setup = None
    burned: set[str] = set()
    previous = None
    armed_at: int | None = None
    checks_seen = dict.fromkeys(CHECK_KEYS, False)
    total = len(bars)
    report_every = max(1, total // 10)
    for i, bar in enumerate(bars):
        if progress is not None and total >= 500 and i and i % report_every == 0:
            progress(i, total)
        if previous is not None and bar["time"] - previous > timedelta(minutes=engine.GAP_MINUTES):
            # The live monitor drops its lifecycle on a feed gap rather than
            # pretending the missing bars were observed.
            if setup is not None:
                stats["gap resets"] += 1
                if explain:
                    deaths.append(_death(setup, i, bar["time"], "GAP", "feed gap", checks_seen, armed_at))
            setup = None
            armed_at = None
        previous = bar["time"]
        window_bars = bars[max(0, i - window + 1):i + 1]
        local = len(window_bars) - 1
        result = choch.evaluate(window_bars, local, setup=setup,
                                poi_result=provider(window_bars, local),
                                exclude=frozenset(burned), min_r=min_r,
                                displacement=displacement)
        setup = result["setup"]
        status = result["status"]
        for name, passed in (status.get("checks") or {}).items():
            if passed and name in checks_seen:
                checks_seen[name] = True
        for step in result["transitions"]:
            event = step["event"]
            if event == choch.EVENT_POI:
                stats["touch"] += 1
                checks_seen = dict.fromkeys(CHECK_KEYS, False)
                armed_at = i
            elif event == choch.EVENT_SWEPT:
                stats["sweeps"] += 1
            elif event == choch.EVENT_CONFIRMED:
                stats["confirmed"] += 1
            elif event == choch.EVENT_INVALID:
                # expiry is reported through the same event, with its own state
                if step["state"] == choch.EXPIRED:
                    stats["expired"] += 1
                else:
                    stats["invalidated"] += 1
            elif event == choch.EVENT_RETEST:
                stats["retests"] += 1
                zone = status.get("entry_zone") or {}
                targets = status.get("targets") or []
                stop = (status.get("invalidation") or {}).get("price")
                poi_id = (status.get("poi") or {}).get("id")
                if not zone or not targets or stop is None:
                    continue
                key = f"{poi_id}|{bar['time'].isoformat()}"
                if key in seen:
                    continue
                seen.add(key)
                plans.append(Plan(
                    index=i, time=bar["time"].isoformat(),
                    side=status.get("side"), stop=float(stop),
                    target=float(targets[0]["price"]), poi_id=poi_id,
                    tf=(status.get("poi") or {}).get("tf"),
                    kind=(status.get("poi") or {}).get("kind"),
                    alertable=bool(status.get("alertable")),
                    best_r=status.get("best_r")))
        if setup is not None and setup["state"] in (choch.INVALIDATED, choch.EXPIRED):
            if explain:
                reason = next((step.get("reason") for step in result["transitions"]
                               if step["state"] == setup["state"]), None)
                deaths.append(_death(setup, i, bar["time"], setup["state"],
                                     reason or "lifecycle ended", checks_seen, armed_at))
            burned.add(setup["poi"]["id"])
            setup = None
            armed_at = None
    return plans, dict(stats), deaths


def resolve(plans: list[Plan], bars: list[dict], *,
            market_slip: float = DEFAULT_MARKET_SLIP,
            stop_slip: float = DEFAULT_STOP_SLIP,
            spread_multiplier: float = 1.0,
            max_hold: int = MAX_HOLD_BARS) -> tuple[list[TradeResult], dict[str, int]]:
    """Resolve plans into cost-adjusted R outcomes, one position at a time."""
    if market_slip < 0 or stop_slip < 0 or spread_multiplier < 1:
        raise ValueError("slippage must be non-negative and spread multiplier >= 1")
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
        if plan.side not in ("long", "short"):
            skipped["no directional side"] += 1
            continue
        entry_bar = bars[entry_i]
        if engine.weekend_blocked(entry_bar["time"]):
            skipped["weekend boundary"] += 1
            continue
        if (entry_bar["time"] - bars[plan.index]["time"]
                > timedelta(minutes=engine.GAP_MINUTES)):
            skipped["feed gap at the fill"] += 1
            continue
        entry = _entry_fill(entry_bar, plan.side, market_slip * spread_multiplier,
                            spread_multiplier)
        stop, target = plan.stop, plan.target
        risk = entry - stop if plan.side == "long" else stop - entry
        reward = target - entry if plan.side == "long" else entry - target
        if risk <= 0 or reward <= 0:
            skipped["next-open gap invalidated plan"] += 1
            continue
        position = {"side": plan.side, "entry": entry, "stop": stop,
                    "target": target, "risk": risk, "entry_i": entry_i}
        exit_info = None
        exit_i = entry_i
        last_i = min(len(bars) - 1, entry_i + max_hold - 1)
        for j in range(entry_i, last_i + 1):
            bar = bars[j]
            if (j > entry_i and bar["time"] - bars[j - 1]["time"]
                    > timedelta(minutes=engine.GAP_MINUTES)):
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
            r=pnl / risk, exit_reason=reason, bars_held=exit_i - entry_i + 1,
            alertable=plan.alertable, poi_id=plan.poi_id))
        busy_until = exit_i
    return trades, dict(skipped)


def _holdout_plans(plans: list[Plan], cutoff: datetime) -> list[Plan]:
    return [p for p in plans if datetime.fromisoformat(p.time) >= cutoff]


def run(bars: list[dict], *, window: int = HISTORY_BARS,
        market_slip: float = DEFAULT_MARKET_SLIP,
        stop_slip: float = DEFAULT_STOP_SLIP, spread_multiplier: float = 1.0,
        min_r: float = choch.MIN_R,
        displacement: float = choch.DISPLACEMENT_STRONG,
        from_time: datetime | None = None,
        poi_provider=None, progress=None,
        plans: list[Plan] | None = None) -> RunResult:
    """Collect every retest from `from_time`, then resolve them to R.

    Pass `plans` to resolve an already-collected list (the base and stressed
    runs must judge the *same* plans, and detecting twice is the expensive part).
    """
    stats: dict[str, int] = {}
    if plans is None:
        plans, stats, _ = collect_plans(bars, window=window, min_r=min_r,
                                       displacement=displacement,
                                       poi_provider=poi_provider,
                                       progress=progress)
    if from_time is not None:
        cutoff = (from_time.astimezone(timezone.utc).replace(tzinfo=None)
                  if from_time.tzinfo else from_time)
        plans = _holdout_plans(plans, cutoff)
    trades, skipped = resolve(plans, bars, market_slip=market_slip,
                              stop_slip=stop_slip,
                              spread_multiplier=spread_multiplier)
    return RunResult(trades, plans, stats, skipped)


def _report(name: str, result: RunResult) -> tuple[V.EdgeReport, V.SplitReport]:
    rs = [t.r for t in result.trades]
    edge = V.edge_report(rs)
    split = V.split_sample(rs)
    print(f"\n{name}: {len(rs)} closed trades from {len(result.plans)} retests")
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
            print("  bootstrap       "
                  + V.bootstrap(rs, 100.0, iters=2000).summary().replace("\n", " | "))
            print("                  normalized 1R=$1 / $100 start, IID resampling; "
                  "not an account forecast")
    outcomes = dict(sorted(Counter(t.exit_reason for t in result.trades).items()))
    print("  exit outcomes  " + (str(outcomes) if outcomes else "none"))
    return edge, split


def _report_deaths(deaths: list[dict]) -> None:
    """Which check stopped each lifecycle? A silent zero needs a reason."""
    if not deaths:
        print("  no lifecycle ended without a retest")
        return
    by_state: Counter = Counter(d["state"] for d in deaths)
    checks: Counter = Counter()
    for death in deaths:
        for name, passed in (death.get("checks") or {}).items():
            if passed:
                checks[name] += 1
    by_kind: Counter = Counter(f"{d.get('tf')} {d.get('kind')}" for d in deaths)
    print(f"\nWHY {sum(by_state.values())} LIFECYCLES ENDED WITHOUT A RETEST")
    print("  ended      " + " · ".join(f"{k} {v}" for k, v in sorted(by_state.items())))
    print("  armed on   " + " · ".join(f"{k} {v}" for k, v in by_kind.most_common(6)))
    if checks:
        print("  checks that ever passed: "
              + " · ".join(f"{k} {checks.get(k, 0)}/{sum(by_state.values())}"
                           for k in CHECK_KEYS))
    else:
        print("  no CHoCH candidate ever formed, so no check was ever evaluated")
    print("  Read this as: 'location' true but 'body close' false means the break "
          "was a wick, not a close.")


def _report_funnel(stats: dict, deaths: list[dict], span_days: float) -> None:
    """How rare is this setup, and how long until the gate is even reachable?

    The 30-retest gate is only meaningful if 30 retests can happen. This turns
    the observed funnel into a per-day rate so the answer is visible before
    months are spent waiting — with the arithmetic shown, because the estimate
    is an order of magnitude and nothing more.
    """
    lives = stats.get("touch", 0)
    if lives <= 0 or span_days <= 0:
        return
    checks: Counter = Counter()
    for death in deaths:
        for name, passed in (death.get("checks") or {}).items():
            if passed:
                checks[name] += 1
    per_day = lives / span_days
    confirmed = stats.get("confirmed", 0)
    retests = stats.get("retests", 0)
    print("\nSAMPLE BUDGET (planning only, from this range)")
    print(f"  lifecycles     {lives} over {span_days:.1f} days = {per_day:.1f}/day")
    print("  funnel         " + " → ".join(
        f"{name} {checks.get(name, 0)}/{lives}" for name in CHECK_KEYS))
    if retests:
        print(f"  observed       {confirmed} confirmed · {retests} retests = "
              f"{retests / span_days:.2f} retests/day")
        print(f"  at that rate   ~{MIN_CLOSED_TRADES / max(retests / span_days, 1e-9):.0f} "
              f"days of this market would reach the {MIN_CLOSED_TRADES}-retest gate")
        return
    join = 1.0
    for name in CHECK_KEYS:
        join *= checks.get(name, 0) / lives
    per_day_join = join * per_day
    print(f"  observed       {confirmed} confirmed · {retests} retests")
    print(f"  if the four checks were independent at these rates, a confirmation "
          f"would land on {join * 100:.1f}% of lifecycles")
    print(f"  that is {per_day_join:.2f} confirmations/day before the retest filter; "
          f"at ~0.85 holding (bundled fixture: 6/7), {per_day_join * 0.85:.2f} "
          f"retests/day")
    if per_day_join > 0:
        print(f"  so ~{MIN_CLOSED_TRADES} retests would take roughly "
              f"{MIN_CLOSED_TRADES / max(per_day_join * 0.85, 1e-9):.0f} days of "
              "continuous capture")
    else:
        print("  no check has ever passed here, so there is no rate to extrapolate")
    print("  Order of magnitude, not a forecast: this is "
          f"{span_days:.1f} days of one market. The independence assumption is "
          "wrong in both directions.")


def _report_alertable_slice(result: RunResult) -> None:
    """The pushed subset, reported as a post-hoc slice of the same trades."""
    pushed = [t for t in result.trades if t.alertable]
    print("\nALERTABLE SLICE (post-hoc; the R gate the Telegram contract uses)")
    edge = V.edge_report([t.r for t in pushed])
    if edge.expectancy_r is None:
        print(f"  {len(pushed)}/{len(result.trades)} trades would have been pushed; no estimate")
        return
    ci = edge.ci95_r
    print(f"  {len(pushed)}/{len(result.trades)} trades would have been pushed · "
          f"expectancy {edge.expectancy_r:+.3f}R (95% CI [{ci[0]:+.3f}, {ci[1]:+.3f}])")
    print("  Same trades, split by the alert gate the dashboard already applies —")
    print("  not a second backtest, and not evidence the gate adds edge.")


def evaluate(bars: list[dict], provenance: str | None,
             holdout_start: datetime | str,
             market_slip: float = DEFAULT_MARKET_SLIP,
             stop_slip: float = DEFAULT_STOP_SLIP,
             window: int = HISTORY_BARS) -> bool:
    """Screen the CHoCH lifecycle on a predeclared chronological holdout."""
    try:
        cutoff = (datetime.fromisoformat(holdout_start)
                  if isinstance(holdout_start, str) else holdout_start)
    except ValueError:
        raise ValueError("holdout start must be an ISO UTC date or timestamp") from None
    if cutoff.tzinfo:
        cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None)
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
        print("FATAL: at least one bar has no observed spread; refusing performance "
              "estimates. The bundled GOLD_M5.csv fixture is one of these files.")
        return False

    def progress(done: int, total: int) -> None:
        print(f"  ... {done * 100 // total}% of {total} bars", file=sys.stderr)

    print("\nReplaying the live loop (one bar at a time, "
          f"window {window} bars) ...", file=sys.stderr)
    all_plans, stats, _ = collect_plans(bars, window=window, progress=progress)
    oos_plans = _holdout_plans(all_plans, cutoff)
    base = run(bars, market_slip=market_slip, stop_slip=stop_slip,
               plans=oos_plans)
    print("\nDETECTOR ACTIVITY (whole file, so the holdout numbers have context)")
    print("  " + " · ".join(f"{k} {v}" for k, v in stats.items()))
    edge, split = _report("HOLDOUT · BASE COSTS", base)
    _report_alertable_slice(base)
    print("\nSKIPPED PLANS (base costs): " + (str(dict(sorted(base.skipped.items())))
                                              if base.skipped else "none"))
    stress = run(bars, market_slip=market_slip, stop_slip=stop_slip,
                 spread_multiplier=2.0, plans=oos_plans)
    stress_edge, _ = _report("HOLDOUT · 2x COST STRESS", stress)

    reasons = []
    if not audit.trustworthy or not oos_audit.trustworthy:
        reasons.append("data provenance missing or data audit fatal")
    if audit.zero_volume_bars:
        reasons.append(f"{audit.zero_volume_bars} zero-volume bars make the volume "
                       "rules untrustworthy")
    if audit.weekend_bars:
        reasons.append(f"{audit.weekend_bars} weekend bars indicate invalid market "
                       "timestamps")
    if train_days < MIN_HOLDOUT_DAYS:
        reasons.append(f"need at least {MIN_HOLDOUT_DAYS} days of history before the "
                       f"holdout for warm-up; have {train_days}")
    if oos_audit.days < MIN_HOLDOUT_DAYS:
        reasons.append(f"need at least {MIN_HOLDOUT_DAYS} holdout days; have {oos_audit.days}")
    if len(base.plans) < MIN_CLOSED_TRADES:
        reasons.append(f"need at least {MIN_CLOSED_TRADES} retests in the holdout; "
                       f"have {len(base.plans)}")
    if len(base.trades) < MIN_CLOSED_TRADES:
        reasons.append(f"need at least {MIN_CLOSED_TRADES} closed trades; "
                       f"have {len(base.trades)}")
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
            window: int = HISTORY_BARS,
            market_slip: float = DEFAULT_MARKET_SLIP,
            stop_slip: float = DEFAULT_STOP_SLIP) -> bool:
    """Describe what the machine printed on the data that exists. Never a verdict.

    This exists because the screening gates need 40+ days (20 warm-up + 20
    holdout) and a live capture will not have that for weeks. Watching the
    detector on real spreads earlier than that is useful — mistaking it for
    evidence is not, so this mode always returns False and the CLI exits 1.
    """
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
    print("  No holdout, no predeclaration, no verdict. These numbers are what the")
    print("  detector printed on this exact range; they cannot be quoted as a")
    print("  result, and the CLI exits 1 regardless.")
    print("\nFULL DATA AUDIT (provenance is user-supplied, not independently authenticated)")
    print(audit.summary())
    print(f"\nrange {bars[0]['time'].isoformat()} → {bars[-1]['time'].isoformat()} UTC "
          f"({span:.1f} days)")
    priced = all(b["spread"] > 0 for b in bars)
    if not priced:
        print("\nWARNING: this file has no observed spread, so no fill can be priced.")
        print("  Detector activity is still reported below (the state machine does not")
        print("  use the spread), but expectancy and costs are omitted entirely.")

    def progress(done: int, total: int) -> None:
        print(f"  ... {done * 100 // total}% of {total} bars", file=sys.stderr)

    print("\nReplaying the live loop (one bar at a time, "
          f"window {window} bars) ...", file=sys.stderr)
    plans, stats, deaths = collect_plans(bars, window=window, progress=progress,
                                         explain=True)
    print("\nDETECTOR ACTIVITY")
    print("  " + " · ".join(f"{k} {v}" for k, v in stats.items()))
    _report_deaths(deaths)
    _report_funnel(stats, deaths, span)
    result = None
    if plans and priced:
        result = run(bars, market_slip=market_slip, stop_slip=stop_slip, plans=plans)
        _report("EXPLORE · BASE COSTS", result)
        _report_alertable_slice(result)
        print("\nSKIPPED PLANS: " + (str(dict(sorted(result.skipped.items())))
                                      if result.skipped else "none"))
        stress = run(bars, market_slip=market_slip, stop_slip=stop_slip,
                     spread_multiplier=2.0, plans=plans)
        _report("EXPLORE · 2x COST STRESS", stress)
    elif not priced:
        print(f"\n{len(plans)} retest(s) printed, but pricing/expectancy were omitted "
              "because the file has no observed spread."
              if plans else
              "\nNo retest was printed, so there is nothing to price at all.")

    print("\nNOT A RESULT")
    if span < 2 * MIN_HOLDOUT_DAYS:
        print(f"  - the range is {span:.1f} days; the screen needs "
              f"{2 * MIN_HOLDOUT_DAYS}+ days (20 warm-up, 20 holdout)")
    trades = len(result.trades) if result else 0
    print(f"  - {trades} trades is a description of one sample, not an edge")
    print("  - keep the capture running, predeclare a holdout date, then run without")
    print("    --explore for a verdict that is allowed to mean something")
    return False


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.choch_eval")
    ap.add_argument("--csv", required=True,
                    help="canonical GOLD M5 broker export with an observed spread on every row")
    ap.add_argument("--provenance", required=True,
                    help="broker, symbol, account/feed, date range and export date")
    ap.add_argument("--holdout-start",
                    help="predeclared OOS start date/time in UTC; do not choose it "
                         "after inspecting results (required unless --explore)")
    ap.add_argument("--explore", action="store_true",
                    help="describe what the detector printed on the whole range; "
                         "never a verdict, always exits 1")
    ap.add_argument("--window", type=int, default=HISTORY_BARS,
                    help=f"bars the detector may see (default {HISTORY_BARS}, the live "
                         "server's own cap; smaller is faster and less faithful)")
    ap.add_argument("--market-slip", type=float, default=DEFAULT_MARKET_SLIP,
                    help="adverse price slippage per market fill, in USD (default: 0.05)")
    ap.add_argument("--stop-slip", type=float, default=DEFAULT_STOP_SLIP,
                    help="adverse price slippage per stop fill, in USD (default: 0.10)")
    a = ap.parse_args()
    if a.window < 300:
        print("Invalid evaluation settings: --window must be at least 300 bars",
              file=sys.stderr)
        raise SystemExit(2)
    if not a.explore and not a.holdout_start:
        print("Invalid evaluation settings: --holdout-start is required unless "
              "--explore is given", file=sys.stderr)
        raise SystemExit(2)
    try:
        # Exploration may run on a file with no observed spread: the state
        # machine never reads the spread, and explore() drops every priced
        # number when the spread is missing. Evidence runs keep the gate.
        bars = load_research_bars(a.csv, require_spread=not a.explore)
    except (OSError, ValueError) as exc:
        print(f"Cannot evaluate data: {exc}", file=sys.stderr)
        raise SystemExit(2)
    try:
        if a.explore:
            passed = explore(bars, a.provenance, window=a.window,
                             market_slip=a.market_slip, stop_slip=a.stop_slip)
        else:
            passed = evaluate(bars, a.provenance, a.holdout_start,
                              a.market_slip, a.stop_slip, a.window)
    except ValueError as exc:
        print(f"Invalid evaluation settings: {exc}", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
