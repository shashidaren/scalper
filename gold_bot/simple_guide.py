"""Read-only manual-guide model behind the /simple tab (live MT5 bars only).

What this is, and what it deliberately is not
--------------------------------------------
A single, plain answer to "what would a hands-on trader do right now?":
the MYT session window (`sessions.guide_window`), four horizontal levels
pulled from completed windows on the live MT5 bars via `sessions.extremes`,
a closed-M5 sweep trigger, and the trade numbers that follow from it. It
reads **only** the live MT5 ingest bars/quote and `sessions.py`; the lot
line is capped broker arithmetic from `risk_estimate.py`. It adds no order
path, no Telegram, no votes, and none of the OB / FVG / consensus / CHoCH /
volume-profile overlays used elsewhere on the dashboard.

Decisions written down so they can be argued with
-------------------------------------------------
* **Trigger is the latest closed M5 bar only.** BUY: the bar wicked below a
  key low (PDL or PRIOR_SESSION_LOW) and closed back above it. SELL is the
  mirror. Anything else is WAIT. A bar that wicked both sides on the same
  close is ambiguity, not a setup.
* **The no-trade middle zone overrides.** The middle 50% of the active
  PRIOR_SESSION_HIGH/LOW range is chop: if price is sitting in it, the guide
  says WAIT even when a sweep was reclaimed, and says so explicitly.
* **Stale feed withholds the trigger and the numbers.** The gate is
  `liquidity.fresh_feed` — the same one the liquidity proxy uses. The
  session clock and the completed-bar levels stay visible; the trigger goes
  STALE / WITHHELD and the plan is not computed.
* **Trade numbers are read-only arithmetic on the reclaim close.** Entry is
  the close of the reclaim candle; SL is the sweep wick tip plus a small
  0.15 x ATR(14) buffer (the same structural buffer consensus uses); TP1 is
  a fixed 1:2 risk-to-reward; TP2 is the midpoint of the active high/low
  range or the opposite key level — the nearer one beyond TP1, else the
  farthest reference with a note that TP1 already covers the range, else a
  documented 3 x risk fallback when no reference exists at all.
* **The indicative lot is capped broker arithmetic, never risk approval.**
  `risk_estimate.estimate` already floors at the broker minimum and caps at
  its own 0.01-lot ceiling; only the capped lot string is exposed here —
  never equity, budget or currency. It needs the opt-in account snapshot
  from the MT5 bridge plus explicit risk settings, and says so when absent.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import entries, liquidity, risk_estimate, sessions

STOP_ATR_BUFFER = 0.15   # ATR(14) multiples added beyond the sweep wick tip
TP1_R = 2.0              # fixed 1:2 risk-to-reward on the reclaim close
TP2_FALLBACK_R = 3.0     # only when no range reference exists beyond TP1
MIDDLE_ZONE_LO = 0.25    # lower edge of the middle 50% of the active range
MIDDLE_ZONE_HI = 0.75

# key token -> (display label, opposite token for the TP2 mirror)
LEVEL_DEFS = {
    "PDH": ("PDH", "PDL"),
    "PDL": ("PDL", "PDH"),
    "PRIOR_SESSION_HIGH": ("PRIOR SESSION HIGH", "PRIOR_SESSION_LOW"),
    "PRIOR_SESSION_LOW": ("PRIOR SESSION LOW", "PRIOR_SESSION_HIGH"),
}
SWEEP_LOW_KEYS = ("PDL", "PRIOR_SESSION_LOW")
SWEEP_HIGH_KEYS = ("PDH", "PRIOR_SESSION_HIGH")

PLAN_DISCLAIMER = (
    "Read-only planning numbers from closed M5 bars — not an order, not "
    "trade approval, not risk verification. Execute by hand in MT5 only if "
    "you independently decide to.")


def _price_digits(point_size: float) -> int:
    text = f"{float(point_size):.8f}".rstrip("0").rstrip(".")
    return max(0, min(6, len(text.partition(".")[2])))


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


def disabled_status(reason: str, *, now: datetime | None = None) -> dict:
    """Fail-closed payload: session clock only, trigger STALE / WITHHELD."""
    return {
        "ready": False,
        "reason": reason,
        "generated_at": _now(now).isoformat(),
        "session": sessions.guide_window(_now(now)),
        "trigger": {"status": "STALE", "headline": "STALE / WITHHELD",
                    "reason": reason, "side": None, "bar_time": None,
                    "swept_levels": []},
        "price": None,
        "levels": None,
        "plan": None,
    }


def _level_entry(key: str, value: dict | None, field: str, source: str,
                 digits: int, mid: float | None) -> dict:
    label, _ = LEVEL_DEFS[key]
    entry = {"name": key, "label": label, "value": None,
             "distance": None, "date": None, "source": source}
    if not value:
        return entry
    entry["value"] = round(float(value[field]), digits)
    entry["date"] = value.get("date")
    if mid is not None:
        entry["distance"] = round(entry["value"] - mid, digits)
    return entry


def _middle_zone(prior: dict | None, source_label: str,
                 digits: int, mid: float | None) -> dict | None:
    if not prior:
        return None
    high = float(prior["high"])
    low = float(prior["low"])
    if not high > low:
        return None
    span = high - low
    zl = low + MIDDLE_ZONE_LO * span
    zh = low + MIDDLE_ZONE_HI * span
    return {"low": round(zl, digits), "high": round(zh, digits),
            "contains_price": bool(mid is not None and zl <= mid <= zh),
            "basis": f"middle 50% of the {source_label} high/low range "
                     f"({prior.get('date')})"}


def _sweep(bar: dict, by_name: dict, key: str) -> bool:
    """Wick through the key level with the close back on the other side."""
    value = (by_name.get(key) or {}).get("value")
    if value is None:
        return False
    if key in SWEEP_LOW_KEYS:
        return bar["low"] < value < bar["close"]
    return bar["high"] > value > bar["close"]


def _indicative_lot(risk_snapshot: dict | None, side: str,
                    entry: float, stop: float,
                    risk_percent: float | None) -> dict:
    """Capped lot arithmetic via risk_estimate; never exposes account values."""
    if not risk_snapshot:
        return {"ok": False,
                "reason": "Indicative lot needs the opt-in account and broker "
                          "snapshot from the updated MT5 bridge."}
    if risk_percent is None:
        return {"ok": False,
                "reason": "Indicative lot needs explicit risk settings "
                          "(GOLD_RISK_BASIS=equity and GOLD_RISK_PERCENT)."}
    result = risk_estimate.estimate(risk_snapshot, side, entry, stop,
                                    risk_percent)
    if not result.get("ok"):
        return {"ok": False, "reason": result.get("reason") or
                "Broker volume arithmetic failed; no lot suggested."}
    # Only the capped lot line leaves this function: no equity, budget or
    # currency, because /api/simple-guide is a public GET.
    return {"ok": True, "lots": result["lots"], "max_lots": result["max_lots"],
            "risk_percent": result["risk_percent"],
            "disclaimer": "Indicative only: one-tick broker estimate "
                          "extrapolated to the stop; actual loss can exceed "
                          "budget. Not trade approval."}


def _plan(side: str, swept_key: str, bar: dict, bars: list[dict], digits: int,
          by_name: dict, risk_snapshot: dict | None,
          risk_percent: float | None) -> dict:
    atr = entries._atr(bars[-(entries.ATR_N + 1):])
    if atr is None or atr <= 0:
        raise ValueError("ATR(14) is unavailable on the closed-bar window")
    buffer = STOP_ATR_BUFFER * atr
    entry = float(bar["close"])
    if side == "buy":
        stop = float(bar["low"]) - buffer
        risk = entry - stop
        tp1 = entry + TP1_R * risk
        past = lambda x: x > tp1
    else:
        stop = float(bar["high"]) + buffer
        risk = stop - entry
        tp1 = entry - TP1_R * risk
        past = lambda x: x < tp1
    if not risk > 0:
        raise ValueError("reclaim close does not leave positive risk")

    _, opposite_key = LEVEL_DEFS[swept_key]
    midpoint = None
    prior_high = by_name["PRIOR_SESSION_HIGH"]["value"]
    prior_low = by_name["PRIOR_SESSION_LOW"]["value"]
    if prior_high is not None and prior_low is not None and prior_high > prior_low:
        midpoint = (prior_high + prior_low) / 2
    opposite = by_name[opposite_key]["value"]
    candidates = []
    if midpoint is not None:
        candidates.append((midpoint, "midpoint of the PRIOR_SESSION_HIGH/LOW range"))
    if opposite is not None:
        candidates.append((opposite, f"opposite key level {opposite_key}"))
    tp2, tp2_basis, tp2_note = None, None, None
    beyond = [(v, b) for v, b in candidates if past(v)]
    if beyond:
        tp2, tp2_basis = min(beyond, key=lambda c: abs(c[0] - entry))
    elif candidates:
        tp2, tp2_basis = max(candidates, key=lambda c: abs(c[0] - entry))
        tp2_note = ("This reference sits at or below TP1 — TP1 is the "
                    "realistic target in this range.")
    else:
        tp2 = entry + (TP2_FALLBACK_R * risk if side == "buy"
                       else -TP2_FALLBACK_R * risk)
        tp2_basis = f"{TP2_FALLBACK_R:g} x risk fallback (no range reference available)"

    lot = _indicative_lot(risk_snapshot, "long" if side == "buy" else "short",
                          entry, stop, risk_percent)
    plan = {
        "side": side,
        "entry": round(entry, digits),
        "stop": round(stop, digits),
        "tp1": round(tp1, digits),
        "tp2": round(tp2, digits),
        "tp2_basis": tp2_basis,
        "risk": round(risk, digits),
        "rr": TP1_R,
        "atr": round(atr, digits),
        "stop_buffer": round(buffer, digits),
        "swept_level": swept_key,
        "swept_value": by_name[swept_key]["value"],
        "bar_time": bar["time"].isoformat(),
        "indicative_lot": lot,
        "disclaimer": PLAN_DISCLAIMER,
    }
    if tp2_note:
        plan["tp2_note"] = tp2_note
    return plan


def evaluate(bars: list[dict], live_status: dict, *, quote: dict | None = None,
             risk_snapshot: dict | None = None,
             risk_percent: float | None = None,
             now: datetime | None = None) -> dict:
    """The /simple guide as of the latest closed M5 bar in `bars`.

    `bars` are the live-ingest closed M5 bars (naive UTC, like every bar in
    the codebase); `live_status` is the MT5 bridge status dict that
    `liquidity.fresh_feed` reads; `quote` carries bid/ask/point_size/time_utc
    from the same snapshot. Never substitutes replay data.
    """
    moment = _now(now)
    session = sessions.guide_window(moment)
    bars = list(bars or [])
    quote = quote or {}
    point_size = float(quote.get("point_size") or 0.01)
    digits = _price_digits(point_size)
    bid, ask = quote.get("bid"), quote.get("ask")
    last_close = bars[-1]["close"] if bars else None
    mid = ((bid + ask) / 2
           if isinstance(bid, (int, float)) and isinstance(ask, (int, float))
           else last_close)
    fresh = liquidity.fresh_feed(live_status)
    if not bars:
        return disabled_status(
            "Waiting for authenticated live MT5 GOLD M5 closed bars.",
            now=moment)

    ext = sessions.extremes(bars)
    prior_day = ext.get("prior_day") or {}
    prior = (ext.get("sessions") or {}).get(session["prior_session"]) or {}
    prior_source = (f"{session['prior_session_label']} "
                    f"({sessions.SESSIONS[session['prior_session']][0]} window)")
    levels = {
        "pdh": _level_entry("PDH", prior_day or None, "high",
                            "previous trading day (rolls 18:00 New York)",
                            digits, mid),
        "pdl": _level_entry("PDL", prior_day or None, "low",
                            "previous trading day (rolls 18:00 New York)",
                            digits, mid),
        "prior_session_high": _level_entry(
            "PRIOR_SESSION_HIGH", prior or None, "high", prior_source,
            digits, mid),
        "prior_session_low": _level_entry(
            "PRIOR_SESSION_LOW", prior or None, "low", prior_source,
            digits, mid),
    }
    levels["middle_zone"] = _middle_zone(prior or None,
                                         session["prior_session_label"],
                                         digits, mid)
    by_name = {levels[f]["name"]: levels[f]
               for f in ("pdh", "pdl", "prior_session_high", "prior_session_low")}

    price = {"bid": bid, "ask": ask,
             "mid": round(mid, 6) if mid is not None else None,
             "last_close": last_close,
             "point_size": point_size, "time_utc": quote.get("time_utc"),
             "stale": not fresh}

    bar = bars[-1]
    swept_low = [k for k in SWEEP_LOW_KEYS if _sweep(bar, by_name, k)]
    swept_high = [k for k in SWEEP_HIGH_KEYS if _sweep(bar, by_name, k)]
    swept_levels = [{"name": k, "label": by_name[k]["label"],
                     "value": by_name[k]["value"]}
                    for k in (*swept_low, *swept_high)]

    trigger: dict
    plan = None
    if not fresh:
        trigger = {"status": "STALE", "headline": "STALE / WITHHELD",
                   "reason": "Live MT5 feed is stale or disconnected — "
                             "trigger and trade numbers withheld.",
                   "side": None, "bar_time": bar["time"].isoformat(),
                   "swept_levels": swept_levels}
    else:
        zone = levels["middle_zone"] or {}
        sitting = bool(zone.get("contains_price"))
        trigger = {"status": "WAIT", "headline": "WAIT",
                   "side": None, "bar_time": bar["time"].isoformat(),
                   "swept_levels": swept_levels}
        if swept_low and swept_high:
            trigger["reason"] = ("Both a key high and a key low were swept on "
                                 "the same closed bar — stand aside.")
        elif not swept_low and not swept_high:
            if not ext["ready"]:
                trigger["reason"] = (ext["reason"] or
                                     "No completed prior-day or session extremes yet.")
            else:
                trigger["reason"] = ("No key level swept on the latest closed "
                                     "M5 bar." + (" Price sits in the no-trade "
                                                  "middle zone." if sitting else ""))
        elif sitting:
            named = swept_low + swept_high
            trigger["reason"] = (
                f"{LEVEL_DEFS[named[0]][0]} was swept and reclaimed on the "
                "latest closed M5 bar, but price sits in the no-trade middle "
                "zone — stand aside.")
        else:
            if swept_low:
                side, key = ("buy",
                             max(swept_low, key=lambda k: by_name[k]["value"]))
            else:
                side, key = ("sell",
                             min(swept_high, key=lambda k: by_name[k]["value"]))
            trigger["status"] = "BUY GUIDE" if side == "buy" else "SELL GUIDE"
            trigger["side"] = side
            trigger["headline"] = (
                f"{trigger['status']} — {LEVEL_DEFS[key][0]} sweep reclaimed")
            trigger["reason"] = (
                f"Latest closed M5 bar wicked below {LEVEL_DEFS[key][0]} and "
                f"closed back above it." if side == "buy" else
                f"Latest closed M5 bar wicked above {LEVEL_DEFS[key][0]} and "
                f"closed back below it.")
            try:
                plan = _plan(side, key, bar, bars, digits, by_name,
                             risk_snapshot, risk_percent)
            except ValueError as exc:
                trigger["status"] = "WAIT"
                trigger["headline"] = "WAIT"
                trigger["side"] = None
                trigger["reason"] = (f"{LEVEL_DEFS[key][0]} sweep reclaimed, but "
                                     f"the trade numbers cannot be computed: {exc}.")

    return {
        "ready": True,
        "reason": ext["reason"],
        "generated_at": moment.isoformat(),
        "session": session,
        "trigger": trigger,
        "price": price,
        "levels": levels,
        "plan": plan,
    }
