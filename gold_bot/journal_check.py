"""Did the recorded would-be calls beat random entries on the same prices?

    python3 -m gold_bot.journal_check                          (on the server)
    python3 -m gold_bot.journal_check --csv m5.csv --replay    (a price history)

The first reads `data/journal.jsonl` (the calls) and the MT5 capture in
`data/research_capture/` (the real prices and spread). The second works out the
zone BUY/SELL NOW calls the live code would have recorded on `m5.csv` (slow: a
year takes about ten minutes). Each call is scored the same way as its random
entries: filled at the next bar's open, its own stop and TP1, 12 bars at most,
spread paid.
"""
from __future__ import annotations

import argparse
import math
import tempfile
from datetime import datetime, timedelta
from multiprocessing import Pool
from pathlib import Path
from types import SimpleNamespace

from . import engine, live_guide, research_capture, rule_eval, zone_calls
from .journal import JOURNAL_FILE, MAX_HOLD_BARS, Journal
from .live_alerts import LiveAlerts

EDGE = 0.2     # R per call: the smallest advantage worth knowing about
WARMUP = 600   # bars replayed before each month so the call memory is filled
NAMES = {"ZONE_CALL": "zone BUY/SELL NOW", "CONSENSUS_READY": "4-of-7 vote",
         "ZONE_TRIGGER": "prior-day zone alert",
         "NEW_HIGH": "new five-day high"}


def captured_bars(directory: Path) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "captured.csv"
        research_capture.export_canonical(directory / "bars.jsonl",
                                          directory / "quotes.jsonl", out)
        return engine.load_bars(out, now=None)


_BARS: list[dict] = []


def _share(bars: list[dict]) -> None:
    global _BARS
    _BARS = bars


def _replay_span(span: tuple[int, int]) -> list[dict]:
    """One stretch of history through the live journalling code, bar by bar."""
    lo, hi = span
    calls: list[dict] = []
    server = SimpleNamespace(
        journal=SimpleNamespace(enabled=True, open_from_record=lambda rec, source, _:
                                calls.append({**rec, "tp1": rec["t1"], "source": source})),
        zone_call_config=zone_calls.config_from_env(),
        zone_call_memory=zone_calls.CallMemory(),
        _zone_journal_seen=set(), _signal_context=lambda guide, status: None)
    for i in range(max(1, lo - WARMUP), hi):
        bar, end = _BARS[i], _BARS[i]["time"] + timedelta(minutes=5)
        if bar["time"] - _BARS[i - 1]["time"] != timedelta(minutes=5):
            continue          # the live worker resets on a gap and skips this bar
        window = _BARS[max(0, i - 1199):i + 1]          # what the EA sends
        status = {"active": True, "connected": True, "quote_fresh": True,
                  "market_data_stale": False, "point_size": 0.01,
                  "bid": bar["close"], "ask": round(bar["close"] + bar["spread"], 2),
                  "spread": bar["spread"], "quote_time_utc": end.isoformat()}
        guide = live_guide.compute(window, status, 1000, 0.5)
        LiveAlerts._journal_zone_call(server, window, status, guide)
    start = _BARS[lo]["time"].isoformat()
    return [c for c in calls if c["time"] >= start]


def replay(bars: list[dict], since: datetime | None = None,
           workers: int = 2) -> list[dict]:
    """The zone BUY/SELL NOW calls the server would have recorded on `bars`."""
    first = next((i for i, b in enumerate(bars) if not since or b["time"] >= since),
                 len(bars))
    if first == len(bars):
        return []
    edges = [first] + [i for i in range(first + 1, len(bars))
                       if bars[i]["time"].month != bars[i - 1]["time"].month]
    spans = list(zip(edges, edges[1:] + [len(bars)]))
    with Pool(workers, initializer=_share, initargs=(bars,)) as pool:
        return [c for calls in pool.map(_replay_span, spans, chunksize=1) for c in calls]


