"""Change-of-Character (CHoCH) reversal state machine — closed bars, read-only.

The descriptive read in `structure.py` says what the last bars did. This module
answers a different question: *is there an armed reversal setup right now, and
how far through its lifecycle is it?*

    IDLE -> POI_TOUCHED -> SWEPT -> CHOCH_CONFIRMED -> RETEST_ZONE

Rules (all four must pass, and a failure is reported, not swallowed):

1. **Location** — the CHoCH is at most `CHOCH_MAX_BARS` after the sweep, the POI
   is still un-consumed, and no opposing change of character printed in between.
2. **Right level** — the break is the confirmed swing **high that produced the
   most recent low** (bullish) / **low that produced the most recent high**
   (bearish), and that pivot is *external* (`structure.external_swings`), not an
   internal micro-dip.
3. **Body close** — the LTF bar closes beyond that level by a real buffer, in the
   direction of the break. A wick through it is a sweep, not a CHoCH.
4. **Force / displacement** — body >= `DISPLACEMENT_STRONG` x ATR, or
   >= `DISPLACEMENT_WITH_FVG` x ATR *and* a fresh FVG left by the same bar.

Then: entry zone = the fresh FVG, else the broken level +/- tolerance;
invalidation = beyond the sweep extreme; target = nearest opposing liquidity,
with a 1.5R fallback and an honest `alertable` flag when the R is too poor.

Non-repainting contract
-----------------------
* Everything is read through an explicit `index` on **closed** bars; nothing
  after `index` is touched (`tests/test_choch.py::test_anchoring`).
* Pivots count only after `confirmed_at`; the external label only after its
  right-hand neighbourhood has printed.
* Levels are frozen when a state is entered (`sweep.extreme`, `choch.level`,
  `entry_zone`) and never recomputed from a wider window.
* `evaluate()` is pure; `ChochObserver` adds memory, one evaluation per bar
  index, and a burned-POI set (one shot per level), so polling cannot re-fire.
* Restart = reset. An unobserved sweep cannot be replayed, so nothing is
  back-filled — the same choice `live_alerts._MemoryAlerter` makes.

Nothing here places, modifies, or closes an order; there is no MT5 call path.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import entries, poi as poi_mod, structure

IDLE = "IDLE"
POI_TOUCHED = "POI_TOUCHED"
SWEPT = "SWEPT"
CHOCH_CONFIRMED = "CHOCH_CONFIRMED"
RETEST_ZONE = "RETEST_ZONE"
INVALIDATED = "INVALIDATED"
EXPIRED = "EXPIRED"

# --- arming / sequencing ----------------------------------------------------
POI_NEAR_ATR = 0.25        # "sit near" a POI, in M5 ATR
SWEEP_WINDOW_BARS = 20     # the raid must come within this many bars of arming
CHOCH_MAX_BARS = 8         # "immediately after" the sweep (~40 min on M5)
SETUP_MAX_BARS = 60        # whole lifecycle expires after 5 h
# --- break quality ----------------------------------------------------------
DISPLACEMENT_STRONG = 1.2  # body >= this x ATR (the requested 1.2–1.5 band)
DISPLACEMENT_WITH_FVG = 0.8  # ...or this x ATR when a fresh FVG is left behind
CLOSE_BUFFER_ABS = 0.02    # a one-tick "break" is not a character change
CLOSE_BUFFER_ATR = 0.05
# --- plan -------------------------------------------------------------------
STOP_BUFFER_ATR = 0.15
RETEST_TOL_ATR = 0.10
MIN_R = 1.2
SPREAD_MAX_ATR = 0.25
MIN_INDEX = 40
HINT = ("Read-only state machine on closed M5 bars: a confirmed CHoCH is a "
        "hypothesis that character changed, not a reversal signal. It is "
        "excluded from the 4-of-7 majority and from the entry-timing gate, and "
        "no order is placed or modified.")

EVENT_POI = "CHOCH_POI_TOUCHED"
EVENT_SWEPT = "CHOCH_SWEPT"
EVENT_CONFIRMED = "CHOCH_CONFIRMED"
EVENT_RETEST = "CHOCH_RETEST"
EVENT_INVALID = "CHOCH_INVALID"


def _bar_time(value) -> datetime | None:
    """Normalize a bar timestamp to naive UTC datetime, or None if invalid."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value[:-1] + "+00:00"
                                            if value.endswith(("Z", "z")) else value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _bar_pos(bars: list[dict], stamp, index: int, fallback: int | None = None) -> int | None:
    """Resolve a stored bar timestamp to its current index in `bars[:index+1]`.

    Returns None when the timestamp is valid and older than `bars[0]` (meaning
    it scrolled off the left edge of a rolling window). Falls back to
    `fallback` only when the timestamp itself is missing or unparseable.
    """
    target = _bar_time(stamp)
    if target is None:
        return fallback
    for pos in range(min(index, len(bars) - 1), -1, -1):
        current = _bar_time(bars[pos].get("time"))
        if current is None:
            continue
        if current == target:
            return pos
        if current < target:
            return fallback
    return None


