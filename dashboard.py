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
import threading
import traceback
from pathlib import Path
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import btc_view
import gold_consensus
import gold_view
import config
import scalp_view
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
    """Read-only Bitcoin-only price movements view for manual reference."""
    live = get_live_status()
    view = btc_view.build(tf=tf, refresh=bool(refresh))
    return {
        "tab": "btc",
        "btc": view,
        "live": live,
        "config": config_snapshot(),
        "title": DASHBOARD_TITLE,
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


class _ReadOnlyMT5GoldFeed:
    """Short-lived, read-only MT5 OHLC adapter for the `/gold` dashboard.

    This client deliberately makes no `initialize`, `symbol_select`, shutdown,
    account, position, or order calls. The Gold engine owns terminal lifecycle;
    this viewer only reads the configured symbol's candle history.
    """

    source_mode = "mt5"
    INTERVAL_CONSTANTS = {
        "1m": "TIMEFRAME_M1",
        "5m": "TIMEFRAME_M5",
        "15m": "TIMEFRAME_M15",
        "1h": "TIMEFRAME_H1",
        "1d": "TIMEFRAME_D1",
    }

    def __init__(self, symbol: str | None = None):
        self.symbol = str(symbol or getattr(config, "SYMBOL", "GOLD")).strip()
        self._lock = threading.RLock()
        self._conn = None
        self._mt5 = None
        self._symbol_info = None
        self._error = None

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
                        "time": datetime.fromtimestamp(
                            stamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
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

            info = self._symbol_info
            description = str(self._field(info, "description", "") or "").strip()
            currency = str(self._field(info, "currency_profit", "USD") or "USD")
            return {
                "symbol": self.symbol,
                "bars": [bar for _, bar in parsed[-gold_view.MAX_BARS:]],
                "source": f"MT5 broker OHLC ({self.symbol})",
                "market": f"MT5 broker candle feed ({self.symbol})",
                "meta": {
                    "name": description or f"Gold ({self.symbol})",
                    "symbol": self.symbol,
                    "currency": currency,
                    "exchange": "MT5 broker",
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


_GOLD_MT5_CACHE = gold_view.BarCache()


def gold_price_context(tf: str = gold_view.DEFAULT_TF,
                       refresh: bool = False) -> dict:
    """Gold charts from read-only MT5 broker candles; never submits trades."""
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
    return {
        "tab": "gold_consensus",
        "consensus": consensus,
        "live": get_live_status(),
        "config": config_snapshot(),
        "title": DASHBOARD_TITLE,
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def error_page(e: Exception) -> HTMLResponse:
    tb = traceback.format_exc()
    print("DASHBOARD ERROR:", tb)
    return HTMLResponse(
        content=f"""
        <html><body style="background:#0f172a;color:#e2e8f0;font-family:sans-serif;padding:2rem">
        <h1>Dashboard error</h1>
        <p style="color:#94a3b8">{e}</p>
        <pre style="background:#1e293b;padding:1rem;border-radius:8px;font-size:0.8rem">{tb}</pre>
        <p><a href="/" style="color:#3b82f6">Retry</a></p>
        </body></html>
        """,
        status_code=200,
    )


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
        return {**context["consensus"], "timestamp": datetime.now().isoformat()}
    except Exception as e:
        return {"error": str(e), "timestamp": datetime.now().isoformat()}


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
