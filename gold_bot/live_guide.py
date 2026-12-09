"""Conservative live-only wrapper around the prior-value guide.

The profile and test counts require complete session history, not a partial
rolling MT5 snapshot. Never substitute the legacy CSV on failure.
"""
from datetime import datetime, timedelta, timezone

from . import guide, levels


def compute(bars: list[dict], status: dict, balance: float, risk_pct: float) -> dict:
    if not status.get("active") or not status.get("connected"):
        return {"ok": False, "reason": "Waiting for connected live MT5 data."}
    if status.get("market_data_stale") or not status.get("quote_fresh"):
        return {"ok": False, "reason": "Live quote or closed bars are stale; stand aside."}
    if not bars:
        return {"ok": False, "reason": "Waiting for live MT5 bars."}
    if bars[-1]["time"].replace(tzinfo=timezone.utc) + timedelta(minutes=5) > datetime.now(timezone.utc):
        return {"ok": False, "reason": "The latest MT5 candle may still be forming; stand aside."}
    groups = guide._sessions(bars, len(bars) - 1)
    cur = levels.session_of(bars[-1]["time"])
    previous = sorted(k for k in groups if k[0] == "RTH" and k[1] < cur[1])
    if len(previous) < 2:
        return {"ok": False, "reason": "Need two complete prior RTH sessions for value migration."}
    # Guard profile allocation against a malformed but finite price range.
    for key in previous[-2:] + [cur]:
        session = [bars[j] for j in groups.get(key, [])]
        if session and max(b["high"] for b in session) - min(b["low"] for b in session) > 5000:
            return {"ok": False, "reason": "Live session price range is abnormal; stand aside."}
    for key in previous[-2:]:
        local = [bars[j]["time"].replace(tzinfo=timezone.utc).astimezone(levels.NY)
                 for j in groups[key]]
        # Ignore the optional 17:00–18:00 halt bars; profile uses them, but
        # the 90 regular-session bars must all be present and contiguous.
        regular = [t for t in local if levels.RTH_OPEN <= t.hour * 60 + t.minute < levels.RTH_CLOSE]
        minutes = [t.hour * 60 + t.minute for t in regular]
        if minutes != list(range(levels.RTH_OPEN, levels.RTH_CLOSE, 5)):
            return {"ok": False, "reason": "Prior RTH history is incomplete; waiting for a complete live snapshot."}
        if sum(bars[j]["volume"] for j in groups[key]) <= 0:
            return {"ok": False, "reason": "Prior RTH volume is unavailable."}
    indices = groups.get(cur, [])
    current = [bars[j]["time"] for j in indices]
    first_local = current[0].replace(tzinfo=timezone.utc).astimezone(levels.NY)
    expected_start = levels.RTH_OPEN if cur[0] == "RTH" else levels.ON_OPEN
    if first_local.hour * 60 + first_local.minute != expected_start or any(
            b - a != timedelta(minutes=5) for a, b in zip(current, current[1:])):
        return {"ok": False, "reason": "Current session history is incomplete; zone tests and open cannot be verified."}
    return guide.compute(bars, len(bars) - 1, balance=balance, risk_pct=risk_pct)
