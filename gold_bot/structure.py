"""Closed-bar market structure: swings, BOS, CHoCH/BOC, sweeps and FVGs.

This is the module the dashboard was missing. `consensus.py` has a crude
"close beyond the 20-bar high/low" vote and `guide.py` has zone rejections,
but nothing labelled swing points, tracked a sequence of higher-highs /
higher-lows, or distinguished a *continuation* break (BOS) from the first
break *against* the prevailing sequence (CHoCH / break of character).

Definitions, written down so they can be argued with
----------------------------------------------------
* **Swing pivot** — a high (low) that is strictly the highest (lowest) of the
  `2 * strength + 1` bars centred on it. It is only *known* `strength` bars
  after it prints, so a pivot is always confirmed by bars that are closed
  (see `confirmed_at`). Nothing here peeks at bar `index + 1`.
* **Displacement** — the breaking candle's body is at least
  `DISPLACEMENT_ATR` x ATR. A wick through a swing is *not* a break here; the
  close has to be beyond it (close-confirmed, never intrabar).
* **BOS** (break of structure) — close beyond the last swing high in an
  up-sequence (or last swing low in a down-sequence): continuation.
* **CHoCH / BOC** (change of character / break of character) — the first
  close beyond the last *opposing* swing while the prior sequence was the
  other way. This is the "character" change; treat it as a hypothesis, not a
  reversal signal.
* **Character** — the market's directional bias read off the confirmed swing
  sequence: `bullish` (higher highs *and* higher lows), `bearish` (lower
  highs *and* lower lows), `ranging` (anything else). A *character change* is
  a transition between two different characters; the break that causes it is
  the CHoCH. `character.history` records the transitions so the dashboard can
  say "was bearish, now bullish" instead of only "CHoCH up".
* **Sweep** — price takes out a swing extreme and closes back inside it
  within `SWEEP_MAX_BARS` bars. Liquidity grab, not a break.
* **FVG** (fair value gap / imbalance) — three consecutive bars where bar 1's
  high is below bar 3's low (bullish) or bar 1's low is above bar 3's high
  (bearish); `min_gap` filters microscopic gaps on a 0.01-tick symbol.

Honesty notes (read before trading this)
----------------------------------------
* BOS/CHoCH is *descriptive*. It says what the closed bars did. It is not a
  validated edge, not a prediction, and nothing here places an order.
* A character change is *also* descriptive. "Character changed" is a label
  for what the closed bars did, not a prediction that the new character
  holds. The evidence note in the README is unchanged: the rule's measured
  95% CI straddles zero, so it does not justify risking money.
* The swing label is only as good as `strength`: a 3-bar pivot is confirmed
  six bars after the extreme, so the "last swing high" a live break is
  measured against may be older than it looks. `confirmed_at` is exposed for
  exactly this reason.
* Everything is evaluated on closed bars through `index`; results for bar
  `index` never change when later bars arrive (see the anchoring test).
"""
from __future__ import annotations

from . import entries

DEFAULT_STRENGTH = 3       # bars on each side of a pivot
DISPLACEMENT_ATR = 0.25    # breaking body must be >= this * ATR
SWEEP_MAX_BARS = 3         # a sweep must close back inside within N bars
MIN_GAP_ATR = 0.05         # ignore FVGs thinner than this * ATR
MIN_GAP_ABS = 0.02         # ...and thinner than this many dollars
MAX_EVENTS = 6             # structural events returned per read
MAX_FVGS = 4               # open gaps returned per read
STRUCT_LOOKBACK = 240      # bars of context the read uses (bounded, O(n))
MAX_CHARACTER_CHANGES = 4  # character transitions kept per read
CHARACTER_AGE_BARS = 3     # a character change older than this is "stale"

# The three characters the swing sequence can read as. "ranging" is the
# honest default: anything that is not clean HH/HL or LH/LL is not a trend.
CHARACTERS = ("bullish", "bearish", "ranging")


# ------------------------------------------------------------------ pivots

