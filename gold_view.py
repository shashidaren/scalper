"""Read-only Gold price reference for the dashboard's `/gold` tab.

This view is deliberately separate from the execution engine: it never imports
`config`/`mt5_bridge`, touches engine logs, reads research CSVs, or places
trades. It is stdlib-only (plus the shared pure-Python indicators in
`btc_view`) and fails closed: when no trusted feed answers, it reports the
error and invents no price, direction or level.

Data sources (fail closed, in order)
------------------------------------
1. Optional local viewer fixtures under `data_dir` (default `data/gold_view/`:
   `XAUUSD_<tf>.csv`, `gold_<tf>.csv` or `<tf>.csv`) — exact offline/replay
   input for tests and disconnected boxes. Never a research dataset.
2. Yahoo Finance v8 chart JSON for **`GC=F`** (COMEX front-month gold) on
   `query1.finance.yahoo.com`, retried on `query2.finance.yahoo.com` when the
   first host 404s/429s/times out. `XAUUSD=X` is retired: Yahoo returns HTTP
   404 for that symbol (the old `/gold` failure), so it is never requested.
3. A public spot-price proxy (`api.gold-api.com`, keyless), fetched once per
   render, that only labels the newest **5m/15m** bar close — clearly marked as
   a *public proxy*, never XM's executable Gold CFD bid/ask. It never invents a
   bar series, never touches 1h/4h/1D or a local fixture, and its absence is
   reported (`spot_proxy_error`), not filled in.

Minute timeframes (1m → 4m)
---------------------------
Yahoo serves **1m** bars for `GC=F` (`interval=1m`, requested as a whole number
  of bars via `period1`/`period2`) and *not* 2m/3m/4m. The 1m feed is therefore
  the only sub-5m source, and **2m / 3m / 4m are aggregated from it** in
  UTC-aligned buckets (`resample_minute_bars`). Two rules keep that honest:

* the 1m feed must be verified before any derived bar is published — it needs
  at least `MIN_1M_BARS` bars, aligned 1-minute stamps, no duplicate stamps, a
  sane clock and an aggregate close that agrees with the provider's own 5m
  bucket to within `CROSS_CHECK_MAX_PCT`. If
  any of that fails, 1m-4m report `ok: False` with the reason and the rest of
  the page still renders (fail closed, never a fabricated series);
* the newest derived bar is flagged **incomplete** while its bucket window has
  not closed, and the whole block carries a **stale** flag when the newest 1m
  print is older than `STALE_AFTER_MINUTES`. Neither flag is ever hidden.

Read-only volatility / rapid-move notices (`volatility_notices`) are descriptive
observations with fixed, source-level thresholds. They are not predictions,
signals, strategy gates or evidence of edge.

Honesty about the instrument
----------------------------
`GC=F` is a COMEX futures contract (exchange hours, contract roll), not the XM
Gold CFD, not spot XAU/USD and not an execution feed. The dashboard states this
on every screen and in `/api/gold`; nothing here is a trade signal or
strategy-gate evidence.
"""
from __future__ import annotations

import csv
import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import btc_view as _indicators  # shared, pure-Python indicators and analytics

# COMEX front-month gold future: the Yahoo symbol that actually serves gold
# chart data. `XAUUSD=X` is RETIRED (Yahoo answers HTTP 404 for it, which is
# what made `/gold` show a feed error); it must not be requested again.
SYMBOL = "GC=F"
RETIRED_SYMBOLS = ("XAUUSD=X",)
DISPLAY_SYMBOL = "Gold (COMEX futures proxy)"
DEFAULT_TF = "1h"
# Sub-5-minute windows, in display order. Yahoo serves GC=F 1m natively and
# nothing between 1m and 5m, so 2m/3m/4m are aggregated from the 1m feed.
MINUTE_TFS = ("1m", "2m", "3m", "4m")
MINUTE_SOURCE_TF = "1m"
DERIVED_MINUTE_TFS = ("2m", "3m", "4m")
MINUTE_TF_ORDER = MINUTE_TFS + ("5m",)
TF_ORDER = _indicators.TF_ORDER
DISPLAY_TF_ORDER = MINUTE_TF_ORDER + tuple(tf for tf in TF_ORDER if tf != "5m")
# 2m/3m/4m also name `1m` as their Yahoo interval: they are requested as 1m
# data and aggregated. The 7-day window keeps a whole number of aggregate bars
# at the start so a bucket never straddles the requested range.
TIMEFRAMES = {
    **_indicators.TIMEFRAMES,
    "1m": {"label": "1m", "yahoo_interval": "1m", "yahoo_range": "7d"},
    "2m": {"label": "2m", "yahoo_interval": "1m", "yahoo_range": "7d",
           "derive_from": "1m", "bucket_minutes": 2},
    "3m": {"label": "3m", "yahoo_interval": "1m", "yahoo_range": "7d",
           "derive_from": "1m", "bucket_minutes": 3},
    "4m": {"label": "4m", "yahoo_interval": "1m", "yahoo_range": "7d",
           "derive_from": "1m", "bucket_minutes": 4},
}
DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data" / "gold_view"
DEFAULT_TIMEOUT_SECONDS = 5.0
CACHE_TTL_SECONDS = 60.0
MAX_BARS = 1000

# --- 1m feed verification (fail closed) ----------------------------------- #
# Everything below is fixed in source, before any live read is inspected: the
# sub-5m block either passes these checks or reports why it did not. None of
# these numbers may be relaxed to make a page look complete.
MIN_1M_BARS = 120              # 1m bars needed before a derived timeframe speaks
MIN_1M_SPAN_MINUTES = 60       # the sample must cover at least an hour
MIN_1M_ALIGNED_RATIO = 0.97    # share of adjacent stamps exactly 60 s apart
MIN_1M_UNIQUE_RATIO = 0.99     # share of distinct timestamps (no duplicates)
CROSS_CHECK_MAX_PCT = 0.35     # 1m aggregate vs 5m close, percent
# A 1m print older than this makes the sub-5m block stale (COMEX closes daily
# and at weekends, so the block is frequently "closed" rather than broken).
STALE_AFTER_MINUTES = 10
INCOMPLETE_GRACE_SECONDS = 5   # a bucket is final this long after its end

