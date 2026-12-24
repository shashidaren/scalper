"""JSON payload for the read-only browser dashboard.

One function, :func:`build_state`, turns a :class:`gold_bot.dashboard.Snapshot`
into everything the page draws. It recomputes no signal: the bias, the H1
signal, the plan levels and the HOLD % ladder all come straight from
:mod:`gold_bot.signals`. What is added here is display scaffolding:

* the traffic-light entry window (clock, spread, feed age, news lock),
* session pills, the MYT clock and the countdown,
* the chart payload (closed H1 candles, the forming candle, band overlays,
  plan price lines, and markers built from the replay events of closed bars),
* card text and number formatting.

Nothing in this module can place, modify or close an order, and it imports no
order-sending function.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

from .config import Settings
from .dashboard import Snapshot
from .news_windows import NewsSchedule, NewsStatus
from .signals import LONG, SHORT, Plan, Position, micro_trend_warning
from .timing import (
    AVOID,
    TONE_AMBER,
    TONE_GREEN,
    TONE_RED,
    TONE_SLATE,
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
    stale = age is not None and age > cfg.stale_feed_seconds
    if age is None:
        state, label = "down", "NO DATA"
    elif stale:
        state, label = "stale", "STALE"
    else:
        state, label = "live", "LIVE"
    return {
        "tick_age_sec": _round(age, 1),
        "stale_after_sec": float(cfg.stale_feed_seconds),
        "state": state,
        "label": label,
        "text": "—" if age is None else f"{age:.0f}s old",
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
    """Chart markers derived only from closed H1 bars and replay events."""
    if guide is None or not guide.events:
        return []
    times = [int(pd.Timestamp(value).timestamp()) for value in frame["time"]]
    known = set(times)
    markers: list[dict[str, Any]] = []
    for event in guide.events:
        stamp = int(pd.Timestamp(event.time).timestamp())
        if stamp not in known:
            continue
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


def _chart_block(snapshot: Snapshot, cfg: Settings, digits: int) -> dict[str, Any]:
    guide = snapshot.guide
    frame = guide.frame if guide is not None else None
    empty = {
        "candles": [],
        "overlays": {"baseline": [], "upper": [], "lower": []},
        "live": None,
        "markers": [],
        "price_lines": [],
        "count": 0,
        "last_closed_myt": None,
        "digits": digits,
        "note": "Waiting for closed H1 bars (start_pos=1) from MT5.",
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

    overlays: dict[str, list[dict[str, Any]]] = {}
    for name in ("baseline", "upper", "lower"):
        series = window[name]
        overlays[name] = [
            {"time": times[i], "value": _round(series.iloc[i], digits + 3)}
            for i in range(len(times))
            if not pd.isna(series.iloc[i])
        ]

    live = None
    bars = snapshot.h1_live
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
    return {
        "candles": candles,
        "overlays": overlays,
        "live": live,
        "markers": _markers(guide, window),
        "price_lines": _price_lines(position, guide.plan if guide else None, cfg),
        "count": len(candles),
        "last_closed_myt": _myt(pd.Timestamp(window["time"].iloc[-1]).to_pydatetime(), "%a %H:%M"),
        "live_myt": None if live is None else _myt(
            datetime.fromtimestamp(live["time"], tz=timezone.utc), "%a %H:%M"),
        "digits": digits,
        "note": "",
    }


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


def _alerts_block(snapshot: Snapshot, cfg: Settings, now_utc: datetime) -> dict[str, Any]:
    # No live feed means no alarms: the page must not ring on stale replay data.
    items = [] if snapshot.error is not None else _alert_items(snapshot.guide, now_utc, cfg)
    return {
        "window_minutes": float(cfg.alert_window_minutes),
        "items": items,
    }


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------
def build_state(snapshot: Snapshot, cfg: Settings,
                news: NewsSchedule | None = None, *,
                now: datetime | None = None) -> dict[str, Any]:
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
        "chart": _chart_block(snapshot, cfg, digits),
        "micro": _micro_block(snapshot, guide, digits),
        "alerts": _alerts_block(snapshot, cfg, now_utc),
        "footer": _footer_block(snapshot, cfg, now_utc, schedule, session),
    }