def _setup_age(setup: dict, bars: list[dict], index: int) -> tuple[int, int]:
    """Return (elapsed_bars, max_bars) safely across rolling windows."""
    max_bars = max(0, int(setup.get("expires_index", 0)) - int(setup.get("armed_index", 0)))
    armed_idx = _bar_pos(bars, setup.get("armed_at"), index, fallback=setup.get("armed_index"))
    if armed_idx is None:
        return max_bars + 1, max_bars
    return max(0, index - armed_idx), max_bars


def _atr(bars: list[dict], index: int) -> float | None:
    if index < 1:
        return None
    return entries._atr(bars[max(0, index - entries.ATR_N):index + 1])


def _touches(poi: dict, bar: dict, atr: float) -> bool:
    if poi["lo"] <= bar["high"] and poi["hi"] >= bar["low"]:
        return True
    if bar["low"] > poi["hi"]:
        distance = bar["low"] - poi["hi"]
    elif bar["high"] < poi["lo"]:
        distance = poi["lo"] - bar["high"]
    else:
        distance = 0.0
    return distance <= POI_NEAR_ATR * atr


def _sweep_levels(bars: list[dict], index: int, setup: dict, poi_result: dict,
                  direction: str) -> list[dict]:
    """Unswept levels on the setup side: external swings, sessions, POI edge."""
    rows: list[dict] = []
    offset = max(0, index - structure.STRUCT_LOOKBACK + 1)
    window = bars[offset:index + 1]
    for pivot in structure.external_swings(window, len(window) - 1):
        if direction == "up" and pivot["kind"] == "low":
            rows.append({"price": pivot["price"], "source": "external swing low"})
        elif direction == "down" and pivot["kind"] == "high":
            rows.append({"price": pivot["price"], "source": "external swing high"})
    levels = poi_result.get("levels") or {}
    key = "session_lows" if direction == "up" else "session_highs"
    for row in levels.get(key) or []:
        rows.append({"price": row["price"],
                     "source": str(row["source"]).replace("_", " ")})
    day_key = "prior_day_low" if direction == "up" else "prior_day_high"
    if levels.get(day_key):
        rows.append({"price": levels[day_key], "source": day_key.replace("_", " ")})
    edge = (setup.get("poi") or {}).get("lo" if direction == "up" else "hi")
    if edge:
        rows.append({"price": edge, "source": "POI edge"})
    seen: set[float] = set()
    unique: list[dict] = []
    for row in rows:
        rounded = round(float(row["price"]), 2)
        if rounded in seen:
            continue
        seen.add(rounded)
        unique.append({"price": rounded, "source": row["source"]})
    return unique