# --- read-only volatility / rapid-move notices ---------------------------- #
# Descriptive observations only, with fixed thresholds. They are NOT
# predictions, signals, strategy parameters or gate evidence, and flipping one
# is a display decision recorded in a doc, not a tune on inspected research.
NOTICE_FAST_BAR_MULT = 2.5       # last 5m bar range vs trailing 5m ATR(14)
NOTICE_VOL_EXPANSION_RATIO = 1.5  # ATR(14) vs trailing-50-bar ATR mean
NOTICE_RANGE_EXPANSION = 0.80    # 15m range vs 24h range
NOTICE_MIN_GAP_PCT = 0.60        # a jump between prints this large flags a gap
VOL_NOTICE_LABELS = ("Rapid move", "Volatility expansion", "Range expansion", "Price gap")

# Yahoo Finance chart hosts, tried in order. query1 is the primary host the BTC
# view uses; query2 is the documented fallback for a host-level 404/429/outage.
YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")

# Public, keyless spot quote used only to label the newest bar. It is a
# reference price from a third party — never XM's bid/ask, never an order.
SPOT_PROXY_URL = "https://api.gold-api.com/price/XAU"
SPOT_PROXY_PROVIDER = "api.gold-api.com"
SPOT_PROXY_LABEL = "Public spot price proxy (api.gold-api.com)"
PROXY_LABEL = "Public gold price proxy"
SPOT_OVERLAY_TFS = ("5m", "15m")      # only intraday bars get the live overlay
SPOT_QUOTE_TTL_SECONDS = 30.0

PROXY_NOTE = (
    "Public COMEX gold futures (GC=F) candles with a public spot quote "
    "cross-check. A read-only reference, never the XM Gold CFD bid/ask, an "
    "execution feed, a trade signal, or strategy-gate evidence."
)
TIMEFRAME_NOTE = (
    "1m / 5m / 15m / 1h / 1D are exchange-session futures bars (sessions are "
    "partial); 2m / 3m / 4m are aggregated from the 1m feed in UTC buckets and "
    "4h is resampled from 1h."
)
MINUTE_NOTE = (
    "Sub-5m candles are built from Yahoo Finance GC=F 1m bars (1m native; "
    "2m/3m/4m aggregated in UTC buckets). The newest bar of an unclosed bucket "
    "is flagged incomplete. A public futures proxy — not XM Gold CFD prices, "
    "not a tick or execution feed."
)
CROSS_CHECK_NOTE = (
    "Derived candles are published only when the 1m feed passes every check "
    "(bar count, 1-minute alignment, no duplicates, close agreement with 5m). "
    "A failed check removes 1m–4m and states why; nothing is interpolated."
)
INSTRUMENT_NOTE = (
    "Gold price reference only: Yahoo Finance GC=F futures proxy plus a public "
    "spot cross-check; not the XM Gold CFD bid/ask or execution feed."
)
EXECUTION_NOTE = (
    "Futures proxy versus executable price: GC=F is a COMEX futures print with "
    "exchange hours, a contract basis and roll dates. XM's Gold CFD (XAUUSD on "
    "MT5) is a separate bid/ask with its own spread, swap and stop levels. "
    "Levels and % moves on this page are NOT executable XM prices and must not "
    "be copied into an order."
)
WARNINGS_NOTE = (
    "Read-only observations of the futures proxy tape: unusual volatility or a "
    "rapid move that has already printed. They are not predictions, signals, "
    "recommendations, trade filters or strategy-gate evidence, and they change "
    "no engine behaviour."
)
SOURCE_DESCRIPTIONS = {
    "1m": "Yahoo Finance GC=F 1m futures bars (native)",
    "2m": "Yahoo Finance GC=F 1m bars aggregated to 2m UTC buckets",
    "3m": "Yahoo Finance GC=F 1m bars aggregated to 3m UTC buckets",
    "4m": "Yahoo Finance GC=F 1m bars aggregated to 4m UTC buckets",
    "5m": "Yahoo Finance GC=F 5m futures bars (native)",
    "15m": "Yahoo Finance GC=F 15m futures bars (native)",
    "1h": "Yahoo Finance GC=F 1h futures bars (native)",
    "4h": "Yahoo Finance GC=F 1h bars resampled to 4h UTC buckets",
    "1d": "Yahoo Finance GC=F 1d futures bars (native)",
}
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) ScalperGoldPriceRef/1.0"


def _num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


class BarCache:
    """Small thread-safe in-memory cache, isolated from the BTC view cache."""
    def __init__(self, ttl_seconds: float = CACHE_TTL_SECONDS):
        self.ttl_seconds = float(ttl_seconds)
        self._lock = threading.Lock()
        self._data: dict[str, tuple[float, dict]] = {}

    def get(self, tf: str):
        with self._lock:
            item = self._data.get(tf)
            if not item:
                return None
            expires, payload = item
            if time.time() >= expires:
                self._data.pop(tf, None)
                return None
            return payload

    def put(self, tf: str, payload: dict):
        with self._lock:
            self._data[tf] = (time.time() + self.ttl_seconds, payload)

    def clear(self):
        with self._lock:
            self._data.clear()


_CACHE = BarCache()
# One public quote serves every timeframe; a failure is cached too (as None)
# so an offline box makes at most one proxy attempt per minute, not four.
_SPOT_CACHE = BarCache(ttl_seconds=SPOT_QUOTE_TTL_SECONDS)
_SPOT_KEY = "quote"
_SPOT_MISS = {"unavailable": True}


def normalize_tf(tf: str | None) -> str:
    """Map a request to a Gold timeframe, including the 1m–4m windows."""
    key = str(tf or DEFAULT_TF).strip().lower()
    return key if key in TIMEFRAMES else DEFAULT_TF


def _load_local(data_dir: Path | str | None, tf: str):
    if not data_dir:
        return None
    root = Path(data_dir)
    if not root.is_dir():
        return None
    path = next((p for p in (root / f"XAUUSD_{tf}.csv", root / f"gold_{tf}.csv", root / f"{tf}.csv") if p.is_file()), None)
    if path is None:
        return None
    bars = []
    try:
        with path.open(newline="", errors="replace") as handle:
            reader = csv.DictReader(handle)
            keys = {str(k).strip().lstrip("\ufeff").lower(): k for k in (reader.fieldnames or [])}
            t_key = keys.get("time") or keys.get("date") or keys.get("datetime")
            cols = [keys.get(k) for k in ("open", "high", "low", "close")]
            v_key = keys.get("volume") or keys.get("tick_volume")
            if not t_key or not all(cols):
                return None
            for row in reader:
                try:
                    o, h, low, close = (float(row[k]) for k in cols)
                    volume = float(row[v_key]) if v_key and row.get(v_key) else 0.0
                    if (not all(math.isfinite(x) for x in (o, h, low, close, volume))
                            or close <= 0 or low <= 0 or h < max(o, close)
                            or low > min(o, close)):
                        continue
                    bars.append({"time": str(row.get(t_key, "")).strip(), "open": o, "high": h,
                                 "low": low, "close": close, "volume": max(0.0, volume)})
                except (TypeError, ValueError):
                    continue
    except OSError:
        return None
    return ({"symbol": SYMBOL, "bars": bars, "source": "local gold_view CSV",
             "market": "local fixture",
             "meta": {"name": "Gold (local fixture)", "currency": "USD",
                      "exchange": "local fixture"}}
            if len(bars) >= 2 else None)


