"""Buy/sell zone calls — the two-step "pay attention, then NOW" lifecycle.

A trader friend's premium channel works in two messages: first a *watch*
call ("Looking for SELLS — pay attention. SELL ZONE RANGE: 3661–3671. Wait
for the SELL NOW text"), and only later, when price actually reached the
zone and rejected from it, a *now* call with the tightened entry range, the
stop and the three targets. This module is that lifecycle, computed from
this dashboard's own closed-bar data instead of a human's chart read:

    WATCHING -> IN_ZONE (tapped) -> CONFIRMED (BUY NOW / SELL NOW)

* **WATCHING** ("pay attention") — a buy/sell zone is identified below/above
  price and price has not tapped it yet on a closed M5 bar.
* **IN_ZONE** ("wait for confirmation") — a closed bar has tapped the zone.
  The tap bar itself can never confirm: a later closed bar must reject the
  zone (wick through its level, strong close back across it).
* **CONFIRMED** — the rejection close printed. A plan is frozen at that
  close: a tightened entry range (inner 60% of the zone), a stop beyond the
  far edge plus a buffer, and three targets (opposing confirmed swings when
  they exist, labelled R projections otherwise). The headline only says
  "BUY NOW / SELL NOW" while the live mid is still inside the entry range
  and the spread is acceptable. A confirmed call stops being enterable for
  good once its first target has traded, or price has run more than
  ``CHASE_ATR`` x ATR past the range (**MISSED — do not chase**). It is over
  once the stop has traded or the feed has a gap.

Zone sources (all descriptive, all on closed M5 bars)
------------------------------------------------------
1. Prior-value zones from the live zone guide (`guide.py` via
   `live_guide.compute`): previous VAL/VAH, LVNs and acceptance retests.
   These are the highest priority and carry the guide's own stop/targets.
   A zone stays as it was when the guide first offered it that session.
2. M5 order-block candidates from `structure.read` (last opposing candle
   before a displaced BOS/CHoCH).
3. M5 FVGs (the `structure.gap_at` definition). A filled gap ends the zone
   unless the bar that filled it is also the rejection close.

Timeframes, honestly: the *location* comes from prior-day value and M5
structure, the *bias* checks shown alongside come from M15/H1 trend and the
M5 7-vote consensus, and the *trigger* is a closed M5 rejection candle. M1
is never a trigger here. Nothing is an order, nothing is account-risk
verified, and a "NOW" headline is a zone-confirmation statement — not trade
approval and not a promise. This block joins no vote and opens no timing
or paper path, and sends no Telegram message itself. One downstream
exception, in `live_alerts` (not here): when journaling is enabled
(`GOLD_JOURNAL=1`), the worker records the first BUY/SELL NOW of each
candidate as a hypothetical journal entry (source ``ZONE_CALL``) so the
calls can be reviewed later — the pure evaluation above is unchanged.

Non-repainting contract (same as `london_zone` / `choch`): everything is
read through an explicit `index` on closed bars. A zone's edges are fixed on
the bar that armed it and a plan's levels on the bar that confirmed it, so a
later bar can advance or end a call but not rewrite it. The one input that is
not a closed-bar fact is a live quote that touched a stop, target or chase
limit and came back; the caller's `CallMemory` remembers that.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from . import entries, guide, levels, structure

WATCHING = "WATCHING"
IN_ZONE = "IN_ZONE"
CONFIRMED = "CONFIRMED"
REJECTED_PLAN = "REJECTED_PLAN"
INVALIDATED = "INVALIDATED"
EXPIRED = "EXPIRED"
GAP_RESET = "GAP_RESET"
IDLE = "IDLE"
STALE = "STALE"
DISABLED = "DISABLED"

TERMINAL = frozenset({REJECTED_PLAN, INVALIDATED, EXPIRED, GAP_RESET})
# Why a confirmed call can no longer be entered, most serious first.
SPENT_ORDER = ("stop", "tp1", "opposed", "missed")
SWITCHED_OFF = "Zone-call display is switched off (GOLD_ZONE_CALLS=0)."

HINT = (
    "Zone calls are a read-only two-step lifecycle on closed M5 bars: "
    "PAY ATTENTION (zone identified) -> IN ZONE (tapped, wait) -> "
    "BUY/SELL NOW (rejection close confirmed, price still in the entry "
    "range). A NOW headline is not trade approval: account equity, broker "
    "contract and actual-fill risk are not verified by this dashboard, no "
    "order is placed, and a confirmed call whose price has run away is "
    "MISSED — do not chase it."
)

# --- lifecycle windows (in closed M5 bars) ----------------------------------
MAX_WAIT_BARS = 72        # 6 h for price to tap an armed zone
CONFIRM_WINDOW_BARS = 12  # 1 h after the tap for the rejection close
CONFIRM_TTL_BARS = 12     # a confirmation stays actionable for 1 h
# --- plan -------------------------------------------------------------------
STOP_BUFFER_ATR = 0.15
STOP_BUFFER_ABS = 0.10
MIN_RISK_ATR = 0.5        # tighter than this is spread/noise, not a stop
MAX_RISK_ATR = 3.5        # wider than this is undisciplined
ENTRY_TRIM = 0.20         # entry range = inner 60% of the zone
STRONG_CLOSE_LO = 0.40    # sell confirmation: close in lower 40% of range
STRONG_CLOSE_HI = 0.60    # buy confirmation: close in upper 40% of range
CHASE_ATR = 0.5           # farther than this past the range = missed, no chase
SPREAD_MAX_ATR = 0.25     # same spread hygiene as the entry-timing gate
MAX_CANDIDATES = 6
MEMORY_LIMIT = 512        # a trading date is at most ~276 M5 bars


@dataclass(frozen=True)
class ZoneCallConfig:
    """Predeclared parameters. Defaults are code, not screenshots."""

    enabled: bool = True
    # BUY NOW / SELL NOW. The server leaves them off unless GOLD_SIGNALS=1:
    # tested zones held no more often than random levels (docs/research-notes.md).
    signals: bool = True
    max_wait_bars: int = MAX_WAIT_BARS
    confirm_window_bars: int = CONFIRM_WINDOW_BARS
    confirm_ttl_bars: int = CONFIRM_TTL_BARS
    stop_buffer_atr: float = STOP_BUFFER_ATR
    stop_buffer_abs: float = STOP_BUFFER_ABS
    entry_trim: float = ENTRY_TRIM
    min_risk_atr: float = MIN_RISK_ATR
    max_risk_atr: float = MAX_RISK_ATR
    chase_atr: float = CHASE_ATR
    strength: int = 3
    config_error: str | None = None

    def __post_init__(self) -> None:
        if self.max_wait_bars < 1 or self.confirm_window_bars < 1 \
                or self.confirm_ttl_bars < 1:
            raise ValueError("zone-call windows must be at least 1 bar")
        if not 0.0 <= self.entry_trim < 0.5:
            raise ValueError("entry_trim must be in [0, 0.5)")
        if self.stop_buffer_atr < 0 or self.stop_buffer_abs < 0:
            raise ValueError("stop buffers must be >= 0")
        if self.min_risk_atr <= 0 or self.max_risk_atr <= self.min_risk_atr:
            raise ValueError("risk bounds are inconsistent")
        if self.chase_atr < 0:
            raise ValueError("chase_atr must be >= 0")

    def summary(self) -> dict:
        return {
            "enabled": bool(self.enabled),
            "signals": bool(self.signals),
            "max_wait_bars": int(self.max_wait_bars),
            "confirm_window_bars": int(self.confirm_window_bars),
            "confirm_ttl_bars": int(self.confirm_ttl_bars),
            "stop_buffer_atr": float(self.stop_buffer_atr),
            "stop_buffer_abs": float(self.stop_buffer_abs),
            "entry_trim": float(self.entry_trim),
            "min_risk_atr": float(self.min_risk_atr),
            "max_risk_atr": float(self.max_risk_atr),
            "chase_atr": float(self.chase_atr),
        }


def _env_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    token = raw.strip().lower()
    if token in ("1", "true", "yes", "on"):
        return True
    if token in ("0", "false", "no", "off"):
        return False
    return default


def config_from_env() -> ZoneCallConfig:
    """Server config. ``GOLD_ZONE_CALLS=0`` is the kill switch;
    ``GOLD_SIGNALS=1`` turns BUY/SELL NOW on."""
    try:
        return ZoneCallConfig(
            enabled=_env_bool(os.environ.get("GOLD_ZONE_CALLS"), True),
            signals=_env_bool(os.environ.get("GOLD_SIGNALS"), False))
    except ValueError as exc:  # pragma: no cover - defaults are valid
        return replace(ZoneCallConfig(), enabled=False, config_error=str(exc))


def _remember(store: dict, key, value) -> None:
    store[key] = value
    while len(store) > MEMORY_LIMIT:
        del store[next(iter(store))]


class CallMemory:
    """What one closed-bar read cannot know by itself, kept by the caller.

    * why a confirmed call can no longer be entered: a live quote can touch a
      stop, target or chase limit and come back before the M5 bar closes, and
      the call must not light NOW again when it does;
    * each confirmed call's plan as first built, so its levels cannot move when
      an old swing drops out of the bridge's sliding window;
    * past guide zones, cached because rebuilding them calls the guide once
      for every closed bar of the trading date.

    Bounded, in-process and safe to share between the web and alert threads.
    A restart loses the intrabar touches and rebuilds plans from the window.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._spent: dict[str, str] = {}
        self._offers: dict[tuple, list | None] = {}
        self._plans: dict[tuple, dict] = {}

    def spent(self, cid: str) -> str | None:
        with self._lock:
            return self._spent.get(cid)

    def mark_spent(self, cid: str, reason: str) -> None:
        with self._lock:
            _remember(self._spent, cid, reason)

    def plan(self, key: tuple, built: dict) -> dict:
        """The plan first built for this confirmation."""
        with self._lock:
            if key not in self._plans:
                _remember(self._plans, key, built)
            return dict(self._plans[key])

    def offers(self, key: tuple, build) -> list | None:
        with self._lock:
            if key in self._offers:
                return self._offers[key]
        value = build()
        with self._lock:
            _remember(self._offers, key, value)
        return value


