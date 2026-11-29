"""Read-only Bitcoin-only price movement analysis for the dashboard's BTC Price tab.

Provides a dedicated, strictly read-only reference for Bitcoin (BTC-USD) price
action across timeframes, rolling lookback windows, and UTC sessions:

  * Never imports `config`, `mt5_bridge`, or any bot state module.
  * Never opens an MT5 / RPyC connection and never places or simulates orders.
  * Never reads research CSVs (`data/BTCUSD_*.csv`) or writes to `logs/`,
    `btc/logs/`, `plans/`, or `data/`.
  * Uses only the Python standard library so it imports cleanly in the deploy
    gate (`tools/smoke_test.py`) without optional web/science dependencies.

Data sources (fail-closed)
--------------------------
1. Optional local viewer CSVs under `data_dir` (default `data/btc_view/`, e.g.
   `BTC-USD_1h.csv` or `1h.csv`) when present — makes tests and offline boxes
   exact without touching reserved XM research datasets.
2. Public BTC-USD OHLCV quotes via Yahoo Finance chart JSON API (`5m`, `15m`,
   `1h`, `1d`; `4h` resampled cleanly from `1h` UTC buckets), with public
   Coinbase Exchange, Kraken OHLC, and Binance public market-data
   (`data-api.binance.vision`) fallbacks when Yahoo is unreachable.
3. If no feed can be reached (e.g. offline host, sandboxed network, rate
   limit), this module fails closed: it reports the error clearly and never
   invents prices or directional calls.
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

SYMBOL = "BTC-USD"
DEFAULT_TTL_SECONDS = 60.0
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_WORKERS = 4
DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data" / "btc_view"
MANUAL_5M_MIN_BARS = 20
REF_CFD_SPREAD_USD = 40.0
DEFAULT_MANUAL_LOTS = 0.01
DEFAULT_MAX_RISK_USD = 5.0

TIMEFRAMES = {
    "5m":  {"label": "5m",  "yahoo_interval": "5m",  "yahoo_range": "5d",  "coinbase_granularity": 300,   "kraken_interval": 5,    "binance_interval": "5m"},
    "15m": {"label": "15m", "yahoo_interval": "15m", "yahoo_range": "1mo", "coinbase_granularity": 900,   "kraken_interval": 15,   "binance_interval": "15m"},
    "1h":  {"label": "1h",  "yahoo_interval": "60m", "yahoo_range": "3mo", "coinbase_granularity": 3600,  "kraken_interval": 60,   "binance_interval": "1h"},
    "4h":  {"label": "4h",  "yahoo_interval": None,  "yahoo_range": None,  "coinbase_granularity": None,  "kraken_interval": 240,  "binance_interval": "4h"},
    "1d":  {"label": "1D",  "yahoo_interval": "1d",  "yahoo_range": "1y",  "coinbase_granularity": 86400, "kraken_interval": 1440, "binance_interval": "1d"},
}
TF_ORDER = ("5m", "15m", "1h", "4h", "1d")
DEFAULT_TF = "1h"

UTC_SESSIONS = (
    ("asia", "Asia",      "00:00–08:00 UTC", range(0, 8)),
    ("eu",   "London/EU", "08:00–13:00 UTC", range(8, 13)),
    ("us",   "New York",  "13:00–21:00 UTC", range(13, 21)),
    ("late", "Late/Roll", "21:00–00:00 UTC", range(21, 24)),
)

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) ScalperBTCPriceRef/1.0"


# --------------------------------------------------------------------------- #
# small numeric / formatting helpers
# --------------------------------------------------------------------------- #
def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v


def _r(x, digits=2):
    v = _num(x)
    if v is None:
        return None
    out = round(v, digits)
    return 0.0 if out == 0 else out


def fmt_usd(val, signed: bool = False) -> str:
    v = _num(val)
    if v is None:
        return "—"
    if signed:
        if v == 0:
            return "$0.00"
        return f"+${v:,.2f}" if v > 0 else f"-${abs(v):,.2f}"
    return f"${v:,.2f}"


def normalize_tf(tf: str | None) -> str:
    key = str(tf or DEFAULT_TF).strip().lower()
    return key if key in TIMEFRAMES else DEFAULT_TF


def _parse_bar_dt(text: str) -> datetime | None:
    s = str(text or "").strip()
    if not s:
        return None
    s_clean = s.replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s_clean[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- #
# thread-safe TTL cache
# --------------------------------------------------------------------------- #
class BarCache:
    def __init__(self, ttl_seconds: float = DEFAULT_TTL_SECONDS,
                 max_entries: int = 32):
        self.ttl_seconds = float(ttl_seconds)
        self.max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float, dict]] = {}

    def get(self, tf: str, now_ts: float | None = None):
        now_ts = time.time() if now_ts is None else now_ts
        with self._lock:
            item = self._store.get(tf)
            if not item:
                return None
            expires_at, payload = item
            if now_ts >= expires_at:
                self._store.pop(tf, None)
                return None
            return payload

    def put(self, tf: str, payload: dict, now_ts: float | None = None) -> None:
        now_ts = time.time() if now_ts is None else now_ts
        with self._lock:
            if len(self._store) >= self.max_entries:
                oldest_key = min(self._store, key=lambda k: self._store[k][0])
                self._store.pop(oldest_key, None)
            self._store[tf] = (now_ts + self.ttl_seconds, payload)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


_CACHE = BarCache()


# --------------------------------------------------------------------------- #
# bar loaders (local CSV + Yahoo Finance + Coinbase + Kraken)
# --------------------------------------------------------------------------- #
def load_local_bars(data_dir: Path | str | None, tf: str):
    """Load BTC bars from `<data_dir>/<tf>.csv` or `BTC-USD_<tf>.csv` if present."""
    if not data_dir:
        return None
    root = Path(data_dir)
    if not root.is_dir():
        return None
    candidates = [
        root / f"BTC-USD_{tf}.csv",
        root / f"BTCUSD_{tf}.csv",
        root / f"btc_{tf}.csv",
        root / f"{tf}.csv",
    ]
    path = next((p for p in candidates if p.is_file()), None)
    if path is None:
        return None

    bars = []
    try:
        with open(path, newline="", errors="replace") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames:
                return None
            keymap = {k.strip().lstrip("\ufeff").lower(): k for k in reader.fieldnames}
            t_col = keymap.get("time") or keymap.get("date") or keymap.get("datetime")
            o_col = keymap.get("open")
            h_col = keymap.get("high")
            l_col = keymap.get("low")
            c_col = keymap.get("close")
            v_col = keymap.get("volume") or keymap.get("tick_volume")
            if not all((t_col, o_col, h_col, l_col, c_col)):
                return None
            for row in reader:
                o = _num(row.get(o_col))
                h = _num(row.get(h_col))
                l = _num(row.get(l_col))
                c = _num(row.get(c_col))
                v = _num(row.get(v_col)) if v_col else 0.0
                if None in (o, h, l, c) or c <= 0:
                    continue
                bars.append({
                    "time": str(row.get(t_col) or "").strip(),
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "volume": v if (v is not None and v >= 0) else 0.0,
                })
    except OSError:
        return None

    if len(bars) < 2:
        return None
    return {
        "symbol": SYMBOL,
        "bars": bars[-600:],
        "source": f"local:{path.name}",
        "meta": {"name": "Bitcoin USD", "currency": "USD", "exchange": "local"},
    }


def parse_yahoo_chart(payload: dict, symbol: str = SYMBOL) -> dict:
    """Extract clean OHLCV bars from a Yahoo Finance v8 chart response."""
    chart = (payload or {}).get("chart") or {}
    err = chart.get("error")
    if err:
        desc = err.get("description") if isinstance(err, dict) else str(err)
        raise ValueError(f"Yahoo error for {symbol}: {desc}")
    results = chart.get("result") or []
    if not results:
        raise ValueError(f"No chart data returned for {symbol}")
    res = results[0] or {}
    meta = res.get("meta") or {}
    stamps = res.get("timestamp") or []
    quotes = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    opens = quotes.get("open") or []
    highs = quotes.get("high") or []
    lows = quotes.get("low") or []
    closes = quotes.get("close") or []
    vols = quotes.get("volume") or []

    bars = []
    n = min(len(stamps), len(closes), len(highs), len(lows), len(opens))
    for i in range(n):
        ts = _num(stamps[i])
        o = _num(opens[i])
        h = _num(highs[i])
        l = _num(lows[i])
        c = _num(closes[i])
        v = _num(vols[i]) if i < len(vols) else 0.0
        if None in (ts, o, h, l, c) or c <= 0:
            continue
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
        bars.append({
            "time": dt,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v if (v is not None and v >= 0) else 0.0,
        })
    if len(bars) < 2:
        raise ValueError(f"Insufficient valid Yahoo bars for {symbol} ({len(bars)})")

    return {
        "symbol": symbol,
        "bars": bars,
        "source": "yahoo",
        "meta": {
            "name": meta.get("shortName") or meta.get("longName") or "Bitcoin USD",
            "currency": meta.get("currency") or "USD",
            "exchange": meta.get("exchangeName") or "CCC",
        },
    }


def _fetch_yahoo(tf: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    spec = TIMEFRAMES[tf]
    if not spec.get("yahoo_interval"):
        raise ValueError(f"Yahoo does not natively serve {tf}")
    qsym = urllib.parse.quote(SYMBOL, safe="")
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{qsym}"
        f"?interval={spec['yahoo_interval']}&range={spec['yahoo_range']}"
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return parse_yahoo_chart(json.loads(raw), SYMBOL)


def parse_coinbase_candles(payload, symbol: str = SYMBOL) -> dict:
    """Parse Coinbase Exchange candles: `[[epoch, low, high, open, close, volume], ...]`."""
    if not isinstance(payload, list) or len(payload) < 2:
        raise ValueError("Coinbase returned insufficient candles")
    parsed = []
    for row in payload:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        ts = _num(row[0])
        l = _num(row[1])
        h = _num(row[2])
        o = _num(row[3])
        c = _num(row[4])
        v = _num(row[5]) if len(row) > 5 else 0.0
        if None in (ts, o, h, l, c) or c <= 0:
            continue
        parsed.append((ts, {
            "time": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v if (v is not None and v >= 0) else 0.0,
        }))
    if len(parsed) < 2:
        raise ValueError("Coinbase returned insufficient valid candles")
    parsed.sort(key=lambda item: item[0])
    return {
        "symbol": symbol,
        "bars": [b for _, b in parsed],
        "source": "coinbase",
        "meta": {"name": "Bitcoin USD", "currency": "USD", "exchange": "Coinbase"},
    }


def _fetch_coinbase(tf: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    gran = TIMEFRAMES[tf].get("coinbase_granularity")
    if not gran:
        raise ValueError(f"Coinbase granularity unsupported for {tf}")
    url = f"https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity={gran}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return parse_coinbase_candles(json.loads(raw), SYMBOL)


def parse_kraken_ohlc(payload: dict, symbol: str = SYMBOL) -> dict:
    """Parse Kraken public OHLC JSON (`result.<PAIR> = [[t, o, h, l, c, vwap, vol, count], ...]`)."""
    if not isinstance(payload, dict):
        raise ValueError("Invalid Kraken payload")
    errs = payload.get("error") or []
    if errs:
        raise ValueError(f"Kraken error: {', '.join(str(e) for e in errs)}")
    res = payload.get("result") or {}
    rows = None
    for k, val in res.items():
        if k != "last" and isinstance(val, list):
            rows = val
            break
    if not rows or len(rows) < 2:
        raise ValueError("Kraken returned insufficient candles")

    parsed = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        ts = _num(row[0])
        o = _num(row[1])
        h = _num(row[2])
        l = _num(row[3])
        c = _num(row[4])
        v = _num(row[6]) if len(row) > 6 else 0.0
        if None in (ts, o, h, l, c) or c <= 0:
            continue
        parsed.append((ts, {
            "time": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v if (v is not None and v >= 0) else 0.0,
        }))
    if len(parsed) < 2:
        raise ValueError("Kraken returned insufficient valid candles")
    parsed.sort(key=lambda item: item[0])
    return {
        "symbol": symbol,
        "bars": [b for _, b in parsed],
        "source": "kraken",
        "meta": {"name": "Bitcoin USD", "currency": "USD", "exchange": "Kraken"},
    }


def _fetch_kraken(tf: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    interval = TIMEFRAMES[tf].get("kraken_interval")
    if not interval:
        raise ValueError(f"Kraken interval unsupported for {tf}")
    url = f"https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval={interval}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return parse_kraken_ohlc(json.loads(raw), SYMBOL)


def parse_binance_klines(payload, symbol: str = SYMBOL) -> dict:
    """Parse Binance public klines JSON (`[[open_time_ms, o, h, l, c, vol, ...], ...]`)."""
    if not isinstance(payload, list):
        msg = payload.get("msg") if isinstance(payload, dict) else "unexpected payload"
        raise ValueError(f"Binance error: {msg}")
    by_ts: dict[int, dict] = {}
    for row in payload:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        ts_ms = _num(row[0])
        o = _num(row[1])
        h = _num(row[2])
        l = _num(row[3])
        c = _num(row[4])
        v = _num(row[5])
        if None in (ts_ms, o, h, l, c) or c <= 0:
            continue
        ts_sec = int(ts_ms // 1000)
        by_ts[ts_sec] = {
            "time": datetime.fromtimestamp(ts_sec, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v if (v is not None and v >= 0) else 0.0,
        }
    bars = [by_ts[k] for k in sorted(by_ts)][-300:]
    if len(bars) < 2:
        raise ValueError("Binance returned insufficient valid candles")
    return {
        "symbol": symbol,
        "bars": bars,
        "source": "binance",
        "meta": {"name": "Bitcoin (BTCUSDT)", "currency": "USDT", "exchange": "Binance"},
    }


def _fetch_binance(tf: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    interval = TIMEFRAMES[tf].get("binance_interval")
    if not interval:
        raise ValueError(f"Binance interval unsupported for {tf}")
    url = (
        "https://data-api.binance.vision/api/v3/klines"
        f"?symbol=BTCUSDT&interval={urllib.parse.quote(interval)}&limit=250"
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return parse_binance_klines(json.loads(raw), SYMBOL)


def resample_1h_to_4h(bars_1h: list[dict]) -> list[dict]:
    """Aggregate chronological 1h UTC bars into aligned 4h UTC candles."""
    buckets: dict[datetime, dict] = {}
    for b in bars_1h or []:
        dt = _parse_bar_dt(b.get("time"))
        if dt is None:
            continue
        bucket_dt = dt.replace(hour=(dt.hour // 4) * 4, minute=0, second=0, microsecond=0)
        cur = buckets.get(bucket_dt)
        if cur is None:
            buckets[bucket_dt] = {
                "time": bucket_dt.strftime("%Y-%m-%d %H:%M"),
                "open": b["open"],
                "high": b["high"],
                "low": b["low"],
                "close": b["close"],
                "volume": b.get("volume", 0.0) or 0.0,
            }
        else:
            cur["high"] = max(cur["high"], b["high"])
            cur["low"] = min(cur["low"], b["low"])
            cur["close"] = b["close"]
            cur["volume"] += b.get("volume", 0.0) or 0.0
    return [buckets[k] for k in sorted(buckets)]


def fetch_btc_bars(tf: str, *,
                   data_dir: Path | str | None = DEFAULT_DATA_DIR,
                   live_fetch: bool = True,
                   cache: BarCache | None = _CACHE,
                   refresh: bool = False,
                   timeout: float = DEFAULT_TIMEOUT_SECONDS,
                   fetcher=None) -> dict:
    """Return {'ok': True, ...} or {'ok': False, 'tf': ..., 'error': ...}."""
    local = load_local_bars(data_dir, tf)
    if local is not None:
        return {"ok": True, **local}

    if cache is not None and not refresh:
        cached = cache.get(tf)
        if cached is not None:
            return {"ok": True, **cached, "cached": True}

    if fetcher is not None:
        try:
            payload = fetcher(tf)
            if payload is None:
                return {"ok": False, "tf": tf, "error": "not provided"}
            if cache is not None and payload.get("bars"):
                cache.put(tf, payload)
            return {"ok": True, **payload}
        except Exception as exc:
            return {"ok": False, "tf": tf, "error": str(exc)}

    if not live_fetch:
        return {
            "ok": False,
            "tf": tf,
            "error": "Live Bitcoin feed disabled and no local bar file found",
        }

    errors = []
    if TIMEFRAMES[tf].get("yahoo_interval"):
        try:
            payload = _fetch_yahoo(tf, timeout=timeout)
            if cache is not None:
                cache.put(tf, payload)
            return {"ok": True, **payload}
        except Exception as exc:
            errors.append(f"yahoo: {exc}")

    if TIMEFRAMES[tf].get("coinbase_granularity"):
        try:
            payload = _fetch_coinbase(tf, timeout=timeout)
            if cache is not None:
                cache.put(tf, payload)
            return {"ok": True, **payload}
        except Exception as exc:
            errors.append(f"coinbase: {exc}")

    if TIMEFRAMES[tf].get("kraken_interval"):
        try:
            payload = _fetch_kraken(tf, timeout=timeout)
            if cache is not None:
                cache.put(tf, payload)
            return {"ok": True, **payload}
        except Exception as exc:
            errors.append(f"kraken: {exc}")

    if TIMEFRAMES[tf].get("binance_interval"):
        try:
            payload = _fetch_binance(tf, timeout=timeout)
            if cache is not None:
                cache.put(tf, payload)
            return {"ok": True, **payload}
        except Exception as exc:
            errors.append(f"binance: {exc}")

    return {"ok": False, "tf": tf, "error": "; ".join(errors) or "unavailable"}


# --------------------------------------------------------------------------- #
# pure-Python technical indicators & BTC price-movement analysis
# --------------------------------------------------------------------------- #
def ema_series(values: list[float], period: int) -> list[float]:
    """Exponential moving average matching pandas `ewm(span=period, adjust=False)`."""
    if not values or period <= 0:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(alpha * float(v) + (1.0 - alpha) * out[-1])
    return out


def rsi_series(closes: list[float], period: int = 14) -> list[float | None]:
    """Wilder's RSI(period). Entries before warm-up are None."""
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= period:
        return out

    gains = []
    losses = []
    for i in range(1, period + 1):
        delta = closes[i] - closes[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    def _to_rsi(ag: float, al: float) -> float:
        if al == 0.0:
            return 100.0 if ag > 0.0 else 50.0
        rs = ag / al
        return 100.0 - (100.0 / (1.0 + rs))

    out[period] = _to_rsi(avg_gain, avg_loss)
    for i in range(period + 1, n):
        delta = closes[i] - closes[i - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = _to_rsi(avg_gain, avg_loss)
    return out


def atr_series(bars: list[dict], period: int = 14) -> list[float | None]:
    """Simple rolling ATR(period), matching `strategy.py` and `btc/recon.py`."""
    n = len(bars)
    out: list[float | None] = [None] * n
    if n == 0:
        return out
    trs = []
    for i, b in enumerate(bars):
        hl = b["high"] - b["low"]
        if i == 0:
            trs.append(hl)
        else:
            prev_c = bars[i - 1]["close"]
            trs.append(max(hl, abs(b["high"] - prev_c), abs(b["low"] - prev_c)))
    for i in range(period - 1, n):
        window = trs[i - period + 1:i + 1]
        out[i] = sum(window) / period
    return out


def price_sparkline(closes: list[float],
                    ema20s: list[float] | None = None,
                    ema50s: list[float] | None = None,
                    width: float = 120.0, height: float = 34.0,
                    tail: int = 40) -> dict:
    """Pure SVG polyline coordinates for BTC price + optional EMA20/EMA50 overlays."""
    vals = [float(v) for v in (closes or [])[-tail:] if _num(v) is not None]
    if len(vals) < 2:
        return {}
    ema20_vals = []
    if ema20s and len(ema20s) >= len(vals):
        ema20_vals = [float(v) for v in ema20s[-len(vals):] if _num(v) is not None]
    ema50_vals = []
    if ema50s and len(ema50s) >= len(vals):
        ema50_vals = [float(v) for v in ema50s[-len(vals):] if _num(v) is not None]

    combined = list(vals)
    if len(ema20_vals) == len(vals):
        combined.extend(ema20_vals)
    if len(ema50_vals) == len(vals):
        combined.extend(ema50_vals)

    lo, hi = min(combined), max(combined)
    span = hi - lo
    if span <= 0:
        return {}
    step = width / (len(vals) - 1)

    def y(v: float) -> float:
        return round(height - (v - lo) / span * height, 2)

    pts = " ".join(f"{round(i * step, 2)},{y(v)}" for i, v in enumerate(vals))
    ema20_pts = (
        " ".join(f"{round(i * step, 2)},{y(v)}" for i, v in enumerate(ema20_vals))
        if len(ema20_vals) == len(vals) else ""
    )
    ema50_pts = (
        " ".join(f"{round(i * step, 2)},{y(v)}" for i, v in enumerate(ema50_vals))
        if len(ema50_vals) == len(vals) else ""
    )

    return {
        "points": pts,
        "ema_points": ema20_pts,
        "ema50_points": ema50_pts,
        "min_price": _r(lo, 2),
        "max_price": _r(hi, 2),
        "width": width,
        "height": height,
        "up": vals[-1] >= vals[0],
    }


def _rsi_label(rsi: float | None) -> str:
    if rsi is None:
        return "—"
    if rsi >= 70:
        return "Overbought"
    if rsi >= 55:
        return "Bullish"
    if rsi > 45:
        return "Neutral"
    if rsi > 30:
        return "Weak"
    return "Oversold"


def _classify_score(score: int) -> tuple[str, str]:
    if score >= 55:
        return "STRONG UP", "up-strong"
    if score >= 20:
        return "UPTREND", "up"
    if score > -20:
        return "NEUTRAL", "flat"
    if score > -55:
        return "DOWNTREND", "down"
    return "STRONG DOWN", "down-strong"


def _candle_anatomy(bar: dict) -> dict:
    o, h, l, c = bar["open"], bar["high"], bar["low"], bar["close"]
    rng = max(0.0, h - l)
    body = abs(c - o)
    upper_wick = max(0.0, h - max(o, c))
    lower_wick = max(0.0, min(o, c) - l)
    if rng <= 0:
        return {
            "open": _r(o, 2),
            "high": _r(h, 2),
            "low": _r(l, 2),
            "close": _r(c, 2),
            "range_abs": 0.0,
            "body_abs": 0.0,
            "body_pct": 0.0,
            "upper_wick_pct": 0.0,
            "lower_wick_pct": 0.0,
            "bullish": c >= o,
            "bias": "Flat / Doji",
        }
    body_pct = body / rng * 100.0
    upper_pct = upper_wick / rng * 100.0
    lower_pct = lower_wick / rng * 100.0
    bull = c >= o
    if body_pct <= 20.0:
        if upper_pct >= 55.0:
            bias = "Upper-wick rejection"
        elif lower_pct >= 55.0:
            bias = "Lower-wick rejection (bid defense)"
        else:
            bias = "Indecision / Doji"
    elif body_pct >= 65.0:
        bias = "Bullish expansion" if bull else "Bearish expansion"
    elif upper_pct >= 45.0:
        bias = "Selling pressure into high"
    elif lower_pct >= 45.0:
        bias = "Buying tail off low"
    else:
        bias = "Steady bullish bar" if bull else "Steady bearish bar"

    return {
        "open": _r(o, 2),
        "high": _r(h, 2),
        "low": _r(l, 2),
        "close": _r(c, 2),
        "range_abs": _r(rng, 2),
        "body_abs": _r(body, 2),
        "body_pct": _r(body_pct, 0),
        "upper_wick_pct": _r(upper_pct, 0),
        "lower_wick_pct": _r(lower_pct, 0),
        "bullish": bull,
        "bias": bias,
    }


def _volatility_regime(atr_all: list[float | None]) -> tuple[str | None, float | None]:
    """Compare current ATR(14) against trailing 50-bar ATR mean."""
    valid = [v for v in atr_all if v is not None and v > 0]
    if len(valid) < 20:
        return None, None
    cur = valid[-1]
    window = valid[-50:]
    avg = sum(window) / len(window)
    if avg <= 0:
        return None, None
    ratio = cur / avg
    if ratio >= 1.25:
        return "Expanding", _r(ratio, 2)
    if ratio <= 0.78:
        return "Compressed", _r(ratio, 2)
    return "Normal", _r(ratio, 2)


def _movement_note(score: int, price: float, ema20: float | None,
                   atr14: float | None, rsi14: float | None,
                   range_pos: float | None, n_bars: int,
                   vol_regime: str | None = None) -> str:
    if n_bars < 20:
        return f"Limited history ({n_bars} bars)"
    atr_dist = None
    if ema20 is not None and atr14 and atr14 > 0:
        atr_dist = (price - ema20) / atr14

    if score >= 20:
        if (rsi14 is not None and rsi14 >= 70) or (atr_dist is not None and atr_dist > 2.2):
            return "Extended above EMA20 — pullback risk"
        if atr_dist is not None and -0.5 <= atr_dist <= 0.9:
            return "Pullback near EMA20 inside uptrend"
        if range_pos is not None and range_pos >= 88:
            return "Pressing 20-bar high (breakout watch)"
        return "Bullish BTC momentum aligned"
    if score <= -20:
        if (rsi14 is not None and rsi14 <= 30) or (atr_dist is not None and atr_dist < -2.2):
            return "Stretched below EMA20 — bounce risk"
        if atr_dist is not None and -0.9 <= atr_dist <= 0.5:
            return "Rally toward EMA20 inside downtrend"
        if range_pos is not None and range_pos <= 12:
            return "Testing 20-bar low (weak)"
        return "Bearish BTC pressure aligned"
    if vol_regime == "Compressed":
        return "Tight volatility compression — breakout watch"
    return "Consolidation / range-bound chop"


def analyze_timeframe(bars: list[dict], tf: str = DEFAULT_TF,
                      meta: dict | None = None, source: str = "live") -> dict:
    """Compute Bitcoin directional structure, price moves, volatility and recent bars."""
    if not bars or len(bars) < 2:
        raise ValueError(f"Need at least 2 bars to analyze BTC ({tf})")
    meta = meta or {}
    tf_key = normalize_tf(tf)
    closes = [b["close"] for b in bars]
    n = len(closes)
    price = closes[-1]
    prev_close = closes[-2]

    chg_1_abs = price - prev_close
    chg_1_pct = (chg_1_abs / prev_close * 100.0) if prev_close else 0.0
    chg_5_abs = (price - closes[-6]) if n >= 6 else None
    chg_5_pct = ((chg_5_abs / closes[-6]) * 100.0) if (chg_5_abs is not None and closes[-6]) else None
    chg_20_abs = (price - closes[-21]) if n >= 21 else None
    chg_20_pct = ((chg_20_abs / closes[-21]) * 100.0) if (chg_20_abs is not None and closes[-21]) else None

    ema20_all = ema_series(closes, 20)
    ema50_all = ema_series(closes, 50)
    ema200_all = ema_series(closes, 200)

    ema20 = ema20_all[-1] if n >= 20 else None
    ema50 = ema50_all[-1] if n >= 50 else None
    ema200 = ema200_all[-1] if n >= 200 else None

    ema20_slope_pct = None
    if n >= 25 and ema20_all[-6]:
        ema20_slope_pct = (ema20_all[-1] - ema20_all[-6]) / ema20_all[-6] * 100.0

    vs_ema20_abs = (price - ema20) if ema20 is not None else None
    vs_ema20_pct = (vs_ema20_abs / ema20 * 100.0) if ema20 else None
    vs_ema50_abs = (price - ema50) if ema50 is not None else None
    vs_ema50_pct = (vs_ema50_abs / ema50 * 100.0) if ema50 else None
    vs_ema200_abs = (price - ema200) if ema200 is not None else None
    vs_ema200_pct = (vs_ema200_abs / ema200 * 100.0) if ema200 else None

    rsi14 = rsi_series(closes, 14)[-1]
    atr_all = atr_series(bars, 14)
    atr14 = atr_all[-1]
    atr_pct = (atr14 / price * 100.0) if (atr14 is not None and price) else None
    vol_regime, vol_ratio = _volatility_regime(atr_all)

    win20 = bars[-20:]
    high_20 = max(b["high"] for b in win20)
    low_20 = min(b["low"] for b in win20)
    span_20 = high_20 - low_20
    range_pos_pct = ((price - low_20) / span_20 * 100.0) if span_20 > 0 else 50.0
    range_pos_pct = max(0.0, min(100.0, range_pos_pct))

    rvol = None
    if n >= 21:
        prev_vols = [b["volume"] for b in bars[-21:-1] if b.get("volume", 0) > 0]
        cur_vol = bars[-1].get("volume", 0)
        if prev_vols and cur_vol > 0:
            avg_v = sum(prev_vols) / len(prev_vols)
            if avg_v > 0:
                rvol = cur_vol / avg_v

    # --- ATR-normalized directional score (-100 .. +100) ------------------ #
    factors = []
    raw_pts = 0.0
    max_pts = 0.0
    norm_unit = atr14 if (atr14 is not None and atr14 > 0) else (price * 0.015 if price else 1.0)

    if ema20 is not None:
        max_pts += 20.0
        ratio20 = max(-1.0, min(1.0, (price - ema20) / (1.25 * norm_unit)))
        raw_pts += ratio20 * 20.0
        above20 = price > ema20
        st20 = "bull" if ratio20 >= 0.25 else ("bear" if ratio20 <= -0.25 else "flat")
        factors.append({
            "label": "Price vs EMA(20)",
            "state": st20,
            "detail": f"{fmt_usd(price)} {'>' if above20 else '<='} {fmt_usd(ema20)} ({vs_ema20_pct:+.2f}%)",
        })

    if ema20_slope_pct is not None:
        max_pts += 20.0
        slope_abs = ema20_all[-1] - ema20_all[-6]
        slope_ratio = max(-1.0, min(1.0, slope_abs / (0.8 * norm_unit)))
        raw_pts += slope_ratio * 20.0
        state = "bull" if slope_ratio >= 0.25 else ("bear" if slope_ratio <= -0.25 else "flat")
        factors.append({
            "label": "EMA(20) 5-bar slope",
            "state": state,
            "detail": f"{ema20_slope_pct:+.2f}% ({fmt_usd(slope_abs, signed=True)})",
        })

    if ema50 is not None and ema20 is not None:
        max_pts += 20.0
        p_ratio = max(-1.0, min(1.0, (price - ema50) / (1.5 * norm_unit)))
        s_ratio = max(-1.0, min(1.0, (ema20 - ema50) / (1.0 * norm_unit)))
        pts = p_ratio * 10.0 + s_ratio * 10.0
        raw_pts += pts
        st_med = "bull" if pts >= 6.0 else ("bear" if pts <= -6.0 else "flat")
        factors.append({
            "label": "Medium trend (EMA 20 / 50)",
            "state": st_med,
            "detail": f"Close {'>' if price > ema50 else '<='} EMA50 ({fmt_usd(ema50)}); "
                      f"EMA20 {'>' if ema20 > ema50 else '<='} EMA50",
        })

    if ema200 is not None:
        max_pts += 15.0
        above200 = price > ema200
        ratio200 = max(-1.0, min(1.0, (price - ema200) / (1.5 * norm_unit)))
        raw_pts += ratio200 * 15.0
        st200 = "bull" if ratio200 >= 0.25 else ("bear" if ratio200 <= -0.25 else "flat")
        factors.append({
            "label": "Long-term regime (EMA 200)",
            "state": st200,
            "detail": f"{fmt_usd(price)} {'>' if above200 else '<='} {fmt_usd(ema200)} ({vs_ema200_pct:+.2f}%)",
        })

    if rsi14 is not None:
        max_pts += 15.0
        if rsi14 >= 62:
            pts, st = 15.0, "bull"
        elif rsi14 > 54:
            pts, st = ((rsi14 - 54.0) / 8.0) * 15.0, "bull"
        elif rsi14 >= 46:
            pts, st = 0.0, "flat"
        elif rsi14 > 38:
            pts, st = -((46.0 - rsi14) / 8.0) * 15.0, "bear"
        else:
            pts, st = -15.0, "bear"
        raw_pts += pts
        factors.append({
            "label": "Momentum RSI(14)",
            "state": st,
            "detail": f"{rsi14:.1f} ({_rsi_label(rsi14)})",
        })

    if n >= 6:
        max_pts += 10.0
        box_weight = min(1.0, span_20 / (3.0 * norm_unit)) if span_20 > 0 else 0.0
        struct_pts = ((range_pos_pct - 50.0) / 50.0) * 5.0 * box_weight
        mom5_ratio = max(-1.0, min(1.0, (price - closes[-6]) / (2.0 * norm_unit)))
        mom5_pts = mom5_ratio * 5.0
        pts = struct_pts + mom5_pts
        raw_pts += pts
        st = "bull" if pts >= 3.0 else ("bear" if pts <= -3.0 else "flat")
        factors.append({
            "label": "20-bar range & 5-bar push",
            "state": st,
            "detail": f"{range_pos_pct:.0f}% of {fmt_usd(low_20)}–{fmt_usd(high_20)}, "
                      f"5-bar {chg_5_pct:+.2f}%",
        })

    if max_pts > 0:
        score = int(round(max(-100.0, min(100.0, 100.0 * raw_pts / max_pts))))
    else:
        score = 15 if chg_1_pct > 0 else (-15 if chg_1_pct < 0 else 0)

    direction, badge = _classify_score(score)
    note = _movement_note(score, price, ema20, atr14, rsi14, range_pos_pct, n,
                          vol_regime=vol_regime)

    # Recent candle tape (newest first, up to 12 bars) with ATR expansion tags
    recent_candles = []
    start_idx = max(0, n - 12)
    for idx in range(n - 1, start_idx - 1, -1):
        b = bars[idx]
        ref_prev = bars[idx - 1]["close"] if idx > 0 else b["open"]
        d_abs = b["close"] - ref_prev
        d_pct = (d_abs / ref_prev * 100.0) if ref_prev else 0.0
        c_rng = max(0.0, b["high"] - b["low"])
        ref_atr = atr_all[idx] if (idx < len(atr_all) and atr_all[idx] and atr_all[idx] > 0) else atr14
        atr_mult = (c_rng / ref_atr) if (ref_atr and ref_atr > 0) else None
        body = b["close"] - b["open"]
        if c_rng > 0 and abs(body) <= c_rng * 0.15:
            ctype, cbadge = "Doji", "flat"
        elif atr_mult is not None and atr_mult >= 1.5:
            if body >= 0:
                ctype, cbadge = "Impulse ↑", "up-strong"
            else:
                ctype, cbadge = "Impulse ↓", "down-strong"
        elif body >= 0:
            ctype, cbadge = "Bullish", "up"
        else:
            ctype, cbadge = "Bearish", "down"
        recent_candles.append({
            "time": b["time"],
            "open": _r(b["open"], 2),
            "high": _r(b["high"], 2),
            "low": _r(b["low"], 2),
            "close": _r(b["close"], 2),
            "chg_abs": _r(d_abs, 2),
            "chg_pct": _r(d_pct, 2),
            "range_abs": _r(c_rng, 2),
            "range_pct": _r((c_rng / b["open"] * 100.0) if b["open"] else 0.0, 2),
            "atr_mult": _r(atr_mult, 2),
            "candle_type": ctype,
            "candle_badge": cbadge,
            "volume": _r(b.get("volume", 0.0), 2),
            "bullish": b["close"] >= b["open"],
        })

    return {
        "symbol": SYMBOL,
        "name": meta.get("name") or "Bitcoin USD",
        "tf": tf_key,
        "tf_label": TIMEFRAMES[tf_key]["label"],
        "source": source,
        "bars": n,
        "last_bar_time": bars[-1]["time"],
        "price": _r(price, 2),
        "chg_1_abs": _r(chg_1_abs, 2),
        "chg_1_pct": _r(chg_1_pct, 2),
        "chg_5_abs": _r(chg_5_abs, 2),
        "chg_5_pct": _r(chg_5_pct, 2),
        "chg_20_abs": _r(chg_20_abs, 2),
        "chg_20_pct": _r(chg_20_pct, 2),
        "ema20": _r(ema20, 2),
        "ema50": _r(ema50, 2),
        "ema200": _r(ema200, 2),
        "ema20_slope_pct": _r(ema20_slope_pct, 2),
        "vs_ema20_abs": _r(vs_ema20_abs, 2),
        "vs_ema20_pct": _r(vs_ema20_pct, 2),
        "vs_ema50_abs": _r(vs_ema50_abs, 2),
        "vs_ema50_pct": _r(vs_ema50_pct, 2),
        "vs_ema200_abs": _r(vs_ema200_abs, 2),
        "vs_ema200_pct": _r(vs_ema200_pct, 2),
        "rsi14": _r(rsi14, 1),
        "rsi_label": _rsi_label(rsi14),
        "atr14": _r(atr14, 2),
        "atr_pct": _r(atr_pct, 2),
        "vol_regime": vol_regime,
        "vol_ratio": vol_ratio,
        "ref_stop_1_5atr": _r(atr14 * 1.5, 2) if atr14 is not None else None,
        "ref_stop_2atr": _r(atr14 * 2.0, 2) if atr14 is not None else None,
        "high_20": _r(high_20, 2),
        "low_20": _r(low_20, 2),
        "range_20_abs": _r(span_20, 2),
        "range_20_pct": _r((span_20 / low_20 * 100.0) if low_20 else 0.0, 2),
        "range_pos_pct": _r(range_pos_pct, 0),
        "rvol": _r(rvol, 2),
        "score": score,
        "direction": direction,
        "badge": badge,
        "note": note,
        "factors": factors,
        "candle": _candle_anatomy(bars[-1]),
        "recent_candles": recent_candles,
        "sparkline": price_sparkline(closes, ema20_all if n >= 20 else None, tail=40),
        "chart": price_sparkline(
            closes,
            ema20_all if n >= 20 else None,
            ema50_all if n >= 50 else None,
            width=260.0, height=72.0, tail=60,
        ),
    }


# --------------------------------------------------------------------------- #
# rolling lookback windows & UTC trading-session moves
# --------------------------------------------------------------------------- #
def _window_stats(label: str, span_note: str, bars: list[dict],
                  anchor_close: float) -> dict:
    end_price = bars[-1]["close"]
    hi = max(b["high"] for b in bars)
    lo = min(b["low"] for b in bars)
    rng = max(0.0, hi - lo)
    chg_abs = end_price - anchor_close
    chg_pct = (chg_abs / anchor_close * 100.0) if anchor_close else 0.0
    pos_pct = ((end_price - lo) / rng * 100.0) if rng > 0 else 50.0
    pos_pct = max(0.0, min(100.0, pos_pct))
    return {
        "label": label,
        "span_note": span_note,
        "start_price": _r(anchor_close, 2),
        "end_price": _r(end_price, 2),
        "chg_abs": _r(chg_abs, 2),
        "chg_pct": _r(chg_pct, 2),
        "high": _r(hi, 2),
        "low": _r(lo, 2),
        "range_abs": _r(rng, 2),
        "range_pct": _r((rng / lo * 100.0) if lo else 0.0, 2),
        "pos_pct": _r(pos_pct, 0),
    }


def compute_rolling_windows(bars_by_tf: dict[str, list[dict]]) -> list[dict]:
    """Build standard BTC rolling lookback moves: 1H, 4H, 24H, 7D, 30D, 90D."""
    b5 = bars_by_tf.get("5m") or []
    b15 = bars_by_tf.get("15m") or []
    b1h = bars_by_tf.get("1h") or []
    b4h = bars_by_tf.get("4h") or []
    b1d = bars_by_tf.get("1d") or []

    windows = []

    if len(b5) >= 13:
        windows.append(_window_stats("1H", "Last 12 × 5m bars", b5[-12:], b5[-13]["close"]))
    elif len(b15) >= 5:
        windows.append(_window_stats("1H", "Last 4 × 15m bars", b15[-4:], b15[-5]["close"]))
    elif len(b1h) >= 2:
        windows.append(_window_stats("1H", "Latest 1h bar", b1h[-1:], b1h[-2]["close"]))

    if len(b1h) >= 5:
        windows.append(_window_stats("4H", "Last 4 × 1h bars", b1h[-4:], b1h[-5]["close"]))
    elif len(b4h) >= 2:
        windows.append(_window_stats("4H", "Latest 4h bar", b4h[-1:], b4h[-2]["close"]))

    if len(b1h) >= 25:
        windows.append(_window_stats("24H", "Last 24 × 1h bars", b1h[-24:], b1h[-25]["close"]))
    elif len(b4h) >= 7:
        windows.append(_window_stats("24H", "Last 6 × 4h bars", b4h[-6:], b4h[-7]["close"]))
    elif len(b1d) >= 2:
        windows.append(_window_stats("24H", "Latest 1D bar", b1d[-1:], b1d[-2]["close"]))

    if len(b1h) >= 169:
        windows.append(_window_stats("7D", "Last 168 × 1h bars", b1h[-168:], b1h[-169]["close"]))
    elif len(b1d) >= 8:
        windows.append(_window_stats("7D", "Last 7 × 1D bars", b1d[-7:], b1d[-8]["close"]))

    if len(b1d) >= 31:
        windows.append(_window_stats("30D", "Last 30 × 1D bars", b1d[-30:], b1d[-31]["close"]))

    if len(b1d) >= 91:
        windows.append(_window_stats("90D", "Last 90 × 1D bars", b1d[-90:], b1d[-91]["close"]))

    return windows


def compute_sessions(bars_1h: list[dict]) -> list[dict]:
    """Summarize Bitcoin price movement across the latest UTC sessions from 1h bars."""
    if not bars_1h:
        return []
    # Bucket recent 1h bars by (date_str, session_key)
    grouped: dict[tuple[str, str], list[dict]] = {}
    for b in bars_1h[-72:]:
        dt = _parse_bar_dt(b.get("time"))
        if dt is None:
            continue
        dstr = dt.strftime("%Y-%m-%d")
        for key, _, _, hours in UTC_SESSIONS:
            if dt.hour in hours:
                grouped.setdefault((dstr, key), []).append(b)
                break

    sessions = []
    for key, label, span, _ in UTC_SESSIONS:
        matching_dates = sorted(d for (d, k) in grouped if k == key)
        if not matching_dates:
            continue
        latest_date = matching_dates[-1]
        sb = grouped[(latest_date, key)]
        open_p = sb[0]["open"]
        close_p = sb[-1]["close"]
        hi = max(b["high"] for b in sb)
        lo = min(b["low"] for b in sb)
        rng = max(0.0, hi - lo)
        chg_abs = close_p - open_p
        chg_pct = (chg_abs / open_p * 100.0) if open_p else 0.0
        sessions.append({
            "key": key,
            "label": label,
            "span": span,
            "date": latest_date,
            "bars": len(sb),
            "open": _r(open_p, 2),
            "close": _r(close_p, 2),
            "high": _r(hi, 2),
            "low": _r(lo, 2),
            "range_abs": _r(rng, 2),
            "chg_abs": _r(chg_abs, 2),
            "chg_pct": _r(chg_pct, 2),
        })
    return sessions


def summarize_mtf(rows: list[dict], failed: list[dict]) -> dict:
    """Summarize Bitcoin alignment across loaded timeframes (5m..1D)."""
    if not rows:
        return {
            "requested": len(TF_ORDER),
            "loaded": 0,
            "failed": len(failed),
            "bullish": 0,
            "neutral": 0,
            "bearish": 0,
            "avg_score": None,
            "regime": "Unavailable",
            "regime_badge": "flat",
            "summary": "Bitcoin multi-timeframe data unavailable",
        }

    bullish = sum(1 for r in rows if r["score"] >= 20)
    bearish = sum(1 for r in rows if r["score"] <= -20)
    neutral = len(rows) - bullish - bearish
    avg_score = round(sum(r["score"] for r in rows) / len(rows))

    by_tf = {r["tf"]: r for r in rows}
    if bullish == len(rows):
        regime, regime_badge = "All Timeframes Bullish", "up-strong"
    elif bearish == len(rows):
        regime, regime_badge = "All Timeframes Bearish", "down-strong"
    elif avg_score >= 20:
        regime, regime_badge = "Bullish Bias Across TFs", "up"
    elif avg_score <= -20:
        regime, regime_badge = "Bearish Bias Across TFs", "down"
    else:
        regime, regime_badge = "Mixed / Transitional", "flat"

    d1 = by_tf.get("1d")
    h4 = by_tf.get("4h")
    h1 = by_tf.get("1h")
    m15 = by_tf.get("15m")
    m5 = by_tf.get("5m")

    if bullish == len(rows):
        summary = f"All {len(rows)} timeframes aligned UP ({', '.join(r['tf_label'] for r in rows)})"
    elif bearish == len(rows):
        summary = f"All {len(rows)} timeframes aligned DOWN ({', '.join(r['tf_label'] for r in rows)})"
    elif (d1 and d1["score"] >= 20) and ((h1 and h1["score"] < 20) or (m15 and m15["score"] < 20)):
        summary = "Intraday pullback / consolidation inside Daily uptrend"
    elif (d1 and d1["score"] <= -20) and ((h1 and h1["score"] > -20) or (m15 and m15["score"] > -20)):
        summary = "Intraday bounce inside Daily downtrend"
    elif (h4 and h4["score"] >= 20) and (m15 and m15["score"] >= 20):
        summary = "4h and 15m momentum aligned UP"
    elif (h4 and h4["score"] <= -20) and (m15 and m15["score"] <= -20):
        summary = "4h and 15m momentum aligned DOWN"
    elif (m5 and m5["score"] >= 20) and (m15 and m15["score"] >= 20) and (h1 and h1["score"] <= -20):
        summary = "Short-term bounce (5m/15m) against 1h downtrend"
    else:
        summary = "Timeframes mixed — wait for alignment or range boundaries"

    return {
        "requested": len(TF_ORDER),
        "loaded": len(rows),
        "failed": len(failed),
        "bullish": bullish,
        "neutral": neutral,
        "bearish": bearish,
        "avg_score": avg_score,
        "regime": regime,
        "regime_badge": regime_badge,
        "summary": summary,
    }


# --------------------------------------------------------------------------- #
# 5-minute manual trade playbook (read-only BUY / TP / SL reference)
# --------------------------------------------------------------------------- #
def _build_manual_plan(*,
                       key: str,
                       side: str,
                       label: str,
                       order_type: str,
                       entry: float,
                       zone_low: float,
                       zone_high: float,
                       sl_dist: float,
                       sl_basis: str,
                       trigger_note: str,
                       spot_price: float,
                       atr14: float,
                       lot_size: float = DEFAULT_MANUAL_LOTS,
                       ref_spread: float = REF_CFD_SPREAD_USD,
                       max_risk_usd: float = DEFAULT_MAX_RISK_USD) -> dict:
    """Construct a geometry-checked manual scalp plan (BUY or SELL)."""
    entry_r = round(float(entry), 2)
    sl_dist_r = max(0.10, round(float(sl_dist), 2))
    if side == "BUY":
        sl_r = round(entry_r - sl_dist_r, 2)
        risk_pts = round(entry_r - sl_r, 2)
        tp1_dist = round(1.5 * risk_pts, 2)
        tp2_dist = round(2.5 * risk_pts, 2)
        be_trigger_r = round(entry_r + risk_pts, 2)
        tp1_r = round(entry_r + tp1_dist, 2)
        tp2_r = round(entry_r + tp2_dist, 2)
    else:
        sl_r = round(entry_r + sl_dist_r, 2)
        risk_pts = round(sl_r - entry_r, 2)
        tp1_dist = round(1.5 * risk_pts, 2)
        tp2_dist = round(2.5 * risk_pts, 2)
        be_trigger_r = round(entry_r - risk_pts, 2)
        tp1_r = round(entry_r - tp1_dist, 2)
        tp2_r = round(entry_r - tp2_dist, 2)

    z_lo = _r(min(zone_low, zone_high), 2)
    z_hi = _r(max(zone_low, zone_high), 2)

    to_entry_abs = _r(entry_r - spot_price, 2)
    to_entry_pct = _r((entry_r - spot_price) / spot_price * 100.0, 2) if spot_price else 0.0
    near_entry = abs(entry_r - spot_price) <= 0.25 * atr14

    sl_pct = _r(risk_pts / entry_r * 100.0, 2) if entry_r else 0.0
    tp1_pct = _r(tp1_dist / entry_r * 100.0, 2) if entry_r else 0.0
    tp2_pct = _r(tp2_dist / entry_r * 100.0, 2) if entry_r else 0.0
    sl_atr_mult = _r(risk_pts / atr14, 2) if atr14 > 0 else None

    band_lo = min(sl_r, tp2_r, spot_price)
    band_hi = max(sl_r, tp2_r, spot_price)
    band_span = max(0.01, band_hi - band_lo)

    def _band_pos(val: float) -> float:
        return round(max(0.0, min(100.0, (val - band_lo) / band_span * 100.0)), 1)

    gross_risk_usd = _r(risk_pts * lot_size, 2)
    gross_tp1_usd = _r(tp1_dist * lot_size, 2)
    gross_tp2_usd = _r(tp2_dist * lot_size, 2)
    spread_cost_usd = _r(ref_spread * lot_size, 2)
    eff_risk_pts = risk_pts + ref_spread
    net_risk_usd = _r(eff_risk_pts * lot_size, 2)
    net_tp1_usd = _r((tp1_dist - ref_spread) * lot_size, 2)
    net_tp2_usd = _r((tp2_dist - ref_spread) * lot_size, 2)
    net_tp2_rr = _r(max(0.0, tp2_dist - ref_spread) / eff_risk_pts, 2) if eff_risk_pts > 0 else 0.0
    spread_r = _r(ref_spread / risk_pts, 2) if risk_pts > 0 else 0.0
    max_lots_for_budget = (
        math.floor((max_risk_usd / eff_risk_pts) * 100.0) / 100.0
        if eff_risk_pts > 0 else 0.0
    )

    return {
        "key": key,
        "side": side,
        "label": label,
        "order_type": order_type,
        "entry": _r(entry_r, 2),
        "zone_low": z_lo,
        "zone_high": z_hi,
        "to_entry_abs": to_entry_abs,
        "to_entry_pct": to_entry_pct,
        "near_entry": near_entry,
        "sl": _r(sl_r, 2),
        "sl_dist": _r(risk_pts, 2),
        "sl_pct": sl_pct,
        "sl_atr_mult": sl_atr_mult,
        "sl_basis": sl_basis,
        "be_trigger": _r(be_trigger_r, 2),
        "tp1": _r(tp1_r, 2),
        "tp1_dist": _r(tp1_dist, 2),
        "tp1_pct": tp1_pct,
        "tp1_rr": 1.5,
        "tp2": _r(tp2_r, 2),
        "tp2_dist": _r(tp2_dist, 2),
        "tp2_pct": tp2_pct,
        "tp2_rr": 2.5,
        "trigger_note": trigger_note,
        "ladder": {
            "min": _r(band_lo, 2),
            "max": _r(band_hi, 2),
            "sl_pct": _band_pos(sl_r),
            "entry_pct": _band_pos(entry_r),
            "tp1_pct": _band_pos(tp1_r),
            "tp2_pct": _band_pos(tp2_r),
            "spot_pct": _band_pos(spot_price),
        },
        "sizing": {
            "lot_size": lot_size,
            "ref_spread_usd": ref_spread,
            "max_risk_budget_usd": max_risk_usd,
            "gross_risk_usd": gross_risk_usd,
            "gross_tp1_usd": gross_tp1_usd,
            "gross_tp2_usd": gross_tp2_usd,
            "spread_cost_usd": spread_cost_usd,
            "spread_r": spread_r,
            "net_risk_usd": net_risk_usd,
            "net_tp1_usd": net_tp1_usd,
            "net_tp2_usd": net_tp2_usd,
            "net_tp2_rr": net_tp2_rr,
            "suggested_max_lots": _r(max_lots_for_budget, 2),
        },
    }


def compute_manual_5m_guide(bars_5m: list[dict] | None,
                            by_tf: dict[str, dict] | None = None) -> dict:
    """Build a strictly read-only 5m manual BUY / TP / SL reference guide.

    Uses public BTC-USD 5m structure (EMA20/50, Wilder RSI14, ATR14, 10/20-bar
    swings) + 15m/1h multi-timeframe confluence and a ~$40 CFD spread check.
    Fails closed when fewer than 20 × 5m bars are loaded or ATR(14) <= 0.
    """
    by_tf = by_tf or {}
    n = len(bars_5m or [])
    unavailable_base = {
        "available": False,
        "tf": "5m",
        "tf_label": "5m",
        "bars": n,
        "min_bars": MANUAL_5M_MIN_BARS,
        "status": "UNAVAILABLE",
        "status_badge": "flat",
        "headline": "5m manual trade levels unavailable",
        "action_note": "",
        "recommended_key": None,
        "recommended": None,
        "alternate": None,
        "pullback": None,
        "breakout": None,
        "sell_reference": None,
        "confluence": [],
        "confluence_passed": 0,
        "confluence_total": 5,
        "spread_check": None,
        "alert": {
            "dedup_key": None,
            "buy_ready": False,
            "bearish_active": False,
            "in_entry_zone": False,
            "last_bar_high": None,
            "last_bar_low": None,
        },
    }
    if not bars_5m:
        return {**unavailable_base, "reason": "5m Bitcoin feed unavailable"}
    if n < MANUAL_5M_MIN_BARS:
        return {
            **unavailable_base,
            "reason": (
                f"Need at least {MANUAL_5M_MIN_BARS} × 5m bars (currently {n}) "
                f"for reliable EMA(20), ATR(14), and 20-bar swing levels"
            ),
        }

    row_5m = by_tf.get("5m") or analyze_timeframe(bars_5m, tf="5m")
    row_15m = by_tf.get("15m")
    row_1h = by_tf.get("1h")

    atr14 = row_5m.get("atr14")
    ema20 = row_5m.get("ema20")
    if atr14 is None or atr14 <= 0 or ema20 is None:
        return {
            **unavailable_base,
            "reason": "5m ATR(14) volatility is zero / flat — cannot compute valid SL/TP distances",
        }

    price = float(bars_5m[-1]["close"])
    ema50 = row_5m.get("ema50")
    ema200 = row_5m.get("ema200")
    rsi14 = row_5m.get("rsi14")
    score_5m = int(row_5m.get("score") or 0)
    vol_regime = row_5m.get("vol_regime")
    range_pos_pct = float(row_5m.get("range_pos_pct") or 50.0)
    candle = row_5m.get("candle") or {}

    swing_low_10 = min(b["low"] for b in bars_5m[-10:])
    swing_high_10 = max(b["high"] for b in bars_5m[-10:])
    low_20 = min(b["low"] for b in bars_5m[-20:])
    high_20 = max(b["high"] for b in bars_5m[-20:])
    prior_19 = bars_5m[-20:-1]
    prior_high_20 = max(b["high"] for b in prior_19)
    prior_low_20 = min(b["low"] for b in prior_19)
    recent5_low = min(b["low"] for b in bars_5m[-5:])
    recent5_high = max(b["high"] for b in bars_5m[-5:])

    atr_dist_ema20 = (price - ema20) / atr14

    # --- 1. Confluence checklist (5 checks) ------------------------------- #
    confluence = []
    htf_rows = [r for r in (row_15m, row_1h) if r is not None]
    s15 = row_15m["score"] if row_15m else None
    s1h = row_1h["score"] if row_1h else None
    if htf_rows:
        htf_avg = sum(r["score"] for r in htf_rows) / len(htf_rows)
        htf_bull = htf_avg >= 15 and all(r["score"] > -20 for r in htf_rows)
        htf_bear = htf_avg <= -15 and all(r["score"] < 20 for r in htf_rows)
        htf_hard_bear = (
            (s1h is not None and s1h <= -20 and (s15 is None or s15 <= 0))
            or (s15 is not None and s15 <= -35 and (s1h is None or s1h < 20))
        )
        parts = []
        if row_15m:
            parts.append(f"15m {row_15m['direction']} ({row_15m['score']:+d})")
        if row_1h:
            parts.append(f"1h {row_1h['direction']} ({row_1h['score']:+d})")
        htf_state = "bull" if htf_bull else ("bear" if (htf_bear or htf_hard_bear) else "flat")
        htf_detail = " · ".join(parts)
    else:
        htf_bull = False
        htf_bear = False
        htf_hard_bear = False
        htf_state = "flat"
        htf_detail = "15m/1h unavailable — 5m structure only"

    confluence.append({
        "label": "Higher-TF backdrop (15m / 1h)",
        "state": htf_state,
        "detail": htf_detail,
    })

    trend5_bull = price >= ema20 and (ema50 is None or ema20 >= ema50) and score_5m >= 20
    trend5_bear = price < ema20 and (ema50 is None or ema20 < ema50) and score_5m <= -20
    ema_detail = f"5m score {score_5m:+d}; EMA20 {fmt_usd(ema20)}"
    if ema50 is not None:
        ema_detail += f" / EMA50 {fmt_usd(ema50)}"
    confluence.append({
        "label": "5m EMA(20/50) trend alignment",
        "state": "bull" if trend5_bull else ("bear" if trend5_bear else "flat"),
        "detail": ema_detail,
    })

    breakout_favored = (
        score_5m >= 20
        and range_pos_pct >= 82.0
        and (vol_regime == "Compressed" or price >= prior_high_20 - 0.25 * atr14)
        and (rsi14 is None or rsi14 < 72.0)
    )
    stretch_cap = 1.40 if breakout_favored else 0.65

    if rsi14 is None:
        mom_state = "flat"
        mom_detail = f"RSI warming up; {atr_dist_ema20:+.2f}×ATR vs EMA20"
    elif 38.0 <= rsi14 < (72.0 if breakout_favored else 70.0) and -0.35 <= atr_dist_ema20 <= stretch_cap:
        mom_state = "bull"
        mom_detail = f"RSI {rsi14:.1f} (actionable) · {atr_dist_ema20:+.2f}×ATR vs EMA20"
    elif rsi14 >= 70.0 or atr_dist_ema20 > stretch_cap:
        mom_state = "flat"
        mom_detail = f"RSI {rsi14:.1f} · {atr_dist_ema20:+.2f}×ATR above EMA20 (stalk dip)"
    else:
        mom_state = "bear"
        mom_detail = f"RSI {rsi14:.1f} ({_rsi_label(rsi14)}) · {atr_dist_ema20:+.2f}×ATR vs EMA20"
    confluence.append({
        "label": "5m RSI(14) & EMA20 stretch",
        "state": mom_state,
        "detail": mom_detail,
    })

    c_bull = bool(candle.get("bullish")) and (candle.get("upper_wick_pct") or 0) < 50
    c_bear = (not candle.get("bullish")) and (candle.get("lower_wick_pct") or 0) < 50
    confluence.append({
        "label": "Latest 5m candle confirmation",
        "state": "bull" if c_bull else ("bear" if c_bear else "flat"),
        "detail": f"{candle.get('bias', '—')} ({fmt_usd(candle.get('close'))})",
    })

    spread_atr_pct = _r(REF_CFD_SPREAD_USD / atr14 * 100.0, 0)
    if atr14 >= 120.0:
        sp_state, sp_label, sp_badge = "bull", "Viable", "up"
        sp_note = f"5m ATR {fmt_usd(atr14)} covers ~${REF_CFD_SPREAD_USD:.0f} CFD spread ({spread_atr_pct:.0f}% of ATR)"
    elif atr14 >= 75.0:
        sp_state, sp_label, sp_badge = "flat", "Tight / Caution", "flat"
        sp_note = f"~${REF_CFD_SPREAD_USD:.0f} CFD spread eats {spread_atr_pct:.0f}% of 5m ATR ({fmt_usd(atr14)}) — prefer limit dip"
    else:
        sp_state, sp_label, sp_badge = "bear", "High Spread Drag", "down"
        sp_note = f"5m ATR ({fmt_usd(atr14)}) is compressed vs ~${REF_CFD_SPREAD_USD:.0f} CFD spread ({spread_atr_pct:.0f}% of ATR)"
    spread_check = {
        "ref_spread_usd": REF_CFD_SPREAD_USD,
        "atr14": _r(atr14, 2),
        "atr_share_pct": spread_atr_pct,
        "state": sp_state,
        "label": sp_label,
        "badge": sp_badge,
        "note": sp_note,
    }
    confluence.append({
        "label": "CFD spread vs 5m ATR viability",
        "state": sp_state,
        "detail": sp_note,
    })

    confluence_passed = sum(1 for c in confluence if c["state"] == "bull")

    # --- 2. Dual BUY Playbook: Pullback Buy + Breakout Buy ---------------- #
    # (A) Pullback Buy around 5m EMA(20)
    if -0.35 <= atr_dist_ema20 <= 0.50:
        pb_entry = price
        pb_order = "Market / Near EMA20 Zone"
        pb_zone_lo = ema20 - 0.20 * atr14
        pb_zone_hi = ema20 + 0.45 * atr14
        pb_trig = f"Price is inside the 5m EMA(20) support zone ({fmt_usd(pb_zone_lo)}–{fmt_usd(pb_zone_hi)}); confirm bullish hold."
    elif atr_dist_ema20 > 0.50:
        pb_entry = ema20 + 0.15 * atr14
        pb_order = "Buy Limit (Dip to 5m EMA20)"
        pb_zone_lo = ema20 - 0.15 * atr14
        pb_zone_hi = ema20 + 0.30 * atr14
        pb_trig = f"Wait for pullback into 5m EMA(20) zone ({fmt_usd(pb_zone_lo)}–{fmt_usd(pb_zone_hi)}) with bid defense."
    else:
        pb_entry = ema20 + 0.10 * atr14
        pb_order = "Buy Stop / Reclaim 5m EMA20"
        pb_zone_lo = ema20
        pb_zone_hi = ema20 + 0.25 * atr14
        pb_trig = f"Price is below 5m EMA(20); wait for a closed 5m candle reclaiming {fmt_usd(pb_entry)} before buying."

    pb_struct_sl = swing_low_10 - 0.25 * atr14
    pb_raw_dist = pb_entry - pb_struct_sl
    if pb_raw_dist < 1.5 * atr14:
        pb_sl_dist = 1.5 * atr14
        pb_sl_basis = f"1.50× 5m ATR(14) volatility floor (10-bar low {fmt_usd(swing_low_10)} is tighter than 1.5×ATR)"
    elif pb_raw_dist > 2.2 * atr14:
        pb_sl_dist = 2.2 * atr14
        pb_sl_basis = f"2.20× 5m ATR(14) max stop cap (10-bar low {fmt_usd(swing_low_10)} is wide)"
    else:
        pb_sl_dist = pb_raw_dist
        pb_sl_basis = f"Below 10-bar swing low ({fmt_usd(swing_low_10)}) minus 0.25×ATR buffer"

    pullback_plan = _build_manual_plan(
        key="pullback",
        side="BUY",
        label="Pullback Buy (5m EMA20 Support)",
        order_type=pb_order,
        entry=pb_entry,
        zone_low=pb_zone_lo,
        zone_high=pb_zone_hi,
        sl_dist=pb_sl_dist,
        sl_basis=pb_sl_basis,
        trigger_note=pb_trig,
        spot_price=price,
        atr14=atr14,
    )

    # (B) Breakout Buy above prior 20-bar high
    bo_trigger_lvl = prior_high_20 + 0.10 * atr14
    if bo_trigger_lvl <= price <= bo_trigger_lvl + 0.50 * atr14:
        bo_entry = price
        bo_order = "Market / Active 20-Bar Breakout"
        bo_trig = f"Breaking above prior 20-bar high ({fmt_usd(prior_high_20)}); require 5m close holding above {fmt_usd(prior_high_20)}."
    elif price > bo_trigger_lvl + 0.50 * atr14:
        bo_entry = bo_trigger_lvl
        bo_order = "Buy Limit (Breakout Retest)"
        bo_trig = f"Already extended above {fmt_usd(prior_high_20)}; wait for retest of {fmt_usd(bo_trigger_lvl)} support."
    else:
        bo_entry = bo_trigger_lvl
        bo_order = "Buy Stop / 5m Close > 20-Bar High"
        bo_trig = f"Enter only on a decisive 5m push & close above 20-bar high {fmt_usd(prior_high_20)} (+0.10×ATR buffer)."

    bo_struct_anchor = max(ema20 - 0.25 * atr14, recent5_low - 0.20 * atr14)
    bo_raw_dist = bo_entry - bo_struct_anchor
    if bo_raw_dist < 1.5 * atr14:
        bo_sl_dist = 1.5 * atr14
        bo_sl_basis = f"1.50× 5m ATR(14) breakout stop floor (5-bar low {fmt_usd(recent5_low)})"
    elif bo_raw_dist > 2.0 * atr14:
        bo_sl_dist = 2.0 * atr14
        bo_sl_basis = f"2.00× 5m ATR(14) breakout stop cap (EMA20 {fmt_usd(ema20)})"
    else:
        bo_sl_dist = bo_raw_dist
        bo_sl_basis = f"Below 5-bar breakout structure / EMA20 ({fmt_usd(bo_struct_anchor)})"

    breakout_plan = _build_manual_plan(
        key="breakout",
        side="BUY",
        label="Breakout Buy (20-Bar High)",
        order_type=bo_order,
        entry=bo_entry,
        zone_low=prior_high_20,
        zone_high=prior_high_20 + 0.20 * atr14,
        sl_dist=bo_sl_dist,
        sl_basis=bo_sl_basis,
        trigger_note=bo_trig,
        spot_price=price,
        atr14=atr14,
    )

    # Choose primary BUY plan
    recommended_key = "breakout" if breakout_favored else "pullback"
    recommended = breakout_plan if recommended_key == "breakout" else pullback_plan
    alternate = pullback_plan if recommended_key == "breakout" else breakout_plan

    # --- 3. Bearish / Short awareness (secondary reference when bearish) -- #
    short_active = (
        (score_5m <= -20 and (htf_bear or htf_hard_bear or not htf_rows))
        or (htf_hard_bear and score_5m < 20)
    )
    if range_pos_pct <= 18.0 and score_5m <= -20 and (rsi14 is None or rsi14 > 28.0):
        sh_lvl = prior_low_20 - 0.10 * atr14
        sh_entry = price if (sh_lvl - 0.50 * atr14 <= price <= sh_lvl) else sh_lvl
        sh_order = "Sell Stop / 5m Close < 20-Bar Low"
        sh_zone_lo, sh_zone_hi = prior_low_20 - 0.20 * atr14, prior_low_20
        sh_trig = f"Bearish breakdown below 20-bar low ({fmt_usd(prior_low_20)})."
        sh_anchor = min(ema20 + 0.25 * atr14, recent5_high + 0.20 * atr14)
    else:
        if -0.35 <= atr_dist_ema20 <= 0.35:
            sh_entry = price
            sh_order = "Market / Near EMA20 Rejection"
        elif atr_dist_ema20 < -0.35:
            sh_entry = ema20 - 0.15 * atr14
            sh_order = "Sell Limit (Rally to 5m EMA20)"
        else:
            sh_entry = ema20 - 0.10 * atr14
            sh_order = "Sell Stop (Break Back < 5m EMA20)"
        sh_zone_lo, sh_zone_hi = ema20 - 0.25 * atr14, ema20 + 0.15 * atr14
        sh_trig = f"Bearish trend rejection near 5m EMA(20) ({fmt_usd(ema20)})."
        sh_anchor = swing_high_10 + 0.25 * atr14

    sh_raw_dist = sh_anchor - sh_entry
    sh_sl_dist = max(1.5 * atr14, min(2.2 * atr14, sh_raw_dist))
    sh_basis = f"Above 10-bar swing high ({fmt_usd(swing_high_10)}) + 0.25×ATR (1.5–2.2×ATR)"
    sell_plan = _build_manual_plan(
        key="short",
        side="SELL",
        label="5m SELL (Short) Reference",
        order_type=sh_order,
        entry=sh_entry,
        zone_low=sh_zone_lo,
        zone_high=sh_zone_hi,
        sl_dist=sh_sl_dist,
        sl_basis=sh_basis,
        trigger_note=sh_trig,
        spot_price=price,
        atr14=atr14,
    )
    sell_plan["active"] = bool(short_active)

    # --- 4. Traffic-light readiness verdict for manual 5m BUY ------------- #
    if short_active:
        status = "STAND ASIDE — BEARISH"
        status_badge = "down-strong" if (score_5m <= -35 and (htf_bear or htf_hard_bear)) else "down"
        reclaim_ref = max(ema20, ema50) if ema50 is not None else ema20
        headline = "Bearish 5m / HTF pressure — avoid forcing manual longs"
        action_note = (
            f"Wait for 5m to reclaim {fmt_usd(reclaim_ref)} before buying. "
            f"Bearish 5m SELL reference is shown below if trading both sides."
        )
    elif score_5m >= 20 and atr14 < 75.0:
        status = "CAUTION — TIGHT ATR"
        status_badge = "flat"
        headline = "5m range compressed vs CFD spread — wait for volatility expansion"
        action_note = (
            f"5m ATR(14) is {fmt_usd(atr14)}, so ~${REF_CFD_SPREAD_USD:.0f} spread "
            f"consumes a large share of 1R. Prefer limit dips or higher timeframe."
        )
    elif score_5m >= 20 and (
        (rsi14 is not None and rsi14 >= (72.0 if recommended_key == "breakout" else 70.0))
        or (recommended_key == "pullback" and atr_dist_ema20 > 0.65)
        or (recommended_key == "breakout" and price > prior_high_20 + 0.50 * atr14)
    ):
        status = "WAIT FOR PULLBACK"
        status_badge = "flat"
        headline = "5m uptrend intact, but price is stretched — wait for dip"
        action_note = (
            f"Do not chase market at {fmt_usd(price)}. Stalk a pullback toward "
            f"{fmt_usd(pullback_plan['entry'])} (EMA20 zone) for cleaner R:R."
        )
    elif score_5m >= 20 and not htf_hard_bear and (
        (recommended_key == "pullback" and -0.35 <= atr_dist_ema20 <= 0.65 and (rsi14 is None or 38.0 <= rsi14 < 70.0))
        or (recommended_key == "breakout" and prior_high_20 - 0.25 * atr14 <= price <= prior_high_20 + 0.50 * atr14 and (rsi14 is None or rsi14 < 72.0))
    ):
        status = "BUY READY"
        status_badge = "up-strong" if confluence_passed >= 4 else "up"
        if recommended_key == "breakout":
            headline = "5m Breakout Buy setup aligned near 20-bar high"
        else:
            headline = "5m Pullback Buy setup aligned near EMA(20) support"
        action_note = (
            f"Place SL at {fmt_usd(recommended['sl'])} immediately on entry, "
            f"lock SL to breakeven ({fmt_usd(recommended['entry'])}) at TP1 {fmt_usd(recommended['tp1'])} (+1.5R), "
            f"and trail/hold runner for TP2 {fmt_usd(recommended['tp2'])} (+2.5R)."
        )
    else:
        status = "WAIT FOR TRIGGER / RECLAIM"
        status_badge = "flat"
        if htf_bull and score_5m <= -20:
            headline = "5m pulling back inside 15m/1h uptrend — wait for 5m reclaim"
        else:
            headline = "5m structure mixed / range-bound — wait for reclaim or breakout"
        action_note = (
            f"Wait for a closed 5m bar reclaiming EMA(20) ({fmt_usd(pullback_plan['entry'])}) "
            f"or breaking 20-bar high ({fmt_usd(breakout_plan['entry'])})."
        )

    last_bar = bars_5m[-1]
    in_entry_zone = (
        recommended["zone_low"] <= price <= recommended["zone_high"]
    )
    alert_meta = {
        "dedup_key": f"{row_5m['last_bar_time']}|{status}|{recommended_key}",
        "buy_ready": status == "BUY READY",
        "bearish_active": (status == "STAND ASIDE — BEARISH") and bool(short_active),
        "in_entry_zone": bool(in_entry_zone),
        "last_bar_high": _r(float(last_bar["high"]), 2),
        "last_bar_low": _r(float(last_bar["low"]), 2),
    }

    return {
        "available": True,
        "tf": "5m",
        "tf_label": "5m",
        "bars": n,
        "min_bars": MANUAL_5M_MIN_BARS,
        "last_bar_time": row_5m["last_bar_time"],
        "source": row_5m.get("source", "live"),
        "price": _r(price, 2),
        "ema20": _r(ema20, 2),
        "ema50": _r(ema50, 2),
        "ema200": _r(ema200, 2),
        "rsi14": _r(rsi14, 1),
        "atr14": _r(atr14, 2),
        "high_20": _r(high_20, 2),
        "low_20": _r(low_20, 2),
        "swing_low_10": _r(swing_low_10, 2),
        "swing_high_10": _r(swing_high_10, 2),
        "score_5m": score_5m,
        "status": status,
        "status_badge": status_badge,
        "headline": headline,
        "action_note": action_note,
        "recommended_key": recommended_key,
        "recommended": recommended,
        "alternate": alternate,
        "pullback": pullback_plan,
        "breakout": breakout_plan,
        "sell_reference": sell_plan,
        "confluence": confluence,
        "confluence_passed": confluence_passed,
        "confluence_total": len(confluence),
        "spread_check": spread_check,
        "alert": alert_meta,
    }


# --------------------------------------------------------------------------- #
# main view builder
# --------------------------------------------------------------------------- #
def build(*, tf: str | None = None,
          refresh: bool = False,
          data_dir: Path | str | None = DEFAULT_DATA_DIR,
          live_fetch: bool = True,
          cache: BarCache | None = _CACHE,
          timeout: float = DEFAULT_TIMEOUT_SECONDS,
          fetcher=None,
          now: datetime | None = None) -> dict:
    """Assemble the read-only Bitcoin-Only Price Movements context for `/btc`."""
    tf_key = normalize_tf(tf)

    # Fetch native timeframes first; 4h can reuse 1h resampling if needed.
    direct_tfs = ("5m", "15m", "1h", "1d")
    fetched: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = {
            t: pool.submit(
                fetch_btc_bars, t,
                data_dir=data_dir, live_fetch=live_fetch, cache=cache,
                refresh=refresh, timeout=timeout, fetcher=fetcher,
            )
            for t in direct_tfs
        }
        for t in direct_tfs:
            fetched[t] = futs[t].result()

    # Handle 4h: local CSV or custom fetcher first, else resample 1h bars, else live Kraken 4h.
    local_4h = load_local_bars(data_dir, "4h")
    if local_4h is not None:
        fetched["4h"] = {"ok": True, **local_4h}
    elif fetcher is not None:
        res_4h = fetch_btc_bars(
            "4h", data_dir=data_dir, live_fetch=live_fetch,
            cache=cache, refresh=refresh, timeout=timeout, fetcher=fetcher,
        )
        if res_4h.get("ok"):
            fetched["4h"] = res_4h
        elif fetched.get("1h", {}).get("ok"):
            resampled = resample_1h_to_4h(fetched["1h"]["bars"])
            if len(resampled) >= 2:
                fetched["4h"] = {
                    "ok": True,
                    "symbol": SYMBOL,
                    "bars": resampled,
                    "source": f"{fetched['1h'].get('source', 'live')} (1h->4h)",
                    "meta": fetched["1h"].get("meta") or {"name": "Bitcoin USD"},
                }
            else:
                fetched["4h"] = res_4h
        else:
            fetched["4h"] = res_4h
    elif fetched.get("1h", {}).get("ok"):
        resampled = resample_1h_to_4h(fetched["1h"]["bars"])
        if len(resampled) >= 2:
            fetched["4h"] = {
                "ok": True,
                "symbol": SYMBOL,
                "bars": resampled,
                "source": f"{fetched['1h'].get('source', 'live')} (1h->4h)",
                "meta": fetched["1h"].get("meta") or {"name": "Bitcoin USD"},
            }
        else:
            fetched["4h"] = fetch_btc_bars(
                "4h", data_dir=data_dir, live_fetch=live_fetch,
                cache=cache, refresh=refresh, timeout=timeout, fetcher=None,
            )
    else:
        fetched["4h"] = fetch_btc_bars(
            "4h", data_dir=data_dir, live_fetch=live_fetch,
            cache=cache, refresh=refresh, timeout=timeout, fetcher=None,
        )

    rows = []
    failed = []
    bars_by_tf: dict[str, list[dict]] = {}
    for t in TF_ORDER:
        res = fetched.get(t) or {"ok": False, "tf": t, "error": "not fetched"}
        bars = res.get("bars") or []
        if res.get("ok") and len(bars) >= 2:
            bars_by_tf[t] = bars
            rows.append(
                analyze_timeframe(
                    bars, tf=t, meta=res.get("meta"), source=res.get("source", "live"),
                )
            )
        else:
            err = res.get("error") or ("insufficient bars" if res.get("ok") else "unavailable")
            failed.append({"tf": t, "label": TIMEFRAMES[t]["label"], "error": err})

    by_tf = {r["tf"]: r for r in rows}
    focused = by_tf.get(tf_key) if tf_key in by_tf else (rows[0] if rows else None)

    windows = compute_rolling_windows(bars_by_tf) if rows else []
    window_24h = next((w for w in windows if w["label"] == "24H"), None)
    window_1h = next((w for w in windows if w["label"] == "1H"), None)
    sessions = compute_sessions(bars_by_tf.get("1h") or []) if rows else []
    mtf = summarize_mtf(rows, failed)
    manual_5m = compute_manual_5m_guide(bars_by_tf.get("5m"), by_tf)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S UTC")

    # Latest spot reference prefers shortest loaded timeframe (most recent close)
    spot_row = (
        by_tf.get("5m")
        or by_tf.get("15m")
        or by_tf.get("1h")
        or focused
    )

    return {
        "available": bool(rows),
        "symbol": SYMBOL,
        "tf": focused["tf"] if focused else tf_key,
        "requested_tf": tf_key,
        "timeframes": [{"key": k, "label": TIMEFRAMES[k]["label"]} for k in TF_ORDER],
        "rows": rows,
        "failed": failed,
        "focus": focused,
        "spot": {
            "price": spot_row["price"],
            "last_bar_time": spot_row["last_bar_time"],
            "source": spot_row["source"],
            "tf_label": spot_row["tf_label"],
        } if spot_row else None,
        "window_1h": window_1h,
        "window_24h": window_24h,
        "windows": windows,
        "sessions": sessions,
        "mtf": mtf,
        "manual_5m": manual_5m,
        "generated_at": stamp,
    }