def _intact(bars: list[dict], index: int, level: float, direction: str,
            armed_index: int | None) -> bool:
    base = 0 if armed_index is None else armed_index
    start = max(base, index - SWEEP_WINDOW_BARS)
    for bar in bars[start:index]:
        if direction == "up" and bar["close"] < level:
            return False
        if direction == "down" and bar["close"] > level:
            return False
    return True


def _find_sweep(bars: list[dict], index: int, setup: dict,
                poi_result: dict) -> dict | None:
    direction = setup["direction"]
    bar = bars[index]
    armed_idx = _bar_pos(bars, setup.get("armed_at"), index, fallback=setup.get("armed_index"))
    raids: list[dict] = []
    for row in _sweep_levels(bars, index, setup, poi_result, direction):
        level = row["price"]
        if direction == "up":
            hit = bar["low"] < level < bar["close"]
            extreme = bar["low"]
        else:
            hit = bar["high"] > level > bar["close"]
            extreme = bar["high"]
        if not hit:
            continue
        if not _intact(bars, index, level, direction, armed_idx):
            continue
        raids.append({"level": round(level, 2), "extreme": round(extreme, 2),
                      "source": row["source"], "index": index,
                      "time": bar["time"].isoformat()})
    if not raids:
        return None
    # Take the shallowest level actually raided: that is the liquidity the wick
    # reached for, not every older pool underneath it.
    raids.sort(key=lambda r: r["level"], reverse=(direction == "up"))
    return raids[0]


def _confirm(bars: list[dict], index: int, setup: dict, atr: float) -> dict:
    """Evaluate the four checks on this closed bar. Never mutates `setup`."""
    direction = setup["direction"]
    bar = bars[index]
    offset = max(0, index - structure.STRUCT_LOOKBACK + 1)
    window = bars[offset:index + 1]
    local = len(window) - 1
    pivots = structure.swings(window, structure.DEFAULT_STRENGTH)
    checks = {"location": False, "right_level": False,
              "body_close": False, "displacement": False}
    missing: list[str] = []
    out: dict = {"ok": False, "checks": checks, "missing": missing,
                 "level": None, "body_atr": None, "fvg": None}

    origin = structure.swing_origin(pivots, local, direction)
    if origin is None:
        missing.append("no confirmed swing origin for this direction yet")
        return out
    level = origin["level"]
    out["level"] = round(level, 2)

    external = {(p["kind"], p["index"])
                for p in structure.external_swings(window, local)}
    is_external = (origin["pivot"]["kind"], origin["pivot"]["index"]) in external
    checks["right_level"] = bool(is_external
                                and origin["pivot"]["confirmed_at"] <= local)
    if not checks["right_level"]:
        missing.append("the swing is an internal dip, not the external swing "
                       "that produced the last high/low")

    sweep = setup.get("sweep") or {}
    sweep_idx = _bar_pos(bars, sweep.get("time"), index,
                         fallback=sweep.get("index"))
    gap = (index - sweep_idx) if sweep_idx is not None else (CHOCH_MAX_BARS + 1)
    checks["location"] = 0 <= gap <= CHOCH_MAX_BARS
    if not checks["location"]:
        missing.append(f"CHoCH is {gap} bars after the sweep "
                       f"(limit {CHOCH_MAX_BARS})")
    breaks, _ = structure.events(window, pivots, local, atr)
    opposing_after = -1 if sweep_idx is None else sweep_idx
    opposing = [e for e in breaks
                if e["direction"] != direction
                and offset + e["index"] > opposing_after]
    if opposing:
        checks["location"] = False
        missing.append("an opposing change of character printed after the sweep")

    buffer = max(CLOSE_BUFFER_ABS, CLOSE_BUFFER_ATR * atr)
    if direction == "up":
        checks["body_close"] = bool(bar["close"] >= level + buffer
                                    and bar["close"] > bar["open"])
    else:
        checks["body_close"] = bool(bar["close"] <= level - buffer
                                    and bar["close"] < bar["open"])
    if not checks["body_close"]:
        missing.append(f"no body close beyond {level:.2f} "
                       f"(needs {buffer:.2f} of clearance)")

    body = abs(bar["close"] - bar["open"])
    body_atr = body / atr
    out["body_atr"] = round(body_atr, 2)
    gaps = structure.fvgs(window, local, atr, lookback=6)
    want = "bullish" if direction == "up" else "bearish"
    fresh = next((g for g in gaps if g["index"] == local and g["side"] == want), None)
    if fresh:
        out["fvg"] = {"lo": round(fresh["lo"], 2), "hi": round(fresh["hi"], 2),
                      "time": fresh["time"].isoformat()}
    strong = body_atr >= float(setup["displacement"])
    checks["displacement"] = bool(strong or
                                  (body_atr >= DISPLACEMENT_WITH_FVG and fresh))
    if not checks["displacement"]:
        missing.append(f"body {body_atr:.2f}x ATR is below "
                       f"{float(setup['displacement']):.2f}x and left no FVG")

    out["ok"] = all(checks.values())
    out["origin"] = {"index": origin["pivot"]["index"] + offset,
                     "kind": origin["pivot"]["kind"],
                     "confirmed_at": origin["pivot"]["confirmed_at"] + offset}
    return out