def check(calls: list[dict], bars: list[dict]) -> dict:
    """Score journal `open` records against random entries."""
    m = rule_eval.Market(bars)
    at = {b["time"]: i for i, b in enumerate(bars)}
    trades, sources, skipped = [], [], 0
    for call in calls:
        try:
            i = at[datetime.fromisoformat(call["time"]).replace(tzinfo=None)]
            signal = rule_eval.Signal(
                i, call["side"] == "long", float(call["stop"]),
                float(call["tp1"]), MAX_HOLD_BARS, m.atr[i])
            done = m.resolve(signal) if signal.atr else None
        except (KeyError, TypeError, ValueError):
            done = None
        if done:
            trades.append((signal, done[0]))
            sources.append(call.get("source"))
        else:          # no captured bar, or the market was about to close
            skipped += 1
    out = {"calls": len(trades), "skipped": skipped}
    if len(trades) < 2:
        return out
    first, last = min(s.i for s, _ in trades), max(s.i for s, _ in trades)
    # weekdays only: the Sunday-evening open is not a trading day of its own
    out["days"] = len({b["time"].date() for b in bars[first:last + 1]
                       if b["time"].weekday() < 5}) or 1
    controls = m.controls(trades, per_trade=200)    # calls are few: cheap
    out["by_source"] = {}
    for name in sorted(set(sources), key=str):
        pairs = [(r, c) for (_, r), c, s in zip(trades, controls, sources) if s == name]
        out["by_source"][name] = (len(pairs), sum(r for r, _ in pairs) / len(pairs),
                                  sum(c for _, c in pairs) / len(pairs))
    split = bars[trades[len(trades) // 2][0].i]["time"]
    out.update(rule_eval.score(m, trades, controls, split))
    gaps = [r - c for (_, r), c in zip(trades, controls)]
    mean = sum(gaps) / len(gaps)
    # Under 30 calls the measured scatter is unreliable: assume 1 R, typical of a
    # trade that risks about what it aims to make.
    spread = (math.sqrt(sum((g - mean) ** 2 for g in gaps) / (len(gaps) - 1))
              if len(gaps) >= 30 else 1.0)
    out["needed"] = math.ceil((rule_eval.PASS_T * spread / EDGE) ** 2)
    return out


def describe(out: dict) -> str:
    if out["calls"] < 2:
        return (f"{out['calls']} recorded call(s) that can be scored "
                f"({out['skipped']} cannot). Nothing to compare yet.")
    per_day = out["calls"] / out["days"]
    left = out["needed"] - out["calls"]
    lines = [
        f"{out['calls']} recorded would-be calls over {out['days']} day(s)"
        + (f" ({out['skipped']} more could not be scored)"
           if out["skipped"] else ""),
        f"  reached profit      {out['win']:.0f}%",
        f"  average per call    {out['r']:+.2f} R after spread",
        f"  random entries      {out['control']:+.2f} R",
        f"  gap to random       t = {out['t']:+.1f}  (more than "
        f"{rule_eval.PASS_T:.0f} is needed)",
    ]
    lines += [f"    {NAMES.get(name, name)}: {n} call(s), {r:+.2f} R (random {c:+.2f} R)"
              for name, (n, r, c) in out["by_source"].items()]
    if left > 0:
        lines.append(
            f"Too early to tell. Spotting a {EDGE} R advantage takes about "
            f"{out['needed']} calls; at {per_day:.1f} a day that is "
            f"{math.ceil(left / per_day)} more trading days.")
    elif out["passes"]:
        lines.append("Beats random so far, after spread, in both halves. Worth "
                     "a proper look before trusting it.")
    else:
        lines.append("Enough calls to judge, and they do not pass"
                     + (": they lose money after spread." if out["r"] <= 0 else
                        ": the gap to random could be luck."))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--journal", default=str(JOURNAL_FILE))
    ap.add_argument("--capture", default=str(research_capture.DEFAULT_DIR))
    ap.add_argument("--csv", help="M5 bid bars with spread, instead of --capture")
    ap.add_argument("--replay", action="store_true",
                    help="work the zone calls out from the bars, not the journal")
    ap.add_argument("--from", dest="since", help="replay from this date (YYYY-MM-DD)")
    args = ap.parse_args(argv)
    bars = (engine.load_bars(args.csv, now=None) if args.csv
            else captured_bars(Path(args.capture)))
    if args.replay:
        since = datetime.fromisoformat(args.since) if args.since else None
        calls = replay(bars, since)
    else:
        calls = Journal(enabled=False, send_telegram=False,
                        path=Path(args.journal)).opened
    if not bars:
        print(f"No captured prices yet ({len(calls)} recorded calls).")
        return
    print(describe(check(calls, bars)))


if __name__ == "__main__":
    main()
