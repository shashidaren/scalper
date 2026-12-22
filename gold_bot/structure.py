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
* **Sweep** — price takes out a swing extreme and closes back inside it
  within `SWEEP_MAX_BARS` bars. Liquidity grab, not a break.
* **FVG** (fair value gap / imbalance) — three consecutive bars where bar 1's
  high is below bar 3's low (bullish) or bar 1's low is above bar 3's high
  (bearish); `min_gap` filters microscopic gaps on a 0.01-tick symbol.
* **Order block candidate** — the last opposing candle within eight bars
  before a confirmed close-through-structure break whose own body clears the
  ATR displacement threshold. Full candle range is shown; later close-through
  invalidates it. This is a common chart convention, not verified order-flow
  data and not a validated signal.

Honesty notes (read before trading this)
----------------------------------------
* BOS/CHoCH is *descriptive*. It says what the closed bars did. It is not a
  validated edge, not a prediction, and nothing here places an order.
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
MAX_ORDER_BLOCKS = 4       # recent descriptive blocks returned per read
OB_LOOKBACK = 8            # search this many bars before a confirmed displacement
STRUCT_LOOKBACK = 240      # bars of context the read uses (bounded, O(n))
MAX_CHARACTER_CHANGES = 8  # character transitions kept per read
CHARACTER_AGE_BARS = 3     # a character change older than this is "stale"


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
        high, low = bars[i]["high"], bars[i]["low"]
        left = bars[i - k:i]
        right = bars[i + 1:i + k + 1]
        # Strict on the left, non-strict on the right: reports the first bar
        # of a tied peak/trough once, and returns no pivots on a flat range.
        if high > max(b["high"] for b in left) and high >= max(b["high"] for b in right):
            out.append({"kind": "high", "index": i, "price": high,
                        "time": bars[i]["time"], "confirmed_at": i + k,
                        "strength": k})
        if low < min(b["low"] for b in left) and low <= min(b["low"] for b in right):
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
            atr: float | None = None) -> tuple[list[dict], str]:
    """Walk forward from the earliest confirmed pivot, emitting breaks.

    Events are emitted in bar order so the *last* one is the current
    structural state. A break is close-confirmed and displacement-filtered
    using the ATR as of the breaking bar (matching `order_blocks()` so
    historical displacement flags never repaint as later volatility changes).
    """
    events: list[dict] = []
    known: list[dict] = []
    broken_levels: set[tuple[str, float]] = set()
    seq = "mixed"
    next_p = 0
    for i in range(index + 1):
        while next_p < len(pivots) and pivots[next_p]["confirmed_at"] <= i:
            known.append(pivots[next_p])
            next_p += 1
        if not known:
            continue
        hi, lo = _last(known, "high"), _last(known, "low")
        b = bars[i]
        broke_up = hi is not None and i > hi["index"] and b["close"] > hi["price"]
        broke_dn = lo is not None and i > lo["index"] and b["close"] < lo["price"]
        # Skip pivot levels that were already broken earlier in the window
        # (keyed by pivot index so distinct equal highs/lows can still break).
        if broke_up and ("high", hi["index"]) in broken_levels:
            broke_up = False
        if broke_dn and ("low", lo["index"]) in broken_levels:
            broke_dn = False
        if not (broke_up or broke_dn):
            continue
        atr_at_bar = entries._atr(bars[max(0, i - entries.ATR_N):i + 1])
        if atr_at_bar is None:
            atr_at_bar = atr
        body = abs(b["close"] - b["open"])
        moved = atr_at_bar is not None and body >= DISPLACEMENT_ATR * atr_at_bar
        if broke_up:
            kind = "choch" if seq == "down" else "bos"
            level, label = hi["price"], "high"
            broken_levels.add(("high", hi["index"]))
        else:
            kind = "choch" if seq == "up" else "bos"
            level, label = lo["price"], "low"
            broken_levels.add(("low", lo["index"]))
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


def gap_at(bars: list[dict], j: int, atr: float | None) -> dict | None:
    """The three-bar imbalance completed by bar `j`, if it clears the size floor."""
    floor = max(MIN_GAP_ABS, (atr or 0.0) * MIN_GAP_ATR)
    a, c = bars[j - 2], bars[j]
    if c["low"] - a["high"] >= floor:
        return {"side": "bullish", "lo": a["high"], "hi": c["low"], "index": j}
    if a["low"] - c["high"] >= floor:
        return {"side": "bearish", "lo": c["high"], "hi": a["low"], "index": j}
    return None


def fills_gap(gap: dict, bar: dict) -> bool:
    """True when `bar` wicks all the way to the far edge of `gap`."""
    if gap["side"] == "bullish":
        return bar["low"] <= gap["lo"]
    return bar["high"] >= gap["hi"]


