"""Did the app mark the same zone as another trader, or is it luck?

    python3 -m gold_bot.zone_compare "2026-12-23 14:30 buy 3598-3600.5"

The Compare zones tab (`/compare`) draws the same comparison from the candles the
server has in memory. This command, run on the server, reads the recorded prices
instead. Give one quoted note per zone, as many as you like: when it was posted
(Malaysia time), buy or sell, and its low and high. It rebuilds the zones
`/zones` had at that moment. Nothing is saved or sent, so the notes stay with
you. It takes about half a minute.

The app nearly always has some zone near price, so some will match by luck. The
last line says how many would: the same zone, as far from price, at random times.
An overlap means the two agree, not that the zone works (docs/research-notes.md).
"""
from __future__ import annotations

import argparse
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import engine, live_guide, research_capture, zone_call_alerts, zone_calls
from .consensus import SIGNAL_BARS
from .journal_check import captured_bars
from .sessions import MYT_ZONE

M5 = timedelta(minutes=5)
MYT = ZoneInfo(MYT_ZONE)
RANDOM_TIMES = 100
PAGE_RANDOM_TIMES = 60
PAGE_BARS = (72, 48)   # M5 candles drawn before and after his message
FAR = 0.05             # a zone further from price than this is a typing mistake
WARMUP = 300           # bars an app zone needs behind it before it is compared
LIVE = (zone_calls.WATCHING, zone_calls.IN_ZONE, zone_calls.CONFIRMED)
NOTE = re.compile(r"\s*(\d{4}-\d\d-\d\d)[ T](\d{1,2}:\d\d)\s+(buy|sell)\s+"
                  r"([\d.,]+)\s*(?:-|–|to|\s)\s*([\d.,]+)\s*", re.IGNORECASE)


def parse(note: str) -> dict:
    found = NOTE.fullmatch(note)
    if not found:
        raise ValueError(f"cannot read {note!r}; write it like "
                         '"2026-12-23 14:30 buy 3598-3600.5"')
    day, clock, side, a, b = found.groups()
    local = datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M").replace(tzinfo=MYT)
    lo, hi = sorted(float(x.replace(",", "")) for x in (a, b))
    if lo == hi:
        raise ValueError(f"the zone in {note!r} has no height")
    return {"time": local.astimezone(timezone.utc).replace(tzinfo=None),
            "side": "long" if side.lower() == "buy" else "short", "lo": lo, "hi": hi}


def closed_bar(bars: list[dict], when: datetime) -> int | None:
    """The last M5 bar closed at `when`, if prices were being recorded then."""
    known = [i for i, b in enumerate(bars) if b["time"] + M5 <= when]
    if known and when - (bars[known[-1]]["time"] + M5) < 2 * M5:
        return known[-1]
    return None


def app_zones(bars: list[dict], i: int) -> list[dict]:
    """The zones `/zones` showed as live at the close of bar `i`."""
    window, bar = bars[max(0, i + 1 - SIGNAL_BARS):i + 1], bars[i]
    status = {"active": True, "connected": True, "quote_fresh": True,
              "market_data_stale": False, "point_size": 0.01, "bid": bar["close"],
              "ask": round(bar["close"] + bar["spread"], 2), "spread": bar["spread"],
              "quote_time_utc": (bar["time"] + M5).isoformat()}
    block, _ = zone_call_alerts.read_calls(
        window, status, live_guide.compute(window, status, 1000, 0.5),
        zone_calls.ZoneCallConfig(), zone_calls.CallMemory())
    return [c for c in block["candidates"] if c["state"] in LIVE]


def match(zone: dict, zones: list[dict], shift: float = 0.0) -> dict | None:
    """The app's same-side zone that covers most of `zone`, moved by `shift`."""
    lo, hi = zone["lo"] + shift, zone["hi"] + shift
    best, shared = None, 0.0
    for z in zones:
        both = min(hi, z["hi"]) - max(lo, z["lo"])
        if z["side"] == zone["side"] and both > shared:
            best, shared = z, both
    return best


