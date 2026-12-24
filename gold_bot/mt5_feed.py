"""Read-only MT5 data feed for the GOLD dashboard.

This module only reads: terminal connection, symbol info, the latest tick, and
bar history. Signals use closed bars only (``start_pos=1``). Live bars
(``start_pos=0``) are used only for the micro context and never for signals.

The ``MetaTrader5`` package is imported lazily so the rest of the app, and the
tests, run on machines without MT5 installed.

Timestamps: MT5 reports bar times as broker-clock epochs. They are converted to
timezone-aware UTC here using ``MT5_SERVER_UTC_OFFSET_HOURS``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from types import ModuleType
from typing import Any

import numpy as np
import pandas as pd

from .config import Settings

BAR_COLUMNS = ("time", "open", "high", "low", "close", "tick_volume")
TIMEFRAMES = ("D1", "H1", "M15", "M5", "M1")


class MT5Error(RuntimeError):
    """MT5 is missing, not connected, or returned no usable data."""


@dataclass(frozen=True)
class Tick:
    """Latest quote, timestamp in UTC."""

    bid: float
    ask: float
    time_utc: datetime

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0


@dataclass(frozen=True)
class SymbolInfo:
    """Broker symbol precision: ``point`` is the price value of one point."""

    point: float
    digits: int | None


def _import_mt5() -> ModuleType:
    try:
        import MetaTrader5 as mt5  # type: ignore[import-not-found]
    except ImportError as exc:
        raise MT5Error(
            "The MetaTrader5 Python package is not installed. Install it on the "
            "machine that runs MT5 (pip install MetaTrader5; Windows only)."
        ) from exc
    return mt5


def bars_to_frame(rates: Any, server_utc_offset_hours: int) -> pd.DataFrame:
    """Convert an MT5 rates array to a DataFrame with a UTC ``time`` column.

    Returns an empty frame for ``None`` or empty input. Rows are sorted oldest
    first. ``server_utc_offset_hours`` is the broker clock minus UTC.
    """
    if rates is None or len(rates) == 0:
        return pd.DataFrame(columns=list(BAR_COLUMNS))
    frame = pd.DataFrame({name: np.asarray(rates[name]) for name in BAR_COLUMNS})
    utc_seconds = frame["time"].astype("int64") - int(server_utc_offset_hours) * 3600
    frame["time"] = pd.to_datetime(utc_seconds, unit="s", utc=True)
    for column in ("open", "high", "low", "close"):
        frame[column] = frame[column].astype("float64")
    frame["tick_volume"] = frame["tick_volume"].astype("int64")
    return frame.sort_values("time").reset_index(drop=True)


class MT5Feed:
    """Connection to a logged-in MT5 terminal, read-only."""

    def __init__(self, settings: Settings, module: ModuleType | None = None) -> None:
        self._settings = settings
        self._mt5 = module if module is not None else _import_mt5()
        self._connected = False

    # -- connection -------------------------------------------------------
    def connect(self) -> None:
        """Initialize the terminal connection. Raises :class:`MT5Error`."""
        kwargs: dict[str, Any] = {}
        s = self._settings
        if s.mt5_path:
            kwargs["path"] = s.mt5_path
        if s.mt5_login is not None:
            kwargs["login"] = s.mt5_login
        if s.mt5_password:
            kwargs["password"] = s.mt5_password
        if s.mt5_server:
            kwargs["server"] = s.mt5_server
        if not self._mt5.initialize(**kwargs):
            code = self._mt5.last_error()
            self._connected = False
            raise MT5Error(f"MT5 initialize() failed: {code}. Is the terminal open and logged in?")
        if not self._mt5.symbol_select(s.symbol, True):
            self._mt5.shutdown()
            self._connected = False
            raise MT5Error(
                f"Symbol {s.symbol!r} is not available in this MT5 terminal. "
                "Check GOLD_MT5_SYMBOL against Market Watch."
            )
        self._connected = True

    def shutdown(self) -> None:
        """Close the terminal connection. Safe to call more than once."""
        if self._connected:
            self._mt5.shutdown()
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    # -- live quote -------------------------------------------------------
    def tick(self) -> Tick:
        """Latest bid/ask for the configured symbol."""
        self._require_connected()
        raw = self._mt5.symbol_info_tick(self._settings.symbol)
        if raw is None:
            raise MT5Error(f"No tick for {self._settings.symbol!r}: {self._mt5.last_error()}")
        when = datetime.fromtimestamp(
            int(raw.time) - self._settings.server_utc_offset_hours * 3600,
            tz=timezone.utc,
        )
        return Tick(bid=float(raw.bid), ask=float(raw.ask), time_utc=when)

    def symbol_info(self) -> SymbolInfo:
        """Read ``point`` and ``digits`` for the configured symbol (read-only)."""
        self._require_connected()
        info = self._mt5.symbol_info(self._settings.symbol)
        if info is None:
            raise MT5Error(f"No symbol info for {self._settings.symbol!r}")
        point = float(info.point) if getattr(info, "point", None) else 0.0
        digits = getattr(info, "digits", None)
        return SymbolInfo(point=point, digits=None if digits is None else int(digits))

    def point(self) -> float:
        """Price value of one point for the symbol (used for spread in points)."""
        point = self.symbol_info().point
        if not point:
            raise MT5Error(f"No symbol info for {self._settings.symbol!r}")
        return point

    # -- bars -------------------------------------------------------------
    def closed_bars(self, timeframe: str, count: int) -> pd.DataFrame:
        """Closed bars only: ``start_pos=1`` skips the forming bar. Used for signals."""
        return self._bars(timeframe, start_pos=1, count=count)

    def live_bars(self, timeframe: str, count: int) -> pd.DataFrame:
        """Includes the forming bar (``start_pos=0``). Micro context display only."""
        return self._bars(timeframe, start_pos=0, count=count)

    def _bars(self, timeframe: str, start_pos: int, count: int) -> pd.DataFrame:
        self._require_connected()
        if timeframe not in TIMEFRAMES:
            raise MT5Error(f"Unsupported timeframe {timeframe!r}")
        tf = getattr(self._mt5, f"TIMEFRAME_{timeframe}")
        rates = self._mt5.copy_rates_from_pos(self._settings.symbol, tf, start_pos, count)
        return bars_to_frame(rates, self._settings.server_utc_offset_hours)

    def _require_connected(self) -> None:
        if not self._connected:
            raise MT5Error("MT5 is not connected")

