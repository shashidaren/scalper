"""Do these buy/sell rules beat random entries? (docs/research-notes.md)

    python3 -m gold_bot.rule_eval --csv m5.csv                     # all but the vote
    python3 -m gold_bot.rule_eval --csv m5.csv --rules vote --from 2024-09-01 --split 2025-09-01
    python3 -m gold_bot.rule_eval --csv m5.csv --rules sweep,peek  # research sweep

`m5.csv` holds M5 bid bars with their spread, as MT5 exports them (`--spread`
overrides it with one value in dollars). A buy enters at the ask and
leaves at the bid; a sell the reverse, so its stop triggers when bid high plus
spread reaches it. The stop wins when a bar touches both.

Control: random entries with the same side, stop and target distance (scaled by
ATR) and time limit, in the same month and hour of day. `peek` looks ahead on
purpose and must pass, or the test itself is broken.
"""
from __future__ import annotations

import argparse
import math
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property
from multiprocessing import Pool
from typing import Callable

from . import consensus, engine, entries, london_zone, simple_guide, sessions
from .engine import (AUTO_COOLDOWN, GAP_COOLDOWN, GAP_MINUTES, MKT_SLIP,
                     STOP_SLIP, weekend_blocked)

CONTROLS = 20              # random entries per trade
LIVE_BARS = consensus.SIGNAL_BARS   # M5 history the live signals read
PASS_T = 3.0               # standard errors above the control, clustered by day
GAP = timedelta(minutes=GAP_MINUTES)
SWEEP_LOOKBACK = 2000      # bounded M5 history for completed session levels
SWEEP_HOLD_BARS = 12       # one hour maximum for the research sweep rule


@dataclass(frozen=True)
class Signal:
    i: int                 # decided at the close of bar i, filled at i+1 open
    long: bool
    stop: float
    target: float
    hold: int              # M5 bars
    atr: float             # scales the control's stop and target
    flat: Callable | None = None   # bar time -> the time to be flat by
    any_hour: bool = False         # the hour is the rule: control at any hour


