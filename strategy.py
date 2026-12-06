from datetime import datetime, timezone
import pandas as pd
import config


def normalise_blackouts(windows):
    """Normalise config.ENTRY_BLACKOUT_WINDOWS into comparable tuples.

    Each window is a dict:
        {"name": "swap", "start": "20:45", "minutes": 30, "days": [4]}
    `start` is UTC HH:MM, `minutes` is the length of the window (the window is
    [start, start+minutes) and may wrap past midnight), `days` is an optional
    list of UTC weekday numbers (Mon=0 ... Sun=6); omitted/None = every day.

    Returns a tuple of (name, start_minute, minutes, days_or_None) so it can be
    stored on a frozen dataclass and compared cheaply.
    """
    out = []
    for w in windows or []:
        if isinstance(w, (tuple, list)) and len(w) == 4:
            name, start_min, minutes, days = w
        else:
            name = str(w.get("name", "blackout"))
            hh, _, mm = str(w.get("start", "00:00")).partition(":")
            start_min = int(hh) * 60 + int(mm or 0)
            minutes = int(w.get("minutes", 0))
            days = w.get("days")
        if int(minutes) <= 0:
            continue
        days = None if days is None else tuple(sorted(int(d) for d in days))
        out.append((str(name), int(start_min) % 1440, int(minutes), days))
    return tuple(out)


def config_blackouts(cfg=config):
    """Blackout windows for the active instance config (empty unless enabled)."""
    if not getattr(cfg, "ENTRY_BLACKOUTS_ENABLED", False):
        return ()
    return normalise_blackouts(getattr(cfg, "ENTRY_BLACKOUT_WINDOWS", ()))


def blackout_hit(blackouts, when):
    """Name of the first blackout window covering `when` (UTC), else None."""
    if not blackouts:
        return None
    minute = when.hour * 60 + when.minute
    weekday = when.weekday()
    for name, start_min, minutes, days in blackouts:
        for offset in (0, 1440):          # handle windows that wrap midnight
            delta = minute + offset - start_min
            if 0 <= delta < minutes:
                day = (weekday - 1) % 7 if offset else weekday
                if days is None or day in days:
                    return name
    return None


def weekend_entry_veto_hit(when, days=(5, 6)):
    """True when `when` (UTC) falls on a vetoed weekday (Mon=0 .. Sun=6).

    This is an entry-only filter. It does not flatten or otherwise alter open
    positions; the existing SL/TP/BE management continues unchanged.
    """
    if when is None:
        return False
    try:
        return when.weekday() in tuple(days)
    except (AttributeError, TypeError, ValueError):
        return False