def swings(bars: list[dict], strength: int = DEFAULT_STRENGTH) -> list[dict]:
    """Confirmed swing pivots, oldest first.

    A pivot at `i` needs `strength` closed bars on each side, so it carries
    `confirmed_at = i + strength`. `index` in the output is the pivot bar.
    """
    n = len(bars)
    k = max(1, int(strength))
    out: list[dict] = []
    for i in range(k, n - k):
        window = bars[i - k:i + k + 1]
        high, low = bars[i]["high"], bars[i]["low"]
        if high >= max(b["high"] for b in window):
            out.append({"kind": "high", "index": i, "price": high,
                        "time": bars[i]["time"], "confirmed_at": i + k,
                        "strength": k})
        if low <= min(b["low"] for b in window):
            out.append({"kind": "low", "index": i, "price": low,
                        "time": bars[i]["time"], "confirmed_at": i + k,
                        "strength": k})
    out.sort(key=lambda p: (p["index"], p["kind"]))
    return out


def _last(pivots: list[dict], kind: str) -> dict | None:
    for p in reversed(pivots):
        if p["kind"] == kind:
            return p
    return None


def _leg(pivots: list[dict]) -> str:
    """Sequence read from the last two swings of each kind.

    `up`   — higher highs and higher lows
    `down` — lower highs and lower lows
    `mixed` — anything else (or not enough swings yet)
    """
    highs = [p for p in pivots if p["kind"] == "high"][-2:]
    lows = [p for p in pivots if p["kind"] == "low"][-2:]
    if len(highs) < 2 or len(lows) < 2:
        return "mixed"
    hh = highs[-1]["price"] > highs[-2]["price"]
    hl = lows[-1]["price"] > lows[-2]["price"]
    lh = highs[-1]["price"] < highs[-2]["price"]
    ll = lows[-1]["price"] < lows[-2]["price"]
    if hh and hl:
        return "up"
    if lh and ll:
        return "down"
    return "mixed"


# ---------------------------------------------------------------- character

def character_of(sequence: str) -> str:
    """Map an internal sequence label to a market character.

    `up` -> `bullish`, `down` -> `bearish`, anything else (`mixed`) ->
    `ranging`. This is the vocabulary the dashboard shows a human; the
    internal `up`/`down`/`mixed` labels stay private to the break walk.
    """
    return {"up": "bullish", "down": "bearish"}.get(sequence, "ranging")


def _character_changes(events: list[dict], offset: int) -> list[dict]:
    """Turn the break walk into a list of character transitions.

    A character change is a *transition*: the character before the break
    differs from the character after it. A BOS continues the same character
    (so it is not a change), while a CHoCH flips it — that flip is the
    "change of character" the panel is named for.

    The first break establishes a character rather than changing it, so it
    is not listed as a transition.
    """
    changes: list[dict] = []
    character = None
    for event in events:
        after = character_of("up" if event["direction"] == "up" else "down")
        before = character
        if character is None:
            character = after
            continue
        if before != after:
            changes.append({
                "from": before,
                "to": after,
                "direction": event["direction"],
                "kind": event["kind"],
                "level": event["level"],
                "close": event["close"],
                "displacement": event["displacement"],
                "index": offset + event["index"],
                "time": event["time"].isoformat(),
                "detail": event["detail"],
            })
            character = after
    return changes


# ------------------------------------------------------------------ events

def _sweep(bars: list[dict], pivot: dict, index: int, side: str) -> dict | None:
    """A raid on `pivot` inside the last SWEEP_MAX_BARS closed bars.

    `side="high"` looks for a wick above the swing high with a close back
    below it (supply grabbed); `side="low"` for the mirror below a swing low.

    The level must still be intact before the raid window: if price already
    *closed* beyond it earlier, that was a break, not a sweep, and this
    returns None rather than re-labelling history.
    """
    if pivot is None:
        return None
    start = max(pivot["confirmed_at"], pivot["index"] + 1)
    first = max(start, index - SWEEP_MAX_BARS + 1)
    if first > index:
        return None
    for j in range(start, first):
        b = bars[j]
        if (b["close"] > pivot["price"]) if side == "high" else (b["close"] < pivot["price"]):
            return None
    for j in range(index, first - 1, -1):
        b = bars[j]
        if side == "high":    # raid on a HIGH: wick above, close back below
            if b["high"] > pivot["price"] and b["close"] < pivot["price"]:
                return {"kind": "sweep_high", "index": j,
                        "time": b["time"].isoformat(), "direction": "down",
                        "price": round(pivot["price"], 2),
                        "extreme": round(b["high"], 2),
                        "detail": (f"took the {pivot['price']:.2f} high and "
                                   f"closed back below it")}
        else:                 # raid on a LOW: wick below, close back above
            if b["low"] < pivot["price"] and b["close"] > pivot["price"]:
                return {"kind": "sweep_low", "index": j,
                        "time": b["time"].isoformat(), "direction": "up",
                        "price": round(pivot["price"], 2),
                        "extreme": round(b["low"], 2),
                        "detail": (f"took the {pivot['price']:.2f} low and "
                                   f"closed back above it")}
    return None


