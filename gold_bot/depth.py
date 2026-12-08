"""How far back can this machine actually get gold bars?

    python -m gold_bot.depth

The question that decides whether a real backtest is possible is not "is there
a download function" but "how many years of 5-minute bars can this host
obtain". Guessing that is how a project spends a week building a backfill for
a window that turns out to be five days long.

So this measures it: for each interval it asks Yahoo for explicit
`period1`/`period2` windows reaching progressively further back, and reports
the earliest bar actually returned, plus the retention ratio
(``bars_returned / bars_expected``). A ratio near 1 means the history is
really there; a ratio near 0.02 means Yahoo accepts the request, spends it,
and hands back the last few days -- which is indistinguishable from "no
archive" unless you look at the number.

Yahoo's documented `range=5d` cap for 5m is only one way to ask. This module
exists because the other way needed testing rather than assuming.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone

from . import sources
from .sources import FeedError

# Minutes per bar for each supported interval.
_INTERVAL_MIN = {"5m": 5, "15m": 15, "30m": 30, "60m": 60, "1h": 60, "1d": 1440}


def expected_bars(d1: datetime, d2: datetime, interval: str) -> int:
    """Roughly how many bars *should* exist in the window.

    Gold trades ~23 hours a weekday and the futures pit closes at weekends, so
    a naive 24/7 count overstates. Using the 23/24 x 5/7 factor keeps the
    retention ratio honest rather than flattering it.
    """
    per_day = _INTERVAL_MIN and (1440 / _INTERVAL_MIN.get(interval, 5))
    days = (d2 - d1).total_seconds() / 86400
    return max(int(per_day * days * (5 / 7) * (23 / 24)), 1)


def measure(interval: str = "5m", years_back: int = 3,
            symbol: str = "GC=F", fetch=None) -> dict:
    """Ask for a long window and report what actually comes back."""
    now = datetime.now(timezone.utc)
    d1 = now - timedelta(days=365 * years_back)
    d2 = now
    want = expected_bars(d1, d2, interval)

    if fetch is None:
        def fetch(a, b):
            return sources.fetch_yahoo(symbol=symbol, interval=interval,
                                       d1=a, d2=b, timeout=30.0)

    try:
        bars = fetch(d1, d2)
    except FeedError as exc:
        return {"interval": interval, "ok": False, "error": str(exc),
                "requested_from": d1.date().isoformat(), "bars": 0,
                "earliest": None, "latest": None, "expected": want,
                "retention": 0.0}

    if not bars:
        return {"interval": interval, "ok": False,
                "error": "request succeeded but returned no bars",
                "requested_from": d1.date().isoformat(), "bars": 0,
                "earliest": None, "latest": None, "expected": want,
                "retention": 0.0}

    earliest, latest = bars[0]["time"], bars[-1]["time"]
    return {
        "interval": interval,
        "ok": True,
        "error": None,
        "requested_from": d1.date().isoformat(),
        "bars": len(bars),
        "earliest": earliest.isoformat(sep=" "),
        "latest": latest.isoformat(sep=" "),
        "expected": want,
        "retention": round(len(bars) / want, 4),
        "span_days": (latest - earliest).days,
    }


def _verdict(res: dict) -> str:
    if not res["ok"]:
        return f"cannot fetch: {res['error']}"
    r = res["retention"]
    span = res.get("span_days", 0)
    if r >= 0.5 and span > 300:
        return (f"REAL HISTORY: {span} days, retention {r:.0%} — enough for a "
                f"multi-regime backtest.")
    if r >= 0.5:
        return (f"usable but short: {span} days, retention {r:.0%}.")
    if span <= 10:
        return (f"NO ARCHIVE: only {span} days came back for a "
                f"{res['expected']:,}-bar request (retention {r:.1%}). Yahoo "
                f"accepted the window and ignored the far end — the same "
                f"5-day cap by another route.")
    return (f"partial: {span} days, retention {r:.0%} — the far end was "
            f"truncated, so longer windows do not keep paying off.")


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.depth")
    ap.add_argument("--symbol", default="GC=F")
    ap.add_argument("--years", type=int, default=3)
    ap.add_argument("--intervals", default="5m,1h,1d")
    a = ap.parse_args()

    print(f"Measuring Yahoo history depth for {a.symbol}, "
          f"{a.years}y back (explicit period1/period2 windows)\n")
    any_real = False
    for interval in [i.strip() for i in a.intervals.split(",") if i.strip()]:
        res = measure(interval, a.years, a.symbol)
        if res["ok"] and res["retention"] >= 0.5:
            any_real = True
        print(f"  {interval:4s}  " + _verdict(res))
        if res["ok"]:
            print(f"        requested from {res['requested_from']}  ->  "
                  f"got {res['bars']:,} bars "
                  f"({res['earliest']} .. {res['latest']})")
            print(f"        retention {res['retention']:.1%} "
                  f"of ~{res['expected']:,} expected")
        print()
    if not any_real:
        print("Conclusion: this host cannot obtain a multi-year archive from "
              "Yahoo.\nThe remaining options are a broker export, or accepting "
              "a shorter study.")


if __name__ == "__main__":
    main()