def _opposing_levels(bars: list[dict], index: int, poi_result: dict,
                     direction: str) -> list[dict]:
    rows: list[dict] = []
    offset = max(0, index - structure.STRUCT_LOOKBACK + 1)
    window = bars[offset:index + 1]
    for pivot in structure.external_swings(window, len(window) - 1):
        if direction == "up" and pivot["kind"] == "high":
            rows.append({"price": pivot["price"], "source": "opposing swing high"})
        elif direction == "down" and pivot["kind"] == "low":
            rows.append({"price": pivot["price"], "source": "opposing swing low"})
    levels = poi_result.get("levels") or {}
    key = "session_highs" if direction == "up" else "session_lows"
    for row in levels.get(key) or []:
        rows.append({"price": row["price"],
                     "source": str(row["source"]).replace("_", " ")})
    day_key = "prior_day_high" if direction == "up" else "prior_day_low"
    if levels.get(day_key):
        rows.append({"price": levels[day_key], "source": day_key.replace("_", " ")})
    for poi in poi_result.get("pois") or []:
        if poi["side"] == ("bearish" if direction == "up" else "bullish"):
            rows.append({"price": poi["hi"] if direction == "up" else poi["lo"],
                         "source": f"{poi['tf']} {poi['kind']}"})
    seen: set[float] = set()
    unique: list[dict] = []
    for row in rows:
        rounded = round(float(row["price"]), 2)
        if rounded in seen:
            continue
        seen.add(rounded)
        unique.append({"price": rounded, "source": row["source"]})
    return unique


def _targets(bars: list[dict], index: int, setup: dict, poi_result: dict,
             direction: str, mid: float, risk: float, atr: float) -> list[dict]:
    if risk <= 0:
        return []
    sign = 1.0 if direction == "up" else -1.0
    rows = [row for row in _opposing_levels(bars, index, poi_result, direction)
            if (row["price"] - mid) * sign > 0.1 * atr]
    rows.sort(key=lambda row: abs(row["price"] - mid))
    out: list[dict] = []
    for row in rows:
        r = (row["price"] - mid) * sign / risk
        if r < 0.5:
            continue
        out.append({"price": row["price"], "basis": row["source"],
                    "r": round(r, 2)})
        if len(out) == 3:
            break
    if not out:
        # No opposing liquidity is close enough to quote: say "R multiple"
        # rather than pretending a chart level exists.
        out = [{"price": round(mid + sign * 1.5 * risk, 2),
                "basis": "1.5R fallback", "r": 1.5},
               {"price": round(mid + sign * 2.5 * risk, 2),
                "basis": "2.5R fallback", "r": 2.5}]
    return out


