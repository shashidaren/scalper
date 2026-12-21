"""Built-in smoke tests that need nothing but the standard library.

    python3 -m gold_bot.selftest

`tests/` is the real suite (235 tests) and needs pytest. This is the part you
can run on a bare runtime box, inside `selfcheck`, with no dependencies at
all — because "you never installed pytest" is not a reason to ship code no one
has executed.

It is deliberately small and fast. It is a smoke alarm, not a fire
investigation: it proves the decision-critical paths import, parse data, price
fills, size positions, roll the trading day and validate against the
reference. Anything subtler belongs in `tests/`.
"""

from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime, timedelta


class Checker:
    def __init__(self):
        self.passed = 0
        self.failed: list[tuple[str, str]] = []

    def check(self, name: str, fn) -> None:
        try:
            fn()
        except Exception as exc:                       # noqa: BLE001
            self.failed.append((name, f"{type(exc).__name__}: {exc}"))
        else:
            self.passed += 1

    def eq(self, got, want, what: str) -> None:
        if got != want:
            raise AssertionError(f"{what}: got {got!r}, want {want!r}")

    def close(self, got, want, what: str, tol: float = 1e-6) -> None:
        if not (abs(got - want) <= tol):
            raise AssertionError(f"{what}: got {got!r}, want {want!r}+-{tol}")


def _bars(n=400, step_min=5, start="2026-01-05 00:00", price=100.0):
    t0 = datetime.fromisoformat(start)
    out = []
    for i in range(n):
        t = t0 + timedelta(minutes=step_min * i)
        out.append({"time": t, "open": price, "high": price + 1,
                    "low": price - 1, "close": price,
                    "volume": 100.0, "spread": 0.3})
    return out


