"""Statistical validation for the backtest: is the result evidence, or noise?

Written 2026-12-08 after a review that found the **conclusions** drawn from the
backtest were unsupported, even though the accounting was correct:

* 19 trades gave an expectancy 95% CI of [-0.58R, +0.56R] — compatible with
  ruin and with an excellent edge at the same time.
* The first half made +$6.83 (PF 2.84) and the second half lost -$4.95
  (PF 0.52). That is the signature of noise, not of an edge.
* A 15-config grid (EMA 8-18 x threshold 65-75) was negative in **every**
  cell. The shipped config was merely the least-bad.
* Nobody had recorded how many configurations were tried, so the
  multiple-testing correction could not even be computed.

This module makes those three things measurable instead of arguable.

Design constraints
------------------
* **Standard library only.** The repo's runtime promise is "Python 3.11+ and
  nothing else" (see requirements-dev.txt); a validation tool that needs numpy
  would not run where the bot runs.
* **Data-agnostic.** Nothing here knows where the bars came from. `provenance`
  is an *input* you must supply, because the single most dangerous number in a
  backtest is a P&L whose data origin nobody can name.
* **Two clearly separated halves.** `core` (estimate of edge) and `significance`
  (is that estimate distinguishable from chance). Keeping them apart stops the
  common error of quoting a p-value for a point estimate that is itself noise.

Reference
---------
Bailey, D. H. & Lopez de Prado, M. (2014), "The Deflated Sharpe Ratio";
Bailey, Borwein, Lopez de Prado & Zhu (2014), "Pseudo-Mathematics and
Financial Charlatanism", Notices of the AMS 61(5), 458-471; Lopez de Prado
(2018), *Advances in Financial Machine Learning*, ch. 11-12.
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass, field

EULER_GAMMA = 0.5772156649015329

# Below this many closed trades, every metric in this module is reported but
# no verdict is issued. 30 is the classical CLT floor, not a pass mark.
MIN_TRADES_FOR_VERDICT = 30


# --------------------------------------------------------------------- utils

def _norm_cdf(z: float) -> float:
    """Standard normal CDF via erf (math.erf is in the stdlib)."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the regularized incomplete beta function."""
    max_iter, eps, fpmin = 200, 1e-12, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) <= eps:
            break
    return h


def _reg_inc_beta(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_bt = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
             + a * math.log(x) + b * math.log(1.0 - x))
    bt = math.exp(ln_bt)
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _two_sided_t_p(t_stat: float, df: int) -> float:
    """Two-sided Student's t p-value (matches the t-based 95% CI)."""
    if df < 1:
        return 1.0
    x = df / (df + t_stat * t_stat)
    return max(0.0, min(1.0, _reg_inc_beta(0.5 * df, 0.5, x)))