def fvgs(bars: list[dict], index: int, atr: float | None,
         limit: int = MAX_FVGS, lookback: int = 60) -> list[dict]:
    """Unfilled three-bar imbalances as of `index`, newest first.

    Only the last `lookback` bars are scanned (worst-case O(lookback^2),
    bounded by the small default lookback window).
    """
    out: list[dict] = []
    start = max(2, index - lookback + 1)
    for j in range(index, start - 1, -1):
        gap = gap_at(bars, j, atr)
        if gap is None:
            continue
        if any(fills_gap(gap, b) for b in bars[j + 1:index + 1]):
            continue
        gap["time"] = bars[j]["time"]
        out.append(gap)
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------ order blocks

def order_blocks(bars: list[dict], events: list[dict], index: int,
                 lookback: int = OB_LOOKBACK,
                 limit: int = MAX_ORDER_BLOCKS) -> list[dict]:
    """Candidate last-opposing-candle zones before confirmed displacement breaks.

    Bullish blocks use the last down-close candle before an up BOS/CHoCH;
    bearish blocks use the last up-close candle before a down break. The break
    must be close-confirmed by ``_breaks`` and its own-bar body must clear the
    ATR displacement threshold. Zones are full candle wicks. A later close
    through the far edge invalidates the candidate; an overlap marks it
    retested. This is descriptive context, not a trade signal.
    """
    found: list[dict] = []
    if not bars or not 0 <= index < len(bars):
        return found
    for event in events:
        formed = event.get("index", -1)
        direction = event.get("direction")
        if formed < 1 or formed > index or direction not in ("up", "down"):
            continue
        origin = None
        start = max(0, formed - max(1, int(lookback)))
        for j in range(formed - 1, start - 1, -1):
            candle = bars[j]
            opposing = (candle["close"] < candle["open"] if direction == "up"
                        else candle["close"] > candle["open"])
            if opposing:
                origin = j
                break
        if origin is None:
            continue

        atr_at_break = entries._atr(bars[max(0, formed - entries.ATR_N):formed + 1])
        if not atr_at_break:
            continue
        break_bar = bars[formed]
        displacement = abs(break_bar["close"] - break_bar["open"])
        if displacement < DISPLACEMENT_ATR * atr_at_break:
            continue

        candle = bars[origin]
        lo, hi = float(candle["low"]), float(candle["high"])
        if lo >= hi:
            continue
        side = "bullish" if direction == "up" else "bearish"
        status = "active"
        invalidated_at = None
        retested_at = None
        for j in range(formed + 1, index + 1):
            later = bars[j]
            invalid = (later["close"] < lo if side == "bullish"
                       else later["close"] > hi)
            if invalid:
                status = "invalidated"
                invalidated_at = later["time"].isoformat()
                break
            overlaps = later["low"] <= hi and later["high"] >= lo
            if overlaps:
                status = "retested"
                retested_at = later["time"].isoformat()

        found.append({
            "side": side, "kind": "order_block",
            "low": round(lo, 2), "high": round(hi, 2),
            "origin_index": origin, "formed_index": formed,
            "time": candle["time"].isoformat(),
            "formed_at": break_bar["time"].isoformat(),
            "break_kind": event.get("kind", "break"),
            "status": status,
            "retested_at": retested_at,
            "invalidated_at": invalidated_at,
            "displacement_atr": round(displacement / atr_at_break, 2),
            "detail": (f"last opposing candle before close-confirmed {event.get('kind', 'structure')} "
                       f"{direction} break; descriptive only"),
        })
    found.sort(key=lambda b: (b["formed_index"], b["origin_index"]), reverse=True)
    return found[:max(0, int(limit))]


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
        return {"ready": False, "reason": "Waiting for closed bars.", "order_blocks": []}
    index = min(index, len(bars) - 1)
    need = strength * 2 + 6
    if index < need:
        return {"ready": False,
                "reason": f"Need {need + 1} closed bars for a stable swing read "
                          f"({index + 1} available)", "order_blocks": []}
    offset = max(0, index - lookback + 1)
    window = bars[offset:index + 1]
    local = len(window) - 1

    atr = entries._atr(bars[max(offset, index - 80):index + 1])
    pivots = swings(window, strength)
    if len(pivots) < 4:
        return {"ready": False, "reason": "Not enough confirmed swing pivots yet.",
                "order_blocks": []}

    events, seq = _breaks(window, pivots, local, atr)
    blocks = order_blocks(window, events, local)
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

    # Describe the break sequence, not a prediction or the separate CHoCH
    # reversal setup. The first break establishes a direction; only a break
    # against an established direction is a change.
    changes = [e for e in events if e["kind"] == "choch"]
    last_change = changes[-1] if changes else None

    def _character_label(seq_label: str, direction: str) -> str:
        if seq_label == "up":
            return "bullish"
        if seq_label == "down":
            return "bearish"
        return "ranging"

    def _change_payload(ev: dict) -> dict:
        return {
            "from": _character_label(ev["prior_sequence"], ev["direction"]),
            "to": "bullish" if ev["direction"] == "up" else "bearish",
            "direction": ev["direction"],
            "kind": ev["kind"],
            "time": ev["time"].isoformat(),
            "level": round(ev["level"], 2),
            "bars_ago": local - ev["index"],
            "displacement": ev["displacement"],
            "index": offset + ev["index"],
        }

    last_bars_ago = None if last_change is None else local - last_change["index"]
    fresh = last_bars_ago is not None and last_bars_ago <= CHARACTER_AGE_BARS
    character = {
        "current": trend,
        "basis": "break sequence" if events else "confirmed swing sequence",
        "last_change": None if last_change is None else _change_payload(last_change),
        "history": [_change_payload(e) for e in changes[-MAX_CHARACTER_CHANGES:]],
        "changes": len(changes),
        "fresh": fresh,
        "stale": last_bars_ago is not None and not fresh,
        "choppy": choppy,
    }

    if not events:
        state = "no confirmed break yet"
    elif last["kind"] == "choch" and last["index"] >= local - SWEEP_MAX_BARS * 2:
        state = f"CHoCH {last['direction']} at {last['level']:.2f}"
    elif last["kind"] == "choch":
        state = f"CHoCH {last['direction']} at {last['level']:.2f} (older)"
    else:
        state = f"BOS {last['direction']} at {last['level']:.2f}"

    return {
        "ready": True,
        "index": index,
        "time": bars[index]["time"].isoformat(),
        "strength": strength,
        "atr": round(atr, 2) if atr else None,
        "trend": trend,
        "character": character,
        "vote": vote,
        "state": state,
        "choppy": choppy,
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
        "order_blocks": [{**block,
                          "origin_index": offset + block["origin_index"],
                          "formed_index": offset + block["formed_index"]}
                         for block in blocks],
        "hint": ("Structure breaks describe closed candles only. A CHoCH is a "
                 "hypothesis that the character changed, not a reversal signal, "
                 "and no order is placed."
                 + (" The last three breaks flip direction repeatedly: on this "
                    "timeframe the structure read is choppy, so weight it "
                    "lightly." if choppy else "")),
    }