class Market:
    def __init__(self, bars: list[dict], spread: float | None = None):
        if spread is not None:
            bars = [{**b, "spread": spread} for b in bars]
        self.bars = bars
        self.atr = _atr(bars)
        self.hours = _hours(bars)                  # closed hourly bars
        hourly = _atr(self.hours)
        self.atr_h1 = [None] * len(bars)           # latest closed hour's ATR
        known, k = None, 0
        for i in range(len(bars)):
            while k < len(self.hours) and self.hours[k]["last"] <= i:
                known, k = hourly[k], k + 1
            self.atr_h1[i] = known
        self.reopen = set()                        # just after a gap
        for i in range(1, len(bars)):
            if bars[i]["time"] - bars[i - 1]["time"] > GAP:
                self.reopen.update(range(i, i + GAP_COOLDOWN))

    @cached_property
    def london_events(self) -> list[dict]:
        """`london_zone.collect_events`, seeing only as far back as the live
        server does (the card rescans all of it for every plan)."""
        cfg = london_zone.LondonZoneConfig()
        after = cfg.max_tap_wait_bars + cfg.confirm_window_bars + 3
        events, seen = [], set()
        for start in range(0, len(self.bars), 1500):
            low = max(0, start - LIVE_BARS)
            window = self.bars[low:start + 1500 + after]
            for i in range(start - low, min(start + 1500, len(self.bars)) - low):
                if not london_zone.in_session(window[i]["time"], cfg):
                    continue
                for c in london_zone.formation_candidates(window, i, cfg):
                    key = (c["formed_at"], c["origin_time"], c["lo"], c["hi"])
                    if c["formed_index"] != i or key in seen:
                        continue
                    seen.add(key)
                    event = london_zone.walk_candidate(
                        window, c, min(len(window) - 1, i + after - 1), cfg,
                        stop_at_confirmation=True)
                    if event.get("confirmed_index") is not None:
                        event["confirmed_index"] += low
                    events.append(event)
        return events

    def fillable(self, i: int) -> bool:
        b = self.bars
        return (i + 1 < len(b) and b[i + 1]["time"] - b[i]["time"] <= GAP
                and not weekend_blocked(b[i + 1]["time"]))

    def resolve(self, s: Signal) -> tuple[float, int] | None:
        """(result in R, exit bar), or None when the trade cannot be taken."""
        if not self.fillable(s.i):
            return None
        bars, start = self.bars, s.i + 1
        sign = 1 if s.long else -1
        entry = bars[start]["open"] + (bars[start]["spread"] + MKT_SLIP if s.long
                                       else -MKT_SLIP)
        risk = sign * (entry - s.stop)
        if risk <= 0 or sign * (s.target - entry) <= 0:
            return None
        flat_at = s.flat(bars[start]["time"]) if s.flat else None

        def out(price: float, j: int):
            return sign * (price - entry) / risk, j

        def market(b: dict) -> float:
            return (b["close"] - MKT_SLIP if s.long
                    else b["close"] + b["spread"] + MKT_SLIP)

        last = min(len(bars) - 1, start + s.hold - 1)
        for j in range(start, last + 1):
            b = bars[j]
            if weekend_blocked(b["time"]) or (flat_at and b["time"] >= flat_at):
                return out(market(bars[j - 1]), j - 1)
            if s.long:
                if b["low"] <= s.stop:
                    return out(min(b["open"], s.stop) - STOP_SLIP, j)
                if b["high"] >= s.target:
                    return out(s.target, j)
            else:
                spread = b["spread"]
                if b["high"] + spread >= s.stop:
                    return out(max(b["open"] + spread, s.stop) + STOP_SLIP, j)
                if b["low"] + spread <= s.target:
                    return out(s.target, j)
        return out(market(bars[last]), last)

    def take(self, signals: list[Signal]) -> list[tuple[Signal, float]]:
        """One position at a time, like the live journal."""
        trades, free = [], 0
        for s in sorted(signals, key=lambda s: s.i):
            if s.i < free or s.i in self.reopen:
                continue
            done = self.resolve(s)
            if done:
                trades.append((s, done[0]))
                free = done[1] + AUTO_COOLDOWN
        return trades

    def controls(self, trades, *, per_trade: int = CONTROLS, seed: int = 1,
                 hourly: bool = False) -> list[float]:
        """Mean result of the random entries matched to each trade."""
        series = self.atr_h1 if hourly else self.atr
        pools: dict = defaultdict(list)
        for i, b in enumerate(self.bars):
            if series[i] and i not in self.reopen and self.fillable(i):
                month = (b["time"].year, b["time"].month)
                pools[month].append(i)
                pools[month + (b["time"].hour,)].append(i)
        rng = random.Random(seed)
        means = []
        for s, _ in trades:
            t, close = self.bars[s.i]["time"], self.bars[s.i]["close"]
            key = (t.year, t.month) if s.any_hour else (t.year, t.month, t.hour)
            down, up = (close - s.stop) / s.atr, (s.target - close) / s.atr
            results = []
            for _attempt in range(per_trade * 3):
                # a short capture may have no other bar in that hour
                j = rng.choice(pools.get(key) or pools[(t.year, t.month)])
                c, a = self.bars[j]["close"], series[j]
                done = self.resolve(Signal(j, s.long, c - down * a, c + up * a,
                                           s.hold, a, s.flat))
                if done:
                    results.append(done[0])
                    if len(results) == per_trade:
                        break
            means.append(sum(results) / len(results) if results else 0.0)
        return means


def _atr(bars: list[dict], n: int = 14) -> list[float | None]:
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


def _hours(bars: list[dict]) -> list[dict]:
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


# ------------------------------------------------------------------- rules

_SHARED: Market | None = None


def _share(m: Market) -> None:
    global _SHARED
    _SHARED = m