def _t_crit95(df: int) -> float:
    """Two-sided 95% critical value for Student's t, no scipy.

    Cornish-Fisher expansion around the normal quantile. Accurate to ~0.01
    for df >= 5, which is all this module needs; below that the caller has
    too few trades for a verdict anyway.
    """
    z = 1.959963985
    if df < 1:
        return float("inf")
    g1 = (z**3 + z) / 4.0
    g2 = (5 * z**5 + 16 * z**3 + 3 * z) / 96.0
    g3 = (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / 384.0
    return z + g1 / df + g2 / df**2 + g3 / df**3


# ------------------------------------------------------------ data quality

@dataclass
class BarsAudit:
    """What the bars can and cannot support. Reported before any P&L."""
    n_bars: int
    start: str
    end: str
    days: int
    interval_min: float | None
    missing_sessions: int
    duplicate_timestamps: int
    zero_volume_bars: int
    max_gap_hours: float
    weekend_bars: int
    provenance: str | None
    warnings: list[str] = field(default_factory=list)

    @property
    def trustworthy(self) -> bool:
        return self.provenance is not None and not any(
            w.startswith("FATAL") for w in self.warnings)

    def summary(self) -> str:
        lines = [
            f"bars            {self.n_bars}  ({self.start} -> {self.end})",
            f"span            {self.days} calendar days",
            f"interval        {self.interval_min} min",
            f"duplicate ts    {self.duplicate_timestamps}",
            f"zero-volume     {self.zero_volume_bars}",
            f"weekend bars    {self.weekend_bars}",
            f"largest gap     {self.max_gap_hours:.1f} h",
            f"provenance      {self.provenance or 'MISSING'}",
        ]
        for w in self.warnings:
            lines.append(f"  ! {w}")
        return "\n".join(lines)


def audit_bars(bars: list[dict], provenance: str | None = None,
               expected_interval_min: float | None = None) -> BarsAudit:
    """Describe the sample before trusting anything computed from it.

    The point is to make "we backtested 6 days" impossible to overlook. A
    backtest over a single week cannot support a claim about a strategy no
    matter how many trades it happens to contain, because it covers roughly
    one market regime.
    """
    from datetime import datetime

    warnings: list[str] = []
    if not bars:
        return BarsAudit(0, "", "", 0, None, 0, 0, 0, 0.0, 0, provenance,
                         ["FATAL: no bars"])

    def _as_dt(v):
        return v if isinstance(v, datetime) else datetime.fromisoformat(str(v))

    times = [_as_dt(b["time"]) for b in bars]
    start, end = times[0], times[-1]
    days = max((end.date() - start.date()).days + 1, 1)

    dupes = len(times) - len(set(times))
    out_of_order = sum(1 for a, b in zip(times, times[1:]) if b < a)
    # Bars carry "volume" (tick volume) in this codebase; older exports used
    # "tick_volume". Accept either rather than silently reporting zero.
    zero_vol = sum(1 for b in bars
                   if not (b.get("volume") or b.get("tick_volume")))
    weekend = sum(1 for t in times if t.weekday() >= 5)

    gaps = [(b - a).total_seconds() / 3600.0
            for a, b in zip(times, times[1:]) if b > a]
    max_gap = max(gaps) if gaps else 0.0
    typical = statistics.median(gaps) if gaps else 0.0
    interval = expected_interval_min or (round(typical * 60, 1) if typical else None)

    # Sessions actually present vs. sessions a weekday-rhythm sample implies.
    from datetime import timedelta
    present = {t.date() for t in times if t.weekday() < 5}
    start_day = start.date()
    weekday_span = sum(1 for i in range(days)
                       if (start_day + timedelta(days=i)).weekday() < 5)
    missing = max(weekday_span - len(present), 0)

    if provenance is None:
        warnings.append(
            "FATAL: no provenance given. A P&L from unnamed data is not "
            "evidence — pass --provenance \"<where these bars came from>\".")
    if days < 60:
        warnings.append(
            f"sample spans {days} days. Regime coverage needs months-to-years: "
            "a week of one market says nothing about the next week.")
    if dupes:
        warnings.append(f"{dupes} duplicate timestamps — likely merged feeds.")
    if out_of_order:
        warnings.append(f"{out_of_order} out-of-order timestamps — sort before "
                        "replaying or evaluating gaps.")
    if weekend:
        warnings.append(f"{weekend} weekend bars — gold's market is closed "
                        "from Friday 21:00 UTC until Sunday 22:00 UTC.")
    if zero_vol:
        warnings.append(f"{zero_vol} bars with no volume — fills there are "
                        "optimistic.")
    if typical and max_gap > typical * 4:
        warnings.append(
            f"largest gap {max_gap:.1f} h vs typical {typical:.2f} h — check "
            "for missing sessions before trusting trade continuity.")

    return BarsAudit(len(bars), start.isoformat(sep=" "), end.isoformat(sep=" "),
                     days, interval, missing, dupes, zero_vol, round(max_gap, 2),
                     weekend, provenance, warnings)


# ------------------------------------------------------------ edge estimate

@dataclass
class EdgeReport:
    """Point estimate of the edge, with its uncertainty attached."""
    trades: int
    expectancy_r: float | None
    sd_r: float | None
    se_r: float | None
    ci95_r: tuple[float, float] | None
    win_rate: float | None
    win_rate_ci95: tuple[float, float] | None
    profit_factor: float | None
    t_stat: float | None
    p_value: float | None
    needs_trades: int      # to halve the CI width

    @property
    def distinguishable_from_zero(self) -> bool:
        return (self.p_value is not None
                and self.p_value < 0.05
                and self.trades >= MIN_TRADES_FOR_VERDICT)


def _wilson(k: int, n: int, z: float = 1.959963985) -> tuple[float, float]:
    """Wilson score interval — correct at small n where the normal one isn't."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(centre - half, 0.0), min(centre + half, 1.0))


def edge_report(rs: list[float], wins: int | None = None,
                gross_win: float | None = None,
                gross_loss: float | None = None) -> EdgeReport:
    """Estimate expectancy per trade in R, and say how little we know.

    `rs` are per-trade returns in R multiples. Win/loss counts are inferred
    from the signs when not supplied.
    """
    n = len(rs)
    if n == 0:
        return EdgeReport(0, None, None, None, None, None, None, None,
                          None, None, MIN_TRADES_FOR_VERDICT)
    mean = statistics.mean(rs)
    sd = statistics.stdev(rs) if n > 1 else 0.0
    se = sd / math.sqrt(n) if n > 1 and sd > 0 else None
    t = mean / se if se else None
    p = _two_sided_t_p(t, n - 1) if t is not None and n > 1 else None
    tc = _t_crit95(n - 1)
    ci = ((mean - tc * se, mean + tc * se) if se else (mean, mean))

    w = wins if wins is not None else sum(1 for r in rs if r > 0)
    gw = gross_win if gross_win is not None else sum(r for r in rs if r > 0)
    gl = gross_loss if gross_loss is not None else -sum(r for r in rs if r < 0)

    # To halve the CI half-width we need 4x the trades (SE ~ 1/sqrt(n)).
    half = (ci[1] - ci[0]) / 2
    target = half / 2
    needs = int(math.ceil((tc * sd / target) ** 2)) if target > 0 and sd else 0

    return EdgeReport(
        trades=n,
        expectancy_r=round(mean, 3),
        sd_r=round(sd, 3),
        se_r=round(se, 4) if se else None,
        ci95_r=(round(ci[0], 3), round(ci[1], 3)),
        win_rate=round(w / n, 4) if n else None,
        win_rate_ci95=tuple(round(x, 4) for x in _wilson(w, n)),
        profit_factor=(round(gw / gl, 2) if gl > 0 else None),
        t_stat=round(t, 3) if t is not None else None,
        p_value=round(p, 4) if p is not None else None,
        needs_trades=needs,
    )


# --------------------------------------------- split-sample / holdout check

@dataclass
class SplitReport:
    """Same rules, two halves. Agreement is weak evidence; contradiction is
    strong counter-evidence, and that asymmetry is the whole point."""
    first: EdgeReport
    second: EdgeReport
    verdict: str

    def table(self) -> str:
        def row(name: str, e: EdgeReport) -> str:
            exp = f"{e.expectancy_r:+.3f}" if e.expectancy_r is not None else "  n/a"
            ci = (f"[{e.ci95_r[0]:+.2f}, {e.ci95_r[1]:+.2f}]"
                  if e.ci95_r else "      n/a     ")
            pf = f"{e.profit_factor:.2f}" if e.profit_factor is not None else " n/a"
            return f"  {name:14s} {e.trades:4d}   {exp}   {ci}   {pf}"
        return "\n".join([
            "  half           trades    expR   95% CI          PF",
            row("first (IS)", self.first),
            row("second (OOS)", self.second),
            "",
            f"  {self.verdict}",
        ])


def split_sample(rs: list[float]) -> SplitReport:
    """Split trades in time order and compare.

    A genuinely positive edge usually survives the split (both halves
    positive, or at least the same sign). A sign flip is the classic
    overfitting fingerprint: the first half flatters, the second reveals.
    """
    h = len(rs) // 2
    a, b = edge_report(rs[:h]), edge_report(rs[h:])
    fa, fb = a.expectancy_r, b.expectancy_r
    if fa is None or fb is None:
        v = "too few trades to split."
    elif fa > 0 and fb < 0:
        v = ("CONTRADICTION: first half positive, second half negative — the "
             "signature of noise, not edge.")
    elif fa < 0 and fb > 0:
        v = ("CONTRADICTION: first half negative, second half positive — no "
             "stable edge; the sample order is doing the work.")
    elif fa > 0 and fb > 0:
        v = "same sign in both halves. Weak supporting evidence, not proof."
    elif fa < 0 and fb < 0:
        v = "negative in both halves — consistently unprofitable."
    else:
        v = "flat in at least one half; no conclusion."
    return SplitReport(a, b, v)


# ------------------------------------------------------- parameter surface

@dataclass
class SurfaceReport:
    """Result of a grid. Distinguishes a plateau from a lucky spike."""
    cells: dict[tuple, float]
    chosen: tuple | None
    chosen_value: float | None

    def summary(self) -> str:
        vals = sorted(self.cells.values())
        if not vals:
            return "  (no cells evaluated)"
        mid = vals[len(vals) // 2]
        pos = sum(1 for v in vals if v > 0)
        lines = [f"  cells            {len(vals)}",
                 f"  best             {vals[-1]:+.2f}",
                 f"  median           {mid:+.2f}",
                 f"  worst            {vals[0]:+.2f}",
                 f"  positive cells   {pos}/{len(vals)}"]
        if self.chosen is not None and self.chosen_value is not None:
            rank = sorted(vals, reverse=True).index(self.chosen_value) + 1
            lines.append(f"  chosen           {self.chosen_value:+.2f} "
                         f"(rank {rank} of {len(vals)})")
        if pos <= len(vals) // 4:
            lines.append("  ! no plateau: most of the neighbourhood is negative. "
                         "A spike surrounded by losses is noise, not an edge.")
        return "\n".join(lines)


def parameter_surface(cells: dict[tuple, float],
                      chosen: tuple | None = None) -> SurfaceReport:
    return SurfaceReport(cells, chosen,
                         cells.get(chosen) if chosen is not None else None)


# ------------------------------------------------ multiple testing / DSR

def expected_max_sharpe(n_trials: int, sd_sharpe: float = 1.0) -> float:
    """E[max] of `n_trials` independent zero-mean Sharpe estimates.

    The best of N coin-flippers looks skilful. This says how skilful, in the
    same units as the Sharpe being tested. Bailey et al. (2014) eq. (3.1);
    the Gumbel approximation is theirs. `sd_sharpe` is the spread of the
    trial Sharpes -- for a zero-skill search that is the standard error of a
    Sharpe estimate, ``1/sqrt(T)``, which is why the default of 1.0 must be
    overridden with a T-scaled value to be meaningful.

    Note (why N=1 gives 0): with a single trial there is no selection, so the
    benchmark collapses to zero and the test reduces to "is SR > 0?".
    """
    if n_trials <= 1:
        return 0.0
    phi_inv = _norm_inv(1.0 - 1.0 / n_trials)
    phi_inv2 = _norm_inv(1.0 - 1.0 / (n_trials * math.e))
    return sd_sharpe * ((1 - EULER_GAMMA) * phi_inv
                        + EULER_GAMMA * phi_inv2)


def _norm_inv(p: float) -> float:
    """Acklam's inverse normal CDF (rational approximation, ~1e-9)."""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    a = [-3.969683028665376e+01, 2.209460984245205e+02,
         -2.759285104469687e+02, 1.383577518672690e+02,
         -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02,
         -1.556989798598866e+02, 6.680131188771972e+01,
         -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01,
         -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01,
         2.445134137142996e+00, 3.754408661907416e+00]
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
               ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if p > phigh:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
                ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    q = p - 0.5
    r = q * q
    return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / \
           (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)