def _plan(bars: list[dict], index: int, setup: dict, conf: dict,
          poi_result: dict, atr: float) -> dict:
    direction = setup["direction"]
    level = conf["level"]
    fresh = conf.get("fvg")
    if fresh:
        zone = {"kind": "fvg", "lo": fresh["lo"], "hi": fresh["hi"]}
    else:
        tolerance = RETEST_TOL_ATR * atr
        zone = {"kind": "choch_level",
                "lo": round(level - tolerance, 2),
                "hi": round(level + tolerance, 2)}
    mid = round((zone["lo"] + zone["hi"]) / 2, 2)
    extreme = float(setup["sweep"]["extreme"])
    if direction == "up":
        invalid = round(extreme - STOP_BUFFER_ATR * atr, 2)
        risk = mid - invalid
    else:
        invalid = round(extreme + STOP_BUFFER_ATR * atr, 2)
        risk = invalid - mid
    targets = _targets(bars, index, setup, poi_result, direction, mid, risk, atr)
    # TP1 is the nearest opposing liquidity, so the honesty gate is on TP1 —
    # a setup whose first honest target pays under MIN_R is not worth a push.
    tp1_r = targets[0]["r"] if targets else 0.0
    return {"entry_zone": {**zone, "mid": mid, "retest": "waiting"},
            "invalidation": {"price": invalid,
                             "basis": f"sweep extreme {'+' if direction == 'down' else '-'} "
                                      f"{STOP_BUFFER_ATR:.2f} ATR"},
            "targets": targets, "best_r": tp1_r,
            "alertable": bool(risk > 0 and tp1_r >= float(setup.get("min_r", MIN_R)))}


def _setup(poi: dict, direction: str, side: str, bar: dict, index: int,
           atr: float, *, min_r: float, displacement: float) -> dict:
    return {"id": f"choch|{poi['id']}|{bar['time'].isoformat()}",
            "state": POI_TOUCHED, "direction": direction, "side": side,
            "poi": dict(poi), "armed_index": index,
            "armed_at": bar["time"].isoformat(), "atr": round(atr, 4),
            "min_r": float(min_r), "displacement": float(displacement),
            "sweep": None, "choch": None, "entry_zone": None,
            "invalidation": None, "targets": [], "best_r": None,
            "checks": {}, "missing": [], "alertable": False,
            "expires_index": index + SETUP_MAX_BARS, "zone_state": None}


def _status(setup: dict | None, bars: list[dict], index: int, *,
            reason: str | None = None, state: str | None = None) -> dict:
    bar = bars[index] if bars and 0 <= index < len(bars) else None
    if setup is None:
        return {"ready": False, "state": state or IDLE, "reason": reason,
                "direction": None, "side": None, "poi": None, "sweep": None,
                "choch": None, "entry_zone": None, "invalidation": None,
                "targets": [], "checks": {}, "missing": [], "alertable": False,
                "best_r": None,
                "atr_m5": (round(value, 2) if (value := _atr(bars, index)) else None),
                "bars_to_expiry": None, "hint": HINT,
                "time": bar["time"].isoformat() if bar else None, "index": index}
    elapsed, max_bars = _setup_age(setup, bars, index)
    return {"ready": True, "state": setup["state"], "reason": None,
            "direction": setup["direction"], "side": setup["side"],
            "poi": setup["poi"], "sweep": setup["sweep"],
            "choch": setup["choch"], "entry_zone": setup["entry_zone"],
            "invalidation": setup["invalidation"], "targets": setup["targets"],
            "checks": setup["checks"], "missing": setup["missing"],
            "alertable": setup["alertable"], "best_r": setup["best_r"],
            "atr_m5": setup["atr"],
            "bars_to_expiry": max(0, max_bars - elapsed),
            "hint": HINT, "time": bar["time"].isoformat() if bar else None,
            "index": index}