class ScalpStrategy:
    def __init__(self):
        # Last closed-bar timestamp we already emitted a BUY/SELL for.
        # Prevents the 15s live loop from re-entering on the same RSI cross.
        self._last_fired_bar_ts = None
        # Why the most recent check_signal() returned no trade (None when it
        # returned a BUY/SELL). Diagnostic only - never affects the signal.
        self.last_skip_reason = None
        # Cached closed-bar indicator values keyed by the closed bar's
        # timestamp + window boundary prices so repeated 15s calls inside the
        # same 5m bar do not rebuild a 1000-row DataFrame 20 times.
        self._cached_eval_key = None
        self._cached_eval_vals = None
        self.indicator_computations = 0
        self.indicator_cache_hits = 0

    @staticmethod
    def _extract_bar_field(bar, key):
        try:
            val = bar[key]
            if hasattr(val, "item"):
                val = val.item()
            return val
        except Exception:
            return None

    def _weekend_entry_vetoed(self, when=None):
        """Opt-in UTC weekend entry filter; defaults off for every instance."""
        if not getattr(config, "WEEKEND_ENTRY_VETO_ENABLED", False):
            return False
        when = when or datetime.now(timezone.utc)
        days = getattr(config, "WEEKEND_ENTRY_VETO_DAYS", (5, 6))
        return weekend_entry_veto_hit(when, days)

    def _in_session(self, when=None):
        """Return True if current (or given) UTC hour is inside the allowed session."""
        if not getattr(config, "SESSION_FILTER_ENABLED", False):
            return True
        when = when or datetime.now(timezone.utc)
        hour = when.hour
        start = getattr(config, "SESSION_START_HOUR_UTC", 7)
        end = getattr(config, "SESSION_END_HOUR_UTC", 17)
        return start <= hour < end

    def check_signal(self, rates, when=None):
        # Window length must match the backtester's and the bridge's fetch
        # count, otherwise the EMA200 warm-up differs between live and backtest
        # (see config.INDICATOR_WINDOW_BARS).
        min_bars = getattr(config, "INDICATOR_WINDOW_BARS", 202)
        self.last_skip_reason = None
        if rates is None or len(rates) < min_bars:
            n = 0 if rates is None else len(rates)
            self.last_skip_reason = f"insufficient_bars:{n}<{min_bars}"
            return None, 0, 0

        # The bridge fetches window + INDICATOR_FETCH_MARGIN bars so a missing
        # bar cannot trip the guard above. Indicators must still see exactly
        # the last `min_bars` bars, otherwise the EMA200 seed weight (and thus
        # the signal) would differ from the backtester.
        rates = rates[-min_bars:]

        # Entry blackout windows (24/7 instruments: swap/financing rollover and
        # broker maintenance). Empty and inert unless the instance config sets
        # ENTRY_BLACKOUTS_ENABLED = True, so gold is unchanged. Checked before
        # the session filter so the replay engine (research.strategy_sweep
        # signal_at, which tests `blocked` first) reports the same reason.
        blackouts = config_blackouts()
        if blackouts:
            now = when or datetime.now(timezone.utc)
            hit = blackout_hit(blackouts, now)
            if hit:
                self.last_skip_reason = f"blackout:{hit}"
                return None, 0, 0

        # Weekend entry veto (opt-in per instance). Checked before session,
        # matching the replay's blocked-mask/session ordering.
        if self._weekend_entry_vetoed(when):
            now = when or datetime.now(timezone.utc)
            self.last_skip_reason = f"weekend_entry_veto:weekday={now.weekday()}"
            return None, 0, 0

        # Session filter (live uses now; backtest can pass bar time)
        if not self._in_session(when):
            now = when or datetime.now(timezone.utc)
            self.last_skip_reason = f"session:hour={now.hour}"
            return None, 0, 0

        # Prefer last *completed* bar so live (forming M5 candle) matches backtest
        # and does not flicker as the current bar's RSI wiggles through the level.
        use_closed = getattr(config, "SIGNAL_ON_CLOSED_BAR", True)
        idx = -2 if use_closed and len(rates) >= 3 else -1
        prev_idx = idx - 1

        bar_ts = self._extract_bar_field(rates[idx], "time")
        eval_key = None
        if use_closed and bar_ts is not None:
            eval_key = (
                bar_ts,
                len(rates),
                self._extract_bar_field(rates[0], "close"),
                self._extract_bar_field(rates[idx], "close"),
            )

        # When the ATR regime filter is enabled we need the full ATR series,
        # so skip the simple scalar cache and always recompute. Default is OFF,
        # so the existing fast path is preserved for the running paper book.
        regime_on = bool(getattr(config, "ATR_REGIME_ENABLED", False))
        use_cache = (
            not regime_on
            and eval_key is not None
            and eval_key == self._cached_eval_key
            and self._cached_eval_vals is not None
        )

        if use_cache:
            current_close, current_ema, current_atr, rsi_curr, rsi_prev = self._cached_eval_vals
            self.indicator_cache_hits += 1
            df = None  # not needed when regime filter is off and cache hits
        else:
            df = pd.DataFrame(rates)

            # Indicator periods come from config so a second symbol instance
            # (btc/config.py) can run different ones; defaults are the original
            # literals (200/14/14), so gold is unchanged.
            ema_period = int(getattr(config, "EMA_PERIOD", 200))
            rsi_period = int(getattr(config, "RSI_PERIOD", 14))
            atr_period = int(getattr(config, "ATR_PERIOD", 14))

            # 1. Trend Filter: EMA (200 by default)
            df['ema200'] = df['close'].ewm(span=ema_period, adjust=False).mean()

            # 2. RSI
            delta = df['close'].diff()
            gain = (delta.where(delta > 0, 0)).rolling(window=rsi_period).mean()
            loss = (-delta.where(delta < 0, 0)).rolling(window=rsi_period).mean()
            rs = gain / loss
            df['rsi'] = 100 - (100 / (1 + rs))

            # 3. ATR Volatility
            high_low = df['high'] - df['low']
            high_cp = (df['high'] - df['close'].shift()).abs()
            low_cp = (df['low'] - df['close'].shift()).abs()
            tr = pd.concat([high_low, high_cp, low_cp], axis=1).max(axis=1)
            df['atr'] = tr.rolling(atr_period).mean()

            current_close = df['close'].iloc[idx]
            current_ema = df['ema200'].iloc[idx]
            current_atr = df['atr'].iloc[idx]
            rsi_curr = df['rsi'].iloc[idx]
            rsi_prev = df['rsi'].iloc[prev_idx]
            self.indicator_computations += 1

            if bar_ts is None and 'time' in df.columns:
                try:
                    bar_ts = df['time'].iloc[idx]
                    if hasattr(bar_ts, "item"):
                        bar_ts = bar_ts.item()
                except Exception:
                    bar_ts = None
            if eval_key is not None and not regime_on:
                # Only cache the scalar path when regime filter is off
                self._cached_eval_key = eval_key
                self._cached_eval_vals = (
                    current_close, current_ema, current_atr, rsi_curr, rsi_prev
                )

        # Minimum volatility filter (price units; gold 0.50, BTC sets its own)
        atr_min = float(getattr(config, "ATR_MIN", 0.50))
        if current_atr < atr_min:
            self.last_skip_reason = f"atr_low:{current_atr:.2f}<{atr_min:g}"
            return None, 0, 0

        # --- Volatility regime filter (VOL-REGIME-A) ---
        # Only active when ATR_REGIME_ENABLED=True. Computes the percentile of
        # the current ATR inside the trailing lookback window and rejects the
        # bar if it is below the configured threshold. Optional absolute floor
        # can sit on top. Default is OFF → identical to previous behaviour.
        if regime_on:
            lookback = int(getattr(config, "ATR_LOOKBACK", 100))
            pct_threshold = float(getattr(config, "ATR_PERCENTILE", 50))
            abs_floor = getattr(config, "ATR_MIN_ABSOLUTE", None)
            atr_period = int(getattr(config, "ATR_PERIOD", 14))

            # Need enough history for the percentile
            if df is None or len(df) < lookback + atr_period:
                n = 0 if df is None else len(df)
                self.last_skip_reason = f"atr_regime:insufficient_history:{n}"
                return None, 0, 0

            atr_window = df['atr'].iloc[-lookback:]
            # Percentile of the *current* ATR inside the lookback window
            # (fraction of values strictly less than current_atr)
            current_pct = (atr_window < current_atr).mean() * 100.0

            if current_pct < pct_threshold:
                self.last_skip_reason = (
                    f"atr_regime:pct={current_pct:.1f}<{pct_threshold:g}"
                )
                return None, 0, 0

            if abs_floor is not None and current_atr < float(abs_floor):
                self.last_skip_reason = (
                    f"atr_regime:abs={current_atr:.2f}<{float(abs_floor):g}"
                )
                return None, 0, 0

        # Dynamic SL & TP based on market volatility (gold: 2.0 -> 5.0 ATR,
        # i.e. ~1:2.5 RR; both multiples are config keys so a BTC instance can
        # carry its own geometry without touching the engine)
        sl_dist = current_atr * float(getattr(config, "SL_ATR_MULT", 2.0))
        tp_dist = current_atr * float(getattr(config, "TP_ATR_MULT", 5.0))

        buy_level = getattr(config, "RSI_BUY_LEVEL", 35)
        sell_level = getattr(config, "RSI_SELL_LEVEL", 65)

        signal = None
        # BUY: Uptrend + RSI bounce from oversold
        if current_close > current_ema and rsi_prev <= buy_level and rsi_curr > buy_level:
            signal = "BUY"
        # SELL: Downtrend + RSI reversal from overbought
        elif current_close < current_ema and rsi_prev >= sell_level and rsi_curr < sell_level:
            signal = "SELL"

        if signal is None:
            self.last_skip_reason = (
                f"no_setup:rsi={rsi_curr:.1f}(prev {rsi_prev:.1f}),"
                f"close{'>' if current_close > current_ema else '<='}ema200"
            )
            return None, 0, 0

        # One-shot per closed bar: same RSI cross must not re-fire every 15s
        # (or after a quick scratch) while that bar is still the latest complete one.
        if bar_ts is not None and bar_ts == self._last_fired_bar_ts:
            self.last_skip_reason = "duplicate_bar"
            return None, 0, 0
        if bar_ts is not None:
            self._last_fired_bar_ts = bar_ts

        return signal, sl_dist, tp_dist