# --------------------------------------------------------------------- helpers

def _digits(point_size) -> int:
    try:
        text = f"{float(point_size or 0.01):.8f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return 2
    return max(0, min(6, len(text.partition(".")[2])))


def _fmt(value, digits: int = 2) -> str:
    return f"{float(value):.{digits}f}" if value is not None else "—"


def _naive_utc(value) -> datetime | None:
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
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _iso(value) -> str | None:
    stamp = _naive_utc(value)
    return stamp.isoformat() if stamp else None


def _atr_at(bars: list[dict], index: int) -> float | None:
    if not bars or index < 1:
        return None
    index = min(index, len(bars) - 1)
    return entries._atr(bars[max(0, index - entries.ATR_N):index + 1])


def _close_position(bar: dict) -> float:
    span = float(bar["high"]) - float(bar["low"])
    if span <= 0:
        return 0.5
    return (float(bar["close"]) - float(bar["low"])) / span


def _trading_date_start(bars: list[dict], index: int) -> int:
    """First bar of the trading date (18:00-17:00 ET) containing bar `index`."""
    day = levels.session_of(bars[index]["time"])[1]
    j = index
    while j > 0 and levels.session_of(bars[j - 1]["time"])[1] == day:
        j -= 1
    return j


def _checks() -> dict:
    return {"zone_formed": False, "tapped": False,
            "confirmation_after_tap": False, "rejection_close": False,
            "strong_close": False, "contiguous_feed": True,
            "plan_levels_valid": False}


# ------------------------------------------------------------------ candidates

def _candidate(side: str, source: str, kind: str, lo: float, hi: float,
               level: float, formed_index: int, formed_at, priority: int,
               detail: str = "", guide_plan: dict | None = None) -> dict:
    return {
        "id": f"{source}|{side}|{lo:.2f}|{hi:.2f}|{_iso(formed_at) or formed_index}",
        "side": side, "source": source, "kind": kind,
        "lo": round(float(lo), 2), "hi": round(float(hi), 2),
        "level": round(float(level), 2),
        "formed_index": int(formed_index), "formed_at": _iso(formed_at),
        "priority": int(priority), "detail": detail,
        "guide_plan": guide_plan,
    }


def _guide_offers(result: dict | None) -> list[dict] | None:
    """The guide's usable zones, or None when the guide could not evaluate."""
    if not (result or {}).get("ok"):
        return None
    offers: list[dict] = []
    for z in result.get("zones") or []:
        side = z.get("side")
        if side not in ("long", "short"):
            continue
        try:
            lo, hi = float(z["lo"]), float(z["hi"])
        except (KeyError, TypeError, ValueError):
            continue
        status = str(z.get("status") or "")
        if lo >= hi or "invalid" in status or "burned" in status:
            continue
        kind = str(z.get("kind") or "prior value")
        level = float(z.get("level") or (lo + hi) / 2)
        guide_plan = None
        if z.get("stop") is not None and z.get("t1") is not None:
            guide_plan = {
                "stop": float(z["stop"]),
                "targets": [float(z[k]) for k in ("t1", "t2", "t3")
                            if z.get(k) is not None],
                "target_sources": [z.get(f"t{i}_source") or "level"
                                   for i in (1, 2, 3) if z.get(f"t{i}") is not None],
                "stop_basis": "guide: beyond HVN/value edge + buffer",
            }
        # The zone's identity across bars: its width and test count move,
        # the prior-session level it is built on does not.
        offers.append({"key": (side, kind.split(" (")[0], round(level, 2)),
                       "side": side, "kind": kind, "lo": lo, "hi": hi,
                       "level": level, "guide_plan": guide_plan})
    return offers