# ------------------------------------------------- external swing structure
EXTERNAL_SPAN = 6      # bars each side that must not exceed the pivot


def is_external(bars: list[dict], pivot: dict, index: int,
                span: int = EXTERNAL_SPAN) -> bool:
    """Whether `pivot` is the extreme of its whole ±`span` neighbourhood.

    A 3-bar pivot is only a *local* turn; "the swing that produced the most
    recent high/low" needs a wider test or every micro-dip qualifies. The
    neighbourhood has to be fully observed (``index`` must be past it), so a
    pivot too close to the right edge is never labelled external yet.
    """
    k = max(1, int(span))
    i = pivot["index"]
    if i - k < 0 or i + k > index:
        return False
    segment = bars[i - k:i + k + 1]
    if pivot["kind"] == "high":
        return pivot["price"] >= max(b["high"] for b in segment)
    return pivot["price"] <= min(b["low"] for b in segment)


def external_swings(bars: list[dict], index: int,
                    strength: int = DEFAULT_STRENGTH,
                    span: int = EXTERNAL_SPAN) -> list[dict]:
    """Confirmed pivots that also clear the external (`is_external`) test.

    `confirmed_at` is widened to `index + span`, because the external label is
    not knowable until the right-hand neighbourhood has printed. Only bars up
    to `index` are read.
    """
    index = min(index, len(bars) - 1)
    if index < 0:
        return []
    out: list[dict] = []
    for pivot in swings(bars[:index + 1], strength):
        if is_external(bars, pivot, index, span):
            out.append({**pivot, "external": True,
                        "confirmed_at": pivot["index"] + max(int(strength), int(span))})
    return out


def swing_origin(pivots: list[dict], index: int, direction: str) -> dict | None:
    """The confirmed swing the CHoCH has to break — not an internal micro-dip.

    `direction="up"` (bullish CHoCH): the confirmed swing **high** that produced
    the most recent confirmed swing low. `direction="down"`: the confirmed swing
    **low** that produced the most recent confirmed swing high. Returns the
    origin pivot plus the anchoring swing that followed it, or None when either
    is missing.
    """
    if direction not in ("up", "down"):
        return None
    known = [p for p in pivots if p["confirmed_at"] <= index and p["index"] <= index]
    if not known:
        return None
    anchor_kind, origin_kind = ("low", "high") if direction == "up" else ("high", "low")
    anchors = [p for p in known if p["kind"] == anchor_kind]
    if not anchors:
        return None
    anchor = anchors[-1]
    origins = [p for p in known if p["kind"] == origin_kind and p["index"] < anchor["index"]]
    if not origins:
        return None
    origin = origins[-1]
    return {"pivot": origin, "anchor": anchor,
            "level": origin["price"], "anchor_level": anchor["price"],
            "kind": origin["kind"]}


def events(bars: list[dict], pivots: list[dict], index: int,
           atr: float | None = None) -> tuple[list[dict], str]:
    """Public alias for the close-confirmed break walk (`_breaks`)."""
    return _breaks(bars, pivots, index, atr)
