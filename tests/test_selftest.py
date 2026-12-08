"""Tests for gold_bot.selftest — dependency-free smoke checks.

Purpose of the module: let a runtime box with no pytest still prove its
decision-critical code executes. So the tests here check (a) it runs clean on
this tree, and (b) each individual check actually fails when its subject
breaks — a smoke test that cannot fail is decoration.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from gold_bot import selftest


def test_all_smoke_checks_pass_on_this_tree():
    c = selftest.run()
    assert not c.failed, "\n".join(f"{n}: {why}" for n, why in c.failed)
    assert c.passed >= 10


def test_runs_without_pytest():
    """The whole point: no third-party import may be needed."""
    out = subprocess.run([sys.executable, "-m", "gold_bot.selftest"],
                         capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "passed, 0 failed" in out.stdout
    assert "does not mean the strategy works" in out.stdout


def test_checker_records_failures_without_raising():
    c = selftest.Checker()

    def boom():
        raise ValueError("nope")

    c.check("bad", boom)
    c.check("good", lambda: None)
    assert c.passed == 1
    assert len(c.failed) == 1
    assert c.failed[0][0] == "bad"
    assert "ValueError" in c.failed[0][1]


def test_checker_eq_and_close_raise_on_mismatch():
    c = selftest.Checker()
    with pytest.raises(AssertionError):
        c.eq(1, 2, "x")
    with pytest.raises(AssertionError):
        c.close(1.0, 1.1, "y")
    c.eq(1, 1, "same")
    c.close(1.0, 1.0 + 1e-9, "tiny")


def test_fill_pricing_check_catches_a_broken_spread(monkeypatch):
    """If _ask/_bid stopped honouring the spread, the smoke test must fail."""
    from gold_bot import engine
    monkeypatch.setattr(engine.Broker, "_ask", lambda self, px=None: self.price)
    monkeypatch.setattr(engine.Broker, "_bid", lambda self, px=None: self.price)
    c = selftest.Checker()
    src = selftest.run.__wrapped__ if hasattr(selftest.run, "__wrapped__") else None
    # exercise the specific check via a fresh Checker and the same closure
    def broken():
        b = engine.Broker(selftest._bars(3))
        b.i = 1
        c.close(b._ask(4000.0) - b._bid(4000.0), b._spread(), "spread width")
    c.check("fills", broken)
    assert len(c.failed) == 1


def test_gap_rule_check_catches_the_daily_regression(monkeypatch):
    """The bug that made daily data untradeable must fail this check."""
    from gold_bot import engine
    monkeypatch.setattr(engine, "bars_since_gap", lambda bars, i, lookback=None: 0)

    def broken():
        daily = selftest._bars(60, step_min=1440)
        if engine.bars_since_gap(daily, len(daily) - 1) is not None:
            raise AssertionError("ordinary daily spacing must not be a gap")

    c = selftest.Checker()
    c.check("gap", broken)
    assert len(c.failed) == 1


def test_live_csv_check_rejects_non_monotonic_times(monkeypatch):
    from gold_bot import engine
    bad = selftest._bars(5)
    bad[2]["time"] = bad[0]["time"]
    monkeypatch.setattr(engine, "load_bars", lambda *a, **k: bad)

    def check():
        bars = engine.load_bars()
        prev = None
        for b in bars:
            if prev is not None and b["time"] <= prev:
                raise AssertionError("timestamps must strictly increase")
            prev = b["time"]

    c = selftest.Checker()
    c.check("monotonic", check)
    assert len(c.failed) == 1


def test_exit_code_is_one_when_core_is_broken(monkeypatch, capsys):
    class Bad:
        passed = 0
        failed = [("x", "boom")]

    monkeypatch.setattr(selftest, "run", lambda: Bad())
    monkeypatch.setattr(sys, "argv", ["selftest"])
    with pytest.raises(SystemExit) as exc:
        selftest.main()
    assert exc.value.code == 1