def _prior_value_candidates(bars: list[dict], index: int,
                            zone_guide: dict | None,
                            memory: CallMemory) -> list[dict]:
    """Prior-value zones the guide has offered during this trading date.

    The guide recomputes zone width, stop and targets from the newest ATR and
    the developing session on every bar. Read that way a zone would change
    identity from bar to bar, so its edges are fixed on the bar the guide
    first offered it in that session (a zone arms once overnight and again for
    the New York day), and a confirmation uses the stop and targets the guide
    showed on (or last before) the confirming bar. A call made just before a
    session opens stays tracked after it.
    """
    current = _guide_offers(zone_guide)
    if current is None:
        return []
    start = _trading_date_start(bars, index)
    history: list[tuple[int, list[dict]]] = []
    for j in range(start, index):
        bar = bars[j]
        key = (bar["time"], bar["open"], bar["high"], bar["low"],
               bar["close"], j - start)
        offers = memory.offers(
            key, lambda j=j: _guide_offers(guide.compute(bars, j)))
        if offers is not None:
            history.append((j, offers))
    # With no earlier bar the guide could evaluate, the current zones count
    # from the date's first bar.
    history.append((index if history else start, current))

    armed: dict[tuple, dict] = {}
    plans: dict[tuple, list] = {}
    for j, offers in history:
        session = levels.session_of(bars[j]["time"])
        for offer in offers:
            zone = armed.setdefault((offer["key"], session),
                                    {**offer, "formed": j})
            zone["kind"] = offer["kind"]
            if offer["guide_plan"] is not None:
                plans.setdefault(offer["key"], []).append(
                    (j, offer["guide_plan"]))

    offered_now = {offer["key"] for offer in current}
    out = []
    for (key, _session), zone in armed.items():
        formed = zone["formed"]
        known = plans.get(key) or []
        cand = _candidate(
            zone["side"], "prior_value", zone["kind"], zone["lo"], zone["hi"],
            zone["level"], formed, bars[formed]["time"], 3,
            "prior-session value zone (live zone guide)",
            known[-1][1] if known else None)
        cand["guide_plans"] = known
        cand["offered_now"] = key in offered_now
        out.append(cand)
    return out


def _fvg_candidates(bars: list[dict], index: int,
                    cfg: ZoneCallConfig) -> list[dict]:
    """Recent M5 gaps, including ones price has since filled.

    `structure.fvgs` drops a gap as soon as a wick reaches its far edge, which
    also drops it on the very bar that swept the gap and rejected it. Here the
    walk decides what a fill means. Each gap's size floor uses the ATR of the
    bar that completed it, so later volatility cannot add or remove a gap.
    """
    out = []
    lookback = (cfg.max_wait_bars + cfg.confirm_window_bars
                + cfg.confirm_ttl_bars)
    for j in range(max(2, index - lookback), index + 1):
        gap = structure.gap_at(bars, j, _atr_at(bars, j))
        if gap is None:
            continue
        filled = next((k for k in range(j + 1, index + 1)
                       if structure.fills_gap(gap, bars[k])), None)
        # Filled longer ago than a confirmation stays actionable: no live
        # call can depend on it any more.
        if filled is not None and index - filled > cfg.confirm_ttl_bars:
            continue
        side = "long" if gap["side"] == "bullish" else "short"
        out.append(_candidate(
            side, "fvg", "FVG (M5)", gap["lo"], gap["hi"],
            (gap["lo"] + gap["hi"]) / 2, j, bars[j]["time"], 1,
            "three-bar imbalance"))
    return out


def candidates_from(bars: list[dict], index: int, *,
                    zone_guide: dict | None = None,
                    structure_result: dict | None = None,
                    memory: CallMemory | None = None,
                    config: ZoneCallConfig | None = None) -> list[dict]:
    """Every buy/sell zone known at `index`, before the walk.

    Nothing is de-duplicated or capped here: which overlapping zone to keep
    depends on which of them are still alive (see `evaluate`).
    """
    if not bars or not 0 <= index < len(bars):
        return []
    cfg = config or ZoneCallConfig()

    # 1) Prior-value zones (previous VAL/VAH, LVNs, acceptance retests).
    out = _prior_value_candidates(bars, index, zone_guide,
                                  memory or CallMemory())

    st = structure_result or {}
    if st.get("ready"):
        # 2) M5 order-block candidates (bullish block = buy zone below).
        for block in st.get("order_blocks") or []:
            if block.get("status") == "invalidated":
                continue
            side = "long" if block.get("side") == "bullish" else \
                "short" if block.get("side") == "bearish" else None
            try:
                lo, hi = float(block["low"]), float(block["high"])
                formed = int(block["formed_index"])
            except (KeyError, TypeError, ValueError):
                continue
            if side is None or lo >= hi or not 0 <= formed <= index:
                continue
            out.append(_candidate(
                side, "order_block", "Order block (M5)", lo, hi, (lo + hi) / 2,
                formed, block.get("formed_at") or bars[formed]["time"], 2,
                str(block.get("detail") or "last opposing candle before a "
                                           "displaced structure break")))

        # 3) M5 fair-value gaps (bullish FVG = buy zone below).
        out.extend(_fvg_candidates(bars, index, cfg))
    return out


# ------------------------------------------------------------------------ plan

def _opposing_swings(bars: list[dict], index: int, side: str,
                     strength: int) -> list[float]:
    targets = []
    for pivot in structure.swings(bars[:index + 1], strength):
        if pivot["confirmed_at"] > index:
            continue
        if side == "long" and pivot["kind"] == "high":
            targets.append(float(pivot["price"]))
        elif side == "short" and pivot["kind"] == "low":
            targets.append(float(pivot["price"]))
    return sorted(set(targets))


