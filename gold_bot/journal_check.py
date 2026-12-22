"""Did the recorded would-be calls beat random entries on the same prices?

    python3 -m gold_bot.journal_check

Run on the server: it reads `data/journal.jsonl` (the calls) and the MT5
capture in `data/research_capture/` (the real prices and spread). Each call is
scored the same way as its random entries: filled at the next bar's open, its
own stop and TP1, 12 bars at most, spread paid.
"""
from __future__ import annotations

import argparse
import math
import tempfile
from datetime import datetime
from pathlib import Path

from . import engine, research_capture, rule_eval
from .journal import JOURNAL_FILE, MAX_HOLD_BARS, Journal

EDGE = 0.2     # R per call: the smallest advantage worth knowing about
NAMES = {"ZONE_CALL": "zone BUY/SELL NOW", "CONSENSUS_READY": "4-of-7 vote",
         "ZONE_TRIGGER": "prior-day zone alert"}


def captured_bars(directory: Path) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "captured.csv"
        research_capture.export_canonical(directory / "bars.jsonl",
                                          directory / "quotes.jsonl", out)
        return engine.load_bars(out, now=None)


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
        lines.append("Enough calls to judge: they do not beat random.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--journal", default=str(JOURNAL_FILE))
    ap.add_argument("--capture", default=str(research_capture.DEFAULT_DIR))
    ap.add_argument("--csv", help="M5 bid bars with spread, instead of --capture")
    args = ap.parse_args(argv)
    calls = Journal(enabled=False, send_telegram=False,
                    path=Path(args.journal)).opened
    bars = (engine.load_bars(args.csv, now=None) if args.csv
            else captured_bars(Path(args.capture)))
    if not bars:
        print(f"No captured prices yet ({len(calls)} recorded calls).")
        return
    print(describe(check(calls, bars)))


if __name__ == "__main__":
    main()
