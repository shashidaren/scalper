"""Volume profile levels per session: POC, Value Area (VAH/VAL), HVN, LVN.

Sessions (New York time): RTH 09:30-17:00 ET; overnight 18:00-09:30 ET.
The overnight session that comes before RTH day D is labelled with D.

CORRECTED 2026-12-08: the RTH close was modelled as 16:00 ET, with
16:00-18:00 ET called "no session". The bundled feed keeps printing bars
through 16:55 ET (17:00 ET is the COMEX halt; the session resumes 18:00 ET),
so those 48 bars a day fell into a fake gap: the session VWAP restarted every
bar inside it and the guide looked at 2-day-old value. The feed, not the
textbook, is the contract here — see README "Assumptions".
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
# ASSUMPTION: source/export times are UTC. If the feed clock differs, change this.
SOURCE_TZ = timezone.utc

RTH_OPEN = 9 * 60 + 30      # 09:30 ET
RTH_CLOSE = 17 * 60         # 17:00 ET — the last bar of the feed's day session
ON_OPEN = 18 * 60           # 18:00 ET — overnight session

BIN = 0.50          # USD per price bin
VALUE_PCT = 0.70    # value area share of volume
MAX_PROFILE_BINS = 50_000   # safety bound against malformed price spikes (OOM guard)


def session_of(ts: datetime) -> tuple[str, date] | None:
    """Return ('RTH'|'ON', session_date). Never None for tradeable clocks:
    the 17:00-18:00 ET hourly halt is the only hole and the feed has no bars
    there. (Bars wedged in it anyway are treated as RTH continuation — data
    wins over the calendar.)"""
    t = ts.replace(tzinfo=SOURCE_TZ).astimezone(NY)
    tod = t.hour * 60 + t.minute
    if RTH_OPEN <= tod < RTH_CLOSE:
        return "RTH", t.date()
    if tod >= ON_OPEN:
        return "ON", t.date() + timedelta(days=1)
    if tod < RTH_OPEN:
        return "ON", t.date()
    # 17:00-18:00 ET: the halt. A bar here can only be a data quirk; keep it
    # with the RTH that just ended rather than inventing a session-less key.
    return "RTH", t.date()


def profile(bars: list[dict]) -> dict | None:
    if not bars:
        return None
    import math
    for b in bars:
        if not (math.isfinite(b["low"]) and math.isfinite(b["high"]) and math.isfinite(b["volume"])):
            return None
        if b["high"] < b["low"]:
            return None
    lo_i = [int(b["low"] // BIN) for b in bars]
    hi_i = [int(b["high"] // BIN) for b in bars]
    base = min(lo_i)
    span = max(hi_i) - base + 1
    if span <= 0 or span > MAX_PROFILE_BINS:
        return None
    vol = [0.0] * span
    for b, l, h in zip(bars, lo_i, hi_i):
        share = b["volume"] / (h - l + 1)
        for k in range(l - base, h - base + 1):
            vol[k] += share
    total = sum(vol)
    if total <= 0:
        return None

    poc = max(range(len(vol)), key=lambda i: vol[i])
    lo = hi = poc
    acc = vol[poc]
    while acc < VALUE_PCT * total:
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

    nz = [i for i, v in enumerate(vol) if v > 0]
    first, last = nz[0], nz[-1]
    seg = vol[first:last + 1]
    hvn, lvn = [], []
    if len(seg) >= 5:
        sm = [sum(seg[max(0, i - 1):i + 2]) / len(seg[max(0, i - 1):i + 2])
              for i in range(len(seg))]
        pos = sorted(v for v in seg if v > 0)
        med = pos[len(pos) // 2]
        for i in range(1, len(sm) - 1):
            centre = (base + first + i) * BIN + BIN / 2
            if sm[i] >= sm[i - 1] and sm[i] >= sm[i + 1] and sm[i] >= 1.5 * med:
                hvn.append(round(centre, 2))
            if seg[i] > 0 and sm[i] <= sm[i - 1] and sm[i] <= sm[i + 1] and sm[i] <= 0.4 * med:
                lvn.append(round(centre, 2))

    return {
        "poc": round((base + poc) * BIN + BIN / 2, 2),
        "vah": round((base + hi + 1) * BIN, 2),
        "val": round((base + lo) * BIN, 2),
        "hvn": hvn,
        "lvn": lvn,
    }


def session_profiles(bars: list[dict], last_n: int = 4) -> list[dict]:
    """Profiles for the most recent sessions, oldest first."""
    groups: dict[tuple, list[dict]] = {}
    for b in bars:
        s = session_of(b["time"])
        if s:
            groups.setdefault(s, []).append(b)
    out = []
    for key in sorted(groups, key=lambda k: (k[1], k[0]))[-last_n:]:
        p = profile(groups[key])
        if p:
            p.update({"kind": key[0], "date": key[1].isoformat(),
                      "bars": len(groups[key])})
            out.append(p)
    return out


def bias(on: dict, prior_rth: dict) -> str:
    """Overnight value vs prior RTH value."""
    if on["val"] > prior_rth["vah"]:
        return "bull: overnight value above prior value"
    if on["vah"] < prior_rth["val"]:
        return "bear: overnight value below prior value"
    return "balance: value overlaps"


def summary(bars: list[dict]) -> dict:
    profs = session_profiles(bars, last_n=6)
    rths = [p for p in profs if p["kind"] == "RTH"]
    ons = [p for p in profs if p["kind"] == "ON"]
    b = None
    if rths and ons and ons[-1]["date"] == rths[-1]["date"] and len(rths) >= 2:
        b = bias(ons[-1], rths[-2])
    return {"sessions": profs[-4:], "bias": b}