def _vote_chunk(span: tuple[int, int]) -> list[tuple]:
    bars = _SHARED.bars
    live = {"active": True, "connected": True, "quote_fresh": True,
            "market_data_stale": False}
    found = []
    for i in range(*span):
        if weekend_blocked(bars[i]["time"]):
            continue
        bid = bars[i]["close"]
        read = consensus.analyze(bars, i, quote={
            "bid": bid, "ask": bid + bars[i]["spread"], "point_size": 0.01})
        if consensus.entry_timing(read, [], live).get("technical_checks_passed"):
            plan = read["levels"]
            found.append((i, plan["side"] == "long", plan["stop"],
                          plan["targets"][0], read["atr"]))
    return found


def vote(m: Market, start: int = 0, workers: int = 2) -> list[Signal]:
    """The live 4-of-7 BUY/SELL message: its own stop and TP1."""
    start = max(start, consensus.MIN_BARS)
    spans = [(i, min(i + 2000, len(m.bars))) for i in range(start, len(m.bars), 2000)]
    with Pool(workers, initializer=_share, initargs=(m,)) as pool:
        chunks = pool.map(_vote_chunk, spans)
    return [Signal(i, long, stop, target, 12, atr)
            for chunk in chunks for i, long, stop, target, atr in chunk]


def _session_end(t: datetime) -> datetime:
    window = london_zone.session_window(t, london_zone.LondonZoneConfig())
    return window["end"] if window else t


def london(m: Market) -> list[Signal]:
    """The London-zone card's confirmed plans."""
    cfg = london_zone.LondonZoneConfig()
    out = []
    for e in m.london_events:
        if e["state"] != london_zone.CONFIRMED or not e["plan"]["valid"]:
            continue
        i = e["confirmed_index"]
        if (m.atr[i] and i + 1 < len(m.bars)
                and london_zone.in_session(m.bars[i + 1]["time"], cfg)):
            out.append(Signal(i, True, e["plan"]["stop"], e["plan"]["target"],
                              48, m.atr[i], _session_end))
    return out


def london12(m: Market) -> list[Signal]:
    """The same entries with a plain 1.2R target (the card's own minimum).

    The card's target is the nearest swing high, usually so close that its own
    gate rejects the plan. Risk limits are kept."""
    cfg = london_zone.LondonZoneConfig()
    out = []
    for e in m.london_events:
        plan, i = e.get("plan"), e.get("confirmed_index")
        if not plan or i is None or any(
                r.startswith(("risk ", "ATR ", "invalid levels: stop"))
                for r in plan["reject_reasons"]):
            continue
        if (m.atr[i] and i + 1 < len(m.bars)
                and london_zone.in_session(m.bars[i + 1]["time"], cfg)):
            target = plan["entry"] + cfg.min_r * (plan["entry"] - plan["stop"])
            out.append(Signal(i, True, plan["stop"], target, 48, m.atr[i],
                              _session_end))
    return out


def sweep(m: Market) -> list[Signal]:
    """Research replay of the /simple sweep in the London–NY window.

    The decision bar and the next entry bar must both be in the overlap. The
    guide's completed-session levels and middle-zone filter are reused, but
    the replay uses a bounded lookback and never reads a future bar to make a
    decision. `Market.resolve` subsequently fills at the next bar's open with
    spread and slippage, rather than assuming the guide's close is a fill.
    This is a research rule only; it does not alter the live guide or signals.
    """
    bars = m.bars
    fresh = {"active": True, "connected": True, "quote_fresh": True,
             "market_data_stale": False}
    out: list[Signal] = []
    for i, bar in enumerate(bars):
        if i < entries.ATR_N + 1 or i in m.reopen or not m.fillable(i):
            continue
        if sessions.guide_window(bar["time"])["kind"] != "lny_overlap":
            continue
        if sessions.guide_window(bars[i + 1]["time"])["kind"] != "lny_overlap":
            continue
        window = bars[max(0, i - SWEEP_LOOKBACK):i + 1]
        close = float(bar["close"])
        spread = float(bar.get("spread") or 0.0)
        # A symmetric quote makes the replay's middle-zone midpoint equal to
        # the closed-bar price, while retaining the bar's spread for scoring.
        quote = {"bid": close - spread / 2, "ask": close + spread / 2,
                 "point_size": 0.01}
        result = simple_guide.evaluate(window, fresh, quote=quote, now=bar["time"])
        trigger = result.get("trigger") or {}
        if trigger.get("status") not in {"BUY GUIDE", "SELL GUIDE"}:
            continue
        plan = result.get("plan")
        atr = entries._atr(window[-(entries.ATR_N + 1):])
        if not plan or atr is None:
            continue
        out.append(Signal(i, trigger["side"] == "buy", float(plan["stop"]),
                          float(plan["tp1"]), SWEEP_HOLD_BARS, float(atr)))
    return out