def random_bars(bars: list[dict], times: int, seed: int = 1) -> list[int]:
    pool = range(min(WARMUP, len(bars) // 2), len(bars))
    return random.Random(seed).sample(pool, min(times, len(pool)))


def luck(note: dict, price: float, samples: list[tuple]) -> float:
    """How often the zone, kept as far from price, matches at random times."""
    return sum(bool(match(note, zones, close - price))
               for close, zones in samples) / len(samples)


def compare(notes: list[dict], bars: list[dict], *, times: int = RANDOM_TIMES) -> dict:
    """Each note's match, and how often the same zone matches at random times."""
    rows = []
    for note in notes:
        i = closed_bar(bars, note["time"])
        zones = app_zones(bars, i) if i is not None else []
        rows.append({"note": note, "bar": i, "zones": zones, "match": match(note, zones)})
    seen = [r for r in rows if r["bar"] is not None]
    samples = [(bars[i]["close"], app_zones(bars, i))
               for i in (random_bars(bars, times) if seen else [])]
    for r in seen:
        r["luck"] = luck(r["note"], bars[r["bar"]]["close"], samples)
    return {"rows": rows, "compared": len(seen),
            "matched": sum(bool(r["match"]) for r in seen),
            "luck": sum(r["luck"] for r in seen)}


def _clock(t: datetime) -> str:
    return t.replace(tzinfo=timezone.utc).astimezone(MYT).strftime("%Y-%m-%d %H:%M")


class Comparer:
    """The Compare zones tab. Keeps no notes: only the app's own zones, so a page
    that asks again is cheap, and the zones at random times, worked out once a day
    in the background because they take a minute."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._one_at_a_time = threading.Lock()
        self._zones: dict[datetime, list[dict]] = {}
        self._samples: list[tuple] | None = None
        self._sampled_at: datetime | None = None
        self._working = False

    def _zones_at(self, bars: list[dict], i: int) -> list[dict]:
        key = bars[i]["time"]
        with self._one_at_a_time:             # a second of work each
            if key not in self._zones:
                while len(self._zones) >= 100:
                    del self._zones[next(iter(self._zones))]
                self._zones[key] = app_zones(bars, i)
            return self._zones[key]

    def samples(self, bars: list[dict]) -> list[tuple] | None:
        """The zones at random times, or None while they are being worked out."""
        with self._lock:
            old = (self._sampled_at is None
                   or bars[-1]["time"] - self._sampled_at > timedelta(days=1))
            if old and not self._working:
                self._working = True
                threading.Thread(target=self._work, args=(bars,), daemon=True).start()
            return self._samples

    def _work(self, bars: list[dict]) -> None:
        try:
            samples = []
            for i in random_bars(bars, PAGE_RANDOM_TIMES):
                began = time.monotonic()
                samples.append((bars[i]["close"], app_zones(bars, i)))
                time.sleep(time.monotonic() - began)     # leave room for the feed
            with self._lock:
                self._samples, self._sampled_at = samples, bars[-1]["time"]
        finally:
            with self._lock:
                self._working = False

    def view(self, text: str, bars: list[dict]) -> dict:
        """What the page draws. ValueError says why it cannot."""
        note = parse(text)
        if not bars:
            raise ValueError("Waiting for live MT5 candles. Try again in a moment.")
        i = closed_bar(bars, note["time"])
        if i is None:
            raise ValueError(
                "No candles for that time. The server has "
                f"{_clock(bars[0]['time'])} to {_clock(bars[-1]['time'] + M5)} "
                "Malaysia time, and the market is closed at weekends.")
        price = bars[i]["close"]
        if max(note["lo"] - price, price - note["hi"]) > FAR * price:
            raise ValueError(f"That zone is far from the price then ({price:.2f}). "
                             "Check the numbers.")
        zones = self._zones_at(bars, i)
        same, samples = match(note, zones), self.samples(bars)
        first = max(0, i + 1 - PAGE_BARS[0])
        return {
            "note": {**note, "time": note["time"].isoformat()},
            "price": price, "posted_index": i - first,
            "short_history": i + 1 < SIGNAL_BARS, "matched": same is not None,
            "luck": luck(note, price, samples) if samples else None,
            "zones": [{**{k: z[k] for k in ("side", "lo", "hi", "kind", "state",
                                            "formed_at")}, "match": z is same}
                      for z in zones],
            "bars": [{"time": b["time"].isoformat(),
                      **{k: b[k] for k in ("open", "high", "low", "close")}}
                     for b in bars[first:i + 1 + PAGE_BARS[1]]]}


def _name(z: dict) -> str:
    return f"{'BUY' if z['side'] == 'long' else 'SELL'} {z['lo']:.2f}-{z['hi']:.2f}"


def describe(out: dict, bars: list[dict]) -> str:
    lines = []
    for r in out["rows"]:
        lines.append(f"{_clock(r['note']['time'])} MYT  his {_name(r['note'])}")
        if r["bar"] is None:
            lines.append("  no recorded prices then (recorded: "
                         f"{_clock(bars[0]['time'])} to {_clock(bars[-1]['time'])} MYT)\n")
            continue
        lines.append(f"  price then: {bars[r['bar']]['close']:.2f}")
        if r["bar"] + 1 < SIGNAL_BARS:
            lines.append(f"  only {r['bar'] + 1} recorded bars before it: the live "
                         f"page had {SIGNAL_BARS}, so its zones may have differed")
        for z in r["zones"]:
            mark = "  <- overlaps his" if z is r["match"] else ""
            lines.append(f"  app: {_name(z)}  {z['kind']}, "
                         f"{z['state'].lower().replace('_', ' ')}{mark}")
        if not r["match"]:
            lines.append("  none of these overlaps his zone" if r["zones"]
                         else "  the app had no zone then")
        lines.append("")
    if out["compared"]:
        lines.append(f"Same zone: {out['matched']} of {out['compared']}. "
                     f"By luck alone: about {out['luck']:.1f} of {out['compared']}.")
        if out["compared"] < 30:
            lines.append("Too few to tell. Aim for 30 or more, and note every zone "
                         "he posts, not only the good ones.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("notes", nargs="+", metavar='"2026-12-23 14:30 buy 3598-3600.5"')
    ap.add_argument("--capture", default=str(research_capture.DEFAULT_DIR))
    ap.add_argument("--csv", help="M5 bid bars with spread, instead of --capture")
    args = ap.parse_args(argv)
    try:
        notes = [parse(n) for n in args.notes]
    except ValueError as exc:
        ap.error(str(exc))
    bars = (engine.load_bars(args.csv, now=None) if args.csv
            else captured_bars(Path(args.capture)))
    if not bars:
        ap.error("no recorded prices yet; run this on the server")
    print(describe(compare(notes, bars, times=RANDOM_TIMES), bars))


if __name__ == "__main__":
    main()
