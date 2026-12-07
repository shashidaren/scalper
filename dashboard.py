#!/usr/bin/env python3
"""
Dashboard for the Scalper bot.

The Overview/Scalp/Readiness views read status and log files. The Gold chart
makes a bounded, read-only RPyC connection to the existing MT5 bridge solely to
request OHLC history for the configured symbol; it never initializes or shuts
down MT5, reads positions/account state, or submits orders.
"""

import json
import math
import secrets
import threading
import traceback
from pathlib import Path
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import btc_view
import btc_consensus
import gold_consensus
import gold_view
import config
import scalp_view
import telegram_notify
import xm_quotes
from logger import (
    LOG_DIR, get_connection_status, get_live_status, get_today_stats,
)
try:
    from portfolio import portfolio_state as _get_portfolio_state
except Exception:
    try:
        from portfolio import get_portfolio_state as _get_portfolio_state
    except Exception:
        _get_portfolio_state = None

BASE_DIR = Path(__file__).parent
TRADES_FILE = LOG_DIR / "trades.jsonl"
SYSTEM_FILE = LOG_DIR / "system.jsonl"

# Title is config-driven so a second instance (btc/dashboard.py) is branded
# correctly; gold falls back to the original name.
DASHBOARD_TITLE = getattr(config, "DASHBOARD_TITLE", "Gold Scalper Dashboard")

# Contract economics for the SCALP tab's arithmetic ($ and R). Same keys
# paper.py uses, so the tab cannot disagree with the book about a point's worth.
CONTRACT_SIZE = float(getattr(config, "CONTRACT_SIZE", 100.0))
PRICE_DIGITS = int(getattr(config, "PRICE_DIGITS", 2))

app = FastAPI(title=DASHBOARD_TITLE, version="1.5")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.filters["usd"] = btc_view.fmt_usd
templates.env.filters["usd_signed"] = lambda v: btc_view.fmt_usd(v, signed=True)


def read_jsonl(path: Path, limit: int = 50) -> list:
    try:
        if not path.exists():
            return []
        lines = path.read_text().strip().splitlines()
        entries = []
        for line in reversed(lines[-limit:]):
            try:
                entries.append(json.loads(line))
            except Exception:
                continue
        return entries
    except Exception:
        return []


def config_snapshot() -> dict:
    return {
        "symbol": getattr(config, "SYMBOL", "GOLD"),
        "lot_size": getattr(config, "LOT_SIZE", 0.01),
        "contract_size": getattr(config, "CONTRACT_SIZE", 100.0),
        "max_spread": getattr(config, "MAX_SPREAD_POINTS", 80),
        "max_daily_loss": getattr(config, "MAX_DAILY_LOSS", 30),
        "max_trades": getattr(config, "MAX_TRADES_PER_DAY", 15),
        # Gold-only views (the Gold Consensus tab) are offered only on the Gold
        # instance; the shared BTC dashboard never links to them.
        "is_gold_book": book_kind() == "gold",
    }


def scalp_rules() -> dict:
    """The strategy/risk settings that shape the trade on the SCALP tab.

    Read with getattr so a second instance (btc/config.py) that has not defined
    one of these renders 'off' instead of raising on the dashboard.
    """
    session_on = bool(getattr(config, "SESSION_FILTER_ENABLED", False))
    return {
        "session": (f"{getattr(config, 'SESSION_START_HOUR_UTC', 0):02d}:00–"
                    f"{getattr(config, 'SESSION_END_HOUR_UTC', 0):02d}:00 UTC")
                   if session_on else None,
        "atr_min": getattr(config, "ATR_MIN", None),
        "tp_atr_mult": getattr(config, "TP_ATR_MULT", None),
        "be_trigger_r": getattr(config, "BE_TRIGGER_R", None),
        "max_hold_minutes": getattr(config, "MAX_HOLD_MINUTES", 0) or 0,
        "weekend_flat": bool(getattr(config, "WEEKEND_FLAT_ENABLED", False)),
        "weekend_flat_hour": getattr(config, "WEEKEND_FLAT_HOUR_UTC", 20),
        "risk_pct": getattr(config, "RISK_PCT", 0) or 0,
    }


