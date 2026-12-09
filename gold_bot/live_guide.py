"""Conservative live-only wrapper around the prior-value guide.

The profile and test counts require complete session history, not a partial
rolling MT5 snapshot. Never substitute the legacy CSV on failure.
"""
from datetime import datetime, timedelta, timezone

from . import guide, levels

# Expected next M5 close after 5 minutes, plus 60 seconds delivery grace.
M5_MAX_CLOSED_AGE = 360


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
    result = guide.compute(bars, len(bars) - 1, balance=balance, risk_pct=risk_pct)
    if result.get("ok"):
        # The bridge has no authenticated account balance, contract size,
        # tick value, minimum lot, or lot step. Never expose model quantities
        # as if they were broker-verified position sizes.
        result["risk_verified"] = False
        result["risk_model"] = {"planning_balance_usd": balance, "risk_pct": risk_pct,
                                "ounce_step": 0.1, "max_oz": 2.0}
        for item in result.get("checklist", []):
            if item["text"].startswith("Size ="):
                item.update(ok=False, text="Account and broker sizing have not been verified; model size is not an order size.")
        for z in result["zones"]:
            old_note = z.get("size_note")
            z["model_sizing_passed"] = bool(z["tradeable"])
            z["size_oz"] = None
            z["risk_usd"] = None
            if old_note:
                note = "Illustrative model size is below its assumed minimum; broker sizing is unverified."
                z["missing"] = [note if item == old_note else item for item in z.get("missing", [])]
                z["size_note"] = note
                if "invalid" not in z["status"]:
                    z["action"] = "Stand aside — illustrative sizing failed; actual broker risk is unverified"
    return result
