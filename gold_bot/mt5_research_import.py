"""python -m gold_bot.mt5_research_import FILE --timezone Europe/Athens

Turn a MetaTrader 5 history export into the canonical M5 CSV that
``choch_eval`` / ``consensus_eval`` are allowed to score — and refuse the export
when it cannot support a cost estimate.

    python3 -m gold_bot.mt5_research_import \\
        /root/.mt5/drive_c/users/root/AppData/Roaming/MetaQuotes/Terminal/Common/Files/GOLD_M5.csv \\
        --timezone Europe/Athens \\
        --holdout-start 2026-06-01

Why this exists instead of "parse the CSV and run"
--------------------------------------------------
`mt5_import.parse_export` substitutes the engine's **$0.30 default** whenever the
export has no spread column, or a spread column that is all zeros. That
substitution is fine for the simulator's desktop use and fatal for research: it
would dress an assumption up as broker-observed cost, and the evaluator's
"observed spread" gate would wave it through. This tool checks the parser's
report and stops.

It also refuses:

* a bar interval that is not 5 minutes (the state machine is M5-only),
* fewer than 500 bars,
* a holdout date that leaves under 20 days of history or under 20 days of data
  after it (the evaluator's own warm-up and sample requirements).

Output defaults to ``data/GOLD_M5_real.csv``, which is gitignored. Nothing here
touches the network, the bridge, or Git, and no order is ever placed.

Exit codes: 0 converted · 2 bad usage/input · 3 export cannot be evidence ·
4 the date range cannot support the predeclared holdout.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import mt5_import
from .choch_eval import MIN_HOLDOUT_DAYS, load_research_bars

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "data" / "GOLD_M5_real.csv"
MIN_BARS = 500
M5_SECONDS = 300


def _range_days(bars: list[dict]) -> float:
    return (bars[-1]["time"] - bars[0]["time"]).total_seconds() / 86400.0


def _largest_gap_hours(bars: list[dict]) -> float:
    return max(((bars[i]["time"] - bars[i - 1]["time"]).total_seconds() / 3600.0
                for i in range(1, len(bars))), default=0.0)


def prepare(path: Path, output: Path, *, timezone_name: str,
            point_size: float = 0.01,
            holdout_start: str | None = None, force: bool = False) -> int:
    """Convert one export, or explain why it cannot be scored."""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        print(f"Cannot read {path}: {exc}", file=sys.stderr)
        return 2
    try:
        parsed = mt5_import.parse_export(raw, timezone_name=timezone_name,
                                         point_size=point_size)
    except (mt5_import.MT5ImportError, ValueError) as exc:
        print(f"Not a usable MT5 export: {exc}", file=sys.stderr)
        return 2
    report = parsed["report"]
    print(f"MT5 export: {path}")
    for key in ("rows", "from", "to", "interval_seconds", "timezone",
                "source_order", "out_of_order_rows_sorted"):
        print(f"  {key:<22} {report[key]}")
    print(f"  {'spread_column':<22} {report['spread_column']}")
    print(f"  {'spread_observed':<22} {report['spread_observed']}")
    print(f"  {'spread_assumption':<22} {report['spread_assumption']}")
    if report["spread_observed"]:
        print(f"  {'spread median (price)':<22} {report['spread_median_price']:.2f}")
        print(f"  {'spread p99 (price)':<22} {report['spread_p99_price']:.2f}")

    if report["rows"] < MIN_BARS:
        print(f"\nSTOP: {report['rows']} bars is below the {MIN_BARS}-bar minimum.",
              file=sys.stderr)
        return 3
    if report["interval_seconds"] != M5_SECONDS:
        print(f"\nSTOP: the export is {report['interval_seconds']:g}s bars; the CHoCH "
              "machine is M5-only. Export GOLD M5, not another timeframe.",
              file=sys.stderr)
        return 3
    if not report["spread_observed"]:
        print("\nSTOP: this export has no observed spread "
              "(missing column, or every value is zero). The evaluator charges the "
              "market spread on every fill; inventing one would fake the result it "
              "exists to test. Options: export a period your broker stored spreads "
              "for, or let the live bridge capture spreads prospectively "
              "(`python3 -m gold_bot.research_capture`).", file=sys.stderr)
        return 3

    # The harness's own loader is the last word on the file it will read.
    tmp = output.with_suffix(".tmp.csv")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(parsed["csv_text"])
    try:
        bars = load_research_bars(tmp)
    except (OSError, ValueError) as exc:
        tmp.unlink(missing_ok=True)
        print(f"\nSTOP: the converted file does not pass the evaluator's loader: {exc}",
              file=sys.stderr)
        return 3

    days = _range_days(bars)
    print(f"  {'canonical bars':<22} {len(bars)}")
    print(f"  {'span':<22} {days:.1f} days")
    print(f"  {'largest gap':<22} {_largest_gap_hours(bars):.1f} h")

    if holdout_start:
        try:
            cutoff = datetime.fromisoformat(holdout_start)
        except ValueError:
            tmp.unlink(missing_ok=True)
            print("\nSTOP: --holdout-start must be an ISO date or timestamp",
                  file=sys.stderr)
            return 2
        if cutoff.tzinfo is not None:
            cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None)
        history = (cutoff - bars[0]["time"]).days
        after = (bars[-1]["time"] - cutoff).days
        print(f"  {'history before holdout':<22} {history} days")
        print(f"  {'data after holdout':<22} {after} days")
        if history < MIN_HOLDOUT_DAYS or after < MIN_HOLDOUT_DAYS:
            tmp.unlink(missing_ok=True)
            print(f"\nSTOP: the evaluator needs {MIN_HOLDOUT_DAYS} days of warm-up "
                  f"history before the holdout and {MIN_HOLDOUT_DAYS} days inside it; "
                  f"this range gives {history} and {after}. Pick a holdout date inside "
                  "the data, and remember to choose it before reading any result.",
                  file=sys.stderr)
            return 4

    if output.exists() and not force:
        tmp.unlink(missing_ok=True)
        print(f"\nSTOP: {output} already exists; refusing to overwrite an export "
              "someone may be scoring. Move it aside or pass --force.",
              file=sys.stderr)
        return 2
    tmp.replace(output)
    print(f"\nwrote {output}")
    print("Next: python3 -m gold_bot.choch_eval --csv "
          f"{output.relative_to(ROOT) if output.is_relative_to(ROOT) else output} "
          "--provenance \"<broker, symbol, feed, range, export date>\" "
          f"--holdout-start {holdout_start or '<predeclared date>'}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m gold_bot.mt5_research_import",
        description="Convert an MT5 M5 export into canonical research CSV, "
                    "refusing exports that cannot support a cost estimate.")
    ap.add_argument("export", help="the MT5 export file (CSV/TSV, with or without headers)")
    ap.add_argument("--timezone", required=True,
                    help="the broker SERVER timezone of the timestamps, e.g. "
                         "Europe/Athens or +02:00 — MT5 stamps are server-local, "
                         "and the CHoCH sessions assume UTC")
    ap.add_argument("--point-size", type=float, default=0.01,
                    help="dollars per spread point (default 0.01 for XAUUSD)")
    ap.add_argument("--output", default=str(DEFAULT_OUTPUT),
                    help=f"canonical CSV to create (default {DEFAULT_OUTPUT})")
    ap.add_argument("--holdout-start",
                    help="predeclared holdout date; checked against the range so "
                         "the run cannot be silently impossible")
    ap.add_argument("--force", action="store_true", help="overwrite an existing --output")
    a = ap.parse_args(argv)
    try:
        return prepare(Path(a.export), Path(a.output), timezone_name=a.timezone,
                       point_size=a.point_size, holdout_start=a.holdout_start,
                       force=a.force)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
