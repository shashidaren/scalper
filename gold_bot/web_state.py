"""JSON payload for the read-only browser dashboard.

One function, :func:`build_state`, turns a :class:`gold_bot.dashboard.Snapshot`
into everything the page draws. It recomputes no signal: the bias, the H1
signal, the plan levels and the HOLD % ladder all come straight from
:mod:`gold_bot.signals`. What is added here is display scaffolding:

* the traffic-light entry window (clock, spread, feed age, news lock),
* session pills, the MYT clock and the countdown,
* the chart payload (closed H1 candles, the forming candle, band overlays,
  plan price lines, and markers built from the replay events of closed bars),
* the Pre-London / Asian range card (box status, reference levels and
  deduplicated alarms from closed break-timeframe bars only),
* card text and number formatting.

Nothing in this module can place, modify or close an order, and it imports no
order-sending function.
"""

from __future__ import annotations

import bisect
import math
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

from .asia_shadow import (
    OUTCOME_FAILED,
    OUTCOME_PENDING,
    OUTCOME_SCRATCH_FLIP,
    OUTCOME_SUCCESS,
    SHADOW_BUY,
    SHADOW_SELL,
    AsiaShadowStore,
    asia_box,
    lock_moment,
    refresh_evaluations,
)
from .config import Settings, parse_hhmm
from .dashboard import Snapshot
from .news_windows import NewsSchedule, NewsStatus
from .signals import BIAS_LONG, BIAS_SHORT, LONG, SHORT, Plan, Position, micro_trend_warning
from .timing import (
    AVOID,
    TONE_AMBER,
    TONE_GREEN,
    TONE_RED,
    TONE_SLATE,
    MARKET_OPEN_REMINDER,
    EntryWindow,
    entry_window,
    session_info,
)

MYT = timezone(timedelta(hours=8))

DISCLAIMER = "Read-only guide. No orders are placed. Not financial advice."
STYLE_LINE = ("Style: Short-term Swing (H1 signal / D1 bias) · "
              "Typical hold: Hours to 3 days · Check: Only at H1 close")

# Chart colours (the page uses the same values for its legend).
COLOR_BUY = "#2dd4bf"
COLOR_SELL = "#f87171"
COLOR_TP = "#f5c542"
COLOR_SL = "#ef4444"
COLOR_EXIT = "#94a3b8"
COLOR_E1 = "#9ad1ff"
COLOR_E2 = "#7c8aa5"
COLOR_TP_OPEN = "#38d39f"
COLOR_TP_HIT = "#6f8f7f"

BIAS_TONE = {"LONG ONLY": TONE_GREEN, "SHORT ONLY": TONE_RED}
SIGNAL_TONE = {"BUY": TONE_GREEN, "SELL": TONE_RED, "HOLD": "blue",
               "NO SETUP": TONE_SLATE, "WARMING UP": TONE_AMBER}
TREND_TONE = {"UP": TONE_GREEN, "DOWN": TONE_RED, "FLAT": TONE_AMBER, "n/a": TONE_SLATE}

# Pre-London / Asian range statuses (display only).
LONDON_FORMING = "FORMING"
LONDON_LOCKED = "LOCKED_WAITING"
LONDON_BREAK_UP = "BREAK_UP"
LONDON_BREAK_DOWN = "BREAK_DOWN"
LONDON_UNAVAILABLE = "UNAVAILABLE"
LONDON_LOCKED_STATES = (LONDON_LOCKED, LONDON_BREAK_UP, LONDON_BREAK_DOWN)

# Alarm text, verbatim: the event_key and message pair is the contract the
# browser dedupe relies on, so it must not drift with wording.
LONDON_LOCK_MESSAGE = "Asian range locked — review pre-London plan & D1 alignment"
LONDON_TP1_MESSAGE = "TP1 hit — take 50% partial & move SL to ENTRY (exact BE) manually on MT5"
LONDON_TP3_MESSAGE = "TP3 hit — close position or leave small runner with trailed SL"
LONDON_HOLD_MESSAGE = "Runner active past TP3 — hold while trailing SL holds (read-only)"


def _london_break_message(direction: str) -> str:
    return f"London range break {direction} — verify D1 bias, spread & SL (read-only)"


# ---------------------------------------------------------------------------
# small formatting helpers
# ---------------------------------------------------------------------------
def _finite(value: float | None) -> float | None:
    """Drop NaN/inf: the JSON must never carry one (the page would show ``NaN``)."""
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _round(value: float | None, digits: int = 5) -> float | None:
    number = _finite(value)
    return None if number is None else round(number, digits)


def _iso(when: datetime | None) -> str | None:
    return None if when is None else when.astimezone(timezone.utc).isoformat()


def _epoch(when: datetime | None) -> int | None:
    return None if when is None else int(when.timestamp())


def _myt(when: datetime | None, fmt: str = "%Y-%m-%d %H:%M:%S") -> str | None:
    return None if when is None else when.astimezone(MYT).strftime(fmt)


def _price(value: float | None, digits: int = 2) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:,.{digits}f}"


def _distance(value: float | None, reference: float | None) -> float | None:
    """Signed distance from ``reference`` to ``value`` (positive = above)."""
    left, right = _finite(value), _finite(reference)
    if left is None or right is None:
        return None
    return round(left - right, 5)


