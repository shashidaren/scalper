"""Higher-timeframe points of interest (POIs) for the CHoCH reversal module.

A POI is a *location* the setup must happen at: an unmitigated higher-timeframe
Fair Value Gap, an active order-block candidate, a completed session extreme, or
the prior trading day's high/low. The bridge posts closed M5 bars only, so
M15/H1 series are built with `consensus.aggregate_closed` — the same rule that
refuses incomplete buckets for the 15m/1H trend context. H4 is **not** offered:
the 1,200 M5 bars signals read make 20 or so H4 bars, which is not a structure read (see
`docs/choch-reversal-plan.md`).

Honesty notes
-------------
* Descriptive chart levels, not validated edges. Nothing here places orders.
* Only bars up to `index` are read; a POI for bar `index` never changes when
  later bars arrive (anchoring test in `tests/test_poi.py`).
* A POI whose far edge is closed through is **consumed** and removed. A POI that
  price has traded into is `touched` (still tradable); this is what lets a retest
  keep its zone while a break cancels the idea.
* One armed POI per direction is the caller's job (`best`), not a queue: five
  simultaneous POIs is how a detector becomes noise.
"""
from __future__ import annotations

from datetime import date, datetime

from . import consensus, entries, sessions, structure

# name -> minutes. H4 is deliberately absent: see the module docstring.
POI_TIMEFRAMES: tuple[tuple[str, int], ...] = (("M15", 15), ("H1", 60))
MIN_TF_BARS = 30          # below this an aggregated series has no usable swings
MAX_POIS_PER_TF = 8
FVG_LOOKBACK = 80
PRIORITY = {"fvg": 3, "order_block": 2, "session": 1, "prior_day": 0}


def _atr(bars: list[dict], index: int) -> float | None:
    if index < 1:
        return None
    return entries._atr(bars[max(0, index - entries.ATR_N):index + 1])


def _zone_state(tf_bars: list[dict], formed: int, side: str, lo: float, hi: float
                ) -> tuple[str, str | None]:
    """('intact'|'touched'|'consumed', first_touch_time) after `formed`."""
    touched_at = None
    for bar in tf_bars[formed + 1:]:
        consumed = bar["close"] < lo if side == "bullish" else bar["close"] > hi
        if consumed:
            return "consumed", touched_at
        if touched_at is None and bar["low"] <= hi and bar["high"] >= lo:
            touched_at = bar["time"].isoformat()
    return ("touched" if touched_at else "intact"), touched_at


def _level_state(tf_bars: list[dict], formed: int, side: str, level: float
                 ) -> str:
    for bar in tf_bars[formed + 1:]:
        consumed = bar["close"] < level if side == "bullish" else bar["close"] > level
        if consumed:
            return "consumed"
    return "intact"


def _poi(tf: str, kind: str, side: str, lo: float, hi: float, level: float,
         formed: int, formed_at: str, age_bars: int, mitigation: str,
         touched_at: str | None = None, detail: str = "") -> dict:
    return {"id": f"{tf}|{kind}|{side}|{lo:.2f}|{hi:.2f}|{formed_at}",
            "tf": tf, "kind": kind, "side": side,
            "lo": round(lo, 2), "hi": round(hi, 2), "level": round(level, 2),
            "formed_at": formed_at, "age_bars": age_bars,
            "mitigation": mitigation, "touched_at": touched_at,
            "distance_atr": None, "priority": PRIORITY.get(kind, 0),
            "detail": detail}


def _finish(pois: list[dict], close: float, atr_m5: float | None) -> list[dict]:
    for poi in pois:
        if poi["lo"] <= close <= poi["hi"]:
            distance = 0.0
        elif close > poi["hi"]:
            distance = close - poi["hi"]
        else:
            distance = poi["lo"] - close
        poi["distance_atr"] = round(distance / atr_m5, 2) if atr_m5 else None
    return pois


