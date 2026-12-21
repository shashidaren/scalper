"""London-session bullish demand-zone approximation — research only.

This module is a **new, deliberately conservative approximation** inspired by
the *style* of a London-session zone setup. It is not a reconstruction of any
promoter's exact method, it has no validated evidence behind it, and it must
never be read as a signal with a proven edge. It places no order, sends no
Telegram message, joins no consensus vote, and opens no timing/journal/paper
path. The dashboard card is the only output.

The rules below are the whole definition. They are written down so they can
be argued with — and, crucially, so a backtest replays exactly the detector
the dashboard shows, nothing vaguer.

Session
-------
* Timezone is ``Europe/London`` resolved through :mod:`zoneinfo`, so the
  UTC offset follows BST/GMT automatically (DST-correct, never a fixed
  offset).
* The default window is **08:00–17:00 Europe/London**, matching the London
  session already used by :mod:`gold_bot.sessions`. This is an explicit,
  configurable research choice (``GOLD_LONDON_SESSION_START`` /
  ``GOLD_LONDON_SESSION_END``, ``HH:MM``), **not** a window read off any
  screenshot. Overnight/cross-midnight windows are rejected.
* A bar belongs to the session when its (closed M5) open time falls in
  ``[start, end)`` London-local time for its London calendar date.

Candidate formation
-------------------
* Candidates come from the existing closed-bar structure logic
  (:func:`gold_bot.structure.order_blocks`): a bullish block is the last
  down-close candle within eight bars before a close-confirmed, displaced
  up-break (BOS/CHoCH). Its zone is that candle's full high–low range.
* A block is *eligible* only when **all** of these hold at its formation bar:
  it is bullish; the formation (break) bar is inside the London session; and
  ATR is available (the confirmation plan re-checks risk against ATR, so an
  absurdly wide zone is rejected there rather than by a width guess here).
  Pre-London zones are deliberately **not** carried into the session in
  this v1 approximation.
* Formation is frozen at the break bar. Later bars never move the zone.

Lifecycle (all on closed M5 bars, strictly in bar order)
---------------------------------------------------------
``CANDIDATE -> TAPPED -> CONFIRMED`` with terminal exits ``INVALIDATED``,
``EXPIRED``, ``GAP_RESET`` and ``REJECTED_PLAN``:

* **Tap** — the first closed bar *after* formation whose range overlaps the
  zone (``low <= zone.hi and high >= zone.lo``) and which closes at or above
  the zone low. A bar that closes below the zone low instead invalidates.
* **Confirmation** — a *later* closed bar (never the tap bar itself) that is
  bullish (``close > open``), closes above the zone top, closes above the
  previous bar's high, and still touches the zone
  (``low <= zone.hi``): a rejection candle out of the zone. No plan exists
  before that close. The first qualifying confirmation candle consumes the
  candidate: there is no second attempt to cherry-pick.
* **Invalidation** — any closed bar after formation that closes below the
  zone low, before or after confirmation. A wick below the zone that closes
  back at/above the low does not by itself invalidate.
* **Expiry** — the London session ends (same London date), or the tap never
  arrives within ``max_tap_wait_bars``, or confirmation never arrives within
  ``confirm_window_bars`` of the first tap.
* **Gap/stale fail-closed** — any missing M5 bar while a candidate is live
  (consecutive timestamps not exactly five minutes apart inside the session)
  resets it as ``GAP_RESET``; confirmation across a hole is never inferred.
  The live dashboard additionally withholds the whole block when the feed
  is stale (``feed_fresh=False``).

Hypothetical plan (recorded only at the confirmation close)
------------------------------------------------------------
* Entry reference = confirmation close ``+ assumed_spread/2 +
  entry_slippage``, where the assumed spread is
  ``max(observed bar spread, min_assumed_spread)`` — a floor, so a missing
  or implausibly tight spread cannot flatter the plan. This is a reference
  recorded at the close, not a claimed fill.
* Stop = zone low ``- max(stop_buffer_abs, stop_buffer_atr * ATR)`` at the
  confirmation bar.
* Target = the **next confirmed structural resistance**: the nearest
  confirmed swing high (3-bar pivots, ``confirmed_at`` at or before the
  confirmation bar) strictly above the adjusted entry. If none exists the
  candidate is ``REJECTED_PLAN`` — no target is ever invented.
* The plan is rejected (no entry is recorded) when risk is non-positive, is
  below ``min_risk_atr`` x ATR (noise) or above ``max_risk_atr`` x ATR, when
  reward is non-positive, or when reward/risk is below ``min_r``.

Everything is read through an explicit ``index`` on closed bars; results
for bar ``index`` never change when later bars arrive. Nothing here imports
the Telegram/notification stack.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from . import entries, structure

BAR_MINUTES = 5
RESEARCH_ONLY = True
HINT = (
    "Research-only approximation on closed M5 bars. A confirmed candle is a "
    "hypothetical reference plan, not a signal, not a fill, and not evidence "
    "of an edge. It is excluded from the 4-of-7 majority, the entry-timing "
    "gate, journal and paper paths; no Telegram is sent and no order is "
    "placed or modified."
)

CANDIDATE = "CANDIDATE"
TAPPED = "TAPPED"
CONFIRMED = "CONFIRMED"
REJECTED_PLAN = "REJECTED_PLAN"
INVALIDATED = "INVALIDATED"
EXPIRED = "EXPIRED"
GAP_RESET = "GAP_RESET"
IDLE = "IDLE"
STALE = "STALE"
DISABLED = "DISABLED"

CHECK_KEYS = (
    "formed_in_london", "tapped_closed_overlap", "tap_before_confirmation",
    "bullish_confirmation", "closes_above_zone", "closes_above_prev_high",
    "confirmation_touches_zone", "contiguous_feed", "in_session",
    "plan_levels_valid", "risk_reward_ok",
)


# --------------------------------------------------------------------- config

@dataclass(frozen=True)
class LondonZoneConfig:
    """Predeclared research parameters. Defaults are code, not screenshots."""

    enabled: bool = True                 # research-display kill switch
    tz_name: str = "Europe/London"
    session_start_minute: int = 8 * 60   # 08:00 London (matches sessions.py)
    session_end_minute: int = 17 * 60    # 17:00 London (matches sessions.py)
    min_r: float = 1.2
    stop_buffer_atr: float = 0.15
    stop_buffer_abs: float = 0.10
    entry_slippage: float = 0.05         # adverse $, cf. engine.MKT_SLIP
    min_assumed_spread: float = 0.30     # $ floor on the assumed spread
    max_tap_wait_bars: int = 36          # 3 h on M5
    confirm_window_bars: int = 12        # 1 h after the first tap
    min_risk_atr: float = 0.5
    max_risk_atr: float = 3.5
    strength: int = structure.DEFAULT_STRENGTH
    gap_minutes: int = BAR_MINUTES
    config_error: str | None = None

    def __post_init__(self) -> None:
        if not (0 <= self.session_start_minute < self.session_end_minute <= 1439):
            raise ValueError(
                "London session window must be within one day with "
                "start < end (overnight windows are not supported)")
        if self.min_r <= 0 or self.stop_buffer_atr < 0 or self.stop_buffer_abs < 0:
            raise ValueError("min_r must be > 0 and stop buffers must be >= 0")
        if self.entry_slippage < 0 or self.min_assumed_spread < 0:
            raise ValueError("slippage and assumed spread must be >= 0")
        if self.max_tap_wait_bars < 1 or self.confirm_window_bars < 1:
            raise ValueError("tap/confirmation windows must be at least 1 bar")
        if self.min_risk_atr < 0 or self.max_risk_atr <= self.min_risk_atr:
            raise ValueError("risk bounds are inconsistent")
        if self.strength < 1 or self.gap_minutes != BAR_MINUTES:
            raise ValueError("strength must be >= 1 and gap_minutes must be 5 (M5)")

    @property
    def session_start_label(self) -> str:
        return f"{self.session_start_minute // 60:02d}:{self.session_start_minute % 60:02d}"

    @property
    def session_end_label(self) -> str:
        return f"{self.session_end_minute // 60:02d}:{self.session_end_minute % 60:02d}"

    def summary(self) -> dict:
        return {
            "enabled": bool(self.enabled),
            "timezone": self.tz_name,
            "session_start": self.session_start_label,
            "session_end": self.session_end_label,
            "min_r": float(self.min_r),
            "stop_buffer_atr": float(self.stop_buffer_atr),
            "stop_buffer_abs": float(self.stop_buffer_abs),
            "entry_slippage": float(self.entry_slippage),
            "min_assumed_spread": float(self.min_assumed_spread),
            "max_tap_wait_bars": int(self.max_tap_wait_bars),
            "confirm_window_bars": int(self.confirm_window_bars),
            "min_risk_atr": float(self.min_risk_atr),
            "max_risk_atr": float(self.max_risk_atr),
        }


_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_hhmm(raw: str | None) -> int | None:
    """Parse an ``HH:MM`` wall-clock bound to minutes, or None if malformed."""
    if raw is None:
        return None
    match = _HHMM.match(raw.strip())
    if not match:
        return None
    return int(match.group(1)) * 60 + int(match.group(2))


_parse_hhmm = parse_hhmm


def _env_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    token = raw.strip().lower()
    if token in ("1", "true", "yes", "on"):
        return True
    if token in ("0", "false", "no", "off"):
        return False
    return default


def _env_float(raw: str | None, default: float, lo: float, hi: float) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        return default
    if value != value or value in (float("inf"), float("-inf")):
        return default
    return max(lo, min(hi, value))


def config_from_env() -> LondonZoneConfig:
    """Server config. A malformed session window disables fail-closed."""
    start = _parse_hhmm(os.environ.get("GOLD_LONDON_SESSION_START"))
    end = _parse_hhmm(os.environ.get("GOLD_LONDON_SESSION_END"))
    base = LondonZoneConfig()
    if (os.environ.get("GOLD_LONDON_SESSION_START") and start is None) \
            or (os.environ.get("GOLD_LONDON_SESSION_END") and end is None):
        return replace(base, enabled=False,
                       config_error="GOLD_LONDON_SESSION_START/END must be HH:MM")
    try:
        return LondonZoneConfig(
            enabled=_env_bool(os.environ.get("GOLD_LONDON_ZONE"), True),
            session_start_minute=base.session_start_minute if start is None else start,
            session_end_minute=base.session_end_minute if end is None else end,
            min_r=_env_float(os.environ.get("GOLD_LONDON_ZONE_MIN_R"),
                             base.min_r, 0.5, 5.0),
            stop_buffer_atr=_env_float(
                os.environ.get("GOLD_LONDON_ZONE_STOP_BUFFER_ATR"),
                base.stop_buffer_atr, 0.0, 2.0),
            entry_slippage=_env_float(
                os.environ.get("GOLD_LONDON_ZONE_ENTRY_SLIPPAGE"),
                base.entry_slippage, 0.0, 5.0),
        )
    except ValueError as exc:
        return replace(base, enabled=False, config_error=str(exc))


# ------------------------------------------------------------------- sessions

def _utc_dt(value) -> datetime | None:
    """Bar timestamp as aware UTC, or None. Naive repo bars are UTC by convention."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(
                value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _naive_utc(value) -> datetime | None:
    aware = _utc_dt(value)
    return None if aware is None else aware.replace(tzinfo=None)