@dataclass
class DeflatedReport:
    """Is the observed Sharpe more than the best-of-N zero-skill benchmark?"""
    sharpe: float
    n_trials: int
    benchmark: float
    psi: float
    verdict: str

    def summary(self) -> str:
        return "\n".join([
            f"  observed SR      {self.sharpe:+.3f}  (per trade)",
            f"  trials (N)       {self.n_trials}",
            f"  E[max | N zero]  {self.benchmark:+.3f}  <- what luck alone "
            f"produces at N={self.n_trials}",
            f"  P(SR > 0 | N)    {self.psi:.1%}",
            f"  {self.verdict}",
        ])


def deflated_sharpe(sharpe_per_trade: float, n_trials: int,
                    n_obs: int) -> DeflatedReport:
    """Bailey & Lopez de Prado's Deflated Sharpe Ratio.

    The question it answers is not "is SR > 0?" but "is SR > the Sharpe the
    best of `n_trials` skill-less variants would have shown?" Those are very
    different questions once you have searched a grid, and only the second
    one licenses a decision.

    Units. Everything here is in **per-observation** Sharpe (mean/sd of the
    per-trade returns, not annualised), because that is the unit whose
    standard error is exactly ``1/sqrt(T)`` for a zero-skill series. The
    zero-skill Sharpe estimates therefore have sd ``1/sqrt(n_obs)``, which is
    the scale `expected_max_sharpe` is called with. Mixing annualised and
    per-trade here is the classic way to make this test pass by accident.

    The final step must divide by that same standard error, i.e.

        Psi = Phi( (SR - SR0) / SE ),   SE = 1/sqrt(T)

    which is algebraically the usual ``Phi((SR - SR0) * sqrt(T))``. Omitting
    the division leaves a per-trade Sharpe competing against a per-trade
    benchmark with no scale at all, and a genuine 0.30R edge over 300 trades
    then reports ~56% instead of ~99%. Spot-check: any strong edge must PASS.
    """
    sd_trials = 1.0 / math.sqrt(n_obs) if n_obs > 0 else 0.0
    bench = expected_max_sharpe(n_trials, sd_sharpe=sd_trials)
    if n_obs <= 0:
        return DeflatedReport(sharpe_per_trade, n_trials, bench, 0.0,
                              "no observations.")
    psi = _norm_cdf((sharpe_per_trade - bench) / sd_trials)
    if psi >= 0.95:
        v = (f"PASS: beats the best-of-{n_trials} luck benchmark at 95%.")
    elif psi <= 0.5:
        v = (f"FAIL: indistinguishable from the best of {n_trials} "
             "zero-skill trials.")
    else:
        v = "INCONCLUSIVE: better than chance, short of the 95% bar."
    return DeflatedReport(round(sharpe_per_trade, 4), n_trials,
                          round(bench, 4), round(psi, 4), v)


