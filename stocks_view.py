"""Read-only stock & macro direction analysis for the dashboard's STOCKS tab.

This module provides a reference market-direction view for manual trading
discretion. Like `scalp_view.py`, it is strictly read-only with respect to the
trading engines:

  * Never imports `config`, `mt5_bridge`, or any bot state module.
  * Never opens an MT5 / RPyC connection and never places or simulates orders.
  * Never writes to `logs/`, `btc/logs/`, `plans/`, or `data/`.
  * Uses only the Python standard library so it imports cleanly in the deploy
    gate (`tools/smoke_test.py`) without optional web/science dependencies.

Data sources (fail-closed)
--------------------------
1. Optional local bar CSVs under `data_dir` (e.g. `data/stocks/SPY_1d.csv` or
   `SPY.csv`) when present — also makes tests and offline environments exact.
2. Live public OHLCV quotes via Yahoo Finance chart JSON API (`1d`, `1h`,
   `15m`, `5m`) with a Stooq daily CSV fallback for US stocks/ETFs when Yahoo
   is unreachable on `1d`.
3. If a symbol or feed cannot be reached (e.g. offline host, sandboxed network,
   unknown symbol), this module fails closed: it reports the error clearly and
   never invents prices or directional calls.
"""
from __future__ import annotations

import csv
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

SYMBOL_RE = re.compile(r"^[A-Za-z0-9.\-^=]{1,16}$")
MAX_SYMBOLS = 24
DEFAULT_TTL_SECONDS = 120.0
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_WORKERS = 6
DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data" / "stocks"

PRESET_GROUPS = {
    "core": {
        "label": "Core Market & Proxies",
        "symbols": [
            "SPY", "QQQ", "DIA", "IWM",
            "NVDA", "AAPL", "MSFT", "TSLA", "AMD", "META",
            "COIN", "MSTR", "GLD", "UUP",
        ],
    },
    "indices": {
        "label": "US Indices & Macro",
        "symbols": ["SPY", "QQQ", "DIA", "IWM", "^VIX", "TLT", "GLD", "UUP"],
    },
    "tech": {
        "label": "Mega-Cap & Tech",
        "symbols": [
            "NVDA", "AAPL", "MSFT", "AMZN", "GOOGL",
            "META", "TSLA", "AMD", "AVGO", "NFLX",
        ],
    },
    "macro": {
        "label": "Macro, Metals & Crypto Proxies",
        "symbols": [
            "GLD", "SLV", "UUP", "TLT", "USO",
            "COIN", "MSTR", "IBIT", "XLE", "XLF",
        ],
    },
}

TIMEFRAMES = {
    "5m":  {"label": "5m",  "yahoo_interval": "5m",  "yahoo_range": "5d",  "stooq_i": None},
    "15m": {"label": "15m", "yahoo_interval": "15m", "yahoo_range": "1mo", "stooq_i": None},
    "1h":  {"label": "1h",  "yahoo_interval": "60m", "yahoo_range": "3mo", "stooq_i": None},
    "1d":  {"label": "1D",  "yahoo_interval": "1d",  "yahoo_range": "1y",  "stooq_i": "d"},
}
DEFAULT_GROUP = "core"
DEFAULT_TF = "1d"
MTF_ORDER = ("15m", "1h", "1d")

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) ScalperMarketRef/1.0"


# --------------------------------------------------------------------------- #
# small numeric / symbol helpers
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


def normalize_tf(tf: str | None) -> str:
    key = str(tf or DEFAULT_TF).strip().lower()
    return key if key in TIMEFRAMES else DEFAULT_TF


def parse_symbols(raw_symbols=None, group: str | None = None,
                  max_count: int = MAX_SYMBOLS):
    """Return (symbols, group_key, rejected_tokens)."""
    group_key = str(group or DEFAULT_GROUP).strip().lower()
    if group_key not in PRESET_GROUPS:
        group_key = DEFAULT_GROUP

    if raw_symbols is None:
        return list(PRESET_GROUPS[group_key]["symbols"]), group_key, []

    if isinstance(raw_symbols, str):
        tokens = [t for t in re.split(r"[\s,;]+", raw_symbols.strip()) if t]
    elif isinstance(raw_symbols, (list, tuple)):
        tokens = [str(t).strip() for t in raw_symbols if str(t).strip()]
    else:
        tokens = []

    if not tokens:
        return list(PRESET_GROUPS[group_key]["symbols"]), group_key, []

    seen = set()
    kept = []
    rejected = []
    for tok in tokens:
        sym = tok.upper()
        if not SYMBOL_RE.match(sym):
            rejected.append(tok)
            continue
        if sym in seen:
            continue
        seen.add(sym)
        kept.append(sym)
        if len(kept) >= max_count:
            break

    return kept, "custom", rejected


