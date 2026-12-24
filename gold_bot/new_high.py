"""Buy the first M5 close in a new five-day high — a frozen lead, not a proven edge.

Status (docs/research-notes.md, 2026-12-23): on nine years of broker M5 bars the
rule scored +0.258 R (t +3.3), but only if acted on within ~5-10 minutes of
the trigger (+0.03 to +0.15 R if acted on 10-45 minutes late), it fires only about
27 times a year, lost 0.33 R in 2026 (19 trades), and the unseen 18 Aug - 8 Dec
2026 bars (6 trades) showed -0.03 R. It is frozen as a lead, not an edge:
count only bars recorded after 2026-12-22, and do not tune it.

Rule (buy-only, frozen):
  State: the highest high of the last day (276 M5 bars) is strictly above the
  highest high of each of the five days before it.
  Trigger: the first M5 close in that state, after a full day (276 bars) in
  which the state was not present — every bar in the full day preceding the
  trigger must be state-false.
  Entry: at the next bar's open (approximated at the live ask at trigger time,
  the same way the journal books every other signal).
  Stop: 1.5 x H1 ATR below entry (14-period hourly ATR of the latest closed hour,
  exactly as the nine-year test used). Target: 3 x H1 ATR above entry.
  Max hold: 48 hours (576 M5 bars). Weekend-flat; stop wins on same-bar ties;
  one position at a time (enforced by the journal / paper bot caller).

Nothing here places an order; it produces a journal record and a dashboard
block for a human to read. The live signal is gated by GOLD_NEW_HIGH=1 and is
off by default.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta

from .engine import GAP_MINUTES, weekend_blocked

DAY_BARS = 276          # M5 bars in one day, per docs/research-notes.md
LOOKBACK_DAYS = 5       # five days before the last day
STOP_ATR = 1.5          # H1 ATR multiples (as frozen in the rule)
TARGET_ATR = 3.0
MAX_HOLD_HOURS = 48
H1_ATR_PERIOD = 14      # hourly ATR lookback (as the nine-year test used)
WEEKEND_FLAT = True     # skip triggers on weekend-blocked bars (as the nine-year test)
GAP = timedelta(minutes=GAP_MINUTES)


@dataclass(frozen=True)
class NewHighConfig:
    enabled: bool = False
    day_bars: int = DAY_BARS
    lookback_days: int = LOOKBACK_DAYS
    stop_atr: float = STOP_ATR
    target_atr: float = TARGET_ATR
    h1_period: int = H1_ATR_PERIOD
    max_hold_hours: int = MAX_HOLD_HOURS
    weekend_flat: bool = WEEKEND_FLAT

    @property
    def window_bars(self) -> int:
        """Bars of history the state needs: last day + five prior days."""
        return self.day_bars * (1 + self.lookback_days)

    @property
    def max_hold_bars(self) -> int:
        """48 hours of M5 bars."""
        return self.max_hold_hours * (60 // 5)


def config_from_env() -> NewHighConfig:
    return NewHighConfig(
        enabled=os.environ.get("GOLD_NEW_HIGH", "0").strip().lower()
        in ("1", "true", "yes"),
    )


# ----------------------------------------------------------- hourly ATR (parity)

def _hours(bars: list[dict]) -> list[dict]:
    """Closed hourly bars from M5 bars (identical rule to rule_eval._hours)."""
    out: list[dict] = []
    for i, b in enumerate(bars):
        start = b["time"].replace(minute=0, second=0)
        if not out or out[-1]["time"] != start:
            out.append({"time": start, "open": b["open"], "high": b["high"],
                        "low": b["low"], "close": b["close"], "last": i})
        else:
            h = out[-1]
            h["high"], h["low"] = max(h["high"], b["high"]), min(h["low"], b["low"])
            h["close"], h["last"] = b["close"], i
    return out


def _atr_series(bars: list[dict], n: int) -> list[float | None]:
    """Wilder-style mean of true range (identical rule to rule_eval._atr)."""
    out: list[float | None] = [None] * len(bars)
    ranges, total = [], 0.0
    for i in range(1, len(bars)):
        h, low, prior = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        ranges.append(max(h - low, abs(h - prior), abs(low - prior)))
        total += ranges[-1]
        if len(ranges) > n:
            total -= ranges[-n - 1]
        if len(ranges) >= n and total > 0:
            out[i] = total / n
    return out


def h1_atr_at(bars: list[dict], index: int, config: NewHighConfig | None = None):
    """14-period hourly ATR of the latest closed hour at `index`.

    Exactly the nine-year test's convention: hourly bars grouped by UTC hour,
    then 14-period mean of true ranges; the forming hour is never used.
    Returns None when the history is too short to have a value.
    """
    cfg = config or NewHighConfig()
    if index < 0 or index >= len(bars):
        return None
    hours = _hours(bars)
    atrs = _atr_series(hours, cfg.h1_period)
    known = None
    for h, a in zip(hours, atrs):
        if h["last"] <= index:
            known = a
        else:
            break
    return known


# ------------------------------------------------------------------ state

def day_windows(bars: list[dict], index: int, config: NewHighConfig | None = None):
    """The last day and the five day-windows before it. Returns (last, prior)
    highs, or None when the history is too short for the state to be defined."""
    cfg = config or NewHighConfig()
    if index < cfg.window_bars:
        return None
    day = cfg.day_bars
    last = bars[index - day + 1:index + 1]
    last_high = max(b["high"] for b in last)
    prior_highs = []
    for d in range(1, cfg.lookback_days + 1):
        window = bars[index - day * (d + 1):index - day * d]
        prior_highs.append(max(b["high"] for b in window))
    return last_high, max(prior_highs)


def state_at(bars: list[dict], index: int, config: NewHighConfig | None = None):
    """True when the last day's highest high exceeds every prior day's highest.

    Returns None when the history is too short to define the state.
    """
    windows = day_windows(bars, index, config)
    if windows is None:
        return None
    last_high, prior_high = windows
    return last_high > prior_high


def trigger_at(bars: list[dict], index: int, config: NewHighConfig | None = None):
    """True at the first M5 close of the state, after a day without it.

    A trigger requires the state to be true at `index` and the full day
    immediately before the state day to have had no state at all — every bar
    in the 276 bars ending just before the state day must be state-false.
    A bar whose state cannot be computed (insufficient history) also blocks
    the trigger, since absence of the state cannot be proven.
    """
    cfg = config or NewHighConfig()
    if state_at(bars, index, cfg) is not True:
        return False
    for j in range(index - cfg.day_bars, index):
        state = state_at(bars, j, cfg)
        if state is None or state:
            return False
    return True


def ready_for_trigger(bars: list[dict], index: int, config: NewHighConfig | None = None):
    """Gate for the state: no bar gap before the trigger, weekend-flat honored,
    the state true, one trigger per state (a day of no state), and an ATR.

    Returns (ready, reason). `ready` means the caller may journal a record.
    """
    cfg = config or NewHighConfig()
    if index < 0 or index >= len(bars):
        return False, "No live bars or bad index"
    if index < cfg.window_bars + cfg.day_bars:
        return False, "Warming up (not enough history)"
    if index == 0 or bars[index]["time"] - bars[index - 1]["time"] > GAP:
        return False, "Bar gap just before trigger"
    if cfg.weekend_flat and weekend_blocked(bars[index]["time"]):
        return False, "Weekend-flat rule"
    if state_at(bars, index, cfg) is not True:
        return False, "Not a five-day high yet"
    if not trigger_at(bars, index, cfg):
        return False, "State already active (one trigger per state)"
    if h1_atr_at(bars, index, cfg) is None:
        return False, "H1 ATR unavailable"
    return True, None


def evaluate(bars: list[dict], index: int | None = None,
             config: NewHighConfig | None = None) -> dict:
    """Full read of the signal at `index` (None = latest bar).

    Returns a status/plan dict. ``ready`` is True only when the frozen rule
    says a buy may be journaled (fresh trigger, fresh feed, no gap/weekend).
    """
    cfg = config or config_from_env()
    if not cfg.enabled:
        return _status(cfg, ready=False, reason="New-high signal is switched off (GOLD_NEW_HIGH=0)")
    idx = len(bars) - 1 if index is None else index
    if idx < 0 or idx >= len(bars):
        return _status(cfg, ready=False, reason="No live bars or bad index")
    day_highs = day_windows(bars, idx, cfg)
    state = None
    if day_highs is not None:
        last_high, prior_high = day_highs
        state = last_high > prior_high
    ready, reason = ready_for_trigger(bars, idx, cfg)
    close = float(bars[idx]["close"]) if bars[idx]["close"] is not None else None
    plan = {}
    if ready:
        atr = h1_atr_at(bars, idx, cfg)
        entry = float(bars[idx]["close"])         # next bar's open (approx., contiguous M5)
        plan = {
            "entry": entry,
            "stop": entry - cfg.stop_atr * atr,
            "target": entry + cfg.target_atr * atr,
            "atr_1h": atr,
        }
    return _status(
        cfg, ready=ready, reason=reason,
        state=state, trigger=ready and state,
        price=close, close=close, time=bars[idx]["time"].isoformat() if idx < len(bars) else None,
        **plan)


def status(bars: list[dict], index: int | None = None,
           config: NewHighConfig | None = None) -> dict:
    """Dashboard/journal block with the current read.

    Never raises: a malformed payload is reported as disabled rather than
    breaking the request.
    """
    cfg = config or NewHighConfig()
    if not cfg.enabled:
        return _status(cfg, ready=False, reason="New-high signal is switched off (GOLD_NEW_HIGH=0)")
    try:
        return evaluate(bars, index, cfg)
    except Exception as exc:  # noqa: BLE001 — dashboard block is best effort
        return _status(cfg, ready=False,
                        reason=f"New-high block unavailable ({type(exc).__name__})")


def disabled_status(config: NewHighConfig | None = None,
                    reason: str | None = None) -> dict:
    cfg = config or NewHighConfig()
    return _status(cfg, ready=False,
                   reason=reason or "New-high signal is switched off (GOLD_NEW_HIGH=0)")


def _status(config: NewHighConfig, *, ready: bool, reason: str | None,
            state=None, trigger: bool = False, **extra) -> dict:
    return {
        "enabled": bool(config.enabled),
        "ready": bool(ready),
        "state": state if state is not None else None,
        "trigger": bool(trigger),
        "status": "trigger" if trigger else ("watching" if state else "no-state"),
        "side": "long",
        "day_bars": config.day_bars,
        "lookback_days": config.lookback_days,
        "stop_atr": config.stop_atr,
        "target_atr": config.target_atr,
        "max_hold_hours": config.max_hold_hours,
        "reason": reason,
        **extra,
    }