# -------------------------------------------------------- bootstrap / seq

@dataclass
class BootstrapReport:
    """Distribution of the outcome under resampling of the trade sequence."""
    n: int
    iters: int
    p_profitable: float
    median_pnl: float
    p05_pnl: float
    p95_pnl: float
    p50_max_dd: float
    p95_max_dd: float
    p_ruin: float

    def summary(self) -> str:
        return "\n".join([
            f"  resamples       {self.iters} of {self.n} trades (iid)",
            f"  P(profitable)   {self.p_profitable:.0%}",
            f"  P&L p05/p50/p95 {self.p05_pnl:+.2f} / {self.median_pnl:+.2f} "
            f"/ {self.p95_pnl:+.2f}",
            f"  max DD p50/p95  {self.p50_max_dd:.1f}% / {self.p95_max_dd:.1f}%",
            f"  P(ruin)         {self.p_ruin:.0%}  (equity <= 10% of start)",
        ])


def bootstrap(trade_pnls: list[float], balance0: float,
              iters: int = 2000, seed: int = 7) -> BootstrapReport:
    """Resample the trades and look at the spread of outcomes.

    With 19 trades this mostly measures how little we know, which is the
    honest answer. It also estimates how much of the drawdown was luck.
    """
    n = len(trade_pnls)
    if n == 0:
        return BootstrapReport(0, iters, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    rng = random.Random(seed)
    finals, dds, ruin = [], [], 0
    for _ in range(iters):
        eq = balance0
        peak = balance0
        dd = 0.0
        for _ in range(n):
            eq += rng.choice(trade_pnls)
            peak = max(peak, eq)
            if peak > 0:
                dd = max(dd, (peak - eq) / peak * 100)
            if eq <= balance0 * 0.1:
                ruin += 1
                break
        finals.append(eq - balance0)
        dds.append(dd)
    finals.sort()
    dds.sort()

    def q(v: list[float], p: float) -> float:
        if not v:
            return 0.0
        k = min(int(p * len(v)), len(v) - 1)
        return v[k]

    return BootstrapReport(
        n=n, iters=iters,
        p_profitable=round(sum(1 for f in finals if f > 0) / iters, 3),
        median_pnl=round(q(finals, 0.5), 2),
        p05_pnl=round(q(finals, 0.05), 2),
        p95_pnl=round(q(finals, 0.95), 2),
        p50_max_dd=round(q(dds, 0.5), 1),
        p95_max_dd=round(q(dds, 0.95), 1),
        p_ruin=round(ruin / iters, 3),
    )


# ------------------------------------------------------- trial accounting

def _config_key(cfg: dict) -> str:
    import json
    return json.dumps(cfg, sort_keys=True, default=str)


class TrialLedger:
    """Every configuration ever evaluated, and where it was evaluated.

    Bailey et al. call failing to report N "a similar kind of fraud" to
    overfitting itself. This makes N a number the code knows rather than a
    number the author remembers.
    """

    def __init__(self, path=None):
        import json
        from pathlib import Path
        self.path = Path(path) if path else None
        self._existing: list[dict] = []
        self._new: list[dict] = []
        if self.path and self.path.exists():
            try:
                loaded = json.loads(self.path.read_text())
                if isinstance(loaded, list):
                    self._existing = loaded
            except (OSError, ValueError):
                self._existing = []

    @property
    def rows(self) -> list[dict]:
        """All rows known to this ledger (existing on disk plus this session)."""
        return self._existing + self._new

    def add(self, config: dict, score: float, segment: str,
            note: str = "") -> None:
        from datetime import datetime, timezone
        self._new.append({
            "config": config, "score": score, "segment": segment,
            "note": note,
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })

    @property
    def n_trials(self) -> int:
        """Independent-ish trials. Distinct configs across loaded + new rows."""
        seen = {_config_key(r["config"]) for r in self.rows}
        return len(seen)

    def save(self) -> None:
        """Append only this session's new trials to what is already on disk.

        Idempotent: calling save() twice does not duplicate rows already loaded
        or already flushed. Re-reads the file on disk first so concurrent or
        prior writers are preserved.
        """
        import json
        if not self.path or not self._new:
            return
        prev: list[dict] = []
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text())
                if isinstance(loaded, list):
                    prev = loaded
            except (OSError, ValueError):
                prev = []
        merged = prev + self._new
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        tmp.write_text(json.dumps(merged, indent=1))
        tmp.replace(self.path)
        self._existing = merged
        self._new = []

    @property
    def total_trials(self) -> int:
        """Distinct configs across everything on disk, plus unsaved new rows."""
        merged = list(self._new)
        if self.path and self.path.exists():
            try:
                import json
                prev = json.loads(self.path.read_text())
                if isinstance(prev, list):
                    merged = prev + merged
            except (OSError, ValueError):
                pass
        else:
            merged = self._existing + merged
        seen = {_config_key(r["config"]) for r in merged}
        return len(seen)


