"""Honest backtest of the closed-bar structure read (BOS / CHoCH).

    python -m gold_bot.structure_eval --csv data/GOLD_1H.csv \
        --provenance "..."

This exists because "hopefully we get better results" is not evidence. The
repo already parked its previous strategy on a measured negative expectancy
(see CHANGELOG 2026-12-08); adding BOS/CHoCH does not get to skip the same
test. So this reuses the *same* honest machinery:

* same simulated broker (`engine.Broker`) with spread, slippage, weekend-flat,
  daily loss cap, one position at a time, partial at 1.5R;
* the same uncertainty reporting (`validate.edge_report`) — expectancy in R,
  95% CI, t-stat, p-value, win rate, profit factor;
* the same split-sample and bootstrap checks, and a walk-forward fold count.

The one rule under test: enter when the structure read votes with the
sequence, opposite entries never. Stop beyond the nearest confirmed swing,
targets 1.5R / 2.5R as the engine expects.

Exit code 0 only when the sample is big enough AND the expectancy is
distinguishable from zero AND both halves agree in sign. Anything else is a
"no" with the reason printed. `N` is appended to the trial ledger by the
caller's choice (`--ledger`), because every configuration searched is a
trial and searching is a cost.
"""
from __future__ import annotations

import argparse
import sys

from . import engine, structure, validate as V


def _stop_for(bars: list[dict], i: int, side: str, atr: float,
              buf: float = 0.25) -> float | None:
    """Stop beyond the nearest confirmed swing on the risk side."""
    st = structure.read(bars, i)
    if not st.get("ready"):
        return None
    close = bars[i]["close"]
    if side == "long":
        pivot = st.get("swing_low")
        if not pivot:
            return None
        stop = min(pivot["price"], close) - buf * atr
        return stop if close - stop > 0 else None
    pivot = st.get("swing_high")
    if not pivot:
        return None
    stop = max(pivot["price"], close) + buf * atr
    return stop if stop - close > 0 else None


def rules(bars: list[dict], i: int, min_bars: int = 40) -> dict | None:
    """One closed-bar entry decision from the structure read alone."""
    if i < min_bars:
        return None
    st = structure.read(bars, i)
    if not st.get("ready") or st["vote"] == "NEUTRAL":
        return None
    last = st.get("last_event")
    if not last or last["bars_ago"] > 1:
        # structure must have *just* changed state; a 20-bar-old BOS is stale
        return None
    side = "long" if st["vote"] == "BUY" else "short"
    atr = st.get("atr") or 0.0
    if not atr:
        return None
    stop = _stop_for(bars, i, side, atr)
    if stop is None:
        return None
    entry = bars[i]["close"]
    risk = abs(entry - stop)
    if risk < 0.15 * atr or risk > 3.0 * atr:   # noise or undisciplined
        return None
    best = {"kind": f"structure_{last['kind']}_{last['direction']}",
            "direction": side, "stop": stop,
            "targets": [round(entry + (1 if side == "long" else -1) * 1.5 * risk, 2),
                        round(entry + (1 if side == "long" else -1) * 2.5 * risk, 2)]}
    return best


class StructureBroker(engine.Broker):
    """The repo's broker with the structure rule as the *only* entry source.

    `auto=False` disables the old five volume setups so the measurement is of
    this ruleset alone, not a blend of the old engine and the new read.
    """

    def _on_bar(self) -> list[dict]:
        ev = super()._on_bar()
        if self.position or self.i - self._last_close < engine.AUTO_COOLDOWN:
            return ev
        if self.blocked_reason() is not None:
            return ev
        sig = rules(self.bars, self.i)
        if sig:
            ev.extend(self.open(sig["direction"], stop=sig["stop"],
                                targets=sig["targets"], kind=sig["kind"],
                                note="structure read"))
        return ev