def evaluate(bars: list[dict], index: int, *, setup: dict | None = None,
             poi_result: dict | None = None, exclude: frozenset[str] = frozenset(),
             min_r: float = MIN_R,
             displacement: float = DISPLACEMENT_STRONG) -> dict:
    """One deterministic step of the state machine for the close of `index`.

    Pure: the returned dict depends only on `bars[:index+1]`, `setup`, the POI
    snapshot and the arguments. `ChochObserver` supplies the memory.
    """
    if not bars:
        return {"state": IDLE, "setup": None, "transitions": [],
                "status": _status(None, [], 0, reason="Waiting for closed bars.")}
    index = max(0, min(index, len(bars) - 1))
    if index < MIN_INDEX:
        return {"state": IDLE, "setup": None, "transitions": [],
                "status": _status(None, bars, index,
                                  reason=f"Need {MIN_INDEX + 1} closed M5 bars "
                                         f"({index + 1} available).")}
    atr = _atr(bars, index)
    if not atr:
        return {"state": IDLE, "setup": None, "transitions": [],
                "status": _status(None, bars, index, reason="ATR is unavailable.")}
    if poi_result is None:
        poi_result = poi_mod.build(bars, index)

    if setup is None:
        return _arm(bars, index, atr, poi_result, exclude,
                    min_r=min_r, displacement=displacement)
    return _advance(bars, index, setup, poi_result)


def _arm(bars: list[dict], index: int, atr: float, poi_result: dict,
         exclude: frozenset[str], *, min_r: float,
         displacement: float) -> dict:
    bar = bars[index]
    candidates: list[tuple[float, dict, str, str]] = []
    for poi_side, direction, side in (("bullish", "up", "long"),
                                      ("bearish", "down", "short")):
        poi = poi_mod.best(poi_result.get("pois") or [], poi_side, bar["close"], atr)
        if poi is None or poi["id"] in exclude:
            continue
        if not _touches(poi, bar, atr):
            continue
        distance = poi["distance_atr"] if poi["distance_atr"] is not None else 99.0
        candidates.append((float(distance), poi, direction, side))
    if not candidates:
        return {"state": IDLE, "setup": None, "transitions": [],
                "status": _status(None, bars, index,
                                  reason=poi_result.get("reason")
                                  or "No higher-timeframe POI within reach; "
                                     "the detector is not armed.")}
    candidates.sort(key=lambda row: (row[0], row[1]["id"]))
    _, poi, direction, side = candidates[0]
    new_setup = _setup(poi, direction, side, bar, index, atr,
                       min_r=min_r, displacement=displacement)
    return {"state": POI_TOUCHED, "setup": new_setup,
            "transitions": [{"event": EVENT_POI, "state": POI_TOUCHED,
                             "reason": f"price reached the {poi['tf']} {poi['kind']} "
                                       f"at {poi['lo']:.2f}–{poi['hi']:.2f}"}],
            "status": _status(new_setup, bars, index)}


def _advance(bars: list[dict], index: int, setup: dict,
             poi_result: dict) -> dict:
    bar = bars[index]
    close = bar["close"]
    direction = setup["direction"]
    transitions: list[dict] = []
    setup = dict(setup)

    elapsed, max_bars = _setup_age(setup, bars, index)
    if elapsed > max_bars:
        setup["state"] = EXPIRED
        setup["missing"] = ["the setup expired before the retest"]
        return {"state": EXPIRED, "setup": setup,
                "transitions": [{"event": EVENT_INVALID, "state": EXPIRED,
                                 "reason": "setup expired (over 5 h without a retest)"}],
                "status": _status(setup, bars, index)}

    # A POI that has dropped out of the snapshot (list truncated as price
    # moves) is not evidence of consumption: the frozen copy stays authoritative
    # and the stop/expiry checks still apply. Only an explicit "consumed" from
    # the POI layer kills the setup.
    live = next((p for p in poi_result.get("pois") or []
                 if p["id"] == setup["poi"]["id"]), None)
    if (setup["state"] in (POI_TOUCHED, SWEPT) and live is not None
            and live["mitigation"] == "consumed"):
        setup["state"] = INVALIDATED
        return {"state": INVALIDATED, "setup": setup,
                "transitions": [{"event": EVENT_INVALID, "state": INVALIDATED,
                                 "reason": "the point of interest was consumed"}],
                "status": _status(setup, bars, index)}

    if setup["state"] == POI_TOUCHED:
        sweep = _find_sweep(bars, index, setup, poi_result)
        if sweep is not None:
            setup["sweep"] = sweep
            setup["state"] = SWEPT
            transitions.append({"event": EVENT_SWEPT, "state": SWEPT,
                                "reason": f"{sweep['source']} {sweep['level']:.2f} "
                                          f"raided to {sweep['extreme']:.2f} and "
                                          f"closed back inside"})

    if setup["state"] == SWEPT:
        extreme = float(setup["sweep"]["extreme"])
        if (close < extreme) if direction == "up" else (close > extreme):
            setup["state"] = INVALIDATED
            return {"state": INVALIDATED, "setup": setup,
                    "transitions": transitions + [
                        {"event": EVENT_INVALID, "state": INVALIDATED,
                         "reason": "closed through the sweep extreme "
                                   "(continuation, not a reversal)"}],
                    "status": _status(setup, bars, index)}
        atr = _atr(bars, index) or setup["atr"]
        conf = _confirm(bars, index, setup, atr)
        setup["checks"] = conf["checks"]
        setup["missing"] = conf["missing"]
        if conf["ok"]:
            plan = _plan(bars, index, setup, conf, poi_result, atr)
            setup.update(plan)
            sweep_idx = _bar_pos(bars, setup["sweep"].get("time"), index,
                                 fallback=setup["sweep"].get("index"))
            setup["choch"] = {"level": conf["level"], "close": round(close, 2),
                              "body_atr": conf["body_atr"],
                              "has_fvg": conf["fvg"] is not None,
                              "bars_after_sweep": (index - sweep_idx) if sweep_idx is not None else None,
                              "confirmed_at": bar["time"].isoformat(),
                              "origin_index": conf["origin"]["index"],
                              "origin_kind": conf["origin"]["kind"]}
            setup["state"] = CHOCH_CONFIRMED
            transitions.append({"event": EVENT_CONFIRMED, "state": CHOCH_CONFIRMED,
                                "reason": f"body {conf['body_atr']:.2f}x ATR closed "
                                          f"beyond the external swing at "
                                          f"{conf['level']:.2f}"})
            return {"state": CHOCH_CONFIRMED, "setup": setup,
                    "transitions": transitions,
                    "status": _status(setup, bars, index)}

    if setup["state"] == CHOCH_CONFIRMED:
        stop = float(setup["invalidation"]["price"])
        level = float(setup["choch"]["level"])
        failed = ((close < stop or close < level) if direction == "up"
                  else (close > stop or close > level))
        if failed:
            setup["state"] = INVALIDATED
            return {"state": INVALIDATED, "setup": setup,
                    "transitions": transitions + [
                        {"event": EVENT_INVALID, "state": INVALIDATED,
                         "reason": ("closed back through the CHoCH level or the "
                                    "invalidation")}],
                    "status": _status(setup, bars, index)}
        zone = setup["entry_zone"]
        if direction == "up":
            inside = bar["low"] <= zone["hi"]
            held = bar["close"] >= zone["lo"]
        else:
            inside = bar["high"] >= zone["lo"]
            held = bar["close"] <= zone["hi"]
        setup["zone_state"] = ("held" if inside and held
                               else "inside" if inside else "waiting")
        setup["entry_zone"] = {**zone, "retest": setup["zone_state"]}
        if setup["zone_state"] == "held":
            setup["state"] = RETEST_ZONE
            transitions.append({"event": EVENT_RETEST, "state": RETEST_ZONE,
                                "reason": f"price returned into "
                                          f"{zone['lo']:.2f}–{zone['hi']:.2f} "
                                          f"and closed back inside"})
            return {"state": RETEST_ZONE, "setup": setup,
                    "transitions": transitions,
                    "status": _status(setup, bars, index)}

    if setup["state"] == RETEST_ZONE:
        stop = float(setup["invalidation"]["price"])
        if (close < stop) if direction == "up" else (close > stop):
            setup["state"] = INVALIDATED
            return {"state": INVALIDATED, "setup": setup,
                    "transitions": transitions + [
                        {"event": EVENT_INVALID, "state": INVALIDATED,
                         "reason": "closed through the invalidation after the retest"}],
                    "status": _status(setup, bars, index)}

    return {"state": setup["state"], "setup": setup, "transitions": transitions,
            "status": _status(setup, bars, index)}