def _breaks(bars: list[dict], pivots: list[dict], index: int,
            atr: float | None) -> tuple[list[dict], str]:
    """Walk forward from the earliest confirmed pivot, emitting breaks.

    Events are emitted in bar order so the *last* one is the current
    structural state. A break is close-confirmed and displacement-filtered.
    """
    events: list[dict] = []
    known: list[dict] = []
    seq = "mixed"
    next_p = 0
    for i in range(index + 1):
        while next_p < len(pivots) and pivots[next_p]["confirmed_at"] <= i:
            known.append(pivots[next_p])
            next_p += 1
        if not known:
            continue
        leg = _leg(known) if len(known) >= 4 else seq
        hi, lo = _last(known, "high"), _last(known, "low")
        b = bars[i]
        body = abs(b["close"] - b["open"])
        moved = atr is not None and body >= DISPLACEMENT_ATR * atr
        broke_up = hi is not None and i > hi["index"] and b["close"] > hi["price"]
        broke_dn = lo is not None and i > lo["index"] and b["close"] < lo["price"]
        if not (broke_up or broke_dn):
            continue
        # A level only breaks once: skip retests of a level already broken.
        if any(e["level"] == (hi["price"] if broke_up else lo["price"]) and
               e["index"] < i for e in events[-4:]):
            continue
        if broke_up:
            kind = "choch" if seq == "down" else "bos"
            level, label = hi["price"], "high"
        else:
            kind = "choch" if seq == "up" else "bos"
            level, label = lo["price"], "low"
        events.append({
            "kind": kind, "direction": "up" if broke_up else "down",
            "index": i, "time": b["time"], "level": level,
            "close": b["close"], "displacement": bool(moved),
            "prior_sequence": seq,
            "detail": (f"closed {'above' if broke_up else 'below'} the "
                       f"{level:.2f} swing {label}"
                       + (" with displacement" if moved else " on a small body")),
        })
        seq = "up" if broke_up else "down"
    return events, seq


def fvgs(bars: list[dict], index: int, atr: float | None,
         limit: int = MAX_FVGS, lookback: int = 60) -> list[dict]:
    """Unfilled three-bar imbalances as of `index`, newest first.

    Only the last `lookback` bars are scanned and the fill test walks forward
    once per candidate gap, so the cost stays linear in the scan window.
    """
    out: list[dict] = []
    floor = max(MIN_GAP_ABS, (atr or 0.0) * MIN_GAP_ATR)
    start = max(2, index - lookback + 1)
    for j in range(index, start - 1, -1):
        a, c = bars[j - 2], bars[j]
        gap = None
        if c["low"] - a["high"] >= floor:
            gap = {"side": "bullish", "lo": a["high"], "hi": c["low"], "index": j}
        elif a["low"] - c["high"] >= floor:
            gap = {"side": "bearish", "lo": c["high"], "hi": a["low"], "index": j}
        if gap is None:
            continue
        if gap["side"] == "bullish":
            filled = any(b["low"] <= gap["lo"] for b in bars[j + 1:index + 1])
        else:
            filled = any(b["high"] >= gap["hi"] for b in bars[j + 1:index + 1])
        if filled:
            continue
        gap["time"] = bars[j]["time"]
        out.append(gap)
        if len(out) >= limit:
            break
    return out