def build_plan(bars: list[dict], cand: dict, confirm_index: int,
               config: ZoneCallConfig | None = None) -> dict:
    """Entry range / SL / TPs frozen at the confirmation close (pure)."""
    cfg = config or ZoneCallConfig()
    side = cand["side"]
    sign = 1.0 if side == "long" else -1.0
    lo, hi = float(cand["lo"]), float(cand["hi"])
    bar = bars[confirm_index]
    atr = _atr_at(bars, confirm_index)
    reasons: list[str] = []

    if atr is None:
        reasons.append("ATR is unavailable at the confirmation bar")
        buffer = cfg.stop_buffer_abs
    else:
        buffer = max(cfg.stop_buffer_abs, cfg.stop_buffer_atr * atr)

    guide_plan = cand.get("guide_plan") or {}
    guide_stop = guide_plan.get("stop")
    if guide_stop is not None and sign * (float(guide_stop) - lo) < 0 \
            and (side == "long" and float(guide_stop) < lo
                 or side == "short" and float(guide_stop) > hi):
        stop = round(float(guide_stop), 2)
        stop_basis = guide_plan.get("stop_basis") or "guide stop"
    else:
        stop = round(lo - buffer if side == "long" else hi + buffer, 2)
        stop_basis = (f"zone {'low' if side == 'long' else 'high'} "
                      f"{lo if side == 'long' else hi:.2f} "
                      f"{'-' if side == 'long' else '+'} max({cfg.stop_buffer_abs:.2f}, "
                      f"{cfg.stop_buffer_atr:.2f} x ATR)")

    observed_spread = float(bar.get("spread") or 0.0)
    # Reference entry is the zone midpoint, inside the tightened entry
    # range — the "SELL RANGE: 3663–3669" of the two-step call. Pricing the
    # entry off the confirmation close instead would put it *outside* (for
    # a buy, above) the zone it just rejected from, inflating the distance
    # to a stop beyond the far edge and rejecting most honest zones. The
    # NOW gate separately requires the live mid to be inside the range, so
    # this reference is always within half a range-width of live price
    # whenever the call is actually actionable. It is a reference, not a
    # claimed fill: the real fill is the live bid/ask plus spread/slippage.
    entry = round((lo + hi) / 2.0, 2)
    if sign * (stop - entry) >= 0:
        reasons.append("invalid levels: stop is not on the risk side of entry")
        stop = round(entry - sign * max(buffer, 0.01), 2)
    risk = round(abs(entry - stop), 2)
    if atr:
        if risk < cfg.min_risk_atr * atr:
            reasons.append(f"risk {risk:.2f} is below {cfg.min_risk_atr:.1f} x ATR "
                           "(inside spread/noise)")
        if risk > cfg.max_risk_atr * atr:
            reasons.append(f"risk {risk:.2f} exceeds {cfg.max_risk_atr:.1f} x ATR "
                           "(undisciplined stop distance)")

    # Targets: guide levels / opposing confirmed swings first (nearest
    # first), R projections only where no real level pays enough. Every
    # target is labelled with where it came from — no invented precision.
    guide_targets = [float(t) for t in guide_plan.get("targets") or []]
    levels_pool = guide_targets or _opposing_swings(
        bars, confirm_index, side, cfg.strength)
    ordered = sorted({round(t, 2) for t in levels_pool
                      if sign * (t - entry) > 0}, key=lambda t: sign * (t - entry))

    def _rr(price: float) -> float:
        return sign * (price - entry) / risk if risk > 0 else 0.0

    targets: list[float] = []
    sources: list[str] = []
    need = ((0.8, 1.0), (1.3, 1.5), (2.0, 2.0))  # (min R at a level, fallback R)
    for min_r, fallback_r in need:
        level_target = next((t for t in ordered
                             if _rr(t) >= min_r and sign * (t - entry) > 0
                             and (not targets or sign * (t - targets[-1]) > 0)),
                            None)
        if level_target is not None:
            targets.append(level_target)
            sources.append("guide level" if guide_targets else "structure swing")
        else:
            proj = entry + sign * fallback_r * risk
            if targets:
                proj = max(proj, targets[-1] + sign * max(risk * 0.25,
                                                          (atr or 0) * 0.05),
                           key=lambda v: sign * v)
            targets.append(round(proj, 2))
            sources.append(f"{fallback_r:.1f}R projection")
    # Guarantee strictly increasing targets after rounding.
    for i in range(1, len(targets)):
        if sign * (targets[i] - targets[i - 1]) <= 0:
            targets[i] = round(targets[i - 1] + sign * 0.01, 2)

    trim = (hi - lo) * cfg.entry_trim
    return {
        "side": side,
        "entry": entry,
        "entry_basis": ("zone midpoint inside the entry range (reference "
                        "only, not a fill — the real fill is the live "
                        "bid/ask plus spread and slippage)"),
        "observed_spread_at_confirmation": round(observed_spread, 4),
        "confirmed_close": round(float(bar["close"]), 2),
        "entry_range": {
            "lo": round(lo + trim, 2), "hi": round(hi - trim, 2),
            "basis": "inner 60% of the zone (20% trimmed from each edge) — "
                     "only act while live price is inside this range",
        },
        "stop": stop, "stop_basis": stop_basis,
        "targets": targets, "target_sources": sources,
        "risk": risk,
        "rr": [round(_rr(t), 2) if risk > 0 else None for t in targets],
        "atr_at_confirmation": round(atr, 2) if atr else None,
        "valid": not reasons,
        "reject_reasons": reasons,
    }


# ------------------------------------------------------------------------ walk

def _past_range(side: str, price: float, entry_range: dict) -> float:
    """How far `price` has run beyond the entry range, in the profit direction."""
    if side == "long":
        return price - float(entry_range["hi"])
    return float(entry_range["lo"]) - price


