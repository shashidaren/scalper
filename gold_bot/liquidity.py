"""Liquidity-risk proxy state, computed server-side from live MT5 data.

This is the Python port of the browser model in
``gold_bot/static/trade_chart_helpers.js`` (``liquidityModel``), which drives
the `/chart` liquidity strip, the "Liquidity warnings · proxies only" card
and the optional browser beep. Keeping one implementation of the *rules* in
Python is what lets the same states be pushed to Telegram
(``gold_bot/liquidity_alerts.py``) when the browser is closed; the JavaScript
model remains the live-recomputed card display and is deliberately unchanged.

Honesty notes — these are inherited from the JS model, word for word where
it matters:

* Everything is a **proxy**: live quote spread vs ATR and vs the recent M5
  median spread, broker tick-volume relative to the prior 20 bars, proximity
  to a confirmed swing (a possible stop cluster), recent closed-bar liquidity
  sweeps, and static session-clock transition windows. There is no DOM, tick
  tape or news feed here, so this cannot predict a sudden unscheduled spike
  before it starts.
* Sweeps are **reactive**, not a pre-warning: a sweep flag means a raid
  already completed on a closed bar.
* The state is **withheld** (`level == "withheld"`, `fresh == False`) whenever
  the live MT5 feed is not active+connected with a fresh quote and non-stale
  market data — exactly the JS freshness gate. Withheld is never presented
  as "ok".
* Read-only analysis. Nothing here places, modifies or closes an order, and
  no liquidity state is trade approval.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# --- thresholds (mirror trade_chart_helpers.js) --------------------------
SPREAD_GATE_ATR = 0.25      # mirrors consensus.entry_timing spread gate
SPREAD_WATCH_ATR = 0.18     # early heads-up approaching the 0.25 ATR limit
SPREAD_MEDIAN_MIN_BARS = 10  # positive-spread bars needed for a baseline
SPREAD_MEDIAN_WATCH = 1.5
SPREAD_MEDIAN_HIGH = 2.0
RVOL_WATCH = 1.5
RVOL_HIGH = 2.0              # mirrors entries.py climax threshold
SWING_NEAR_ATR = 0.35
FLOW_WINDOW = 60
FLOW_BARS = 240              # same window server.py sends as chart_flow

LEVELS = ("ok", "watch", "high", "withheld")

_NY = ZoneInfo("America/New_York")


def is_finite(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)))


_finite = is_finite


def _num(value, default=None):
    return float(value) if _finite(value) else default


def _time_str(value) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return value if isinstance(value, str) else ""


def _parse_time(value):
    """ISO string (naive = UTC, like the JS `value + 'Z'`) or datetime -> aware UTC."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00"
                                        if text.endswith(("Z", "z")) else text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def session_liquidity_window(moment) -> list[dict]:
    """Static session-clock liquidity transition windows (NOT a news calendar).

    Port of JS `sessionLiquidityWindow`: weekend close (UTC Friday >= 20:00),
    COMEX halt/rollover and the NY RTH / US macro clock windows in
    America/New_York wall-clock time (DST-correct via zoneinfo).
    """
    ref = _parse_time(moment)
    if ref is None:
        return []
    out: list[dict] = []
    utc = ref.astimezone(timezone.utc)
    if utc.weekday() == 4 and utc.hour >= 20:  # Friday
        out.append({
            "id": "weekend_close", "severity": "watch",
            "label": "Late Friday UTC",
            "detail": "After 20:00 UTC Friday — thinning liquidity and weekend gap risk.",
        })
    ny = ref.astimezone(_NY)
    tod = ny.hour * 60 + ny.minute
    weekday = ny.weekday()  # Mon=0 .. Sun=6
    mon_thu = weekday in (0, 1, 2, 3)
    mon_fri = weekday in (0, 1, 2, 3, 4)
    rollover = ((mon_thu and 16 * 60 + 55 <= tod < 18 * 60 + 10)
                or (weekday == 6 and 17 * 60 + 50 <= tod < 18 * 60 + 10))
    if rollover:
        out.append({
            "id": "rollover", "severity": "watch",
            "label": "COMEX halt / rollover",
            "detail": "16:55–18:10 ET transition — liquidity is typically thinner and spreads often widen.",
        })
    if mon_fri and 9 * 60 + 25 <= tod < 9 * 60 + 45:
        out.append({
            "id": "rth_open", "severity": "watch",
            "label": "NY RTH open window",
            "detail": "09:25–09:45 ET — opening volatility and wider spreads are common.",
        })
    if mon_fri and 8 * 60 + 25 <= tod < 8 * 60 + 40:
        out.append({
            "id": "us_macro_clock", "severity": "watch",
            "label": "08:30 ET data slot",
            "detail": "Typical US macro release window (static clock note — verify news calendar separately).",
        })
    return out


def median(values) -> float | None:
    """Median of the strictly positive finite values, or None (JS `median`)."""
    pos = sorted(float(v) for v in (values or []) if _finite(v) and float(v) > 0)
    if not pos:
        return None
    mid = len(pos) // 2
    return pos[mid] if len(pos) % 2 else (pos[mid - 1] + pos[mid]) / 2


def _sanitize_flow(rows) -> list[dict]:
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        stamp = _time_str(row.get("time"))
        if not stamp or not (_finite(row.get("volume")) or _finite(row.get("spread"))):
            continue
        volume = _num(row.get("volume"), 0.0)
        spread = _num(row.get("spread"), 0.0)
        out.append({"time": stamp,
                    "volume": volume if volume >= 0 else 0.0,
                    "spread": spread if spread >= 0 else 0.0})
    return out


def flow_summary(flow, lookback: int = FLOW_WINDOW) -> dict:
    """Spread/volume baseline over the last `lookback` flow rows (JS twin)."""
    clean = _sanitize_flow(flow)
    n = max(1, int(lookback or FLOW_WINDOW))
    window = clean[-n:]
    spreads = [r["spread"] for r in window if r["spread"] > 0]
    volumes = [r["volume"] for r in window if r["volume"] > 0]
    spread_median = median(spreads) if len(spreads) >= SPREAD_MEDIAN_MIN_BARS else None
    volume_median = median(volumes) if len(volumes) >= SPREAD_MEDIAN_MIN_BARS else None
    last = clean[-1] if clean else None
    return {
        "bars": len(clean),
        "spread_count": len(spreads),
        "volume_count": len(volumes),
        "spread_median": spread_median,
        "volume_median": volume_median,
        "spread_alert": spread_median * SPREAD_MEDIAN_HIGH if spread_median is not None else None,
        "volume_alert": volume_median * RVOL_HIGH if volume_median is not None else None,
        "last_spread": last["spread"] if last else None,
        "last_volume": last["volume"] if last else None,
    }


def fresh_feed(live_status) -> bool:
    """Same freshness gate as the JS model: active+connected, fresh quote,
    market data not stale. Anything missing is *not* fresh."""
    s = live_status or {}
    return bool(s.get("active") is True and s.get("connected") is True
                and s.get("quote_fresh") is True
                and s.get("market_data_stale") is False)


def _empty_metrics() -> dict:
    return {
        "spread": None, "spread_atr": None, "spread_median": None,
        "spread_ratio": None, "spread_sample_count": 0,
        "spread_gate_blocked": False, "rvol": None, "sweep_count": 0,
        "near_level": None, "session_windows": [], "flow_baseline": None,
        "mid": None,
    }


def withheld_model(reason: str | None = None) -> dict:
    """The withheld model: stale/disconnected feeds show this, never "ok"."""
    model = {
        "fresh": False, "level": "withheld", "headline": "Withheld — stale feed",
        "flags": [], "sweeps": [], "metrics": _empty_metrics(),
        "time": None, "price": None,
    }
    if reason:
        model["reason"] = reason
    return model