# ------------------------------------------------------------------ verdict

@dataclass
class Verdict:
    """One sentence, and the reasons for it. Used by the CLI and the server."""
    ok: bool
    headline: str
    reasons: list[str]

    def text(self) -> str:
        icon = "PASS" if self.ok else "FAIL"
        out = [f"[{icon}] {self.headline}"]
        for r in self.reasons:
            out.append(f"  - {r}")
        return "\n".join(out)


def verdict(audit: BarsAudit, edge: EdgeReport, split: SplitReport,
            surface: SurfaceReport | None = None,
            deflated: DeflatedReport | None = None,
            refcheck: ReferenceCheck | None = None) -> Verdict:
    """Combine the checks into a single go/no-go.

    Deliberately strict: the cost of a false PASS (trading real money on
    noise) is much higher than the cost of a false FAIL (waiting).
    """
    reasons: list[str] = []
    fatal = False

    if not audit.trustworthy:
        fatal = True
        reasons.append("data provenance or quality is not good enough to "
                       "build a claim on.")
    if edge.trades < MIN_TRADES_FOR_VERDICT:
        fatal = True
        reasons.append(f"{edge.trades} trades is below the {MIN_TRADES_FOR_VERDICT}"
                       " needed before any verdict is meaningful.")
    if edge.ci95_r and edge.ci95_r[0] <= 0.0 <= edge.ci95_r[1]:
        reasons.append(f"expectancy 95% CI {list(edge.ci95_r)} straddles zero.")
    if edge.ci95_r and edge.ci95_r[0] > 0:
        reasons.append("expectancy CI is entirely positive — a real edge is "
                       "compatible with this sample.")
    if "CONTRADICTION" in split.verdict:
        fatal = True
        reasons.append("split sample flips sign: " + split.verdict)
    if surface is not None:
        vals = sorted(surface.cells.values())
        if vals and sum(1 for v in vals if v > 0) <= len(vals) // 4:
            fatal = True
            reasons.append("parameter neighbourhood is mostly negative — the "
                           "result is a spike in noise, not a plateau.")
    if refcheck is not None:
        if refcheck.violations:
            fatal = True
            reasons.append(f"{len(refcheck.violations)} bars lie outside "
                           "verified gold price history for their own date — "
                           "the file is not what it claims to be.")
        elif not refcheck.years_checked:
            fatal = True
            years = ", ".join(refcheck.uncovered_years) or "any year"
            reasons.append(f"no bar falls inside verified price history "
                           f"({years} is not covered by the reference), so "
                           "the data cannot be confirmed as gold.")
    if deflated is not None and deflated.psi < 0.95:
        reasons.append(f"deflated Sharpe {deflated.psi:.0%} < 95%: the result "
                       f"does not beat the best of {deflated.n_trials} "
                       "skill-less trials.")

    ok = not fatal and not any("straddles zero" in r for r in reasons) \
        and (deflated is None or deflated.psi >= 0.95)
    headline = ("evidence supports trading this ruleset."
                if ok else
                "not enough evidence to justify risking money.")
    return Verdict(ok, headline, reasons)


