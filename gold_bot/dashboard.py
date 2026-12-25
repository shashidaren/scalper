"""Terminal dashboard: one read-only screen, refreshed on an interval.

Everything shown is derived from live MT5 data and closed bars. Nothing here
places, modifies, or closes an order. Times are stored in UTC and shown in
Malaysia time (MYT, UTC+8).
"""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TextIO

import pandas as pd

from .config import Settings
from .mt5_feed import MT5Error, MT5Feed, Tick
from .position_store import PositionStore
from .signals import Guide, MicroContext, Position, evaluate, micro_context, micro_trend_warning
from .timing import MARKET_OPEN_REMINDER, is_market_open

MYT = timezone(timedelta(hours=8))
DISCLAIMER = "Read-only guide. No orders are placed. Not financial advice."


@dataclass(frozen=True)
class Snapshot:
    """Everything one screen needs. ``error`` set means MT5 data was unavailable.

    ``chart_frame`` holds the closed candles actually drawn on the chart
    (``start_pos=1``) on ``cfg.chart_tf`` — by default ``H1``. ``chart_live``
    holds the forming candle on that same timeframe (``start_pos=0``) for the
    chart only. Neither is used to compute the signal, which always reads the
    closed H1 bars (``start_pos=1``) exactly as before.
    """

    now_utc: datetime
    symbol: str
    tick: Tick | None
    spread_points: float | None
    guide: Guide | None
    m1: MicroContext | None
    m5: MicroContext | None
    next_h1_close_utc: datetime
    error: str | None = None
    point: float | None = None
    digits: int | None = None
    spread_value: float | None = None
    last_tick_age_sec: float | None = None
    chart_frame: pd.DataFrame | None = None
    chart_live: pd.DataFrame | None = None
    # Closed bars (start_pos=1) on the configured London break timeframe for
    # the current UTC trading day. Display only: the Pre-London / Asian range
    # card reads them; no signal uses them. None when unavailable.
    london_bars: pd.DataFrame | None = None
    # Closed M1 bars (start_pos=1) for the current UTC day, fetched only
    # when the Asian Shadow Audit is enabled. Audit-only forward MFE/MAE
    # input; no signal reads it. None when unavailable or disabled.
    shadow_bars: pd.DataFrame | None = None


def next_h1_close(now_utc: datetime) -> datetime:
    """The next top-of-hour in UTC after ``now_utc``."""
    floored = now_utc.replace(minute=0, second=0, microsecond=0)
    return floored + timedelta(hours=1)