def chart_url(host: str, symbol: str, tf: str,
              period1: int | None = None, period2: int | None = None) -> str:
    """Build the v8 chart URL for one host (exported so tests can pin it).

    `period1`/`period2` are optional UNIX seconds. They are used for the
    resampled timeframes so an aggregate bucket only ever contains prints from
    inside the requested range (a plain 5d range would clip the oldest bucket).
    """
    spec = TIMEFRAMES[tf]
    if not spec.get("yahoo_interval"):
        raise ValueError(f"Yahoo does not natively serve {tf}")
    qsym = urllib.parse.quote(symbol, safe="")
    if period1 is not None and period2 is not None:
        return (f"https://{host}/v8/finance/chart/{qsym}"
                f"?interval={spec['yahoo_interval']}&period1={int(period1)}"
                f"&period2={int(period2)}&includePrePost=false")
    return (f"https://{host}/v8/finance/chart/{qsym}"
            f"?interval={spec['yahoo_interval']}&range={spec['yahoo_range']}")


# Only the 1m-sourced windows are requested as bounded windows; the native 5m
# and slower intervals keep their original `range=` request shape.
MINUTE_BAR_SECONDS = {"1m": 60, "2m": 120, "3m": 180, "4m": 240}


def minute_periods(tf: str, now: datetime | None = None) -> tuple[int, int]:
    """UNIX second window to request for a 1m-sourced timeframe.

    A whole number of bars is requested (`bars = range / tf`) so aggregating the
    oldest bucket never mixes in a print from before `period1`.
    """
    minutes = int(MINUTE_BAR_SECONDS[tf] / 60)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    span_minutes = int(TIMEFRAMES[tf]["yahoo_range"].rstrip("d")) * 1440
    span_minutes -= span_minutes % minutes
    period2 = int(current.timestamp())
    return period2 - span_minutes * 60, period2


def _fetch_yahoo(tf: str, timeout: float = DEFAULT_TIMEOUT_SECONDS,
                 now: datetime | None = None):
    """GC=F candles, query1 -> query2 host fallback. Raises with every error."""
    errors = []
    windowed = tf in MINUTE_BAR_SECONDS
    for host in YAHOO_HOSTS:
        try:
            if windowed:
                period1, period2 = minute_periods(tf, now)
                url = chart_url(host, SYMBOL, tf, period1=period1, period2=period2)
            else:
                url = chart_url(host, SYMBOL, tf)
            req = urllib.request.Request(url, headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
            })
            with urllib.request.urlopen(req, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
            parsed = _indicators.parse_yahoo_chart(payload, SYMBOL)
            parsed["bars"] = parsed.get("bars", [])[-MAX_BARS:]
            parsed["meta"] = {
                **(parsed.get("meta") or {}),
                "name": f"Gold futures ({SYMBOL})",
                "symbol": SYMBOL,
                "host": host,
            }
            parsed["market"] = "COMEX futures (exchange hours)"
            parsed["source"] = f"Yahoo Finance {SYMBOL} futures proxy"
            return parsed
        except urllib.error.HTTPError as exc:
            errors.append(f"{host}: HTTP {exc.code}")
        except Exception as exc:                       # noqa: BLE001 — report all
            errors.append(f"{host}: {type(exc).__name__}: {exc}")
    raise RuntimeError("; ".join(errors) or "Yahoo Finance unavailable")


def _fetch_spot_proxy(timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    """Public spot quote (`price` only); never a series, never an order price."""
    req = urllib.request.Request(SPOT_PROXY_URL, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8", "replace"))
    price = _num((payload or {}).get("price")) if isinstance(payload, dict) else None
    if price is None or price <= 0:
        raise ValueError("no usable price in the public spot-proxy response")
    updated = str(payload.get("updatedAt") or "").strip()
    return {
        "price": round(price, 2),
        "updated_at": updated or None,
        "provider": SPOT_PROXY_PROVIDER,
        "symbol": str(payload.get("symbol") or "XAU"),
        "label": SPOT_PROXY_LABEL,
    }


def spot_quote(*, cache: BarCache | None = None, refresh: bool = False,
               timeout: float = DEFAULT_TIMEOUT_SECONDS, fetcher=None) -> dict:
    """Shared public spot quote: {'ok': True, **quote} or {'ok': False, 'error': ...}."""
    if cache is not None and not refresh:
        cached = cache.get(_SPOT_KEY)
        if cached is not None:
            return ({"ok": False, "error": "public spot proxy unavailable (cached miss)"}
                    if cached.get("unavailable") else {"ok": True, **cached})
    try:
        quote = fetcher(timeout) if fetcher is not None else _fetch_spot_proxy(timeout)
    except Exception as exc:                           # noqa: BLE001 — fail closed
        if cache is not None:
            cache.put(_SPOT_KEY, dict(_SPOT_MISS))
        return {"ok": False, "error": f"public spot proxy: {exc}"}
    if cache is not None:
        cache.put(_SPOT_KEY, dict(quote))
    return {"ok": True, **quote}


def apply_spot_proxy(parsed: dict, spot: dict) -> dict:
    """Label the newest bar with the public spot quote.

    The bar's O/H/L stay the futures print except that the envelope is widened
    to contain the quote (the live bar may not have printed it yet); the close
    becomes the quoted price and the bar is flagged, so nothing is presented as
    an unlabelled futures print.
    """
    bars = list(parsed.get("bars") or [])
    price = _num((spot or {}).get("price"))
    if not bars or price is None or price <= 0:
        return parsed
    last = dict(bars[-1])
    last["close"] = price
    last["high"] = max(float(last["high"]), price)
    last["low"] = min(float(last["low"]), price)
    last["proxy_spot"] = True
    bars[-1] = last
    return {
        **parsed,
        "bars": bars,
        "source": f"{parsed.get('source')} + public spot proxy",
        "spot_proxy": spot,
        "spot_note": ("Newest intraday bar close is the public spot quote "
                      f"({SPOT_PROXY_PROVIDER}); earlier bars are the futures "
                      "print. A public price proxy, not XM's bid/ask."),
    }


# --------------------------------------------------------------------------- #
# sub-5m support: 1m verification, UTC aggregation, incomplete / stale flags
# --------------------------------------------------------------------------- #
def _utc_now(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    return current.replace(tzinfo=timezone.utc) if current.tzinfo is None else current


def _parse_utc(text) -> datetime | None:
    """Parse a bar stamp as UTC (never local time)."""
    parsed = _indicators._parse_bar_dt(text)
    return parsed.replace(tzinfo=timezone.utc) if parsed is not None else None


def _fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")


def resample_minute_bars(bars: list[dict], bucket_minutes: int) -> list[dict]:
    """Aggregate chronological 1m bars into UTC-aligned `bucket_minutes` bars.

    Buckets are aligned to the epoch (a 2m bar always starts on an even minute,
    a 4m bar on a multiple of four), so the same 1m print always lands in the
    same bucket however the request was made. Bars with an unparseable stamp or
    a non-positive range are skipped rather than repaired.
    """
    if bucket_minutes < 1:
        raise ValueError("bucket_minutes must be >= 1")
    seconds = int(bucket_minutes) * 60
    buckets: dict[int, dict] = {}
    for bar in bars or []:
        dt = _parse_utc((bar or {}).get("time"))
        if dt is None:
            continue
        try:
            o, h, low, c = (float(bar[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(x) for x in (o, h, low, c)) or c <= 0 or low <= 0:
            continue
        stamp = int(dt.timestamp())
        start = stamp - (stamp % seconds)
        current = buckets.get(start)
        if current is None:
            buckets[start] = {
                "time": _fmt_utc(datetime.fromtimestamp(start, tz=timezone.utc)),
                "open": o, "high": h, "low": low, "close": c,
                "volume": max(0.0, float(bar.get("volume") or 0.0)),
                "bars": 1, "start": start,
            }
        else:
            current["high"] = max(current["high"], h)
            current["low"] = min(current["low"], low)
            current["close"] = c
            current["volume"] += max(0.0, float(bar.get("volume") or 0.0))
            current["bars"] += 1
    return [buckets[key] for key in sorted(buckets)]


def check_1m_feed(bars: list[dict], *, now: datetime | None = None,
                  bars_5m: list[dict] | None = None) -> dict:
    """Decide whether the 1m feed may be trusted for a derived timeframe.

    Returns `{'ok': True, ...provenance}` or `{'ok': False, 'reason': ...}`.
    Every check is a hard gate: a failure removes 1m–4m from the page rather
    than publishing an aggregate built on a broken feed.
    """
    stats = {
        "bars": len(bars or []),
        "min_required_bars": MIN_1M_BARS,
        "min_required_span_minutes": MIN_1M_SPAN_MINUTES,
    }
    if len(bars or []) < MIN_1M_BARS:
        return {**stats, "ok": False,
                "reason": (f"1m feed has {len(bars or [])} bars; at least "
                           f"{MIN_1M_BARS} are required before 1m-4m are published.")}
    stamps = [_parse_utc(b.get("time")) for b in bars]
    if any(s is None for s in stamps):
        return {**stats, "ok": False,
                "reason": "1m feed contains bars with unparseable timestamps."}
    ordered = sorted(stamps)
    span_minutes = (ordered[-1] - ordered[0]).total_seconds() / 60.0
    stats["span_minutes"] = round(span_minutes, 1)
    if span_minutes < MIN_1M_SPAN_MINUTES:
        return {**stats, "ok": False,
                "reason": (f"1m feed spans {span_minutes:.0f} min; "
                           f"{MIN_1M_SPAN_MINUTES} min are required.")}
    gaps = [(ordered[i + 1] - ordered[i]).total_seconds() for i in range(len(ordered) - 1)]
    aligned = sum(1 for gap in gaps if gap == 60.0)
    aligned_ratio = aligned / len(gaps) if gaps else 0.0
    unique_ratio = len(set(ordered)) / len(ordered)
    stats.update({"aligned_ratio": round(aligned_ratio, 4),
                  "unique_ratio": round(unique_ratio, 4)})
    if aligned_ratio < MIN_1M_ALIGNED_RATIO:
        return {**stats, "ok": False,
                "reason": (f"only {aligned_ratio * 100:.1f}% of 1m stamps are one "
                           "minute apart; the feed is not a clean 1m series.")}
    if unique_ratio < MIN_1M_UNIQUE_RATIO:
        return {**stats, "ok": False,
                "reason": "1m feed contains duplicate timestamps."}

    stats["last_bar_time"] = bars[-1].get("time")
    last_dt = stamps[-1] if stamps[-1] is not None else None
    if last_dt is not None:
        age_minutes = (_utc_now(now) - last_dt).total_seconds() / 60.0
        stats["age_minutes"] = round(age_minutes, 1)
        if age_minutes < -2.0:
            return {**stats, "ok": False,
                    "reason": ("the newest 1m bar is dated in the future "
                               f"({age_minutes:.1f} min ahead); timestamps disagree "
                               "with this host's clock.")}

    # Cross-check: aggregate the 1m feed into the 5m bucket it shares with the
    # provider's own 5m feed and compare the two closes. Comparing like-for-like
    # buckets keeps the check honest during fast moves, where a fresh 1m print
    # and a five-minute-old 5m close can legitimately differ.
    agreed = None
    if bars_5m:
        native: dict[str, float] = {}
        for bar_5m in bars_5m:
            dt = _parse_utc((bar_5m or {}).get("time"))
            close = _num((bar_5m or {}).get("close"))
            if dt is not None and close:
                native[_fmt_utc(dt)] = close
        derived = {b["time"]: b["close"] for b in resample_minute_bars(bars, 5)}
        shared = sorted(set(native) & set(derived))[-3:]
        if shared:
            bucket = shared[-1]
            reference = native[bucket]
            diff_pct = abs(derived[bucket] - reference) / reference * 100.0
            stats["cross_check_pct"] = round(diff_pct, 3)
            stats["cross_check_bucket"] = bucket
            if diff_pct > CROSS_CHECK_MAX_PCT:
                return {**stats, "ok": False,
                        "reason": (f"The 1m feed aggregates to a {bucket} UTC 5m close "
                                   f"of {derived[bucket]:.2f}, but the 5m feed says "
                                   f"{reference:.2f} ({diff_pct:.2f}% apart, limit "
                                   f"{CROSS_CHECK_MAX_PCT}%); the two feeds are not "
                                   "describing the same tape.")}
            agreed = round(100.0 - diff_pct, 2)
    stats["cross_check_ok"] = True if agreed is not None else None
    return {**stats, "ok": True}


def annotate_minute_bars(bars: list[dict], tf: str, *, now: datetime | None = None,
                         market: str = "COMEX futures") -> dict:
    """Flag the newest bar when its bucket is still forming, plus stale data.

    An incomplete bar is the normal live state (the bucket has not closed yet);
    it is labelled, never hidden and never treated as a finished candle.
    """
    seconds = int(MINUTE_BAR_SECONDS[tf])
    current = _utc_now(now)
    now_stamp = current.timestamp()
    out = []
    for bar in bars or []:
        dt = _parse_utc(bar.get("time"))
        if dt is None:
            continue
        start = int(dt.timestamp())
        closed_at = start + seconds
        out.append({
            "time": bar["time"],
            "open": _num(bar["open"]), "high": _num(bar["high"]),
            "low": _num(bar["low"]), "close": _num(bar["close"]),
            "volume": max(0.0, _num(bar.get("volume")) or 0.0),
            "minute_bars": int(bar.get("bars") or 1),
            "bucket_start": bar["time"],
            "bucket_end": _fmt_utc(datetime.fromtimestamp(closed_at, tz=timezone.utc)),
            "incomplete": (now_stamp < closed_at - INCOMPLETE_GRACE_SECONDS),
        })
    last_dt = _parse_utc((bars or [{}])[-1].get("time")) if bars else None
    age_minutes = ((current - last_dt).total_seconds() / 60.0) if last_dt else None
    stale = age_minutes is None or age_minutes > STALE_AFTER_MINUTES
    last = out[-1] if out else None
    return {
        "bars": out,
        "incomplete": bool(last and last["incomplete"]),
        "incomplete_bar": last if (last and last["incomplete"]) else None,
        "stale": stale,
        "age_minutes": None if age_minutes is None else round(age_minutes, 1),
        "stale_after_minutes": STALE_AFTER_MINUTES,
        "last_bar_time": last["time"] if last else None,
        "market": market,
    }


def _stale_market_note(now: datetime | None = None) -> str:
    """Explain a stale sub-5m feed without pretending to know the cause."""
    current = _utc_now(now)
    weekday, hour = current.weekday(), current.hour
    weekend = weekday >= 5 or (weekday == 6) or (weekday == 4 and hour >= 22)
    if weekend:
        return ("No fresh 1m prints: the COMEX gold session is closed for the "
                "weekend. The candles shown are the last session's, not live.")
    if hour < 1:
        return ("No fresh 1m prints: the COMEX gold session is in its daily "
                "settlement break. The candles shown are the last session's.")
    return ("No fresh 1m prints: the feed may be delayed, the session may be "
            "closed, or the host's request failed. Treat every 1m-4m candle as "
            "historical until a new bar appears.")


# --------------------------------------------------------------------------- #
# read-only volatility / rapid-move notices (observations, never predictions)
# --------------------------------------------------------------------------- #
def _pct_change(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b <= 0:
        return None
    return (a - b) / b * 100.0


def compute_volatility_notices(*, bars_1m: list[dict] | None = None,
                               bars_5m: list[dict] | None = None,
                               bars_15m: list[dict] | None = None,
                               now: datetime | None = None) -> dict:
    """Descriptive tape observations from the futures proxy, fail closed.

    Nothing here is a signal, a prediction, a filter or a gate. Each item says
    what has already printed and by how much against a fixed threshold. With
    no 5m feed the result is `available: False` and zero notices.
    """
    base = {
        "available": False,
        "notices": [],
        "labels": list(VOL_NOTICE_LABELS),
        "note": WARNINGS_NOTE,
        "thresholds": {
            "fast_bar_atr_mult": NOTICE_FAST_BAR_MULT,
            "vol_expansion_ratio": NOTICE_VOL_EXPANSION_RATIO,
            "range_expansion_of_24h": NOTICE_RANGE_EXPANSION,
            "min_gap_pct": NOTICE_MIN_GAP_PCT,
        },
        "reason": "No 5m futures feed to observe.",
        "observed_at": _utc_now(now).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }
    bars_5m = bars_5m or []
    if not bars_5m:
        return base
    if len(bars_5m) < 20:
        return {**base, "reason": "Fewer than 20 5m futures bars; no observation is made."}
    notices = []

    atr_all = _indicators.atr_series(bars_5m, 14)
    atr14 = atr_all[-1] if atr_all else None
    last = bars_5m[-1]
    last_range = float(last["high"]) - float(last["low"])
    if atr14 and atr14 > 0:
        multiple = last_range / atr14
        if multiple >= NOTICE_FAST_BAR_MULT:
            direction = "up" if float(last["close"]) >= float(last["open"]) else "down"
            notices.append({
                "key": "fast_bar", "label": "Rapid move", "severity": "elevated",
                "bar_time": last.get("time"),
                "observed": f"{multiple:.2f}× ATR(14)",
                "detail": (f"The newest 5m futures bar has already printed a "
                           f"${last_range:,.2f} range ({multiple:.2f}× the 5m "
                           f"ATR(14) of ${atr14:,.2f}) and closed {direction}."),
            })
    valid_atr = [v for v in atr_all if v is not None and v > 0]
    if len(valid_atr) >= 20:
        trailing = valid_atr[-51:-1] if len(valid_atr) >= 21 else valid_atr[:-1]
        mean = sum(trailing) / len(trailing) if trailing else 0.0
        if mean > 0 and valid_atr[-1] / mean >= NOTICE_VOL_EXPANSION_RATIO:
            notices.append({
                "key": "vol_expansion", "label": "Volatility expansion",
                "severity": "info", "bar_time": last.get("time"),
                "observed": f"{valid_atr[-1] / mean:.2f}× the trailing mean",
                "detail": (f"5m ATR(14) is ${valid_atr[-1]:,.2f}, "
                           f"{valid_atr[-1] / mean:.2f}× its trailing "
                           f"{len(trailing)}-bar mean — range is expanding."),
            })
    if bars_15m and len(bars_15m) >= 6 and len(bars_5m) >= 10:
        window = bars_15m[-4:]                       # last hour of 15m prints
        window_high = max(float(b["high"]) for b in window)
        window_low = min(float(b["low"]) for b in window)
        window_range = window_high - window_low
        day = bars_5m[-288:]
        day_high = max(float(b["high"]) for b in day)
        day_low = min(float(b["low"]) for b in day)
        day_range = day_high - day_low
        if day_range > 0 and window_range / day_range >= NOTICE_RANGE_EXPANSION:
            notices.append({
                "key": "range_expansion", "label": "Range expansion",
                "severity": "info", "bar_time": window[-1].get("time"),
                "observed": f"{window_range / day_range * 100:.0f}% of the 24h range",
                "detail": (f"The last hour of 15m futures prints spans "
                           f"${window_range:,.2f} — "
                           f"{window_range / day_range * 100:.0f}% of the 24h range "
                           f"(${day_range:,.2f})."),
            })
    if bars_1m and len(bars_1m) >= 2:
        prev_close = _num(bars_1m[-2].get("close"))
        cur_close = _num(bars_1m[-1].get("open"))
        jump = _pct_change(cur_close, prev_close)
        if jump is not None and abs(jump) >= NOTICE_MIN_GAP_PCT:
            notices.append({
                "key": "gap", "label": "Price gap", "severity": "elevated",
                "bar_time": bars_1m[-1].get("time"),
                "observed": f"{jump:+.2f}% between prints",
                "detail": (f"The newest 1m print opened {jump:+.2f}% away from the "
                           "previous close — a jump between prints, often around a "
                           "session break or a data gap."),
            })
    return {
        **base, "available": True, "notices": notices,
        "count": len(notices),
        "reason": None if notices else (
            "All four fixed thresholds are below their limit on the current tape."),
        "observed_at": _utc_now(now).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }


def fetch_bars(tf: str, *, data_dir=DEFAULT_DATA_DIR, live_fetch=True,
               cache: BarCache | None = _CACHE, refresh=False,
               timeout=DEFAULT_TIMEOUT_SECONDS, fetcher=None):
    """Return {'ok': True, ...} or {'ok': False, 'tf': ..., 'error': ...}.

    Read order: local fixture -> TTL cache -> injected `fetcher` (tests) ->
    live `GC=F` candles on Yahoo (query1, then query2). The public spot quote
    is applied once per `build()`, never to a local fixture.
    """
    local = _load_local(data_dir, tf)
    if local:
        return {"ok": True, **local}
    if cache is not None and not refresh:
        cached = cache.get(tf)
        if cached is not None:
            return {"ok": True, **cached, "cached": True}
    if fetcher is not None:
        try:
            result = fetcher(tf)
            if not result or not result.get("bars"):
                raise ValueError("no bars returned")
            if cache is not None:
                cache.put(tf, result)
            return {"ok": True, **result}
        except Exception as exc:
            return {"ok": False, "tf": tf, "error": str(exc)}
    if not live_fetch:
        return {"ok": False, "tf": tf, "error": "Live Gold feed disabled and no local gold_view CSV found"}

    try:
        result = _fetch_yahoo(tf, timeout)
    except Exception as exc:
        return {"ok": False, "tf": tf, "error": f"Yahoo Finance {SYMBOL}: {exc}"}
    if cache is not None:
        cache.put(tf, result)
    return {"ok": True, **result}


def compute_manual_5m_guide(result: dict, now: datetime | None = None) -> dict:
    """Illustrative futures-only levels, not Gold CFD orders or signals.

    Use the unmodified futures candles, never the synthetic spot overlay. A
    recent bar is required; exchange closures and stale feeds fail closed.
    """
    bars = result.get("bars") or []
    unavailable = {"available": False, "bars": len(bars)}
    if not result.get("ok") or len(bars) < 20:
        return {**unavailable, "reason": "Need at least 20 Gold 5m candles from the reference feed."}
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    timestamp = _indicators._parse_bar_dt(bars[-1].get("time"))
    if timestamp is None or not -60 <= (current - timestamp).total_seconds() <= 900:
        return {**unavailable, "reason": "5m candle is stale or its timestamp is invalid; refresh and check market hours."}
    atr = _indicators.atr_series(bars, 14)[-1]
    price = _num(bars[-1].get("close"))
    if atr is None or not math.isfinite(atr) or atr <= 0 or price is None or price <= 0:
        return {**unavailable, "reason": "Valid 5m price and non-zero ATR(14) are required."}
    entry = round(price, 2)
    risk = round(1.5 * atr, 2)
    if risk < 0.01 or entry - 2.5 * risk <= 0:
        return {**unavailable, "reason": "ATR or price cannot produce valid reference levels."}
    def scenario(side, sign):
        return {"side": side, "entry": entry, "sl": round(entry - sign * risk, 2),
                "tp1": round(entry + sign * 1.5 * risk, 2),
                "tp2": round(entry + sign * 2.5 * risk, 2)}
    return {"available": True, "bars": len(bars), "last_bar_time": bars[-1]["time"],
            "source": result.get("source", "Gold reference feed"), "atr14": round(atr, 2),
            "risk_distance": risk, "buy": scenario("BUY", 1), "sell": scenario("SELL", -1)}


def compute_gold_playbook(fetched: dict, guide: dict, now: datetime | None = None) -> dict:
    """Bitcoin's display heuristics on raw gold futures, never broker signals.

    BTC's absolute spread thresholds and position-sizing assumptions are not
    valid for gold. Withhold the spread check instead of inventing a value.
    All three timeframes must be fresh; the 5m bar may still be forming.
    """
    unavailable = {"available": False, "reason": "Fresh 5m, 15m and 1h futures candles are required for the pattern guide."}
    if not guide.get("available"):
        return {**unavailable, "reason": guide.get("reason", unavailable["reason"])}
    current = _utc_now(now)
    rows = {}
    for tf, max_age in (("5m", 900), ("15m", 2700), ("1h", 10800)):
        result = fetched.get(tf) or {}
        bars = result.get("bars") or []
        timestamp = _indicators._parse_bar_dt(bars[-1].get("time")) if bars else None
        if (not result.get("ok") or len(bars) < 20 or timestamp is None
                or not -60 <= (current - timestamp).total_seconds() <= max_age):
            return {**unavailable, "reason": f"{tf} futures feed is missing, stale or has fewer than 20 candles."}
        rows[tf] = _indicators.analyze_timeframe(
            bars, tf=tf, source=result.get("source", "Gold futures"), symbol=SYMBOL, name="Gold")
    bars = fetched["5m"]["bars"]
    radar = _indicators.compute_downside_radar(bars, rows)
    radar["note"] = "Unvalidated display-only downside pressure heuristic on gold futures, not a prediction or trading signal."
    radar["latency_note"] = "The page polls the futures guide every 60 seconds; moves between samples can be missed."
    radar.pop("history", None)  # BTC's coincidence calculation is not gold validation.
    playbook = _indicators.compute_manual_5m_guide(bars, rows, radar=radar, reference_spread=None)
    if not playbook.get("available"):
        return playbook
    # Never publish invalid or non-positive reference levels.
    for key in ("pullback", "breakout", "sell_reference"):
        plan = playbook[key]
        levels = [plan.get(field) for field in ("entry", "sl", "tp1", "tp2", "zone_low", "zone_high")]
        if not all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in levels):
            return {**unavailable, "reason": "Gold futures cannot produce valid positive reference levels."}
        if not (plan["sl"] < plan["entry"] < plan["tp1"] < plan["tp2"] if plan["side"] == "BUY"
                else plan["tp2"] < plan["tp1"] < plan["entry"] < plan["sl"]):
            return {**unavailable, "reason": "Gold futures reference levels failed the geometry check."}
        # BTC sizing assumes BTC contract units and a BTC spread; never expose it for gold.
        plan.pop("sizing", None)
    if playbook["status"] == "BUY READY":
        playbook["action_note"] = "The BTC-style price pattern is present on the gold futures proxy; spread, news, market hours and broker execution have not been checked."
    return playbook

def _fetch_minute(tf: str, *, data_dir, live_fetch, cache, refresh, timeout,
                  fetcher, now) -> dict:
    """Fetch one sub-5m timeframe, deriving 2m/3m/4m from a verified 1m feed."""
    local = _load_local(data_dir, tf)
    if local:
        return {"ok": True, **local}
    if cache is not None and not refresh:
        cached = cache.get(tf)
        if cached is not None:
            return {"ok": True, **cached, "cached": True}
    if fetcher is not None:
        try:
            result = fetcher(tf)
            if not result or not result.get("bars"):
                raise ValueError("no bars returned")
            if cache is not None:
                cache.put(tf, result)
            return {"ok": True, **result}
        except Exception as exc:                       # noqa: BLE001 — fail closed
            return {"ok": False, "tf": tf, "error": str(exc)}
    if not live_fetch:
        return {"ok": False, "tf": tf,
                "error": "Live Gold feed disabled and no local gold_view CSV found"}
    try:
        result = _fetch_yahoo(tf, timeout, now=now)
    except Exception as exc:                           # noqa: BLE001 — fail closed
        return {"ok": False, "tf": tf, "error": f"Yahoo Finance {SYMBOL}: {exc}"}
    if cache is not None:
        cache.put(tf, result)
    return {"ok": True, **result}


def build(*, tf: str | None = None, refresh: bool = False,
          data_dir: Path | str | None = DEFAULT_DATA_DIR, live_fetch: bool = True,
          cache: BarCache | None = _CACHE, timeout: float = DEFAULT_TIMEOUT_SECONDS,
          fetcher=None, now: datetime | None = None,
          spot_cache: BarCache | None = _SPOT_CACHE,
          spot_fetcher=None) -> dict:
    """Build read-only Gold price and multi-timeframe analytics."""
    tf_key = normalize_tf(tf)
    direct_tfs = ("5m", "15m", "1h", "1d")

    # Sub-5m block first: one 1m read verifies the feed and feeds the derived
    # windows, so 1m/2m/3m/4m can never disagree with each other.
    fetched: dict[str, dict] = {}
    minute = _fetch_minute(MINUTE_SOURCE_TF, data_dir=data_dir,
                           live_fetch=live_fetch, cache=cache, refresh=refresh,
                           timeout=timeout, fetcher=fetcher, now=now)
    fetched[MINUTE_SOURCE_TF] = minute
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {key: pool.submit(fetch_bars, key, data_dir=data_dir,
                    live_fetch=live_fetch, cache=cache, refresh=refresh,
                    timeout=timeout, fetcher=fetcher) for key in direct_tfs}
        fetched.update({key: future.result() for key, future in futures.items()})

    # Verify the 1m feed against the 5m feed before any derived bar exists.
    feed_check = check_1m_feed(minute.get("bars") or [], now=now,
                               bars_5m=(fetched.get("5m") or {}).get("bars"))
    minute_block = {
        "available": False, "source_tf": MINUTE_SOURCE_TF,
        "source_label": SOURCE_DESCRIPTIONS[MINUTE_SOURCE_TF],
        "timeframes": list(MINUTE_TFS),
        "derived": list(DERIVED_MINUTE_TFS),
        "feed_ok": bool(feed_check.get("ok")),
        "feed_check": feed_check,
        "feed_error": None if feed_check.get("ok") else (
            minute.get("error") or feed_check.get("reason")),
        "note": MINUTE_NOTE,
        "cross_check_note": CROSS_CHECK_NOTE,
        "bars_by_tf": {}, "incomplete": {}, "stale": None,
        "market": (minute.get("market") or "COMEX futures") if minute.get("ok") else None,
        "source": minute.get("source") if minute.get("ok") else None,
        "stale_note": None,
    }
    if minute.get("ok") and feed_check.get("ok"):
        raw_1m = minute.get("bars") or []
        series = {MINUTE_SOURCE_TF: raw_1m}
        for derived in DERIVED_MINUTE_TFS:
            series[derived] = resample_minute_bars(
                raw_1m, TIMEFRAMES[derived]["bucket_minutes"])
        market = minute.get("market") or "COMEX futures"
        for key in MINUTE_TFS:
            annotated = annotate_minute_bars(series.get(key) or [], key,
                                             now=now, market=market)
            fetched[key] = {
                "ok": True, "symbol": SYMBOL, "bars": annotated["bars"],
                "source": SOURCE_DESCRIPTIONS[key],
                "market": market, "meta": minute.get("meta"),
            }
            minute_block["bars_by_tf"][key] = annotated["bars"]
            minute_block["incomplete"][key] = {
                "flag": annotated["incomplete"],
                "bar": annotated["incomplete_bar"],
                "last_bar_time": annotated["last_bar_time"],
                "bucket_end": (annotated["incomplete_bar"] or {}).get("bucket_end"),
            }
            if key == MINUTE_SOURCE_TF:
                minute_block["stale"] = annotated["stale"]
                minute_block["age_minutes"] = annotated["age_minutes"]
                minute_block["stale_after_minutes"] = annotated["stale_after_minutes"]
                minute_block["last_bar_time"] = annotated["last_bar_time"]
        minute_block["available"] = True
        if minute_block["stale"]:
            minute_block["stale_note"] = _stale_market_note(now)
    else:
        for key in MINUTE_TFS:
            fetched[key] = {"ok": False, "tf": key,
                            "error": minute_block["feed_error"] or "1m feed unavailable"}

    # Capture unmodified 5m/15m futures bars before the public spot overlay;
    # the manual guide and the read-only notices must see the raw futures tape.
    raw_5m = list((fetched.get("5m") or {}).get("bars") or [])
    raw_15m = list((fetched.get("15m") or {}).get("bars") or [])
    manual_5m = compute_manual_5m_guide(fetched.get("5m") or {}, now=now)
    manual_5m["playbook"] = compute_gold_playbook(fetched, manual_5m, now=now)

    # One public spot quote per build labels the newest intraday close. Only a
    # non-local candle feed may be labelled, so a fixture never receives it.
    spot_error = None
    overlay_key = next((key for key in SPOT_OVERLAY_TFS
                        if fetched.get(key, {}).get("ok")
                        and "local gold_view CSV" not in str(fetched[key].get("source", ""))),
                       None)
    if overlay_key is not None:
        quote = spot_quote(cache=spot_cache, refresh=refresh, timeout=timeout,
                           fetcher=spot_fetcher)
        if quote.get("ok"):
            labelled = {k: v for k, v in quote.items() if k != "ok"}
            fetched[overlay_key] = apply_spot_proxy(fetched[overlay_key], labelled)
        else:
            spot_error = quote.get("error")

    local_4h = _load_local(data_dir, "4h")
    if local_4h:
        fetched["4h"] = {"ok": True, **local_4h}
    elif fetched.get("1h", {}).get("ok"):
        source = fetched["1h"].get("source", "Yahoo Finance")
        resampled = _indicators.resample_1h_to_4h(fetched["1h"]["bars"])
        fetched["4h"] = ({"ok": True, "symbol": SYMBOL, "bars": resampled,
                          "source": f"{source} (1h→4h resample)",
                          "market": fetched["1h"].get("market"),
                          "meta": fetched["1h"].get("meta")}
                         if len(resampled) >= 2 else
                         {"ok": False, "tf": "4h", "error": "Not enough 1h bars to resample"})
    else:
        fetched["4h"] = {"ok": False, "tf": "4h", "error": "Unavailable (1h source required for 4h resampling)"}

    rows, failed, bars_by_tf = [], [], {}
    for key in DISPLAY_TF_ORDER:
        result = fetched.get(key) or {"ok": False, "error": "not fetched"}
        bars = result.get("bars") or []
        if result.get("ok") and len(bars) >= 2:
            bars_by_tf[key] = bars
            row = _indicators.analyze_timeframe(
                bars, tf=key, meta=result.get("meta"),
                source=result.get("source", "live"),
                symbol=SYMBOL, name="Gold")
            # `btc_view` normalizes unknown keys to its own 1h default, so the
            # sub-5m windows must state their own key and label explicitly.
            row["tf"] = key
            row["tf_label"] = TIMEFRAMES[key]["label"]
            row["source_description"] = SOURCE_DESCRIPTIONS.get(key, row["source"])
            row["derived_from"] = TIMEFRAMES[key].get("derive_from")
            if key in minute_block["incomplete"] and minute_block["available"]:
                row["incomplete"] = minute_block["incomplete"][key]["flag"]
                row["incomplete_bar"] = minute_block["incomplete"][key]["bar"]
                row["stale"] = minute_block["stale"]
            else:
                row["incomplete"] = False
                row["incomplete_bar"] = None
                row["stale"] = None
            rows.append(row)
        else:
            failed.append({"tf": key, "label": TIMEFRAMES[key]["label"],
                           "error": result.get("error") or "insufficient bars"})
    by_tf = {row["tf"]: row for row in rows}
    focus = by_tf.get(tf_key) or (rows[0] if rows else None)

    # Rolling windows stay on the 5m+ series: a 12-bar 2m window is not the
    # "1H move" the shared helper means, so minute windows never enter here.
    windows = _indicators.compute_rolling_windows(bars_by_tf) if rows else []
    notices = compute_volatility_notices(
        bars_1m=bars_by_tf.get("1m"),
        bars_5m=raw_5m or None,
        bars_15m=raw_15m or None,
        now=now,
    )
    spotlight = by_tf.get("5m") or by_tf.get("15m") or by_tf.get("1h") or focus
    # Surface the shared public quote once, with the timeframe it labelled.
    # `candles_from_yahoo` is False when the candles came from a local fixture
    # or a test mock, so the page never attributes a fixture price to the net.
    spot_proxy = None
    for key in SPOT_OVERLAY_TFS:
        candidate = fetched.get(key) or {}
        if candidate.get("ok") and candidate.get("spot_proxy"):
            spot_proxy = {**candidate["spot_proxy"], "tf": key,
                          "note": candidate.get("spot_note"),
                          "candles_from_yahoo": "Yahoo Finance" in str(candidate.get("source", ""))}
            break
    return {
        "available": bool(rows), "symbol": SYMBOL, "display_symbol": DISPLAY_SYMBOL,
        "retired_symbols": list(RETIRED_SYMBOLS),
        "proxy_label": PROXY_LABEL,
        "proxy_note": PROXY_NOTE,
        "instrument_note": INSTRUMENT_NOTE,
        "execution_note": EXECUTION_NOTE,
        "warnings_note": WARNINGS_NOTE,
        "timeframe_note": TIMEFRAME_NOTE,
        "minute_note": MINUTE_NOTE,
        "minute": minute_block,
        "volatility_notices": notices,
        "manual_5m": manual_5m,
        "spot_proxy": spot_proxy,
        "spot_proxy_error": spot_error,
        "tf": focus["tf"] if focus else tf_key, "requested_tf": tf_key,
        "timeframes": [{"key": key, "label": TIMEFRAMES[key]["label"],
                        "derived": TIMEFRAMES[key].get("derive_from") is not None,
                        "source": SOURCE_DESCRIPTIONS.get(key)}
                       for key in DISPLAY_TF_ORDER],
        "rows": rows, "failed": failed, "focus": focus,
        "spot": ({"price": spotlight["price"], "last_bar_time": spotlight["last_bar_time"],
                  "source": spotlight["source"], "tf_label": spotlight["tf_label"],
                  "proxy": bool(spot_proxy and spotlight["tf"] == spot_proxy.get("tf"))}
                 if spotlight else None),
        "window_1h": next((window for window in windows if window["label"] == "1H"), None),
        "window_24h": next((window for window in windows if window["label"] == "24H"), None),
        "windows": windows,
        "sessions": _indicators.compute_sessions(bars_by_tf.get("1h") or []) if rows else [],
        "mtf": _indicators.summarize_mtf(rows, failed, name="Gold"),
        "generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }
