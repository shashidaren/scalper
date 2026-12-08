"""Download years of M5 gold into the bot's exact CSV format.

`gold_bot.sources` fetches a *recent* window and merges it into the live file —
that is what the server's 15-minute cron uses. This module does the different
job of building a **history** file for backtesting:

    python -m gold_bot.backfill --source stooq --interval m5 \\
        --start 2024-01-01 --end 2025-12-31 --out data/GOLD_M5_real.csv

Why the output is a separate file
---------------------------------
The live file `data/GOLD_M5.csv` is the bot's working dataset and the server
appends to it every 15 minutes. Backfilling history into it would mix a
broker-quality archive with a live feed, rewrite bars the running bot has
already replayed, and make every past result irreproducible. Archives go in
their own file; `--csv` on the evaluator points at whichever one you mean.

Source reality (measured, not assumed)
--------------------------------------
======================  =====================  ==============================
source                  explicit date window   5-minute history available
======================  =====================  ==============================
Stooq (`xauusd`)        yes (``d1``/``d2``)     the only practical backfill
Yahoo (`GC=F`)          no — ``range`` is       5 days (API-enforced), so it
                        relative to *now*       cannot build an archive
======================  =====================  ==============================

So Stooq is the backfill source and Yahoo is a live-top-up source. If Stooq
has no bars for a window it says so per window instead of silently returning a
shorter file — a gap you did not notice is worse than an error you did.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta, timezone

from . import sources
from .sources import FeedError, probe

# One request per window. Stooq is a small site; a month per call is polite and
# keeps a multi-year backfill to a few dozen requests rather than thousands.
WINDOW_DAYS = 31


def _d(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def plan_windows(start: date, end: date,
                 window_days: int = WINDOW_DAYS) -> list[tuple[date, date]]:
    """Split [start, end] into inclusive, non-overlapping windows."""
    if end < start:
        raise ValueError(f"end {end} is before start {start}")
    if window_days < 1:
        raise ValueError("window_days must be >= 1")
    out = []
    cur = start
    while cur <= end:
        stop = min(cur + timedelta(days=window_days - 1), end)
        out.append((cur, stop))
        cur = stop + timedelta(days=1)
    return out


def backfill(start: date, end: date, symbol: str = "xauusd",
             interval: str = "m5", fetch=None,
             window_days: int = WINDOW_DAYS, timeout: float = 20.0,
             preflight: bool = True, probe_fn=None) -> dict:
    """Fetch every window, de-duplicate, sort, and report honest coverage.

    `fetch(d1, d2)` must return a list of bars; it is injected so the whole
    loop is testable without touching the network.

    A preflight request runs first. Without it an unreachable host costs
    ``windows x timeout`` seconds to discover (24 windows at 20s is eight
    minutes), which is how a firewall block gets misread as a data problem.
    """
    injected = fetch is not None
    if fetch is None:
        def fetch(d1, d2):
            return sources.fetch_stooq_range(symbol=symbol, interval=interval,
                                             d1=d1, d2=d2, timeout=timeout)

    windows = plan_windows(start, end, window_days)
    # Only the real network fetch needs a preflight; an injected fetcher is
    # the caller's business (and in tests must not touch the network).
    reach = None
    if preflight and not injected:
        url = sources.STOOQ_URL.format(symbol=symbol, interval=interval,
                                       d1="20240101", d2="20240102")
        reach = (probe_fn or probe)(url, timeout=min(timeout, 8.0))
        if not reach["ok"]:
            return {
                "bars": [], "windows": len(windows), "empty_windows": [],
                "failed_windows": [], "unreachable": reach["error"],
                "first": None, "last": None,
                "requested": (start.isoformat(), end.isoformat()),
            }
    seen: dict[datetime, dict] = {}
    empty: list[tuple[date, date]] = []
    failed: list[tuple[date, date, str]] = []

    for d1, d2 in windows:
        try:
            bars = fetch(d1, d2)
        except FeedError as exc:
            failed.append((d1, d2, str(exc)))
            continue
        except Exception as exc:                      # noqa: BLE001 - report, don't die
            failed.append((d1, d2, f"{type(exc).__name__}: {exc}"))
            continue
        if not bars:
            empty.append((d1, d2))
            continue
        for b in bars:
            seen[b["time"]] = b            # later window wins on overlap

    bars = [seen[t] for t in sorted(seen)]
    return {
        "bars": bars,
        "windows": len(windows),
        "empty_windows": empty,
        "failed_windows": failed,
        "first": bars[0]["time"].isoformat() if bars else None,
        "last": bars[-1]["time"].isoformat() if bars else None,
        "requested": (start.isoformat(), end.isoformat()),
    }


def coverage_report(res: dict) -> str:
    """Say plainly what was obtained, including what was not."""
    lines = [
        f"requested        {res['requested'][0]} .. {res['requested'][1]}",
        f"windows          {res['windows']}",
        f"bars             {len(res['bars'])}",
    ]
    if res["bars"]:
        lines.append(f"actual range     {res['first']} .. {res['last']}")
        days = (datetime.fromisoformat(res["last"])
                - datetime.fromisoformat(res["first"])).days + 1
        lines.append(f"span             {days} calendar days")
    if res["empty_windows"]:
        lines.append(f"EMPTY windows    {len(res['empty_windows'])}")
        for d1, d2 in res["empty_windows"][:5]:
            lines.append(f"  ! {d1} .. {d2} returned no bars")
        if len(res["empty_windows"]) > 5:
            lines.append(f"  ! ...and {len(res['empty_windows']) - 5} more")
    if res["failed_windows"]:
        lines.append(f"FAILED windows   {len(res['failed_windows'])}")
        for d1, d2, why in res["failed_windows"][:5]:
            lines.append(f"  ! {d1} .. {d2}: {why}")
    if res.get("unreachable"):
        lines.append("")
        lines.append("UNREACHABLE: this machine cannot reach the source at all.")
        lines.append(f"  {res['unreachable']}")
        lines.append("  No request was made for the date range — a network "
                     "block is not a")
        lines.append("  data shortage, and reporting it as one sends you "
                     "looking in the wrong place.")
        lines.append("  Check with:   curl -sS -m 10 -o /dev/null -w '%{http_code}' "
                     "'https://stooq.com/q/d/l/?s=xauusd&i=d'")
        lines.append("  If that hangs, use --source yahoo (live top-up) or "
                     "import a broker export.")
    elif not res["bars"]:
        lines.append("NOTHING downloaded — the source answered but returned "
                     "no bars for this range at this interval.")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="python -m gold_bot.backfill",
        description="Download a multi-year M5 gold archive in the bot's format.")
    ap.add_argument("--source", choices=["stooq"], default="stooq",
                    help="Stooq is the only source with an explicit date "
                         "window; Yahoo's 5m range is 5 days and cannot "
                         "backfill.")
    ap.add_argument("--symbol", default="xauusd")
    ap.add_argument("--interval", default="m5")
    ap.add_argument("--start", required=True, help="YYYY-MM-DD")
    ap.add_argument("--end", default=None, help="YYYY-MM-DD (default: today)")
    ap.add_argument("--out", default="data/GOLD_M5_real.csv",
                    help="archive file; keep it separate from the live "
                         "data/GOLD_M5.csv the server appends to")
    ap.add_argument("--window-days", type=int, default=WINDOW_DAYS)
    ap.add_argument("--timeout", type=float, default=20.0,
                    help="seconds per request (raise it to tell a slow host "
                         "apart from a blocked one)")
    ap.add_argument("--no-preflight", action="store_true",
                    help="skip the reachability check and just try")
    a = ap.parse_args()

    end = _d(a.end) if a.end else datetime.now(timezone.utc).date()
    start = _d(a.start)

    if end < start:
        print(f"error: end {end} is before start {start}", file=sys.stderr)
        raise SystemExit(2)

    print(f"backfill {a.symbol} {a.interval}: {start} .. {end}")
    res = backfill(start, end, symbol=a.symbol, interval=a.interval,
                   window_days=a.window_days, timeout=a.timeout,
                   preflight=not a.no_preflight)
    print(coverage_report(res))

    if res.get("unreachable"):
        raise SystemExit(3)
    if not res["bars"]:
        raise SystemExit(2)

    sources.write_csv(a.out, res["bars"])
    print(f"\nwritten to {a.out} ({len(res['bars'])} bars, columns "
          f"{','.join(sources.COLUMNS)})")
    print("verify before trusting it:")
    print(f"  python -m gold_bot.evaluate --csv {a.out} \\")
    print(f"      --provenance \"stooq backfill {start}..{end}, "
          f"downloaded {datetime.now(timezone.utc):%Y-%m-%d}\" \\")
    print("      --reference data/xauusd_annual.csv")


if __name__ == "__main__":
    main()
