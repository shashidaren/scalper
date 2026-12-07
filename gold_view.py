"""Read-only Gold candle analytics for the dashboard's `/gold` tab.

This module is separate from the execution engine: it never imports `config` or
`mt5_bridge`, touches engine logs, reads research CSVs, or places trades. It is
stdlib-only (plus the shared pure-Python indicators in `btc_view`) and fails
closed when its selected feed is unavailable.

The `/gold` route injects the dashboard's read-only MT5 adapter and configured
broker symbol. That route does not fall back to a public feed or another
instrument. The default `build()` transport remains available for isolated
viewer diagnostics and legacy/offline tests:

1. Optional local viewer fixtures under `data_dir` (default `data/gold_view/`:
   `XAUUSD_<tf>.csv`, `gold_<tf>.csv` or `<tf>.csv`) — offline/replay inputs,
   never a research dataset.
2. Yahoo Finance v8 chart JSON for **`GC=F`** (COMEX front-month gold) on
   `query1.finance.yahoo.com`, retried on `query2.finance.yahoo.com` when the
   first host 404s/429s/times out. `XAUUSD=X` is retired and never requested.
3. An optional public spot-price proxy (`api.gold-api.com`) for the default
   Yahoo view only. It is separate from every candle and never rewrites OHLC;
   it is not XM's executable Gold CFD bid/ask. The MT5 `/gold` route disables
   this quote entirely.

Minute timeframes (1m → 4m)
---------------------------
The selected candle provider supplies **1m** bars (native MT5 `TIMEFRAME_M1`
in dashboard mode; the default Yahoo diagnostic serves native `GC=F` 1m bars)
and not 2m/3m/4m. The 1m feed is the only sub-5m source, and **2m / 3m / 4m
are aggregated from it** in UTC-aligned buckets (`resample_minute_bars`). Two
rules keep that honest:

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
Source labels follow the selected provider. `GC=F` is a COMEX futures contract
(exchange hours, contract roll), not the XM Gold CFD. MT5 dashboard mode uses
the configured broker symbol's candles, but those OHLC bars still are not a
live bid/ask or guaranteed fill price. Both modes are read-only; no displayed
pattern is a trade signal or strategy-gate evidence.
"""
from __future__ import annotations

import csv
import json
import math
import os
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

# Public, keyless spot quote shown separately from the Yahoo candle series.
# It is a reference price from a third party — never XM's bid/ask, never an order.
SPOT_PROXY_URL = "https://api.gold-api.com/price/XAU"
SPOT_PROXY_PROVIDER = "api.gold-api.com"
SPOT_PROXY_LABEL = "Public spot price proxy (api.gold-api.com)"
PROXY_LABEL = "Public gold price proxy"
SPOT_REFERENCE_TFS = ("5m", "15m")    # preferred timeframes for quote provenance
SPOT_QUOTE_TTL_SECONDS = 30.0