def walk_candidate(bars: list[dict], cand: dict, index: int,
                   config: ZoneCallConfig | None = None,
                   memory: CallMemory | None = None) -> dict:
    """Walk one candidate from formation through `index` on closed bars (pure).

    Lifecycle on closed M5 bars, strictly in bar order:

    * **tap** — first bar after formation overlapping the zone that does not
      close through its far edge;
    * **confirmation** — a *later* bar that still touches the zone, wicks
      through the zone level and closes back across it with a strong close
      (buy: close > open, close in the upper 40% of its range; sell mirror).
      The tap bar itself can never confirm;
    * **invalidation** — any closed bar (before or after confirmation)
      closing through the far edge, or trading the stop after confirmation;
    * **gap fill** (FVG only) — before confirmation, a bar that reaches the
      gap's far edge without being the rejection close ends the zone;
    * **expiry** — no tap within ``max_wait_bars``, no confirmation within
      ``confirm_window_bars`` of the tap, or the confirmation TTL lapses;
    * **gap reset** — any non-5-minute spacing while the zone or call is live.

    A call that is still live can stop being enterable: ``spent`` is "tp1"
    once a later bar trades the first target, or "missed" once price has run
    more than ``chase_atr`` x ATR past the entry range.
    """
    cfg = config or ZoneCallConfig()
    out = {**cand}
    guide_plans = out.pop("guide_plans", None)
    side = cand["side"]
    long_side = side == "long"
    lo, hi = float(cand["lo"]), float(cand["hi"])
    level = float(cand["level"])
    formed = int(cand["formed_index"])
    index = max(formed, min(index, len(bars) - 1)) if bars else formed
    checks = _checks()
    checks["zone_formed"] = bool(bars and 0 <= formed < len(bars))
    out.update({
        "state": WATCHING, "checks": checks, "missing": [],
        "tapped_at": None, "tapped_index": None, "tap_count": 0,
        "confirmed_at": None, "confirmed_index": None,
        "invalidated_at": None, "invalidated_index": None,
        "terminal_at": None, "terminal_index": None, "terminal_reason": None,
        "plan": None, "targets_touched": [], "spent": None,
    })
    if not checks["zone_formed"]:
        out.update(state=EXPIRED,
                   missing=["formation bar is not in the supplied bars"])
        return out

    confirmed = False
    chase = None          # distance past the entry range that counts as missed
    ran_away = False
    for j in range(formed + 1, index + 1):
        bar = bars[j]
        stamp = _naive_utc(bar.get("time"))
        prev_stamp = _naive_utc(bars[j - 1].get("time"))
        if stamp is None or prev_stamp is None \
                or stamp - prev_stamp != timedelta(minutes=5):
            checks["contiguous_feed"] = False
            out.update(state=GAP_RESET, gap_at=_iso(bar.get("time")),
                       terminal_at=_iso(bar.get("time")), terminal_index=j,
                       terminal_reason=(
                           "feed gap after confirmation — what traded in the "
                           "gap is unknown, so the call is withdrawn"
                           if confirmed else
                           "feed gap while the zone was live (expected "
                           "exact 5-minute M5 spacing) — zone re-arm needed"))
            break

        high, low = float(bar["high"]), float(bar["low"])
        close = float(bar["close"])
        if confirmed:
            stop = float(out["plan"]["stop"])
            if (low <= stop) if long_side else (high >= stop):
                after = " after TP1 had traded" \
                    if "TP1" in out["targets_touched"] else ""
                out.update(state=INVALIDATED,
                           invalidated_at=_iso(bar["time"]), invalidated_index=j,
                           terminal_at=_iso(bar["time"]), terminal_index=j,
                           terminal_reason=(
                               f"the stop {stop:.2f} traded{after} — this call "
                               "is over"),
                           invalidated_after_confirmation=True)
                break
        # Invalidation wins on any bar, including a would-be confirmation.
        closed_through = close < lo if long_side else close > hi
        if closed_through and not confirmed:
            out.update(state=INVALIDATED,
                       invalidated_at=_iso(bar["time"]), invalidated_index=j,
                       terminal_at=_iso(bar["time"]), terminal_index=j,
                       terminal_reason=(
                           f"closed {'below' if long_side else 'above'} the zone "
                           f"{'low' if long_side else 'high'} "
                           f"{lo if long_side else hi:.2f}"))
            break
        if closed_through and confirmed:
            out.update(state=INVALIDATED,
                       invalidated_at=_iso(bar["time"]), invalidated_index=j,
                       terminal_at=_iso(bar["time"]), terminal_index=j,
                       terminal_reason=(
                           "closed through the zone far edge after confirmation "
                           "— plan invalidated"),
                       invalidated_after_confirmation=True)
            break

        overlaps = float(bar["low"]) <= hi and float(bar["high"]) >= lo
        tapped = out["tapped_index"] is not None
        if overlaps and not tapped:
            out["tapped_at"] = _iso(bar["time"])
            out["tapped_index"] = j
            out["tap_count"] = 1
            checks["tapped"] = True
            tapped = True
        elif overlaps and tapped and not confirmed:
            out["tap_count"] = int(out["tap_count"]) + 1

        if confirmed:
            plan = out.get("plan") or {}
            for k, target in enumerate(plan.get("targets") or [], 1):
                hit = float(bar["high"]) >= target if long_side \
                    else float(bar["low"]) <= target
                if hit and f"TP{k}" not in out["targets_touched"]:
                    out["targets_touched"].append(f"TP{k}")
            if chase is not None and _past_range(
                    side, high if long_side else low,
                    plan["entry_range"]) > chase:
                ran_away = True
            if j - int(out["confirmed_index"]) > cfg.confirm_ttl_bars:
                out.update(state=EXPIRED,
                           terminal_at=_iso(bar["time"]), terminal_index=j,
                           terminal_reason=(
                               f"confirmation is older than the "
                               f"{cfg.confirm_ttl_bars}-bar action window — "
                               "do not chase it now"))
                break
            continue

        if not tapped and j - formed > cfg.max_wait_bars:
            out.update(state=EXPIRED,
                       terminal_at=_iso(bar["time"]), terminal_index=j,
                       terminal_reason=(
                           f"no tap within {cfg.max_wait_bars} closed bars "
                           "of the zone forming"))
            break
        if tapped and j - int(out["tapped_index"]) > cfg.confirm_window_bars:
            out.update(state=EXPIRED,
                       terminal_at=_iso(bar["time"]), terminal_index=j,
                       terminal_reason=(
                           f"no rejection confirmation within "
                           f"{cfg.confirm_window_bars} bars of the tap — "
                           "the zone moment has passed"))
            break

        if tapped and j > int(out["tapped_index"]) and overlaps:
            pos = _close_position(bar)
            if long_side:
                rejection = float(bar["low"]) < level < close \
                    and close > float(bar["open"])
                strong = pos >= STRONG_CLOSE_HI
            else:
                rejection = float(bar["high"]) > level > close \
                    and close < float(bar["open"])
                strong = pos <= STRONG_CLOSE_LO
            checks["rejection_close"] = bool(rejection)
            checks["strong_close"] = bool(rejection and strong)
            if rejection and strong:
                checks["confirmation_after_tap"] = True
                if guide_plans:
                    known = [p for i, p in guide_plans if i <= j]
                    out["guide_plan"] = known[-1] if known else None
                plan = build_plan(bars, out, j, cfg)
                if memory is not None:
                    plan = memory.plan((out["id"], _iso(bar["time"])), plan)
                out["plan"] = plan
                out["confirmed_at"] = _iso(bar["time"])
                out["confirmed_index"] = j
                checks["plan_levels_valid"] = bool(plan["valid"])
                confirmed = True
                if not plan["valid"]:
                    out.update(state=REJECTED_PLAN,
                               terminal_at=_iso(bar["time"]), terminal_index=j,
                               terminal_reason=("confirmation plan rejected: "
                                                + "; ".join(plan["reject_reasons"])))
                    break
                out["state"] = CONFIRMED
                # A confirming close already at or past a target leaves
                # nothing to enter for, exactly as a later bar trading it.
                sign = 1.0 if long_side else -1.0
                out["targets_touched"] = [
                    f"TP{k}" for k, target in enumerate(plan["targets"], 1)
                    if sign * (close - target) >= 0]
                atr = _atr_at(bars, j)
                if atr:
                    chase = cfg.chase_atr * atr
                    ran_away = _past_range(
                        side, close, plan["entry_range"]) > chase

        if not confirmed and cand.get("source") == "fvg" \
                and ((low <= lo) if long_side else (high >= hi)):
            out.update(state=INVALIDATED,
                       invalidated_at=_iso(bar["time"]), invalidated_index=j,
                       terminal_at=_iso(bar["time"]), terminal_index=j,
                       terminal_reason=(
                           "the gap was filled without a rejection close"))
            break

    if out["state"] == CONFIRMED:
        if "TP1" in out["targets_touched"]:
            out["spent"] = "tp1"
        elif ran_away:
            out["spent"] = "missed"

    if out["state"] == WATCHING:
        if out["tapped_index"] is not None and not confirmed:
            out["state"] = IN_ZONE
        elif confirmed:
            out["state"] = CONFIRMED

    # "Missing" doubles as the dashboard's "what are we waiting for" text.
    if out["state"] == WATCHING:
        left = cfg.max_wait_bars - (index - formed)
        out["missing"] = [
            f"Wait for price to tap {lo:.2f}–{hi:.2f} on a closed M5 bar",
            f"{max(left, 0)} bar(s) of watch window left"]
    elif out["state"] == IN_ZONE:
        left = cfg.confirm_window_bars - (index - int(out["tapped_index"]))
        out["missing"] = [
            f"Wait for a later closed M5 rejection candle (wick through "
            f"{level:.2f}, strong close back across it) — the tap alone is "
            "not a call",
            f"{max(left, 0)} bar(s) of confirmation window left"]
    elif out["state"] == CONFIRMED:
        out["missing"] = []
    elif out["state"] == REJECTED_PLAN:
        plan = out.get("plan") or {}
        out["missing"] = list(plan.get("reject_reasons")
                              or ["confirmation plan rejected"])
    else:
        out["missing"] = [out.get("terminal_reason") or out["state"]]
    return out


# -------------------------------------------------------------------- evaluate

def _disabled_status(config: ZoneCallConfig, reason: str,
                     bar_time=None, index=None, state: str = DISABLED) -> dict:
    return {
        "ready": False, "enabled": bool(config.enabled),
        "state": state, "reason": reason,
        "config": config.summary(), "config_error": config.config_error,
        "signals": config.signals,
        "headline": "⏳ WAIT · ZONE CALLS UNAVAILABLE",
        "sub": reason, "call_text": "",
        "primary": None, "candidates": [], "missing": [reason],
        "hint": HINT,
        "time": _iso(bar_time), "index": index,
        "atr": None, "mid": None, "spread": None,
    }


def disabled_status(config: ZoneCallConfig | None = None,
                    reason: str = "Waiting for a live MT5 snapshot.") -> dict:
    cfg = config or ZoneCallConfig()
    if not cfg.enabled:
        reason = cfg.config_error or SWITCHED_OFF
    return _disabled_status(cfg, reason)


def _side_word(side: str) -> str:
    return "BUY" if side == "long" else "SELL"


def _other_side(side_word: str) -> tuple[str, str]:
    """The call that can oppose this one, and where its zone sits."""
    return ("SELL", "above") if side_word == "BUY" else ("BUY", "below")


