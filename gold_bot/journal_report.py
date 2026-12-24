"""Print a compact review of hypothetical live-signal journal outcomes.

Run: ``python -m gold_bot.journal_report [--json]``. Results are descriptive
only, not evidence of a profitable strategy; see docs/signal-journal.md.
"""
from __future__ import annotations

import argparse
import json

from .journal import Journal, summarize


def build_report(path=None) -> dict:
    journal = Journal(enabled=False, send_telegram=False, **({"path": path} if path else {}))
    return summarize(journal.opened, journal.closed)


def _fmt(stats: dict) -> str:
    if not stats["closed"]:
        return "n=0"
    win = stats["win_rate"]
    exp = stats["expectancy_r"]
    return (f"n={stats['closed']} · TP1 {stats['tp1']} · SL {stats['stop']} · "
            f"timeout {stats['timeout']} · TP1 rate {win:.1%} · "
            f"expectancy {exp:+.2f}R · total {stats['total_r']:+.2f}R · "
            f"MFE {stats['avg_mfe_r']:+.2f}R · MAE {stats['avg_mae_r']:+.2f}R")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    parser.add_argument("--path", help="journal JSONL file (defaults to data/journal.jsonl)")
    args = parser.parse_args(argv)
    report = build_report(args.path)
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print("Hypothetical signal journal — descriptive, not proof of a trading edge")
    print(f"Opened {report['opened']} · closed {report['closed']} · still open {report['open']}")
    if report["old_booking"]:
        print(f"Left out: {report['old_booking']} older zone signal(s), booked at the zone's "
              "middle,\n  a price usually gone by then. python3 -m gold_bot.journal_check "
              "scores them at real prices.")
    print("Overall: " + _fmt(report["overall"]))
    for title, key in (("By side", "by_side"), ("By source", "by_source"),
                       ("By vote strength", "by_strength"),
                       ("By liquidity level", "by_liquidity"),
                       ("By regime", "by_regime"),
                       ("By guide mode", "by_mode")):
        print(f"\n{title}:")
        if not report[key]:
            print("  (no closed signals)")
        for name, stats in report[key].items():
            print(f"  {name}: {_fmt(stats)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
