"""Pure signal logic for the GOLD trade guide (pandas/numpy only, no MT5).

Rules (every parameter comes from :class:`gold_bot.config.Settings`):

1. D1 macro gate: last closed D1 close above SMA(sma_len) gives ``LONG ONLY``;
   below gives ``SHORT ONLY``. Counter-trend signals are never emitted.
2. H1 baseline and band: baseline is an EMA(baseline_len); the band is
   ``baseline +/- band_mult * ATR(atr_len)``. The baseline is an EMA, not a
   KAMA. This is a documented simplification (the spec allows an EMA blend).
3. H1 3-check breakout, closed bars only: close beyond the band, baseline slope
   over ``slope_lookback`` bars above ``min_slope_atr * ATR``, and distance from
   the baseline above ``min_dist_atr * ATR``. Shorts are the mirror image.
4. Split-entry ladder (guidance only): E1 50% at signal close, E2 25% at a
   ``e2_pull_atr`` pullback toward the baseline, E3 25% at ``e3_pull_atr``.
   The invalidation stop is ``stop_atr_mult * ATR`` from E1.
5. Staged take-profit: each TP that is hit trims ``trim_fraction`` of what is
   left (HOLD 100 -> 75 -> 56 -> 42). After TP3, an overheat reversion sets an
   alert, and an H1 close back through the entry exits the rest.

Indicators use Wilder smoothing for ATR and RSI. Bias uses only D1 bars that
closed before the H1 bar opened, so there is no look-ahead.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd

from .config import Settings

BIAS_LONG = "LONG ONLY"
BIAS_SHORT = "SHORT ONLY"
BIAS_FLAT = "NO BIAS"
BIAS_WARMUP = "WARMING UP"

FLAT = "FLAT"
LONG = "LONG"
SHORT = "SHORT"

TRIM_LEVELS = 3  # TP1..TP3; the staged trims stop after the last one.
LADDER_SHARES = (0.50, 0.25, 0.25)  # E1, E2, E3 share of the intended position.


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------
def ema(series: pd.Series, length: int) -> pd.Series:
    """Exponential moving average, NaN until ``length`` values exist."""
    return series.ewm(span=length, adjust=False, min_periods=length).mean()


def sma(series: pd.Series, length: int) -> pd.Series:
    """Simple moving average, NaN until ``length`` values exist."""
    return series.rolling(length, min_periods=length).mean()


def true_range(bars: pd.DataFrame) -> pd.Series:
    """True range of each bar, using the previous close (first bar uses high-low)."""
    prev_close = bars["close"].shift(1)
    ranges = pd.concat(
        [
            bars["high"] - bars["low"],
            (bars["high"] - prev_close).abs(),
            (bars["low"] - prev_close).abs(),
        ],
        axis=1,
    )
    return ranges.max(axis=1)


def atr(bars: pd.DataFrame, length: int) -> pd.Series:
    """Average true range with Wilder smoothing."""
    return true_range(bars).ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()


def rsi(close: pd.Series, length: int) -> pd.Series:
    """Relative strength index with Wilder smoothing (0-100)."""
    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()
    loss = (-delta).clip(lower=0.0).ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()
    rs = gain / loss
    value = 100.0 - 100.0 / (1.0 + rs)
    value = value.where(loss != 0, 100.0)
    value = value.where(~((loss == 0) & (gain == 0)), 50.0)
    return value.where(gain.notna())


def bollinger(close: pd.Series, length: int, mult: float) -> tuple[pd.Series, pd.Series]:
    """Upper and lower Bollinger bands (population standard deviation)."""
    mid = sma(close, length)
    deviation = close.rolling(length, min_periods=length).std(ddof=0)
    return mid + mult * deviation, mid - mult * deviation


# ---------------------------------------------------------------------------
# D1 macro bias
# ---------------------------------------------------------------------------
def d1_bias_frame(d1: pd.DataFrame, cfg: Settings) -> pd.DataFrame:
    """Closed D1 bars with SMA, bias label, and ``avail`` (when the bar is complete).

    ``avail`` is ``open + 1 day``. An H1 bar may only use a D1 bar whose
    ``avail`` is at or before the H1 bar's open.
    """
    out = d1[["time", "close"]].copy().reset_index(drop=True)
    out["sma"] = sma(out["close"], cfg.sma_len)
    bias = np.where(
        out["sma"].isna(),
        BIAS_WARMUP,
        np.where(out["close"] > out["sma"], BIAS_LONG,
                 np.where(out["close"] < out["sma"], BIAS_SHORT, BIAS_FLAT)),
    )
    out["bias"] = bias
    out["avail"] = out["time"] + pd.Timedelta(days=1)
    return out


def current_bias(d1: pd.DataFrame, cfg: Settings) -> tuple[str, float | None, float | None]:
    """Bias from the last closed D1 bar: ``(bias, last_close, sma)``."""
    if d1.empty:
        return BIAS_WARMUP, None, None
    frame = d1_bias_frame(d1, cfg)
    last = frame.iloc[-1]
    sma_value = None if pd.isna(last["sma"]) else float(last["sma"])
    return str(last["bias"]), float(last["close"]), sma_value


# ---------------------------------------------------------------------------
# H1 frame: indicators, bias alignment, 3-check flags
# ---------------------------------------------------------------------------
def compute_h1(h1: pd.DataFrame, d1: pd.DataFrame, cfg: Settings) -> pd.DataFrame:
    """Add indicators, the aligned D1 bias, and the BUY/SELL flags to closed H1 bars."""
    bars = h1.sort_values("time").reset_index(drop=True)
    frame = bars[["time", "open", "high", "low", "close"]].copy()

    frame["baseline"] = ema(frame["close"], cfg.baseline_len)
    frame["atr"] = atr(frame, cfg.atr_len)
    frame["upper"] = frame["baseline"] + cfg.band_mult * frame["atr"]
    frame["lower"] = frame["baseline"] - cfg.band_mult * frame["atr"]
    frame["slope"] = frame["baseline"] - frame["baseline"].shift(cfg.slope_lookback)
    frame["dist"] = frame["close"] - frame["baseline"]
    frame["rsi"] = rsi(frame["close"], cfg.rsi_len)
    frame["bb_upper"], frame["bb_lower"] = bollinger(frame["close"], cfg.bb_len, cfg.bb_mult)

    if d1.empty:
        frame["bias"] = BIAS_WARMUP
    else:
        d1b = d1_bias_frame(d1, cfg)[["avail", "bias"]]
        aligned = pd.merge_asof(
            frame[["time"]],
            d1b,
            left_on="time",
            right_on="avail",
            direction="backward",
        )
        frame["bias"] = aligned["bias"].fillna(BIAS_WARMUP).to_numpy()

    band_gap = cfg.min_slope_atr * frame["atr"]
    dist_gap = cfg.min_dist_atr * frame["atr"]
    long_bias = frame["bias"].eq(BIAS_LONG)
    short_bias = frame["bias"].eq(BIAS_SHORT)
    frame["long_ok"] = (
        long_bias
        & (frame["close"] > frame["upper"])
        & (frame["slope"] > band_gap)
        & (frame["dist"] > dist_gap)
    ).fillna(False).astype(bool)
    frame["short_ok"] = (
        short_bias
        & (frame["close"] < frame["lower"])
        & (frame["slope"] < -band_gap)
        & (frame["dist"] < -dist_gap)
    ).fillna(False).astype(bool)

    for column in ("close", "rsi", "bb_upper", "bb_lower"):
        frame[f"prev_{column}"] = frame[column].shift(1)
    return frame


# ---------------------------------------------------------------------------
# Plan levels and position state machine
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Plan:
    """Reference levels for a split entry, the stop, and staged targets."""

    side: str
    e1: float
    e2: float
    e3: float
    stop: float
    tps: tuple[float, ...]
    atr: float
    shares: tuple[float, float, float] = LADDER_SHARES


def make_plan(side: str, close: float, atr_value: float, cfg: Settings) -> Plan:
    """Compute E1/E2/E3, the stop, and TPs for a ``LONG`` or ``SHORT`` entry."""
    sign = 1.0 if side == LONG else -1.0
    return Plan(
        side=side,
        e1=close,
        e2=close - sign * cfg.e2_pull_atr * atr_value,
        e3=close - sign * cfg.e3_pull_atr * atr_value,
        stop=close - sign * cfg.stop_atr_mult * atr_value,
        tps=tuple(close + sign * mult * atr_value for mult in cfg.tp_atr_mults),
        atr=atr_value,
    )


@dataclass(frozen=True)
class Event:
    """Something that happened on a bar: OPEN, TP1..TP3, ALERT, or EXIT.

    ``side`` is the position side while the event fired (``LONG``/``SHORT``), or
    an empty string when no position was open. The chart uses it only to place
    markers above or below the candle.
    """

    time: datetime
    kind: str
    detail: str
    side: str = ""


@dataclass(frozen=True)
class Position:
    """Replay state. ``side`` is FLAT, LONG, or SHORT. ``hold_pct`` starts at 100.

    ``tracked`` marks a position restored from persisted state. The display age
    guard never drops a tracked position; untracked replayed setups older than
    ``max_position_age_bars`` are still ignored.
    """

    side: str = FLAT
    entry: float = float("nan")
    plan: Plan | None = None
    tp_stage: int = 0
    hold_pct: float = 100.0
    opened_at: datetime | None = None
    tracked: bool = False

    @property
    def is_open(self) -> bool:
        return self.side != FLAT


def _open_position(row: dict[str, Any], side: str, cfg: Settings) -> Position:
    plan = make_plan(side, float(row["close"]), float(row["atr"]), cfg)
    return Position(side=side, entry=plan.e1, plan=plan, tp_stage=0,
                    hold_pct=100.0, opened_at=row["time"])


def _advance_targets(pos: Position, row: dict[str, Any], cfg: Settings,
                     events: list[Event]) -> Position:
    assert pos.plan is not None
    is_long = pos.side == LONG
    while pos.tp_stage < TRIM_LEVELS:
        target = pos.plan.tps[pos.tp_stage]
        hit = float(row["high"]) >= target if is_long else float(row["low"]) <= target
        if not hit:
            break
        stage = pos.tp_stage + 1
        hold = pos.hold_pct * (1.0 - cfg.trim_fraction)
        events.append(Event(row["time"], f"TP{stage}",
                            f"hit {target:.2f}, trim {cfg.trim_fraction:.0%}, hold {hold:.0f}%",
                            pos.side))
        pos = replace(pos, tp_stage=stage, hold_pct=hold)
    return pos


def _overheat(row: dict[str, Any], side: str, cfg: Settings) -> bool:
    """RSI leaving overbought/oversold, or close back inside the Bollinger band."""
    if side == LONG:
        rsi_exit = row["prev_rsi"] >= cfg.rsi_overbought and row["rsi"] < cfg.rsi_overbought
        band_exit = row["prev_close"] >= row["prev_bb_upper"] and row["close"] < row["bb_upper"]
    else:
        rsi_exit = row["prev_rsi"] <= cfg.rsi_oversold and row["rsi"] > cfg.rsi_oversold
        band_exit = row["prev_close"] <= row["prev_bb_lower"] and row["close"] > row["bb_lower"]
    return bool(rsi_exit or band_exit)


def step(pos: Position, row: dict[str, Any], cfg: Settings) -> tuple[Position, list[Event]]:
    """Advance the position by one closed H1 bar. Returns the new state and events.

    Order inside a bar: opposite signal, then stop, then TP trims, then (after
    TP3) break-even and overheat. A new entry is considered last. A stop and a
    TP on the same bar are both checked; the stop wins because it is the
    conservative assumption.
    """
    events: list[Event] = []
    long_sig = bool(row["long_ok"])
    short_sig = bool(row["short_ok"])
    if pos.is_open:
        is_long = pos.side == LONG
        assert pos.plan is not None
        opposite = short_sig if is_long else long_sig
        stop_hit = (float(row["low"]) <= pos.plan.stop) if is_long else (float(row["high"]) >= pos.plan.stop)
        if opposite:
            events.append(Event(row["time"], "EXIT", "opposite confirmed signal", pos.side))
            pos = Position()
        elif stop_hit:
            events.append(Event(row["time"], "EXIT", f"stop hit at {pos.plan.stop:.2f}",
                                pos.side))
            pos = Position()
        else:
            pos = _advance_targets(pos, row, cfg, events)
            if pos.is_open and pos.tp_stage >= TRIM_LEVELS:
                crossed_back = (float(row["close"]) < pos.entry) if is_long else (float(row["close"]) > pos.entry)
                if crossed_back:
                    events.append(Event(row["time"], "EXIT",
                                        f"break-even: H1 close back through entry {pos.entry:.2f}",
                                        pos.side))
                    pos = Position()
                elif _overheat(row, pos.side, cfg):
                    events.append(Event(row["time"], "ALERT",
                                        "overheat reversion: consider extra trim", pos.side))
    if not pos.is_open:
        if long_sig:
            pos = _open_position(row, LONG, cfg)
            events.append(Event(row["time"], "OPEN", f"BUY at {pos.entry:.2f}", LONG))
        elif short_sig:
            pos = _open_position(row, SHORT, cfg)
            events.append(Event(row["time"], "OPEN", f"SELL at {pos.entry:.2f}", SHORT))
    return pos, events


@dataclass(frozen=True)
class Replay:
    """Result of walking the position state over a window of closed H1 bars."""

    position: Position
    events: list[Event] = field(default_factory=list)
    last_bar_events: list[Event] = field(default_factory=list)


def replay(frame: pd.DataFrame, cfg: Settings,
           initial: Position | None = None) -> Replay:
    """Run :func:`step` over a :func:`compute_h1` frame, oldest first.

    When ``initial`` is given it replaces the starting ``Position()`` and bars
    at or before its ``opened_at`` are skipped (the entry bar is not re-stepped).
    """
    pos = initial if initial is not None else Position()
    all_events: list[Event] = []
    last_events: list[Event] = []
    records = frame.to_dict("records")
    if initial is not None and initial.opened_at is not None:
        opened = pd.Timestamp(initial.opened_at)
        records = [row for row in records if pd.Timestamp(row["time"]) > opened]
    for index, row in enumerate(records):
        pos, events = step(pos, row, cfg)
        all_events.extend(events)
        if index == len(records) - 1:
            last_events = events
    return Replay(position=pos, events=all_events, last_bar_events=last_events)


# ---------------------------------------------------------------------------
# Guide: everything the dashboard needs, computed from closed bars
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Guide:
    """Dashboard-ready view. ``signal`` is BUY, SELL, HOLD, NO SETUP, or WARMING UP.

    ``events`` and ``frame`` exist for the read-only chart: they carry the same
    replay events and the same closed-bar indicator frame that produced the
    guide, so the browser can draw markers and band lines without recomputing
    anything. They never feed back into the signal.
    """

    status: str
    bias: str
    d1_close: float | None
    d1_sma: float | None
    bar_time: datetime | None
    close: float | None
    baseline: float | None
    upper: float | None
    lower: float | None
    atr: float | None
    rsi: float | None
    signal: str
    position: Position
    plan: Plan | None
    last_exit: Event | None
    last_events: list[Event] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    frame: pd.DataFrame | None = None


def evaluate(d1: pd.DataFrame, h1: pd.DataFrame, cfg: Settings,
             tracked: Position | None = None) -> Guide:
    """Compute the H1 guide from closed D1 and H1 bars.

    Returns WARMING UP when the bars are too short for the indicators. The
    signal is BUY/SELL only when it fires on the last closed H1 bar and opens a
    position on that bar. Otherwise it is HOLD while a position is open, or NO SETUP.

    ``tracked`` is a position restored from persisted state. It is replayed
    forward from its ``opened_at`` bar and is never dropped by the
    ``max_position_age_bars`` display guard; only untracked (replayed) setups
    are ignored when they are too old.
    """
    bias, d1_close, d1_sma = current_bias(d1, cfg)
    if h1.empty or bias == BIAS_WARMUP:
        return _empty_guide("WARMING UP: need more closed D1/H1 bars", bias, d1_close, d1_sma)

    frame = compute_h1(h1, d1, cfg)
    last = frame.iloc[-1]
    needed = ("baseline", "atr", "rsi", "bb_upper", "bb_lower", "slope")
    if any(pd.isna(last[name]) for name in needed):
        return _empty_guide("WARMING UP: need more closed H1 bars", bias, d1_close, d1_sma)

    initial = tracked if tracked is not None and tracked.is_open else None
    result = replay(frame, cfg, initial=initial)
    bar_time = pd.Timestamp(last["time"])
    # Age is counted in H1 *bars*, not wall-clock hours: a Friday-evening
    # setup is only a few bars old on Monday morning, but ~52 hours old on
    # the clock. Measuring hours would silently drop every still-open Friday
    # plan after a weekend/holiday gap (and each exit reason with it).
    index_of = {pd.Timestamp(when): i for i, when in enumerate(frame["time"])}
    last_index = len(frame) - 1

    def too_old(when: Any) -> bool:
        if when is None:
            return False
        stamp = pd.Timestamp(when)
        index = index_of.get(stamp)
        if index is None:
            # Outside the replayed frame (e.g. a tracked seed): fall back to
            # wall clock so the guard still applies.
            return bar_time - stamp > pd.Timedelta(hours=cfg.max_position_age_bars)
        return (last_index - index) > cfg.max_position_age_bars

    # An untracked position replayed from far back is not a live position. The
    # window holds about 25 days, so an old open setup must not show as HOLD.
    # Ignore it, and ignore exit reasons from the same stale period. A tracked
    # (persisted) position is the user's active trade and is always kept.
    note = ""
    position = result.position
    events = result.events
    if position.is_open and not position.tracked and too_old(position.opened_at):
        note = (f" | older {position.side} from {position.opened_at} ignored "
                f"(over {cfg.max_position_age_bars} H1 bars)")
        # The ignored setup is not a live plan, so its later trims and exits
        # must not be drawn on the chart either. Keep only what came *before*
        # it; everything at/after its open belongs to the ignored setup (it
        # never exited, so nothing newer can follow it in the replay).
        ignored_at = pd.Timestamp(position.opened_at)
        events = [e for e in events if pd.Timestamp(e.time) < ignored_at]
        position = Position()
    exits = [e for e in events if e.kind == "EXIT" and not too_old(e.time)]

    last_open = next((e for e in result.last_bar_events if e.kind == "OPEN"), None)
    if last_open is not None:
        signal = "BUY" if result.position.side == LONG else "SELL"
    elif position.is_open:
        signal = "HOLD"
    else:
        signal = "NO SETUP"

    return Guide(
        status="OK" + note,
        bias=bias,
        d1_close=d1_close,
        d1_sma=d1_sma,
        bar_time=last["time"].to_pydatetime(),
        close=float(last["close"]),
        baseline=float(last["baseline"]),
        upper=float(last["upper"]),
        lower=float(last["lower"]),
        atr=float(last["atr"]),
        rsi=float(last["rsi"]),
        signal=signal,
        position=position,
        plan=position.plan,  # set while a fresh position is open, else None
        last_exit=exits[-1] if exits else None,
        last_events=result.last_bar_events,
        events=events,
        frame=frame,
    )


def _empty_guide(status: str, bias: str, d1_close: float | None, d1_sma: float | None) -> Guide:
    return Guide(
        status=status, bias=bias, d1_close=d1_close, d1_sma=d1_sma, bar_time=None,
        close=None, baseline=None, upper=None, lower=None, atr=None, rsi=None,
        signal="WARMING UP",
        position=Position(), plan=None, last_exit=None,
    )


# ---------------------------------------------------------------------------
# M1 / M5 micro context
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class MicroContext:
    """Short-term trend (close vs EMA) and ATR for one timeframe."""

    timeframe: str
    close: float | None
    ema: float | None
    trend: str
    atr: float | None


def micro_context(bars: pd.DataFrame, timeframe: str, cfg: Settings) -> MicroContext:
    """Trend and ATR from live bars (forming bar included). Display only."""
    if bars.empty:
        return MicroContext(timeframe, None, None, "n/a", None)
    close_series = bars["close"].astype(float)
    ema_series = ema(close_series, cfg.micro_ema_len)
    atr_series = atr(bars, cfg.micro_atr_len)
    close = float(close_series.iloc[-1])
    ema_value = None if pd.isna(ema_series.iloc[-1]) else float(ema_series.iloc[-1])
    atr_value = None if pd.isna(atr_series.iloc[-1]) else float(atr_series.iloc[-1])
    if ema_value is None:
        trend = "n/a"
    elif close > ema_value:
        trend = "UP"
    elif close < ema_value:
        trend = "DOWN"
    else:
        trend = "FLAT"
    return MicroContext(timeframe, close, ema_value, trend, atr_value)


def micro_trend_warning(bias: str, *contexts: MicroContext | None) -> str | None:
    """One-line warning when a micro trend opposes the D1 bias (display only).

    Returns ``None`` when nothing opposes the bias. The message names only the
    timeframes that conflict, so a single M1/M5 disagreement is not overstated.
    """
    opposed: list[tuple[str, str, str]] = []
    for ctx in contexts:
        if ctx is None or ctx.trend not in ("UP", "DOWN"):
            continue
        if bias == BIAS_SHORT and ctx.trend == "UP":
            opposed.append((ctx.timeframe, "UP", "upper band"))
        elif bias == BIAS_LONG and ctx.trend == "DOWN":
            opposed.append((ctx.timeframe, "DOWN", "lower band"))
    if not opposed:
        return None
    names = "/".join(item[0] for item in opposed)
    trend = opposed[0][1]
    band = opposed[0][2]
    side = "SHORT" if bias == BIAS_SHORT else "LONG"
    if trend == "UP":
        return f"{names} UP vs D1 {side} ONLY — watch for squeeze near {band}"
    return f"{names} DOWN vs D1 {side} ONLY — watch for pullback toward {band}"