def _london_bar_count(cfg: Settings, now_utc: datetime) -> int:
    """Closed bars on the break timeframe that cover the current UTC day.

    The count runs from 00:00 UTC to ``now_utc`` plus a small margin; bars
    outside the day are filtered out later in :mod:`gold_bot.web_state`.
    """
    tf_minutes = 15 if cfg.london_break_tf == "M15" else 60
    day_start = now_utc.astimezone(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0)
    elapsed_minutes = max(0.0, (now_utc - day_start).total_seconds() / 60.0)
    return int(elapsed_minutes // tf_minutes) + 6


def build_snapshot(feed: MT5Feed, cfg: Settings, now_utc: datetime | None = None,
                   tracked: Position | None = None) -> Snapshot:
    """Read MT5 once and compute the guide. Raises :class:`MT5Error` on feed failure.

    ``tracked`` is a position restored from persisted state; it is replayed
    forward and exempt from the display age guard.
    """
    now = now_utc or datetime.now(timezone.utc)
    tick = feed.tick()
    info = feed.symbol_info()
    point = info.point
    spread_value = tick.ask - tick.bid
    spread = spread_value / point if point else None
    last_tick_age_sec = (now - tick.time_utc).total_seconds()
    d1 = feed.closed_bars("D1", cfg.d1_bars)
    h1 = feed.closed_bars("H1", cfg.h1_bars)
    guide = evaluate(d1, h1, cfg, tracked=tracked)
    m1 = micro_context(feed.live_bars("M1", cfg.m1_bars), "M1", cfg)
    m5 = micro_context(feed.live_bars("M5", cfg.m5_bars), "M5", cfg)
    # The chart is drawn on cfg.chart_tf (default H1). The signal stays on the
    # closed H1 bars above; only the candles we *look at* change timeframe.
    # When the chart timeframe IS H1 (the default) we reuse the frame already
    # read for the signal, so the default poll costs exactly what it did before.
    if cfg.chart_tf == "H1":
        chart_frame = h1.tail(int(cfg.chart_bars)).reset_index(drop=True)
    else:
        chart_frame = feed.closed_bars(cfg.chart_tf, cfg.chart_bars)
    chart_live = feed.live_bars(cfg.chart_tf, 2)
    # Pre-London / Asian range: closed bars only (start_pos=1). Optional
    # display data — any failure degrades to an UNAVAILABLE card instead of
    # breaking the snapshot.
    london_bars: pd.DataFrame | None = None
    if cfg.london_range_enabled:
        try:
            london_bars = feed.closed_bars(cfg.london_break_tf,
                                           _london_bar_count(cfg, now))
        except Exception:  # noqa: BLE001 — the range card must never kill the feed read
            london_bars = None
    # Asian Shadow Audit: closed M1 bars for the current UTC day (audit
    # only). Any failure degrades to None; the audit card then shows no
    # forward data instead of breaking the snapshot.
    shadow_bars: pd.DataFrame | None = None
    if cfg.asia_shadow_enabled:
        try:
            day_start = now.astimezone(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0)
            elapsed_minutes = int((now - day_start).total_seconds() // 60)
            shadow_bars = feed.closed_bars("M1", elapsed_minutes + 10)
        except Exception:  # noqa: BLE001 — the shadow feed must never kill the read
            shadow_bars = None
    return Snapshot(
        now_utc=now,
        symbol=cfg.symbol,
        tick=tick,
        spread_points=spread,
        guide=guide,
        m1=m1,
        m5=m5,
        next_h1_close_utc=next_h1_close(now),
        point=point,
        digits=info.digits,
        spread_value=spread_value,
        last_tick_age_sec=last_tick_age_sec,
        chart_frame=chart_frame,
        chart_live=chart_live,
        london_bars=london_bars,
        shadow_bars=shadow_bars,
    )


def error_snapshot(cfg: Settings, message: str, now_utc: datetime | None = None) -> Snapshot:
    """Snapshot shown when MT5 is not reachable. No stale or replay data is substituted."""
    now = now_utc or datetime.now(timezone.utc)
    return Snapshot(now_utc=now, symbol=cfg.symbol, tick=None, spread_points=None,
                    guide=None, m1=None, m5=None,
                    next_h1_close_utc=next_h1_close(now), error=message)


def _fmt_price(value: float | None) -> str:
    return "—" if value is None else f"{value:,.2f}"


def _fmt_myt(value: datetime | None) -> str:
    return "—" if value is None else value.astimezone(MYT).strftime("%Y-%m-%d %H:%M MYT")


def _countdown(target: datetime, now: datetime) -> str:
    seconds = max(0, int((target - now).total_seconds()))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:d}h {minutes:02d}m {sec:02d}s" if hours else f"{minutes:d}m {sec:02d}s"


def _micro_line(ctx: MicroContext | None) -> str:
    if ctx is None:
        return "—"
    ema_text = "—" if ctx.ema is None else f"{ctx.ema:,.2f}"
    atr_text = "—" if ctx.atr is None else f"{ctx.atr:,.2f}"
    return f"close {_fmt_price(ctx.close)}  EMA {ema_text}  trend {ctx.trend}  ATR {atr_text}"


def render(snapshot: Snapshot, cfg: Settings) -> str:
    """Build the full screen as text. Pure function, so it can be tested."""
    lines: list[str] = []
    add = lines.append
    add(f"GOLD TRADE GUIDE — {snapshot.symbol} — {DISCLAIMER}")
    add("=" * 78)

    now_text = _fmt_myt(snapshot.now_utc)
    if snapshot.error is not None:
        add(f"Time {now_text}")
        add(f"MT5: NOT CONNECTED — {snapshot.error}")
        add("Waiting for live MT5 data. No replay or CSV data is substituted.")
        return "\n".join(lines)

    tick = snapshot.tick
    assert tick is not None  # guaranteed when there is no error
    if snapshot.spread_points is None or snapshot.spread_value is None:
        spread = "—"
    else:
        spread = f"{snapshot.spread_points:.0f} pts / ${snapshot.spread_value:,.2f}"
    point_text = "—" if snapshot.point is None else f"{snapshot.point:g}"
    digits_text = "—" if snapshot.digits is None else str(snapshot.digits)
    add(f"Live {_fmt_price(tick.mid)}   bid {_fmt_price(tick.bid)} / ask {_fmt_price(tick.ask)}"
        f"   spread {spread}   point {point_text} (digits {digits_text})")
    if (snapshot.last_tick_age_sec is not None
            and snapshot.last_tick_age_sec > cfg.stale_feed_seconds):
        add(f"  STALE FEED — last tick {snapshot.last_tick_age_sec:.0f}s old "
            f"(limit {cfg.stale_feed_seconds:.0f}s). Quotes may be from a holiday/weekend session.")
    elif (snapshot.last_tick_age_sec is not None
            and snapshot.last_tick_age_sec < -cfg.stale_feed_seconds):
        add(f"  CLOCK SKEW — tick timestamp is {-snapshot.last_tick_age_sec:.0f}s in the future "
            f"(limit {cfg.stale_feed_seconds:.0f}s). Check MT5_SERVER_UTC_OFFSET_HOURS.")
    age_text = ("" if snapshot.last_tick_age_sec is None
                else f"   last tick {snapshot.last_tick_age_sec:.0f}s ago")
    add(f"Time {now_text}{age_text}   next H1 close in "
        f"{_countdown(snapshot.next_h1_close_utc, snapshot.now_utc)} "
        f"({_fmt_myt(snapshot.next_h1_close_utc)})")
    if is_market_open(snapshot.now_utc):
        add(MARKET_OPEN_REMINDER)
    add("")

    guide = snapshot.guide
    assert guide is not None
    add("MACRO & SIGNAL")
    if guide.d1_close is not None and guide.d1_sma is not None:
        add(f"  D1 bias    {guide.bias}   (D1 close {_fmt_price(guide.d1_close)} vs "
            f"SMA{cfg.sma_len} {_fmt_price(guide.d1_sma)})")
    else:
        add(f"  D1 bias    {guide.bias}")
    add(f"  H1 signal  {guide.signal}")
    hold = f"{guide.position.hold_pct:.0f}%" if guide.position.is_open else "—"
    position_label = guide.position.side + (" (persisted)" if guide.position.tracked else "")
    add(f"  HOLD %     {hold}   position {position_label}"
        + (f" @ {_fmt_price(guide.position.entry)}" if guide.position.is_open else ""))
    if guide.bar_time is not None:
        add(f"  H1 bar     {_fmt_myt(guide.bar_time)}   close {_fmt_price(guide.close)}"
            f"   baseline {_fmt_price(guide.baseline)}   ATR {_fmt_price(guide.atr)}"
            f"   RSI {'—' if guide.rsi is None else f'{guide.rsi:.0f}'}")
        add(f"  Band       {_fmt_price(guide.lower)} – {_fmt_price(guide.upper)}"
            f"   (baseline ± {cfg.band_mult} x ATR{cfg.atr_len})")
    add(f"  Status     {guide.status}")
    add("")

    add("PLAN LEVELS (guidance only, not order instructions)")
    plan = guide.plan
    if plan is None:
        add("  E1 / E2 / E3   —   no open plan")
        add("  Invalidation   —")
        add("  TP1 / TP2 / TP3   —")
    else:
        add(f"  E1 50%  {_fmt_price(plan.e1)}   E2 25%  {_fmt_price(plan.e2)}"
            f"   E3 25%  {_fmt_price(plan.e3)}")
        add(f"  Invalidation / stop  {_fmt_price(plan.stop)}   ({cfg.stop_atr_mult} x ATR from E1)")
        tps = guide.position.tp_stage
        marks = [("hit" if i < tps else "open") for i in range(len(plan.tps))]
        add("  " + "   ".join(f"TP{i + 1} {_fmt_price(v)} [{marks[i]}]"
                             for i, v in enumerate(plan.tps)))
    exit_text = "—"
    if guide.last_exit is not None:
        exit_text = f"{guide.last_exit.detail} ({_fmt_myt(guide.last_exit.time)})"
    add(f"  Exit reason  {exit_text}")
    add("")

    add("MICRO CONTEXT (live, display only)")
    add(f"  M1  {_micro_line(snapshot.m1)}")
    add(f"  M5  {_micro_line(snapshot.m5)}")
    conflict = micro_trend_warning(guide.bias, snapshot.m1, snapshot.m5)
    if conflict:
        add(f"  WARNING  {conflict}")
    add("")
    add("Spread and micro are for timing only; they do not change the H1 signal.")
    return "\n".join(lines)


class Monitor:
    """Owns the MT5 connection and keeps the latest snapshot.

    All MT5 calls happen in whichever thread calls :meth:`poll_once`. The web
    view runs :meth:`poll_once` in one background thread and only reads
    :attr:`latest` from request threads.
    """

    def __init__(self, cfg: Settings, feed: MT5Feed | None = None,
                 store: PositionStore | None = None) -> None:
        self.cfg = cfg
        self._feed = feed
        if store is None and cfg.persist_position:
            store = PositionStore(cfg.position_state_path)
        self._store = store
        self._lock = threading.Lock()
        self._latest: Snapshot | None = None

    def poll_once(self) -> Snapshot:
        """Read MT5 once, store and return the snapshot. Never raises.

        MT5 failures become an error snapshot (as before). Unexpected errors
        (a malformed rates array, a corrupt position file) also become an
        error snapshot: in ``--web`` mode this runs in the background reader
        thread, and an exception escaping there would kill the thread and
        freeze the dashboard on its last snapshot forever.
        """
        tracked = self._load_tracked()
        try:
            if self._feed is None:
                self._feed = MT5Feed(self.cfg)
            if not self._feed.connected:
                self._feed.connect()
            snapshot = build_snapshot(self._feed, self.cfg, tracked=tracked)
        except MT5Error as exc:
            if self._feed is not None:
                self._feed.shutdown()
            snapshot = error_snapshot(self.cfg, str(exc))
        except Exception as exc:  # noqa: BLE001 — one bad poll must not kill the reader
            snapshot = error_snapshot(
                self.cfg, f"unexpected error reading the MT5 feed: {exc}")
        self._save_tracked(snapshot)
        with self._lock:
            self._latest = snapshot
        return snapshot

    def _load_tracked(self) -> Position | None:
        """Restore the persisted position, or ``None`` when persistence is off."""
        if self._store is None:
            return None
        try:
            position = self._store.load()
        except Exception:  # noqa: BLE001 — a corrupt state file must not kill polling
            return None
        return position if position is not None and position.is_open else None

    def _save_tracked(self, snapshot: Snapshot) -> None:
        """Persist the open tracked position; clear it once the guide is FLAT."""
        if self._store is None or snapshot.guide is None:
            return
        # A too-short feed yields WARMING UP; keep the saved state until a real
        # guide can be computed.
        if snapshot.guide.status.startswith("WARMING UP"):
            return
        position = snapshot.guide.position
        try:
            if position.is_open:
                self._store.save(position)
            else:
                self._store.clear()
        except Exception:  # noqa: BLE001 — persistence is best-effort only
            pass

    @property
    def latest(self) -> Snapshot | None:
        with self._lock:
            return self._latest

    def close(self) -> None:
        if self._feed is not None:
            self._feed.shutdown()


def run(cfg: Settings, once: bool = False, out: TextIO | None = None,
        feed: MT5Feed | None = None) -> int:
    """Terminal mode: refresh the screen every ``cfg.poll_seconds`` until interrupted.

    MT5 problems show on the screen and are retried on the next refresh. ``once``
    prints one screen and returns. Returns 0 on a clean exit.
    """
    stream = out or sys.stdout
    is_tty = bool(getattr(stream, "isatty", lambda: False)())
    monitor = Monitor(cfg, feed)
    try:
        while True:
            snapshot = monitor.poll_once()
            text = render(snapshot, cfg)
            if is_tty and not once:
                stream.write("\033[2J\033[H")
            stream.write(text + "\n")
            stream.flush()
            if once:
                return 0
            time.sleep(cfg.poll_seconds)
    except KeyboardInterrupt:
        return 0
    finally:
        monitor.close()
        if is_tty and os.environ.get("TERM"):
            stream.write("\n")