# ------------------------------------------------------- walk-forward

@dataclass
class FoldReport:
    """One train/test fold."""
    fold: int
    train_bars: int
    test_bars: int
    best_config: dict
    train_exp_r: float | None
    test_exp_r: float | None
    test_trades: int

    @property
    def degradation(self) -> float | None:
        """Train minus test expectancy. Large positive = overfit."""
        if self.train_exp_r is None or self.test_exp_r is None:
            return None
        return round(self.train_exp_r - self.test_exp_r, 3)


@dataclass
class WalkForwardReport:
    folds: list[FoldReport]
    pooled_test: EdgeReport
    verdict: str

    def summary(self) -> str:
        lines = ["  fold  train    test  best-config                 "
                 "trainR   testR   drop   testN"]
        for f in self.folds:
            cfg = ",".join(f"{k}={v}" for k, v in sorted(f.best_config.items()))
            tr = f"{f.train_exp_r:+.3f}" if f.train_exp_r is not None else "  n/a"
            te = f"{f.test_exp_r:+.3f}" if f.test_exp_r is not None else "  n/a"
            dg = f"{f.degradation:+.3f}" if f.degradation is not None else "  n/a"
            lines.append(f"  {f.fold:4d} {f.train_bars:6d} {f.test_bars:6d}  "
                         f"{cfg:26s} {tr}  {te}  {dg} {f.test_trades:6d}")
        lines.append("")
        lines.append(f"  pooled out-of-sample: {self.pooled_test.trades} trades, "
                     f"expR {self.pooled_test.expectancy_r}")
        lines.append(f"  {self.verdict}")
        return "\n".join(lines)


