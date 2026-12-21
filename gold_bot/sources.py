"""Ways to get gold (XAUUSD) price data without MT5.

Two live sources need nothing but a browser-less HTTP GET:

  Yahoo Finance   symbol GC=F (COMEX futures) or XAUUSD=X (spot)
                  interval 1m/5m/15m/1h/1d, range 5d..60d depending on interval
  Stooq           symbol xauusd (or xauusd.f, gold) interval m5/m15/h1/d

Both are normalised into the same CSV the dashboard and paper desk already
read:  time,open,high,low,close,tick_volume,spread

Anything fetched is written to `data/` so runs are reproducible:

    python3 -m gold_bot.sources --source yahoo --interval 5m
    python3 -m gold_bot.sources --source stooq --interval m5 --out data/GOLD_M5.csv

Network errors raise FeedError with a plain-language message; the rest of
the system keeps working off the local CSV either way.
"""
from __future__ import annotations

import csv
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

YAHOO_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/"
             "{symbol}?interval={interval}&range={range}")
STOOQ_URL = ("https://stooq.com/q/d/l/?s={symbol}&i={interval}&d1={d1}&d2={d2}")

# interval names accepted by each source
YAHOO_INTERVALS = {"1m", "5m", "15m", "30m", "60m", "90m", "1h", "1d"}
STOOQ_INTERVALS = {"m1", "m5", "m15", "m30", "h1", "h4", "d1"}
YAHOO_RANGE = {"1m": "5d", "5m": "5d", "15m": "1mo", "30m": "1mo",
               "60m": "3mo", "90m": "3mo", "1h": "3mo", "1d": "1y"}

COLUMNS = ["time", "open", "high", "low", "close", "tick_volume", "spread"]


class FeedError(RuntimeError):
    """A source could not be reached or parsed."""


DEFAULT_TIMEOUT = 20.0

# Why a fetch failed matters more than that it failed: "no route" was printed
# for a plain socket timeout on a server whose network simply cannot reach the
# host, which sent the reader looking for a data problem instead of a network
# one. Classify, then say what to do about it.
def _classify(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}".lower()
    if "name or service not known" in text or "name resolution" in text \
            or "nodename nor servname" in text or "getaddrinfo" in text:
        return ("host does not resolve — DNS is broken or the name is "
                "blocked")
    if "timed out" in text or "timeout" in text:
        return ("host did not answer before the timeout — usually a firewall "
                "or ISP block, not a data problem (retry with a larger "
                "--timeout to tell them apart)")
    if "connection refused" in text:
        return "connection refused — the host is up but not serving this port"
    if "certificate" in text or "ssl" in text or "tls" in text:
        return ("TLS blocked mid-handshake — typical of an interception "
                "firewall or content filter")
    if "no route to host" in text or "network is unreachable" in text:
        return "no route to host — this machine has no path to it"
    return f"network error ({type(exc).__name__})"


HTTP_HINTS = {
    401: "this endpoint now needs a crumb/cookie — the feed has changed shape",
    403: "blocked by the API's own rate/edge rules, not by your network",
    404: "no such symbol at this endpoint",
    422: "Yahoo refuses this interval for that date range — the requested "
         "history does not exist at this granularity, so retry at a coarser "
         "interval rather than a wider window",
    429: "rate-limited — slow down or retry later",
}


def _get(url: str, timeout: float = DEFAULT_TIMEOUT) -> str:
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                                    "gold-scalp/1.0 (+local)"})
    host = url.split("/")[2]
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        # Yahoo's 4xx bodies explain *why* (HTTP 422 means "this interval
        # cannot reach that far back"), and that text was being thrown away.
        why = ""
        try:
            body = e.read().decode("utf-8", "replace")
            doc = json.loads(body)
            why = (doc.get("chart", {}).get("error") or {}).get("description") \
                or body.strip()[:160]
        except Exception:
            pass
        hint = HTTP_HINTS.get(e.code, "")
        if why or hint:
            raise FeedError(
                f"{url.split('?')[0]} answered HTTP {e.code}"
                + (f": {why}" if why else "")
                + (f" [{hint}]" if hint else "")
            ) from e
        raise FeedError(f"{url.split('?')[0]} answered HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FeedError(f"{host}: {_classify(e)} [{e}]") from e


def probe(url: str, timeout: float = 5.0) -> dict:
    """Can this machine reach `url` at all? Fast, and never raises.

    Running a multi-window backfill against an unreachable host costs
    windows x timeout seconds (24 windows at 20s is eight minutes) to learn
    something a single 5-second call answers first.
    """
    host = url.split("/")[2]
    try:
        body = _get(url, timeout=timeout)
        return {"ok": True, "host": host, "bytes": len(body), "error": None}
    except FeedError as e:
        return {"ok": False, "host": host, "bytes": 0, "error": str(e)}


def to_naive_utc(t: datetime) -> datetime:
    """Normalise to naive UTC — the convention every bar in this codebase uses.

    `parse_yahoo` strips tzinfo (`replace(tzinfo=None)`), but the *requests*
    are built from timezone-aware values, so any code comparing a returned
    bar's timestamp to a requested window mixed the two and raised
    `TypeError: can't subtract offset-naive and offset-aware datetimes`.
    That crashed `depth.find_limit` on a real run — the unit tests missed it
    because their fake bars happened to be naive already. One helper, applied
    at every boundary, rather than a cast sprinkled at each use site.
    """
    if t.tzinfo is None:
        return t
    return t.astimezone(timezone.utc).replace(tzinfo=None)


def _bar(t: datetime, o: float, h: float, l: float, c: float, v: float) -> dict:
    return {"time": t, "open": o, "high": h, "low": l, "close": c,
            "volume": float(v or 0)}


# ------------------------------------------------------------- Yahoo

def parse_yahoo(payload: str) -> list[dict]:
    """Parse a Yahoo chart-API JSON document into bars (UTC timestamps)."""
    try:
        doc = json.loads(payload)
        result = doc["chart"]["result"][0]
        ts = result["timestamp"]
        quote = result["indicators"]["quote"][0]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        err = {}
        try:
            err = json.loads(payload).get("chart", {}).get("error") or {}
        except ValueError:
            pass
        raise FeedError(f"unexpected Yahoo payload ({err.get('description') or e})"
                        ) from e
    bars = []
    for j, t in enumerate(ts):
        o, h = quote["open"][j], quote["high"][j]
        l, c = quote["low"][j], quote["close"][j]
        if None in (o, h, l, c):
            continue
        v = quote["volume"][j] or 0
        bars.append(_bar(datetime.fromtimestamp(t, tz=timezone.utc)
                         .replace(tzinfo=None), o, h, l, c, v))
    if not bars:
        raise FeedError("Yahoo returned no usable bars")
    return bars


def yahoo_url(symbol: str = "GC=F", interval: str = "5m",
              d1=None, d2=None) -> str:
    """Build a Yahoo chart URL.

    Yahoo's documented `range=5d` cap is not the only way to ask. The chart
    endpoint also accepts explicit **period1/period2** Unix timestamps, and
    those are not subject to the relative-range window -- which is the only
    reason a multi-year 5m archive might be obtainable from a host that is
    reachable when Stooq is not. Whether it *actually* returns years of 5m is
    an empirical question: see `yahoo_depth.py`, which measures it instead of
    assuming.
    """
    if interval not in YAHOO_INTERVALS:
        raise FeedError(f"Yahoo interval must be one of {sorted(YAHOO_INTERVALS)}")
    base = ("https://query1.finance.yahoo.com/v8/finance/chart/"
            f"{urllib.parse.quote(symbol)}?interval={interval}")
    if d1 is not None or d2 is not None:
        if d1 is None or d2 is None:
            raise FeedError("d1 and d2 must be given together")
        import calendar as _cal
        def _epoch(val):
            if isinstance(val, datetime):
                return _cal.timegm(to_naive_utc(val).timetuple())
            if hasattr(val, "timetuple"):
                return _cal.timegm(val.timetuple())
            return int(val)
        p1 = _epoch(d1)
        p2 = _epoch(d2)
        if p1 >= p2:
            raise FeedError(f"d1 {d1} is not before d2 {d2}")
        return f"{base}&period1={p1}&period2={p2}"
    return f"{base}&range={YAHOO_RANGE[interval]}"


def fetch_yahoo(symbol: str = "GC=F", interval: str = "5m",
                d1=None, d2=None, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    url = yahoo_url(symbol=symbol, interval=interval, d1=d1, d2=d2)
    return parse_yahoo(_get(url, timeout=timeout))


# -------------------------------------------------------------- Stooq

def parse_stooq(text: str) -> list[dict]:
    """Parse a Stooq daily export: Date,Time,Open,High,Low,Close,Volume."""
    rows = list(csv.reader(text.splitlines()))
    if not rows:
        raise FeedError("Stooq returned an empty file")
    head = [h.strip().lower() for h in rows[0]]
    if "close" not in head:
        # Stooq sends 'No data' when the symbol/interval is unknown
        raise FeedError(f"Stooq: {text.strip()[:80] or 'empty response'}")
    idx = {name: head.index(name) for name in
           ("date", "time", "open", "high", "low", "close", "volume")
           if name in head}
    bars = []
    for r in rows[1:]:
        if len(r) < max(idx[k] for k in ("date", "close")) + 1:
            continue
        try:
            d = datetime.strptime(r[idx["date"]].strip(), "%Y-%m-%d")
            t = r[idx["time"]].strip() if "time" in idx else ""
            if t and t != "000000" and t != "00:00:00":
                t_digits = t.replace(":", "")
                d = d.replace(hour=int(t_digits[:2]), minute=int(t_digits[2:4]))
            o, h = float(r[idx["open"]]), float(r[idx["high"]])
            l, c = float(r[idx["low"]]), float(r[idx["close"]])
            v = float(r[idx["volume"]]) if "volume" in idx and r[idx["volume"]] else 0.0
        except (ValueError, IndexError):
            continue
        bars.append(_bar(d, o, h, l, c, v))
    if not bars:
        raise FeedError("Stooq returned no usable bars")
    return bars


def fetch_stooq_range(symbol: str = "xauusd", interval: str = "m5",
                      d1: "date | str | None" = None,
                      d2: "date | str | None" = None,
                      timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """Fetch an explicit [d1, d2] window. This is what a backfill needs.

    `d1`/`d2` may be `date` objects or Stooq's own "YYYYMMDD" strings. Yahoo
    cannot do this at all -- its `range` parameter is relative to *now* -- so
    an archive longer than the live window is Stooq's job.
    """
    if interval not in STOOQ_INTERVALS:
        raise FeedError(f"Stooq interval must be one of {sorted(STOOQ_INTERVALS)}")
    if d1 is None or d2 is None:
        raise FeedError("fetch_stooq_range needs both d1 and d2")
    s1 = d1.strftime("%Y%m%d") if hasattr(d1, "strftime") else str(d1)
    s2 = d2.strftime("%Y%m%d") if hasattr(d2, "strftime") else str(d2)
    if s1 > s2:
        raise FeedError(f"d1 {s1} is after d2 {s2}")
    url = STOOQ_URL.format(symbol=symbol, interval=interval, d1=s1, d2=s2)
    return parse_stooq(_get(url, timeout=timeout))


def fetch_stooq(symbol: str = "xauusd", interval: str = "m5",
                days: int = 30) -> list[dict]:
    """The trailing `days` window -- the live top-up used by refresh_data.sh."""
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    return fetch_stooq_range(symbol=symbol, interval=interval,
                             d1=(now - timedelta(days=days)).date(),
                             d2=now.date())


# ------------------------------------------------------------ caching

def _interval_seconds(interval: str | None) -> int | None:
    """'5m'/'m5' -> 300, '1h'/'h1' -> 3600; None when it cannot be parsed."""
    if not interval:
        return None
    s = interval.lower()
    num, unit = (s[:-1], s[-1]) if s[:-1].isdigit() else (s[1:], s[0])
    if not num.isdigit():
        return None
    mult = {"m": 60, "h": 3600, "d": 86400}.get(unit)
    return int(num) * mult if mult else None


def _tf_name(interval: str) -> str:
    """'5m' | 'm5' -> 'M5';  '1h' | 'h1' -> 'H1';  '1d' -> 'D1'."""
    s = interval.lower()
    if s[0] in "mhd" and s[1:].isdigit():
        return s[0].upper() + s[1:]
    if s[-1] in "mhd" and s[:-1].isdigit():
        return s[-1].upper() + s[:-1]
    return s.upper()


def write_csv(path: str | Path, bars: list[dict]) -> None:
    """Write bars in the canonical CSV format (deduplicated, sorted)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    seen, rows = set(), []
    for b in sorted(bars, key=lambda x: x["time"]):
        key = b["time"]
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "time": b["time"].strftime("%Y-%m-%d %H:%M:%S"),
            "open": f"{b['open']:g}", "high": f"{b['high']:g}",
            "low": f"{b['low']:g}", "close": f"{b['close']:g}",
            "tick_volume": f"{int(b['volume'])}", "spread": "0",
        })
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)


# ------------------------------------------------------------ merging

MAX_LEVEL_DIFF = 0.003     # 0.3 %: more than this between feeds = a different instrument
MAX_GAP_DAYS = 4           # no overlap and a hole longer than this: cannot verify continuity
MIN_OVERLAP = 5            # bars needed for a level comparison


def _read_rows(path: Path) -> list[dict]:
    """Existing CSV rows as written (strings), sorted by time; skips junk."""
    if not path.exists():
        return []
    rows = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            try:
                datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S")
                float(r["close"])
            except (KeyError, ValueError, TypeError):
                continue
            rows.append(r)
    rows.sort(key=lambda r: r["time"])
    return rows


# a feed bar is "in progress" if its close time (open + interval) is in the
# future; without an explicit interval, assume M5 (the bot's default)
DEFAULT_INTERVAL = 300
FEED_CLOCK_SKEW = 15       # seconds of tolerance for clock rounding only:
                           # a bar is complete the moment its close time passes


def drop_forming(bars: list[dict], interval: int | None = None,
                 now: datetime | None = None) -> tuple[list[dict], dict | None]:
    """Drop the candle that is still forming at the feed's timestamp.

    CORRECTED 2026-12-08: this module used to keep whole-minute bars and call
    them complete, but a poll returns the *current* candle on the grid
    (06:40:00 fetched at 06:43) with a truncated range and partial volume.
    The old engine check was odd seconds only, so that bar was traded on.
    Returns (kept, dropped_info).
    """
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    step = interval or DEFAULT_INTERVAL
    # complete the moment the close time passes; the skew allowance only
    # gives a bar the benefit of the doubt when our clock runs ahead
    skipped = {b["time"] for b in bars
               if b["time"] + timedelta(seconds=step) > now + timedelta(
                   seconds=FEED_CLOCK_SKEW)}
    kept = [b for b in bars if b["time"] not in skipped]
    info = None
    if skipped:
        t = max(skipped)
        info = {"dropped_forming": t.isoformat(timespec="minutes"),
                "reason": f"candle still forming (closes "
                          f"{(t + timedelta(seconds=step)):%H:%M} UTC)"}
    return kept, info


def merge_into(path: str | Path, new_bars: list[dict],
               now: datetime | None = None,
               interval: int | None = None) -> dict:
    """Append bars newer than the file's last bar — never rewrite history.

    Refuses (nothing written) when the new feed does not look like the same
    instrument: on overlapping timestamps the median close differs by more
    than 0.3 %, or there is no overlap and the hole is longer than 4 days or
    the price jumps > 1 % across it. In-progress candles are skipped (both
    off-grid rows and the current on-grid candle — see `drop_forming`).
    The write is atomic (tmp + rename) so a reader never sees a half file.
    """
    path = Path(path)
    old = _read_rows(path)
    new = sorted((b for b in new_bars if b["time"].second == 0),
                 key=lambda b: b["time"])
    new, forming = drop_forming(new, interval=interval, now=now)
    if not new:
        return {"added": 0, "refused": "feed returned no complete bars",
                **(forming or {})}
    if not old:
        write_csv(path, new)
        return {"added": len(new), "refused": None, "overlap": 0,
                "level_diff": None, "last": new[-1]["time"].isoformat(),
                **(forming or {})}

    old_close = {r["time"]: float(r["close"]) for r in old}
    diffs = []
    for b in new:
        k = b["time"].strftime("%Y-%m-%d %H:%M:%S")
        if k in old_close and old_close[k] > 0:
            diffs.append(abs(b["close"] - old_close[k]) / old_close[k])
    last_t = datetime.strptime(old[-1]["time"], "%Y-%m-%d %H:%M:%S")
    level = None
    if len(diffs) >= MIN_OVERLAP:
        diffs.sort()
        level = diffs[len(diffs) // 2]
        if level > MAX_LEVEL_DIFF:
            return {"added": 0, "overlap": len(diffs), "level_diff": round(level, 5),
                    "refused": f"feed differs from the existing data by "
                               f"{level:.2%} on {len(diffs)} overlapping bars — "
                               f"different instrument (futures vs spot?); "
                               f"nothing merged"}
    else:
        after = [b for b in new if b["time"] > last_t]
        if not after:
            return {"added": 0, "overlap": len(diffs), "level_diff": None,
                    "refused": None, "last": old[-1]["time"],
                    **(forming or {})}
        gap_days = (after[0]["time"] - last_t).total_seconds() / 86400
        jump = abs(after[0]["open"] - float(old[-1]["close"])) / float(old[-1]["close"])
        if gap_days > MAX_GAP_DAYS or jump > 0.01:
            return {"added": 0, "overlap": len(diffs), "level_diff": round(jump, 5),
                    "refused": f"no overlap with the existing data: hole of "
                               f"{gap_days:.1f} days and a {jump:.2%} price jump "
                               f"across it — cannot verify it is the same "
                               f"instrument; nothing merged"}

    add_by_time: dict[datetime, dict] = {}
    for b in new:
        if b["time"] > last_t:
            add_by_time.setdefault(b["time"], b)
    add = [add_by_time[t] for t in sorted(add_by_time)]
    if not add:
        return {"added": 0, "overlap": len(diffs), "level_diff": level,
                "refused": None, "last": old[-1]["time"],
                **(forming or {})}
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(path, newline="") as src, open(tmp, "w", newline="") as dst:
        head = src.readline()
        if not head.lower().startswith("time"):
            head = ",".join(COLUMNS) + "\n"
        dst.write(head)
        w = csv.DictWriter(dst, fieldnames=COLUMNS)
        for r in old:
            w.writerow({c: r.get(c, "0") for c in COLUMNS})
        for b in add:
            w.writerow({"time": b["time"].strftime("%Y-%m-%d %H:%M:%S"),
                        "open": f"{b['open']:g}", "high": f"{b['high']:g}",
                        "low": f"{b['low']:g}", "close": f"{b['close']:g}",
                        "tick_volume": f"{int(b['volume'])}", "spread": "0"})
    tmp.replace(path)
    return {"added": len(add), "overlap": len(diffs), "level_diff": level,
            "refused": None, "last": add[-1]["time"].isoformat(),
            **(forming or {})}


def _fetch(source: str, symbol: str | None, interval: str | None):
    source = source.lower()
    if source == "yahoo":
        symbol = symbol or "GC=F"
        interval = interval or "5m"
        return source, symbol, interval, fetch_yahoo(symbol, interval)
    if source == "stooq":
        symbol = symbol or "xauusd"
        interval = interval or "m5"
        return source, symbol, interval, fetch_stooq(symbol, interval)
    raise FeedError(f"unknown source '{source}' (choose yahoo or stooq)")


def sync(source: str = "yahoo", out: str | Path | None = None,
         symbol: str | None = None, interval: str | None = None,
         merge: bool = False) -> dict:
    """Fetch from a source and write the local CSV: rewrite it (default) or
    ``merge`` new bars onto the end of an existing file."""
    source, symbol, interval, bars = _fetch(source, symbol, interval)
    out = Path(out) if out else DATA / f"GOLD_{_tf_name(interval)}.csv"
    info = {"source": source, "symbol": symbol, "interval": interval,
            "bars": len(bars), "out": str(out),
            "first": bars[0]["time"].isoformat(),
            "last": bars[-1]["time"].isoformat()}
    if merge:
        info["merge"] = merge_into(out, bars,
                                   interval=_interval_seconds(interval))
    else:
        write_csv(out, bars)
    return info


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(
        prog="python3 -m gold_bot.sources",
        description="Download gold bars without MT5 (Yahoo / Stooq).")
    ap.add_argument("--source", choices=["yahoo", "stooq"], default="yahoo")
    ap.add_argument("--symbol", default=None,
                    help="Yahoo: GC=F or XAUUSD=X  ·  Stooq: xauusd")
    ap.add_argument("--interval", default=None,
                    help="Yahoo: 5m/15m/1h/1d  ·  Stooq: m5/m15/h1/d1")
    ap.add_argument("--out", default=None, help="CSV path to write")
    ap.add_argument("--check", action="store_true",
                    help="probe every source and report which this machine "
                         "can actually reach, then exit")
    ap.add_argument("--merge-into", default=None, metavar="CSV",
                    help="append only NEW bars to this file (history kept, "
                         "refuses a feed that looks like another instrument)")
    a = ap.parse_args()

    if a.check:
        print("Reachability from this machine (5s each):\n")
        targets = [
            ("yahoo GC=F  5m", "https://query1.finance.yahoo.com/v8/finance/"
             "chart/GC%3DF?interval=5m&range=5d"),
            ("yahoo GC=F  1h", "https://query1.finance.yahoo.com/v8/finance/"
             "chart/GC%3DF?interval=1h&range=3mo"),
            ("yahoo GC=F  1d", "https://query1.finance.yahoo.com/v8/finance/"
             "chart/GC%3DF?interval=1d&range=1y"),
            ("stooq xauusd m5", "https://stooq.com/q/d/l/?s=xauusd&i=m5"
             "&d1=20240101&d2=20240131"),
        ]
        ok_any = False
        for label, url in targets:
            r = probe(url, timeout=5.0)
            if r["ok"]:
                ok_any = True
                print(f"  OK        {label:18s} {r['bytes']:,} bytes")
            else:
                print(f"  BLOCKED   {label:18s} {r['error']}")
        print()
        if ok_any:
            print("Use whichever source is OK. Coarser intervals reach "
                  "further back:")
            print("  5m -> 5 days · 1h -> 3 months · 1d -> 1 year")
        else:
            print("Nothing is reachable. On this machine the only way to get "
                  "data is an")
            print("export that already exists locally (MT5, or a broker file).")
        return

    try:
        info = sync(a.source, a.merge_into or a.out, a.symbol, a.interval,
                    merge=bool(a.merge_into))
    except FeedError as e:
        raise SystemExit(f"feed error: {e}")
    print(f"{info['source']} {info['symbol']} {info['interval']}: "
          f"{info['bars']} bars  {info['first']} -> {info['last']}")
    m = info.get("merge")
    if m is None:
        print(f"written to {info['out']}")
    elif m["refused"]:
        raise SystemExit(f"REFUSED: {m['refused']}")
    else:
        print(f"merged {m['added']} new bar(s) into {info['out']}"
              + (f" (overlap {m['overlap']} bars, level diff "
                 f"{m['level_diff']:.3%})" if m.get("level_diff") is not None else "")
              + (f"; skipped forming candle {m['dropped_forming']}"
                 if m.get("dropped_forming") else ""))


if __name__ == "__main__":
    main()
