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
TF_ORDER = _indicators.TF_ORDER
TIMEFRAMES = _indicators.TIMEFRAMES
DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data" / "gold_view"
DEFAULT_TIMEOUT_SECONDS = 5.0
CACHE_TTL_SECONDS = 60.0
MAX_BARS = 1000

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
    "5m / 15m / 1h / 1D are exchange-session futures bars (sessions are "
    "partial); 4h is resampled from 1h in UTC buckets."
)
INSTRUMENT_NOTE = (
    "Gold price reference only: Yahoo Finance GC=F futures proxy plus a public "
    "spot cross-check; not the XM Gold CFD bid/ask or execution feed."
)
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
    return _indicators.normalize_tf(tf)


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


def chart_url(host: str, symbol: str, tf: str) -> str:
    """Build the v8 chart URL for one host (exported so tests can pin it)."""
    spec = TIMEFRAMES[tf]
    if not spec.get("yahoo_interval"):
        raise ValueError(f"Yahoo does not natively serve {tf}")
    qsym = urllib.parse.quote(symbol, safe="")
    return (f"https://{host}/v8/finance/chart/{qsym}"
            f"?interval={spec['yahoo_interval']}&range={spec['yahoo_range']}")


def _fetch_yahoo(tf: str, timeout: float = DEFAULT_TIMEOUT_SECONDS):
    """GC=F candles, query1 -> query2 host fallback. Raises with every error."""
    errors = []
    for host in YAHOO_HOSTS:
        try:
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


def build(*, tf: str | None = None, refresh: bool = False,
          data_dir: Path | str | None = DEFAULT_DATA_DIR, live_fetch: bool = True,
          cache: BarCache | None = _CACHE, timeout: float = DEFAULT_TIMEOUT_SECONDS,
          fetcher=None, now: datetime | None = None,
          spot_cache: BarCache | None = _SPOT_CACHE,
          spot_fetcher=None) -> dict:
    """Build read-only Gold price and multi-timeframe analytics."""
    tf_key = normalize_tf(tf)
    direct_tfs = ("5m", "15m", "1h", "1d")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {key: pool.submit(fetch_bars, key, data_dir=data_dir,
                    live_fetch=live_fetch, cache=cache, refresh=refresh,
                    timeout=timeout, fetcher=fetcher) for key in direct_tfs}
        fetched = {key: future.result() for key, future in futures.items()}

    # Capture unmodified 5m futures bars before the public spot overlay.
    manual_5m = compute_manual_5m_guide(fetched.get("5m") or {}, now=now)

    # One public spot quote per build labels the newest intraday close. It is
    # only requested when a non-local candle feed is loaded (no point calling a
    # proxy on an offline box) and never touches a local fixture.
    spot_error = None
    if any(fetched.get(key, {}).get("ok")
           and "local gold_view CSV" not in str(fetched[key].get("source", ""))
           for key in SPOT_OVERLAY_TFS):
        quote = spot_quote(cache=spot_cache, refresh=refresh, timeout=timeout,
                           fetcher=spot_fetcher)
        if quote.get("ok"):
            labelled = {k: v for k, v in quote.items() if k != "ok"}
            for key in SPOT_OVERLAY_TFS:
                if fetched.get(key, {}).get("ok"):
                    fetched[key] = apply_spot_proxy(fetched[key], labelled)
                    break                              # label one feed only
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
    for key in TF_ORDER:
        result = fetched.get(key) or {"ok": False, "error": "not fetched"}
        bars = result.get("bars") or []
        if result.get("ok") and len(bars) >= 2:
            bars_by_tf[key] = bars
            rows.append(_indicators.analyze_timeframe(
                bars, tf=key, meta=result.get("meta"),
                source=result.get("source", "live"),
                symbol=SYMBOL, name="Gold"))
        else:
            failed.append({"tf": key, "label": TIMEFRAMES[key]["label"],
                           "error": result.get("error") or "insufficient bars"})
    by_tf = {row["tf"]: row for row in rows}
    focus = by_tf.get(tf_key) or (rows[0] if rows else None)
    windows = _indicators.compute_rolling_windows(bars_by_tf) if rows else []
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
        "timeframe_note": TIMEFRAME_NOTE,
        "manual_5m": manual_5m,
        "spot_proxy": spot_proxy,
        "spot_proxy_error": spot_error,
        "tf": focus["tf"] if focus else tf_key, "requested_tf": tf_key,
        "timeframes": [{"key": key, "label": TIMEFRAMES[key]["label"]} for key in TF_ORDER],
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