def build(bars: list[dict], index: int | None = None, *,
          timeframes: tuple[tuple[str, int], ...] = POI_TIMEFRAMES,
          strength: int = structure.DEFAULT_STRENGTH) -> dict:
    """POIs and liquidity levels as of the close of M5 bar `index`."""
    if not bars:
        return {"ready": False, "reason": "Waiting for closed bars.",
                "pois": [], "levels": _levels({}), "atr": {}, "unavailable": []}
    index = len(bars) - 1 if index is None else max(0, min(index, len(bars) - 1))
    close = bars[index]["close"]
    atr_m5 = _atr(bars, index)
    pois: list[dict] = []
    atr_out: dict[str, float | None] = {}
    unavailable: list[dict] = []

    for name, minutes in timeframes:
        tf_bars = consensus.aggregate_closed(bars[:index + 1], minutes)
        if len(tf_bars) < MIN_TF_BARS:
            unavailable.append({"tf": name,
                                "reason": (f"Need {MIN_TF_BARS} complete closed "
                                           f"{name} buckets ({len(tf_bars)} available)")})
            continue
        local = len(tf_bars) - 1
        atr_tf = _atr(tf_bars, local)
        atr_out[name] = round(atr_tf, 2) if atr_tf else None
        if not atr_tf:
            unavailable.append({"tf": name, "reason": f"{name} ATR is unavailable"})
            continue

        found: list[dict] = []
        for gap in structure.fvgs(tf_bars, local, atr_tf,
                                 limit=MAX_POIS_PER_TF, lookback=FVG_LOOKBACK):
            side = "bullish" if gap["side"] == "bullish" else "bearish"
            state, touched_at = _zone_state(tf_bars, gap["index"], side,
                                            gap["lo"], gap["hi"])
            if state == "consumed":
                continue
            found.append(_poi(name, "fvg", side, gap["lo"], gap["hi"],
                              (gap["lo"] + gap["hi"]) / 2, gap["index"],
                              gap["time"].isoformat(), local - gap["index"],
                              state, touched_at,
                              "three-bar imbalance, unfilled"))

        pivots = structure.swings(tf_bars, strength)
        breaks, _ = structure.events(tf_bars, pivots, local, atr_tf)
        for block in structure.order_blocks(tf_bars, breaks, local,
                                           limit=MAX_POIS_PER_TF):
            if block["status"] == "invalidated":
                continue
            found.append(_poi(name, "order_block", block["side"],
                              block["low"], block["high"],
                              (block["low"] + block["high"]) / 2,
                              block["formed_index"], block["formed_at"],
                              local - block["formed_index"],
                              "touched" if block["status"] == "retested" else "intact",
                              block.get("retested_at"),
                              block["detail"]))

        found.sort(key=lambda p: (p["age_bars"], -p["priority"]))
        pois.extend(found[:MAX_POIS_PER_TF])

    ext = sessions.extremes(bars, index)
    levels = _levels(ext, m5_close=close, atr_m5=atr_m5)
    window_bars = bars[:index + 1]
    # Session / prior-day extremes are single prices: a liquidity pool a
    # reversal can start from, and the sweep level list the state machine uses.
    # Skip levels that have already been closed through after the window ended.
    for name, row in ext.get("sessions", {}).items():
        end_utc = sessions._utc(datetime.fromisoformat(row["end"]))
        after = [b for b in window_bars if sessions._utc(b["time"]) >= end_utc]
        if _level_state(after, -1, "bullish", row["low"]) != "consumed":
            pois.append(_poi(name.upper(), "session", "bullish", row["low"], row["low"],
                             row["low"], 0, row["end"], 0, "intact", None,
                             f"{name} session low (completed)"))
        if _level_state(after, -1, "bearish", row["high"]) != "consumed":
            pois.append(_poi(name.upper(), "session", "bearish", row["high"], row["high"],
                             row["high"], 0, row["end"], 0, "intact", None,
                             f"{name} session high (completed)"))
    prior = ext.get("prior_day")
    if prior:
        _, prior_end = sessions._day_window(date.fromisoformat(prior["date"]))
        after = [b for b in window_bars if sessions._utc(b["time"]) >= prior_end]
        if _level_state(after, -1, "bullish", prior["low"]) != "consumed":
            pois.append(_poi("D1", "prior_day", "bullish", prior["low"], prior["low"],
                             prior["low"], 0, prior["date"], 0, "intact", None,
                             "prior trading-day low"))
        if _level_state(after, -1, "bearish", prior["high"]) != "consumed":
            pois.append(_poi("D1", "prior_day", "bearish", prior["high"], prior["high"],
                             prior["high"], 0, prior["date"], 0, "intact", None,
                             "prior trading-day high"))

    _finish(pois, close, atr_m5)
    pois.sort(key=lambda p: (p["distance_atr"] if p["distance_atr"] is not None else 1e9,
                             -p["priority"], p["id"]))
    ready = bool(atr_out) and bool(pois)
    reason = None
    if not atr_out:
        reason = ("No higher timeframe has enough complete closed buckets yet "
                  f"(need {MIN_TF_BARS} each).")
    elif not pois:
        reason = "No unmitigated higher-timeframe point of interest."
    return {"ready": ready, "reason": reason, "pois": pois, "levels": levels,
            "atr": atr_out, "unavailable": unavailable,
            "atr_m5": round(atr_m5, 2) if atr_m5 else None,
            "time": bars[index]["time"].isoformat(), "index": index}


def _levels(ext: dict, m5_close: float | None = None,
            atr_m5: float | None = None) -> dict:
    """Flat liquidity levels for sweeps and opposing-liquidity targets."""
    highs: list[dict] = []
    lows: list[dict] = []
    for name, row in (ext.get("sessions") or {}).items():
        highs.append({"price": row["high"], "source": f"prior_{name}_high",
                      "date": row["date"]})
        lows.append({"price": row["low"], "source": f"prior_{name}_low",
                     "date": row["date"]})
    prior = ext.get("prior_day")
    if prior:
        highs.append({"price": prior["high"], "source": "prior_day_high",
                      "date": prior["date"]})
        lows.append({"price": prior["low"], "source": "prior_day_low",
                     "date": prior["date"]})
    return {"session_highs": highs, "session_lows": lows,
            "prior_day_high": prior["high"] if prior else None,
            "prior_day_low": prior["low"] if prior else None,
            "developing": ext.get("developing")}


def best(pois: list[dict], side: str, close: float,
         atr_m5: float | None, *, max_distance_atr: float = 3.0) -> dict | None:
    """Nearest un-consumed POI on `side`, tie-broken by priority then age.

    `side` is "bullish" (demand / expect a low sweep then an up-CHoCH) or
    "bearish". Returns None rather than inventing a location.
    """
    candidates = [p for p in pois
                  if p["side"] == side and p["mitigation"] != "consumed"
                  and (p["distance_atr"] is None
                       or p["distance_atr"] <= max_distance_atr)]
    if not candidates:
        return None
    candidates.sort(key=lambda p: (p["distance_atr"] if p["distance_atr"] is not None else 1e9,
                                   -p["priority"], -p["age_bars"], p["id"]))
    return candidates[0]