def walk_forward(bars: list[dict], run_fn, grid: list[dict],
                 folds: int = 4, min_train_bars: int = 200) -> WalkForwardReport:
    """Anchored walk-forward: pick the best config on past, trade the future.

    `run_fn(sub_bars, config)` must return an object with `.trades` (each
    having `.r`) and `.stats()`. The engine's `Broker` fits if you wrap it.

    This is the only test here that mirrors what would actually have happened,
    because the config is chosen *without* seeing the bars it is then judged
    on. The split-sample test is a weaker cousin: it never re-optimises, so it
    cannot catch selection bias, only instability.
    """
    n = len(bars)
    usable = n - min_train_bars
    if usable <= 0 or folds < 1:
        return WalkForwardReport([], edge_report([]),
                                 "not enough bars for a walk-forward.")
    step = usable // (folds + 1)
    if step <= 0:
        return WalkForwardReport([], edge_report([]),
                                 "not enough bars for the requested folds.")

    fold_reports: list[FoldReport] = []
    oos_rs: list[float] = []
    for k in range(folds):
        train_end = min_train_bars + step * k
        test_end = min(train_end + step, n)
        train, test = bars[:train_end], bars[train_end:test_end]
        if not test:
            break
        best_cfg, best_score, best_train_exp = None, None, None
        for cfg in grid:
            r = run_fn(train, cfg)
            ts = getattr(r, "trades", [])
            if not ts:
                continue
            exp = sum(t.r for t in ts) / len(ts)
            if best_score is None or exp > best_score:
                best_cfg, best_score, best_train_exp = cfg, exp, exp
        if best_cfg is None:
            continue
        r_test = run_fn(test, best_cfg)
        tts = getattr(r_test, "trades", [])
        test_exp = (sum(t.r for t in tts) / len(tts)) if tts else None
        oos_rs.extend(t.r for t in tts)
        fold_reports.append(FoldReport(k + 1, len(train), len(test),
                                       best_cfg, best_train_exp, test_exp,
                                       len(tts)))

    pooled = edge_report(oos_rs)
    if not fold_reports:
        v = "no fold produced a usable configuration."
    elif pooled.expectancy_r is None:
        v = ("out-of-sample produced no trades — the rules do not fire on "
             "unseen data.")
    elif pooled.expectancy_r > 0 and (pooled.ci95_r or [0])[0] > 0:
        v = ("out-of-sample is positive with a CI above zero — the strongest "
             "evidence this harness can produce.")
    elif pooled.expectancy_r > 0:
        v = ("out-of-sample is positive but its CI includes zero — promising, "
             "not proven.")
    else:
        v = ("out-of-sample is NEGATIVE. The configuration chosen on past "
             "data does not work on data it had not seen.")
    return WalkForwardReport(fold_reports, pooled, v)


# ------------------------------------------------ external reference check

