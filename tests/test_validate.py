"""Tests for gold_bot.validate — the statistics that decide whether to trade.

The bar for this module is higher than for the rest of the codebase: a silent
error here does not produce a wrong number, it produces a green light. Every
test below therefore either pins a value against an independent calculation or
asserts a property that must hold for any correct implementation.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timedelta

import pytest

from gold_bot import validate as V


# ----------------------------------------------------------------- helpers

def _bars(n: int, start="2026-01-05 00:00", step_min=5, price=100.0,
          volume=10.0, weekend=False):
    t0 = datetime.fromisoformat(start)
    out = []
    for i in range(n):
        t = t0 + timedelta(minutes=step_min * i)
        if not weekend and t.weekday() >= 5:
            continue
        out.append({"time": t, "open": price, "high": price + 1,
                    "low": price - 1, "close": price,
                    "volume": volume, "spread": 0.3})
    return out


# ----------------------------------------------------- normal distribution

def test_norm_cdf_matches_known_anchors():
    assert V._norm_cdf(0.0) == pytest.approx(0.5)
    assert V._norm_cdf(1.959963985) == pytest.approx(0.975, abs=1e-9)
    assert V._norm_cdf(-1.959963985) == pytest.approx(0.025, abs=1e-9)


def test_norm_inv_inverts_norm_cdf():
    # Round-trip is the property that matters; it catches sign and tail bugs.
    for p in (0.001, 0.025, 0.3, 0.5, 0.7, 0.975, 0.999):
        assert V._norm_cdf(V._norm_inv(p)) == pytest.approx(p, abs=1e-6)


def test_norm_inv_known_quantiles():
    assert V._norm_inv(0.975) == pytest.approx(1.959963985, abs=1e-6)
    assert V._norm_inv(0.5) == pytest.approx(0.0, abs=1e-9)
    assert V._norm_inv(0.025) == pytest.approx(-1.959963985, abs=1e-6)


def test_t_crit95_approaches_normal_for_large_df():
    assert V._t_crit95(10 ** 6) == pytest.approx(1.95996, abs=1e-4)
    # and is wider for small samples, which is the whole point
    assert V._t_crit95(5) > V._t_crit95(30) > V._t_crit95(10 ** 6)


def test_t_crit95_matches_tables():
    # Two-sided 95% values from a standard t table.
    assert V._t_crit95(18) == pytest.approx(2.101, abs=0.01)
    assert V._t_crit95(30) == pytest.approx(2.042, abs=0.01)


# ------------------------------------------------------------- data audit

def test_audit_flags_missing_provenance():
    a = V.audit_bars(_bars(100), provenance=None)
    assert not a.trustworthy
    assert any("FATAL" in w and "provenance" in w for w in a.warnings)


def test_audit_flags_short_sample():
    a = V.audit_bars(_bars(300), provenance="unit test")
    assert a.days < 60
    assert any("spans" in w for w in a.warnings)


def test_audit_flags_weekend_bars():
    # Start on a Saturday so the sample actually contains weekend bars.
    a = V.audit_bars(_bars(400, start="2026-01-10 00:00", weekend=True),
                     provenance="unit test")
    assert a.weekend_bars > 0
    assert any("weekend" in w for w in a.warnings)


def test_audit_flags_zero_volume():
    a = V.audit_bars(_bars(100, volume=0.0), provenance="unit test")
    assert a.zero_volume_bars == 100
    assert any("no volume" in w for w in a.warnings)


def test_audit_counts_interval_from_the_data():
    a = V.audit_bars(_bars(200), provenance="unit test")
    assert a.interval_min == pytest.approx(5.0)


def test_audit_survives_a_clean_sample():
    """A long, weekday-only, volumed sample with provenance is trustworthy."""
    a = V.audit_bars(_bars(20_000, start="2025-01-06 00:00"),
                     provenance="unit test export")
    assert a.duplicate_timestamps == 0
    assert a.zero_volume_bars == 0
    assert a.weekend_bars == 0
    assert a.days >= 60
    assert a.trustworthy, a.warnings


def test_audit_handles_empty_input():
    a = V.audit_bars([])
    assert a.n_bars == 0
    assert any("FATAL" in w for w in a.warnings)


def test_audit_accepts_string_timestamps():
    """Feeds and CSVs may hand us strings; engine.load_bars gives datetimes."""
    bars = [{"time": "2026-01-05 00:00:00", "open": 1.0, "high": 1.1,
             "low": 0.9, "close": 1.0, "volume": 5.0}]
    a = V.audit_bars(bars, provenance="unit test")
    assert a.n_bars == 1


# ---------------------------------------------------------------- the edge

def test_edge_report_on_a_known_series():
    rs = [1.0, -1.0, 2.0, -1.0, 2.0]      # mean 0.6, sd 1.5166
    e = V.edge_report(rs)
    assert e.trades == 5
    assert e.expectancy_r == pytest.approx(0.6, abs=1e-6)
    assert e.sd_r == pytest.approx(statistics.stdev(rs), abs=1e-3)
    se = statistics.stdev(rs) / math.sqrt(5)
    tc = V._t_crit95(4)
    assert e.ci95_r[0] == pytest.approx(0.6 - tc * se, abs=1e-2)
    assert e.ci95_r[1] == pytest.approx(0.6 + tc * se, abs=1e-2)


def test_edge_report_t_stat_is_mean_over_se():
    rs = [1.0, -1.0, 2.0, -1.0, 2.0]
    e = V.edge_report(rs)
    se = statistics.stdev(rs) / math.sqrt(5)
    assert e.t_stat == pytest.approx(0.6 / se, abs=1e-2)


def test_edge_report_wilson_interval_brackets_the_raw_rate():
    e = V.edge_report([1.0] * 9 + [-1.0] * 10)
    lo, hi = e.win_rate_ci95
    assert lo < e.win_rate < hi
    assert 0.0 <= lo and hi <= 1.0


def test_wilson_interval_at_extremes_stays_in_bounds():
    lo, hi = V._wilson(0, 10)
    assert lo == 0.0 and 0.0 < hi < 1.0
    lo, hi = V._wilson(10, 10)
    assert 0.0 < lo < 1.0 and hi == 1.0


def test_wide_ci_is_not_called_significant():
    """19 trades from the real sample: p=0.97, must not be significant."""
    rs = [1.42, 0.43, 0.42, 1.92, -1.02, -1.01, 0.68, 1.90, -1.03, -1.03,
          0.70, -1.02, -1.04, 0.70, -1.04, 1.90, -1.03, -1.02, -1.02]
    e = V.edge_report(rs)
    assert e.p_value > 0.9
    assert not e.distinguishable_from_zero
    assert e.ci95_r[0] < 0 < e.ci95_r[1]


def test_small_sample_can_never_be_significant():
    """Even a perfect run of 5 is below MIN_TRADES_FOR_VERDICT."""
    e = V.edge_report([1.0, 1.0, 1.0, 1.0, 1.0])
    assert e.trades < V.MIN_TRADES_FOR_VERDICT
    assert not e.distinguishable_from_zero


def test_needs_trades_grows_as_the_interval_must_shrink():
    """To halve a CI you need ~4x the sample (SE ~ 1/sqrt(n))."""
    rs = [(-1) ** i * (1.0 + 0.1 * i) for i in range(100)]
    e = V.edge_report(rs)
    assert e.needs_trades > e.trades      # never claims we have enough


def test_edge_report_on_empty_input_is_safe():
    e = V.edge_report([])
    assert e.trades == 0
    assert e.expectancy_r is None
    assert not e.distinguishable_from_zero


# -------------------------------------------------------------- split test

def test_split_sample_detects_a_sign_flip():
    rs = [1.0] * 10 + [-1.0] * 10
    s = V.split_sample(rs)
    assert "CONTRADICTION" in s.verdict
    assert s.first.expectancy_r > 0 > s.second.expectancy_r


def test_split_sample_reports_consistency_when_both_halves_agree():
    rs = [1.0, 0.5, 1.5, 0.8] * 5
    s = V.split_sample(rs)
    assert s.first.expectancy_r > 0 and s.second.expectancy_r > 0
    assert "same sign" in s.verdict


def test_split_sample_flags_consistent_losses():
    rs = [-1.0, -0.5, -1.5, -0.8] * 5
    s = V.split_sample(rs)
    assert "consistently unprofitable" in s.verdict


def test_split_sample_handles_tiny_input():
    s = V.split_sample([1.0])
    assert "too few" in s.verdict


# ------------------------------------------------------- parameter surface

def test_plateau_is_recognised():
    cells = {(f, t): 5.0 for f in (8, 10, 12) for t in (65, 70, 75)}
    s = V.parameter_surface(cells, chosen=(12, 70))
    assert "no plateau" not in s.summary()
    assert s.chosen_value == 5.0


def test_all_negative_grid_is_called_out():
    """The real 15-cell grid: every cell negative."""
    vals = [-0.79, -0.79, -2.73, -2.73, -3.51, -4.90, -4.90, -4.90,
            -4.90, -4.90, -12.50, -12.50, -14.40, -14.40, -15.20]
    cells = {(i, 0): v for i, v in enumerate(vals)}
    s = V.parameter_surface(cells, chosen=(0, 0))
    assert "no plateau" in s.summary()
    assert "positive cells   0/15" in s.summary()


def test_chosen_rank_is_reported():
    cells = {(0, 0): 1.0, (1, 0): 5.0, (2, 0): 3.0}
    s = V.parameter_surface(cells, chosen=(1, 0))
    assert "rank 1 of 3" in s.summary()


# ------------------------------------------------------------ deflated SR

def test_expected_max_sharpe_is_zero_for_one_trial():
    """With no selection there is no selection bias to correct."""
    assert V.expected_max_sharpe(1) == 0.0


def test_expected_max_sharpe_increases_with_trials():
    prev = 0.0
    for n in (2, 5, 20, 100, 1000):
        cur = V.expected_max_sharpe(n)
        assert cur > prev
        prev = cur


def test_expected_max_sharpe_matches_the_published_approximation():
    """Bailey et al. eq. (3.1) with sd=1: E[max] = (1-g)*Z^-1(1-1/N)
    + g*Z^-1(1-1/(N*e))."""
    def phi_inv(p):
        return V._norm_inv(p)
    g = V.EULER_GAMMA
    for n in (2, 10, 100):
        want = ((1 - g) * phi_inv(1 - 1 / n)
                + g * phi_inv(1 - 1 / (n * math.e)))
        assert V.expected_max_sharpe(n, sd_sharpe=1.0) == pytest.approx(want)


def test_deflated_sharpe_passes_a_genuine_strong_edge():
    """Guard against the bug this test was written to catch: a real 0.30R
    edge over 300 trades must not be rejected."""
    dsr = V.deflated_sharpe(0.30 / 1.2, n_trials=20, n_obs=300)
    assert dsr.psi > 0.95
    assert "PASS" in dsr.verdict


def test_deflated_sharpe_rejects_an_illusory_edge():
    """A high Sharpe from a short sample that many trials were searched for."""
    dsr = V.deflated_sharpe(0.25, n_trials=200, n_obs=40)
    assert dsr.psi < 0.95
    assert "PASS" not in dsr.verdict


def test_deflated_sharpe_is_harder_to_pass_with_more_trials():
    a = V.deflated_sharpe(0.10, n_trials=1, n_obs=500).psi
    b = V.deflated_sharpe(0.10, n_trials=100, n_obs=500).psi
    assert a > b


def test_deflated_sharpe_zero_edge_over_many_trials_fails():
    dsr = V.deflated_sharpe(0.0, n_trials=50, n_obs=300)
    assert dsr.psi < 0.5


def test_deflated_sharpe_matches_the_hand_computation():
    """Psi = Phi((SR - SR0)/SE) with SE = 1/sqrt(T). Verified numerically."""
    T, N, sr = 300, 20, 0.25
    se = 1 / math.sqrt(T)
    sr0 = V.expected_max_sharpe(N, sd_sharpe=se)
    z = (sr - sr0) / se
    want = 0.5 * (1 + math.erf(z / math.sqrt(2)))
    assert V.deflated_sharpe(sr, N, T).psi == pytest.approx(want, abs=1e-3)


def test_deflated_sharpe_handles_zero_observations():
    d = V.deflated_sharpe(0.1, 10, 0)
    assert d.psi == 0.0
    assert "no observations" in d.verdict


# -------------------------------------------------------------- bootstrap

def test_bootstrap_on_all_winners_is_always_profitable():
    r = V.bootstrap([5.0] * 10, balance0=200.0, iters=200, seed=1)
    assert r.p_profitable == 1.0
    assert r.p_ruin == 0.0


def test_bootstrap_on_all_losers_is_never_profitable():
    r = V.bootstrap([-5.0] * 10, balance0=200.0, iters=200, seed=1)
    assert r.p_profitable == 0.0


def test_bootstrap_is_deterministic_for_a_fixed_seed():
    a = V.bootstrap([1.0, -1.0, 2.0, -2.0], 200.0, iters=300, seed=42)
    b = V.bootstrap([1.0, -1.0, 2.0, -2.0], 200.0, iters=300, seed=42)
    assert a.p_profitable == b.p_profitable
    assert a.median_pnl == b.median_pnl


def test_bootstrap_detects_ruin():
    """Losing 50% per trade wipes the account within a few trades."""
    r = V.bootstrap([-100.0] * 10, balance0=200.0, iters=50, seed=1)
    assert r.p_ruin == 1.0


def test_bootstrap_handles_no_trades():
    r = V.bootstrap([], 200.0, iters=10)
    assert r.n == 0
    assert "resamples" in r.summary()


# ----------------------------------------------------------- trial ledger

def test_ledger_counts_distinct_configs(tmp_path):
    led = V.TrialLedger(tmp_path / "t.json")
    led.add({"EMA_F": 12, "THRESHOLD": 70}, 1.0, "test")
    led.add({"EMA_F": 12, "THRESHOLD": 70}, 2.0, "test")   # same config
    led.add({"EMA_F": 8, "THRESHOLD": 70}, 1.0, "test")
    assert led.n_trials == 2


def test_ledger_accumulates_across_sessions(tmp_path):
    """N is a property of the research programme, not of one run."""
    p = tmp_path / "t.json"
    a = V.TrialLedger(p)
    a.add({"EMA_F": 12}, 1.0, "run1")
    a.save()
    b = V.TrialLedger(p)
    b.add({"EMA_F": 8}, 1.0, "run2")
    b.save()
    assert V.TrialLedger(p).total_trials == 2


def test_ledger_survives_a_corrupt_file(tmp_path):
    p = tmp_path / "t.json"
    p.write_text("not json")
    led = V.TrialLedger(p)
    led.add({"EMA_F": 12}, 1.0, "test")
    led.save()
    assert V.TrialLedger(p).total_trials == 1


# -------------------------------------------------------------- walk-fwd

class _FakeRun:
    """Minimal stand-in for Broker: the futures price of a config."""

    def __init__(self, trades):
        self.trades = [type("T", (), {"r": r}) for r in trades]
        self._trades_test = trades

    def stats(self):
        return {}


def test_walk_forward_selects_on_train_and_reports_test():
    # With n=1200, min_train=300, folds=3 the test slices are all exactly 225
    # bars and no training slice is, so run_fn can tell them apart without
    # guessing -- the edge lives in training and vanishes out of sample.
    bars = _bars(1200)

    def run_fn(sub, cfg):
        if len(sub) == 225:                    # an out-of-sample slice
            return _FakeRun([-0.5])
        return _FakeRun([0.5] if cfg["EMA_F"] == 12 else [-0.1])

    wf = V.walk_forward(bars, run_fn, [{"EMA_F": 12}, {"EMA_F": 8}],
                        folds=3, min_train_bars=300)
    assert len(wf.folds) == 3
    assert all(f.best_config["EMA_F"] == 12 for f in wf.folds)
    assert wf.pooled_test.expectancy_r is not None
    assert "NEGATIVE" in wf.verdict


def test_walk_forward_reports_insufficient_bars():
    wf = V.walk_forward(_bars(50), lambda s, c: _FakeRun([]), [{}],
                        folds=3, min_train_bars=300)
    assert wf.folds == []
    assert "not enough bars" in wf.verdict


def test_fold_degradation_is_train_minus_test():
    f = V.FoldReport(1, 300, 200, {"EMA_F": 12}, 0.40, -0.10, 5)
    assert f.degradation == pytest.approx(0.50)


# ---------------------------------------------------------------- verdict

def _clean_audit():
    return V.audit_bars(_bars(20_000, start="2025-01-06 00:00"),
                        provenance="test")


def test_verdict_fails_without_provenance():
    a = V.audit_bars(_bars(2000), provenance=None)
    e = V.edge_report([1.0] * 100)
    v = V.verdict(a, e, V.split_sample([1.0] * 100))
    assert not v.ok


def test_verdict_fails_on_too_few_trades():
    a = _clean_audit()
    e = V.edge_report([1.0] * 10)
    v = V.verdict(a, e, V.split_sample([1.0] * 10))
    assert not v.ok
    assert any("below the" in r for r in v.reasons)


def test_verdict_fails_when_ci_straddles_zero():
    a = _clean_audit()
    rs = [1.0, -1.0] * 50
    e = V.edge_report(rs)
    v = V.verdict(a, e, V.split_sample(rs))
    assert not v.ok


def test_verdict_fails_on_a_sign_flip():
    a = _clean_audit()
    rs = [1.0] * 50 + [-1.0] * 50
    v = V.verdict(a, e := V.edge_report(rs), V.split_sample(rs))
    assert not v.ok
    assert any("CONTRADICTION" in r for r in v.reasons)


def test_verdict_fails_on_a_spike_in_noise():
    a = _clean_audit()
    rs = [0.5] * 100
    cells = {(i, 0): -1.0 for i in range(10)}
    cells[(0, 0)] = 99.0
    v = V.verdict(a, V.edge_report(rs), V.split_sample(rs),
                  V.parameter_surface(cells, chosen=(0, 0)))
    assert not v.ok
    assert any("plateau" in r or "neighbourhood" in r for r in v.reasons)


def test_verdict_fails_when_deflated_sharpe_is_low():
    a = _clean_audit()
    rs = [1.0] * 100
    d = V.deflated_sharpe(0.05, n_trials=500, n_obs=300)
    v = V.verdict(a, V.edge_report(rs), V.split_sample(rs), None, d)
    assert not v.ok


def test_verdict_can_pass_only_when_everything_agrees():
    """Synthetic best case: long clean sample, 100 trades, positive edge,
    consistent halves, wide plateau, and an N=1 search."""
    a = _clean_audit()
    rng = __import__("random").Random(3)
    rs = [rng.gauss(0.6, 1.0) for _ in range(200)]
    e = V.edge_report(rs)
    cells = {(f, t): 5.0 for f in range(3) for t in range(3)}
    d = V.deflated_sharpe(0.6, n_trials=1, n_obs=len(rs))
    v = V.verdict(a, e, V.split_sample(rs),
                  V.parameter_surface(cells, chosen=(0, 0)), d)
    assert v.ok, v.text()


def test_verdict_text_is_readable():
    a = V.audit_bars([])
    v = V.verdict(a, V.edge_report([]), V.split_sample([]))
    text = v.text()
    assert text.startswith("[FAIL]")
    assert "\n  - " in text


# ------------------------------------------------- CLI exit-code contract

def test_cli_exit_codes(tmp_path, monkeypatch):
    """Exit 0 = evidence passes, 1 = it does not, 2 = bad input.

    This contract is what lets the harness gate a deploy, so it is worth a
    test rather than a comment.
    """
    import subprocess
    import sys

    from gold_bot import engine

    # Missing file -> 2.
    bad = subprocess.run(
        [sys.executable, "-m", "gold_bot.evaluate", "--csv",
         str(tmp_path / "absent.csv")],
        capture_output=True, text=True)
    assert bad.returncode == 2

    # The shipped sample must fail the screen (it is 7 days, unverified).
    run = subprocess.run(
        [sys.executable, "-m", "gold_bot.evaluate",
         "--csv", str(engine.DEFAULT_CSV),
         "--provenance", "unit test", "--no-ledger",
         "--bootstrap-iters", "20", "--skip-grid", "--folds", "2"],
        capture_output=True, text=True)
    assert run.returncode == 1
    assert "[FAIL]" in run.stdout


def test_cli_never_claims_a_pass_on_the_shipped_sample():
    """A guard against someone 'fixing' the harness by loosening a threshold."""
    from gold_bot import engine

    bars = engine.load_bars()
    b = engine.Broker(bars)
    b.step(10 ** 9)
    rs = [t.r for t in b.trades]
    a = V.audit_bars(bars, provenance="unknown")
    e = V.edge_report(rs)
    s = V.split_sample(rs)
    assert not V.verdict(a, e, s).ok


# ------------------------------------------------ external reference check

_REF = {"2023": (1805.10, 2144.83),
        "2024": (1984.39, 2790.08),
        "2025": (2615.265, 4549.815)}


def _bar(y, m, d, lo, hi, hh=12):
    from datetime import datetime as _dt
    return {"time": _dt(y, m, d, hh, 0), "open": lo, "high": hi,
            "low": lo, "close": hi}


def test_reference_check_accepts_a_valid_bar():
    r = V.check_against_reference([_bar(2025, 6, 10, 3350, 3355)], _REF)
    assert r.ok
    assert r.bars_checked == 1


def test_reference_check_catches_an_impossible_year():
    """$3,700 in 2024 is provably not gold: that year topped out at 2,790."""
    r = V.check_against_reference([_bar(2024, 3, 4, 3690, 3720)], _REF)
    assert not r.ok
    assert len(r.violations) == 1


def test_reference_check_catches_a_breach_of_the_high():
    r = V.check_against_reference([_bar(2024, 10, 30, 2780, 2900)], _REF)
    assert not r.ok


def test_reference_check_reports_uncovered_years():
    """The bundled file is 2026; the reference stops at 2025."""
    r = V.check_against_reference([_bar(2026, 1, 5, 3600, 3700)], _REF)
    assert r.uncovered_years == ["2026"]
    assert not r.years_checked
    assert "cannot be validated" in r.summary()


def test_reference_check_tolerance_allows_spot_vs_futures():
    """A few dollars of futures basis near a high is a feed difference.

    Updated 2026-12-08: the default relative tolerance (1%) now absorbs this
    automatically — 1% of 2,790 is 27.90 — so the explicit absolute tolerance
    is only needed for larger excursions.
    """
    b = _bar(2024, 10, 30, 2780, 2800)      # 10 above the verified high
    assert V.check_against_reference([b], _REF).ok, (
        "10 dollars at 2,790 is 0.36% — inside the 1% basis allowance")
    assert V.check_against_reference([b], _REF, rel_tolerance=0).ok is False
    assert V.check_against_reference([b], _REF, tolerance=15.0).ok


def test_reference_check_mixed_file_flags_only_the_bad_bars():
    bars = [_bar(2025, 2, 3, 2800, 2820), _bar(2025, 2, 4, 2800, 2820),
            _bar(2025, 2, 5, 2600, 4610)]     # one bar above the year high
    r = V.check_against_reference(bars, _REF)
    assert r.bars_checked == 3
    assert len(r.violations) == 1


def test_load_reference_reads_yahoo_annual_csv(tmp_path):
    p = tmp_path / "annual.csv"
    p.write_text("Date,Open,High,Low,Close\n"
                 "2024-12-31,2063.76,2790.08,1984.39,2624.585\n"
                 "2025-12-31,2624.835,4549.815,2615.265,4318.59\n")
    ref = V.load_reference(p)
    assert set(ref) == {"2024", "2025"}
    assert ref["2024"] == (1984.39, 2790.08)


def test_load_reference_handles_bad_rows(tmp_path):
    p = tmp_path / "annual.csv"
    p.write_text("Date,Open,High,Low,Close\n"
                 "not-a-date,1,2,3,4\n"
                 "2024-12-31,2063.76,2790.08,1984.39,2624.585\n"
                 ",,,,,,\n")
    assert set(V.load_reference(p)) == {"2024"}


# ------------------------------------- reference: tolerance + reporting

_REF25 = {"2025": (2615.265, 4549.815)}


def test_violation_report_names_the_side_that_breached():
    """REGRESSION: reporting always printed b['low'], so a bar that breached
    on the HIGH printed e.g. 4534.80 next to a 4549.81 ceiling — a
    'violation' that visibly was not one."""
    b = {"time": datetime(2025, 12, 26, 8, 0), "open": 4540, "high": 4560,
         "low": 4538, "close": 4542}
    r = V.check_against_reference([b], _REF25, rel_tolerance=0)
    assert len(r.violations) == 1
    assert r.violations[0][3] == 4560, "must report the breaching high"
    assert "4560.00" in r.summary()


def test_violation_report_names_the_low_when_the_low_breached():
    b = {"time": datetime(2025, 6, 1, 8, 0), "open": 2600, "high": 2620,
         "low": 2601, "close": 2610}
    r = V.check_against_reference([b], _REF25, rel_tolerance=0)
    assert r.violations[0][3] == 2601


def test_violation_summary_quantifies_the_overshoot():
    b = {"time": datetime(2025, 12, 26, 8, 0), "open": 4540, "high": 4560,
         "low": 4538, "close": 4542}
    txt = V.check_against_reference([b], _REF25, rel_tolerance=0).summary()
    assert "by +10.19" in txt and "%" in txt


def test_relative_tolerance_absorbs_spot_vs_futures_basis():
    """COMEX GC=F vs spot XAU differ by a few dollars near a high; a fraction
    of a percent is a feed discrepancy, not bad data."""
    b = {"time": datetime(2025, 12, 26, 8, 0), "open": 4540, "high": 4550.5,
         "low": 4538, "close": 4542}
    assert V.check_against_reference([b], _REF25, rel_tolerance=0.01).ok
    assert not V.check_against_reference([b], _REF25, rel_tolerance=0).ok


def test_relative_tolerance_still_catches_real_errors():
    """1% of $4,500 is $45 — far too narrow to hide a genuine bad bar."""
    b = {"time": datetime(2025, 12, 26, 8, 0), "open": 4540, "high": 4650,
         "low": 4538, "close": 4542}
    assert not V.check_against_reference([b], _REF25).ok


def test_relative_tolerance_scales_with_price_level():
    low_ref = {"2025": (2600.0, 2700.0)}
    b = {"time": datetime(2025, 6, 1, 8, 0), "open": 2690, "high": 2705,
         "low": 2688, "close": 2695}
    # 2705 vs 2700 = +0.19% -> inside a 1% pad at this level too
    assert V.check_against_reference([b], low_ref).ok


def test_audit_flags_out_of_order_and_ignores_weekend_when_counting_missing_weekdays():
    # Sun (2026-12-06) .. Thu (2026-12-10): Mon/Wed/Thu present, Tue missing.
    # Sunday must not mask the missing Tuesday, and Wed -> Mon must warn.
    bars = [
        {"time": datetime(2026, 12, 6, 22, 0), "volume": 10},
        {"time": datetime(2026, 12, 9, 10, 0), "volume": 10},
        {"time": datetime(2026, 12, 7, 10, 0), "volume": 10},
        {"time": datetime(2026, 12, 10, 10, 0), "volume": 10},
    ]
    audit = V.audit_bars(bars, provenance="test")
    assert audit.missing_sessions == 1
    assert any("out-of-order" in w for w in audit.warnings)