# --------------------------------------------------------------------------- #
# thread-safe TTL cache
# --------------------------------------------------------------------------- #
class BarCache:
    def __init__(self, ttl_seconds: float = DEFAULT_TTL_SECONDS,
                 max_entries: int = 256):
        self.ttl_seconds = float(ttl_seconds)
        self.max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._store: dict[tuple[str, str], tuple[float, dict]] = {}

    def get(self, symbol: str, tf: str, now_ts: float | None = None):
        now_ts = time.time() if now_ts is None else now_ts
        with self._lock:
            item = self._store.get((symbol, tf))
            if not item:
                return None
            expires_at, payload = item
            if now_ts >= expires_at:
                self._store.pop((symbol, tf), None)
                return None
            return payload

    def put(self, symbol: str, tf: str, payload: dict,
            now_ts: float | None = None) -> None:
        now_ts = time.time() if now_ts is None else now_ts
        with self._lock:
            if len(self._store) >= self.max_entries:
                oldest_key = min(self._store, key=lambda k: self._store[k][0])
                self._store.pop(oldest_key, None)
            self._store[(symbol, tf)] = (now_ts + self.ttl_seconds, payload)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


_CACHE = BarCache()


# --------------------------------------------------------------------------- #
# bar loaders (local CSV + Yahoo Finance + Stooq daily fallback)
# --------------------------------------------------------------------------- #
def _safe_filename_stem(symbol: str) -> str:
    return re.sub(r"[^A-Za-z0-9.\-]", "_", symbol.upper())


def load_local_bars(data_dir: Path | str | None, symbol: str, tf: str):
    """Load bars from `<data_dir>/<SYMBOL>_<tf>.csv` or `<SYMBOL>.csv` if present."""
    if not data_dir:
        return None
    root = Path(data_dir)
    if not root.is_dir():
        return None
    stem = _safe_filename_stem(symbol)
    candidates = [
        root / f"{stem}_{tf}.csv",
        root / f"{stem}.csv",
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
        "symbol": symbol,
        "bars": bars[-300:],
        "source": f"local:{path.name}",
        "meta": {"name": symbol, "currency": "USD", "exchange": "local"},
    }


def parse_yahoo_chart(payload: dict, symbol: str) -> dict:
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
        raise ValueError(f"Insufficient valid bars for {symbol} ({len(bars)})")

    return {
        "symbol": symbol,
        "bars": bars,
        "source": "yahoo",
        "meta": {
            "name": meta.get("shortName") or meta.get("longName") or symbol,
            "currency": meta.get("currency") or "",
            "exchange": meta.get("exchangeName") or "",
        },
    }


