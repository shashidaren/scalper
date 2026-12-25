"""Timing labels for the browser guide: session, market hours, entry window.

Pure functions on aware UTC timestamps. Nothing here computes a signal, and
nothing here can place an order: the result is only the text and colour of the
"entry window" banner plus a session pill. The H1 rules stay in
:mod:`gold_bot.signals` and keep using closed bars only.

Session and market-hour boundaries are fixed approximations of a typical gold
session. They describe *when* the chart is worth checking, never *what* to do.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

MYT = timezone(timedelta(hours=8))

SESSION_ASIAN = "ASIAN"
SESSION_LONDON = "LONDON"
SESSION_OVERLAP = "LONDON-NY OVERLAP"
SESSION_NY_LATE = "NY LATE / ROLLOVER"
SESSION_CLOSED = "MARKET CLOSED"

READY = "READY"
WAIT = "WAIT"
AVOID = "AVOID"

TONE_GREEN = "green"
TONE_AMBER = "amber"
TONE_RED = "red"
TONE_SLATE = "slate"

# (first UTC hour, last UTC hour exclusive, session name). 22:00-24:00 rolls
# into Asia, so the Asian block is split around midnight.
_SESSIONS: tuple[tuple[int, int, str], ...] = (
    (0, 7, SESSION_ASIAN),
    (7, 12, SESSION_LONDON),
    (12, 16, SESSION_OVERLAP),
    (16, 22, SESSION_NY_LATE),
    (22, 24, SESSION_ASIAN),
)

# Shown in the dashboard footer and the terminal screen while the market
# is open: a standing prompt to work the CHANGELOG pending list
# (docs/dashboard.md §10) — see the "Pending" section at the top of
# CHANGELOG.md. Display only; it can never change a signal.
MARKET_OPEN_REMINDER = ("⏰ Reminder — market open: run through CHANGELOG.md "
                        "pending issues (docs/dashboard.md §10) before merging")

SESSION_NOTE = {
    SESSION_ASIAN: "Thin book, wider spreads; the H1 close still rules.",
    SESSION_LONDON: "Active London hours; spreads usually tighten.",
    SESSION_OVERLAP: "Deepest liquidity of the day; spreads usually tightest.",
    SESSION_NY_LATE: "Thinning book into the rollover; spreads can widen.",
    SESSION_CLOSED: "Weekend / market closed. The feed will read STALE by design.",
}


@dataclass(frozen=True)
class SessionInfo:
    """Which session a moment falls in, and whether the market is open."""

    name: str
    open: bool
    detail: str


# Fixed exchange holidays (COMEX/LBMA gold is closed all day UTC): Christmas
# Day and New Year's Day. Without this a weekday Christmas reads as a normal
# London/New York session; the stale-tick guard still forces AVOID on a dead
# feed, but the session pill and any fresh-quote feed would lie.
_FIXED_HOLIDAYS: frozenset[tuple[int, int]] = frozenset({(12, 25), (1, 1)})


def is_market_open(now_utc: datetime) -> bool:
    """Approximate market hours: Mon 00:00 - Fri 21:00 UTC, then Sun from 22:00.

    Christmas Day and New Year's Day are treated as closed all day.
    """
    moment = now_utc.astimezone(timezone.utc)
    if (moment.month, moment.day) in _FIXED_HOLIDAYS:
        return False
    weekday = moment.weekday()  # Monday is 0
    hour = moment.hour
    if weekday == 5:  # Saturday
        return False
    if weekday == 4:  # Friday
        return hour < 21
    if weekday == 6:  # Sunday
        return hour >= 22
    return True


def session_info(now_utc: datetime) -> SessionInfo:
    """Session name (UTC hour based) plus a one-line note."""
    moment = now_utc.astimezone(timezone.utc)
    if not is_market_open(moment):
        return SessionInfo(SESSION_CLOSED, False, SESSION_NOTE[SESSION_CLOSED])
    for first, last, name in _SESSIONS:
        if first <= moment.hour < last:
            return SessionInfo(name, True, SESSION_NOTE[name])
    return SessionInfo(SESSION_ASIAN, True, SESSION_NOTE[SESSION_ASIAN])


def seconds_since_h1_close(now_utc: datetime, next_h1_close_utc: datetime) -> float:
    """Seconds since the previous top-of-hour (0..3600)."""
    return max(0.0, 3600.0 - (next_h1_close_utc - now_utc).total_seconds())


@dataclass(frozen=True)
class EntryWindow:
    """The traffic-light label above the chart.

    ``key`` is ``READY``, ``WAIT`` or ``AVOID``; ``tone`` is the colour hint the
    page uses. ``reasons`` lists what forced ``AVOID``.
    """

    key: str
    title: str
    tone: str
    detail: str
    reasons: tuple[str, ...] = ()


def _countdown(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {sec:02d}s"
    return f"{minutes}m {sec:02d}s"


def entry_window(now_utc: datetime, next_h1_close_utc: datetime, cfg: Any, *,
                 spread_points: float | None, tick_age_sec: float | None,
                 news_lock: bool = False, news_label: str = "",
                 market_open: bool = True) -> EntryWindow:
    """Label the current moment as READY, WAIT or AVOID.

    Order matters: any blocking condition wins over the clock, then the first
    ``cfg.entry_window_seconds`` after an H1 close is READY, everything else is
    WAIT (mid-candle). Spread, staleness and news never change the signal.
    """
    seconds_to_close = max(0.0, (next_h1_close_utc - now_utc).total_seconds())
    since_close = seconds_since_h1_close(now_utc, next_h1_close_utc)

    reasons: list[str] = []
    if not market_open:
        reasons.append("market closed")
    if (spread_points is not None and cfg.max_spread_points > 0
            and spread_points > cfg.max_spread_points):
        reasons.append(f"high spread {spread_points:.0f} pts")
    if tick_age_sec is not None and tick_age_sec > cfg.stale_feed_seconds:
        reasons.append(f"stale feed {tick_age_sec:.0f}s")
    elif tick_age_sec is not None and tick_age_sec < -cfg.stale_feed_seconds:
        # A tick timestamped well in the future means the broker-clock offset
        # (or the host clock) is wrong; its "age" would otherwise read as
        # fresh forever and the window could show READY on garbage times.
        reasons.append(f"tick timestamp {-tick_age_sec:.0f}s in future (clock skew)")
    if news_lock:
        reasons.append("news lock" if not news_label else f"{news_label.lower()}")

    if reasons:
        return EntryWindow(
            key=AVOID,
            title=f"AVOID ({' / '.join(reasons)})",
            tone=TONE_RED,
            detail="Do not act on this candle. Wait for a clean H1 close with a normal spread.",
            reasons=tuple(reasons),
        )
    if since_close <= cfg.entry_window_seconds:
        return EntryWindow(
            key=READY,
            title="READY TO CHECK",
            tone=TONE_GREEN,
            detail="An H1 bar just closed — check the guide for a confirmed setup.",
        )
    return EntryWindow(
        key=WAIT,
        title="WAIT (mid-candle)",
        tone=TONE_AMBER,
        detail=f"Next H1 close in {_countdown(seconds_to_close)} — this candle is still forming.",
    )