def evaluate(bars, live_status, *, result=None, structure_result=None,
             timing_status: str = "", ref_time=None) -> dict:
    """Liquidity proxy state as of the last closed bar in `bars`.

    Inputs mirror what the JS model reads from `/api/consensus`:

    * `bars` — closed M5 bars (dicts with time/volume/spread; flow baseline
      uses the last ``FLOW_BARS`` rows, like `chart_flow`).
    * `live_status` — the live MT5 status dict (active/connected/quote_fresh/
      market_data_stale/bid/ask/quote_time_utc).
    * `result` — `consensus.analyze(...)` output (atr, facts.relative_volume)
      or None.
    * `structure_result` — `structure.read(...)` output (sweeps, swings) or None.
    * `timing_status` — `consensus.entry_timing(...)` status string, used for
      the spread-gate flag exactly like JS `data.timing.status`.
    * `ref_time` — fallback reference time for the session-clock windows when
      the quote timestamp is missing/unparseable (JS falls back to "now").
    """
    bars = list(bars or [])
    last_time = _time_str(bars[-1].get("time")) if bars else None
    last_price = _num(bars[-1].get("close")) if bars else None
    if not fresh_feed(live_status):
        model = withheld_model()
        model["time"], model["price"] = last_time, last_price
        return model

    status = live_status or {}
    bid, ask = _num(status.get("bid")), _num(status.get("ask"))
    quote = ({"bid": bid, "ask": ask, "mid": (bid + ask) / 2, "spread": ask - bid}
             if bid is not None and ask is not None else None)
    atr = _num(result.get("atr")) if isinstance(result, dict) else None
    if atr is not None and atr <= 0:
        atr = None
    spread = quote["spread"] if quote else None
    spread_atr = spread / atr if spread is not None and atr else None
    timing = timing_status if isinstance(timing_status, str) else ""
    spread_gate_blocked = ("SPREAD" in timing) or (
        spread is not None and atr is not None
        and (spread <= 0 or spread > atr * SPREAD_GATE_ATR))

    flow = _sanitize_flow(bars[-FLOW_BARS:])
    stats = flow_summary(flow, FLOW_WINDOW)
    spread_median = stats["spread_median"]
    spread_ratio = (spread / spread_median
                    if spread is not None and spread_median else None)

    facts = (result or {}).get("facts") if isinstance(result, dict) else None
    rvol = _num(facts.get("relative_volume")) if isinstance(facts, dict) else None

    sweeps: list[dict] = []
    near_level = None
    st = structure_result if isinstance(structure_result, dict) else None
    if st and st.get("ready") and isinstance(st.get("sweeps"), list):
        for x in st["sweeps"]:
            if not isinstance(x, dict):
                continue
            if x.get("kind") not in ("sweep_high", "sweep_low"):
                continue
            price, extreme = _num(x.get("price")), _num(x.get("extreme"))
            stamp = _time_str(x.get("time"))
            if price is None or extreme is None or not stamp:
                continue
            direction = x.get("direction")
            if direction not in ("up", "down"):
                direction = "up" if x["kind"] == "sweep_low" else "down"
            sweeps.append({
                "kind": x["kind"], "direction": direction, "price": price,
                "extreme": extreme, "time": stamp,
                "detail": x.get("detail") if isinstance(x.get("detail"), str) else "",
            })
    if st and st.get("ready") and quote and atr:
        candidates = []
        for key, kind in (("swing_high", "swing high"), ("swing_low", "swing low")):
            swing = st.get(key)
            if (isinstance(swing, dict) and swing.get("confirmed") is True
                    and _finite(swing.get("price"))):
                price = float(swing["price"])
                candidates.append({"kind": kind, "price": price,
                                   "distance": abs(price - quote["mid"])})
        candidates.sort(key=lambda c: c["distance"])
        if candidates and candidates[0]["distance"] <= atr * SWING_NEAR_ATR:
            top = candidates[0]
            near_level = {"kind": top["kind"], "price": top["price"],
                          "distance": top["distance"],
                          "distance_atr": top["distance"] / atr}

    # JS: quote time if parseable, else the caller's "now". Same fallback order.
    ref = _parse_time(status.get("quote_time_utc")) or _parse_time(ref_time) \
        or datetime.now(timezone.utc)
    session_windows = session_liquidity_window(ref)

    flags: list[dict] = []
    if spread_gate_blocked:
        if spread is not None and spread <= 0:
            detail = "Live spread is zero or negative (invalid quote) — timing rule blocks trading."
        elif spread is not None and atr is not None:
            detail = (f"Live spread {spread:.3f} is {(spread_atr or 0):.2f}× ATR "
                      f"(rule limit {SPREAD_GATE_ATR:.2f}× ATR).")
        else:
            detail = "Live spread exceeds the timing rule limit."
        flags.append({"id": "spread_gate", "severity": "high",
                      "label": "Spread gate blocked", "detail": detail})
    elif spread_atr is not None and spread_atr >= SPREAD_WATCH_ATR:
        flags.append({"id": "spread_near_limit", "severity": "watch",
                      "label": "Spread nearing ATR limit",
                      "detail": f"Live spread is {spread_atr:.2f}× ATR (limit {SPREAD_GATE_ATR:.2f}× ATR)."})

    if spread_ratio is not None and spread_ratio >= SPREAD_MEDIAN_HIGH:
        flags.append({"id": "spread_spike", "severity": "high",
                      "label": f"Spread {spread_ratio:.1f}× median",
                      "detail": f"Live spread exceeds {SPREAD_MEDIAN_HIGH:.1f}× recent M5 median ({spread_median:.3f})."})
    elif spread_ratio is not None and spread_ratio >= SPREAD_MEDIAN_WATCH:
        flags.append({"id": "spread_widening", "severity": "watch",
                      "label": f"Spread {spread_ratio:.1f}× median",
                      "detail": f"Live spread is widening above recent M5 median ({spread_median:.3f})."})

    if rvol is not None and rvol >= RVOL_HIGH:
        flags.append({"id": "rvol_high", "severity": "high",
                      "label": f"Tick vol {rvol:.2f}×",
                      "detail": "Broker tick volume spike (≥2.0× prior 20 M5 bars) — volatility often clusters after spikes."})
    elif rvol is not None and rvol >= RVOL_WATCH:
        flags.append({"id": "rvol_watch", "severity": "watch",
                      "label": f"Tick vol {rvol:.2f}×",
                      "detail": "Above-normal broker tick volume (1.5–2.0× prior 20 M5 bars)."})

    if sweeps:
        latest = sweeps[-1]
        flags.append({"id": "recent_sweep", "severity": "watch",
                      "label": ("Recent high sweep" if latest["kind"] == "sweep_high"
                                else "Recent low sweep"),
                      "detail": f"{len(sweeps)} raid{'s' if len(sweeps) != 1 else ''} completed on recent closed M5 bars (reactive, not a pre-warning)."})

    if near_level:
        flags.append({"id": "swing_near", "severity": "watch",
                      "label": f"Near {near_level['kind']}",
                      "detail": (f"Live mid is {near_level['distance_atr']:.2f} ATR from confirmed "
                                  f"{near_level['kind']} {near_level['price']:.2f} (potential stop cluster).")})

    for window in session_windows:
        flags.append({"id": window["id"], "severity": window["severity"],
                      "label": window["label"], "detail": window["detail"]})

    high_flags = [f for f in flags if f["severity"] == "high"]
    watch_flags = [f for f in flags if f["severity"] == "watch"]
    if high_flags:
        level = "high"
        headline = f"HIGH · {high_flags[0]['label']}" \
            + (f" (+{len(flags) - 1} more)" if len(flags) > 1 else "")
    elif watch_flags:
        level = "watch"
        headline = f"WATCH · {watch_flags[0]['label']}" \
            + (f" (+{len(watch_flags) - 1} more)" if len(watch_flags) > 1 else "")
    else:
        level = "ok"
        headline = "Normal · no elevated proxy flags"

    return {
        "fresh": True, "level": level, "headline": headline,
        "flags": flags, "sweeps": sweeps,
        "metrics": {
            "spread": spread, "spread_atr": spread_atr,
            "spread_median": spread_median, "spread_ratio": spread_ratio,
            "spread_sample_count": stats["spread_count"],
            "spread_gate_blocked": bool(spread_gate_blocked),
            "rvol": rvol, "sweep_count": len(sweeps),
            "near_level": near_level, "session_windows": session_windows,
            "flow_baseline": (f"last {min(FLOW_WINDOW, stats['spread_count'])} M5 bars"
                              if spread_median is not None else None),
            "mid": quote["mid"] if quote else None,
        },
        "time": last_time, "price": last_price,
    }