def london_date(ts, config: LondonZoneConfig | None = None) -> object | None:
    cfg = config or LondonZoneConfig()
    aware = _utc_dt(ts)
    return None if aware is None else aware.astimezone(ZoneInfo(cfg.tz_name)).date()


def session_window_for_date(day, config: LondonZoneConfig | None = None):
    """(start, end) as naive UTC for a London-local date. DST-correct."""
    cfg = config or LondonZoneConfig()
    zone = ZoneInfo(cfg.tz_name)
    start = datetime.combine(day, time(cfg.session_start_minute // 60,
                                       cfg.session_start_minute % 60), tzinfo=zone)
    end = datetime.combine(day, time(cfg.session_end_minute // 60,
                                     cfg.session_end_minute % 60), tzinfo=zone)
    return (start.astimezone(timezone.utc).replace(tzinfo=None),
            end.astimezone(timezone.utc).replace(tzinfo=None))


def session_window(ts, config: LondonZoneConfig | None = None):
    day = london_date(ts, config)
    if day is None:
        return None
    start, end = session_window_for_date(day, config)
    return {"date": day.isoformat(), "start_utc": start.isoformat(),
            "end_utc": end.isoformat(), "start": start, "end": end}


def in_session(ts, config: LondonZoneConfig | None = None) -> bool:
    cfg = config or LondonZoneConfig()
    stamp = _naive_utc(ts)
    window = session_window(ts, cfg)
    if stamp is None or window is None:
        return False
    return window["start"] <= stamp < window["end"]


