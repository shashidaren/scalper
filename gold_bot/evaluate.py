"""python -m gold_bot.evaluate --provenance "..." [--csv ...]

Turns "is this strategy real?" from an argument into a report.

Every number this prints is either (a) an estimate with its uncertainty
attached, or (b) a test whose failure mode is visible. Nothing here will tell
you the strategy works; it is designed to stop you believing that when the
data does not support it.

Examples
--------
    # judge the shipped sample honestly
    python -m gold_bot.evaluate --provenance "unknown / unverified"

    # with a real broker export
    python -m gold_bot.evaluate --csv data/GOLD_M5_real.csv \\
        --provenance "IC Markets MT5 export, 2023-2025, downloaded 2026-12-08"

Exit code is 0 when the evidence passes and 1 when it does not, so this can
gate a deploy.
"""

from __future__ import annotations

import argparse
import statistics
import sys

from . import engine, entries, validate as V

# The knobs a researcher is realistically tempted to tune. Recorded so that N
# -- the number of trials -- is measured rather than remembered.
GRID = [
    {"EMA_F": f, "THRESHOLD": t}
    for f in (8, 10, 12, 14, 18)
    for t in (65, 70, 75)
]


def run_with_config(bars: list[dict], cfg: dict):
    """Run one backtest with module globals temporarily set to `cfg`.

    `entries` holds its tunables as module-level constants, so a grid has to
    mutate them. The restore in `finally` matters: a crash mid-sweep must not
    leave the process (or a later test) running someone else's parameters.
    """
    saved: dict[str, object] = {}
    for k, v in cfg.items():
        if k != "THRESHOLD" and hasattr(entries, k):
            saved[k] = getattr(entries, k)
            setattr(entries, k, v)
    try:
        b = engine.Broker(bars,
                          threshold=cfg.get("THRESHOLD",
                                            engine.DEFAULT_THRESHOLD),
                          trades_path=None)
        b.step(10 ** 9)
        return b
    finally:
        for k, v in saved.items():
            setattr(entries, k, v)


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.evaluate")
    ap.add_argument("--csv", default=str(engine.DEFAULT_CSV))
    ap.add_argument("--provenance", default=None,
                    help="where these bars came from. Without it the run is "
                         "reported as untrustworthy, because it is.")
    ap.add_argument("--balance", type=float, default=engine.DEFAULT_BALANCE)
    ap.add_argument("--risk", type=float, default=engine.DEFAULT_RISK)
    ap.add_argument("--folds", type=int, default=3)
    ap.add_argument("--bootstrap-iters", type=int, default=2000)
    ap.add_argument("--skip-grid", action="store_true",
                    help="skip the parameter sweep (much faster)")
    ap.add_argument("--ledger", default="data/trials.json",
                    help="trial ledger; N accumulates across runs")
    ap.add_argument("--no-ledger", action="store_true")
    ap.add_argument("--reference", default="data/xauusd_annual.csv",
                    help="verified annual OHLC (Yahoo-style CSV) used to "
                         "check that the bars are really gold at those dates")
    a = ap.parse_args()

    try:
        bars = engine.load_bars(a.csv)
    except (OSError, ValueError) as exc:
        print(f"could not load {a.csv}: {exc}", file=sys.stderr)
        raise SystemExit(2)
    if not bars:
        print(f"{a.csv} has no usable bars.", file=sys.stderr)
        raise SystemExit(2)

    print("=" * 70)
    print("1. WHAT THE DATA CAN SUPPORT")
    print("=" * 70)
    audit = V.audit_bars(bars, provenance=a.provenance)
    print(audit.summary())

    refcheck = None
    if a.reference:
        import os
        if os.path.exists(a.reference):
            ref = V.load_reference(a.reference)
            refcheck = V.check_against_reference(bars, ref)
            print()
            print(f"against reference  {a.reference}")
            print(refcheck.summary())
            if not refcheck.ok and refcheck.uncovered_years:
                audit.warnings.append(
                    "the reference does not cover "
                    f"{', '.join(refcheck.uncovered_years)}: those bars are "
                    "still unverified.")
        else:
            print(f"\n(no reference file at {a.reference} — provenance "
                  f"cannot be cross-checked)")

    base = engine.Broker(bars, balance=a.balance, risk_pct=a.risk,
                         trades_path=None)
    base.step(10 ** 9)
    ts = base.trades
    rs = [t.r for t in ts]
    wins = sum(1 for t in ts if t.pnl > 0)
    gw = sum(t.pnl for t in ts if t.pnl > 0)
    gl = -sum(t.pnl for t in ts if t.pnl < 0)
    edge = V.edge_report(rs, wins=wins, gross_win=gw, gross_loss=gl)

    print()
    print("=" * 70)
    print("2. THE EDGE, WITH ITS UNCERTAINTY")
    print("=" * 70)
    if edge.trades == 0:
        print("  no trades closed. Nothing to estimate.")
    else:
        print(f"  trades            {edge.trades}")
        print(f"  expectancy        {edge.expectancy_r:+.3f} R per trade")
        print(f"  st dev            {edge.sd_r:.3f} R")
        print(f"  95% CI            [{edge.ci95_r[0]:+.2f}, {edge.ci95_r[1]:+.2f}] R")
        print(f"  t-stat / p        {edge.t_stat} / {edge.p_value}")
        print(f"  win rate          {edge.win_rate:.1%} "
              f"(95% CI {edge.win_rate_ci95[0]:.1%}-{edge.win_rate_ci95[1]:.1%})")
        print(f"  profit factor     {edge.profit_factor}")
        print()
        print(f"  A CI that wide means the sample is compatible with both ruin "
              f"and a strong edge.")
        print(f"  Roughly {edge.needs_trades} trades are needed to halve it.")

    print()
    print("=" * 70)
    print("3. SPLIT SAMPLE (same rules, two halves)")
    print("=" * 70)
    split = V.split_sample(rs)
    print(split.table())

    print()
    print("=" * 70)
    print("4. BOOTSTRAP (resample the trade sequence)")
    print("=" * 70)
    print(V.bootstrap([t.pnl for t in ts], base.balance0,
                      iters=a.bootstrap_iters).summary())

    surface = None
    if not a.skip_grid:
        print()
        print("=" * 70)
        print("5. PARAMETER SURFACE (is the edge a plateau or a spike?)")
        print("=" * 70)
        cells: dict[tuple, float] = {}
        for cfg in GRID:
            r = run_with_config(bars, cfg)
            cells[(cfg["EMA_F"], cfg["THRESHOLD"])] = round(
                sum(t.pnl for t in r.trades), 2)
        surface = V.parameter_surface(cells, chosen=(entries.EMA_F,
                                                     engine.DEFAULT_THRESHOLD))
        print(surface.summary())

    print()
    print("=" * 70)
    print("6. WALK-FORWARD (choose on the past, trade the future)")
    print("=" * 70)
    wf = V.walk_forward(bars, run_with_config,
                        [{"EMA_F": f} for f in (8, 10, 12, 14, 18)],
                        folds=a.folds, min_train_bars=300)
    print(wf.summary())

    print()
    print("=" * 70)
    print("7. DEFLATED SHARPE (beat the best of N skill-less trials)")
    print("=" * 70)
    ledger = V.TrialLedger(None if a.no_ledger else a.ledger)
    for cfg in (GRID if not a.skip_grid else [{"EMA_F": entries.EMA_F}]):
        ledger.add(cfg, 0.0, "evaluate")
    n_trials = ledger.total_trials or 1
    if not a.no_ledger:
        ledger.save()
    if len(rs) > 1 and statistics.stdev(rs) > 0:
        sr = statistics.mean(rs) / statistics.stdev(rs)
        dsr = V.deflated_sharpe(sr, n_trials, len(rs))
        print(dsr.summary())
    else:
        dsr = None
        print("  not enough variance in the results to compute a Sharpe.")
    print(f"  trial ledger      {a.ledger} ({n_trials} distinct configs"
          f"{'' if a.no_ledger else ', accumulating'})")

    print()
    print("=" * 70)
    print("VERDICT")
    print("=" * 70)
    v = V.verdict(audit, edge, split, surface, dsr, refcheck)
    print(v.text())
    print()
    print("This is a screening tool, not a guarantee: it can only reject. A "
          "PASS would still\nrequire forward-testing on paper before real "
          "money.")
    raise SystemExit(0 if v.ok else 1)


if __name__ == "__main__":
    main()
