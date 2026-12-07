"""Volume-profile rules for gold M5 bars, all evaluated on CLOSED bars only.

Framework (from the user's brief, Jesse Rogers' volume-profile method):
  * Bias: overnight value vs prior RTH value (higher = bull, lower = bear,
    overlapping = balance).
  * Open location vs prior RTH value:
      - inside  -> ROTATION: fade the edges of value toward the POC.
      - above/below -> DIRECTIONAL: trade pullbacks to the broken value edge
        or an LVN, only in the direction of the open, not against the bias.
  * Each level is tested once per session ("first test" only).
  * Invalidation: acceptance outside the level (closes beyond it) cancels it.
  * Targets: POC for rotation trades; next HVN for directional trades.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .data import add_atr, label_sessions
from .profile import Profile, build_profile

POINT = 0.01            # USD per MT5 point on XAUUSD (2-dp quote)
ATR_N = 14
TOUCH_ATR = 0.25        # how close to a level a bar must trade to "touch" it
STOP_ATR = 0.50         # stop padding beyond the swept level
MIN_RR = 1.0            # skip trades whose target is closer than 1R
FALLBACK_RR = 2.0       # target when no HVN exists ahead
ENTRY_CUTOFF = 15 * 60 + 30   # no new entries after 15:30 ET
SETUPS = ("A_rotation_edge", "B_lvn_pullback")


@dataclass
class Trade:
    date: str
    setup: str
    side: str
    entry_time: pd.Timestamp
    entry: float
    stop: float
    target: float
    cost: float = 0.0           # spread paid, in price units
    exit_time: pd.Timestamp | None = None
    exit: float = math.nan
    exit_reason: str = ""

    @property
    def risk(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def pnl(self) -> float:
        """Net price-unit P&L per 1 oz, after spread."""
        gross = (self.exit - self.entry) if self.side == "long" else (self.entry - self.exit)
        return gross - self.cost

    @property
    def r(self) -> float:
        return self.pnl / self.risk


def build_profiles(df: pd.DataFrame) -> dict[str, Profile]:
    """Profiles keyed by session label, e.g. 'RTH|2026-09-01'."""
    sess = label_sessions(df.index)
    tmp = df.assign(sess=sess)
    out: dict[str, Profile] = {}
    for key, bars in tmp[tmp["sess"] != ""].groupby("sess"):
        p = build_profile(bars)
        if p is not None:
            out[key] = p
    return out


def bias(on: Profile, prior: Profile) -> str:
    if on.val > prior.vah:
        return "bull"
    if on.vah < prior.val:
        return "bear"
    return "balance"


def _accepted_outside(closes: np.ndarray, j: int, level: float, below: bool) -> bool:
    """True if either of the two bars before j closed beyond `level`."""
    if j < 2:
        return False
    prev = closes[j - 2:j]
    return bool(np.any(prev < level) if below else np.any(prev > level))


def _signal(j, O, H, L, C, A, mode, bd, prior, used):
    """Return (setup, side, entry, stop, target) or None for closed bar j."""
    a = A[j]
    buf = TOUCH_ATR * a
    pad = STOP_ATR * a
    lo, hi, o, c = L[j], H[j], O[j], C[j]

    if mode == "rotation":
        if ("A", "long") not in used and lo <= prior.val + buf:
            used.add(("A", "long"))   # first test of VAL only
            if (prior.val < c < prior.vah and c > o
                    and not _accepted_outside(C, j, prior.val - buf, below=True)):
                return ("A_rotation_edge", "long", c, min(lo, prior.val) - pad, prior.poc)
        if ("A", "short") not in used and hi >= prior.vah - buf:
            used.add(("A", "short"))  # first test of VAH only
            if (prior.val < c < prior.vah and c < o
                    and not _accepted_outside(C, j, prior.vah + buf, below=False)):
                return ("A_rotation_edge", "short", c, max(hi, prior.vah) + pad, prior.poc)
        return None

    if mode == "up" and bd != "bear":
        # Accepted above value: no close back inside the prior VA since the open.
        if j < 1 or np.min(C[:j]) <= prior.vah - buf:
            return None
        levels = [prior.vah] + [x for x in prior.lvn if prior.vah < x < c]
        for lv in levels:
            key = ("B", "long", round(lv, 2))
            if key in used or lo > lv + buf:
                continue
            used.add(key)
            if c > lv and c > o:
                stop = min(lo, lv) - pad
                tgt = next((h for h in sorted(prior.hvn) if h > c), None)
                if tgt is None:
                    tgt = c + FALLBACK_RR * (c - stop)
                return ("B_lvn_pullback", "long", c, stop, tgt)
        return None

    if mode == "down" and bd != "bull":
        if j < 1 or np.max(C[:j]) >= prior.val + buf:
            return None
        levels = [prior.val] + [x for x in prior.lvn if c < x < prior.val]
        for lv in levels:
            key = ("B", "short", round(lv, 2))
            if key in used or hi < lv - buf:
                continue
            used.add(key)
            if c < lv and c < o:
                stop = max(hi, lv) + pad
                tgt = next((l for l in sorted(prior.hvn, reverse=True) if l < c), None)
                if tgt is None:
                    tgt = c - FALLBACK_RR * (stop - c)
                return ("B_lvn_pullback", "short", c, stop, tgt)
        return None
    return None


def _check_exit(t: Trade, hi: float, lo: float):
    if t.side == "long":
        if lo <= t.stop:
            return t.stop, "stop"
        if hi >= t.target:
            return t.target, "target"
    else:
        if hi >= t.stop:
            return t.stop, "stop"
        if lo <= t.target:
            return t.target, "target"
    return None


def _run_day(bars: pd.DataFrame, prior: Profile, on: Profile, date: str) -> list[Trade]:
    bd = bias(on, prior)
    o0 = float(bars["open"].iloc[0])
    if prior.val <= o0 <= prior.vah:
        mode = "rotation"
    elif o0 > prior.vah:
        mode = "up"
    else:
        mode = "down"

    O, H, L, C, S, A = (bars[c].to_numpy(dtype=float)
                        for c in ("open", "high", "low", "close", "spread", "atr"))
    T = bars.index
    tod = T.hour * 60 + T.minute
    n = len(bars)
    used: set = set()
    out: list[Trade] = []
    pos: Trade | None = None

    for j in range(n):
        if pos is not None:
            hit = _check_exit(pos, H[j], L[j])
            if hit:
                pos.exit, pos.exit_reason = hit
                pos.exit_time = T[j]
                out.append(pos)
                pos = None
            elif j == n - 1:
                pos.exit, pos.exit_reason = C[j], "session_end"
                pos.exit_time = T[j]
                out.append(pos)
                pos = None
        if pos is not None or j == 0 or np.isnan(A[j]) or tod[j] > ENTRY_CUTOFF:
            continue
        sig = _signal(j, O, H, L, C, A, mode, bd, prior, used)
        if not sig:
            continue
        setup, side, entry, stop, target = sig
        risk = abs(entry - stop)
        reward = (target - entry) if side == "long" else (entry - target)
        if risk <= 0 or reward < MIN_RR * risk:
            continue
        pos = Trade(date, setup, side, T[j], entry, stop, target,
                    cost=S[j] * POINT)
    return out


def run_backtest(df: pd.DataFrame) -> list[Trade]:
    df = df.copy()
    df["atr"] = add_atr(df, ATR_N)
    profiles = build_profiles(df)
    sess = label_sessions(df.index)
    rth_keys = sorted(k for k in profiles if k.startswith("RTH|"))
    trades: list[Trade] = []
    for i in range(1, len(rth_keys)):
        key = rth_keys[i]
        date = key.split("|")[1]
        on = profiles.get(f"ON|{date}")
        if on is None:
            continue
        bars = df[sess == key]
        trades += _run_day(bars, profiles[rth_keys[i - 1]], on, date)
    return trades