def asia(m: Market) -> list[Signal]:
    """First close outside the 00:00-07:00 UTC range, taken until 12:00."""
    days: dict = defaultdict(list)
    for i, b in enumerate(m.bars):
        days[b["time"].date()].append(i)
    out = []
    for ids in days.values():
        night = [m.bars[i] for i in ids if m.bars[i]["time"].hour < 7]
        if len(night) < 60:
            continue
        hi, lo = max(b["high"] for b in night), min(b["low"] for b in night)
        mid = (hi + lo) / 2
        for i in ids:
            t, close = m.bars[i]["time"], m.bars[i]["close"]
            if 7 <= t.hour < 12 and (close > hi or close < lo) and m.atr[i]:
                out.append(Signal(i, close > hi, mid, 2 * close - mid, 200,
                                  m.atr[i], lambda t: t.replace(hour=17, minute=0)))
                break
    return out


def h1break(m: Market) -> list[Signal]:
    """Hourly close beyond the previous 24 hours' range."""
    out = []
    for k in range(24, len(m.hours)):
        h = m.hours[k]
        i, a = h["last"], m.atr_h1[h["last"]]
        prior = m.hours[k - 24:k]
        up = h["close"] > max(p["high"] for p in prior)
        if a and (up or h["close"] < min(p["low"] for p in prior)):
            d = a if up else -a
            out.append(Signal(i, up, h["close"] - 1.5 * d, h["close"] + 3 * d, 576, a))
    return out


def stretch(m: Market) -> list[Signal]:
    """Fade a close more than 4 ATR from the day's VWAP."""
    out, day, value, volume = [], None, 0.0, 0.0
    for i, b in enumerate(m.bars):
        if b["time"].date() != day:
            day, value, volume = b["time"].date(), 0.0, 0.0
        value += (b["high"] + b["low"] + b["close"]) / 3 * b["volume"]
        volume += b["volume"]
        a = m.atr[i]
        if not a or not volume:
            continue
        gap = b["close"] - value / volume
        if abs(gap) > 4 * a:
            d = a if gap < 0 else -a       # trade back toward the VWAP
            out.append(Signal(i, gap < 0, b["close"] - 2 * d, b["close"] + 2 * d, 24, a))
    return out


def candle(m: Market) -> list[Signal]:
    """Follow a candle of 3 ATR or more that closes near its extreme."""
    out = []
    for i, b in enumerate(m.bars):
        a, size = m.atr[i - 1] if i else None, b["high"] - b["low"]
        if not a or size < 3 * a:
            continue
        pos = (b["close"] - b["low"]) / size
        if pos >= 0.8 or pos <= 0.2:
            mid = (b["high"] + b["low"]) / 2
            out.append(Signal(i, pos >= 0.8, mid, 2 * b["close"] - mid, 12, a))
    return out


def drift(m: Market) -> list[Signal]:
    """Buy at 00:00 UTC, sell at 07:00."""
    out = []
    for i, b in enumerate(m.bars[:-1]):
        nxt, a = m.bars[i + 1]["time"], m.atr_h1[i]
        if a and nxt.hour == 0 and nxt.minute == 0:
            out.append(Signal(i, True, b["close"] - 3 * a, math.inf, 84, a,
                              any_hour=True))
    return out


def peek(m: Market, accuracy: float = 0.55, every: int = 37) -> list[Signal]:
    """Positive control: knows the direction an hour ahead 55% of the time."""
    rng, out = random.Random(2), []
    for i in range(100, len(m.bars) - 12, every):
        a, close = m.atr[i], m.bars[i]["close"]
        if a:
            long = (m.bars[i + 12]["close"] > close) == (rng.random() < accuracy)
            d = a if long else -a
            out.append(Signal(i, long, close - d, close + d, 12, a))
    return out


