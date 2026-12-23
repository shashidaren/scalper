"""Asian / London / New York session windows and completed-session extremes.

`levels.py` answers a different question — regular-trading-hours *volume
profile* in New York time — and its history (CHANGELOG 2026-12-08) is a warning
against merging the two. This module is deliberately separate: it labels the
three cash sessions traders use for liquidity, and it only ever returns
**completed** session extremes.

Decisions written down so they can be argued with
-------------------------------------------------
* **Windows are wall-clock local time**, resolved through `zoneinfo`, never a
  fixed UTC offset, so US and EU daylight-saving changes are handled by the
  tz database (the MT5 EA's single-offset caveat does not apply here).
  Asia = 09:00–18:00 Tokyo, London = 08:00–17:00 London, NY =
  09:30–17:00 New York. NY matches `levels.RTH_OPEN`/`RTH_CLOSE` on purpose:
  two different "New York" definitions in one dashboard would be a trap.
* **Overlaps belong to both sessions.** 13:30–16:00 UTC is inside London *and*
  New York, so a bar in that window contributes to each session's high/low. The
  alternative (first match wins) silently hides the NY high.
* **A session level exists only once the session is complete.** A running
  session is reported separately under `developing` and must never be used to
  arm a setup: its extreme still moves.
* **The trading day rolls at 18:00 New York**, matching `levels.session_of`'s
  overnight labelling. Bars in the 17:00–18:00 ET halt belong to no trading day
  window; they are skipped rather than quietly folded in.
* Everything is read through an explicit `index`; later bars are never touched.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

SOURCE_TZ = timezone.utc
BAR_MINUTES = 5

# name -> (IANA zone, start minute of local day, end minute of local day)
SESSIONS: dict[str, tuple[str, int, int]] = {
    "asia": ("Asia/Tokyo", 9 * 60, 18 * 60),
    "london": ("Europe/London", 8 * 60, 17 * 60),
    "ny": ("America/New_York", 9 * 60 + 30, 17 * 60),
}
DAY_ZONE = "America/New_York"
DAY_START = 18 * 60        # 18:00 ET — gold's session resumes here
DAY_END = 17 * 60          # 17:00 ET — COMEX halt


def _utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


def _minutes(local: datetime) -> int:
    return local.hour * 60 + local.minute


def _window(zone_name: str, day: date, start_min: int, end_min: int
            ) -> tuple[datetime, datetime]:
    """UTC window for a local calendar day, DST-correct."""
    zone = ZoneInfo(zone_name)
    start = datetime.combine(day, time(start_min // 60, start_min % 60), tzinfo=zone)
    end = datetime.combine(day, time(end_min // 60, end_min % 60), tzinfo=zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def session_of(ts: datetime) -> str | None:
    """The session *driving* `ts`, else None.

    When London and New York overlap (13:30–16:00 UTC) the one that opened most
    recently wins (NY over London), because that is the session currently adding
    range. This is a scalar convenience only: `extremes()` counts an overlapping
    bar for **both** sessions, which is what the POI logic uses.
    """
    t = _utc(ts)
    for name in reversed(list(SESSIONS)):
        zone_name, start, end = SESSIONS[name]
        local = t.astimezone(ZoneInfo(zone_name))
        if start <= _minutes(local) < end:
            return name
    return None


def trading_day(ts: datetime) -> date:
    """Gold trading day (rolls at 18:00 New York)."""
    local = _utc(ts).astimezone(ZoneInfo(DAY_ZONE))
    day = local.date()
    return day + timedelta(days=1) if _minutes(local) >= DAY_START else day


def _day_window(day: date) -> tuple[datetime, datetime]:
    zone = ZoneInfo(DAY_ZONE)
    start = datetime.combine(day - timedelta(days=1), time(DAY_START // 60, 0), tzinfo=zone)
    end = datetime.combine(day, time(DAY_END // 60, 0), tzinfo=zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def extremes(bars: list[dict], index: int | None = None,
             bar_minutes: int = BAR_MINUTES) -> dict:
    """Completed session / prior-day extremes as of the close of bar `index`.

    Returns `{"ready", "reason", "sessions", "developing", "prior_day"}` where
    `sessions` holds the most recent **completed** window per session name.
    """
    if not bars:
        return {"ready": False, "reason": "Waiting for closed bars.",
                "sessions": {}, "developing": None, "prior_day": None}
    index = len(bars) - 1 if index is None else max(0, min(index, len(bars) - 1))
    rows = bars[:index + 1]
    last_end = _utc(rows[-1]["time"]) + timedelta(minutes=bar_minutes)

    sessions: dict[str, dict] = {}
    developing: dict | None = None
    for name, (zone_name, start, end) in SESSIONS.items():
        zone = ZoneInfo(zone_name)
        groups: dict[date, dict] = {}
        for bar in rows:
            local = _utc(bar["time"]).astimezone(zone)
            if not start <= _minutes(local) < end:
                continue
            bucket = groups.setdefault(local.date(), {"high": bar["high"],
                                                      "low": bar["low"], "bars": 0})
            bucket["high"] = max(bucket["high"], bar["high"])
            bucket["low"] = min(bucket["low"], bar["low"])
            bucket["bars"] += 1
        for day in sorted(groups, reverse=True):
            window_start, window_end = _window(zone_name, day, start, end)
            bucket = groups[day]
            if last_end >= window_end:
                sessions[name] = {
                    "name": name, "date": day.isoformat(),
                    "high": round(bucket["high"], 2), "low": round(bucket["low"], 2),
                    "bars": bucket["bars"],
                    "start": window_start.isoformat(), "end": window_end.isoformat(),
                }
                break
            # SESSIONS iterates asia -> london -> ny; overwriting matches
            # session_of() so NY takes precedence over London during overlap.
            developing = {"name": name, "date": day.isoformat(),
                          "high": round(bucket["high"], 2),
                          "low": round(bucket["low"], 2),
                          "bars": bucket["bars"], "complete": False}

    prior_day = None
    day_groups: dict[date, dict] = {}
    for bar in rows:
        stamp = _utc(bar["time"])
        bucket = day_groups.setdefault(trading_day(stamp), {"high": bar["high"],
                                                            "low": bar["low"], "bars": 0})
        bucket["high"] = max(bucket["high"], bar["high"])
        bucket["low"] = min(bucket["low"], bar["low"])
        bucket["bars"] += 1
    current_day = trading_day(_utc(rows[-1]["time"]))
    for day in sorted(day_groups, reverse=True):
        if day >= current_day:
            continue
        _, window_end = _day_window(day)
        if last_end >= window_end:
            bucket = day_groups[day]
            prior_day = {"date": day.isoformat(),
                         "high": round(bucket["high"], 2),
                         "low": round(bucket["low"], 2),
                         "bars": bucket["bars"]}
            break

    ready = bool(sessions or prior_day)
    reason = None if ready else ("No completed session or prior day yet; a running "
                                 "session extreme is not a usable level.")
    return {"ready": ready, "reason": reason, "sessions": sessions,
            "developing": developing, "prior_day": prior_day,
            "time": rows[-1]["time"].isoformat(), "index": index}


# ---------------------------------------------------------------------------
# Manual-guide (/simple) windows — MYT (UTC+8) wall-clock, DST-aware.
#
# The two windows the /simple tab calls ACTIVE, expressed the way a trader in
# Malaysia reads them, but resolved through the tz database like every window
# above so US/EU daylight saving never drifts them:
#
# * Asia Morning — 08:00–11:00 MYT year-round (Malaysia has no DST).
# * London–NY Overlap — 08:00–12:00 New York local (= 13:00–17:00 London).
#   The window itself does not shift with DST and MYT does not either, so it
#   renders as 21:00–01:00 MYT in winter and 20:00–00:00 MYT in summer.
#
# Everything else is OFF-SESSION · WAIT. The PRIOR_SESSION_HIGH/LOW pair the
# guide reads is the completed session the window trades against: the
# overnight NY range for Asia Morning, the completed Asian range for
# London–NY. Off hours carry the pair of the next active window, because that
# is what the coming session will sweep.

MYT_ZONE = "Asia/Kuala_Lumpur"
GUIDE_ASIA = (MYT_ZONE, 8 * 60, 11 * 60)
GUIDE_OVERLAP = ("America/New_York", 8 * 60, 12 * 60)
GUIDE_PRIOR_SESSION = {"asia_morning": "ny", "lny_overlap": "asia"}
GUIDE_PRIOR_LABEL = {"ny": "overnight NY", "asia": "completed Asia"}
GUIDE_LABELS = {
    "asia_morning": "ACTIVE — Asia Morning",
    "lny_overlap": "ACTIVE — London–NY Overlap",
    "off": "OFF-SESSION · WAIT",
}


def _guide_bounds(kind: str, day: date) -> tuple[datetime, datetime]:
    zone_name, start, end = GUIDE_ASIA if kind == "asia_morning" else GUIDE_OVERLAP
    return _window(zone_name, day, start, end)


def _myt_hhmm(moment: datetime) -> str:
    return moment.astimezone(ZoneInfo(MYT_ZONE)).strftime("%H:%M")


def guide_window(ts: datetime) -> dict:
    """The /simple manual-guide window `ts` falls in, DST-aware.

    Returns the ACTIVE/OFF label, the MYT rendering of the current window,
    the MYT clock, which completed session supplies the PRIOR_SESSION_HIGH/
    LOW pair (`ny` = overnight NY for Asia, `asia` = completed Asia for
    London–NY), and the next window start. Windows are wall-clock and
    resolved through `zoneinfo`, never a fixed UTC offset.
    """
    t = _utc(ts)
    myt = t.astimezone(ZoneInfo(MYT_ZONE))
    ny = t.astimezone(ZoneInfo(GUIDE_OVERLAP[0]))
    kind = "off"
    if GUIDE_ASIA[1] <= _minutes(myt) < GUIDE_ASIA[2]:
        kind = "asia_morning"
    elif GUIDE_OVERLAP[1] <= _minutes(ny) < GUIDE_OVERLAP[2]:
        kind = "lny_overlap"

    # Next window start strictly after `t`. The two candidate days around the
    # MYT and NY dates cover every ordering, DST transitions included.
    candidates = []
    for cand_kind in ("asia_morning", "lny_overlap"):
        for base in {myt.date(), ny.date()}:
            for day in (base, base + timedelta(days=1)):
                start, _ = _guide_bounds(cand_kind, day)
                if start > t:
                    candidates.append((start, cand_kind))
    next_start, next_kind = min(candidates)

    window_myt = None
    if kind != "off":
        day = ny.date() if kind == "lny_overlap" else myt.date()
        start, end = _guide_bounds(kind, day)
        window_myt = f"{_myt_hhmm(start)}–{_myt_hhmm(end)} MYT"
    prior = GUIDE_PRIOR_SESSION[kind if kind != "off" else next_kind]
    return {
        "kind": kind,
        "state": "active" if kind != "off" else "off",
        "label": GUIDE_LABELS[kind],
        "window_myt": window_myt,
        "myt_time": myt.strftime("%H:%M"),
        "myt_date": myt.date().isoformat(),
        "utc_time": t.isoformat(timespec="minutes"),
        "prior_session": prior,
        "prior_session_label": GUIDE_PRIOR_LABEL[prior],
        "next": {"kind": next_kind, "label": GUIDE_LABELS[next_kind],
                 "starts_utc": next_start.isoformat(),
                 "starts_myt": _myt_hhmm(next_start)},
    }