PROXY_NOTE = (
    "Public COMEX gold futures (GC=F) candles; a separate public spot quote "
    "may be shown for reference but does not alter candle OHLC or analytics. "
    "A read-only reference, never the XM Gold CFD bid/ask, an execution feed, "
    "a trade signal, or strategy-gate evidence."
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
    "Gold price reference only: Yahoo Finance GC=F futures proxy; a public spot "
    "quote is separate and never rewrites its candles. Neither is the XM Gold "
    "CFD bid/ask or execution feed."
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


# `GOLD_CLOCK_SOURCE` — unset means the pre-existing RPyC/MT5 path, exactly as
# today. `xm` asks for the broker's own GOLD candles, converted to UTC from the
# recorded clock evidence (the same server-wide evidence the BTCUSD feed uses).
# No fallback between the two; the XM mode fails closed with its own reason.
CLOCK_SOURCE_ENV = "GOLD_CLOCK_SOURCE"
CLOCK_SOURCE_XM = "xm"
XM_SOURCE_MODE = "xm_mt5"


def clock_source() -> str:
    """`'mt5'` (default) or `'xm'` from the environment; anything else is mt5."""
    raw = str(os.environ.get(CLOCK_SOURCE_ENV, "") or "").strip().lower()
    return CLOCK_SOURCE_XM if raw == CLOCK_SOURCE_XM else "mt5"


def _xm_company() -> str:
    """The broker's name, if the operator set `XM_CLOCK_COMPANY`; never an account id."""
    return str(os.environ.get("XM_CLOCK_COMPANY", "") or "").strip()


def _is_mt5_family(source_mode: str) -> bool:
    return source_mode in ("mt5", XM_SOURCE_MODE)


def _instance_display_symbol(fetcher, symbol: str) -> str | None:
    """The page's instrument label when the *instance* knows better than `symbol`.

    `config.SYMBOL` is what the feed reads; on the BTC board it is `BTCUSD`,
    so labelling from the symbol alone printed "Gold (MT5 broker BTCUSD)" on
    that instance's Gold tab. A fetcher may expose `display_symbol` (the
    dashboard does) and that label wins for this page only.
    """
    label = getattr(fetcher, "display_symbol", None)
    if isinstance(label, str) and label.strip():
        return label.strip()
    return None


def _source_profile(source_mode: str, symbol: str, display_symbol: str | None = None) -> dict:
    """Public-facing labels for the active chart source, never inferred by price."""
    if source_mode == XM_SOURCE_MODE:
        xm = _xm_company() or "XM"
        source_descriptions = {
            "1m": f"XM broker {symbol} 1m candles (native)",
            "2m": f"XM broker {symbol} 1m candles aggregated to 2m UTC buckets",
            "3m": f"XM broker {symbol} 1m candles aggregated to 3m UTC buckets",
            "4m": f"XM broker {symbol} 1m candles aggregated to 4m UTC buckets",
            "5m": f"XM broker {symbol} 5m candles (native)",
            "15m": f"XM broker {symbol} 15m candles (native)",
            "1h": f"XM broker {symbol} 1h candles (native)",
            "4h": f"XM broker {symbol} 1h candles resampled to 4h UTC buckets",
            "1d": f"XM broker {symbol} 1d candles (native)",
        }
        return {
            "mode": XM_SOURCE_MODE,
            "source_label": f"XM MT5 {symbol} CFD (UTC)",
            "data_description": f"XM broker {symbol} CFD candles with UTC timestamps",
            "display_symbol": display_symbol or f"Gold ({xm} CFD)",
            "retired_symbols": [],
            "proxy_label": f"XM MT5 {symbol} CFD candles",
            "warnings_note": (
                f"Read-only observations of the XM broker {symbol} CFD candle tape. "
                "Fixed thresholds describe bars that have already printed; they "
                "are not predictions, trade signals, filters or strategy-gate "
                "evidence."
            ),
            "timeframe_note": (
                f"1m / 5m / 15m / 1h / 1D use native XM broker {symbol} CFD candles; "
                "2m / 3m / 4m are aggregated from native 1m candles in UTC buckets, "
                "and 4h is resampled from 1h UTC bars. Broker sessions and history "
                "coverage may differ by symbol; stamps are UTC converted from "
                "recorded broker-clock evidence."
            ),
            "proxy_note": (
                f"Charts and analytics use the {xm} {symbol} CFD OHLC candles converted "
                "to UTC from recorded broker-clock evidence — an OTC contract, not spot "
                "gold or COMEX GC=F. This read-only history feed does not provide a "
                "guaranteed executable bid/ask and this page sends no orders or "
                "changes trading settings."
            ),
            "instrument_note": (
                f"The chart source is the {xm} broker symbol {symbol}; the bars reflect "
                "the CFD's server data with UTC timestamps derived from recorded, "
                "bounded clock evidence. This viewer reads OHLC history only."
            ),
            "execution_note": (
                f"{xm} {symbol} candle closes are historical CFD OHLC values, not a "
                "current bid/ask or guaranteed fill price. The chart does not invoke "
                "the trading engine, submit orders, or change TRADING_MODE or other "
                "execution settings. Tick volume is broker tick count, not exchange "
                "volume. H4/D1 keep the broker's day boundary, not a UTC-aligned "
                "aggregation. Verify live bid/ask, spread, contract size, stop rules "
                "and risk independently."
            ),
            "connection_note": "Read-only XM MT5 terminal feed; no engine state is read or written.",
            "feed_error_headline": f"XM {symbol} candle feed unavailable right now.",
            "feed_unavailable_note": "No price or direction is being invented and no candle is fabricated — this page fails closed.",
            "minute_intro": f"Sub-5m candles come from the {xm} {symbol} 1-minute feed.",
            "notice_source": XM_SOURCE_MODE,
            "minute_note": (
                f"Sub-5m candles use {xm} broker {symbol} CFD 1m bars (1m native; "
                "2m/3m/4m aggregated into UTC buckets). Bars arrive with UTC stamps "
                "converted from recorded broker-clock evidence; the newest forming "
                "bar may be incomplete."
            ),
            "minute_source_label": source_descriptions["1m"],
            "manual_scenario_note": "Reference scenarios only — not a signal, recommendation or executable order. These levels use unmodified XM 5m CFD candles, not COMEX GC=F futures prices; do not copy them into MT5. The latest candle may still be forming. No edge or readiness is implied.",
            "alerts_note": "Alerts follow the same 5m guide rules: pattern changes, downside radar and pinned entry zone, TP1 and SL, using the sampled XM 5m CFD close — not the public spot. A pattern is not an executable trade signal. Polling every 60s may miss moves between samples; the last candle may be incomplete. Keep this tab open, allow sound, and verify all prices and risk with your broker. While Alerts are ON the full-screen auto-refresh is paused (so a reload cannot drop the audio context) and the 60s poll updates the guide plus the header price and timestamp; turn Alerts OFF for full-screen refresh every 60s.",
            "playbook_note": "The shared guide’s EMA, RSI, structure and multi-timeframe rules are applied to the XM GOLD CFD without evidence that they work for it. BUY READY describes a price pattern only, not a recommendation. Gold spread, contract size, news and market hours are not checked; verify broker conditions independently. Latest candles may be incomplete.",
            "calculator_note": "Enter your own broker's mid-price levels and contract details below. This calculator never imports the reference levels. It assumes USD account currency, USD per troy ounce and symmetric, constant spread; ask your broker to confirm its contract and quote units. Estimates exclude gaps, swap and currency conversion. Stops and targets are not guaranteed.",
            "manual_levels_note": "Entry is the latest CFD close; SL is 1.5 × 5m ATR away, and targets are 1.5 and 2.5 times that distance. Both directions are hypothetical, not a choice of direction. Costs and slippage are excluded.",
            "before_manual_note": "Before any manual trade, independently check current broker bid/ask, spread, contract size, market hours, news and risk; calculate position size and stops for the actual instrument. These CFD levels cannot be translated directly to a futures or spot contract. Practice on demo first.",
            "symbol": symbol,
            "source_descriptions": source_descriptions,
        }
    if source_mode != "mt5":
        return {
            "mode": "yahoo",
            "source_label": "Yahoo Finance GC=F futures proxy",
            "data_description": "COMEX gold futures",
            "display_symbol": DISPLAY_SYMBOL,
            "retired_symbols": list(RETIRED_SYMBOLS),
            "proxy_label": PROXY_LABEL,
            "proxy_note": PROXY_NOTE,
            "instrument_note": INSTRUMENT_NOTE,
            "execution_note": EXECUTION_NOTE,
            "warnings_note": WARNINGS_NOTE,
            "timeframe_note": TIMEFRAME_NOTE,
            "minute_note": MINUTE_NOTE,
            "minute_source_label": SOURCE_DESCRIPTIONS["1m"],
            "connection_note": "No MT5 connection; no engine state is read or written.",
            "feed_error_headline": "Gold price feed unavailable from this host right now.",
            "feed_unavailable_note": "No price or direction is being invented and no candle is fabricated — this page fails closed.",
            "minute_intro": "Sub-5m candles come from the GC=F 1-minute futures feed.",
            "notice_source": "futures",
            "manual_scenario_note": "Reference scenarios only — not a signal, recommendation or executable order. These levels use unmodified 5m COMEX futures candles, not XM Gold CFD prices; do not copy them into MT5. The latest candle may still be forming. No edge or readiness is implied.",
            "alerts_note": "Alerts follow the same 5m guide rules: pattern changes, downside radar and pinned entry zone, TP1 and SL, using the sampled GC=F 5m futures close — not the XM bid/ask. A pattern is not an executable trade signal. Polling every 60s may miss moves between samples; the last candle may be incomplete. Keep this tab open, allow sound, and verify all prices and risk with your broker. While Alerts are ON the full-screen auto-refresh is paused (so a reload cannot drop the audio context) and the 60s poll updates the guide plus the header price and timestamp; turn Alerts OFF for full-screen refresh every 60s.",
            "playbook_note": "The shared guide’s EMA, RSI, structure and multi-timeframe rules are applied to gold futures without evidence that they work for gold. BUY READY describes a price pattern only, not a recommendation. Gold spread, contract size, news and market hours are not checked; verify broker conditions independently. Latest candles may be incomplete.",
            "calculator_note": "Enter your own broker's mid-price levels and contract details below. This calculator never imports the futures reference levels. It assumes USD account currency, USD per troy ounce and symmetric, constant spread; ask your broker to confirm its contract and quote units. Estimates exclude gaps, swap and currency conversion. Stops and targets are not guaranteed.",
            "manual_levels_note": "Entry is the latest futures close; SL is 1.5 × 5m ATR away, and targets are 1.5 and 2.5 times that distance. Both directions are hypothetical, not a choice of direction. Costs and slippage are excluded.",
            "before_manual_note": "Before any manual trade, independently check current broker bid/ask, spread, contract size, market hours, news and risk; calculate position size and stops for the actual instrument. These proxy levels cannot be translated directly to a CFD. Practice on demo first.",
            "symbol": SYMBOL,
            "source_descriptions": SOURCE_DESCRIPTIONS,
        }

    source_descriptions = {
        "1m": f"MT5 broker {symbol} 1m candles (native)",
        "2m": f"MT5 broker {symbol} 1m candles aggregated to 2m UTC buckets",
        "3m": f"MT5 broker {symbol} 1m candles aggregated to 3m UTC buckets",
        "4m": f"MT5 broker {symbol} 1m candles aggregated to 4m UTC buckets",
        "5m": f"MT5 broker {symbol} 5m candles (native)",
        "15m": f"MT5 broker {symbol} 15m candles (native)",
        "1h": f"MT5 broker {symbol} 1h candles (native)",
        "4h": f"MT5 broker {symbol} 1h candles resampled to 4h UTC buckets",
        "1d": f"MT5 broker {symbol} 1d candles (native)",
    }
    return {
        "mode": "mt5",
        "source_label": f"MT5 broker OHLC ({symbol})",
        "data_description": f"MT5 broker OHLC candles for {symbol}",
        "display_symbol": display_symbol or f"Gold (MT5 broker {symbol})",
        "retired_symbols": [],
        "proxy_label": f"MT5 broker candle feed ({symbol})",
        "proxy_note": (
            f"Charts and analytics use the configured MT5 broker symbol {symbol} "
            "OHLC candles directly. This read-only history feed does not provide "
            "a guaranteed executable bid/ask and this page sends no orders or "
            "changes trading settings."
        ),
        "instrument_note": (
            f"The chart source is the configured MT5 broker symbol {symbol}; "
            "the bars reflect that broker's symbol and server data. This viewer "
            "reads OHLC history only."
        ),
        "execution_note": (
            f"MT5 {symbol} candle closes are historical OHLC values, not a current "
            "bid/ask or guaranteed fill price. The chart does not invoke the "
            "trading engine, submit orders, or change TRADING_MODE or other "
            "execution settings. Verify live bid/ask, spread, contract size, "
            "stop rules and risk independently."
        ),
        "warnings_note": (
            f"Read-only observations of the MT5 broker {symbol} candle tape. "
            "Fixed thresholds describe bars that have already printed; they "
            "are not predictions, trade signals, filters or strategy-gate evidence."
        ),
        "timeframe_note": (
            "1m / 5m / 15m / 1h / 1D use native MT5 broker candles; 2m / 3m / "
            "4m are aggregated from native 1m candles in UTC buckets, and 4h "
            "is resampled from 1h UTC bars. Broker sessions and history coverage "
            "may differ by symbol."
        ),
        "minute_note": (
            f"Sub-5m candles use MT5 broker {symbol} 1m bars (1m native; "
            "2m/3m/4m aggregated in UTC buckets). The newest unclosed bucket is "
            "flagged incomplete. These are OHLC history bars, not bid/ask ticks "
            "or an order feed."
        ),
        "minute_source_label": source_descriptions["1m"],
        "connection_note": (
            "The dashboard opens a bounded read-only RPyC session to the existing "
            "MT5 bridge for symbol metadata and candle history only. It does not "
            "initialize/shut down the terminal, read positions or account state, "
            "or call any order method."
        ),
        "feed_error_headline": f"MT5 candle history for configured symbol {symbol} is unavailable.",
        "feed_unavailable_note": (
            "No Yahoo/public quote or alternate symbol is substituted; no price "
            "or direction is invented and this page fails closed."
        ),
        "minute_intro": f"Sub-5m candles come from the configured MT5 {symbol} 1-minute feed.",
        "notice_source": f"MT5 broker {symbol}",
        "manual_scenario_note": (
            f"Reference scenarios only — not a signal, recommendation or executable "
            f"order. These levels use unmodified MT5 {symbol} 5m candles; they are "
            "not live bid/ask prices and must not be copied into an order. The "
            "latest candle may still be forming. No edge or readiness is implied."
        ),
        "alerts_note": (
            f"Alerts use the sampled MT5 {symbol} 5m candle close for the guide "
            "and pinned reference levels, not a live bid/ask or broker order signal. "
            "Polling every 60s may miss moves; the last candle may be incomplete. "
            "The 60s poll updates the guide and header while full-page refresh is "
            "paused; turn Alerts OFF for full-screen refresh."
        ),
        "playbook_note": (
            f"The shared guide's EMA, RSI, structure and multi-timeframe rules are "
            f"applied to MT5 {symbol} candles without evidence that they work for "
            "gold. BUY READY describes a price pattern only, not a recommendation. "
            "Spread, contract size, news and market hours are not checked; verify "
            "broker conditions independently. Latest candles may be incomplete."
        ),
        "calculator_note": (
            "Enter broker prices and contract details independently. The manual "
            "calculator does not import chart candles or reference levels; confirm "
            "quote units and contract economics with your broker. Estimates "
            "exclude gaps, swap and currency conversion; stops and targets are "
            "not guaranteed."
        ),
        "manual_levels_note": (
            f"Entry is the latest MT5 {symbol} 5m candle close; SL is 1.5 × 5m "
            "ATR away, and targets are 1.5 and 2.5 times that distance. Both "
            "directions are hypothetical; costs and slippage are excluded."
        ),
        "before_manual_note": (
            "Before any manual trade, independently check current broker bid/ask, "
            "spread, contract size, market hours, news and risk. Candle-based "
            "reference levels are not a quote or a trade recommendation."
        ),
        "symbol": symbol,
        "source_descriptions": source_descriptions,
    }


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
    """Explicitly create a spot-labelled synthetic last-bar copy.

    This opt-in compatibility helper is not used by :func:`build`: dashboard
    charts and analytics must retain the provider's original candle series.
    For callers that deliberately request an overlay, the bar's O/H/L stay the
    futures print except that the envelope is widened to contain the quote; the
    close becomes the quoted price and the bar is flagged as a proxy.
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


def _stale_market_note(now: datetime | None = None, *,
                       source_mode: str = "yahoo",
                       symbol: str = SYMBOL) -> str:
    """Explain stale sub-5m data without guessing broker/session state."""
    current = _utc_now(now)
    if source_mode == XM_SOURCE_MODE:
        return (
            f"No fresh 1m candles for {symbol}. The broker session may be closed "
            "(weekends and daily breaks), history may be delayed, or the XM "
            "terminal feed may be disconnected. Treat the shown bars as "
            "historical until a new candle arrives; verify the terminal."
        )
    if source_mode == "mt5":
        return (
            f"No fresh 1m candles for MT5 symbol {symbol}. The broker session may "
            "be closed, history may be delayed, or the MT5 bridge may be "
            "unavailable. Treat the shown bars as historical until a new candle "
            "arrives; verify the terminal and broker feed."
        )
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
                               now: datetime | None = None,
                               source_label: str = "futures",
                               note: str = WARNINGS_NOTE) -> dict:
    """Descriptive candle-tape observations, fail closed; never a signal."""
    base = {
        "available": False,
        "notices": [],
        "labels": list(VOL_NOTICE_LABELS),
        "note": note,
        "thresholds": {
            "fast_bar_atr_mult": NOTICE_FAST_BAR_MULT,
            "vol_expansion_ratio": NOTICE_VOL_EXPANSION_RATIO,
            "range_expansion_of_24h": NOTICE_RANGE_EXPANSION,
            "min_gap_pct": NOTICE_MIN_GAP_PCT,
        },
        "reason": f"No 5m {source_label} feed to observe.",
        "observed_at": _utc_now(now).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }
    bars_5m = bars_5m or []
    if not bars_5m:
        return base
    if len(bars_5m) < 20:
        return {**base, "reason": f"Fewer than 20 5m {source_label} bars; no observation is made."}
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
                "detail": (f"The newest 5m {source_label} bar has already printed a "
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
                "detail": (f"The last hour of 15m {source_label} prints spans "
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
    is fetched once per `build()` and remains separate from every candle.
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
            if result and result.get("ok") is False:
                raise ValueError(result.get("error") or "no bars returned")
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
    """Illustrative candle-based levels, never orders or trading signals.

    Use the selected feed's unmodified candle closes, never a separate spot
    quote. Yahoo diagnostic mode uses GC=F; the active dashboard injects the
    configured MT5 broker symbol. A recent bar is required and stale feeds fail
    closed.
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


def compute_gold_playbook(fetched: dict, guide: dict, now: datetime | None = None,
                          *, instrument_label: str = "Gold futures") -> dict:
    """Apply display-only pattern rules to Gold candles, never broker signals.

    BTC's absolute spread thresholds and position-sizing assumptions are not
    valid for gold. Withhold the spread check instead of inventing a value.
    All three timeframes must be fresh; the 5m bar may still be forming.
    """
    unavailable = {
        "available": False,
        "reason": (f"Fresh 5m, 15m and 1h {instrument_label} candles are required "
                   "for the pattern guide."),
    }
    if not guide.get("available"):
        return {**unavailable, "reason": guide.get("reason", unavailable["reason"])}
    current = _utc_now(now)
    rows = {}
    source_symbol = str((fetched.get("5m") or {}).get("symbol") or SYMBOL)
    for tf, max_age in (("5m", 900), ("15m", 2700), ("1h", 10800)):
        result = fetched.get(tf) or {}
        bars = result.get("bars") or []
        timestamp = _indicators._parse_bar_dt(bars[-1].get("time")) if bars else None
        if (not result.get("ok") or len(bars) < 20 or timestamp is None
                or not -60 <= (current - timestamp).total_seconds() <= max_age):
            return {**unavailable, "reason": f"{tf} {instrument_label} feed is missing, stale or has fewer than 20 candles."}
        rows[tf] = _indicators.analyze_timeframe(
            bars, tf=tf, source=result.get("source", "Gold futures"),
            symbol=source_symbol, name="Gold")
    bars = fetched["5m"]["bars"]
    radar = _indicators.compute_downside_radar(bars, rows)
    radar["note"] = (f"Unvalidated display-only downside pressure heuristic on "
                     f"{instrument_label}, not a prediction or trading signal.")
    radar["latency_note"] = "The page polls the Gold guide every 60 seconds; moves between samples can be missed."
    radar.pop("history", None)  # BTC's coincidence calculation is not gold validation.
    playbook = _indicators.compute_manual_5m_guide(bars, rows, radar=radar, reference_spread=None)
    if not playbook.get("available"):
        return playbook
    # Never publish invalid or non-positive reference levels.
    for key in ("pullback", "breakout", "sell_reference"):
        plan = playbook[key]
        levels = [plan.get(field) for field in ("entry", "sl", "tp1", "tp2", "zone_low", "zone_high")]
        if not all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in levels):
            return {**unavailable, "reason": f"{instrument_label} cannot produce valid positive reference levels."}
        if not (plan["sl"] < plan["entry"] < plan["tp1"] < plan["tp2"] if plan["side"] == "BUY"
                else plan["tp2"] < plan["tp1"] < plan["entry"] < plan["sl"]):
            return {**unavailable, "reason": f"{instrument_label} reference levels failed the geometry check."}
        # BTC sizing assumes BTC contract units and a BTC spread; never expose it for gold.
        plan.pop("sizing", None)
    if playbook["status"] == "BUY READY":
        playbook["action_note"] = (f"The BTC-style price pattern is present on the "
                                    f"{instrument_label} reference tape; spread, "
                                    "news, market hours and broker execution have "
                                    "not been checked.")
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
            if result and result.get("ok") is False:
                raise ValueError(result.get("error") or "no bars returned")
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
          spot_fetcher=None, include_spot_proxy: bool = True,
          include_bars: bool = False) -> dict:
    """Build read-only Gold price and multi-timeframe analytics.

    An injected fetcher may expose ``source_mode`` and ``symbol`` attributes to
    select accurate per-source labels. The MT5 dashboard mode disables the
    unrelated public spot quote and never falls back to Yahoo or another symbol.

    ``include_bars`` (default off) additionally returns the rendered candle
    series as ``bars_by_tf`` so a sibling read-only view — the Gold Consensus
    tab — can evaluate closed candles from the *same* fetch/cache instead of
    opening a second feed path. It never changes what is fetched or rendered.
    """
    tf_key = normalize_tf(tf)
    source_mode = str(getattr(fetcher, "source_mode", "yahoo") or "yahoo").lower()
    source_symbol = str(getattr(fetcher, "symbol", SYMBOL) or SYMBOL)
    profile = _source_profile(source_mode, source_symbol,
                              _instance_display_symbol(fetcher, source_symbol))
    source_descriptions = profile["source_descriptions"]
    market_fallback = (f"{'XM CFD' if source_mode == XM_SOURCE_MODE else 'MT5 broker'} "
                       f"candle feed ({source_symbol})"
                       if _is_mt5_family(source_mode) else "COMEX futures")
    instrument_label = (f"{'XM CFD' if source_mode == XM_SOURCE_MODE else 'MT5 broker'} "
                        f"{source_symbol}"
                        if _is_mt5_family(source_mode) else "Gold futures")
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
        "source_label": profile["minute_source_label"],
        "timeframes": list(MINUTE_TFS),
        "derived": list(DERIVED_MINUTE_TFS),
        "feed_ok": bool(feed_check.get("ok")),
        "feed_check": feed_check,
        "feed_error": None if feed_check.get("ok") else (
            minute.get("error") or feed_check.get("reason")),
        "note": profile["minute_note"],
        "cross_check_note": CROSS_CHECK_NOTE,
        "bars_by_tf": {}, "incomplete": {}, "stale": None,
        "market": (minute.get("market") or market_fallback) if minute.get("ok") else None,
        "source": minute.get("source") if minute.get("ok") else None,
        "stale_note": None,
    }
    if minute.get("ok") and feed_check.get("ok"):
        raw_1m = minute.get("bars") or []
        series = {MINUTE_SOURCE_TF: raw_1m}
        for derived in DERIVED_MINUTE_TFS:
            series[derived] = resample_minute_bars(
                raw_1m, TIMEFRAMES[derived]["bucket_minutes"])
        market = minute.get("market") or market_fallback
        for key in MINUTE_TFS:
            annotated = annotate_minute_bars(series.get(key) or [], key,
                                             now=now, market=market)
            fetched[key] = {
                "ok": True, "symbol": source_symbol, "bars": annotated["bars"],
                "source": source_descriptions[key],
                "market": market, "meta": minute.get("meta"),
                # the derived windows inherit the 1m read's stamp basis
                "time_basis": minute.get("time_basis"),
                "server_offset_seconds": minute.get("server_offset_seconds"),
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
            minute_block["stale_note"] = _stale_market_note(
                now, source_mode=source_mode, symbol=source_symbol)
    else:
        for key in MINUTE_TFS:
            fetched[key] = {"ok": False, "tf": key,
                            "error": minute_block["feed_error"] or "1m feed unavailable"}

    # Scenarios and notices use the native source candles, never a separate
    # public quote. On MT5, all displayed candles remain from configured symbol.
    raw_5m = list((fetched.get("5m") or {}).get("bars") or [])
    raw_15m = list((fetched.get("15m") or {}).get("bars") or [])
    manual_5m = compute_manual_5m_guide(fetched.get("5m") or {}, now=now)
    manual_5m["playbook"] = compute_gold_playbook(
        fetched, manual_5m, now=now, instrument_label=instrument_label)

    # The optional public spot reference is only relevant to the legacy Yahoo
    # display. The MT5 broker-candle view disables it: no external quote is
    # fetched and no unrelated price can enter the chart or API compatibility field.
    spot_error = None
    quote_key = (next((key for key in SPOT_REFERENCE_TFS
                       if fetched.get(key, {}).get("ok")
                       and "local gold_view CSV" not in str(fetched[key].get("source", ""))),
                      None)
                 if include_spot_proxy and not _is_mt5_family(source_mode) else None)
    if quote_key is not None:
        quote = spot_quote(cache=spot_cache, refresh=refresh, timeout=timeout,
                           fetcher=spot_fetcher)
        if quote.get("ok"):
            labelled = {k: v for k, v in quote.items() if k != "ok"}
            result = fetched[quote_key]
            fetched[quote_key] = {
                **result,
                "spot_proxy": labelled,
                "spot_note": (
                    f"A separate public spot quote from {SPOT_PROXY_PROVIDER}; "
                    "the Yahoo GC=F candle OHLC is unchanged. This is a public "
                    "proxy, not XM's bid/ask."
                ),
            }
        else:
            spot_error = quote.get("error")

    local_4h = _load_local(data_dir, "4h")
    if local_4h:
        fetched["4h"] = {"ok": True, **local_4h}
    elif fetched.get("1h", {}).get("ok"):
        source = fetched["1h"].get("source", profile["source_label"])
        resampled = _indicators.resample_1h_to_4h(fetched["1h"]["bars"])
        fetched["4h"] = ({"ok": True, "symbol": source_symbol, "bars": resampled,
                          "source": f"{source} (1h→4h resample)",
                          "market": fetched["1h"].get("market"),
                          "meta": fetched["1h"].get("meta"),
                          # the resample inherits the 1h read's stamp basis
                          "time_basis": fetched["1h"].get("time_basis"),
                          "server_offset_seconds": fetched["1h"].get("server_offset_seconds")}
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
                symbol=source_symbol, name="Gold")
            # `btc_view` normalizes unknown keys to its own 1h default, so the
            # sub-5m windows must state their own key and label explicitly.
            row["tf"] = key
            row["tf_label"] = TIMEFRAMES[key]["label"]
            is_local_fixture = "local gold_view CSV" in str(result.get("source", ""))
            row["source_description"] = (
                "Local gold_view CSV fixture" if is_local_fixture
                else source_descriptions.get(key, row["source"])
            )
            row["derived_from"] = TIMEFRAMES[key].get("derive_from")
            # Keep the actual candle close explicit. The legacy `price` field
            # may carry a separate public quote in Yahoo mode; charts and OHLC
            # must always display this unchanged source candle value.
            row["candle_close"] = row["price"]
            # What the bar stamps represent (MT5 mode states the server-time
            # correction; fixtures/Yahoo leave it None).
            row["time_basis"] = result.get("time_basis")
            if is_local_fixture:
                row["price_basis"] = "Local gold_view fixture candle close"
            elif _is_mt5_family(source_mode):
                row["broker_price"] = row["price"]
                row["price_basis"] = (f"XM {source_symbol} CFD candle close (broker tick chart)"
                                      if source_mode == XM_SOURCE_MODE
                                      else f"MT5 {source_symbol} candle close")
            else:
                row["futures_price"] = row["price"]
                row["price_basis"] = "COMEX GC=F candle close"
            proxy = result.get("spot_proxy") or {}
            proxy_price = _num(proxy.get("price"))
            if proxy_price is not None and proxy_price > 0:
                row["price"] = round(proxy_price, 2)  # compatibility/API field
                row["spot_proxy_price"] = round(proxy_price, 2)
                row["price_basis"] = (
                    "Public spot quote in compatibility price field; "
                    "chart and candle values remain GC=F"
                )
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
        source_label=profile["notice_source"],
        note=profile["warnings_note"],
    )
    spotlight = by_tf.get("5m") or by_tf.get("15m") or by_tf.get("1h") or focus
    # Surface the shared public quote once, with its preferred timeframe.
    # It is never injected into the candle series. `candles_from_yahoo` is False
    # when the quote is associated with a local fixture or a test mock.
    spot_proxy = None
    for key in SPOT_REFERENCE_TFS:
        candidate = fetched.get(key) or {}
        if candidate.get("ok") and candidate.get("spot_proxy"):
            spot_proxy = {**candidate["spot_proxy"], "tf": key,
                          "note": candidate.get("spot_note"),
                          "candles_from_yahoo": "Yahoo Finance" in str(candidate.get("source", ""))}
            break
    return {
        "available": bool(rows),
        "source_mode": profile["mode"],
        "source_label": profile["source_label"],
        "data_description": profile["data_description"],
        "symbol": profile["symbol"],
        "display_symbol": profile["display_symbol"],
        "retired_symbols": profile["retired_symbols"],
        "proxy_label": profile["proxy_label"],
        "proxy_note": profile["proxy_note"],
        "instrument_note": profile["instrument_note"],
        "execution_note": profile["execution_note"],
        "warnings_note": profile["warnings_note"],
        # `templates/gold_price.html` prints this in the volatility-notice
        # footnote ("Notices describe the <X> tape"). Every source profile sets
        # it, but it was never copied into the payload, so with the default
        # (non-strict) Jinja the sentence rendered blank — the very label the
        # "never claim a source you did not read" rule depends on.
        "notice_source": profile["notice_source"],
        "timeframe_note": profile["timeframe_note"],
        "minute_note": profile["minute_note"],
        "minute_intro": profile["minute_intro"],
        "connection_note": profile["connection_note"],
        "feed_error_headline": profile["feed_error_headline"],
        "feed_unavailable_note": profile["feed_unavailable_note"],
        "manual_scenario_note": profile["manual_scenario_note"],
        "alerts_note": profile["alerts_note"],
        "playbook_note": profile["playbook_note"],
        "calculator_note": profile["calculator_note"],
        "manual_levels_note": profile["manual_levels_note"],
        "before_manual_note": profile["before_manual_note"],
        "minute": minute_block,
        "volatility_notices": notices,
        "manual_5m": manual_5m,
        "spot_proxy": spot_proxy,
        "spot_proxy_error": spot_error,
        "tf": focus["tf"] if focus else tf_key, "requested_tf": tf_key,
        "timeframes": [{"key": key, "label": TIMEFRAMES[key]["label"],
                        "derived": TIMEFRAMES[key].get("derive_from") is not None,
                        "source": source_descriptions.get(key)}
                       for key in DISPLAY_TF_ORDER],
        "rows": rows, "failed": failed, "focus": focus,
        "spot": ({"price": spotlight["price"], "last_bar_time": spotlight["last_bar_time"],
                  "source": spotlight["source"], "tf_label": spotlight["tf_label"],
                  "price_basis": spotlight.get("price_basis"),
                  "proxy": bool(spot_proxy and spotlight["tf"] == spot_proxy.get("tf"))}
                 if spotlight else None),
        "window_1h": next((window for window in windows if window["label"] == "1H"), None),
        "window_24h": next((window for window in windows if window["label"] == "24H"), None),
        "windows": windows,
        "sessions": _indicators.compute_sessions(bars_by_tf.get("1h") or []) if rows else [],
        "mtf": _indicators.summarize_mtf(rows, failed, name="Gold"),
        "generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S UTC"),
        # Bar-stamp basis from the injected provider (MT5: server time corrected to
        # UTC, or an explicit "offset not inferred" label); None for fixtures/Yahoo.
        "time_basis": (minute.get("time_basis") if minute.get("ok") else None) or next(
            (fetched[key].get("time_basis") for key in direct_tfs
             if (fetched.get(key) or {}).get("time_basis")), None),
        # Broker server offset (seconds) the provider removed; None when unknown.
        "server_offset_seconds": next(
            ((fetched.get(key) or {}).get("server_offset_seconds")
             for key in ["1m", *direct_tfs]
             if (fetched.get(key) or {}).get("server_offset_seconds") is not None), None),
        # Opt-in: the exact rendered series (annotated minute bars included), so a
        # sibling viewer never needs its own fetch path. Not part of /api/gold.
        **({"bars_by_tf": bars_by_tf} if include_bars else {}),
    }