def _call_text(cand: dict, digits: int, *, now: bool = False,
               missed: bool = False) -> str:
    side_word = _side_word(cand["side"])
    emoji = "🟢" if cand["side"] == "long" else "🔴"
    lo, hi = _fmt(cand["lo"], digits), _fmt(cand["hi"], digits)
    state = cand["state"]
    if state == CONFIRMED and cand.get("plan"):
        plan = cand["plan"]
        er = plan["entry_range"]
        if now:
            tps = " / ".join(_fmt(t, digits) for t in plan["targets"])
            return "\n".join([
                f"{emoji} {side_word} NOW {emoji}",
                "",
                f"{emoji} XAUUSD {emoji}",
                "",
                f"{side_word} RANGE: {_fmt(er['lo'], digits)}-{_fmt(er['hi'], digits)}",
                "",
                f"SL {_fmt(plan['stop'], digits)}",
                "",
                f"TP: {tps}",
            ])
        if cand.get("spent") == "tp1":
            return "\n".join([
                f"⚪ {side_word} call — TP1 already traded",
                "",
                "No new entry: the first target has already traded. "
                "Wait for a new zone.",
            ])
        if cand.get("spent") == "opposed":
            other, where = _other_side(side_word)
            return "\n".join([
                f"⚪ No {side_word} — a {other} also confirmed",
                "",
                f"A {other} zone {where} confirmed too. Do not "
                f"{side_word.lower()}. Wait for a new zone.",
            ])
        if missed:
            return "\n".join([
                f"⚪ {side_word} confirmed — MISSED, do not chase",
                "",
                f"Price has left the {side_word} range "
                f"({lo}–{hi}). Wait for a new zone.",
            ])
        if cand.get("held"):
            return "\n".join([
                f"⚪ {side_word} confirmed — stand aside",
                "",
                "The prior-value guide no longer offers this zone. "
                "Do not enter.",
            ])
        return "\n".join([
            f"{emoji} {side_word} confirmed — waiting for price in range",
            "",
            f"{side_word} RANGE: {_fmt(er['lo'], digits)}-{_fmt(er['hi'], digits)}",
            "",
            "Confirmation candle has closed, but live price is outside the "
            "entry range. Do not chase — wait for a return or a new zone.",
        ])
    if state in TERMINAL:
        return "\n".join([
            f"⚪ {side_word} zone {'invalidated' if state == INVALIDATED else 'ended'}",
            "",
            cand.get("terminal_reason") or state,
        ])
    touched = ("Price is in the zone" if cand.get("position") == "inside_zone"
               else "Price has touched the zone")
    watch_line = (f"Wait for the {side_word} NOW text. Do not {side_word.lower()} yet."
                  if state == WATCHING else
                  f"{touched} — wait for a confirmation candle. "
                  f"Do not {side_word.lower()} yet.")
    return "\n".join([
        f"👀 Looking for {side_word}s — pay attention",
        "",
        f"{side_word} ZONE RANGE: {lo} - {hi}",
        "",
        watch_line,
    ])


def _opposed(cand: dict, walked: list[dict], cfg: ZoneCallConfig,
             memory: CallMemory) -> bool:
    """A SELL above this BUY (or a BUY below this SELL) has confirmed too.

    That call counts if it confirmed within the hour before this one, or since,
    whether or not it ever lit NOW. It does not count if it was already over
    (stopped, broken or timed out) when this one confirmed.
    """
    confirmed = cand["confirmed_index"]
    sign = 1.0 if cand["side"] == "long" else -1.0
    for other in walked:
        at = other["confirmed_index"]
        if (other["side"] != cand["side"] and at is not None
                and other["plan"]["valid"]
                and sign * (other["lo"] + other["hi"]
                            - cand["lo"] - cand["hi"]) > 0
                and at >= confirmed - cfg.confirm_ttl_bars
                and (other["terminal_index"] is None
                     or other["terminal_index"] > confirmed)
                and memory.spent(other["id"]) != "stop"):
            return True
    return False


def _waiting_pair(ranked: list[dict]) -> list[dict]:
    """The best uncalled zone on each side, higher first, else nothing.

    The headline zone is the one price is in or nearest, so with a buy zone and
    a sell zone both waiting it would change sides as price moved between them.
    Showing the two together keeps the message still.
    """
    waiting = [c for c in ranked if c["state"] in (WATCHING, IN_ZONE)]
    if not ranked or not waiting or ranked[0] is not waiting[0]:
        return []  # the headline is a call, not a zone still waiting
    other = next((c for c in waiting if c["side"] != waiting[0]["side"]), None)
    if other is None:
        return []
    return sorted([waiting[0], other], key=lambda c: -float(c["lo"]))


def _pair_text(pair: list[dict], digits: int) -> str:
    lines = ["👀 No call yet — do not trade", ""]
    for cand in pair:
        lines += [f"{_side_word(cand['side'])} ZONE RANGE: "
                  f"{_fmt(cand['lo'], digits)} - {_fmt(cand['hi'], digits)}", ""]
    lines.append("Wait for the BUY NOW or SELL NOW text.")
    return "\n".join(lines)


def _confluence(cand: dict, consensus_result: dict | None,
                structure_result: dict | None, *, spread_ok: bool,
                in_entry_range: bool) -> list[dict]:
    side_word = _side_word(cand["side"])
    res = consensus_result or {}
    facts = res.get("facts") or {}
    checks: list[dict] = []

    h1 = (facts.get("trend_1h") or {}).get("direction")
    want = "bullish" if cand["side"] == "long" else "bearish"
    checks.append({
        "key": "htf", "label": "H1 bias aligned",
        "passed": h1 == want,
        "detail": f"H1 is {h1 or 'unknown'}; a {side_word} zone wants {want}",
    })

    st = structure_result or {}
    checks.append({
        "key": "structure", "label": "M5 structure aligned",
        "passed": bool(st.get("ready")) and st.get("vote") == side_word,
        "detail": (f"structure vote {st.get('vote') or '—'} "
                   f"({st.get('trend') or 'not ready'})"),
    })

    checks.append({
        "key": "majority", "label": "4-of-7 consensus majority",
        "passed": res.get("indication") == side_word,
        "detail": (f"{res.get('buy_votes', '—')} BUY / "
                   f"{res.get('sell_votes', '—')} SELL votes"
                   if res.get("ready") else "consensus not ready"),
    })

    checks.append({
        "key": "spread", "label": "Spread acceptable (≤ 0.25 × ATR)",
        "passed": bool(spread_ok),
        "detail": "live spread vs M5 ATR (entry-timing hygiene)",
    })

    checks.append({
        "key": "confirmation", "label": "Rejection confirmation closed",
        "passed": bool(cand.get("checks", {}).get("confirmation_after_tap"))
        and cand.get("state") == CONFIRMED,
        "detail": (f"confirmed {_iso(cand.get('confirmed_at')) or '—'} UTC"
                   if cand.get("confirmed_at") else
                   "waiting for a later rejection candle after the tap"),
    })

    checks.append({
        "key": "price_in_range", "label": "Live price inside entry range",
        "passed": bool(in_entry_range),
        "detail": ("outside the range: do not chase" if cand.get("plan")
                   and not in_entry_range else
                   "inside the entry range" if in_entry_range else
                   "entry range exists only after confirmation"),
    })
    return checks


