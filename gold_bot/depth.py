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
        msg = str(exc)
        code = None
        for c in (401, 403, 404, 422, 429):
            if f"HTTP {c}" in msg:
                code = c
                break
        return {"interval": interval, "ok": False, "error": msg,
                "refused": code is not None, "http": code,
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
        if res.get("refused"):
            return (f"REFUSED (HTTP {res['http']}): Yahoo will not serve this "
                    f"interval over this range. That is a statement about "
                    f"available history, not a network failure — ask for a "
                    f"shorter window or a coarser interval.")
        return f"network/parse failure: {res['error']}"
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

    intervals = [i.strip() for i in a.intervals.split(",") if i.strip()]
    print(f"Measuring Yahoo history depth for {a.symbol}, {a.years}y back\n")

    print("1. Does a long explicit period1/period2 window come back whole?\n")
    for interval in intervals:
        res = measure(interval, a.years, a.symbol)
        print(f"  {interval:4s}  " + _verdict(res))
        if res["ok"]:
            print(f"        asked from {res['requested_from']} -> got "
                  f"{res['bars']:,} bars ({res['earliest']} .. "
                  f"{res['latest']}), retention {res['retention']:.1%}")
        print()

    print("2. How long a window *is* served? (bisection — refusals bound it)\n")
    limits = {}
    for interval in intervals:
        r = find_limit(interval, a.symbol)
        limits[interval] = r
        print(limit_report(r))

    print()
    best = max(limits.values(), key=lambda r: r["limit_days"], default=None)
    if best and best["limit_days"] >= 300:
        print(f"Conclusion: {best['interval']} history is genuinely available "
              f"(~{best['limit_days']} days).")
        print(f"Run the backtest at that interval:")
        print(f"  python3 -m gold_bot.backfill_yahoo --interval {best['interval']} "
              f"--days {best['limit_days']}")
    elif best and best["limit_days"] >= 20:
        print(f"Conclusion: best available is {best['interval']} at "
              f"~{best['limit_days']} days — enough for a short study, not a "
              f"multi-year one.")
    else:
        print("Conclusion: no usable history beyond the live window.\n"
              "Remaining options: an MT5/broker export, or a live forward test.")



# --------------------------------------------------- finding the real limit

# Coarse-to-fine ladder of "days back to request". Bisection converges on the
# longest window the interval actually supports, which is far more useful than
# knowing that some other window was refused.
LADDER = [3, 7, 14, 30, 60, 90, 180, 365, 730, 1095, 1460, 1825, 3650]

# How late the first returned bar may be, versus what we asked for, before it
# counts as "the feed ignored the far end of the window". Four days covers a
# weekend plus a holiday; anything later means real truncation.
TRUNC_SLACK_DAYS = 4


def find_limit(interval: str = "5m", symbol: str = "GC=F",
               fetch=None, ladder: list[int] | None = None) -> dict:
    """Bisect for the longest window Yahoo will serve at this interval.

    A refusal is information: it bounds the answer. Walking a ladder from
    short to long and bisecting between the last success and the first
    refusal turns "HTTP 422" into "you get 7 days", which is the number you
    actually needed.
    """
    ladder = ladder or LADDER
    if fetch is None:
        def fetch(a, b, iv=interval):
            return sources.fetch_yahoo(symbol=symbol, interval=iv,
                                       d1=a, d2=b, timeout=30.0)

    now = sources.to_naive_utc(datetime.now(timezone.utc))
    best: dict | None = None
    hist: list[tuple[int, bool]] = []

    def attempt(days: int):
        d1 = now - timedelta(days=days)      # both naive UTC
        try:
            bars = fetch(d1, now)
        except FeedError as exc:
            hist.append((days, False))
            return None, str(exc)
        if not bars:
            hist.append((days, False))
            return None, "empty response"
        hist.append((days, True))
        return {"days_requested": days, "bars": len(bars),
                "earliest": bars[0]["time"], "latest": bars[-1]["time"],
                "span_days": (bars[-1]["time"] - bars[0]["time"]).days}, None

    # Truncation test: did the earliest bar come back reasonably close to the
    # start we asked for? Comparing *span* to the request is wrong -- a 3-day
    # window crossing a weekend legitimately contains 1 day of bars, and the
    # first version of this concluded "0 days of history" from exactly that.
    # What actually signals silent truncation is the feed ignoring the far end
    # of the window, i.e. first bar far later than requested.
    def truncated(req: dict, d1: datetime) -> bool:
        first = sources.to_naive_utc(req["earliest"])
        start = sources.to_naive_utc(d1)
        return (first - start).days > TRUNC_SLACK_DAYS

    lo, hi = 0, None
    for days in ladder:
        d1 = now - timedelta(days=days)
        res, err = attempt(days)
        if res is None:
            hi = days
            break
        if truncated(res, d1):
            hi = days
            best = best or res
            break
        best = res
        lo = days

    # bisect between the last good size and the first bad one
    if hi is not None and lo > 0:
        for _ in range(6):
            mid = (lo + hi) // 2
            if mid <= lo or mid >= hi:
                break
            d1 = now - timedelta(days=mid)   # both naive UTC
            res, err = attempt(mid)
            if res is not None and not truncated(res, d1):
                best, lo = res, mid
            else:
                hi = mid

    return {"interval": interval, "best": best, "history": hist,
            "limit_days": lo,
            "span_days": best["span_days"] if best else 0}


def limit_report(res: dict) -> str:
    iv = res["interval"]
    if not res["best"]:
        tried = ", ".join(f"{d}d" for d, _ in res["history"][:4]) or "none"
        return f"  {iv:4s}  NOTHING servable (tried {tried})"
    b = res["best"]
    if res["limit_days"] <= 0:
        first_rung = res["history"][0][0] if res["history"] else "?"
        return (f"  {iv:4s}  even the shortest window ({first_rung}d) was truncated "
                f"-> {b['bars']:,} bars spanning {res['span_days']} days "
                f"({b['earliest']:%Y-%m-%d} .. {b['latest']:%Y-%m-%d})")
    return (f"  {iv:4s}  longest window served: ~{res['limit_days']} days "
            f"-> {b['bars']:,} bars spanning {res['span_days']} days "
            f"({b['earliest']:%Y-%m-%d} .. {b['latest']:%Y-%m-%d})")


if __name__ == "__main__":
    main()