class ChochObserver:
    """Live lifecycle holder: one armed setup, one shot per POI, no catch-up."""

    def __init__(self, *, min_r: float = MIN_R,
                 displacement: float = DISPLACEMENT_STRONG):
        self.min_r = float(min_r)
        self.displacement = float(displacement)
        self.setup: dict | None = None
        self.burned: set[str] = set()
        self.last_index: int | None = None
        self.last_time: datetime | None = None
        self.last_status: dict = _status(None, [], 0,
                                         reason="Waiting for a live MT5 snapshot.")
        self.error: str | None = None

    def reset(self, reason: str = "tracking reset") -> None:
        self.setup = None
        self.last_index = None
        self.last_time = None
        self.last_status = _status(None, [], 0, reason=reason)

    def observe(self, bars: list[dict], index: int | None = None,
                *, poi_result: dict | None = None) -> tuple[dict, list[dict]]:
        """Advance to `index`; returns (status, new transition records)."""
        if not bars:
            return self.last_status, []
        index = len(bars) - 1 if index is None else max(0, min(index, len(bars) - 1))
        bar_time = _bar_time(bars[index].get("time"))
        if self.last_time is not None and bar_time is not None:
            if bar_time <= self.last_time:
                return self.last_status, []
        elif self.last_index is not None and index <= self.last_index:
            return self.last_status, []
        result = evaluate(bars, index, setup=self.setup, poi_result=poi_result,
                          exclude=frozenset(self.burned),
                          min_r=self.min_r, displacement=self.displacement)
        self.last_index = index
        self.last_time = bar_time
        self.setup = result["setup"]
        status = result["status"]
        records = [self._record(step, bars, index, status)
                   for step in result["transitions"]]
        if self.setup is not None and self.setup["state"] in (INVALIDATED, EXPIRED):
            self.burned.add(self.setup["poi"]["id"])
            self.setup = None
            status = {**status, "burned": True}
        self.last_status = status
        return status, records

    def status(self) -> dict:
        return self.last_status

    @staticmethod
    def _record(step: dict, bars: list[dict], index: int, status: dict) -> dict:
        setup = status or {}
        zone = setup.get("entry_zone") or {}
        targets = setup.get("targets") or []
        return {"event": step["event"], "state": step["state"],
                "reason": step.get("reason"),
                "time": bars[index]["time"].isoformat(),
                "price": round(bars[index]["close"], 2),
                "side": setup.get("side"),
                "poi_id": (setup.get("poi") or {}).get("id"),
                "tf": (setup.get("poi") or {}).get("tf"),
                "kind": (setup.get("poi") or {}).get("kind"),
                "lo": zone.get("lo"), "hi": zone.get("hi"),
                "entry": zone.get("mid"),
                "stop": (setup.get("invalidation") or {}).get("price"),
                "t1": targets[0]["price"] if targets else None,
                "r": setup.get("best_r"),
                "alertable": bool(setup.get("alertable")),
                "text": None}
