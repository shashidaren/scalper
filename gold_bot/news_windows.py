"""Local high-impact news windows for the read-only guide.

The guide cannot read an economic calendar by itself, so news windows come from
a local list the owner maintains. Nothing here places or blocks an order: the
only effect is the ``NEWS LOCK`` badge and the ``AVOID`` entry-window label, so
the human reading the screen knows not to act around a release.

Two sources, both optional (no list means "no news windows"):

1. A JSON file (``GOLD_NEWS_WINDOWS_PATH``, default ``news_windows.json``)::

       {"events": [{"time_utc": "2026-12-25T13:30:00Z",
                    "title": "US CPI", "impact": "high"}]}

   A bare JSON list of ISO strings is also accepted.
2. ``GOLD_NEWS_WINDOWS_UTC``: comma separated ISO timestamps, for example
   ``2026-12-25T13:30Z,2026-12-26T15:00Z``. The environment wins over the file.

Times are parsed as UTC (a timestamp without an offset is read as UTC) and
shown in MYT by the dashboard. Windows around each event:

* red (hard lock, entry window becomes ``AVOID``) — within
  ``GOLD_NEWS_RED_MINUTES`` (default 15) before or after the event.
* amber (warning badge only) — up to ``GOLD_NEWS_AMBER_BEFORE_MINUTES``
  (default 60) before the event, down to the red edge.

Every event in the list is treated as a lock, so only list releases that really
matter for gold. A malformed list never stops the guide: the error is reported
next to the badge and the windows are ignored.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MYT = timezone(timedelta(hours=8))

STATE_NONE = "none"
STATE_AMBER = "amber"
STATE_RED = "red"

DEFAULT_TITLE = "high-impact news"


class NewsWindowError(ValueError):
    """The configured news list cannot be parsed."""


def parse_utc(text: str) -> datetime:
    """Parse an ISO timestamp to aware UTC. Naive input is taken as UTC."""
    raw = text.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise NewsWindowError(f"not an ISO timestamp: {text!r}") from exc
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc)


@dataclass(frozen=True)
class NewsEvent:
    """One scheduled high-impact release."""

    when_utc: datetime
    title: str = DEFAULT_TITLE
    impact: str = "high"


@dataclass(frozen=True)
class NewsStatus:
    """Window state at one instant.

    ``state`` is ``none``, ``amber`` or ``red``; ``minutes_to`` is negative once
    the event is in the past.
    """

    state: str = STATE_NONE
    label: str = ""
    detail: str = ""
    minutes_to: float | None = None
    event: NewsEvent | None = None

    @property
    def is_lock(self) -> bool:
        """True inside the red window (the only state that forces ``AVOID``)."""
        return self.state == STATE_RED


def parse_events(data: Any) -> tuple[NewsEvent, ...]:
    """Turn a JSON payload (``{"events": [...]}`` or a list) into events."""
    items = data.get("events") if isinstance(data, dict) else data
    if items is None:
        return ()
    if not isinstance(items, list):
        raise NewsWindowError("expected a list of events, or an object with an 'events' list")
    events: list[NewsEvent] = []
    for item in items:
        if isinstance(item, str):
            events.append(NewsEvent(parse_utc(item)))
            continue
        if not isinstance(item, dict):
            raise NewsWindowError(f"unsupported event entry: {item!r}")
        raw_time = item.get("time_utc") or item.get("time") or item.get("utc")
        if not raw_time:
            raise NewsWindowError(f"event without a time_utc field: {item!r}")
        title = str(item.get("title") or DEFAULT_TITLE).strip() or DEFAULT_TITLE
        impact = str(item.get("impact") or "high").strip().lower() or "high"
        events.append(NewsEvent(parse_utc(str(raw_time)), title, impact))
    return tuple(sorted(events, key=lambda event: event.when_utc))


def parse_time_list(text: str) -> tuple[NewsEvent, ...]:
    """Parse the comma separated ``GOLD_NEWS_WINDOWS_UTC`` form."""
    events = [NewsEvent(parse_utc(part)) for part in text.split(",") if part.strip()]
    return tuple(sorted(events, key=lambda event: event.when_utc))


@dataclass(frozen=True)
class NewsSchedule:
    """The loaded news list plus where it came from."""

    events: tuple[NewsEvent, ...] = ()
    source: str = "none"
    error: str | None = None

    @classmethod
    def empty(cls) -> "NewsSchedule":
        return cls()

    @classmethod
    def load(cls, path: Path | str = "news_windows.json", env_list: str = "") -> "NewsSchedule":
        """Load the windows from ``env_list`` when set, else from the JSON file.

        A missing file is not an error. A malformed file or list is reported in
        :attr:`error` and treated as "no windows".
        """
        if env_list.strip():
            try:
                return cls(parse_time_list(env_list), source="GOLD_NEWS_WINDOWS_UTC")
            except NewsWindowError as exc:
                return cls((), source="GOLD_NEWS_WINDOWS_UTC", error=str(exc))
        file_path = Path(path)
        if not file_path.is_file():
            return cls.empty()
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
            return cls(parse_events(data), source=str(file_path))
        except (OSError, json.JSONDecodeError, NewsWindowError) as exc:
            return cls((), source=str(file_path), error=str(exc))

    def status(self, now_utc: datetime, *, red_minutes: float = 15.0,
               amber_before_minutes: float = 60.0) -> NewsStatus:
        """Window state at ``now_utc``: red beats amber; the nearest event wins."""
        red = self._pick(now_utc, red_minutes)
        if red is not None:
            event, minutes = red
            return NewsStatus(STATE_RED, "NEWS LOCK", _describe(event, minutes, "lock"),
                              minutes, event)
        amber = self._pick(now_utc, amber_before_minutes, before_only=True,
                           skip_within=red_minutes)
        if amber is not None:
            event, minutes = amber
            label = f"NEWS IN {_minutes_label(minutes)}"
            return NewsStatus(STATE_AMBER, label, _describe(event, minutes, "warn"),
                              minutes, event)
        return NewsStatus()

    def upcoming(self, now_utc: datetime, limit: int = 3,
                 within_hours: float = 24.0) -> tuple[NewsEvent, ...]:
        """The next few events inside ``within_hours`` (including a live lock)."""
        horizon = now_utc + timedelta(hours=within_hours)
        return tuple(event for event in self.events
                     if now_utc - timedelta(minutes=15) <= event.when_utc <= horizon)[:limit]

    def _pick(self, now_utc: datetime, minutes: float, *, before_only: bool = False,
              skip_within: float = 0.0) -> tuple[NewsEvent, float] | None:
        """Nearest event inside ``minutes`` of ``now_utc`` (optionally before only)."""
        best: tuple[NewsEvent, float] | None = None
        for event in self.events:
            delta = (event.when_utc - now_utc).total_seconds() / 60.0
            inside = 0.0 <= delta <= minutes if before_only else abs(delta) <= minutes
            if not inside or (before_only and delta < skip_within):
                continue
            if best is None or abs(delta) < abs(best[1]):
                best = (event, delta)
        return best


def _minutes_label(minutes: float) -> str:
    total = int(round(abs(minutes)))
    if total >= 90:
        return f"{total // 60}h {total % 60:02d}m"
    return f"{total}m"


def _describe(event: NewsEvent, minutes: float, kind: str) -> str:
    event_myt = event.when_utc.astimezone(MYT).strftime("%H:%M MYT")
    if kind == "lock":
        when = "now" if abs(minutes) < 1 else (
            f"in {_minutes_label(minutes)}" if minutes > 0 else f"{_minutes_label(minutes)} ago")
        return f"{event.title} at {event_myt} ({when}) — no new entries"
    return f"{event.title} at {event_myt} (in {_minutes_label(minutes)})"


_CACHE: dict[tuple[str, float, str], NewsSchedule] = {}


def load_cached(path: Path | str = "news_windows.json", env_list: str = "") -> NewsSchedule:
    """Load a schedule, reusing the parse result until the file changes.

    The dashboard polls every few seconds, so re-parsing a small JSON file each
    time is wasteful. The cache key includes the file mtime and the env list, so
    editing the file (or the environment) is picked up on the next poll.
    """
    file_path = Path(path)
    try:
        stamp = file_path.stat().st_mtime if file_path.is_file() else 0.0
    except OSError:
        stamp = 0.0
    key = (str(file_path.resolve() if file_path.is_file() else file_path), stamp, env_list)
    cached = _CACHE.get(key)
    if cached is None:
        cached = NewsSchedule.load(file_path, env_list)
        _CACHE.clear()  # one live entry is enough; the file rarely changes
        _CACHE[key] = cached
    return cached


def load_from_settings(cfg: Any) -> NewsSchedule:
    """Load the schedule configured on :class:`gold_bot.config.Settings`."""
    env_list = cfg.news_windows_utc or os.environ.get("GOLD_NEWS_WINDOWS_UTC", "")
    return load_cached(cfg.news_windows_path, env_list)