def scalp_context(result: str = "all", limit: int = scalp_view.DEFAULT_LIMIT) -> dict:
    """Everything templates/scalp.html needs. Reads files only."""
    live = get_live_status()
    view = scalp_view.build(
        LOG_DIR,
        contract_size=CONTRACT_SIZE,
        digits=PRICE_DIGITS,
        limit=limit,
        result=result,
        live=live,
    )
    return {
        "tab": "scalp",
        "scalp": view,
        "live": live,
        "rules": scalp_rules(),
        "config": config_snapshot(),
        "title": DASHBOARD_TITLE,
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def btc_price_context(tf: str = btc_view.DEFAULT_TF,
                      refresh: bool = False) -> dict:
    """Read-only Bitcoin price movements view for manual reference.

    Source is chosen once per request by `btc_view.clock_source()`: the public
    BTC-USD path (default) or, with `BTC_CLOCK_SOURCE=xm`, the broker's own
    BTCUSD candles converted to UTC. There is no fallback between them — the
    XM mode fails closed with its own reason.
    """
    live = get_live_status()
    if btc_view.clock_source() == btc_view.CLOCK_SOURCE_XM:
        view = btc_view.build_xm(tf=tf, now=datetime.now(timezone.utc))
        view["clock_source"] = "xm"
    else:
        view = btc_view.build(tf=tf, refresh=bool(refresh))
        view["clock_source"] = "public"
    return {
        "tab": "btc",
        "btc": view,
        "live": live,
        "config": config_snapshot(),
        "title": DASHBOARD_TITLE,
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# --- broker server time → UTC ------------------------------------------------
# MT5's `copy_rates_from_pos()` stamps every bar in the BROKER'S SERVER TIME,
# not UTC (XM: GMT+2 winter / GMT+3 summer — docs/btc_market_reference_2026-10-03.md).
# Formatting those stamps as UTC puts every bar 2-3 h "in the future", which the
# Gold page's M1 clock check (correctly) rejects: that is what the live box
# reported on 2026-12-01 as "newest 1m bar is dated in the future (-119.1 min)".
# The MT5 API exposes no server zone, so the offset is inferred from the
# freshest 1m bar — the one still forming while the market is open — and only
# accepted when that inference is exact to within one bar. Nothing here
# weakens a check: an unknown offset leaves the stamps untouched and labelled,
# and the existing future-stamp gates fail closed exactly as before.
SERVER_OFFSET_QUANTUM_SECONDS = 900        # every real zone offset is a multiple of 15 min
SERVER_OFFSET_MAX_SECONDS = 14 * 3600      # |UTC offset| of any real zone
SERVER_OFFSET_MAX_RESIDUAL_SECONDS = 125   # newest 1m bar age: forming (0-60 s) or one bar behind
SERVER_OFFSET_MAX_AHEAD_SECONDS = 30       # tolerance for host/broker clock drift
SERVER_OFFSET_MAX_AGE_SECONDS = 7 * 86400   # a last-known offset older than this is not trusted
_GOLD_MT5_SERVER_OFFSET = {"seconds": None, "inferred_at": None}   # last-known, process lifetime
_GOLD_MT5_SERVER_OFFSET_LOCK = threading.Lock()


def _utc_now(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    return current.replace(tzinfo=timezone.utc) if current.tzinfo is None else current


def infer_server_offset_seconds(newest_bar_stamp: int | None,
                                *, now: datetime | None = None) -> tuple[int | None, str]:
    """`(offset_seconds | None, reason)` where offset = server time − UTC.

    Inferred from the newest 1m bar: while the market is open that bar opened
    less than a minute ago (server time), so `newest_bar_stamp − utc_now` is
    the server offset within one bar. Rounding to 15 min is exact because real
    zone offsets are multiples of 15 min; the residual test then rejects any
    inference whose bar is not that fresh (closed market, delayed history), so
    a wrong offset cannot be accepted.
    """
    if not newest_bar_stamp or newest_bar_stamp <= 0:
        return None, "no 1m bar to infer the broker server offset from"
    now_epoch = _utc_now(now).timestamp()
    raw = float(newest_bar_stamp) - now_epoch
    if abs(raw) > SERVER_OFFSET_MAX_SECONDS + SERVER_OFFSET_QUANTUM_SECONDS:
        return None, (f"newest 1m bar is {raw / 60:+.1f} min from this host's UTC clock — "
                      "outside any server zone (market closed or delayed history); "
                      "offset not inferred")
    offset = int(round(raw / SERVER_OFFSET_QUANTUM_SECONDS)) * SERVER_OFFSET_QUANTUM_SECONDS
    if abs(offset) > SERVER_OFFSET_MAX_SECONDS:
        return None, f"inferred offset {_format_server_offset(offset)} is outside any server zone"
    # The forming 1m bar opened 0-60 s ago in server time (up to ~2 min if the
    # broker has not opened the new minute's bar yet). Any older bar means the
    # history is delayed or the market closed, and the rounded guess could be a
    # whole zone off — so nothing is inferred.
    residual = (now_epoch + offset) - float(newest_bar_stamp)      # = +age of the bar
    if not (-SERVER_OFFSET_MAX_AHEAD_SECONDS <= residual <= SERVER_OFFSET_MAX_RESIDUAL_SECONDS):
        return None, (f"after a {_format_server_offset(offset)} correction the newest 1m bar "
                      f"would have opened {residual:+.0f} s ago in server time; history is not "
                      "live enough to infer the offset")
    return offset, "inferred from the live 1m bar"


def _format_server_offset(seconds: int | None) -> str:
    if seconds is None:
        return "unknown"
    minutes = abs(int(seconds)) // 60
    return f"{'+' if seconds >= 0 else '−'}{minutes // 60:02d}:{minutes % 60:02d}"


def _remember_server_offset(seconds: int, inferred_at: str) -> None:
    """Record a *successful* inference; failures never erase the last-known."""
    with _GOLD_MT5_SERVER_OFFSET_LOCK:
        _GOLD_MT5_SERVER_OFFSET.update(seconds=int(seconds), inferred_at=inferred_at)


def _forget_server_offset() -> None:
    with _GOLD_MT5_SERVER_OFFSET_LOCK:
        _GOLD_MT5_SERVER_OFFSET.update(seconds=None, inferred_at=None)


def _last_known_server_offset(now: datetime | None = None) -> tuple[int | None, str | None]:
    """The most recent successful inference, if it is less than a week old.

    A week covers a weekend and a DST switch-over; after that an offset that
    could not be re-confirmed is treated as unknown rather than trusted.
    """
    with _GOLD_MT5_SERVER_OFFSET_LOCK:
        seconds, inferred_at = _GOLD_MT5_SERVER_OFFSET["seconds"], _GOLD_MT5_SERVER_OFFSET["inferred_at"]
    if seconds is None or not inferred_at:
        return None, None
    try:
        stamp = datetime.strptime(inferred_at, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    except ValueError:
        return None, None
    age = (_utc_now(now) - stamp).total_seconds()
    if age < -300 or age > SERVER_OFFSET_MAX_AGE_SECONDS:
        return None, None
    return seconds, inferred_at


def _time_basis(offset: int | None, how: str | None, inferred_at: str | None = None) -> str:
    """One honest sentence about what the bar stamps on this page represent."""
    if offset is None:
        return ("broker server time with the UTC offset NOT inferred "
                f"({how or 'no live 1m bar'}); stamps may read ahead of UTC and the "
                "existing clock checks fail closed")
    if how and how.startswith("inferred"):
        return (f"UTC — broker server time {_format_server_offset(offset)} removed "
                f"({how} at {inferred_at or 'this read'} UTC)")
    return (f"UTC — broker server time {_format_server_offset(offset)} removed "
            f"(offset last inferred at {inferred_at or 'an earlier read'} UTC; used here "
            f"because {how or 'the 1m read did not re-infer it'})")


class _ReadOnlyMT5GoldFeed:
    """Short-lived, read-only MT5 OHLC adapter for the `/gold` dashboard.

    This client deliberately makes no `initialize`, `symbol_select`, shutdown,
    account, position, or order calls. The Gold engine owns terminal lifecycle;
    this viewer only reads the configured symbol's candle history.

    Bar stamps arrive in the broker's **server time** (see
    `infer_server_offset_seconds`); they are converted to UTC before leaving
    this adapter so the Gold page's clock checks judge real time.
    """

    source_mode = "mt5"
    INTERVAL_CONSTANTS = {
        "1m": "TIMEFRAME_M1",
        "5m": "TIMEFRAME_M5",
        "15m": "TIMEFRAME_M15",
        "1h": "TIMEFRAME_H1",
        "1d": "TIMEFRAME_D1",
    }

    display_symbol = None                          # set per instance below

    def __init__(self, symbol: str | None = None, now: datetime | None = None,
                 display_symbol: str | None = None):
        self.symbol = str(symbol or getattr(config, "SYMBOL", "GOLD")).strip()
        self.display_symbol = display_symbol or gold_page_label(self.symbol)
        self._now = now                           # test injection only
        self._lock = threading.RLock()
        self._conn = None
        self._mt5 = None
        self._symbol_info = None
        self._error = None
        self._offset = None                       # server offset inferred by this instance
        self._offset_how = None
        self._offset_at = None

    @staticmethod
    def _field(row, name, default=None):
        try:
            return row[name]
        except Exception:
            return getattr(row, name, default)

    def _connect_locked(self):
        if self._error:
            raise RuntimeError(self._error)
        if self._conn is not None:
            return
        host = str(getattr(config, "HOST", "localhost") or "localhost")
        port = int(getattr(config, "PORT", 18812))
        timeout = min(float(getattr(config, "CONNECT_TIMEOUT_SECONDS", 5)), 5.0)
        try:
            import socket
            from rpyc.core.service import MasterService
            from rpyc.utils.factory import connect as rpyc_connect

            # Bound the viewer's connection probe so a missing terminal cannot
            # hang the dashboard request. The engine remains the MT5 owner.
            with socket.create_connection((host, port), timeout=timeout):
                pass
            self._conn = rpyc_connect(
                host,
                port,
                service=MasterService,
                config={
                    "sync_request_timeout": min(
                        float(getattr(config, "RPC_TIMEOUT_SECONDS", 5)), 5.0),
                    "allow_all_attrs": True,
                    "allow_pickle": True,
                    "allow_getattr": True,
                    "allow_setattr": False,
                    "allow_delattr": False,
                    "import_custom_exceptions": True,
                    "instantiate_custom_exceptions": True,
                },
                keepalive=True,
            )
            self._mt5 = self._conn.modules.MetaTrader5
            self._symbol_info = self._mt5.symbol_info(self.symbol)
            if self._symbol_info is None:
                raise RuntimeError(
                    f"MT5 symbol_info({self.symbol!r}) returned no symbol; "
                    "confirm the configured Gold symbol is available in the terminal"
                )
        except Exception as exc:
            self._error = f"MT5 read-only feed unavailable ({host}:{port}): {exc}"
            self.close()
            raise RuntimeError(self._error) from exc

    def __call__(self, tf: str) -> dict:
        constant = self.INTERVAL_CONSTANTS.get(tf)
        if not constant:
            raise ValueError(f"MT5 native chart interval is not configured for {tf}")
        with self._lock:
            self._connect_locked()
            try:
                from rpyc.utils.classic import obtain as rpyc_obtain

                interval = getattr(self._mt5, constant)
                raw = self._mt5.copy_rates_from_pos(
                    self.symbol, interval, 0, gold_view.MAX_BARS)
                if raw is None:
                    try:
                        detail = self._mt5.last_error()
                    except Exception:
                        detail = "unknown MT5 error"
                    raise RuntimeError(f"copy_rates_from_pos returned no {tf} bars: {detail}")
                rates = rpyc_obtain(raw)
            except Exception as exc:
                self._error = f"MT5 {self.symbol} {tf} history read failed: {exc}"
                self.close()
                raise RuntimeError(self._error) from exc

            parsed = []
            for rate in (() if rates is None else rates):
                try:
                    stamp = int(self._field(rate, "time"))
                    if stamp <= 0:
                        continue
                    opened, high, low, close = (
                        float(self._field(rate, name))
                        for name in ("open", "high", "low", "close")
                    )
                    raw_volume = self._field(rate, "tick_volume", None)
                    if raw_volume is None:
                        raw_volume = self._field(rate, "real_volume", 0)
                    volume = max(0.0, float(raw_volume or 0.0))
                    if (not all(math.isfinite(value) for value in
                                (opened, high, low, close, volume))
                            or min(opened, high, low, close) <= 0
                            or high < max(opened, close)
                            or low > min(opened, close)):
                        continue
                    parsed.append((stamp, {
                        "open": opened, "high": high, "low": low,
                        "close": close, "volume": volume,
                    }))
                except (OverflowError, OSError, TypeError, ValueError):
                    continue
            parsed.sort(key=lambda item: item[0])
            if len(parsed) < 2:
                raise RuntimeError(
                    f"MT5 returned only {len(parsed)} valid {tf} bars for {self.symbol}"
                )
            if any(parsed[index][0] == parsed[index - 1][0]
                   for index in range(1, len(parsed))):
                raise RuntimeError(f"MT5 returned duplicate {tf} candle timestamps")

            # Broker server time → UTC. Only the 1m read is fresh enough to
            # infer the offset; the other intervals reuse this instance's or
            # the process's last-known value, or stay unconverted and labelled.
            current = _utc_now(self._now)
            offset, how, inferred_at = self._offset, self._offset_how, self._offset_at
            if tf == "1m":
                offset, how = infer_server_offset_seconds(parsed[-1][0], now=current)
                if offset is not None:
                    inferred_at = current.strftime("%Y-%m-%d %H:%M")
                    _remember_server_offset(offset, inferred_at)
                else:
                    offset, inferred_at = _last_known_server_offset(current)
                    if offset is not None:
                        how = f"the fresh 1m inference failed ({how})"
                self._offset, self._offset_how, self._offset_at = offset, how, inferred_at
            elif offset is None:
                offset, inferred_at = _last_known_server_offset(current)
                how = "the 1m candle read came from the cache in this build" if offset is not None else None
            basis = _time_basis(offset, how, inferred_at)
            bars = []
            for stamp, values in parsed[-gold_view.MAX_BARS:]:
                utc_stamp = stamp - offset if offset is not None else stamp
                bars.append({"time": datetime.fromtimestamp(
                    utc_stamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"), **values})

            info = self._symbol_info
            description = str(self._field(info, "description", "") or "").strip()
            currency = str(self._field(info, "currency_profit", "USD") or "USD")
            return {
                "symbol": self.symbol,
                "bars": bars,
                "source": f"MT5 broker OHLC ({self.symbol})",
                "market": f"MT5 broker candle feed ({self.symbol})",
                "time_basis": basis,
                "server_offset_seconds": offset,
                "meta": {
                    "name": description or f"Gold ({self.symbol})",
                    "symbol": self.symbol,
                    "currency": currency,
                    "exchange": "MT5 broker",
                    "time_basis": basis,
                },
            }

    def close(self):
        """Close only this dashboard client's RPyC socket, never MT5 itself."""
        with self._lock:
            conn, self._conn = self._conn, None
            self._mt5 = None
            self._symbol_info = None
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


class _XMGoldFeed:
    """gold_view fetcher over the XM MT5 GOLD CFD candles (UTC, evidence-converted).

    Reads only the publisher's private snapshot (`xm-gold-history.json`) through
    `xm_quotes.read_gold_history_utc` — no broker connection, no RPyC, no public
    feed, and no fallback of any kind. A missing/stale snapshot or an unproven
    or stale clock renders the page in its existing fail-closed state.
    """

    source_mode = gold_view.XM_SOURCE_MODE
    # The snapshot and the feed are the broker's GOLD candles, whatever this
    # instance's own book trades. Keep `symbol` honest for the page labels.
    symbol = "GOLD"

    def __init__(self, display_symbol: str | None = None):
        # `/api/gold` on the BTC board used to answer
        # `display_symbol: "Gold (MT5 broker BTCUSD)"` — a mislabel, because
        # gold_view names the instrument from the feed's symbol. The symbol
        # above stays GOLD (that is what the feed reads); only the human label
        # follows the instance.
        self.display_symbol = display_symbol or None

    def __call__(self, tf: str) -> dict:
        try:
            snapshot = xm_quotes.read_gold_history_utc(
                tf, None, datetime.now(timezone.utc).timestamp())
        except Exception as exc:  # noqa: BLE001 — fail closed, never guess
            return {"ok": False, "tf": tf,
                    "error": f"XM GOLD candles unavailable: {exc}"}
        if not snapshot.get("utc_ready"):
            return {"ok": False, "tf": tf,
                    "error": snapshot.get("utc_error") or snapshot.get("error")
                    or "XM GOLD candles are not UTC-ready"}
        bars = [{"time": bar["utc_time"],
                 "open": bar["open"], "high": bar["high"],
                 "low": bar["low"], "close": bar["close"],
                 "volume": bar["tick_volume"]}
                for bar in snapshot["bars"]]
        return {"ok": True, "symbol": "GOLD",
                "source": "XM MT5 · GOLD CFD",
                "market": "XM MT5 GOLD CFD (UTC)",
                "bars": bars,
                "time_basis": snapshot.get("utc_time_basis")
                or snapshot.get("time_basis"),
                "server_offset_seconds": (snapshot.get("clock") or {}).get("current_offset_seconds"),
                "meta": {"name": self.display_symbol or "Gold (XM CFD)",
                         "symbol": "GOLD",
                         "volume_basis": "broker tick count"}}

    def close(self):
        """Nothing to close: no sockets are opened by the XM path."""
        return None


_GOLD_MT5_CACHE = gold_view.BarCache()
_GOLD_XM_CACHE = gold_view.BarCache()


def gold_price_context(tf: str = gold_view.DEFAULT_TF,
                       refresh: bool = False) -> dict:
    """Gold charts: XM CFD candles if GOLD_CLOCK_SOURCE=xm, else the read-only
    MT5 bridge feed; never submits trades. No fallback between the two."""
    if gold_view.clock_source() == gold_view.CLOCK_SOURCE_XM:
        feed = _XMGoldFeed(display_symbol=gold_page_label())
        try:
            view = gold_view.build(
                tf=tf,
                refresh=False,          # the snapshot is cache; don't refresh a file
                data_dir=None,
                live_fetch=False,
                fetcher=feed,
                cache=_GOLD_XM_CACHE,
                include_spot_proxy=False,
            )
            view["clock_source"] = "xm"
        finally:
            feed.close()
    else:
        feed = _ReadOnlyMT5GoldFeed()
        try:
            view = gold_view.build(
                tf=tf,
                refresh=bool(refresh),
                data_dir=None,
                live_fetch=False,
                fetcher=feed,
                cache=_GOLD_MT5_CACHE,
                include_spot_proxy=False,
            )
            view.setdefault("clock_source", "mt5")
        finally:
            feed.close()
    return {
        "tab": "gold",
        "gold": view,
        "live": get_live_status(),
        "config": config_snapshot(),
        "title": DASHBOARD_TITLE,
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def gold_consensus_context(refresh: bool = False) -> dict:
    """Gold-only consensus tab: the same read-only MT5 candles as `/gold`.

    One short-lived `_ReadOnlyMT5GoldFeed` for `config.SYMBOL` feeds one
    `gold_view.build()` call (shared 60 s candle cache, no Yahoo/public
    quote/fixture fallback); `gold_consensus.build()` then evaluates closed
    candles only. On a non-Gold instance nothing is fetched at all: the tab
    fails closed instead of reading another symbol. Never writes state, never
    touches orders, account, positions or `TRADING_MODE`.
    """
    if book_kind() != "gold":
        symbol = str(getattr(config, "SYMBOL", "GOLD"))
        consensus = gold_consensus.unavailable(
            symbol, "mt5",
            reason=(f"Gold Consensus is a Gold-only view; this instance's configured "
                    f"symbol is {symbol}. No candle history is read and no vote is taken."))
    elif gold_view.clock_source() == gold_view.CLOCK_SOURCE_XM:
        feed = _XMGoldFeed(display_symbol=gold_page_label())
        try:
            view = gold_view.build(
                tf=gold_consensus.PRIMARY_TF,
                refresh=False,
                data_dir=None,
                live_fetch=False,
                fetcher=feed,
                cache=_GOLD_XM_CACHE,
                include_spot_proxy=False,
                include_bars=True,
            )
            view["clock_source"] = "xm"
        finally:
            feed.close()
        consensus = gold_consensus.build(view)
    else:
        feed = _ReadOnlyMT5GoldFeed()
        try:
            view = gold_view.build(
                tf=gold_consensus.PRIMARY_TF,
                refresh=bool(refresh),
                data_dir=None,
                live_fetch=False,
                fetcher=feed,
                cache=_GOLD_MT5_CACHE,
                include_spot_proxy=False,
                include_bars=True,
            )
        finally:
            feed.close()
        consensus = gold_consensus.build(view)
    # Read-only status of the Telegram notifier (masked config + the last card
    # it sent) so the page can say whether phone alerts are armed. The page
    # never sends anything; the notifier is tools/gold_consensus_telegram.py.
    telegram = telegram_notify.status_snapshot() if book_kind() == "gold" else None
    return {
        "tab": "gold_consensus",
        "consensus": consensus,
        "telegram": telegram,
        "live": get_live_status(),
        "config": config_snapshot(),
        "title": DASHBOARD_TITLE,
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def btc_consensus_context(refresh: bool = False) -> dict:
    """Bitcoin consensus tab: the same read-only BTC-USD candles as `/btc`.

    One `btc_view.build(include_bars=True)` call feeds `btc_consensus.build()`
    (shared 60 s candle cache with the BTC Price tab, its local fixtures or the
    public BTC-USD exchange fallbacks, no other symbol and no MT5 bridge); the
    module then evaluates closed candles only. Offered on both dashboard
    instances like `/btc` itself — the view reads a fixed public instrument
    (btc_view.SYMBOL), never this instance's configured `config.SYMBOL`, so
    there is nothing to fail closed on. Never writes state, never touches
    orders, account, positions or `TRADING_MODE`.
    """
    if btc_view.clock_source() == btc_view.CLOCK_SOURCE_XM:
        view = btc_view.build_xm(tf=btc_consensus.PRIMARY_TF,
                                 now=datetime.now(timezone.utc), include_bars=True)
        view["clock_source"] = "xm"
    else:
        view = btc_view.build(
            tf=btc_consensus.PRIMARY_TF,
            refresh=bool(refresh),
            include_bars=True,
        )
        view["clock_source"] = "public"
    view.setdefault("source_mode", btc_view.XM_SOURCE_MODE if view["clock_source"] == "xm"
                    else btc_consensus.SOURCE_PUBLIC)
    consensus = btc_consensus.build(view)
    # Read-only status of the Bitcoin Telegram notifier (masked config + the
    # last card it sent), exactly like the Gold tab's line. The page never
    # sends anything; the notifier is tools/btc_consensus_telegram.py, driven
    # by one box-level timer, so both dashboard instances report the same
    # state (its own logs/telegram_btc_setup_state.json, never Gold's).
    telegram = telegram_notify.status_snapshot(profile=telegram_notify.BTC_PROFILE)
    return {
        "tab": "btc_consensus",
        "consensus": consensus,
        "telegram": telegram,
        "live": get_live_status(),
        "config": config_snapshot(),
        "title": DASHBOARD_TITLE,
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def error_page(e: Exception) -> HTMLResponse:
    """A failed page: 500 to the caller, the traceback to the journal only.

    Two things were wrong with the old body. It echoed the traceback — and the
    exception text — into the HTML, which hands every visitor the checkout path
    and internal module names; and it answered **200**, so a page that failed
    to render looked healthy to a browser refresh, to `curl -f` and to any
    uptime check. The traceback now goes to the service journal tagged with a
    short reference the operator can grep for, and appears nowhere in the body.
    """
    ref = f"RR-{secrets.token_hex(4)}"
    print(f"DASHBOARD ERROR [{ref}]:", traceback.format_exc())
    return HTMLResponse(
        content=f"""
        <html><body style="background:#0f172a;color:#e2e8f0;font-family:sans-serif;padding:2rem">
        <h1>This page could not be rendered</h1>
        <p style="color:#94a3b8">Nothing was changed and no trading state was touched.
        The dashboard is read-only; retry, and if it keeps failing check the service
        journal.</p>
        <p style="color:#94a3b8">Reference <code>{ref}</code> &mdash; on the host:
        <code>journalctl -u scalper-dashboard | grep {ref}</code></p>
        <p><a href="/" style="color:#3b82f6">Retry</a></p>
        </body></html>
        """,
        status_code=500,
        headers={"X-Error-Ref": ref, "Cache-Control": "no-store"},
    )


# --- liveness --------------------------------------------------------------
HEALTH_STALE_AFTER_S = 120


def _iso_to_epoch(value) -> float | None:
    """Epoch seconds from an ISO-8601 timestamp written by this repo.

    The bot writes naive local timestamps in some files and UTC ones in others,
    so a timestamp that carries no offset is read as naive local time — the same
    assumption the rest of the dashboard makes. Anything unparseable is None.
    """
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.timestamp()
    return parsed.timestamp()


@app.get("/health")
def health_endpoint():
    """Does this dashboard answer, and is the file it renders fresh?

    Deliberately the cheapest thing in the app: no template, no market call, no
    MT5, no candle read. `/` renders the whole overview, so the only way to ask
    "is the dashboard alive" used to be to make it do all its work and hope.

    **Liveness only.** A stale file still means 200, with `status: "stale"` in
    the body: an idle weekend looks identical to a dead engine in these files,
    and a health check that fails on a quiet market pages somebody for nothing.
    Readiness is a different question and stays on `/readiness`.
    """
    now = datetime.now().timestamp()
    payload = {
        "status": "ok",
        "book": book_kind(),
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "liveness": {"http": "ok"},
        "sources": {},
    }
    try:
        live = get_live_status()
        age = None
        epoch = _iso_to_epoch(live.get("updated_at"))
        if epoch is not None:
            age = round(max(0.0, now - epoch) / 60.0, 1)
        if age is None:
            state = "unknown"
        elif age > HEALTH_STALE_AFTER_S / 60.0:
            state = "stale"
        else:
            state = "fresh"
        # Never a traceback, a path or an exception string here: this route is
        # meant to be polled by anything, including things that log the body.
        payload["sources"]["live_status"] = {"state": state, "age_minutes": age}
    except Exception as e:
        payload["sources"]["live_status"] = {
            "state": "unreadable", "error": type(e).__name__}
    if any(v.get("state") in ("stale", "unknown", "unreadable")
           for v in payload["sources"].values()):
        payload["status"] = "stale"
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


# --- readiness tab ---------------------------------------------------------
# Forward-evidence reference counts. Gold's "~300+" is the shorthand from the
# 2026-10-23 live-readiness review (~330 trades for 80% power); it is a
# reference, never an approval countdown.
#
# BTC deliberately has NO reference count. The present BTC book runs the
# Phase-1 shape that already failed its cold-OOS gate (PF 0.75), so its trades
# are an observation feed, not a qualifying cohort. Counting them toward a
# launch number would imply an approval path that does not exist.
GOLD_REFERENCE_TRADES = 300
BTC_REFERENCE_TRADES = None


def gold_page_label(symbol: str | None = None) -> str:
    """Human instrument label for the Gold tab on *this* instance.

    `/gold` is a generic view over `config.SYMBOL`, so on the BTC board it
    reads `BTCUSD` and the label must say so instead of printing a Gold
    instrument over Bitcoin candles. Gold keeps its existing wording.
    """
    symbol = str(symbol or getattr(config, "SYMBOL", "GOLD") or "GOLD")
    if book_kind() == "gold":
        return f"Gold (MT5 broker {symbol})"
    return f"Gold tab on the {DASHBOARD_TITLE} (configured symbol {symbol})"


def book_kind() -> str:
    """'gold', 'btc' or 'other' for the running instance.

    Derived from SYMBOL rather than a new config key on purpose: btc/config.py
    is a runtime input for `scalper-btc-bot`, so adding a viewer-only key there
    would restart the BTC engine on deploy for no trading reason.
    """
    symbol = str(getattr(config, "SYMBOL", "GOLD") or "").upper()
    if symbol == "GOLD":
        return "gold"
    if symbol.startswith("BTC"):
        return "btc"
    return "other"


def readiness_snapshot(book: str):
    """(snapshot, warning) from this instance's published paper state.

    Read-only and fail-closed: an unreadable or nonsense state file yields
    (None, warning), so the page says "unknown" instead of implying progress.
    """
    snapshot = None
    warning = None
    try:
        data = json.loads((LOG_DIR / "paper_account.json").read_text())
        closed = data["closed"]
        balance = data["balance"]
        if (type(closed) is not int or closed < 0 or
                type(balance) not in (int, float) or not math.isfinite(balance)):
            raise ValueError("invalid book counters")
        stamp = datetime.fromisoformat(data["updated_at"])
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - stamp).total_seconds() / 3600
        wins = data.get("wins")
        losses = data.get("losses")
        reference = GOLD_REFERENCE_TRADES if book == "gold" else BTC_REFERENCE_TRADES
        snapshot = {
            "closed": closed,
            "balance": balance,
            "updated_at": data["updated_at"],
            "stale": age > 24 or age < 0,
            # Both are None when the state file predates the counters; the
            # template omits the line rather than printing a fake 0.
            "wins": wins if type(wins) is int else None,
            "losses": losses if type(losses) is int else None,
            # `remaining` exists only where a reference cohort does.
            "reference": reference,
            "remaining": (max(0, reference - closed)
                          if reference is not None else None),
        }
    except (OSError, ValueError, TypeError, KeyError):
        warning = "Paper snapshot unavailable or invalid. Progress is unknown, not passed."
    return snapshot, warning


def readiness_context() -> dict:
    """Planning view for the current instance; never promotes a book or writes
    trading state. Gold and BTC have separate gate documents — a gold milestone
    does not approve BTC, and vice versa."""
    book = book_kind()
    snapshot, warning = readiness_snapshot(book)
    subtitles = {
        "gold": "Gold • Evidence before capital • Planning baseline: 27 October 2026",
        "btc": "Bitcoin (BTCUSD) • Separate gates, separate evidence • Planning baseline: 28 October 2026",
        "other": "No readiness roadmap exists for this instance",
    }
    return {"tab": "readiness", "title": DASHBOARD_TITLE,
            "config": config_snapshot(), "snapshot": snapshot, "warning": warning,
            "book": book, "is_gold": book == "gold",
            # Read-only mode/connection badge for the nav; the file is
            # machine-local, so absent means "no data", never "connected".
            "live": get_live_status(),
            "subtitle": subtitles[book]}


@app.get("/readiness", response_class=HTMLResponse)
async def readiness(request: Request):
    """Per-book planning roadmap. Same route, different document (gold / BTC)."""
    try:
        return templates.TemplateResponse(
            request=request, name="readiness.html", context=readiness_context())
    except Exception as e:
        return error_page(e)


@app.get("/scalp", response_class=HTMLResponse)
async def scalp(request: Request, result: str = "all",
                limit: int = scalp_view.DEFAULT_LIMIT):
    """Current trade + the closed-trade record. Read-only, same files as `/`."""
    try:
        return templates.TemplateResponse(
            request=request, name="scalp.html", context=scalp_context(result, limit)
        )
    except Exception as e:
        return error_page(e)


@app.get("/api/scalp")
async def api_scalp(result: str = "all", limit: int = scalp_view.DEFAULT_LIMIT):
    try:
        context = scalp_context(result, limit)
        return {**context["scalp"], "rules": context["rules"],
                "timestamp": datetime.now().isoformat()}
    except Exception as e:
        return {"error": str(e), "timestamp": datetime.now().isoformat()}


@app.get("/gold", response_class=HTMLResponse)
async def gold_price(request: Request,
                     tf: str = gold_view.DEFAULT_TF,
                     refresh: bool = False):
    """Read-only configured-symbol MT5 candle view; never submits orders."""
    try:
        return templates.TemplateResponse(
            request=request,
            name="gold_price.html",
            context=gold_price_context(tf=tf, refresh=refresh),
        )
    except Exception as e:
        return error_page(e)


@app.get("/api/gold")
async def api_gold(tf: str = gold_view.DEFAULT_TF, refresh: bool = False):
    try:
        context = gold_price_context(tf=tf, refresh=refresh)
        return {**context["gold"], "timestamp": datetime.now().isoformat()}
    except Exception as e:
        return {"error": str(e), "timestamp": datetime.now().isoformat()}


@app.get("/gold/consensus", response_class=HTMLResponse)
async def gold_consensus_page(request: Request, refresh: bool = False):
    """Read-only Gold-only consensus tab; never submits or sizes orders."""
    try:
        return templates.TemplateResponse(
            request=request,
            name="gold_consensus.html",
            context=gold_consensus_context(refresh=refresh),
        )
    except Exception as e:
        return error_page(e)


@app.get("/api/gold/consensus")
async def api_gold_consensus(refresh: bool = False):
    try:
        context = gold_consensus_context(refresh=refresh)
        return {**context["consensus"], "timestamp": datetime.now().isoformat(),
                "telegram": context.get("telegram")}
    except Exception as e:
        return {"error": str(e), "timestamp": datetime.now().isoformat()}


@app.get("/btc/consensus", response_class=HTMLResponse)
async def btc_consensus_page(request: Request, refresh: bool = False):
    """Read-only Bitcoin consensus tab; never submits or sizes orders."""
    try:
        return templates.TemplateResponse(
            request=request,
            name="btc_consensus.html",
            context=btc_consensus_context(refresh=refresh),
        )
    except Exception as e:
        return error_page(e)


@app.get("/api/btc/consensus")
async def api_btc_consensus(refresh: bool = False):
    try:
        context = btc_consensus_context(refresh=refresh)
        return {**context["consensus"], "timestamp": datetime.now().isoformat(),
                "telegram": context.get("telegram")}
    except Exception as e:
        return {"error": str(e), "timestamp": datetime.now().isoformat()}


@app.get("/api/xm/quotes")
async def api_xm_quotes():
    """Local XM bid/ask only; never falls back to another market feed."""
    return xm_quotes.read_snapshot()


@app.get("/api/xm/btc/candles")
async def api_xm_btc_candles(tf: str = "5m", utc: bool = False):
    """Staged XM BTCUSD candles; no public or trading fallback.

    Broker-clock labels only unless `utc=1`, which adds the recorded-evidence
    conversion and the cache freshness verdict (`utc_ready`). Neither mode ever
    falls back to a public feed or a trading path.
    """
    if utc:
        return xm_quotes.read_btc_history_utc(tf)
    return xm_quotes.read_btc_history(tf)


@app.get("/xm/btc", response_class=HTMLResponse)
async def xm_btc_candles_page(request: Request):
    return templates.TemplateResponse(
        request=request, name="xm_btc_history.html", context={
            "tab": "xm", "title": DASHBOARD_TITLE,
            "config": config_snapshot(), "live": get_live_status(),
        },
    )


@app.get("/xm", response_class=HTMLResponse)
async def xm_quote_page(request: Request):
    return templates.TemplateResponse(
        request=request, name="xm_quotes.html", context={
            "tab": "xm", "title": DASHBOARD_TITLE,
            "config": config_snapshot(), "live": get_live_status(),
            "feed": xm_quotes.read_snapshot(),
        },
    )


@app.get("/btc", response_class=HTMLResponse)
async def btc_price(request: Request,
                    tf: str = btc_view.DEFAULT_TF,
                    refresh: bool = False):
    """Read-only Bitcoin-only price movements tab for manual reference."""
    try:
        return templates.TemplateResponse(
            request=request,
            name="btc_price.html",
            context=btc_price_context(tf=tf, refresh=refresh),
        )
    except Exception as e:
        return error_page(e)


@app.get("/api/btc")
async def api_btc(tf: str = btc_view.DEFAULT_TF, refresh: bool = False):
    try:
        context = btc_price_context(tf=tf, refresh=refresh)
        return {**context["btc"], "timestamp": datetime.now().isoformat()}
    except Exception as e:
        return {"error": str(e), "timestamp": datetime.now().isoformat()}


@app.get("/stocks")
async def stocks_redirect(tf: str = "", refresh: bool = False):
    """Redirect legacy /stocks bookmarks to the Bitcoin-only /btc tab."""
    params = []
    if tf and tf.strip().lower() in btc_view.TIMEFRAMES:
        params.append(f"tf={tf.strip().lower()}")
    if refresh:
        params.append("refresh=1")
    target = "/btc" + (f"?{'&'.join(params)}" if params else "")
    return RedirectResponse(url=target, status_code=307)


@app.get("/api/stocks")
async def api_stocks_compat(tf: str = btc_view.DEFAULT_TF, refresh: bool = False):
    """Serve the Bitcoin-only JSON payload on the legacy /api/stocks path."""
    return await api_btc(tf=tf, refresh=refresh)


@app.get("/bitcoin")
async def bitcoin_redirect(tf: str = "", refresh: bool = False):
    """Convenience /bitcoin alias redirecting to the Bitcoin-only /btc tab."""
    return await stocks_redirect(tf=tf, refresh=refresh)


@app.get("/api/bitcoin")
async def api_bitcoin_compat(tf: str = btc_view.DEFAULT_TF, refresh: bool = False):
    """Convenience /api/bitcoin alias serving the Bitcoin-only JSON payload."""
    return await api_btc(tf=tf, refresh=refresh)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    try:
        live = get_live_status()
        stats = get_today_stats()
        conn = get_connection_status()
        recent_trades = read_jsonl(TRADES_FILE, limit=40)
        recent_system = read_jsonl(SYSTEM_FILE, limit=30)
        portfolio = None
        if _get_portfolio_state is not None:
            try:
                portfolio = _get_portfolio_state()
            except Exception:
                portfolio = None

        uptime_str = "—"
        try:
            secs = int(conn.get("uptime_seconds") or 0)
            if secs > 0:
                hours, rem = divmod(secs, 3600)
                mins, secs = divmod(rem, 60)
                uptime_str = f"{hours}h {mins}m {secs}s"
        except Exception:
            uptime_str = "—"

        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "live": live,
                "spread_gate": (live.get("spread_gate") or None),
                "stats": stats,
                "conn": conn,
                "portfolio": portfolio,
                "uptime_str": uptime_str,
                "trades": recent_trades,
                "system_logs": recent_system,
                "config": config_snapshot(),
                "tab": "overview",
                "title": DASHBOARD_TITLE,
                "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    except Exception as e:
        return error_page(e)


@app.get("/api/status")
async def api_status():
    try:
        data = {
            "live": get_live_status(),
            "stats": get_today_stats(),
            "connection": get_connection_status(),
            "trades": read_jsonl(TRADES_FILE, limit=20),
            "system": read_jsonl(SYSTEM_FILE, limit=15),
            "timestamp": datetime.now().isoformat()
        }
        if _get_portfolio_state is not None:
            try:
                data["portfolio"] = _get_portfolio_state()
            except Exception:
                pass
        return data
    except Exception as e:
        return {"error": str(e), "timestamp": datetime.now().isoformat()}


@app.get("/api/portfolio")
async def api_portfolio():
    if _get_portfolio_state is None:
        return {"error": "portfolio module not available", "timestamp": datetime.now().isoformat()}
    try:
        return _get_portfolio_state()
    except Exception as e:
        return {"error": str(e), "timestamp": datetime.now().isoformat()}
