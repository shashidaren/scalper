"""Did the app mark the same zone as another trader, or is it luck?

    python3 -m gold_bot.zone_compare "2026-12-23 14:30 buy 3598-3600.5"

Run it on the server. Give one quoted note per zone, as many as you like: when it
was posted (Malaysia time), buy or sell, and its low and high. It rebuilds the
zones `/zones` had at that moment from the recorded MT5 prices. Nothing is saved
or sent, so the notes stay with you. It takes about half a minute.

The app nearly always has some zone near price, so some will match by luck. The
last line says how many would: the same zone, as far from price, at random times.
An overlap means the two agree, not that the zone works (docs/research-notes.md).
"""
from __future__ import annotations

import argparse
import random
import re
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


def compare(notes: list[dict], bars: list[dict], *, times: int = RANDOM_TIMES,
            seed: int = 1) -> dict:
    """Each note's match, and how often the same zone matches at random times."""
    rows = []
    for note in notes:
        i = closed_bar(bars, note["time"])
        zones = app_zones(bars, i) if i is not None else []
        rows.append({"note": note, "bar": i, "zones": zones, "match": match(note, zones)})
    seen = [r for r in rows if r["bar"] is not None]
    pool = range(min(WARMUP, len(bars) // 2), len(bars))
    picks = random.Random(seed).sample(pool, min(times, len(pool))) if seen else []
    for i in picks:
        zones = app_zones(bars, i)
        for r in seen:
            shift = bars[i]["close"] - bars[r["bar"]]["close"]
            r["luck"] = r.get("luck", 0) + bool(match(r["note"], zones, shift)) / len(picks)
    return {"rows": rows, "compared": len(seen),
            "matched": sum(bool(r["match"]) for r in seen),
            "luck": sum(r["luck"] for r in seen)}


def _name(z: dict) -> str:
    return f"{'BUY' if z['side'] == 'long' else 'SELL'} {z['lo']:.2f}-{z['hi']:.2f}"


def describe(out: dict, bars: list[dict]) -> str:
    def clock(t: datetime) -> str:
        return t.replace(tzinfo=timezone.utc).astimezone(MYT).strftime("%Y-%m-%d %H:%M")

    lines = []
    for r in out["rows"]:
        lines.append(f"{clock(r['note']['time'])} MYT  his {_name(r['note'])}")
        if r["bar"] is None:
            lines.append("  no recorded prices then (recorded: "
                         f"{clock(bars[0]['time'])} to {clock(bars[-1]['time'])} MYT)\n")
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
