"""Settings for the GOLD read-only trade guide.

Every indicator parameter lives in :class:`Settings` so it can be tuned or
backtested later. Values come from defaults below, overridden by environment
variables, overridden by a ``.env`` file in the working directory (the real
environment always wins). Secrets (MT5 password) are read only from the
environment or ``.env`` and are never printed.

Required: ``GOLD_MT5_SYMBOL`` (the broker's symbol name for gold, for example
``XAUUSD`` or ``GOLD``). Without it the app stops with a clear message.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    """Raised when a required setting is missing or a value is invalid."""


def _parse_floats(text: str) -> tuple[float, ...]:
    return tuple(float(part) for part in text.split(",") if part.strip())


def _parse_bool(text: str) -> bool:
    value = text.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError("expected 1/0, true/false, yes/no or on/off")


def parse_hhmm(text: str) -> tuple[int, int]:
    """Parse an ``HH:MM`` 24-hour clock string into ``(hour, minute)``."""
    parts = text.strip().split(":")
    if len(parts) != 2:
        raise ValueError("expected HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("expected a 24-hour clock time between 00:00 and 23:59")
    return hour, minute


def _parse_timeframe(text: str) -> str:
    # Tolerant of a hand-edited .env: quotes, a trailing comma, and a trailing
    # comment ("M5 # scalping") all mean the same timeframe. Only this enum
    # field gets comment tolerance — never a secret, which may contain '#'.
    value = _parse_secret(text)
    parts = value.split()
    return (parts[0] if parts else value).upper()


def _parse_secret(text: str) -> str:
    """A secret/id env value: trim whitespace, one pair of quotes, trailing comma."""
    value = text.strip().rstrip(",").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        value = value[1:-1]
    return value.strip()


def _parse_tz_name(text: str) -> str:
    """An IANA timezone name, tolerant of a trailing comma from hand-edited .env."""
    value = _parse_secret(text)
    return value or "Asia/Kuala_Lumpur"


@dataclass(frozen=True)
class Settings:
    """All tunable values. Field names map to ``GOLD_<FIELD>`` env vars where noted."""

    # --- MT5 connection (no defaults for symbol or credentials) -------------
    symbol: str = ""                    # GOLD_MT5_SYMBOL (required)
    mt5_login: int | None = None        # MT5_LOGIN (optional; terminal may already be logged in)
    mt5_password: str | None = None     # MT5_PASSWORD (optional, secret)
    mt5_server: str | None = None       # MT5_SERVER (optional)
    mt5_path: str | None = None         # MT5_PATH (optional terminal64.exe path)
    server_utc_offset_hours: int = 0    # MT5_SERVER_UTC_OFFSET_HOURS: broker clock minus UTC

    # --- Refresh, web view and history sizes -------------------------------
    poll_seconds: float = 5.0           # GOLD_POLL_SECONDS
    stale_feed_seconds: float = 60.0    # GOLD_STALE_FEED_SECONDS: quote older than this is STALE FEED
    web_host: str = "127.0.0.1"         # GOLD_WEB_HOST (use 0.0.0.0 only behind a firewall)
    web_port: int = 8080                # GOLD_WEB_PORT
    d1_bars: int = 300                  # bars requested for D1 (>= sma_len + warm-up)
    h1_bars: int = 600                  # bars requested for H1
    m5_bars: int = 200                  # bars requested for M5 micro context
    m1_bars: int = 200                  # bars requested for M1 micro context
    chart_bars: int = 120               # GOLD_CHART_BARS: candles drawn on the chart
    chart_tf: str = "H1"                # GOLD_CHART_TF: chart candle timeframe (D1/H1/M15/M5/M1)
    # Browser alarms: a sig/tp/hold/sl event older than this is not raised.
    # Alarms are display-only; they never change a signal.
    alert_window_minutes: float = 120.0  # GOLD_ALERT_WINDOW_MINUTES

    # --- Browser guide: entry window and high-impact news windows ----------
    # Spread above this many points turns the spread badge red and the entry
    # window to AVOID. Timing labels only; the H1 signal never uses spread.
    max_spread_points: float = 60.0     # GOLD_MAX_SPREAD_POINTS
    # "READY TO CHECK" is shown for this long after an H1 close.
    entry_window_seconds: float = 120.0  # GOLD_ENTRY_WINDOW_SECONDS
    news_windows_path: str = "news_windows.json"  # GOLD_NEWS_WINDOWS_PATH
    news_windows_utc: str = ""          # GOLD_NEWS_WINDOWS_UTC: comma-separated ISO list
    news_red_minutes: float = 15.0      # GOLD_NEWS_RED_MINUTES: hard lock around an event
    news_amber_before_minutes: float = 60.0  # GOLD_NEWS_AMBER_BEFORE_MINUTES: warn from here

    # --- Pre-London / Asian range (read-only display module) --------------
    london_range_enabled: bool = True    # GOLD_LONDON_RANGE_ENABLED (1/0)
    asia_range_start_utc: str = "00:00"  # GOLD_ASIA_RANGE_START_UTC (08:00 MYT)
    asia_range_end_utc: str = "07:00"    # GOLD_ASIA_RANGE_END_UTC (15:00 MYT; GMT/BST shift)
    london_break_tf: str = "M15"         # GOLD_LONDON_BREAK_TF: closed-bar TF ("M15" or "H1")
    london_sl_buffer_price: float = 1.0  # GOLD_LONDON_SL_BUFFER_PRICE: beyond the range edge
    london_tp_multiples: tuple[float, ...] = (1.0, 1.5, 2.0)  # GOLD_LONDON_TP_MULTIPLES: TP1..TP3
    london_runner_hold_enabled: bool = True  # GOLD_LONDON_RUNNER_HOLD_ENABLED: hold/runner cues

    # --- Asian Shadow Audit (read-only shadow logging, never orders) -------
    # Records an observed mid-Asia call (e.g. 13:30 MYT) and audits its
    # forward MFE/MAE to the shadow lock. Display/audit only: this module
    # cannot place, modify or close an order and never feeds the signal.
    asia_shadow_enabled: bool = False       # GOLD_ASIA_SHADOW_ENABLED (1/0)
    asia_shadow_lock_utc: str = "07:00"     # GOLD_ASIA_SHADOW_LOCK_UTC (15:00 MYT)
    asia_shadow_tp1_r: float = 1.0          # GOLD_ASIA_SHADOW_TP1_R: TP1 in range-size units
    asia_shadow_db_path: str = "data/asia_shadow.db"  # GOLD_ASIA_SHADOW_DB_PATH (SQLite WAL)

    # --- Telegram range alerts (read-only notifications, never orders) -----
    # Sends the dashboard's confirmed BUY/SELL ranges (Asian-range refs and
    # any active H1 plan) to a Telegram chat. Notifications only: this
    # module cannot place, modify or close an order. The bot token is a
    # secret (repr=False) and is never printed or logged.
    telegram_bot_token: str = field(default="", repr=False)  # TELEGRAM_BOT_TOKEN (secret)
    telegram_chat_id: str = ""                    # TELEGRAM_CHAT_ID
    telegram_timezone: str = "Asia/Kuala_Lumpur"  # TELEGRAM_TIMEZONE (IANA name)
    telegram_alerts_enabled: bool = False         # GOLD_TELEGRAM_ALERTS (1/0)

    # --- Tracked-position persistence (optional) ---------------------------
    persist_position: bool = False      # GOLD_PERSIST_POSITION (1/0)
    position_state_path: str = "data/position_state.json"  # GOLD_POSITION_STATE_PATH

    # --- D1 macro bias gate ------------------------------------------------
    sma_len: int = 200                  # GOLD_SMA_LEN

    # --- H1 adaptive baseline, volatility band and 3-check filter ----------
    baseline_len: int = 20              # GOLD_BASELINE_LEN (EMA; see signals.py)
    atr_len: int = 14                   # GOLD_ATR_LEN
    band_mult: float = 1.5              # GOLD_BAND_MULT
    slope_lookback: int = 5             # GOLD_SLOPE_LOOKBACK
    min_slope_atr: float = 0.10         # GOLD_MIN_SLOPE_ATR (check b)
    min_dist_atr: float = 0.50          # GOLD_MIN_DIST_ATR (check c)

    # --- Split-entry ladder (manual guidance only) --------------------------
    e2_pull_atr: float = 0.5            # GOLD_E2_PULL_ATR (E2, 25%)
    e3_pull_atr: float = 1.0            # GOLD_E3_PULL_ATR (E3, 25%)
    stop_atr_mult: float = 2.0          # GOLD_STOP_ATR_MULT (invalidation from E1)

    # --- Staged take-profit and HOLD % ------------------------------------
    max_position_age_bars: int = 48     # GOLD_MAX_POSITION_AGE_BARS: older replayed positions are ignored
    tp_atr_mults: tuple[float, ...] = (1.5, 3.0, 4.5)  # GOLD_TP_ATR_MULTS
    trim_fraction: float = 0.25         # GOLD_TRIM_FRACTION (each TP trims 25% of remaining)

    # --- Overheat reversion (armed after TP3) -------------------------------
    rsi_len: int = 14                   # GOLD_RSI_LEN
    rsi_overbought: float = 70.0        # GOLD_RSI_OVERBOUGHT
    rsi_oversold: float = 30.0          # GOLD_RSI_OVERSOLD
    bb_len: int = 20                    # GOLD_BB_LEN
    bb_mult: float = 2.0                # GOLD_BB_MULT

    # --- M1 / M5 micro context ---------------------------------------------
    micro_ema_len: int = 20             # GOLD_MICRO_EMA_LEN
    micro_atr_len: int = 14             # GOLD_MICRO_ATR_LEN

    def validate(self) -> None:
        """Raise :class:`ConfigError` on values that cannot work."""
        if not self.symbol.strip():
            raise ConfigError(
                "GOLD_MT5_SYMBOL is not set. Add it to .env or the environment, "
                "for example GOLD_MT5_SYMBOL=XAUUSD (use your broker's name)."
            )
        for name in ("sma_len", "baseline_len", "atr_len", "slope_lookback", "rsi_len",
                     "bb_len", "micro_ema_len", "micro_atr_len", "d1_bars", "h1_bars",
                     "m5_bars", "m1_bars"):
            if getattr(self, name) < 1:
                raise ConfigError(f"{name} must be at least 1")
        if self.d1_bars <= self.sma_len:
            raise ConfigError("d1_bars must be greater than sma_len")
        if (len(self.tp_atr_mults) != 3
                or any(m <= 0 for m in self.tp_atr_mults)
                or not (self.tp_atr_mults[0] < self.tp_atr_mults[1] < self.tp_atr_mults[2])):
            raise ConfigError(
                "GOLD_TP_ATR_MULTS must list exactly three positive values in "
                "increasing order, e.g. 1.5,3.0,4.5")
        if not 0 < self.trim_fraction < 1:
            raise ConfigError("GOLD_TRIM_FRACTION must be between 0 and 1")
        if self.max_position_age_bars < 1:
            raise ConfigError("GOLD_MAX_POSITION_AGE_BARS must be at least 1")
        if self.poll_seconds <= 0:
            raise ConfigError("GOLD_POLL_SECONDS must be positive")
        if self.stale_feed_seconds <= 0:
            raise ConfigError("GOLD_STALE_FEED_SECONDS must be positive")
        if self.max_spread_points <= 0:
            raise ConfigError("GOLD_MAX_SPREAD_POINTS must be positive")
        if not 1 <= self.entry_window_seconds <= 1800:
            raise ConfigError("GOLD_ENTRY_WINDOW_SECONDS must be between 1 and 1800")
        if not 40 <= self.chart_bars <= 500:
            raise ConfigError("GOLD_CHART_BARS must be between 40 and 500")
        if self.chart_tf not in ("D1", "H1", "M15", "M5", "M1"):
            raise ConfigError(
                "GOLD_CHART_TF must be one of D1, H1, M15, M5, M1")
        if not 1 <= self.alert_window_minutes <= 1440:
            raise ConfigError("GOLD_ALERT_WINDOW_MINUTES must be between 1 and 1440")
        if self.news_red_minutes <= 0:
            raise ConfigError("GOLD_NEWS_RED_MINUTES must be positive")
        if self.news_amber_before_minutes < self.news_red_minutes:
            raise ConfigError(
                "GOLD_NEWS_AMBER_BEFORE_MINUTES must be at least GOLD_NEWS_RED_MINUTES")
        try:
            asia_start = parse_hhmm(self.asia_range_start_utc)
            asia_end = parse_hhmm(self.asia_range_end_utc)
        except ValueError as exc:
            raise ConfigError(
                "GOLD_ASIA_RANGE_START_UTC / GOLD_ASIA_RANGE_END_UTC must be HH:MM "
                f"(24-hour UTC clock): {exc}") from None
        if asia_start >= asia_end:
            raise ConfigError(
                "GOLD_ASIA_RANGE_START_UTC must be before GOLD_ASIA_RANGE_END_UTC")
        if self.london_break_tf not in ("M15", "H1"):
            raise ConfigError("GOLD_LONDON_BREAK_TF must be M15 or H1")
        if self.london_sl_buffer_price < 0:
            raise ConfigError("GOLD_LONDON_SL_BUFFER_PRICE must not be negative")
        if (len(self.london_tp_multiples) != 3
                or any(m <= 0 for m in self.london_tp_multiples)
                or not (self.london_tp_multiples[0] < self.london_tp_multiples[1]
                        < self.london_tp_multiples[2])):
            raise ConfigError(
                "GOLD_LONDON_TP_MULTIPLES must list exactly three positive values in "
                "increasing order, e.g. 1.0,1.5,2.0")
        try:
            parse_hhmm(self.asia_shadow_lock_utc)
        except ValueError as exc:
            raise ConfigError(
                "GOLD_ASIA_SHADOW_LOCK_UTC must be HH:MM (24-hour UTC clock): "
                f"{exc}") from None
        if self.asia_shadow_tp1_r <= 0:
            raise ConfigError("GOLD_ASIA_SHADOW_TP1_R must be positive")
        if self.asia_shadow_enabled and not self.asia_shadow_db_path.strip():
            raise ConfigError(
                "GOLD_ASIA_SHADOW_DB_PATH must not be empty when GOLD_ASIA_SHADOW_ENABLED is on")
        if self.telegram_alerts_enabled:
            if not self.telegram_bot_token.strip():
                raise ConfigError(
                    "TELEGRAM_BOT_TOKEN is not set. Add it to .env (from "
                    "@BotFather) when GOLD_TELEGRAM_ALERTS is on; never commit it")
            if not self.telegram_chat_id.strip():
                raise ConfigError(
                    "TELEGRAM_CHAT_ID is not set. Add it to .env (the chat id "
                    "that should receive range alerts) when GOLD_TELEGRAM_ALERTS is on")
            try:
                from zoneinfo import ZoneInfo

                ZoneInfo(self.telegram_timezone)
            except Exception:  # noqa: BLE001 — fall back to the known fixed-offset names
                if self.telegram_timezone not in (
                        "Asia/Kuala_Lumpur", "Asia/Singapore", "UTC"):
                    raise ConfigError(
                        "TELEGRAM_TIMEZONE must be an IANA timezone name, "
                        f"for example Asia/Kuala_Lumpur (got {self.telegram_timezone!r})") from None
        if self.persist_position and not self.position_state_path.strip():
            raise ConfigError("GOLD_POSITION_STATE_PATH must not be empty when GOLD_PERSIST_POSITION is on")
        if not 1 <= self.web_port <= 65535:
            raise ConfigError("GOLD_WEB_PORT must be between 1 and 65535")


# (field, env name, parser). Parsers run on the raw string.
_FIELDS: tuple[tuple[str, str, Callable[[str], Any]], ...] = (
    ("symbol", "GOLD_MT5_SYMBOL", str.strip),
    ("mt5_login", "MT5_LOGIN", int),
    ("mt5_password", "MT5_PASSWORD", str),
    ("mt5_server", "MT5_SERVER", str.strip),
    ("mt5_path", "MT5_PATH", str.strip),
    ("server_utc_offset_hours", "MT5_SERVER_UTC_OFFSET_HOURS", int),
    ("poll_seconds", "GOLD_POLL_SECONDS", float),
    ("stale_feed_seconds", "GOLD_STALE_FEED_SECONDS", float),
    ("persist_position", "GOLD_PERSIST_POSITION", _parse_bool),
    ("position_state_path", "GOLD_POSITION_STATE_PATH", str.strip),
    ("web_host", "GOLD_WEB_HOST", str.strip),
    ("web_port", "GOLD_WEB_PORT", int),
    ("d1_bars", "GOLD_D1_BARS", int),
    ("h1_bars", "GOLD_H1_BARS", int),
    ("m5_bars", "GOLD_M5_BARS", int),
    ("m1_bars", "GOLD_M1_BARS", int),
    ("chart_bars", "GOLD_CHART_BARS", int),
    ("chart_tf", "GOLD_CHART_TF", _parse_timeframe),
    ("alert_window_minutes", "GOLD_ALERT_WINDOW_MINUTES", float),
    ("max_spread_points", "GOLD_MAX_SPREAD_POINTS", float),
    ("entry_window_seconds", "GOLD_ENTRY_WINDOW_SECONDS", float),
    ("news_windows_path", "GOLD_NEWS_WINDOWS_PATH", str.strip),
    ("news_windows_utc", "GOLD_NEWS_WINDOWS_UTC", str.strip),
    ("news_red_minutes", "GOLD_NEWS_RED_MINUTES", float),
    ("news_amber_before_minutes", "GOLD_NEWS_AMBER_BEFORE_MINUTES", float),
    ("london_range_enabled", "GOLD_LONDON_RANGE_ENABLED", _parse_bool),
    ("asia_range_start_utc", "GOLD_ASIA_RANGE_START_UTC", str.strip),
    ("asia_range_end_utc", "GOLD_ASIA_RANGE_END_UTC", str.strip),
    ("london_break_tf", "GOLD_LONDON_BREAK_TF", _parse_timeframe),
    ("london_sl_buffer_price", "GOLD_LONDON_SL_BUFFER_PRICE", float),
    ("london_tp_multiples", "GOLD_LONDON_TP_MULTIPLES", _parse_floats),
    ("london_runner_hold_enabled", "GOLD_LONDON_RUNNER_HOLD_ENABLED", _parse_bool),
    ("asia_shadow_enabled", "GOLD_ASIA_SHADOW_ENABLED", _parse_bool),
    ("asia_shadow_lock_utc", "GOLD_ASIA_SHADOW_LOCK_UTC", str.strip),
    ("asia_shadow_tp1_r", "GOLD_ASIA_SHADOW_TP1_R", float),
    ("asia_shadow_db_path", "GOLD_ASIA_SHADOW_DB_PATH", str.strip),
    ("telegram_bot_token", "TELEGRAM_BOT_TOKEN", _parse_secret),
    ("telegram_chat_id", "TELEGRAM_CHAT_ID", _parse_secret),
    ("telegram_timezone", "TELEGRAM_TIMEZONE", _parse_tz_name),
    ("telegram_alerts_enabled", "GOLD_TELEGRAM_ALERTS", _parse_bool),
    ("sma_len", "GOLD_SMA_LEN", int),
    ("baseline_len", "GOLD_BASELINE_LEN", int),
    ("atr_len", "GOLD_ATR_LEN", int),
    ("band_mult", "GOLD_BAND_MULT", float),
    ("slope_lookback", "GOLD_SLOPE_LOOKBACK", int),
    ("min_slope_atr", "GOLD_MIN_SLOPE_ATR", float),
    ("min_dist_atr", "GOLD_MIN_DIST_ATR", float),
    ("e2_pull_atr", "GOLD_E2_PULL_ATR", float),
    ("e3_pull_atr", "GOLD_E3_PULL_ATR", float),
    ("stop_atr_mult", "GOLD_STOP_ATR_MULT", float),
    ("tp_atr_mults", "GOLD_TP_ATR_MULTS", _parse_floats),
    ("trim_fraction", "GOLD_TRIM_FRACTION", float),
    ("max_position_age_bars", "GOLD_MAX_POSITION_AGE_BARS", int),
    ("rsi_len", "GOLD_RSI_LEN", int),
    ("rsi_overbought", "GOLD_RSI_OVERBOUGHT", float),
    ("rsi_oversold", "GOLD_RSI_OVERSOLD", float),
    ("bb_len", "GOLD_BB_LEN", int),
    ("bb_mult", "GOLD_BB_MULT", float),
    ("micro_ema_len", "GOLD_MICRO_EMA_LEN", int),
    ("micro_atr_len", "GOLD_MICRO_ATR_LEN", int),
)


def read_dotenv(path: Path) -> dict[str, str]:
    """Parse simple ``KEY=VALUE`` lines. Comments (#) and blank lines are skipped."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values[key.strip()] = value
    return values


def load_settings(
    env: Mapping[str, str] | None = None,
    dotenv_path: Path | None = None,
) -> Settings:
    """Build validated :class:`Settings` from ``.env`` plus the environment.

    ``env`` defaults to ``os.environ``; ``dotenv_path`` defaults to ``./.env``.
    Passing both makes the function pure, which the tests rely on.
    """
    if dotenv_path is None:
        dotenv_path = Path.cwd() / ".env"
    merged: dict[str, str] = read_dotenv(dotenv_path)
    merged.update(dict(os.environ if env is None else env))

    kwargs: dict[str, Any] = {}
    for field_name, env_name, parse in _FIELDS:
        raw = merged.get(env_name)
        if raw is None or raw.strip() == "":
            continue
        try:
            kwargs[field_name] = parse(raw)
        except ValueError as exc:
            raise ConfigError(f"{env_name} has an invalid value: {raw!r} ({exc})") from None
    # GOLD_-prefixed aliases for the Telegram settings (the unprefixed
    # TELEGRAM_* names above always win when both are set).
    for field_name, alias, parse in (
        ("telegram_bot_token", "GOLD_TELEGRAM_BOT_TOKEN", _parse_secret),
        ("telegram_chat_id", "GOLD_TELEGRAM_CHAT_ID", _parse_secret),
        ("telegram_timezone", "GOLD_TELEGRAM_TIMEZONE", _parse_tz_name),
    ):
        if field_name not in kwargs:
            raw = merged.get(alias)
            if raw is not None and raw.strip() != "":
                kwargs[field_name] = parse(raw)
    settings = Settings(**kwargs)
    settings.validate()
    return settings