def _countdown(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {sec:02d}s"
    return f"{minutes}m {sec:02d}s"


def _hold_ladder(cfg: Settings) -> list[float]:
    """HOLD % after each staged trim: 100 -> 75 -> 56 -> 42, then 0."""
    values = [100.0]
    for _ in range(3):
        values.append(values[-1] * (1.0 - cfg.trim_fraction))
    return values + [0.0]


# ---------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------
def _clock_block(snapshot: Snapshot, cfg: Settings, now_utc: datetime) -> dict[str, Any]:
    next_close = snapshot.next_h1_close_utc
    seconds_to_close = max(0.0, (next_close - now_utc).total_seconds())
    elapsed = max(0.0, 3600.0 - seconds_to_close)
    return {
        "now_utc": _iso(now_utc),
        "now_myt": _myt(now_utc),
        "now_myt_time": _myt(now_utc, "%H:%M:%S"),
        "now_epoch": _epoch(now_utc),
        "next_h1_close_utc": _iso(next_close),
        "next_h1_close_myt": _myt(next_close, "%H:%M"),
        "seconds_to_close": round(seconds_to_close, 1),
        "seconds_since_close": round(elapsed, 1),
        "countdown": _countdown(seconds_to_close),
        "candle_progress": round(min(1.0, elapsed / 3600.0), 4),
        "refresh_seconds": max(2.0, min(5.0, float(cfg.poll_seconds))),
    }


def _price_block(snapshot: Snapshot, digits: int) -> dict[str, Any]:
    tick = snapshot.tick
    mid = tick.mid if tick is not None else None
    return {
        "mid": _round(mid, digits + 3),
        "bid": _round(tick.bid if tick else None, digits + 3),
        "ask": _round(tick.ask if tick else None, digits + 3),
        "digits": digits,
        "point": _round(snapshot.point, 8),
        "text": _price(mid, digits),
        "bid_text": _price(tick.bid if tick else None, digits),
        "ask_text": _price(tick.ask if tick else None, digits),
    }


def _spread_block(snapshot: Snapshot, cfg: Settings, digits: int) -> dict[str, Any]:
    points = snapshot.spread_points
    usd = snapshot.spread_value
    limit_points = float(cfg.max_spread_points)
    limit_usd = limit_points * snapshot.point if snapshot.point else None
    over = points is not None and points > limit_points
    near = points is not None and points > 0.8 * limit_points
    if points is None or usd is None:
        text = "—"
    else:
        text = f"{points:.0f} pts / ${usd:,.{min(digits, 2)}f}"
    return {
        "points": _round(points, 2),
        "usd": _round(usd, 4),
        "limit_points": limit_points,
        "limit_usd": _round(limit_usd, 4),
        "over_limit": bool(over),
        "tone": TONE_RED if over else (TONE_AMBER if near else TONE_SLATE),
        "text": text,
        "limit_text": (f"max {limit_points:.0f} pts"
                       + ("" if limit_usd is None else f" / ${limit_usd:,.2f}")),
    }


def _feed_block(snapshot: Snapshot, cfg: Settings) -> dict[str, Any]:
    age = snapshot.last_tick_age_sec
    # A tick timestamped well in the future (broker-clock offset wrong) is
    # just as unusable as an old one: without this it reads LIVE forever.
    stale = age is not None and (age > cfg.stale_feed_seconds
                                 or age < -cfg.stale_feed_seconds)
    if age is None:
        state, label = "down", "NO DATA"
    elif stale:
        state, label = "stale", "STALE"
    else:
        state, label = "live", "LIVE"
    if age is None:
        text = "—"
    elif age < 0:
        text = "tick in future"
    else:
        text = f"{age:.0f}s old"
    return {
        "tick_age_sec": _round(age, 1),
        "stale_after_sec": float(cfg.stale_feed_seconds),
        "state": state,
        "label": label,
        "text": text,
    }


def _news_block(schedule: NewsSchedule, status: NewsStatus,
                now_utc: datetime) -> dict[str, Any]:
    events = [
        {
            "time_utc": _iso(event.when_utc),
            "time_myt": _myt(event.when_utc, "%a %H:%M"),
            "minutes_away": round((event.when_utc - now_utc).total_seconds() / 60.0, 1),
            "title": event.title,
            "impact": event.impact,
        }
        for event in schedule.upcoming(now_utc)
    ]
    return {
        "state": status.state,
        "label": status.label,
        "detail": status.detail,
        "lock": status.is_lock,
        "minutes_to": _round(status.minutes_to, 1),
        "event": None if status.event is None else {
            "title": status.event.title,
            "time_myt": _myt(status.event.when_utc, "%a %H:%M"),
        },
        "source": schedule.source,
        "count": len(schedule.events),
        "error": schedule.error,
        "upcoming": events,
    }


def _action_block(position: Position, plan: Plan | None,
                  price: float | None) -> dict[str, Any]:
    if not position.is_open or plan is None:
        return {
            "position": "FLAT",
            "text": "NO ACTIVE PLAN — Wait for H1 close",
            "tone": TONE_SLATE,
        }
    stage = max(0, min(position.tp_stage, len(plan.tps)))
    hit = f"TP{stage} Hit" if stage else "No TP hit yet"
    hold = f"HOLD {position.hold_pct:.0f}%"
    stop = f"SL: {_price(plan.stop)}"
    if stage < len(plan.tps):
        target = plan.tps[stage]
        away = _distance(target, price)
        away_text = "" if away is None else f" (${abs(away):,.2f} away)"
        text = f"{hold} ({hit}) · Next TP{stage + 1}: {_price(target)}{away_text} · {stop}"
    else:
        text = (f"{hold} ({hit}) · All TPs done — exit on H1 close back through "
                f"E1 {_price(plan.e1)} · {stop}")
    return {
        "position": position.side,
        "text": text,
        "tone": TONE_GREEN if position.side == LONG else TONE_RED,
    }


def _macro_block(snapshot: Snapshot, digits: int) -> dict[str, Any]:
    guide = snapshot.guide
    block: dict[str, Any] = {
        "bias": "—",
        "bias_tone": TONE_SLATE,
        "signal": "—",
        "signal_tone": TONE_SLATE,
        "status": "no data",
        "metrics": [],
        "band": None,
    }
    if guide is None:
        return block
    block["bias"] = guide.bias
    block["bias_tone"] = BIAS_TONE.get(guide.bias, TONE_SLATE)
    block["signal"] = guide.signal
    block["signal_tone"] = SIGNAL_TONE.get(guide.signal, TONE_SLATE)
    block["status"] = guide.status
    block["metrics"] = [
        {"label": "Close", "text": _price(guide.close, digits)},
        {"label": "Baseline", "text": _price(guide.baseline, digits)},
        {"label": "ATR", "text": _price(guide.atr, digits)},
        {"label": "RSI", "text": "—" if _finite(guide.rsi) is None else f"{guide.rsi:.0f}"},
    ]
    if guide.lower is not None and guide.upper is not None and guide.close is not None:
        span = guide.upper - guide.lower
        raw = 0.5 if span <= 0 else (guide.close - guide.lower) / span
        zone = ("above" if guide.close > guide.upper
                else "below" if guide.close < guide.lower else "inside")
        block["band"] = {
            "lower": _round(guide.lower, digits),
            "baseline": _round(guide.baseline, digits),
            "upper": _round(guide.upper, digits),
            "close": _round(guide.close, digits),
            "position": round(max(0.0, min(1.0, raw)), 4),
            "raw_position": round(raw, 4),
            "zone": zone,
            "text": {
                "lower": _price(guide.lower, digits),
                "baseline": _price(guide.baseline, digits),
                "upper": _price(guide.upper, digits),
                "close": _price(guide.close, digits),
            },
            "zone_text": {
                "above": "Close is above the upper band",
                "below": "Close is below the lower band",
                "inside": "Close is inside the band",
            }[zone],
        }
    return block


def _plan_rows(plan: Plan, price: float | None, cfg: Settings) -> list[dict[str, Any]]:
    shares = plan.shares
    rows = [
        {
            "label": "E1",
            "share": f"{shares[0]:.0%}",
            "price": _round(plan.e1, 5),
            "text": _price(plan.e1),
            "distance": _distance(plan.e1, price),
            "note": "signal close",
            "tone": "entry",
        },
        {
            "label": "E2",
            "share": f"{shares[1]:.0%}",
            "price": _round(plan.e2, 5),
            "text": _price(plan.e2),
            "distance": _distance(plan.e2, price),
            "note": f"{cfg.e2_pull_atr:g} × ATR pullback",
            "tone": "entry-soft",
        },
        {
            "label": "E3",
            "share": f"{shares[2]:.0%}",
            "price": _round(plan.e3, 5),
            "text": _price(plan.e3),
            "distance": _distance(plan.e3, price),
            "note": f"{cfg.e3_pull_atr:g} × ATR pullback",
            "tone": "entry-soft",
        },
        {
            "label": "Invalidation",
            "share": "",
            "price": _round(plan.stop, 5),
            "text": _price(plan.stop),
            "distance": _distance(plan.stop, price),
            "note": f"{cfg.stop_atr_mult:g} × ATR from E1",
            "tone": "stop",
        },
    ]
    return rows


def _plan_block(position: Position, plan: Plan | None, price: float | None,
                guide_exit: dict[str, Any] | None, cfg: Settings) -> dict[str, Any]:
    ladder = _hold_ladder(cfg)
    active = bool(position.is_open and plan is not None)
    hold_pct = float(position.hold_pct) if active else 0.0

    steps = []
    for value in ladder:
        if not active:
            state = "todo"
        elif value > hold_pct + 0.5:
            state = "passed"
        elif abs(value - hold_pct) <= 0.5:
            state = "current"
        else:
            state = "todo"
        steps.append({"label": f"{value:.0f}%", "value": round(value, 2), "state": state})

    block: dict[str, Any] = {
        "active": active,
        "side": position.side if active else "FLAT",
        "hold_pct": round(hold_pct, 1),
        "hold_steps": steps,
        "tp_stage": int(position.tp_stage) if active else 0,
        "levels": [],
        "tps": [],
        "stop": None,
        "entry": None,
        "exit": guide_exit,
        "empty_text": "No active plan — wait for H1 close",
        "opened_at_myt": _myt(position.opened_at, "%a %H:%M") if active else None,
        "tracked": bool(position.tracked) if active else False,
    }
    if not active or plan is None:
        return block

    block["entry"] = _round(plan.e1, 5)
    block["levels"] = _plan_rows(plan, price, cfg)
    block["stop"] = block["levels"][3]
    block["tps"] = [
        {
            "label": f"TP{i + 1}",
            "price": _round(target, 5),
            "text": _price(target),
            "distance": _distance(target, price),
            "hit": i < position.tp_stage,
            "keep_after": round(ladder[i + 1], 2),
            "detail": f"{cfg.tp_atr_mults[i]:g} × ATR",
            "tone": "hit" if i < position.tp_stage else "open",
        }
        for i, target in enumerate(plan.tps)
    ]
    return block


def _markers(guide: Any, frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Chart markers derived only from closed H1 bars and replay events.

    Each event snaps to the chart candle that *covers* it (the last candle
    opening at or before the event, provided the event falls inside that
    candle's step). On H1/M5/M1 charts the event's H1 bar opens exactly on a
    candle, so nothing moves; on a D1 chart an intra-day H1 event now lands
    on its day candle instead of vanishing.
    """
    if guide is None or not guide.events:
        return []
    times = sorted(int(pd.Timestamp(value).timestamp()) for value in frame["time"])
    diffs = [b - a for a, b in zip(times, times[1:]) if b > a]
    step = min(diffs) if diffs else None
    markers: list[dict[str, Any]] = []
    for event in guide.events:
        stamp = int(pd.Timestamp(event.time).timestamp())
        index = bisect.bisect_right(times, stamp) - 1
        if index < 0:
            continue
        if step is not None and stamp - times[index] >= step:
            continue
        stamp = times[index]
        side = event.side
        is_long = side == LONG
        if event.kind == "OPEN":
            if not side:
                side = LONG if event.detail.upper().startswith("BUY") else "SHORT"
                is_long = side == LONG
            markers.append({
                "time": stamp,
                "position": "belowBar" if is_long else "aboveBar",
                "color": COLOR_BUY if is_long else COLOR_SELL,
                "shape": "arrowUp" if is_long else "arrowDown",
                "text": "BUY" if is_long else "SELL",
            })
        elif event.kind.startswith("TP"):
            markers.append({
                "time": stamp,
                "position": "aboveBar" if is_long else "belowBar",
                "color": COLOR_TP,
                "shape": "circle",
                "text": event.kind,
            })
        elif event.kind == "ALERT":
            markers.append({
                "time": stamp,
                "position": "aboveBar",
                "color": COLOR_TP,
                "shape": "circle",
                "text": "TRIM",
            })
        elif event.kind == "EXIT":
            stop_hit = "stop hit" in event.detail
            markers.append({
                "time": stamp,
                "position": "belowBar" if is_long else "aboveBar",
                "color": COLOR_SL if stop_hit else COLOR_EXIT,
                "shape": "square",
                "text": "SL" if stop_hit else "EXIT",
            })
    markers.sort(key=lambda marker: marker["time"])
    return markers


def _price_lines(position: Position, plan: Plan | None, cfg: Settings) -> list[dict[str, Any]]:
    if not position.is_open or plan is None:
        return []
    ladder = _hold_ladder(cfg)
    shares = plan.shares
    lines = [
        {"id": "e1", "price": _round(plan.e1, 5),
         "title": f"E1 · {shares[0]:.0%}", "color": COLOR_E1,
         "lineStyle": "solid", "lineWidth": 2, "dim": False},
        {"id": "e2", "price": _round(plan.e2, 5),
         "title": f"E2 · {shares[1]:.0%}", "color": COLOR_E2,
         "lineStyle": "dotted", "lineWidth": 1, "dim": True},
        {"id": "e3", "price": _round(plan.e3, 5),
         "title": f"E3 · {shares[2]:.0%}", "color": COLOR_E2,
         "lineStyle": "dotted", "lineWidth": 1, "dim": True},
        {"id": "sl", "price": _round(plan.stop, 5), "title": "SL / Invalidation",
         "color": COLOR_SL, "lineStyle": "dashed", "lineWidth": 2, "dim": False},
    ]
    for index, target in enumerate(plan.tps):
        hit = index < position.tp_stage
        if hit:
            title = f"TP{index + 1} [HIT]"
        else:
            title = (f"TP{index + 1} · Close {cfg.trim_fraction:.0%} "
                     f"(Keep {ladder[index + 1]:.0f}%)")
        lines.append({
            "id": f"tp{index + 1}",
            "price": _round(target, 5),
            "title": title,
            "color": COLOR_TP_HIT if hit else COLOR_TP_OPEN,
            "lineStyle": "dashed",
            "lineWidth": 1 if hit else 2,
            "dim": hit,
        })
    return lines


def _chart_block(snapshot: Snapshot, cfg: Settings, digits: int,
                 london: dict[str, Any]) -> dict[str, Any]:
    guide = snapshot.guide
    # The chart shows cfg.chart_tf candles (default H1). The H1 signal and its
    # band never move; we only change the candles we look at. When the chart
    # timeframe differs from H1, the H1 band is forward-filled onto the faster
    # candles so the same reference line is drawn against faster price action.
    frame = snapshot.chart_frame if snapshot.chart_frame is not None else (
        guide.frame if guide is not None else None)
    empty = {
        "candles": [],
        "overlays": {"baseline": [], "upper": [], "lower": []},
        "live": None,
        "markers": [],
        "price_lines": [],
        "count": 0,
        "last_closed_myt": None,
        "digits": digits,
        "tf": cfg.chart_tf,
        "span": None,
        "note": "Waiting for closed bars (start_pos=1) from MT5.",
    }
    if frame is None or frame.empty:
        return empty

    window = frame.tail(int(cfg.chart_bars)).reset_index(drop=True)
    times = [int(pd.Timestamp(value).timestamp()) for value in window["time"]]
    candles = [
        {
            "time": times[i],
            "open": _round(window["open"].iloc[i], digits + 3),
            "high": _round(window["high"].iloc[i], digits + 3),
            "low": _round(window["low"].iloc[i], digits + 3),
            "close": _round(window["close"].iloc[i], digits + 3),
        }
        for i in range(len(times))
    ]

    # Band overlays come from the H1 signal (guide.frame); when the chart
    # timeframe is faster, forward-fill the H1 band onto the chart candles.
    overlays = _band_overlays(guide, times, digits)

    live = None
    bars = snapshot.chart_live
    if bars is not None and not bars.empty:
        row = bars.iloc[-1]
        stamp = int(pd.Timestamp(row["time"]).timestamp())
        if stamp > times[-1]:
            live = {
                "time": stamp,
                "open": _round(row["open"], digits + 3),
                "high": _round(row["high"], digits + 3),
                "low": _round(row["low"], digits + 3),
                "close": _round(row["close"], digits + 3),
            }

    position = guide.position if guide is not None else Position()
    price_lines = _price_lines(position, guide.plan if guide else None, cfg)
    price_lines.extend(_london_price_lines(london))
    return {
        "candles": candles,
        "overlays": overlays,
        "live": live,
        "markers": _markers(guide, window),
        "price_lines": price_lines,
        "count": len(candles),
        "last_closed_myt": _myt(pd.Timestamp(window["time"].iloc[-1]).to_pydatetime(), "%a %H:%M"),
        "live_myt": None if live is None else _myt(
            datetime.fromtimestamp(live["time"], tz=timezone.utc), "%a %H:%M"),
        "digits": digits,
        "tf": cfg.chart_tf,
        "span": _chart_span(times),
        "note": "",
    }


def _chart_span(times: list[int]) -> str | None:
    """Human-readable wall-clock span covered by the drawn candles.

    ``GOLD_CHART_BARS`` counts candles, so switching to a faster timeframe
    shortens the history on screen (120 M1 candles is 2 hours, 120 M5 candles
    is 10 hours, 120 H1 candles is 5 days). Shown under the heading so the
    window being read is never ambiguous.
    """
    if len(times) < 2:
        return None
    seconds = int(times[-1]) - int(times[0])
    if seconds <= 0:
        return None
    minutes = seconds // 60
    days, rem = divmod(minutes, 1440)
    hours, mins = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {mins}m" if mins else f"{hours}h"
    return f"{mins}m"


def _band_overlays(guide: Any, times: list[int], digits: int) -> dict[str, list[dict[str, Any]]]:
    """Band overlays aligned to the chart candles.

    The baseline/upper/lower come from the H1 signal in ``guide.frame``. When
    the chart timeframe is faster than H1, each chart candle takes the band of
    the most recent closed H1 bar (stepwise forward-fill), so the same H1
    reference lines are drawn against faster price action. Returns empty lists
    when no band is available (e.g. warming up).
    """
    names = ("baseline", "upper", "lower")
    out: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
    if guide is None or guide.frame is None or guide.frame.empty or not times:
        return out
    fr = guide.frame
    mask = fr[["baseline", "upper", "lower"]].notna().all(axis=1)
    fr = fr.loc[mask, ["time"] + list(names)].sort_values("time")
    if fr.empty:
        return out
    band_idx = pd.DatetimeIndex(pd.to_datetime(fr["time"].dt.tz_convert(None).to_numpy(), utc=True))
    candle_idx = pd.DatetimeIndex(pd.to_datetime(list(times), unit="s", utc=True))
    for name in names:
        series = pd.Series(fr[name].values.astype("float64"), index=band_idx).sort_index()
        filled = series.reindex(series.index.union(candle_idx)).ffill().reindex(candle_idx)
        points = []
        for t, value in zip(times, filled.values):
            if pd.notna(value):
                points.append({"time": int(t), "value": _round(float(value), digits + 3)})
        out[name] = points
    return out


def _micro_block(snapshot: Snapshot, guide: Any, digits: int) -> dict[str, Any]:
    rows = []
    for ctx in (snapshot.m1, snapshot.m5):
        if ctx is None:
            rows.append({"tf": "—", "trend": "n/a", "tone": TONE_SLATE,
                         "ema": "—", "atr": "—", "close": "—"})
            continue
        rows.append({
            "tf": ctx.timeframe,
            "trend": ctx.trend,
            "tone": TREND_TONE.get(ctx.trend, TONE_SLATE),
            "ema": _price(ctx.ema, digits),
            "atr": _price(ctx.atr, digits),
            "close": _price(ctx.close, digits),
            "distance": _distance(ctx.close, ctx.ema),
        })
    warning = None
    if guide is not None:
        warning = micro_trend_warning(guide.bias, snapshot.m1, snapshot.m5)
    return {"rows": rows, "warning": warning}


def _footer_block(snapshot: Snapshot, cfg: Settings, now_utc: datetime,
                  schedule: NewsSchedule, session: Any) -> dict[str, Any]:
    guide = snapshot.guide
    status = "MT5 NOT CONNECTED" if snapshot.error else (guide.status if guide else "NO DATA")
    note = status.split(" | ", 1)[1] if " | " in status else ""
    lines: list[str] = []
    if guide is not None and guide.bar_time is not None:
        lines.append(f"Last closed H1 bar: {_myt(guide.bar_time, '%a %d %b %H:%M')} MYT")
    lines.append(f"Session: {session.name} · {session.detail}")
    if getattr(session, "open", False):
        lines.append(MARKET_OPEN_REMINDER)
    if schedule.error:
        lines.append(f"News windows ignored — {schedule.error}")
    elif schedule.events:
        lines.append(f"News windows: {len(schedule.events)} listed from {schedule.source}")
    lines.append(f"Page refresh: every {max(2.0, min(5.0, cfg.poll_seconds)):.0f}s · "
                 f"read {_myt(now_utc, '%H:%M:%S')} MYT")
    return {
        "status": status,
        "note": note,
        "lines": lines,
        "disclaimer": DISCLAIMER,
        "updated_myt": _myt(now_utc),
        "error": snapshot.error,
    }


# ---------------------------------------------------------------------------
# Pre-London / Asian range (read-only display module)
# ---------------------------------------------------------------------------
def _shift_myt(hhmm: str) -> str:
    """``"07:00"`` UTC becomes ``"15:00"`` MYT (UTC+8, no date part)."""
    hour, minute = parse_hhmm(hhmm)
    return f"{(hour + 8) % 24:02d}:{minute:02d}"


def build_london_range(bars: pd.DataFrame | None, cfg: Settings, now_utc: datetime,
                       *, digits: int = 2, bias: str = "", price: float | None = None,
                       feed_ok: bool = True) -> dict[str, Any]:
    """Compute the ``london_range`` block for ``/api/state``.

    Pure display maths on **closed** bars (``start_pos=1``, pulled for the
    current UTC trading day): nothing here can place, modify or close an
    order, and no H1/D1 signal value is read or changed.

    Status flow: ``FORMING`` while the clock is before
    ``ASIA_RANGE_END_UTC``; then ``LOCKED_WAITING`` until the first closed
    ``LONDON_BREAK_TF`` bar after the window closes outside the box, which
    becomes ``BREAK_UP`` / ``BREAK_DOWN``. ``UNAVAILABLE`` covers a disabled
    module, a missing or stale feed, and any day without bars.
    """
    now = now_utc.astimezone(timezone.utc)
    day = now.date()
    start_text = cfg.asia_range_start_utc
    end_text = cfg.asia_range_end_utc
    start_hour, start_minute = parse_hhmm(start_text)
    end_hour, end_minute = parse_hhmm(end_text)

    block: dict[str, Any] = {
        "enabled": bool(cfg.london_range_enabled),
        "date_utc": day.isoformat(),
        "window_utc": f"{start_text}-{end_text}",
        "window_myt": f"{_shift_myt(start_text)}-{_shift_myt(end_text)} MYT",
        "status": LONDON_UNAVAILABLE,
        "range_high": None,
        "range_low": None,
        "range_size": None,
        "break_bar_epoch": None,
        "buy_ref": None,
        "sell_ref": None,
        "runner_state": "NONE",
        "note": "",
    }

    def unavailable(note: str) -> dict[str, Any]:
        block["note"] = note
        return block

    if not cfg.london_range_enabled:
        return unavailable("Pre-London module disabled (GOLD_LONDON_RANGE_ENABLED=0)")
    if not feed_ok:
        return unavailable("no live MT5 feed (missing or stale ticks)")
    if bars is None or len(bars) == 0:
        return unavailable(f"MT5 returned no closed {cfg.london_break_tf} bars")

    frame = bars.copy()
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    day_start = pd.Timestamp(day, tz="UTC")
    day_bars = frame[(frame["time"] >= day_start)
                     & (frame["time"] < day_start + pd.Timedelta(days=1))]
    if day_bars.empty:
        return unavailable(f"no closed {cfg.london_break_tf} bars for this UTC day")

    window_start = day_start + pd.Timedelta(hours=start_hour, minutes=start_minute)
    window_end = day_start + pd.Timedelta(hours=end_hour, minutes=end_minute)
    box = day_bars[(day_bars["time"] >= window_start) & (day_bars["time"] < window_end)]
    if box.empty:
        return unavailable("no closed bars inside the Asian window yet")

    # The box is high/low of the window's closed bars; every price level is
    # derived from these two numbers only.
    range_high = round(float(box["high"].max()), int(digits))
    range_low = round(float(box["low"].min()), int(digits))
    range_size = range_high - range_low

    end_moment = datetime(day.year, day.month, day.day, end_hour, end_minute,
                          tzinfo=timezone.utc)
    direction: str | None = None
    break_epoch: int | None = None
    break_ts: pd.Timestamp | None = None
    if now < end_moment:
        status = LONDON_FORMING
        note = "Asian range still forming"
    else:
        status = LONDON_LOCKED
        note = "Asian range locked; waiting for a closed bar outside the box"
        # First *closed* bar (start_pos=1) opened at or after the window end:
        # the forming bar is never in this frame, so no live price can break.
        post = day_bars[day_bars["time"] >= window_end]
        for record in post.to_dict("records"):
            close = float(record["close"])
            if close > range_high:
                direction, status = "UP", LONDON_BREAK_UP
            elif close < range_low:
                direction, status = "DOWN", LONDON_BREAK_DOWN
            else:
                continue
            break_ts = pd.Timestamp(record["time"])
            break_epoch = int(break_ts.timestamp())
            note = (f"first closed {cfg.london_break_tf} bar after the window "
                    f"closed {direction.lower()} of the range")
            break

    # Reference levels: exact entry price as the BE mark, SL one buffer beyond
    # the range edge, TPs at the configured multiples of the range size.
    buffer = float(cfg.london_sl_buffer_price)
    buy_ref: dict[str, Any] = {
        "entry_trigger": range_high,
        "sl_ref": range_low - buffer,
        "be_level": range_high,
    }
    sell_ref: dict[str, Any] = {
        "entry_trigger": range_low,
        "sl_ref": range_high + buffer,
        "be_level": range_low,
    }
    for index, multiple in enumerate(cfg.london_tp_multiples, start=1):
        buy_ref[f"tp{index}"] = range_high + multiple * range_size
        sell_ref[f"tp{index}"] = range_low - multiple * range_size
    buy_ref["aligns_with_d1"] = bias == BIAS_LONG
    sell_ref["aligns_with_d1"] = bias == BIAS_SHORT

    # Runner state from the closed extremes after the break bar plus the live
    # mid, measured in the active break direction.
    runner_state = "NONE"
    if direction is not None and break_ts is not None:
        post_break = day_bars[day_bars["time"] >= break_ts]
        tp1 = buy_ref.get("tp1")
        tp3 = buy_ref.get("tp3")
        if direction == "DOWN":
            reach = float(post_break["low"].min())
            if price is not None:
                reach = min(reach, float(price))
            tp1 = sell_ref.get("tp1")
            tp3 = sell_ref.get("tp3")
        else:
            reach = float(post_break["high"].max())
            if price is not None:
                reach = max(reach, float(price))
        if tp1 is not None and tp3 is not None:
            if (direction == "UP" and reach >= tp3) or (direction == "DOWN" and reach <= tp3):
                past = reach > tp3 if direction == "UP" else reach < tp3
                runner_state = ("HOLD_PAST_TP3"
                                if past and cfg.london_runner_hold_enabled
                                else "TP3_HIT")
            elif (direction == "UP" and reach >= tp1) or (direction == "DOWN" and reach <= tp1):
                runner_state = "TP1_HIT"

    block.update({
        "status": status,
        "range_high": range_high,
        "range_low": range_low,
        "range_size": range_size,
        "break_bar_epoch": break_epoch,
        "buy_ref": buy_ref,
        "sell_ref": sell_ref,
        "runner_state": runner_state,
        "note": note,
    })
    return block


def _london_block(snapshot: Snapshot, cfg: Settings, now_utc: datetime) -> dict[str, Any]:
    """The ``london_range`` payload for one snapshot. Never raises."""
    age = snapshot.last_tick_age_sec
    feed_ok = (snapshot.error is None and age is not None
               and age <= cfg.stale_feed_seconds)
    tick = snapshot.tick
    guide = snapshot.guide
    try:
        return build_london_range(
            snapshot.london_bars, cfg, now_utc,
            digits=snapshot.digits if snapshot.digits is not None else 2,
            bias=guide.bias if guide is not None else "",
            price=tick.mid if tick is not None else None,
            feed_ok=feed_ok,
        )
    except Exception as exc:  # noqa: BLE001 — one card must never break /api/state
        block = build_london_range(None, cfg, now_utc)
        block["note"] = f"range unavailable: {exc}"
        return block


def _london_price_lines(london: dict[str, Any]) -> list[dict[str, Any]]:
    """Subtle dashed chart lines for the locked box (display only)."""
    if london.get("status") not in LONDON_LOCKED_STATES:
        return []
    high = london.get("range_high")
    low = london.get("range_low")
    if high is None or low is None:
        return []
    return [
        {"id": "lon_high", "price": high, "title": "Asia High", "color": COLOR_E2,
         "lineStyle": "dashed", "lineWidth": 1, "dim": True},
        {"id": "lon_low", "price": low, "title": "Asia Low", "color": COLOR_E2,
         "lineStyle": "dashed", "lineWidth": 1, "dim": True},
    ]


# ---------------------------------------------------------------------------
# browser alarms (display only)
# ---------------------------------------------------------------------------
# Each alert has a stable ``event_key`` built from the replay event's bar time,
# so the same event keeps the same key on every 2-5 s poll. The page stores
# the keys it has already raised in localStorage and never re-raises them.
# Levels: sig -> ACTION (double chime, with the placement reminder),
# tp -> ACTION (a manual partial trim is an action), hold -> INFO (single chime),
# sl -> CRITICAL (repeats until acknowledged).
# exit -> INFO and silent: a flip or break-even exit gets a toast and a badge
# in the summary, never a sound, so a manual position is flagged without noise.
ALERT_LEVEL = {"sig": "ACTION", "tp": "ACTION", "hold": "INFO", "sl": "CRITICAL",
               "exit": "INFO"}
SILENT_KINDS = frozenset({"exit"})


def _alert(kind: str, key: str, title: str, detail: str, when: pd.Timestamp) -> dict[str, Any]:
    return {
        "event_key": key,
        "kind": kind,
        "level": ALERT_LEVEL[kind],
        "sound": kind not in SILENT_KINDS,
        "title": title,
        "detail": detail,
        "time_utc": _iso(when.to_pydatetime()),
        "time_myt": _myt(when.to_pydatetime(), "%a %d %b %H:%M"),
        "epoch": int(when.timestamp()),
    }


def _alert_items(guide: Any, now_utc: datetime, cfg: Settings) -> list[dict[str, Any]]:
    """Alerts for the replay events inside the alert window. Pure: no state kept."""
    if guide is None or not guide.events:
        return []
    window_start = now_utc - timedelta(minutes=cfg.alert_window_minutes)
    ladder = _hold_ladder(cfg)
    items: list[dict[str, Any]] = []
    for event in guide.events:
        when = pd.Timestamp(event.time)
        if when.tzinfo is None:
            when = when.tz_localize("UTC")
        if when.to_pydatetime() < window_start:
            continue
        stamp = int(when.timestamp())
        if event.kind == "OPEN" and event.side in (LONG, SHORT):
            word = "BUY" if event.side == LONG else "SELL"
            items.append(_alert("sig", f"sig:{word}:{stamp}",
                                f"{word} signal on the closed H1 bar", event.detail, when))
        elif event.kind.startswith("TP") and event.kind[2:].isdigit():
            number = int(event.kind[2:])
            items.append(_alert("tp", f"tp:{stamp}:TP{number}",
                                f"TP{number} reached", event.detail, when))
            if number < len(ladder):
                items.append(_alert("hold", f"hold:{stamp}:{number}",
                                    f"Keep HOLD at {ladder[number]:.0f}%",
                                    f"TP{number} trim done", when))
        elif event.kind == "EXIT" and event.detail.startswith("stop hit"):
            items.append(_alert("sl", f"sl:{stamp}", "Stop hit: position closed",
                                event.detail, when))
        elif event.kind == "EXIT":
            if event.detail.startswith("opposite"):
                title = "Flip: opposite signal closes the position"
            elif event.detail.startswith("break-even"):
                title = "Break-even exit: H1 close back through entry"
            else:
                title = "Position closed"
            items.append(_alert("exit", f"exit:{stamp}", title, event.detail, when))
    return sorted(items, key=lambda item: (item["epoch"], item["event_key"]))


def _london_alert(kind: str, key: str, severity: str, message: str,
                  when: datetime, detail: str = "") -> dict[str, Any]:
    """One Pre-London alarm item: ``severity`` mirrors the frontend's level."""
    return {
        "event_key": key,
        "kind": kind,
        "level": severity,
        "severity": severity,
        "sound": True,
        "title": message,
        "message": message,
        "detail": detail,
        "time_utc": _iso(when),
        "time_myt": _myt(when, "%a %d %b %H:%M"),
        "epoch": int(when.timestamp()),
    }


def _london_alert_items(london: dict[str, Any], cfg: Settings) -> list[dict[str, Any]]:
    """State-based alarms for the Pre-London card.

    Every ``event_key`` is a pure function of the UTC date, the break
    direction and the break bar time, so 2-5 s polls return byte-identical
    items and the page's localStorage dedupe never re-rings them. Unlike the
    replay alarms these are not aged out by ``alert_window_minutes``: they
    describe the state of *today's* box, not a past event.
    """
    status = london.get("status")
    if status in (LONDON_FORMING, LONDON_UNAVAILABLE) or not london.get("enabled", True):
        return []
    date = str(london["date_utc"])
    items: list[dict[str, Any]] = []

    # Box locked: one key per UTC day, timestamped at the window end.
    end_hour, end_minute = parse_hhmm(cfg.asia_range_end_utc)
    lock_when = datetime(int(date[0:4]), int(date[5:7]), int(date[8:10]),
                         end_hour, end_minute, tzinfo=timezone.utc)
    items.append(_london_alert(
        "lon_lock", f"lon_lock:{date}", "INFO", LONDON_LOCK_MESSAGE, lock_when,
        detail=(f"Range {_price(london['range_low'])}–{_price(london['range_high'])}"
                f" · window {london['window_myt']}")))

    if status in (LONDON_BREAK_UP, LONDON_BREAK_DOWN):
        direction = "UP" if status == LONDON_BREAK_UP else "DOWN"
        epoch = int(london["break_bar_epoch"])
        when = datetime.fromtimestamp(epoch, tz=timezone.utc)
        tf = cfg.london_break_tf
        items.append(_london_alert(
            "lon_break", f"lon_break:{direction}:{epoch}", "ACTION",
            _london_break_message(direction), when,
            detail=(f"Closed {tf} bar {when.astimezone(MYT).strftime('%a %H:%M')} MYT"
                    f" · range {_price(london['range_low'])}–{_price(london['range_high'])}")))

        ref = (london["buy_ref"] if direction == "UP" else london["sell_ref"]) or {}
        runner = london.get("runner_state", "NONE")
        if runner != "NONE":
            items.append(_london_alert(
                "lon_tp1", f"lon_tp1:{direction}:{date}", "ACTION", LONDON_TP1_MESSAGE, when,
                detail=(f"TP1 {_price(ref.get('tp1'))} · move SL to ENTRY "
                        f"{_price(ref.get('be_level'))} manually (read-only)")))
        if runner in ("TP3_HIT", "HOLD_PAST_TP3"):
            items.append(_london_alert(
                "lon_tp3", f"lon_tp3:{direction}:{date}", "ACTION", LONDON_TP3_MESSAGE, when,
                detail=f"TP3 {_price(ref.get('tp3'))} · runner state {runner}"))
        if runner == "HOLD_PAST_TP3":
            items.append(_london_alert(
                "lon_hold", f"lon_hold:{direction}:{date}", "INFO", LONDON_HOLD_MESSAGE, when,
                detail=(f"Price past TP3 {_price(ref.get('tp3'))} — trailing SL "
                        "reminder (read-only)")))
    return sorted(items, key=lambda item: (item["epoch"], item["event_key"]))


def _alerts_block(snapshot: Snapshot, cfg: Settings, now_utc: datetime,
                  london: dict[str, Any]) -> dict[str, Any]:
    # No live feed means no alarms: the page must not ring on stale replay data.
    items = [] if snapshot.error is not None else _alert_items(snapshot.guide, now_utc, cfg)
    items.extend(_london_alert_items(london, cfg))
    items.sort(key=lambda item: (item["epoch"], item["event_key"]))
    return {
        "window_minutes": float(cfg.alert_window_minutes),
        "items": items,
    }


# ---------------------------------------------------------------------------
# Asian Shadow Audit (read-only shadow logging; separate muted alarms)
# ---------------------------------------------------------------------------
SHADOW_OUTCOME_TONE = {
    OUTCOME_SUCCESS: TONE_GREEN,
    OUTCOME_FAILED: TONE_RED,
    OUTCOME_SCRATCH_FLIP: TONE_AMBER,
    OUTCOME_PENDING: "blue",
}


def _shadow_public_row(row: dict[str, Any]) -> dict[str, Any]:
    """One audit row in the shape the card and ``/api/asia-shadow`` share."""
    outcome = str(row.get("outcome_tag") or OUTCOME_PENDING)
    return {
        "id": row.get("id"),
        "session_date_utc": row.get("session_date_utc"),
        "call_epoch": row.get("call_epoch"),
        "dedupe_key": (f"{row.get('session_date_utc')}:{row.get('call_epoch')}"
                       f":{row.get('side')}"),
        "logged_utc": row.get("logged_utc"),
        "logged_myt": row.get("logged_myt"),
        "side": row.get("side"),
        "entry_ref": _round(row.get("entry_ref")),
        "asia_high": _round(row.get("asia_high")),
        "asia_low": _round(row.get("asia_low")),
        "range_size": _round(row.get("range_size")),
        "spread_at_entry": _round(row.get("spread_at_entry"), 4),
        "d1_alignment": row.get("d1_alignment"),
        "mfe_pre_lock": _round(row.get("mfe_pre_lock")),
        "mae_pre_lock": _round(row.get("mae_pre_lock")),
        "hit_tp1_r": bool(row.get("hit_tp1_r")),
        "survived_lock": bool(row.get("survived_lock")),
        "london_break_dir": row.get("london_break_dir") or "PENDING",
        "outcome_tag": outcome,
        "outcome_tone": SHADOW_OUTCOME_TONE.get(outcome, TONE_SLATE),
        "notes": row.get("notes") or "",
    }


def _shadow_alert_items(rows: list[dict[str, Any]], cfg: Settings) -> list[dict[str, Any]]:
    """Muted shadow alarms — deliberately separate from London ``ACTION`` ones.

    Every item carries ``sound: False`` and ``level: INFO`` and lives under
    ``asia_shadow.alerts`` (never ``alerts.items``), so a shadow log/eval can
    never trigger the London execution chimes. Keys are pure functions of
    ``(session_date_utc, call_epoch, side)`` (plus the outcome for evals), so
    2-5 s polls return identical items and browser dedupe holds.
    """
    items: list[dict[str, Any]] = []
    for row in rows:
        date = str(row["session_date_utc"])
        epoch = int(row["call_epoch"])
        side = str(row["side"])
        when = datetime.fromtimestamp(epoch, tz=timezone.utc)
        base = f"asia_shadow_log:{date}:{epoch}:{side}"
        items.append({
            "event_key": base,
            "kind": "asia_shadow_log",
            "level": "INFO",
            "severity": "INFO",
            "sound": False,
            "title": f"Shadow call logged: {side} (read-only audit)",
            "message": f"Shadow call logged: {side} (read-only audit)",
            "detail": (f"Entry ref {_price(row.get('entry_ref'))} · "
                       f"range {_price(row.get('range_size'))} · audit to "
                       f"{cfg.asia_shadow_lock_utc} UTC / {_shift_myt(cfg.asia_shadow_lock_utc)} MYT"),
            "time_utc": _iso(when),
            "time_myt": _myt(when, "%a %d %b %H:%M"),
            "epoch": epoch,
        })
        outcome = str(row.get("outcome_tag") or OUTCOME_PENDING)
        if outcome != OUTCOME_PENDING:
            lock_hour, lock_minute = parse_hhmm(cfg.asia_shadow_lock_utc)
            lock_when = datetime(int(date[0:4]), int(date[5:7]), int(date[8:10]),
                                 lock_hour, lock_minute, tzinfo=timezone.utc)
            items.append({
                "event_key": f"asia_shadow_eval:{date}:{epoch}:{side}:{outcome}",
                "kind": "asia_shadow_eval",
                "level": "INFO",
                "severity": "INFO",
                "sound": False,
                "title": f"Shadow audit {outcome}: {side}",
                "message": f"Shadow audit {outcome}: {side} (read-only)",
                "detail": (f"MFE {_price(row.get('mfe_pre_lock'))} · "
                           f"MAE {_price(row.get('mae_pre_lock'))} · "
                           f"London break {row.get('london_break_dir')}"),
                "time_utc": _iso(lock_when),
                "time_myt": _myt(lock_when, "%a %d %b %H:%M"),
                "epoch": int(lock_when.timestamp()),
            })
    return sorted(items, key=lambda item: (item["epoch"], item["event_key"]))


def build_asia_shadow(snapshot: Snapshot, cfg: Settings,
                      store: AsiaShadowStore | None,
                      now_utc: datetime | None = None) -> dict[str, Any]:
    """The ``asia_shadow`` block: today's audit rows, last 5, plus muted alerts.

    Refreshes today's PENDING rows from closed shadow bars + the live mid
    (idempotent across polls). Never raises: any store/feed problem
    degrades to an empty history with a note, exactly like the London card.
    """
    now = (now_utc or snapshot.now_utc).astimezone(timezone.utc)
    block: dict[str, Any] = {
        "enabled": bool(cfg.asia_shadow_enabled),
        "date_utc": now.date().isoformat(),
        "lock_utc": cfg.asia_shadow_lock_utc,
        "lock_myt": _shift_myt(cfg.asia_shadow_lock_utc),
        "status": "DISABLED",
        "active": None,
        "history": [],
        "alerts": [],
        "note": "",
    }
    if not cfg.asia_shadow_enabled:
        block["note"] = "Asian Shadow Audit disabled (GOLD_ASIA_SHADOW_ENABLED=0)"
        return block
    if store is None:
        block["status"] = "NO_CALL"
        block["note"] = "shadow store not attached to this view"
        return block
    tick = snapshot.tick
    # A stale tick (yesterday's last quote on a holiday feed) must not extend
    # the forward excursion: only a fresh live mid counts as observed now.
    age = getattr(snapshot, "last_tick_age_sec", None)
    live_mid = tick.mid if tick is not None else None
    if age is not None and (age > cfg.stale_feed_seconds
                            or age < -cfg.stale_feed_seconds):
        live_mid = None
    try:
        rows = refresh_evaluations(
            store, snapshot.shadow_bars, cfg, live_mid=live_mid, now=now)
    except Exception as exc:  # noqa: BLE001 — one card must never break /api/state
        block["status"] = "NO_CALL"
        block["note"] = f"shadow audit unavailable: {exc}"
        return block
    history = [_shadow_public_row(row) for row in rows[:5]]
    active = history[0] if history else None
    if active is None:
        status = "NO_CALL"
    elif active["outcome_tag"] == OUTCOME_PENDING:
        status = "TRACKING"
    else:
        status = str(active["outcome_tag"])
    block.update({
        "status": status,
        "active": active,
        "history": history,
        "alerts": _shadow_alert_items(rows, cfg),
        "note": ("tracking forward MFE/MAE to the "
                 f"{cfg.asia_shadow_lock_utc} UTC / {_shift_myt(cfg.asia_shadow_lock_utc)} MYT lock"
                 if active is not None else "no shadow call logged for this UTC day"),
    })
    return block


def record_shadow_call(snapshot: Snapshot, cfg: Settings, store: AsiaShadowStore,
                       side: str, entry_ref: float | None = None,
                       notes: str = "") -> tuple[dict[str, Any], bool, dict[str, Any]]:
    """Log one observed shadow call from the current snapshot. Read-only.

    ``entry_ref`` defaults to the live mid. The Asian box is read from
    closed shadow bars (``[00:00, lock)``), falling back to the London
    card's locked range when available. Returns ``(row, created, block)``
    with the row in public shape; re-posting the same deterministic key
    returns the existing row with ``created=False``.

    Raises ``ValueError`` for a call logged at/after the lock (its forward
    window ``[call, lock)`` is empty, so it could only ever produce a bogus
    audit) and for a default entry reference taken from a missing/stale
    tick (an explicit ``entry_ref`` is always accepted).
    """
    if side not in (SHADOW_BUY, SHADOW_SELL):
        raise ValueError(f"side must be BUY or SELL, got {side!r}")
    now = snapshot.now_utc.astimezone(timezone.utc)
    date = now.date().isoformat()
    lock_dt = lock_moment(date, cfg.asia_shadow_lock_utc)
    if now >= lock_dt:
        raise ValueError(
            f"shadow calls must be logged before the {cfg.asia_shadow_lock_utc} "
            f"UTC lock (now {now.strftime('%H:%M')} UTC)")
    tick = snapshot.tick
    if entry_ref is None:
        age = getattr(snapshot, "last_tick_age_sec", None)
        if tick is None or (age is not None
                            and (age > cfg.stale_feed_seconds
                                 or age < -cfg.stale_feed_seconds)):
            raise ValueError(
                "no live feed: pass entry_ref explicitly or wait for fresh ticks")
    entry = float(entry_ref) if entry_ref is not None else float(tick.mid)
    high, low = asia_box(snapshot.shadow_bars, date, cfg.asia_shadow_lock_utc)
    if high is None or low is None:
        london = _london_block(snapshot, cfg, now)
        if london.get("range_high") is not None and london.get("range_low") is not None:
            high, low = float(london["range_high"]), float(london["range_low"])
    range_size = (high - low) if (high is not None and low is not None) else None
    guide = snapshot.guide
    bias = guide.bias if guide is not None else ""
    if bias == "LONG ONLY":
        alignment = "ALIGNED" if side == SHADOW_BUY else "COUNTER"
    elif bias == "SHORT ONLY":
        alignment = "ALIGNED" if side == SHADOW_SELL else "COUNTER"
    else:
        alignment = "NEUTRAL"
    row, created = store.log_call(
        session_date_utc=date, call_epoch=int(now.timestamp()), side=side,
        entry_ref=round(entry, 5) if entry is not None else None,
        asia_high=high, asia_low=low,
        range_size=round(range_size, 5) if range_size is not None else None,
        spread_at_entry=(round(float(snapshot.spread_value), 4)
                         if snapshot.spread_value is not None else None),
        d1_alignment=alignment, logged_at=now, notes=(notes or "")[:500])
    block = build_asia_shadow(snapshot, cfg, store, now)
    return _shadow_public_row(row), created, block


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------
def build_state(snapshot: Snapshot, cfg: Settings,
                news: NewsSchedule | None = None, *,
                now: datetime | None = None,
                shadow_store: AsiaShadowStore | None = None) -> dict[str, Any]:
    """Build the whole ``/api/state`` payload for one snapshot."""
    schedule = news if news is not None else NewsSchedule.empty()
    now_utc = now or snapshot.now_utc
    guide = snapshot.guide
    position = guide.position if guide is not None else Position()
    plan = guide.plan if guide is not None else None
    digits = snapshot.digits if snapshot.digits is not None else 2

    session = session_info(now_utc)
    news_status = schedule.status(now_utc, red_minutes=cfg.news_red_minutes,
                                  amber_before_minutes=cfg.news_amber_before_minutes)
    if snapshot.error is not None:
        window = EntryWindow(
            key=AVOID,
            title="AVOID (no live data)",
            tone=TONE_RED,
            detail="MT5 is not connected, so there is nothing to check.",
            reasons=("no live data",),
        )
    else:
        window = entry_window(
            now_utc, snapshot.next_h1_close_utc, cfg,
            spread_points=snapshot.spread_points,
            tick_age_sec=snapshot.last_tick_age_sec,
            news_lock=news_status.is_lock,
            news_label=news_status.label,
            market_open=session.open,
        )

    price = snapshot.tick.mid if snapshot.tick is not None else None
    reference = price if price is not None else (guide.close if guide else None)
    exit_info = None
    if guide is not None and guide.last_exit is not None:
        exit_info = {
            "detail": guide.last_exit.detail,
            "kind": guide.last_exit.kind,
            "time_myt": _myt(guide.last_exit.time, "%a %d %b %H:%M"),
        }

    london = _london_block(snapshot, cfg, now_utc)
    try:
        shadow = build_asia_shadow(snapshot, cfg, shadow_store, now_utc)
    except Exception as exc:  # noqa: BLE001 — one card must never break /api/state
        shadow = {
            "enabled": bool(cfg.asia_shadow_enabled),
            "date_utc": now_utc.date().isoformat(),
            "lock_utc": cfg.asia_shadow_lock_utc,
            "lock_myt": _shift_myt(cfg.asia_shadow_lock_utc),
            "status": "NO_CALL" if cfg.asia_shadow_enabled else "DISABLED",
            "active": None,
            "history": [],
            "alerts": [],
            "note": f"shadow audit unavailable: {exc}",
        }

    return {
        "ok": snapshot.error is None,
        "error": snapshot.error,
        "symbol": snapshot.symbol,
        "generated": {
            "utc": _iso(now_utc),
            "myt": _myt(now_utc),
            "epoch": _epoch(now_utc),
        },
        "price": _price_block(snapshot, digits),
        "spread": _spread_block(snapshot, cfg, digits),
        "feed": _feed_block(snapshot, cfg),
        "clock": _clock_block(snapshot, cfg, now_utc),
        "session": {
            "name": session.name,
            "open": session.open,
            "detail": session.detail,
        },
        "news": _news_block(schedule, news_status, now_utc),
        "window": {
            "key": window.key,
            "title": window.title,
            "tone": window.tone,
            "detail": window.detail,
            "reasons": list(window.reasons),
        },
        "action": _action_block(position, plan, reference),
        "style_line": STYLE_LINE,
        "macro": _macro_block(snapshot, digits),
        "plan": _plan_block(position, plan, reference, exit_info, cfg),
        "london_range": london,
        "asia_shadow": shadow,
        "chart": _chart_block(snapshot, cfg, digits, london),
        "micro": _micro_block(snapshot, guide, digits),
        "alerts": _alerts_block(snapshot, cfg, now_utc, london),
        "footer": _footer_block(snapshot, cfg, now_utc, schedule, session),
    }