def _fetch_yahoo(symbol: str, tf: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    spec = TIMEFRAMES[tf]
    qsym = urllib.parse.quote(symbol, safe="")
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{qsym}"
        f"?interval={spec['yahoo_interval']}&range={spec['yahoo_range']}&includePrePost=false"
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return parse_yahoo_chart(json.loads(raw), symbol)


def parse_stooq_csv(text: str, symbol: str) -> dict:
    """Parse Stooq daily CSV (`Date,Open,High,Low,Close,Volume`)."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) < 3:
        raise ValueError(f"Stooq returned too few rows for {symbol}")
    reader = csv.DictReader(lines)
    bars = []
    for row in reader:
        o = _num(row.get("Open"))
        h = _num(row.get("High"))
        l = _num(row.get("Low"))
        c = _num(row.get("Close"))
        v = _num(row.get("Volume"))
        d = str(row.get("Date") or "").strip()
        if None in (o, h, l, c) or c <= 0 or not d:
            continue
        bars.append({
            "time": d,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v if (v is not None and v >= 0) else 0.0,
        })
    if len(bars) < 2:
        raise ValueError(f"Stooq returned insufficient valid bars for {symbol}")
    return {
        "symbol": symbol,
        "bars": bars[-260:],
        "source": "stooq",
        "meta": {"name": symbol, "currency": "USD", "exchange": "stooq"},
    }


def _fetch_stooq(symbol: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    if any(ch in symbol for ch in ("^", "=")):
        raise ValueError(f"Stooq fallback unsupported for {symbol}")
    stooq_sym = symbol.lower()
    if "." not in stooq_sym:
        stooq_sym = f"{stooq_sym}.us"
    url = f"https://stooq.com/q/d/l/?s={urllib.parse.quote(stooq_sym)}&i=d"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", "replace")
    return parse_stooq_csv(text, symbol)


def fetch_symbol_bars(symbol: str, tf: str, *,
                      data_dir: Path | str | None = DEFAULT_DATA_DIR,
                      live_fetch: bool = True,
                      cache: BarCache | None = _CACHE,
                      refresh: bool = False,
                      timeout: float = DEFAULT_TIMEOUT_SECONDS,
                      fetcher=None) -> dict:
    """Return {'ok': True, ...} or {'ok': False, 'symbol': ..., 'error': ...}."""
    local = load_local_bars(data_dir, symbol, tf)
    if local is not None:
        return {"ok": True, **local}

    if cache is not None and not refresh:
        cached = cache.get(symbol, tf)
        if cached is not None:
            return {"ok": True, **cached, "cached": True}

    if fetcher is not None:
        try:
            payload = fetcher(symbol, tf)
            if cache is not None and payload and payload.get("bars"):
                cache.put(symbol, tf, payload)
            return {"ok": True, **payload}
        except Exception as exc:
            return {"ok": False, "symbol": symbol, "error": str(exc)}

    if not live_fetch:
        return {
            "ok": False,
            "symbol": symbol,
            "error": "Live market fetch disabled and no local bar file found",
        }

    errors = []
    try:
        payload = _fetch_yahoo(symbol, tf, timeout=timeout)
        if cache is not None:
            cache.put(symbol, tf, payload)
        return {"ok": True, **payload}
    except Exception as exc:
        errors.append(f"yahoo: {exc}")

    if tf == "1d":
        try:
            payload = _fetch_stooq(symbol, timeout=timeout)
            if cache is not None:
                cache.put(symbol, tf, payload)
            return {"ok": True, **payload}
        except Exception as exc:
            errors.append(f"stooq: {exc}")

    return {"ok": False, "symbol": symbol, "error": "; ".join(errors)}


# --------------------------------------------------------------------------- #
# pure-Python technical indicators & direction model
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


def price_sparkline(closes: list[float], ema20s: list[float] | None = None,
                    width: float = 120.0, height: float = 34.0,
                    tail: int = 40) -> dict:
    """Pure SVG polyline coordinates for a price series + optional EMA20 overlay."""
    vals = [float(v) for v in (closes or [])[-tail:] if _num(v) is not None]
    if len(vals) < 2:
        return {}
    ema_vals = []
    if ema20s and len(ema20s) >= len(vals):
        ema_vals = [float(v) for v in ema20s[-len(vals):] if _num(v) is not None]

    combined = vals + (ema_vals if len(ema_vals) == len(vals) else [])
    lo, hi = min(combined), max(combined)
    span = hi - lo
    if span <= 0:
        return {}
    step = width / (len(vals) - 1)

    def y(v: float) -> float:
        return round(height - (v - lo) / span * height, 2)

    pts = " ".join(f"{round(i * step, 2)},{y(v)}" for i, v in enumerate(vals))
    ema_pts = ""
    if len(ema_vals) == len(vals):
        ema_pts = " ".join(f"{round(i * step, 2)},{y(v)}" for i, v in enumerate(ema_vals))

    return {
        "points": pts,
        "ema_points": ema_pts,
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


def _manual_note(score: int, price: float, ema20: float | None,
                 atr14: float | None, rsi14: float | None,
                 range_pos: float | None, n_bars: int) -> str:
    if n_bars < 20:
        return f"Limited history ({n_bars} bars)"
    atr_dist = None
    if ema20 is not None and atr14 and atr14 > 0:
        atr_dist = (price - ema20) / atr14

    if score >= 20:
        if (rsi14 is not None and rsi14 >= 70) or (atr_dist is not None and atr_dist > 2.2):
            return "Extended above EMA20 — pullback risk"
        if atr_dist is not None and -0.5 <= atr_dist <= 0.9:
            return "Near EMA20 inside uptrend"
        if range_pos is not None and range_pos >= 88:
            return "Pressing 20-bar high (breakout watch)"
        return "Bullish structure aligned"
    if score <= -20:
        if (rsi14 is not None and rsi14 <= 30) or (atr_dist is not None and atr_dist < -2.2):
            return "Stretched below EMA20 — bounce risk"
        if atr_dist is not None and -0.9 <= atr_dist <= 0.5:
            return "Near EMA20 inside downtrend"
        if range_pos is not None and range_pos <= 12:
            return "Testing 20-bar low (weak)"
        return "Bearish structure aligned"
    return "Mixed signals / range-bound"


def analyze_symbol(symbol: str, bars: list[dict], tf: str = DEFAULT_TF,
                   meta: dict | None = None, source: str = "live") -> dict:
    """Compute directional trend, momentum, volatility and manual reference notes."""
    if not bars or len(bars) < 2:
        raise ValueError(f"Need at least 2 bars to analyze {symbol}")
    meta = meta or {}
    closes = [b["close"] for b in bars]
    n = len(closes)
    price = closes[-1]
    prev_close = closes[-2]
    chg_1_pct = ((price - prev_close) / prev_close * 100.0) if prev_close else 0.0
    chg_5_pct = ((price - closes[-6]) / closes[-6] * 100.0) if n >= 6 and closes[-6] else None
    chg_20_pct = ((price - closes[-21]) / closes[-21] * 100.0) if n >= 21 and closes[-21] else None

    ema20_all = ema_series(closes, 20)
    ema50_all = ema_series(closes, 50)
    ema200_all = ema_series(closes, 200)

    ema20 = ema20_all[-1] if n >= 20 else None
    ema50 = ema50_all[-1] if n >= 50 else None
    ema200 = ema200_all[-1] if n >= 200 else None

    ema20_slope_pct = None
    if n >= 25 and ema20_all[-6]:
        ema20_slope_pct = (ema20_all[-1] - ema20_all[-6]) / ema20_all[-6] * 100.0

    vs_ema20_pct = ((price - ema20) / ema20 * 100.0) if ema20 else None
    vs_ema50_pct = ((price - ema50) / ema50 * 100.0) if ema50 else None
    vs_ema200_pct = ((price - ema200) / ema200 * 100.0) if ema200 else None

    rsi14 = rsi_series(closes, 14)[-1]
    atr14 = atr_series(bars, 14)[-1]
    atr_pct = (atr14 / price * 100.0) if (atr14 is not None and price) else None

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

    # --- Transparent directional scoring (-100 .. +100) -------------------- #
    # Distances are normalized by ATR(14) when available so sideways/choppy
    # noise inside ~0.5 ATR of flat EMAs stays NEUTRAL instead of whipsawing.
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
            "detail": f"{price:.2f} {'>' if above20 else '<='} {ema20:.2f} ({vs_ema20_pct:+.2f}%)",
        })

    if ema20_slope_pct is not None:
        max_pts += 20.0
        slope_abs = ema20_all[-1] - ema20_all[-6]
        slope_ratio = max(-1.0, min(1.0, slope_abs / (0.8 * norm_unit)))
        pts = slope_ratio * 20.0
        raw_pts += pts
        state = "bull" if slope_ratio >= 0.25 else ("bear" if slope_ratio <= -0.25 else "flat")
        factors.append({
            "label": "EMA(20) 5-bar slope",
            "state": state,
            "detail": f"{ema20_slope_pct:+.2f}% over 5 bars",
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
            "detail": f"Close {'>' if price > ema50 else '<='} EMA50 ({ema50:.2f}); "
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
            "detail": f"{price:.2f} {'>' if above200 else '<='} {ema200:.2f} ({vs_ema200_pct:+.2f}%)",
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
        box_weight = min(1.0, (high_20 - low_20) / (3.0 * norm_unit)) if (high_20 - low_20) > 0 else 0.0
        struct_pts = ((range_pos_pct - 50.0) / 50.0) * 5.0 * box_weight
        mom5_ratio = max(-1.0, min(1.0, (price - closes[-6]) / (2.0 * norm_unit)))
        mom5_pts = mom5_ratio * 5.0
        pts = struct_pts + mom5_pts
        raw_pts += pts
        st = "bull" if pts >= 3.0 else ("bear" if pts <= -3.0 else "flat")
        factors.append({
            "label": "20-bar range & 5-bar push",
            "state": st,
            "detail": f"{range_pos_pct:.0f}% of 20-bar range ({low_20:.2f}–{high_20:.2f}), "
                      f"5-bar {chg_5_pct:+.2f}%",
        })

    if max_pts > 0:
        score = int(round(max(-100.0, min(100.0, 100.0 * raw_pts / max_pts))))
    else:
        score = 15 if chg_1_pct > 0 else (-15 if chg_1_pct < 0 else 0)

    direction, badge = _classify_score(score)
    note = _manual_note(score, price, ema20, atr14, rsi14, range_pos_pct, n)

    return {
        "symbol": symbol,
        "name": meta.get("name") or symbol,
        "exchange": meta.get("exchange") or "",
        "currency": meta.get("currency") or "",
        "tf": tf,
        "source": source,
        "bars": n,
        "last_bar_time": bars[-1]["time"],
        "price": _r(price, 2),
        "chg_1_pct": _r(chg_1_pct, 2),
        "chg_5_pct": _r(chg_5_pct, 2),
        "chg_20_pct": _r(chg_20_pct, 2),
        "ema20": _r(ema20, 2),
        "ema50": _r(ema50, 2),
        "ema200": _r(ema200, 2),
        "ema20_slope_pct": _r(ema20_slope_pct, 2),
        "vs_ema20_pct": _r(vs_ema20_pct, 2),
        "vs_ema50_pct": _r(vs_ema50_pct, 2),
        "vs_ema200_pct": _r(vs_ema200_pct, 2),
        "rsi14": _r(rsi14, 1),
        "rsi_label": _rsi_label(rsi14),
        "atr14": _r(atr14, 2),
        "atr_pct": _r(atr_pct, 2),
        "ref_stop_1_5atr": _r(atr14 * 1.5, 2) if atr14 is not None else None,
        "high_20": _r(high_20, 2),
        "low_20": _r(low_20, 2),
        "range_pos_pct": _r(range_pos_pct, 0),
        "rvol": _r(rvol, 2),
        "score": score,
        "direction": direction,
        "badge": badge,
        "note": note,
        "factors": factors,
        "sparkline": price_sparkline(closes, ema20_all if n >= 20 else None),
    }


def summarize_breadth(rows: list[dict], requested_count: int, failed: list[dict]) -> dict:
    """Aggregate watchlist breadth and overall market regime."""
    if not rows:
        return {
            "requested": requested_count,
            "loaded": 0,
            "failed": len(failed),
            "bullish": 0,
            "neutral": 0,
            "bearish": 0,
            "avg_score": None,
            "regime": "Unavailable",
            "regime_badge": "flat",
            "strongest": None,
            "weakest": None,
        }

    bullish = sum(1 for r in rows if r["score"] >= 20)
    bearish = sum(1 for r in rows if r["score"] <= -20)
    neutral = len(rows) - bullish - bearish
    avg_score = round(sum(r["score"] for r in rows) / len(rows))
    bull_pct = 100.0 * bullish / len(rows)
    bear_pct = 100.0 * bearish / len(rows)

    if bull_pct >= 65 and avg_score >= 25:
        regime, regime_badge = "Broad Risk-On (Bullish)", "up-strong"
    elif avg_score >= 15:
        regime, regime_badge = "Bullish Lean", "up"
    elif bear_pct >= 65 and avg_score <= -25:
        regime, regime_badge = "Broad Risk-Off (Bearish)", "down-strong"
    elif avg_score <= -15:
        regime, regime_badge = "Bearish Lean", "down"
    else:
        regime, regime_badge = "Mixed / Rotational", "flat"

    strongest = max(rows, key=lambda r: (r["score"], r["chg_1_pct"] or 0.0))
    weakest = min(rows, key=lambda r: (r["score"], r["chg_1_pct"] or 0.0))

    return {
        "requested": requested_count,
        "loaded": len(rows),
        "failed": len(failed),
        "bullish": bullish,
        "neutral": neutral,
        "bearish": bearish,
        "avg_score": avg_score,
        "regime": regime,
        "regime_badge": regime_badge,
        "strongest": strongest,
        "weakest": weakest,
    }


def _mtf_alignment(mtf_rows: list[dict]) -> str:
    if not mtf_rows:
        return "Multi-timeframe data unavailable"
    by_tf = {r["tf"]: r for r in mtf_rows}
    dirs = [r["score"] for r in mtf_rows]
    if len(mtf_rows) == 3 and all(s >= 20 for s in dirs):
        return "All 3 timeframes aligned UP (15m + 1h + 1D)"
    if len(mtf_rows) == 3 and all(s <= -20 for s in dirs):
        return "All 3 timeframes aligned DOWN (15m + 1h + 1D)"
    d1 = by_tf.get("1d")
    h1 = by_tf.get("1h")
    m15 = by_tf.get("15m")
    if d1 and d1["score"] >= 20 and ((h1 and h1["score"] < 20) or (m15 and m15["score"] < 20)):
        return "Intraday dip/consolidation inside Daily uptrend"
    if d1 and d1["score"] <= -20 and ((h1 and h1["score"] > -20) or (m15 and m15["score"] > -20)):
        return "Intraday bounce inside Daily downtrend"
    return "Timeframes mixed / no full alignment"


# --------------------------------------------------------------------------- #
# main view builder
# --------------------------------------------------------------------------- #
def build(*, group: str | None = None, tf: str | None = None,
          symbols: str | list[str] | None = None,
          focus: str | None = None,
          refresh: bool = False,
          data_dir: Path | str | None = DEFAULT_DATA_DIR,
          live_fetch: bool = True,
          cache: BarCache | None = _CACHE,
          timeout: float = DEFAULT_TIMEOUT_SECONDS,
          fetcher=None,
          now: datetime | None = None) -> dict:
    """Assemble the read-only Stocks Direction context for `/stocks` and `/api/stocks`."""
    tf_key = normalize_tf(tf)
    raw_input = symbols if (isinstance(symbols, str) and symbols.strip()) or (
        isinstance(symbols, (list, tuple)) and len(symbols) > 0
    ) else None
    sym_list, group_key, rejected = parse_symbols(raw_input, group=group)

    focus_sym = str(focus or "").strip().upper()
    if focus_sym and not SYMBOL_RE.match(focus_sym):
        focus_sym = ""

    # Fetch watchlist symbols in parallel with bounded concurrency.
    fetched: dict[str, dict] = {}
    if sym_list:
        workers = min(MAX_WORKERS, len(sym_list))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {
                sym: pool.submit(
                    fetch_symbol_bars, sym, tf_key,
                    data_dir=data_dir, live_fetch=live_fetch, cache=cache,
                    refresh=refresh, timeout=timeout, fetcher=fetcher,
                )
                for sym in sym_list
            }
            for sym in sym_list:
                fetched[sym] = futs[sym].result()

    rows = []
    failed = []
    for sym in sym_list:
        res = fetched.get(sym) or {"ok": False, "symbol": sym, "error": "not fetched"}
        if res.get("ok") and len(res.get("bars") or []) >= 2:
            rows.append(
                analyze_symbol(
                    sym, res["bars"], tf=tf_key,
                    meta=res.get("meta"), source=res.get("source", "live"),
                )
            )
        else:
            err = res.get("error") or ("insufficient bars" if res.get("ok") else "unavailable")
            failed.append({"symbol": sym, "error": err})

    # Choose focused symbol (prefer valid requested focus, else first loaded row).
    row_by_sym = {r["symbol"]: r for r in rows}
    focused = row_by_sym.get(focus_sym) if focus_sym in row_by_sym else (rows[0] if rows else None)

    # Multi-timeframe confluence for the focused ticker (reuse already-fetched tf_key).
    mtf_rows = []
    if focused is not None:
        fsym = focused["symbol"]
        other_tfs = [t for t in MTF_ORDER if t != tf_key]
        extra = {}
        with ThreadPoolExecutor(max_workers=len(other_tfs)) as pool:
            futs = {
                t: pool.submit(
                    fetch_symbol_bars, fsym, t,
                    data_dir=data_dir, live_fetch=live_fetch, cache=cache,
                    refresh=refresh, timeout=timeout, fetcher=fetcher,
                )
                for t in other_tfs
            }
            for t in other_tfs:
                extra[t] = futs[t].result()

        for t in MTF_ORDER:
            if t == tf_key:
                mtf_rows.append(focused)
            else:
                res = extra.get(t)
                if res and res.get("ok") and len(res.get("bars") or []) >= 2:
                    mtf_rows.append(
                        analyze_symbol(
                            fsym, res["bars"], tf=t,
                            meta=res.get("meta"), source=res.get("source", "live"),
                        )
                    )

    breadth = summarize_breadth(rows, len(sym_list), failed)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S UTC")

    return {
        "available": bool(rows),
        "group": group_key,
        "groups": [{"key": k, "label": v["label"]} for k, v in PRESET_GROUPS.items()],
        "tf": tf_key,
        "timeframes": [{"key": k, "label": v["label"]} for k, v in TIMEFRAMES.items()],
        "symbols_input": ", ".join(sym_list) if group_key == "custom" else "",
        "symbols": sym_list,
        "rejected_symbols": rejected,
        "rows": rows,
        "failed": failed,
        "breadth": breadth,
        "focus": focused,
        "mtf": mtf_rows,
        "mtf_summary": _mtf_alignment(mtf_rows) if focused else None,
        "generated_at": stamp,
    }