def session_summary(ts, config: LondonZoneConfig | None = None) -> dict:
    cfg = config or LondonZoneConfig()
    stamp = _naive_utc(ts)
    window = session_window(ts, cfg)
    if stamp is None or window is None:
        return {"date": None, "start_utc": None, "end_utc": None,
                "in_session": False, "bars_to_end": None}
    inside = window["start"] <= stamp < window["end"]
    return {"date": window["date"], "start_utc": window["start_utc"],
            "end_utc": window["end_utc"], "in_session": inside,
            "bars_to_end": (max(0, int((window["end"] - stamp).total_seconds() // 300))
                            if inside else 0)}


# ----------------------------------------------------------------------- plan

def _atr_at(bars: list[dict], index: int) -> float | None:
    if index < 1 or not bars:
        return None
    index = min(index, len(bars) - 1)
    return entries._atr(bars[max(0, index - entries.ATR_N):index + 1])


def next_confirmed_resistance(bars: list[dict], index: int, entry: float,
                              strength: int = structure.DEFAULT_STRENGTH) -> dict | None:
    """Nearest confirmed swing high strictly above `entry` known at `index`."""
    if not bars or index < 1 or entry <= 0:
        return None
    index = min(index, len(bars) - 1)
    candidates = []
    for pivot in structure.swings(bars[:index + 1], strength):
        if pivot["kind"] != "high" or pivot["confirmed_at"] > index:
            continue
        if pivot["price"] > entry:
            candidates.append(pivot)
    if not candidates:
        return None
    pivot = min(candidates, key=lambda p: p["price"])
    return {"price": round(float(pivot["price"]), 2),
            "index": pivot["index"],
            "time": pivot["time"].isoformat() if hasattr(pivot["time"], "isoformat")
                    else str(pivot["time"]),
            "confirmed_at": pivot["confirmed_at"]}


def build_plan(bars: list[dict], lo: float, hi: float, confirm_index: int,
               config: LondonZoneConfig | None = None) -> dict:
    """Hypothetical long plan frozen at the confirmation close. Pure."""
    cfg = config or LondonZoneConfig()
    bar = bars[confirm_index]
    atr = _atr_at(bars, confirm_index)
    observed_spread = float(bar.get("spread") or 0.0)
    assumed_spread = max(observed_spread, cfg.min_assumed_spread)
    entry = round(float(bar["close"]) + assumed_spread / 2.0 + cfg.entry_slippage, 2)
    if atr:
        buffer = max(cfg.stop_buffer_abs, cfg.stop_buffer_atr * atr)
    else:
        buffer = cfg.stop_buffer_abs
    stop = round(float(lo) - buffer, 2)
    risk = round(entry - stop, 2)
    resistance = next_confirmed_resistance(bars, confirm_index, entry, cfg.strength)
    target = resistance["price"] if resistance else None
    reward = round(target - entry, 2) if target is not None else None
    rr = round(reward / risk, 2) if (reward is not None and risk > 0) else None

    reasons: list[str] = []
    if atr is None:
        reasons.append("ATR is unavailable at the confirmation bar")
    if risk <= 0:
        reasons.append("invalid levels: stop is not below the adjusted entry")
    elif atr:
        if risk < cfg.min_risk_atr * atr:
            reasons.append(
                f"risk {risk:.2f} is below {cfg.min_risk_atr:.1f} x ATR "
                "(inside spread/noise)")
        if risk > cfg.max_risk_atr * atr:
            reasons.append(
                f"risk {risk:.2f} exceeds {cfg.max_risk_atr:.1f} x ATR "
                "(undisciplined stop distance)")
    if target is None:
        reasons.append("no confirmed structural resistance above entry; "
                       "no target is invented")
    elif reward is not None and reward <= 0:
        reasons.append("invalid levels: target is not above the adjusted entry")
    if rr is not None and atr and risk > 0 and rr < cfg.min_r:
        reasons.append(f"reward/risk {rr:.2f}R is below the {cfg.min_r:.1f}R gate")
    # Gate on the unrounded ratio too, so display rounding cannot pass it.
    if reward is not None and risk > 0 and atr and reward / risk < cfg.min_r \
            and not any("reward/risk" in r for r in reasons):
        reasons.append(f"reward/risk {reward / risk:.2f}R is below the "
                       f"{cfg.min_r:.1f}R gate")

    return {
        "side": "long",
        "entry_raw_close": round(float(bar["close"]), 2),
        "observed_spread": round(observed_spread, 4),
        "assumed_spread": round(assumed_spread, 4),
        "entry_slippage": float(cfg.entry_slippage),
        "entry": entry,
        "entry_basis": ("confirmation close + assumed spread/2 + entry slippage "
                        "(hypothetical reference, not a fill)"),
        "stop": stop,
        "stop_buffer": round(buffer, 2),
        "stop_basis": (f"zone low {float(lo):.2f} - max({cfg.stop_buffer_abs:.2f}, "
                       f"{cfg.stop_buffer_atr:.2f} x ATR)"),
        "target": target,
        "target_basis": ("next confirmed swing high" if resistance
                         else "none — no target invented"),
        "target_pivot": resistance,
        "risk": risk,
        "reward": reward,
        "rr": rr,
        "atr_at_confirmation": round(atr, 2) if atr else None,
        "valid": not reasons,
        "reject_reasons": reasons,
    }


# ----------------------------------------------------------------- candidates

def _candidate_id(block: dict) -> str:
    return (f"london-zone|{block.get('formed_at')}|{float(block['low']):.2f}"
            f"|{float(block['high']):.2f}")


def formation_candidates(bars: list[dict], index: int,
                         config: LondonZoneConfig | None = None,
                         structure_result: dict | None = None) -> list[dict]:
    """Eligible bullish order-block candidates as known at `index`.

    Uses :func:`structure.read` (or a caller-supplied read of the same bars
    and index). Only blocks formed on the London date of bar `index` and
    passing the eligibility gates in the module docstring are returned.
    """
    cfg = config or LondonZoneConfig()
    if not bars or not 0 <= index < len(bars):
        return []
    read = structure_result
    if read is None:
        read = structure.read(bars, index, strength=cfg.strength)
    if not read or not read.get("ready"):
        return []
    latest_day = london_date(bars[index]["time"], cfg)
    out: list[dict] = []
    seen: set[tuple] = set()
    for block in read.get("order_blocks") or []:
        if block.get("side") != "bullish":
            continue
        try:
            lo, hi = float(block["low"]), float(block["high"])
            formed = int(block["formed_index"])
            origin = int(block["origin_index"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= origin < formed <= index < len(bars)) or lo >= hi:
            continue
        formed_bar = bars[formed]
        if london_date(formed_bar["time"], cfg) != latest_day:
            continue
        origin_time = bars[origin]["time"]
        key = (formed_bar["time"].isoformat(),
               origin_time.isoformat() if hasattr(origin_time, "isoformat")
               else str(origin_time), lo, hi)
        if key in seen:
            continue
        seen.add(key)
        atr_formed = _atr_at(bars, formed)
        reasons: list[str] = []
        if not in_session(formed_bar["time"], cfg):
            reasons.append("formation bar is outside the London session window")
        if atr_formed is None:
            reasons.append("ATR is unavailable at formation")
        out.append({
            "id": _candidate_id(block),
            "side": "bullish",
            "lo": round(lo, 2), "hi": round(hi, 2),
            "origin_index": origin, "formed_index": formed,
            "origin_time": bars[origin]["time"].isoformat(),
            "formed_at": formed_bar["time"].isoformat(),
            "break_kind": block.get("break_kind"),
            "displacement_atr": block.get("displacement_atr"),
            "source": "structure.order_blocks (bullish, displacement break)",
            "atr_at_formation": round(atr_formed, 2) if atr_formed else None,
            "zone_width": round(hi - lo, 2),
            "eligible": not reasons,
            "eligibility_reasons": reasons,
            "london_date": latest_day.isoformat() if latest_day else None,
        })
    out.sort(key=lambda c: c["formed_index"], reverse=True)
    return out


def _checks() -> dict:
    return {key: False for key in CHECK_KEYS}


def walk_candidate(bars: list[dict], candidate: dict, index: int,
                   config: LondonZoneConfig | None = None, *,
                   stop_at_confirmation: bool = False) -> dict:
    """Walk one candidate from formation through `index` on closed bars.

    Pure: only ``bars[:index + 1]`` and bars at/after formation (which are
    all at or before `index`) are read. With ``stop_at_confirmation`` the
    walk freezes at the confirmation bar (used by the backtest collector so
    post-confirmation bars cannot rewrite the recorded plan).
    """
    cfg = config or LondonZoneConfig()
    out = {**candidate}
    checks = _checks()
    lo, hi = float(candidate["lo"]), float(candidate["hi"])
    formed = int(candidate["formed_index"])
    index = max(formed, min(index, len(bars) - 1)) if bars else formed
    out.update({
        "state": CANDIDATE, "checks": checks, "missing": [],
        "tapped_at": None, "tapped_index": None, "tap_count": 0,
        "confirmed_at": None, "confirmed_index": None,
        "invalidated_at": None, "invalidated_index": None,
        "terminal_at": None, "terminal_reason": None,
        "gap_at": None, "plan": None,
        "target_touched_at": None,
    })
    if not candidate.get("eligible", True):
        out["state"] = REJECTED_PLAN
        out["missing"] = list(candidate.get("eligibility_reasons") or
                              ["candidate failed formation eligibility"])
        checks["formed_in_london"] = bool(
            bars and in_session(bars[formed]["time"], cfg))
        return out
    if not bars or formed >= len(bars):
        out["state"] = EXPIRED
        out["missing"] = ["formation bar is not in the supplied bars"]
        return out

    checks["formed_in_london"] = in_session(bars[formed]["time"], cfg)
    checks["in_session"] = checks["formed_in_london"]
    window = session_window(bars[formed]["time"], cfg)
    session_end = window["end"] if window else None
    confirmed = False

    for j in range(formed + 1, index + 1):
        bar = bars[j]
        stamp = _naive_utc(bar.get("time"))
        if stamp is None or session_end is None:
            out.update(state=GAP_RESET, gap_at=bar.get("time") and str(bar.get("time")),
                       terminal_reason="unparseable bar timestamp while tracking")
            break
        if stamp >= session_end:
            out.update(state=EXPIRED,
                       terminal_at=bar["time"].isoformat(), terminal_index=j,
                       terminal_reason=(f"London session ended at "
                                        f"{session_end.isoformat()} UTC"))
            break
        checks["in_session"] = True
        prev_gap = (stamp - _naive_utc(bars[j - 1].get("time"))) \
            if _naive_utc(bars[j - 1].get("time")) else None
        if prev_gap is None or prev_gap != timedelta(minutes=cfg.gap_minutes):
            checks["contiguous_feed"] = False
            out.update(state=GAP_RESET, gap_at=bar["time"].isoformat(),
                       terminal_index=j,
                       terminal_reason=(
                           f"feed gap before bar {bar['time'].isoformat()} "
                           "(expected exact 5-minute M5 spacing)"))
            break
        checks["contiguous_feed"] = True

        tapped = out["tapped_index"] is not None
        if not confirmed:
            if tapped and j - int(out["tapped_index"]) > cfg.confirm_window_bars:
                out.update(state=EXPIRED, terminal_at=bar["time"].isoformat(),
                           terminal_index=j,
                           terminal_reason=(
                               f"no confirmation within {cfg.confirm_window_bars} "
                               "bars of the first tap"))
                break
            if not tapped and j - formed > cfg.max_tap_wait_bars:
                out.update(state=EXPIRED, terminal_at=bar["time"].isoformat(),
                           terminal_index=j,
                           terminal_reason=(
                               f"no tap within {cfg.max_tap_wait_bars} bars "
                               "of formation"))
                break

        # Invalidation wins on any bar, including a would-be confirmation.
        if float(bar["close"]) < lo:
            after = confirmed
            out.update(state=INVALIDATED, invalidated_at=bar["time"].isoformat(),
                       invalidated_index=j,
                       terminal_at=bar["time"].isoformat(), terminal_index=j,
                       terminal_reason=(
                           "closed below the zone low"
                           + (" after confirmation (plan invalidated)" if after
                              else " before confirmation")))
            if after:
                out["invalidated_after_confirmation"] = True
            break

        overlaps = float(bar["low"]) <= hi and float(bar["high"]) >= lo
        if not tapped and overlaps:
            out["tapped_at"] = bar["time"].isoformat()
            out["tapped_index"] = j
            out["tap_count"] = 1
            checks["tapped_closed_overlap"] = True
            tapped = True
        elif tapped and not confirmed and overlaps:
            out["tap_count"] = int(out["tap_count"]) + 1

        if confirmed:
            plan = out.get("plan") or {}
            if plan.get("valid") and plan.get("target") is not None \
                    and out.get("target_touched_at") is None \
                    and float(bar["high"]) >= float(plan["target"]):
                out["target_touched_at"] = bar["time"].isoformat()
            continue

        if tapped and j > int(out["tapped_index"]):
            prev = bars[j - 1]
            checks["tap_before_confirmation"] = True
            checks["bullish_confirmation"] = float(bar["close"]) > float(bar["open"])
            checks["closes_above_zone"] = float(bar["close"]) > hi
            checks["closes_above_prev_high"] = float(bar["close"]) > float(prev["high"])
            checks["confirmation_touches_zone"] = float(bar["low"]) <= hi
            if all(checks[k] for k in (
                    "bullish_confirmation", "closes_above_zone",
                    "closes_above_prev_high", "confirmation_touches_zone")):
                plan = build_plan(bars, lo, hi, j, cfg)
                out["plan"] = plan
                out["confirmed_at"] = bar["time"].isoformat()
                out["confirmed_index"] = j
                checks["plan_levels_valid"] = bool(plan["valid"])
                checks["risk_reward_ok"] = bool(
                    plan["valid"] and plan.get("rr") is not None
                    and plan["rr"] >= cfg.min_r)
                confirmed = True
                out["state"] = CONFIRMED if plan["valid"] else REJECTED_PLAN
                if stop_at_confirmation:
                    out["terminal_at"] = bar["time"].isoformat()
                    out["terminal_index"] = j
                    out["terminal_reason"] = (
                        "confirmation consumed the candidate"
                        if plan["valid"] else
                        "confirmation plan rejected: "
                        + "; ".join(plan["reject_reasons"]))
                    break
                if not plan["valid"]:
                    out.update(terminal_at=bar["time"].isoformat(),
                               terminal_index=j,
                               terminal_reason=("confirmation plan rejected: "
                                                + "; ".join(plan["reject_reasons"])))
                    break

    if out["state"] in (CANDIDATE,):
        if confirmed:
            out["state"] = CONFIRMED if (out.get("plan") or {}).get("valid") \
                else REJECTED_PLAN
        elif out["tapped_index"] is not None:
            out["state"] = TAPPED
    elif confirmed and out["state"] == CANDIDATE:
        out["state"] = CONFIRMED

    # Terminal reason doubles as the dashboard "missing" explanation.
    if out["state"] == CANDIDATE:
        left = cfg.max_tap_wait_bars - (index - formed)
        out["missing"] = ["waiting for a closed M5 tap into the zone",
                          f"{max(left, 0)} bar(s) of tap window left"]
    elif out["state"] == TAPPED:
        left = cfg.confirm_window_bars - (index - int(out["tapped_index"]))
        out["missing"] = ["waiting for a later bullish rejection close above "
                          "the zone and the previous bar's high",
                          f"{max(left, 0)} bar(s) of confirmation window left"]
    elif out["state"] == CONFIRMED:
        out["missing"] = []
    elif out["state"] == REJECTED_PLAN:
        plan = out.get("plan") or {}
        out["missing"] = list(plan.get("reject_reasons") or
                              candidate.get("eligibility_reasons") or
                              ["plan rejected"])
    else:
        out["missing"] = [out.get("terminal_reason") or out["state"]]
    return out


def collect_events(bars: list[dict], config: LondonZoneConfig | None = None,
                   *, progress=None) -> list[dict]:
    """Every candidate formed in `bars`, walked to its terminal outcome.

    Candidates are discovered bar-by-bar through the same formation path the
    dashboard uses, then walked with ``stop_at_confirmation`` so the outcome
    is frozen at the confirmation close. Used by the research harness; a
    candidate whose outcome needs bars beyond the supplied list simply ends
    in its last known state.
    """
    cfg = config or LondonZoneConfig()
    events: list[dict] = []
    seen: set[tuple] = set()
    total = len(bars)
    every = max(1, total // 20) if total else 1
    for i, bar in enumerate(bars):
        if progress is not None and total >= 1000 and i and i % every == 0:
            progress(i, total)
        if not in_session(bar.get("time"), cfg):
            continue
        for cand in formation_candidates(bars, i, cfg):
            if cand["formed_index"] != i:
                continue
            key = (cand["formed_at"], cand["origin_time"], cand["lo"], cand["hi"])
            if key in seen:
                continue
            seen.add(key)
            horizon = min(total - 1,
                          i + cfg.max_tap_wait_bars + cfg.confirm_window_bars + 2)
            events.append(walk_candidate(bars, cand, horizon, cfg,
                                         stop_at_confirmation=True))
    events.sort(key=lambda e: (e["formed_at"], e["lo"]))
    return events


# -------------------------------------------------------------------- evaluate

def _disabled_status(config: LondonZoneConfig, reason: str,
                     bar_time=None, index=None) -> dict:
    return {
        "ready": False, "enabled": False, "research_only": RESEARCH_ONLY,
        "state": DISABLED, "reason": reason, "config": config.summary(),
        "config_error": config.config_error,
        "session": session_summary(bar_time, config) if bar_time is not None
                   else {"date": None, "start_utc": None, "end_utc": None,
                         "in_session": False, "bars_to_end": None},
        "candidates": [], "formation_rejected": [], "candidate": None,
        "plan": None, "checks": _checks(),
        "missing": [reason],
        "alerts": {"enabled": False, "telegram": False,
                   "reason": "dashboard-only research; no Telegram path"},
        "hint": HINT,
        "time": bar_time.isoformat() if hasattr(bar_time, "isoformat") else None,
        "index": index,
    }


def disabled_status(config: LondonZoneConfig | None = None,
                    reason: str = "Waiting for a live MT5 snapshot.") -> dict:
    return _disabled_status(config or LondonZoneConfig(), reason)


# Primary-card selection: a still-live candidate outranks a dead rejected
# one from earlier in the session; terminals fall back by recency.
_PRIORITY = {CONFIRMED: 0, TAPPED: 1, CANDIDATE: 2, REJECTED_PLAN: 3,
             GAP_RESET: 4, INVALIDATED: 5, EXPIRED: 6}


def evaluate(bars: list[dict], index: int | None = None,
             config: LondonZoneConfig | None = None, *,
             feed_fresh: bool = True,
             structure_result: dict | None = None) -> dict:
    """Dashboard block as of the close of `index`. Pure and fail-closed."""
    cfg = config or LondonZoneConfig()
    if not cfg.enabled:
        return _disabled_status(
            cfg, cfg.config_error
            or "London-zone research display is switched off "
               "(GOLD_LONDON_ZONE=0).")
    if not bars:
        return _disabled_status(cfg, "Waiting for closed M5 bars.")
    index = len(bars) - 1 if index is None else max(0, min(index, len(bars) - 1))
    bar = bars[index]
    base = {
        "ready": True, "enabled": True, "research_only": RESEARCH_ONLY,
        "config": cfg.summary(), "config_error": cfg.config_error,
        "session": session_summary(bar["time"], cfg),
        "alerts": {"enabled": False, "telegram": False,
                   "reason": "dashboard-only research; no Telegram path"},
        "hint": HINT, "time": bar["time"].isoformat(), "index": index,
    }
    if not feed_fresh:
        return {**base, "ready": False, "state": STALE,
                "reason": ("Live M5 feed is stale or disconnected; the "
                           "London-zone block is withheld rather than shown "
                           "from old bars."),
                "candidates": [], "candidate": None, "plan": None,
                "checks": _checks(),
                "missing": ["fresh closed M5 bars and quote required"]}
    raw = formation_candidates(bars, index, cfg, structure_result)
    rejected_formation = [{"id": c["id"], "lo": c["lo"], "hi": c["hi"],
                           "formed_at": c["formed_at"],
                           "reasons": c["eligibility_reasons"]}
                          for c in raw if not c.get("eligible")]
    walked = [walk_candidate(bars, cand, index, cfg)
              for cand in raw if cand.get("eligible")]
    walked.sort(key=lambda c: (_PRIORITY.get(c["state"], 9),
                               -int(c["formed_index"])))
    primary = walked[0] if walked else None
    if primary is None:
        state = IDLE if base["session"]["in_session"] else "NO_SESSION"
        reason = ("No eligible bullish London demand candidate on the "
                  "current London date." if base["session"]["in_session"]
                  else "Outside the configured London session window "
                       f"({cfg.session_start_label}–{cfg.session_end_label} "
                       f"{cfg.tz_name}); no candidate is tracked.")
        if rejected_formation:
            reason += " Formation-rejected: " + rejected_formation[0]["reasons"][0] \
                if rejected_formation[0]["reasons"] else reason
        return {**base, "state": state, "reason": reason, "candidates": [],
                "formation_rejected": rejected_formation,
                "candidate": None, "plan": None, "checks": _checks(),
                "missing": [reason]}
    return {**base, "state": primary["state"],
            "reason": primary.get("terminal_reason") or primary["state"],
            "candidates": walked, "formation_rejected": rejected_formation,
            "candidate": primary,
            "plan": primary.get("plan"), "checks": primary.get("checks") or _checks(),
            "missing": primary.get("missing") or []}