def _apply_live(cand: dict, *, bars: list[dict], index: int, mid: float,
                bid: float | None, ask: float | None, spread_ok: bool,
                cfg: ZoneCallConfig, memory: CallMemory,
                opposed: bool) -> None:
    """Overlay the live quote on a confirmed call with a valid plan."""
    plan = cand["plan"]
    long_side = cand["side"] == "long"
    sign = 1.0 if long_side else -1.0
    # MT5 triggers a long's stop and target on the bid, a short's on the ask.
    exit_price = mid if bid is None else (bid if long_side else ask)
    atr = _atr_at(bars, cand["confirmed_index"])
    live = None
    if sign * (exit_price - plan["stop"]) <= 0:
        live = "stop"
    elif sign * (exit_price - plan["targets"][0]) >= 0:
        live = "tp1"
    elif atr and _past_range(cand["side"], mid,
                             plan["entry_range"]) > cfg.chase_atr * atr:
        live = "missed"
    seen = {memory.spent(cand["id"]), cand["spent"], live,
            "opposed" if opposed else None}
    spent = next((reason for reason in SPENT_ORDER if reason in seen), None)
    if spent:
        memory.mark_spent(cand["id"], spent)
    cand["spent"] = spent

    if spent == "stop":
        reason = (f"price reached the stop {plan['stop']:.2f} — this call "
                  "is over")
        cand.update(state=INVALIDATED, invalidated_after_confirmation=True,
                    terminal_at=_iso(bars[index]["time"]),
                    terminal_index=index, terminal_reason=reason,
                    missing=[reason])
        return

    er = plan["entry_range"]
    in_range = float(er["lo"]) <= mid <= float(er["hi"])
    cand["in_entry_range"] = in_range
    cand["missed"] = spent == "missed"
    cand["held"] = not cand.get("offered_now", True)
    cand["now"] = bool(in_range and spread_ok and not spent and not cand["held"])
    cand["current_r"] = (round(sign * (mid - float(plan["entry"]))
                               / float(plan["risk"]), 2)
                         if plan.get("risk") else None)
    if spent == "tp1":
        cand["missing"] = ["TP1 has already traded — wait for a new zone"]
    elif spent == "opposed":
        other, where = _other_side("BUY" if long_side else "SELL")
        cand["missing"] = [f"a {other} zone {where} also confirmed — wait for "
                           "a new zone"]
    elif spent == "missed":
        cand["missing"] = ["price ran past the entry range — wait for a new zone"]
    elif cand["held"]:
        cand["missing"] = ["the prior-value guide no longer offers this zone "
                           "— stand aside"]


def _same_zone(a: dict, b: dict) -> bool:
    if a["side"] != b["side"]:
        return False
    overlap = max(0.0, min(a["hi"], b["hi"]) - max(a["lo"], b["lo"]))
    narrower = min(a["hi"] - a["lo"], b["hi"] - b["lo"])
    return narrower > 0 and overlap >= 0.8 * narrower


def _phase(cand: dict) -> int:
    """0 enterable call, 1 armed zone, 2 call past entry, 3 dead."""
    if cand["state"] == CONFIRMED:
        return 2 if cand["spent"] or cand["held"] else 0
    return 1 if cand["state"] in (WATCHING, IN_ZONE) else 3


def _last_event(cand: dict) -> int:
    ended = cand.get("terminal_index")
    return int(cand["formed_index"] if ended is None else ended)


def _dedupe(walked: list[dict]) -> list[dict]:
    """Drop near-identical same-side zones, keeping the best source.

    Zones compete only within the same phase, so a dead or spent zone can
    never hide one that is still live. A dead zone is also dropped when a
    live one covers it.
    """
    order = sorted(walked, key=lambda c: (
        _phase(c), -_last_event(c) if _phase(c) == 3 else -c["priority"],
        -c["formed_index"], c["id"]))
    kept: list[dict] = []
    for cand in order:
        if not any(_same_zone(cand, other)
                   and (_phase(cand) == 3 or _phase(cand) == _phase(other))
                   for other in kept):
            kept.append(cand)
    return kept


def _rank(cand: dict) -> tuple:
    """Headline order: what can be acted on, then what is being tested."""
    if cand["now"]:
        bucket = 0
    elif _phase(cand) == 0:
        bucket = 1
    elif cand["state"] == IN_ZONE or (cand["state"] == WATCHING
                                      and cand["position"] == "inside_zone"):
        bucket = 2
    elif cand["state"] == CONFIRMED:
        bucket = 3
    elif cand["state"] == WATCHING:
        bucket = 4
    else:
        return (5, -_last_event(cand), 0, cand["id"])
    dist = cand.get("distance_atr")
    return (bucket, dist if dist is not None else 1e9,
            -int(cand["formed_index"]), cand["id"])


