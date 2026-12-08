"""Download the longest window Yahoo will serve, into the bot's CSV format.

    python -m gold_bot.backfill_yahoo --interval 1d --days 1093 \\
        --out data/GOLD_1D.csv

`gold_bot.backfill` covers explicit date ranges, which Yahoo refuses (HTTP
422) for intraday intervals. This module does the achievable version: ask for
the longest window the interval does support and write whatever comes back,
saying plainly how much that was.

A short answer is a valid answer. If the feed serves 7 days, this writes 7 days
and reports 7 days — it never pads, extrapolates, or labels a week as a year.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

from . import sources
from .sources import FeedError


def fetch_window(interval: str = "1d", days: int = 1093,
                 symbol: str = "GC=F", fetch=None) -> dict:
    now = datetime.now(timezone.utc)
    d1 = now - timedelta(days=days)
    if fetch is None:
        def fetch(a, b):
            return sources.fetch_yahoo(symbol=symbol, interval=interval,
                                       d1=a, d2=b, timeout=30.0)
    try:
        bars = fetch(d1, now)
    except FeedError as exc:
        return {"ok": False, "error": str(exc), "bars": [],
                "requested_days": days}
    if not bars:
        return {"ok": False, "error": "no bars returned", "bars": [],
                "requested_days": days}
    return {
        "ok": True, "error": None, "bars": bars,
        "requested_days": days,
        "first": bars[0]["time"], "last": bars[-1]["time"],
        "span_days": (bars[-1]["time"] - bars[0]["time"]).days,
    }


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.backfill_yahoo")
    ap.add_argument("--symbol", default="GC=F")
    ap.add_argument("--interval", default="1d")
    ap.add_argument("--days", type=int, default=1093)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    out = a.out or f"data/GOLD_{a.interval.upper()}.csv"
    print(f"yahoo {a.symbol} {a.interval}: asking for {a.days} days")
    res = fetch_window(a.interval, a.days, a.symbol)

    if not res["ok"]:
        print(f"  FAILED: {res['error']}", file=sys.stderr)
        print("  (HTTP 422 means Yahoo will not serve this interval over that "
              "range —\n   retry with a coarser --interval, not a wider "
              "window.)", file=sys.stderr)
        raise SystemExit(2)

    print(f"  got {len(res['bars']):,} bars spanning {res['span_days']} days")
    print(f"  {res['first']:%Y-%m-%d %H:%M} .. {res['last']:%Y-%m-%d %H:%M}")

    if res["span_days"] < a.days * 0.5:
        print(f"  NOTE: asked for {a.days} days, got {res['span_days']} — the "
              f"far end was truncated.", file=sys.stderr)

    sources.write_csv(out, res["bars"])
    print(f"  written to {out}")
    print(f"\n  verify and evaluate:\n"
          f"    python3 -m gold_bot.evaluate --csv {out} \\\n"
          f"        --provenance \"yahoo {a.symbol} {a.interval}, "
          f"{res['span_days']}d, downloaded {datetime.now(timezone.utc):%Y-%m-%d}\" \\\n"
          f"        --reference data/xauusd_annual.csv")


if __name__ == "__main__":
    main()