# -------------------------------------------------------------------- read

def read(bars: list[dict], index: int,
         strength: int = DEFAULT_STRENGTH,
         lookback: int = STRUCT_LOOKBACK) -> dict:
    """Structure state as of the close of bar `index`. No future data.

    `lookback` bounds the work to a sliding window (O(window), not O(history)):
    pivots older than the window cannot be the "last swing" a fresh break is
    measured against anyway, and the sequence is re-established inside it.
    """
    if not bars:
        return {"ready": False, "reason": "Waiting for closed bars."}
    index = min(index, len(bars) - 1)
    need = strength * 2 + 6
    if index < need:
        return {"ready": False,
                "reason": f"Need {need + 1} closed bars for a stable swing read "
                          f"({index + 1} available)"}
    offset = max(0, index - lookback + 1)
    window = bars[offset:index + 1]
    local = len(window) - 1

    atr = entries._atr(bars[max(offset, index - 80):index + 1])
    pivots = swings(window, strength)
    if len(pivots) < 4:
        return {"ready": False, "reason": "Not enough confirmed swing pivots yet."}

    events, seq = _breaks(window, pivots, local, atr)
    hi = _last(pivots, "high")
    lo = _last(pivots, "low")
    last = events[-1] if events else None

    # The sequence from the break walk is the structural story; the plain
    # HH/HL read is only a fallback before any break has been confirmed.
    if not events:
        seq = _leg(pivots)

    # A break that is still fresh speaks loudest; otherwise the sequence does.
    fresh = last is not None and local - last["index"] <= strength * 2
    if last and fresh:
        vote = "BUY" if last["direction"] == "up" else "SELL"
    elif seq == "up":
        vote = "BUY"
    elif seq == "down":
        vote = "SELL"
    else:
        vote = "NEUTRAL"

    # Frequent direction flips are the honest warning that this read is noise
    # on this timeframe; say so instead of pretending it is a trend.
    recent = events[-3:]
    flips = sum(1 for a, b in zip(recent, recent[1:])
                if a["direction"] != b["direction"])
    choppy = len(recent) >= 3 and flips >= 2

    sweeps = [x for x in (_sweep(window, hi, local, "high"),
                          _sweep(window, lo, local, "low")) if x]
    sweeps.sort(key=lambda x: x["index"])
    trend = ("bullish" if seq == "up" else "bearish" if seq == "down"
             else "ranging")

    # ---- character state -------------------------------------------------
    # The character is the market's directional bias read off the confirmed
    # sequence. The *changes* are the CHoCH transitions; the latest one is
    # what a human wants to know: what was the character, what is it now,
    # and how fresh is that change.
    changes = _character_changes(events, offset)
    last_change = changes[-1] if changes else None
    character_now = (character_of("up" if last["direction"] == "up" else "down")
                     if last is not None else trend)
    # Before any break the character is whatever the swing sequence reads.
    if last is None:
        character_now = trend

    change_bars_ago = None if last_change is None else index - last_change["index"]
    change_fresh = (change_bars_ago is not None
                    and change_bars_ago <= CHARACTER_AGE_BARS)

    # ---- change quality --------------------------------------------------
    # Not every character flip is worth telling a human about. On M5 the
    # character can ping-pong between bullish and bearish every few bars;
    # announcing each of those is noise, not information. A change is
    # *confirmed* only when it has displacement and the character did not
    # simply oscillate between the same two states. Otherwise it is a *weak*
    # change: real, but not something to act on or to announce.
    change_quality = None
    change_quality_reasons = []
    if last_change is not None:
        weak_reasons = []
        if not last_change["displacement"]:
            weak_reasons.append("no displacement")
        # Ping-pong: the character went A -> B -> A, i.e. it came straight
        # back to where it started. That is an oscillation, not a settled
        # change of character. (Consecutive changes always chain from one
        # to the next, so the test is a *return*, not adjacency.)
        recent = changes[-3:]
        oscillates = (len(recent) >= 3
                      and recent[-1]["to"] == recent[-3]["from"]
                      and recent[-2]["to"] != recent[-3]["from"])
        if oscillates:
            weak_reasons.append("character is oscillating between two states")
        change_quality = "confirmed" if not weak_reasons else "weak"
        change_quality_reasons = weak_reasons

    if not events:
        state = "no confirmed break yet"
    elif last["kind"] == "choch" and last["index"] >= local - SWEEP_MAX_BARS * 2:
        state = f"CHoCH {last['direction']} at {last['level']:.2f}"
    elif last["kind"] == "choch":
        state = f"CHoCH {last['direction']} at {last['level']:.2f} (older)"
    else:
        state = f"BOS {last['direction']} at {last['level']:.2f}"

    character_state = {
        "current": character_now,
        "trend": trend,
        "changes": len(changes),
        "last_change": None if last_change is None else {
            "from": last_change["from"],
            "to": last_change["to"],
            "direction": last_change["direction"],
            "kind": last_change["kind"],
            "level": round(last_change["level"], 2),
            "close": round(last_change["close"], 2),
            "displacement": last_change["displacement"],
            "bars_ago": change_bars_ago,
            "time": last_change["time"],
            "detail": last_change["detail"],
        },
        "quality": change_quality,
        "quality_reasons": change_quality_reasons,
        "fresh": change_fresh,
        "stale": change_bars_ago is not None and not change_fresh,
        "confirmed": change_quality == "confirmed" and change_fresh,
        "history": [{"from": c["from"], "to": c["to"],
                     "direction": c["direction"], "kind": c["kind"],
                     "level": round(c["level"], 2),
                     "displacement": c["displacement"],
                     "index": c["index"], "time": c["time"]}
                    for c in changes[-MAX_CHARACTER_CHANGES:]],
    }

    return {
        "ready": True,
        "index": index,
        "time": bars[index]["time"].isoformat(),
        "strength": strength,
        "atr": round(atr, 2) if atr else None,
        "trend": trend,
        "vote": vote,
        "state": state,
        "choppy": choppy,
        "character": character_state,
        "last_event": None if last is None else {
            "kind": last["kind"], "direction": last["direction"],
            "level": round(last["level"], 2), "close": round(last["close"], 2),
            "displacement": last["displacement"],
            "bars_ago": local - last["index"],
            "time": last["time"].isoformat(), "detail": last["detail"]},
        "events": [{"kind": e["kind"], "direction": e["direction"],
                    "level": round(e["level"], 2),
                    "index": offset + e["index"],
                    "time": e["time"].isoformat(),
                    "displacement": e["displacement"],
                    "detail": e["detail"]} for e in events[-MAX_EVENTS:]],
        "swing_high": None if hi is None else {
            "price": round(hi["price"], 2), "index": offset + hi["index"],
            "time": hi["time"].isoformat(),
            "confirmed": hi["confirmed_at"] <= local},
        "swing_low": None if lo is None else {
            "price": round(lo["price"], 2), "index": offset + lo["index"],
            "time": lo["time"].isoformat(),
            "confirmed": lo["confirmed_at"] <= local},
        "sweeps": [{**x, "index": offset + x["index"]} for x in sweeps],
        "fvgs": [{**g, "index": offset + g["index"],
                  "time": g["time"].isoformat()}
                 for g in fvgs(window, local, atr)],
        "hint": ("Structure breaks describe closed candles only. A CHoCH is a "
                 "hypothesis that the character changed, not a reversal signal, "
                 "and no order is placed."
                 + (" The last three breaks flip direction repeatedly: on this "
                    "timeframe the structure read is choppy, so weight it "
                    "lightly." if choppy else "")
                 + (" The character change is more than "
                    f"{CHARACTER_AGE_BARS} bars old; treat it as background "
                    "context rather than a fresh change." if character_state["stale"] else "")),
    }


def character(bars: list[dict], index: int,
              strength: int = DEFAULT_STRENGTH) -> dict:
    """The character read on its own: current character and its transitions.

    A thin wrapper over `read` so callers that only care about the character
    do not have to know the shape of the whole structure payload. Returns the
    same `{"ready": False, "reason": ...}` contract when there is not enough
    closed-bar history.
    """
    out = read(bars, index, strength=strength)
    if not out.get("ready"):
        return out
    return out["character"]
