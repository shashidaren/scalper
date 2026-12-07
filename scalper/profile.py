"""Volume profile maths: POC, Value Area (VAH/VAL), HVN and LVN.

Volume is MT5 tick volume (the only volume gold feeds expose). Each bar's
volume is spread evenly across the price bins it touches.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

BIN_SIZE = 0.50     # USD per price bin
VALUE_PCT = 0.70    # share of session volume inside the value area
HVN_MULT = 1.5      # node >= 1.5x median bin volume (smoothed) -> HVN
LVN_MULT = 0.4      # node <= 0.4x median bin volume (smoothed) -> LVN


@dataclass
class Profile:
    poc: float
    vah: float
    val: float
    total_volume: float
    hvn: list[float] = field(default_factory=list)
    lvn: list[float] = field(default_factory=list)


def _value_area(vol: np.ndarray, pct: float) -> tuple[int, int, int]:
    """Grow the value area outward from the POC, one neighbour at a time.

    The side with more volume is added first (standard Market Profile rule).
    """
    total = vol.sum()
    poc = int(vol.argmax())
    lo = hi = poc
    acc = vol[poc]
    while acc < pct * total:
        up = vol[hi + 1] if hi + 1 < len(vol) else -1.0
        dn = vol[lo - 1] if lo - 1 >= 0 else -1.0
        if up < 0 and dn < 0:
            break
        if up >= dn:
            hi += 1
            acc += up
        else:
            lo -= 1
            acc += dn
    return poc, lo, hi


def _nodes(vol: np.ndarray, bin_size: float, base: int) -> tuple[list[float], list[float]]:
    nz = np.flatnonzero(vol)
    first, last = int(nz[0]), int(nz[-1])
    seg = vol[first:last + 1]
    if len(seg) < 5:
        return [], []
    sm = np.convolve(seg, np.ones(3) / 3, mode="same")
    med = float(np.median(seg[seg > 0]))
    hvn, lvn = [], []
    for i in range(1, len(sm) - 1):
        c = sm[i]
        centre = (base + first + i) * bin_size + bin_size / 2
        if c >= sm[i - 1] and c >= sm[i + 1] and c >= HVN_MULT * med:
            hvn.append(round(centre, 2))
        if seg[i] > 0 and c <= sm[i - 1] and c <= sm[i + 1] and c <= LVN_MULT * med:
            lvn.append(round(centre, 2))
    return hvn, lvn


def build_profile(bars: pd.DataFrame, bin_size: float = BIN_SIZE,
                  value_pct: float = VALUE_PCT) -> Profile | None:
    """Build a volume profile from one session's bars. None if no volume."""
    if bars.empty:
        return None
    lo_i = np.floor(bars["low"].to_numpy() / bin_size).astype(np.int64)
    hi_i = np.floor(bars["high"].to_numpy() / bin_size).astype(np.int64)
    vols = bars["tick_volume"].to_numpy(dtype=float)
    base = int(lo_i.min())
    vol = np.zeros(int(hi_i.max()) - base + 1)
    for l, h, v in zip(lo_i, hi_i, vols):
        vol[l - base:h - base + 1] += v / (h - l + 1)
    total = float(vol.sum())
    if total <= 0:
        return None
    poc_i, lo_v, hi_v = _value_area(vol, value_pct)
    hvn, lvn = _nodes(vol, bin_size, base)
    return Profile(
        poc=round((base + poc_i) * bin_size + bin_size / 2, 2),
        vah=round((base + hi_v + 1) * bin_size, 2),
        val=round((base + lo_v) * bin_size, 2),
        total_volume=total,
        hvn=hvn,
        lvn=lvn,
    )