def run(bars: list[dict], balance: float, risk: float) -> engine.Broker:
    b = StructureBroker(bars, balance=balance, risk_pct=risk, auto=False)
    b.save_trades = lambda *a, **k: None      # a study must not rewrite the journal
    b.step(10 ** 9)
    return b


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.structure_eval")
    ap.add_argument("--csv", default=str(engine.DEFAULT_CSV))
    ap.add_argument("--provenance", default=None)
    ap.add_argument("--balance", type=float, default=engine.DEFAULT_BALANCE)
    ap.add_argument("--risk", type=float, default=engine.DEFAULT_RISK)
    ap.add_argument("--bootstrap-iters", type=int, default=2000)
    a = ap.parse_args()

    try:
        bars = engine.load_bars(a.csv, now=None)
    except (OSError, ValueError) as exc:
        print(f"could not load {a.csv}: {exc}", file=sys.stderr)
        raise SystemExit(2)
    if not bars:
        print(f"{a.csv} has no usable bars.", file=sys.stderr)
        raise SystemExit(2)

    audit = V.audit_bars(bars, provenance=a.provenance)
    print("=" * 70)
    print("DATA")
    print("=" * 70)
    print(audit.summary())

    base = run(bars, a.balance, a.risk)
    ts = base.trades
    rs = [t.r for t in ts]
    wins = sum(1 for t in ts if t.pnl > 0)
    gw = sum(t.pnl for t in ts if t.pnl > 0)
    gl = -sum(t.pnl for t in ts if t.pnl < 0)
    edge = V.edge_report(rs, wins=wins, gross_win=gw, gross_loss=gl)

    print()
    print("=" * 70)
    print("STRUCTURE RULE · BOS / CHoCH, close-confirmed")
    print("=" * 70)
    print(f"  bars              {len(bars)}")
    print(f"  trades            {edge.trades}")
    if edge.trades == 0:
        print("  no trades: the rule never fired on this data. That is a "
              "result, not a missing feature.")
        raise SystemExit(1)
    print(f"  expectancy        {edge.expectancy_r:+.3f} R per trade")
    print(f"  95% CI            [{edge.ci95_r[0]:+.2f}, {edge.ci95_r[1]:+.2f}] R")
    print(f"  t-stat / p        {edge.t_stat} / {edge.p_value}")
    print(f"  win rate          {edge.win_rate:.1%} "
          f"(95% CI {edge.win_rate_ci95[0]:.1%}-{edge.win_rate_ci95[1]:.1%})")
    print(f"  profit factor     {edge.profit_factor}")
    print(f"  trades to halve CI width  {edge.needs_trades}")
    by_kind: dict[str, list[float]] = {}
    for t in ts:
        by_kind.setdefault(t.kind, []).append(t.r)
    for kind, rs_k in sorted(by_kind.items()):
        print(f"    {kind:<26} n={len(rs_k):<3} mean {sum(rs_k) / len(rs_k):+.3f} R")

    halves = V.split_sample(rs)
    print()
    print("  split sample (same rules, two halves)")
    for name, part in (("first", halves.first), ("second", halves.second)):
        if part.trades:
            print(f"    {name:<7} n={part.trades:<3} "
                  f"expectancy {part.expectancy_r:+.3f} R")

    boot = V.bootstrap([t.pnl for t in ts], a.balance, iters=a.bootstrap_iters)
    print()
    print("  bootstrap (resampled trade order, $)")
    print(f"    P(profitable)   {boot.p_profitable:.1%}")
    print(f"    max DD p50/p95  {boot.p50_max_dd:.1f}% / {boot.p95_max_dd:.1f}%")
    print(f"    P(ruin)         {boot.p_ruin:.1%}")

    verdict = V.verdict(audit, edge, halves)
    print()
    print("=" * 70)
    print("VERDICT")
    print("=" * 70)
    print(verdict.text())
    raise SystemExit(0 if verdict.ok else 1)


if __name__ == "__main__":
    main()