@dataclass
class ReferenceCheck:
    """Does a bar file sit inside known, verified price history?

    An annual OHLC series is useless for *backtesting* a scalper but excellent
    for *validating* one: every intraday bar must fall inside the year's
    high/low envelope, so a file that breaches it is provably not gold at that
    date. This turns "I can't verify the data" into a check with a pass/fail.
    """
    years_checked: list[str]
    bars_checked: int
    violations: list[tuple[str, float, float, float]]
    uncovered_years: list[str]

    @property
    def ok(self) -> bool:
        return not self.violations and bool(self.years_checked)

    def summary(self) -> str:
        if not self.years_checked:
            return ("  no bar fell inside a year covered by the reference — "
                    "this file cannot be validated against it.")
        lines = [f"  years checked    {', '.join(self.years_checked)}",
                 f"  bars checked     {self.bars_checked}",
                 f"  violations       {len(self.violations)}"]
        if self.uncovered_years:
            lines.append(f"  ! NOT covered by reference: "
                         f"{', '.join(self.uncovered_years)} — those bars are "
                         f"still unverified.")
        for iso, lo, hi, px in self.violations[:5]:
            off = (px - hi) if px > hi else (px - lo)
            lines.append(f"  ! {iso}: {px:.2f} outside [{lo:.2f}, {hi:.2f}] "
                         f"by {off:+.2f} ({off / hi * 100:+.2f}%)")
        if len(self.violations) > 5:
            lines.append(f"  ! ...and {len(self.violations) - 5} more")
        if self.ok:
            lines.append("  PASS: every checked bar is consistent with real "
                         "gold history.")
        return "\n".join(lines)


def load_reference(path) -> dict[str, tuple[float, float]]:
    """Read a Yahoo-style annual CSV (`Date,Open,High,Low,Close`) into
    {year: (low, high)}. One row per year is all we need."""
    import csv as _csv
    from datetime import datetime as _dt

    ref: dict[str, tuple[float, float]] = {}
    with open(path, newline="") as f:
        for r in _csv.DictReader(f):
            key = (r.get("Date") or r.get("time") or "").strip()
            if not key:
                continue
            try:
                year = _dt.fromisoformat(key[:10]).strftime("%Y")
                lo, hi = float(r["Low"]), float(r["High"])
            except (KeyError, ValueError):
                continue
            if lo > hi:
                lo, hi = hi, lo
            ref[year] = (lo, hi)
    return ref


def check_against_reference(bars: list[dict],
                            ref: dict[str, tuple[float, float]],
                            tolerance: float = 0.0,
                            rel_tolerance: float = 0.01
                            ) -> ReferenceCheck:
    """Every bar must lie inside its year's verified envelope.

    `tolerance` allows an absolute excursion; `rel_tolerance` allows a
    proportional one (default 1%).

    Both exist because the reference and the bars can legitimately be
    different *instruments*: the annual file is spot XAU, the intraday feed is
    COMEX `GC=F`, and the futures basis plus contract rollovers move the two
    apart by a few dollars near a high. Flags that are all within a fraction
    of a percent are a feed discrepancy; flags that are whole dollars away are
    bad data. The default is wide enough to absorb the first and far too
    narrow to hide the second (1% of $4,500 is $45 — a 1970s-level error).
    """
    from datetime import datetime as _dt

    checked: list[str] = []
    violations: list[tuple[str, float, float, float]] = []
    uncovered: set[str] = set()
    n = 0
    for b in bars:
        t = b["time"]
        if not isinstance(t, _dt):
            t = _dt.fromisoformat(str(t))
        year = t.strftime("%Y")
        if year not in ref:
            uncovered.add(year)
            continue
        lo, hi = ref[year]
        pad = tolerance + (hi * rel_tolerance)
        lo, hi = lo - pad, hi + pad
        px_low, px_high = float(b["low"]), float(b["high"])
        n += 1
        yr = year
        if yr not in checked:
            checked.append(yr)
        if px_low < lo or px_high > hi:
            # Report the extreme that actually breached, not always the low.
            # Reporting b['low'] for a bar that breached on the high made a
            # real output look impossible: it printed 4534.80 next to a
            # 4549.81 ceiling, i.e. a "violation" that visibly was not one.
            breach = px_high if px_high > hi else px_low
            violations.append((t.strftime("%Y-%m-%d %H:%M"), lo, hi, breach))
    return ReferenceCheck(sorted(checked), n, violations, sorted(uncovered))