RULES = {"vote": vote, "london": london, "london12": london12,
         "sweep": sweep, "asia": asia, "h1break": h1break,
         "stretch": stretch, "candle": candle, "drift": drift, "peek": peek}
HOURLY = {"h1break", "drift"}          # sized by the hourly ATR


# ------------------------------------------------------------------ report

def score(m: Market, trades, controls: list[float], split: datetime) -> dict:
    """Mean R, the control's mean, and how sure we are of the difference."""
    def part(rows):
        n = len(rows)
        if not n:
            return {"n": 0, "r": 0.0, "control": 0.0, "win": 0.0, "t": 0.0}
        mean = sum(r - c for _, r, c in rows) / n
        days: dict = defaultdict(float)
        for t, r, c in rows:
            days[t.date()] += r - c - mean
        se = math.sqrt(sum(v * v for v in days.values())) / n
        return {"n": n, "r": sum(r for _, r, _ in rows) / n,
                "control": sum(c for _, _, c in rows) / n,
                "win": 100 * sum(r > 0 for _, r, _ in rows) / n,
                "t": mean / se if se else 0.0}

    rows = [(m.bars[s.i]["time"], r, c) for (s, r), c in zip(trades, controls)]
    out = part(rows)
    out["halves"] = [part([x for x in rows if x[0] < split]),
                     part([x for x in rows if x[0] >= split])]
    out["passes"] = bool(out["r"] > 0 and out["t"] > PASS_T and all(
        h["r"] > 0 and h["r"] > h["control"] for h in out["halves"]))
    return out


def run(m: Market, name: str, *, split: datetime, since: datetime | None = None,
        workers: int = 2) -> dict:
    if name == "vote":
        start = next((i for i, b in enumerate(m.bars)
                      if since and b["time"] >= since), 0)
        signals = vote(m, start, workers)
    else:
        signals = RULES[name](m)
    if since:
        signals = [s for s in signals if m.bars[s.i]["time"] >= since]
    trades = m.take(signals)
    return score(m, trades, m.controls(trades, hourly=name in HOURLY), split)


def format_row(name: str, s: dict) -> str:
    halves = "  ".join(f"{h['r']:+.3f}/{h['control']:+.3f} ({h['n']})"
                       for h in s["halves"])
    if name == "peek":
        verdict = "seen" if s["t"] > PASS_T else "NOT SEEN: test is broken"
    else:
        verdict = "PASS" if s["passes"] else "fail"
    return (f"{name:8} {s['n']:6} trades  win {s['win']:4.1f}%  R {s['r']:+.3f}  "
            f"random {s['control']:+.3f}  t {s['t']:+5.1f}  halves {halves}  "
            f"{verdict}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--csv", required=True, help="M5 bid bars")
    ap.add_argument("--rules",
                    default="peek,london,london12,asia,h1break,stretch,candle,drift")
    ap.add_argument("--spread", type=float, help="dollars; default: the file's")
    ap.add_argument("--from", dest="since", help="first day to trade, YYYY-MM-DD")
    ap.add_argument("--split", help="start of the second half (default: middle)")
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args(argv)
    m = Market(engine.load_bars(args.csv), args.spread)
    since = datetime.fromisoformat(args.since) if args.since else None
    first = since or m.bars[0]["time"]
    split = (datetime.fromisoformat(args.split) if args.split
             else first + (m.bars[-1]["time"] - first) / 2)
    spreads = sorted(b["spread"] for b in m.bars)
    print(f"{len(m.bars)} bars {m.bars[0]['time']} to {m.bars[-1]['time']}; "
          f"median spread ${spreads[len(spreads) // 2]:.2f}; "
          f"halves split {split:%Y-%m-%d}")
    for name in args.rules.split(","):
        print(format_row(name, run(m, name, split=split, since=since,
                                   workers=args.workers)), flush=True)


if __name__ == "__main__":
    main()