def evaluate(bars: list[dict], index: int | None = None, *,
             zone_guide: dict | None = None,
             structure_result: dict | None = None,
             consensus_result: dict | None = None,
             feed_fresh: bool = True, quote: dict | None = None,
             config: ZoneCallConfig | None = None,
             memory: CallMemory | None = None) -> dict:
    """Dashboard block as of the close of `index`. Fail-closed.

    Pure without `memory`. With the caller's `CallMemory`, intrabar touches
    of a stop, target or chase limit are remembered between evaluations.
    """
    cfg = config or ZoneCallConfig()
    if not cfg.enabled:
        return _disabled_status(cfg, cfg.config_error or SWITCHED_OFF)
    if not bars:
        return _disabled_status(cfg, "Waiting for closed M5 bars.")
    index = len(bars) - 1 if index is None else max(0, min(index, len(bars) - 1))
    bar = bars[index]
    digits = _digits((quote or {}).get("point_size"))
    atr = _atr_at(bars, index)
    mid = bid = ask = None
    spread = None
    if quote and quote.get("bid") is not None and quote.get("ask") is not None:
        try:
            bid, ask = float(quote["bid"]), float(quote["ask"])
            mid = (bid + ask) / 2
            spread = ask - bid
        except (TypeError, ValueError):
            mid = bid = ask = spread = None
    if mid is None:
        mid = float(bar["close"])
    spread_ok = bool(spread is not None and atr and spread <= SPREAD_MAX_ATR * atr)

    base = {
        "ready": True, "enabled": True,
        "config": cfg.summary(), "config_error": cfg.config_error,
        "signals": cfg.signals,
        "hint": HINT, "time": _iso(bar["time"]), "index": index,
        "atr": round(atr, 2) if atr else None,
        "mid": round(mid, digits), "spread": round(spread, 4) if spread is not None else None,
        "digits": digits,
    }
    if not feed_fresh:
        reason = ("Live M5 feed is stale or disconnected; zone calls are "
                  "withheld rather than shown from old bars.")
        return {**base, "ready": False, "state": STALE, "reason": reason,
                "headline": "⏳ WAIT · FEED STALE",
                "sub": "No zone call while the feed is stale — stand aside "
                       "until fresh MT5 data arrives.",
                "call_text": "", "primary": None, "candidates": [],
                "missing": ["fresh closed M5 bars and quote required"]}

    memory = memory or CallMemory()
    walked = [walk_candidate(bars, cand, index, cfg, memory)
              for cand in candidates_from(bars, index, zone_guide=zone_guide,
                                          structure_result=structure_result,
                                          memory=memory, config=cfg)]
    # A zone the guide has withdrawn is gone, unless it had already confirmed:
    # that call stays visible, but cannot be entered while withdrawn.
    walked = [c for c in walked
              if c.get("offered_now", True) or c["confirmed_index"] is not None]

    # A buy and a sell confirming toward each other within the hour is no
    # call. Read before any quote is applied, so no result depends on order.
    opposed = {c["id"] for c in walked
               if c["state"] == CONFIRMED and _opposed(c, walked, cfg, memory)}

    for cand in walked:
        lo, hi = float(cand["lo"]), float(cand["hi"])
        if lo <= mid <= hi:
            cand["distance_atr"] = 0.0
            cand["position"] = "inside_zone"
        else:
            dist = (lo - mid) if mid < lo else (mid - hi)
            cand["distance_atr"] = round(dist / atr, 2) if atr else None
            cand["position"] = "below_zone" if mid < lo else "above_zone"
        cand["now"] = cand["missed"] = cand["held"] = False
        cand["in_entry_range"] = False
        cand["current_r"] = None
        plan = cand.get("plan")
        if plan and cand["state"] == CONFIRMED and plan.get("valid"):
            _apply_live(cand, bars=bars, index=index, mid=mid, bid=bid,
                        ask=ask, spread_ok=spread_ok, cfg=cfg, memory=memory,
                        opposed=cand["id"] in opposed)
        cand["confluence"] = _confluence(
            cand, consensus_result, structure_result,
            spread_ok=spread_ok,
            in_entry_range=bool(cand.get("in_entry_range")))

    ranked = sorted(_dedupe(walked), key=_rank)
    walked = ranked[:MAX_CANDIDATES]
    primary = walked[0] if walked else None
    pair = _waiting_pair(ranked)

    if primary is None:
        state, headline = IDLE, "👀 NO ZONE ARMED"
        sub = ("No buy/sell zone is identified right now. Stand by — the "
               "tab arms itself when prior-value, order-block or FVG zones "
               "appear near price.")
        call_text = "👀 No buy/sell zone armed right now — standing by."
        missing = ["a buy or sell zone near price (prior-day value, "
                   "M5 order block, or unfilled FVG)"]
    else:
        state = primary["state"]
        side_word = _side_word(primary["side"])
        emoji = "🟢" if primary["side"] == "long" else "🔴"
        rng = f"{_fmt(primary['lo'], digits)}–{_fmt(primary['hi'], digits)}"
        dist = primary.get("distance_atr")
        dist_text = ("price is inside the zone" if primary["position"] == "inside_zone"
                     else f"price is {dist:.2f} × ATR from the zone"
                     if dist is not None else "distance unavailable")
        if primary.get("now"):
            headline = f"{emoji} {side_word} NOW {emoji}"
            er = primary["plan"]["entry_range"]
            sub = (f"Confirmation candle closed and live price is still in the "
                   f"{side_word} range {_fmt(er['lo'], digits)}–{_fmt(er['hi'], digits)}. "
                   "This is a zone-confirmation statement, not account-risk "
                   "verification — size only what you can afford to lose.")
        elif state == CONFIRMED and primary.get("spent") == "tp1":
            headline = f"⚪ {side_word} CALL — TP1 ALREADY TRADED, NO NEW ENTRY"
            sub = ("Price has already reached the first target, so there is "
                   "no new entry here. If you are already in, manage it with "
                   "the ladder; otherwise wait for a new zone.")
        elif state == CONFIRMED and primary.get("spent") == "opposed":
            other, where = _other_side(side_word)
            headline = f"⚪ NO {side_word} — {other} ALSO CONFIRMED"
            sub = (f"A {other} zone {where} confirmed too, within the hour. "
                   "They point at each other, so there is no call. If you are "
                   "already in, leave your stop where it is; otherwise wait "
                   "for a new zone.")
        elif state == CONFIRMED and primary.get("missed"):
            headline = f"⚪ {side_word} CONFIRMED — MISSED, DO NOT CHASE"
            sub = (f"The rejection confirmed, but price has run more than "
                   f"{cfg.chase_atr:.1f} × ATR past the entry range. Chasing "
                   "here turns a planned trade into a gamble; wait for a new zone.")
        elif state == CONFIRMED and primary.get("held"):
            headline = f"⚪ {side_word} CONFIRMED — GUIDE SAYS STAND ASIDE"
            sub = ("The rejection confirmed, but the prior-value guide no "
                   "longer offers this zone, so the tab will not call it.")
        elif state == CONFIRMED:
            headline = f"{emoji} {side_word} CONFIRMED — WAIT FOR PRICE IN RANGE"
            sub = (f"The rejection close is in, but live price is outside the "
                   f"entry range ({dist_text}). Wait for a return into the "
                   "range or a fresh zone — do not chase.")
        elif state == IN_ZONE:
            headline = (f"👀 IN THE {side_word} ZONE — WAIT FOR CONFIRMATION"
                        if primary["position"] == "inside_zone" else
                        f"👀 {side_word} ZONE TOUCHED — WAIT FOR CONFIRMATION")
            sub = (f"Price tapped {rng} ({primary['kind']}). The tap is not a "
                   "call: wait for a later closed M5 rejection candle.")
        elif state == WATCHING:
            headline = f"👀 PAY ATTENTION — LOOKING FOR {side_word}S"
            sub = (f"{side_word} zone {rng} ({primary['kind']}); {dist_text}. "
                   f"Wait for the {side_word} NOW text — reacting early is "
                   "how stops get run.")
        else:
            headline = f"⚪ {side_word} ZONE {state.replace('_', ' ')}"
            sub = primary.get("terminal_reason") or state
        call_text = _call_text(primary, digits, now=bool(primary.get("now")),
                               missed=bool(primary.get("missed")))
        missing = list(primary.get("missing") or [])
        if pair:
            named = " and the ".join(
                f"{_side_word(c['side'])} zone {_fmt(c['lo'], digits)}–"
                f"{_fmt(c['hi'], digits)}" for c in pair)
            inside = " and ".join(_side_word(c["side"]) for c in pair
                                  if c["position"] == "inside_zone")
            headline = "👀 WAIT — NO CALL YET"
            sub = (f"Watching the {named}. Neither has confirmed, so there is "
                   "nothing to enter. "
                   + (f"Price is inside the {inside} zone." if inside
                      else "Price is not inside either zone."))
            call_text = _pair_text(pair, digits)
            missing = ["a later closed M5 rejection candle inside one of these "
                       "zones, shown as BUY NOW or SELL NOW"]

    if not cfg.signals:
        # Zones stay as chart markings; nothing is called, planned or sent.
        for cand in walked:
            cand["now"] = False
            cand["plan"] = None
        headline = "⚪ SIGNALS OFF — ZONES FOR REFERENCE"
        sub = ("In testing, these zones turned price no more often than random "
               "levels did, so BUY NOW and SELL NOW are switched off. Do not "
               "trade from this page.")
        call_text = "⚪ Signals off. Zones are for reference only."
        missing = ["signals are switched off (GOLD_SIGNALS=1 turns them on)"]

    return {**base, "state": state, "headline": headline, "sub": sub,
            "call_text": call_text, "primary": primary, "pair": pair,
            "candidates": walked, "missing": missing,
            "counts": {
                "watching": sum(1 for c in walked if c["state"] == WATCHING),
                "in_zone": sum(1 for c in walked if c["state"] == IN_ZONE),
                "confirmed": sum(1 for c in walked if c["state"] == CONFIRMED),
                "now": sum(1 for c in walked if c.get("now")),
                "terminal": sum(1 for c in walked if c["state"] in TERMINAL),
            }}
