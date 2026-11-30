"""Read-only Gold (XAUUSD) price reference for the dashboard.

This view is deliberately separate from the execution engine: it never imports
config/MT5, touches engine logs, reads research CSVs, or generates trade calls.
Public Yahoo Finance XAUUSD=X candles are a spot-price proxy (not the XM
contract's executable bid/ask). Optional fixtures belong only in
``data/gold_view/``. When no trusted feed is available, the view fails closed.
"""
from __future__ import annotations

import csv
import json
import math
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import btc_view as _indicators  # shared, pure-Python indicators and analytics

SYMBOL = "XAUUSD=X"
DISPLAY_SYMBOL = "XAUUSD spot proxy"
DEFAULT_TF = "1h"
TF_ORDER = _indicators.TF_ORDER
TIMEFRAMES = _indicators.TIMEFRAMES
DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data" / "gold_view"
DEFAULT_TIMEOUT_SECONDS = 5.0
CACHE_TTL_SECONDS = 60.0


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
             "meta": {"name": "Gold Spot", "currency": "USD", "exchange": "local fixture"}}
            if len(bars) >= 2 else None)


def _fetch_yahoo(tf: str, timeout: float = DEFAULT_TIMEOUT_SECONDS):
    spec = TIMEFRAMES[tf]
    if not spec.get("yahoo_interval"):
        raise ValueError(f"Yahoo does not natively serve {tf}")
    symbol = urllib.parse.quote(SYMBOL, safe="")
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?interval={spec['yahoo_interval']}&range={spec['yahoo_range']}")
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 ScalperGoldPriceRef/1.0",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8", "replace"))
    parsed = _indicators.parse_yahoo_chart(payload, SYMBOL)
    parsed["meta"] = {**(parsed.get("meta") or {}), "name": "Gold Spot (Yahoo Finance XAUUSD=X)"}
    parsed["source"] = "Yahoo Finance XAUUSD=X spot proxy"
    return parsed


def fetch_bars(tf: str, *, data_dir=DEFAULT_DATA_DIR, live_fetch=True,
               cache: BarCache | None = _CACHE, refresh=False,
               timeout=DEFAULT_TIMEOUT_SECONDS, fetcher=None):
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
        if cache is not None:
            cache.put(tf, result)
        return {"ok": True, **result}
    except Exception as exc:
        return {"ok": False, "tf": tf, "error": f"Yahoo Finance: {exc}"}


def build(*, tf: str | None = None, refresh: bool = False,
          data_dir: Path | str | None = DEFAULT_DATA_DIR, live_fetch: bool = True,
          cache: BarCache | None = _CACHE, timeout: float = DEFAULT_TIMEOUT_SECONDS,
          fetcher=None, now: datetime | None = None) -> dict:
    """Build read-only Gold price and multi-timeframe analytics."""
    tf_key = normalize_tf(tf)
    direct_tfs = ("5m", "15m", "1h", "1d")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {key: pool.submit(fetch_bars, key, data_dir=data_dir,
                    live_fetch=live_fetch, cache=cache, refresh=refresh,
                    timeout=timeout, fetcher=fetcher) for key in direct_tfs}
        fetched = {key: future.result() for key, future in futures.items()}

    local_4h = _load_local(data_dir, "4h")
    if local_4h:
        fetched["4h"] = {"ok": True, **local_4h}
    elif fetched.get("1h", {}).get("ok"):
        source = fetched["1h"].get("source", "Yahoo Finance")
        resampled = _indicators.resample_1h_to_4h(fetched["1h"]["bars"])
        fetched["4h"] = ({"ok": True, "symbol": SYMBOL, "bars": resampled,
                          "source": f"{source} (1h→4h resample)",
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
            rows.append(_indicators.analyze_timeframe(bars, tf=key,
                        meta=result.get("meta"), source=result.get("source", "live")))
        else:
            failed.append({"tf": key, "label": TIMEFRAMES[key]["label"],
                           "error": result.get("error") or "insufficient bars"})
    by_tf = {row["tf"]: row for row in rows}
    focus = by_tf.get(tf_key) or (rows[0] if rows else None)
    windows = _indicators.compute_rolling_windows(bars_by_tf) if rows else []
    spot = by_tf.get("5m") or by_tf.get("15m") or by_tf.get("1h") or focus
    return {
        "available": bool(rows), "symbol": SYMBOL, "display_symbol": DISPLAY_SYMBOL,
        "instrument_note": "Public XAUUSD=X spot proxy; not the XM Gold CFD bid/ask or execution feed.",
        "tf": focus["tf"] if focus else tf_key, "requested_tf": tf_key,
        "timeframes": [{"key": key, "label": TIMEFRAMES[key]["label"]} for key in TF_ORDER],
        "rows": rows, "failed": failed, "focus": focus,
        "spot": ({"price": spot["price"], "last_bar_time": spot["last_bar_time"],
                  "source": spot["source"], "tf_label": spot["tf_label"]} if spot else None),
        "window_1h": next((window for window in windows if window["label"] == "1H"), None),
        "window_24h": next((window for window in windows if window["label"] == "24H"), None),
        "windows": windows,
        "sessions": _indicators.compute_sessions(bars_by_tf.get("1h") or []) if rows else [],
        "mtf": _indicators.summarize_mtf(rows, failed),
        "generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }
