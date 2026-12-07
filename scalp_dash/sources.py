"""Ways to get gold (XAUUSD) price data without MT5.

Two live sources need nothing but a browser-less HTTP GET:

  Yahoo Finance   symbol GC=F (COMEX futures) or XAUUSD=X (spot)
                  interval 1m/5m/15m/1h/1d, range 5d..60d depending on interval
  Stooq           symbol xauusd (or xauusd.f, gold) interval m5/m15/h1/d

Both are normalised into the same CSV the dashboard and paper desk already
read:  time,open,high,low,close,tick_volume,spread

Anything fetched is written to `data/` so runs are reproducible:

    python3 -m scalp_dash.sources --source yahoo --interval 5m
    python3 -m scalp_dash.sources --source stooq --interval m5 --out data/GOLD_M5.csv

Network errors raise FeedError with a plain-language message; the rest of
the system keeps working off the local CSV either way.
"""
from __future__ import annotations

import csv
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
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


def _get(url: str, timeout: float = 20.0) -> str:
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                                    "gold-scalp/1.0 (+local)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise FeedError(f"{url.split('?')[0]} answered HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FeedError(f"no route to {url.split('/')[2]} ({e})") from e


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


def fetch_yahoo(symbol: str = "GC=F", interval: str = "5m") -> list[dict]:
    if interval not in YAHOO_INTERVALS:
        raise FeedError(f"Yahoo interval must be one of {sorted(YAHOO_INTERVALS)}")
    url = YAHOO_URL.format(symbol=urllib.parse.quote(symbol),
                           interval=interval, range=YAHOO_RANGE[interval])
    return parse_yahoo(_get(url))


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
            if t and t != "000000":
                d = d.replace(hour=int(t[:2]), minute=int(t[2:4]))
            o, h = float(r[idx["open"]]), float(r[idx["high"]])
            l, c = float(r[idx["low"]]), float(r[idx["close"]])
            v = float(r[idx["volume"]]) if "volume" in idx and r[idx["volume"]] else 0.0
        except (ValueError, IndexError):
            continue
        bars.append(_bar(d, o, h, l, c, v))
    if not bars:
        raise FeedError("Stooq returned no usable bars")
    return bars


def fetch_stooq(symbol: str = "xauusd", interval: str = "m5",
                days: int = 30) -> list[dict]:
    if interval not in STOOQ_INTERVALS:
        raise FeedError(f"Stooq interval must be one of {sorted(STOOQ_INTERVALS)}")
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    d2 = now.strftime("%Y%m%d")
    d1 = (now - timedelta(days=days)).strftime("%Y%m%d")
    url = STOOQ_URL.format(symbol=symbol, interval=interval, d1=d1, d2=d2)
    return parse_stooq(_get(url))


# ------------------------------------------------------------ caching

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


def sync(source: str = "yahoo", out: str | Path | None = None,
         symbol: str | None = None, interval: str | None = None) -> dict:
    """Fetch from a source and rewrite the local CSV cache."""
    source = source.lower()
    if source == "yahoo":
        symbol = symbol or "GC=F"
        interval = interval or "5m"
        bars = fetch_yahoo(symbol, interval)
    elif source == "stooq":
        symbol = symbol or "xauusd"
        interval = interval or "m5"
        bars = fetch_stooq(symbol, interval)
    else:
        raise FeedError(f"unknown source '{source}' (choose yahoo or stooq)")
    out = Path(out) if out else DATA / f"GOLD_{_tf_name(interval)}.csv"
    write_csv(out, bars)
    return {"source": source, "symbol": symbol, "interval": interval,
            "bars": len(bars), "out": str(out),
            "first": bars[0]["time"].isoformat(),
            "last": bars[-1]["time"].isoformat()}


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(
        prog="python3 -m scalp_dash.sources",
        description="Download gold bars without MT5 (Yahoo / Stooq).")
    ap.add_argument("--source", choices=["yahoo", "stooq"], default="yahoo")
    ap.add_argument("--symbol", default=None,
                    help="Yahoo: GC=F or XAUUSD=X  ·  Stooq: xauusd")
    ap.add_argument("--interval", default=None,
                    help="Yahoo: 5m/15m/1h/1d  ·  Stooq: m5/m15/h1/d1")
    ap.add_argument("--out", default=None, help="CSV path to write")
    a = ap.parse_args()
    try:
        info = sync(a.source, a.out, a.symbol, a.interval)
    except FeedError as e:
        raise SystemExit(f"feed error: {e}")
    print(f"{info['source']} {info['symbol']} {info['interval']}: "
          f"{info['bars']} bars  {info['first']} -> {info['last']}")
    print(f"written to {info['out']}")


if __name__ == "__main__":
    main()