def run() -> Checker:
    c = Checker()

    # ---------------------------------------------------------- imports
    def imports():
        from gold_bot import (alerts, engine, entries, guide, levels,  # noqa: F401
                              notify, server, sources, validate)
    c.check("every module imports", imports)

    # ------------------------------------------------------- data layer
    def parses_stooq():
        from gold_bot import sources
        text = ("Date,Time,Open,High,Low,Close,Volume\n"
                "2026-12-08,050000,1.0,2.0,0.5,1.5,10\n")
        bars = sources.parse_stooq(text)
        c.eq(len(bars), 1, "bar count")
        c.eq(bars[0]["time"].tzinfo, None, "bars must be naive UTC")
    c.check("stooq parser", parses_stooq)

    def timezone_hygiene():
        from gold_bot import sources
        from datetime import timezone
        aware = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        c.eq(sources.to_naive_utc(aware),
             datetime(2026, 1, 1, 12, 0), "to_naive_utc")
    c.check("timezone convention", timezone_hygiene)

    def london_zone_dst():
        from gold_bot import london_zone
        # 2026-03-29: BST starts — the 08:00 London open is 07:00 UTC.
        s = london_zone.session_summary(datetime(2026, 3, 29, 12, 0))
        c.eq(s["start_utc"], "2026-03-29T07:00:00", "DST open in UTC")
        # The research block must never present a plan from a stale feed.
        out = london_zone.evaluate(_bars(5), 4, feed_fresh=False)
        c.eq(out["state"], "STALE", "stale feed withholds the block")
        c.eq(out["candidate"], None, "no candidate from stale bars")
    c.check("london zone DST + stale fail-closed", london_zone_dst)

    # ----------------------------------------------------- fill pricing
    def fills_pay_the_spread():
        from gold_bot import engine
        b = engine.Broker(_bars(3))
        b.i = 1
        ask, bid = b._ask(4000.0), b._bid(4000.0)
        if not (ask > 4000.0 > bid):
            raise AssertionError(f"ask {ask} must exceed bid {bid}")
        c.close(ask - bid, b._spread(), "spread width", tol=1e-9)
    c.check("buys hit the ask, sells the bid", fills_pay_the_spread)

    def exit_fill_applies_slippage():
        from gold_bot import engine
        b = engine.Broker(_bars(3))
        b.i = 1
        long_exit = b._exit_fill(4000.0, True, engine.MKT_SLIP)
        if not long_exit < 4000.0:
            raise AssertionError("a long exit must fill below the raw price")
    c.check("exits pay slippage", exit_fill_applies_slippage)

    # ---------------------------------------------------------- sizing
    def sizing_respects_the_cap():
        from gold_bot import engine
        qty = engine.size_ounces(200.0, 1.0, 5.0)
        if qty <= 0:
            raise AssertionError(f"size must be positive, got {qty}")
        if qty > engine.MAX_QTY:
            raise AssertionError(f"size {qty} exceeds MAX_QTY {engine.MAX_QTY}")
    c.check("position sizing", sizing_respects_the_cap)

    # ----------------------------------------------------- trading day
    def trading_day_rolls_at_22():
        from gold_bot import engine
        c.eq(engine.trading_day(datetime(2026, 12, 8, 21, 59)),
             "2026-12-08", "before the roll")
        c.eq(engine.trading_day(datetime(2026, 12, 8, 22, 0)),
             "2026-12-09", "at the roll")
    c.check("trading day rolls at 22:00 UTC", trading_day_rolls_at_22)

    # --------------------------------------------------------- gap rule
    def gap_rule_scales_with_timeframe():
        from gold_bot import engine
        m5 = _bars(60, step_min=5)
        c.eq(engine.dominant_interval(m5), 300.0, "M5 interval (seconds)")
        if engine.bars_since_gap(m5, len(m5) - 1) is not None:
            raise AssertionError("ordinary M5 spacing must not be a gap")
        daily = _bars(60, step_min=1440)
        if engine.bars_since_gap(daily, len(daily) - 1) is not None:
            raise AssertionError(
                "ordinary daily spacing must not be a gap (this bug blocked "
                "every daily trade)")
    c.check("gap rule understands the timeframe", gap_rule_scales_with_timeframe)

    # -------------------------------------------------------- statistics
    def statistics_are_correct():
        from gold_bot import validate
        c.close(validate._norm_cdf(0.0), 0.5, "Phi(0)")
        c.close(validate._norm_inv(0.975), 1.959963985, "Phi^-1(0.975)", tol=1e-6)
        rs = [1.0, -1.0, 2.0, -1.0, 2.0]
        e = validate.edge_report(rs)
        c.eq(e.trades, 5, "trade count")
        c.close(e.expectancy_r, 0.6, "expectancy", tol=1e-6)
    c.check("statistics helpers", statistics_are_correct)

    def deflated_sharpe_is_honest():
        from gold_bot import validate
        # a genuine strong edge must PASS...
        strong = validate.deflated_sharpe(0.30 / 1.2, n_trials=20, n_obs=300)
        if strong.psi <= 0.95:
            raise AssertionError(
                f"a real 0.30R edge over 300 trades must pass, got {strong.psi:.3f}")
        # ...and a zero edge must not
        flat = validate.deflated_sharpe(0.0, n_trials=20, n_obs=300)
        if flat.psi > 0.5:
            raise AssertionError(
                f"a zero edge must not pass, got {flat.psi:.3f}")
    c.check("deflated Sharpe rejects and accepts correctly",
            deflated_sharpe_is_honest)

    # -------------------------------------------------------- reference
    def reference_check_works():
        from gold_bot import validate
        ref = {"2025": (2600.0, 2700.0)}
        good = [{"time": datetime(2025, 6, 2, 10), "open": 2650.0,
                 "high": 2660.0, "low": 2640.0, "close": 2650.0}]
        if not validate.check_against_reference(good, ref).ok:
            raise AssertionError("a valid bar was rejected")
        bad = [{"time": datetime(2025, 6, 2, 10), "open": 2650.0,
                "high": 2660.0, "low": 1900.0, "close": 2650.0}]
        if validate.check_against_reference(bad, ref).ok:
            raise AssertionError("an impossible price was accepted")
    c.check("price reference rejects impossible bars", reference_check_works)

    # ------------------------------------------------------- live data
    def live_data_is_wellformed():
        from gold_bot import engine
        bars = engine.load_bars()
        if len(bars) < 10:
            raise AssertionError(f"only {len(bars)} bars")
        prev = None
        for b in bars:
            if prev is not None and b["time"] <= prev:
                raise AssertionError("timestamps must strictly increase")
            if not (b["low"] <= b["open"] <= b["high"]
                    and b["low"] <= b["close"] <= b["high"]):
                raise AssertionError(f"bad OHLC at {b['time']}")
            if not all(math.isfinite(b[k]) for k in ("open", "high", "low", "close")):
                raise AssertionError(f"non-finite price at {b['time']}")
            prev = b["time"]
    c.check("live CSV is well-formed", live_data_is_wellformed)

    def backtest_runs():
        from gold_bot import engine
        b = engine.Broker(engine.load_bars(), trades_path=None)
        b.step(10 ** 9)
        if b.stats()["total_pnl"] != b.stats()["total_pnl"]:   # NaN check
            raise AssertionError("backtest produced NaN")
    c.check("a full backtest completes", backtest_runs)

    return c


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.selftest")
    ap.parse_args()
    c = run()
    for name, why in c.failed:
        print(f"[FAIL] {name}\n       {why}")
    print(f"\n{c.passed} passed, {len(c.failed)} failed")
    if c.failed:
        print("Core behaviour is broken — do not trust results from this box.")
        raise SystemExit(1)
    print("Core behaviour is intact. (This does not mean the strategy works.)")


if __name__ == "__main__":
    main()
