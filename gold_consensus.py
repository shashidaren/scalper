#!/usr/bin/env python3
"""Read-only **Gold Consensus** for the dashboard's `/gold/consensus` tab.

Three evidence families — trend, momentum and price structure — are each
evaluated on **definitely closed** candles of four timeframes (1m fast timing,
5m main context, 15m/1h higher-timeframe context) and combined into one
descriptive per-timeframe outcome. The timeframes are then *compared*, never
majority-counted: a 1m read cannot overrule 5m/15m/1h.

What this module is not
-----------------------
* Not a signal, strategy gate, probability or evidence of edge. It describes
  what closed candles already printed. Nothing here feeds the engine.
* Not a data source. It imports no config, MT5/RPyC, logger or engine module,
  performs no network or file I/O, and never fetches a price. The candles come
  from the active `/gold` path: `dashboard.gold_consensus_context()` injects the
  same read-only `_ReadOnlyMT5GoldFeed` for `config.SYMBOL` into
  `gold_view.build(include_bars=True)`. Yahoo, public spot quotes, local
  fixtures and other symbols are never consulted; a view whose `source_mode`
  is not `mt5` is rejected fail-closed. The standalone `gold_view.build()`
  Yahoo diagnostic is untouched.
* Not an order path. No account/position read, no order call, no
  `TRADING_MODE` or execution setting is touched.

Rules (fixed in source before any live read; none is tuned on inspected data)
------------------------------------------------------------------------------
1. **Closed candles only.** A candle counts once its window has ended plus a
   5 s grace. A forming candle is reported (`forming_bar`) and excluded; a
   series whose newest closed candle is older than the stale limit gets no
   vote (labelled **stale**); invalid or future-dated candles are excluded and
   labelled; a non-monotonic series is rejected.
2. **1m reuses the existing M1 verification.** The 1m vote exists only when
   `gold_view.check_1m_feed()` passed for the same build (`minute.feed_ok`),
   and it inherits that block's stale flag. Nothing is relaxed here.
3. **One vote per family per timeframe.** A family may look at several
   correlated indicators but emits at most one of bullish / bearish / neutral.
   It abstains (`insufficient`) when it lacks `FAMILY_MIN_CLOSED_BARS` closed
   candles.
   * trend — close vs EMA(20), EMA(20) vs EMA(50), EMA(20) 5-candle slope (dead
     band 0.1 × ATR): ≥ 2 of 3 agree → that direction.
   * momentum — RSI(14) ≥ 55 / ≤ 45 and the 5-candle change ≥ 0.5 / ≤ −0.5 ATR:
     both must agree.
   * structure — close in the upper/lower third of the 20-candle range and a
     higher-high+higher-low / lower-high+lower-low swing over the last 5 vs the
     prior 5 candles: both must agree.
4. **Equal family weights; two independent families needed.** Per timeframe:
   ≥ 2 bullish votes → BULLISH, ≥ 2 bearish → BEARISH, bullish *and* bearish
   votes → MIXED / NO CONSENSUS, otherwise MIXED / NO CONSENSUS (no pair
   agrees). Fewer than two families able to evaluate → INSUFFICIENT DATA.
5. **Volatility and data quality add caution labels only.** An expanding or
   compressed ATR regime, a forming candle, stale or invalid data, a failed 1m
   verification — each is a label. None adds or removes a vote.
6. **Cross-timeframe is a comparison, not a count.** 5m is the main context;
   15m and 1h either agree with it, conflict with it, or have no direction.
   1m is reported separately as fast timing and never changes the picture.
   Any count shown ("2 of 3 context timeframes") is descriptive.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

import btc_view as _indicators   # shared pure-Python EMA / RSI / ATR
import gold_view as _gold        # the active Gold candle path and its M1 gate

# --- timeframes ----------------------------------------------------------- #
TF_ORDER = ("1m", "5m", "15m", "1h")
TF_LABELS = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1h"}
TF_ROLES = {
    "1m": "Fast timing",
    "5m": "Main context",
    "15m": "Higher-timeframe context",
    "1h": "Higher-timeframe context",
}
BAR_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}
PRIMARY_TF = "5m"
FAST_TF = "1m"
CONTEXT_TFS = ("5m", "15m", "1h")      # compared with each other; 1m is not counted
HIGHER_TFS = ("15m", "1h")

# --- evidence families ---------------------------------------------------- #
FAMILY_ORDER = ("trend", "momentum", "structure")
FAMILY_LABELS = {"trend": "Trend", "momentum": "Momentum",
                 "structure": "Price structure"}
# Equal weights on purpose: no family is allowed to dominate another.
FAMILY_WEIGHTS = {"trend": 1.0, "momentum": 1.0, "structure": 1.0}
FAMILY_MIN_CLOSED_BARS = {"trend": 50, "momentum": 20, "structure": 30}
MIN_AGREEING_FAMILIES = 2

EMA_FAST = 20
EMA_SLOW = 50
SLOPE_BARS = 5
SLOPE_DEAD_BAND_ATR = 0.10       # EMA(20) 5-candle slope smaller than this × ATR is flat
RSI_PERIOD = 14
RSI_BULL_AT = 55.0
RSI_BEAR_AT = 45.0
ROC_BARS = 5
ROC_MIN_ATR = 0.5                # 5-candle change must exceed this many ATR(14)
STRUCTURE_WINDOW = 20
RANGE_UPPER_THIRD = 0.67
RANGE_LOWER_THIRD = 0.33
SWING_BARS = 5
ATR_PERIOD = 14
VOL_LOOKBACK = 50
VOL_EXPANDING_AT = 1.25          # same fixed thresholds as btc_view's regime label
VOL_COMPRESSED_AT = 0.78

FAMILY_RULES = {
    "trend": ("Close vs EMA(20), EMA(20) vs EMA(50) and the EMA(20) 5-candle slope "
              f"(flat inside ±{SLOPE_DEAD_BAND_ATR:g} × ATR). Two of three must agree "
              f"for one vote; needs ≥ {FAMILY_MIN_CLOSED_BARS['trend']} closed candles."),
    "momentum": (f"RSI(14) ≥ {RSI_BULL_AT:g} / ≤ {RSI_BEAR_AT:g} and the 5-candle change "
                 f"≥ +{ROC_MIN_ATR:g} / ≤ −{ROC_MIN_ATR:g} × ATR(14). Both must agree for "
                 f"one vote; needs ≥ {FAMILY_MIN_CLOSED_BARS['momentum']} closed candles."),
    "structure": (f"Close in the upper/lower third of the {STRUCTURE_WINDOW}-candle range "
                  f"and a higher-high + higher-low (or lower-high + lower-low) swing of the "
                  f"last {SWING_BARS} closed candles against the {SWING_BARS} before them. "
                  f"Both must agree for one vote; needs ≥ "
                  f"{FAMILY_MIN_CLOSED_BARS['structure']} closed candles."),
}
FAMILY_INDICATORS = {
    "trend": ["Close vs EMA(20)", "EMA(20) vs EMA(50)", "EMA(20) 5-candle slope"],
    "momentum": ["RSI(14)", "5-candle change in ATR(14)"],
    "structure": [f"{STRUCTURE_WINDOW}-candle range position",
                  f"{SWING_BARS}-candle swing (HH/HL vs LH/LL)"],
}

# --- candle state --------------------------------------------------------- #
CLOSED_GRACE_SECONDS = 5                    # a window must have ended this long ago
FUTURE_TOLERANCE_SECONDS = 60               # further ahead than this = clock/series problem
# 1m keeps the Gold page's existing stale label so both tabs agree; the
# higher timeframes use six candles of their own size.
STALE_AFTER_SECONDS = {
    "1m": int(_gold.STALE_AFTER_MINUTES) * 60,
    "5m": 6 * BAR_SECONDS["5m"],
    "15m": 6 * BAR_SECONDS["15m"],
    "1h": 6 * BAR_SECONDS["1h"],
}

OUTCOME_BULLISH = "BULLISH"
OUTCOME_BEARISH = "BEARISH"
OUTCOME_NO_CONSENSUS = "MIXED / NO CONSENSUS"
OUTCOME_INSUFFICIENT = "INSUFFICIENT DATA"
DIRECTIONAL_OUTCOMES = (OUTCOME_BULLISH, OUTCOME_BEARISH)

VOTE_BULL = "bullish"
VOTE_BEAR = "bearish"
VOTE_NEUTRAL = "neutral"
VOTE_ABSTAIN = "insufficient"

PICTURE_ALIGNED = "ALIGNED"
PICTURE_CONFLICT = "CONFLICT"
PICTURE_SINGLE = "SINGLE TIMEFRAME"
PICTURE_NO_DIRECTION = "NO DIRECTION"
PICTURE_INSUFFICIENT = "INSUFFICIENT DATA"

DISCLAIMER = ("Descriptive read of closed candles only — not a trade signal, not a "
              "probability, not evidence of edge, and not an instruction to buy or sell. "
              "No order, strategy gate or engine input reads this page.")
NO_FALLBACK_NOTE = ("Configured-symbol MT5 broker candles only (config.SYMBOL). No Yahoo, "
                    "public spot quote, local fixture or other symbol is substituted; "
                    "missing or unverifiable data is reported as such, never invented.")
WEIGHTS_NOTE = ("Family weights are equal (trend 1, momentum 1, structure 1). A "
                "directional outcome needs at least two independent families to agree; "
                "volatility and data-quality labels never add a vote.")
TIMEFRAME_NOTE = ("Timeframes are compared, not counted: 5m is the main context, 15m and 1h "
                  "are higher-timeframe context, 1m is fast timing only. A 1m result never "
                  "overrides 5m/15m/1h. Any 'n of m' figure is a descriptive count, not a "
                  "probability.")

RULES = [
    "Votes use definitely closed candles only; a forming candle is shown and excluded, "
    "stale/invalid data gets no vote.",
    "1m reuses the Gold page's M1 verification (bar count, span, alignment, duplicates, "
    "clock, M1-vs-M5 close); a failed check withholds the 1m vote with the reason.",
    "Each family casts at most one vote per timeframe, however many of its indicators agree.",
    "Per timeframe: two or more bullish votes → BULLISH; two or more bearish → BEARISH; "
    "votes in both directions, or no pair agreeing → MIXED / NO CONSENSUS; fewer than two "
    "families able to evaluate → INSUFFICIENT DATA.",
    "Volatility and data-quality observations add caution labels only; they never add or "
    "remove a bullish or bearish vote.",
    "Cross-timeframe agreement or conflict is stated explicitly against the 5m context; "
    "timeframes are never summed into a majority and 1m never overrules a higher timeframe.",
]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _utc_now(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    return current.replace(tzinfo=timezone.utc) if current.tzinfo is None else current


def _parse_utc(text) -> datetime | None:
    """Bar stamps are UTC 'YYYY-MM-DD HH:MM' strings (never local time)."""
    try:
        return _gold._parse_utc(text)  # noqa: SLF001 — the Gold path's canonical parser
    except Exception:                                   # noqa: BLE001
        return None


def _fmt_utc(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _r(value, digits: int = 2):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, digits) if math.isfinite(number) else None


def _valid_bar(bar) -> bool:
    try:
        opened, high, low, close = (float(bar[k]) for k in ("open", "high", "low", "close"))
    except (KeyError, TypeError, ValueError):
        return False
    if not all(math.isfinite(x) and x > 0 for x in (opened, high, low, close)):
        return False
    return high >= max(opened, close) and low <= min(opened, close)


def _closes(bars) -> list[float]:
    return [float(b["close"]) for b in bars]


def _outcome_code(outcome: str) -> str:
    return {OUTCOME_BULLISH: "bullish", OUTCOME_BEARISH: "bearish",
            OUTCOME_NO_CONSENSUS: "no_consensus",
            OUTCOME_INSUFFICIENT: "insufficient"}.get(outcome, "insufficient")


def _direction_word(outcome: str | None) -> str | None:
    if outcome == OUTCOME_BULLISH:
        return "bullish"
    if outcome == OUTCOME_BEARISH:
        return "bearish"
    return None


# --------------------------------------------------------------------------- #
# candle state: closed vs forming vs invalid, staleness
# --------------------------------------------------------------------------- #
def split_candles(bars, tf: str, *, now: datetime | None = None) -> dict:
    """Separate definitely-closed candles from forming/invalid ones.

    Returns a dict with `closed` (chronological `(stamp, bar)` tuples),
    `forming`, `invalid`, `future`, `monotonic`, `last_closed_time`,
    `last_closed_close`, `age_seconds`, `stale`, `stale_after_seconds` and
    `gaps` (adjacent closed candles further apart than 3 × the timeframe).
    Nothing is repaired or interpolated: a candle either qualifies or is
    reported as excluded.
    """
    seconds = int(BAR_SECONDS[tf])
    current = _utc_now(now).timestamp()
    closed: list[tuple[float, dict]] = []
    forming: list[dict] = []
    invalid: list[dict] = []
    future: list[dict] = []
    for bar in bars or []:
        bar = bar if isinstance(bar, dict) else {}
        dt = _parse_utc(bar.get("time"))
        if dt is None or not _valid_bar(bar):
            invalid.append(bar)
            continue
        stamp = dt.timestamp()
        if stamp > current + FUTURE_TOLERANCE_SECONDS:
            future.append(bar)
            continue
        if current >= stamp + seconds + CLOSED_GRACE_SECONDS:
            closed.append((stamp, bar))
        else:
            forming.append(bar)
    closed.sort(key=lambda item: item[0])
    forming.sort(key=lambda b: (_parse_utc(b.get("time")) or
                               datetime.min.replace(tzinfo=timezone.utc)).timestamp())
    monotonic = all(closed[i][0] > closed[i - 1][0] for i in range(1, len(closed)))
    gaps = sum(1 for i in range(1, len(closed))
               if closed[i][0] - closed[i - 1][0] > 3 * seconds)
    last_stamp = closed[-1][0] if closed else None
    last_close_time = (last_stamp + seconds) if last_stamp is not None else None
    age_seconds = (current - last_close_time) if last_close_time is not None else None
    stale_after = int(STALE_AFTER_SECONDS[tf])
    stale = age_seconds is None or age_seconds > stale_after
    return {
        "closed": [bar for _, bar in closed],
        "forming": forming,
        "invalid": invalid,
        "future": future,
        "monotonic": monotonic,
        "gaps": gaps,
        "last_closed_time": _fmt_utc(last_stamp) if last_stamp is not None else None,
        "last_closed_close": float(closed[-1][1]["close"]) if closed else None,
        "last_closed_closes_at": _fmt_utc(last_close_time) if last_close_time is not None else None,
        "age_seconds": None if age_seconds is None else round(age_seconds, 1),
        "stale": stale,
        "stale_after_seconds": stale_after,
    }


# --------------------------------------------------------------------------- #
# evidence families — one vote each
# --------------------------------------------------------------------------- #
def _abstain(family: str, reason: str) -> dict:
    return {"family": family, "label": FAMILY_LABELS[family], "vote": VOTE_ABSTAIN,
            "weight": FAMILY_WEIGHTS[family], "reason": reason, "checks": [],
            "indicators": {}}


def family_trend(closed) -> dict:
    """One trend vote from EMA structure on closed closes."""
    need = FAMILY_MIN_CLOSED_BARS["trend"]
    closes = _closes(closed)
    if len(closes) < need:
        return _abstain("trend", f"needs ≥ {need} closed candles for EMA({EMA_SLOW}); "
                                 f"{len(closes)} available")
    ema_fast_all = _indicators.ema_series(closes, EMA_FAST)
    ema_slow_all = _indicators.ema_series(closes, EMA_SLOW)
    atr = _indicators.atr_series(closed, ATR_PERIOD)[-1]
    price = closes[-1]
    ema_fast, ema_slow = ema_fast_all[-1], ema_slow_all[-1]
    slope_abs = ema_fast_all[-1] - ema_fast_all[-1 - SLOPE_BARS]
    # Equality is flat, never "bearish because not above": a few basis points
    # of tolerance absorbs float noise in the EMA recursion.
    flat_band = max(abs(price) * 1e-6, 1e-9)
    dead_band = max((atr or 0.0) * SLOPE_DEAD_BAND_ATR, flat_band)
    slope_state = 1 if slope_abs > dead_band else (-1 if slope_abs < -dead_band else 0)
    fast_state = 1 if price > ema_fast + flat_band else (-1 if price < ema_fast - flat_band else 0)
    stack_state = (1 if ema_fast > ema_slow + flat_band
                   else -1 if ema_fast < ema_slow - flat_band else 0)
    checks = [
        {"label": "Close vs EMA(20)", "state": fast_state,
         "detail": f"{price:.2f} {'>' if fast_state > 0 else '<' if fast_state < 0 else '='} {ema_fast:.2f}"},
        {"label": "EMA(20) vs EMA(50)", "state": stack_state,
         "detail": f"{ema_fast:.2f} {'>' if stack_state > 0 else '<' if stack_state < 0 else '='} {ema_slow:.2f}"},
        {"label": "EMA(20) 5-candle slope", "state": slope_state,
         "detail": f"{slope_abs:+.2f} ({'rising' if slope_state > 0 else 'falling' if slope_state < 0 else 'flat'})"},
    ]
    total = sum(check["state"] for check in checks)
    vote = (VOTE_BULL if total >= 2 else VOTE_BEAR if total <= -2 else VOTE_NEUTRAL)
    agreeing = {1: "bullish", -1: "bearish", 0: "flat"}
    reason = ("; ".join(f"{check['label']} {agreeing[check['state']]}" for check in checks)
              + (" → one bullish trend vote" if vote == VOTE_BULL
                 else " → one bearish trend vote" if vote == VOTE_BEAR
                 else " → no trend vote (fewer than two agree)"))
    return {"family": "trend", "label": FAMILY_LABELS["trend"], "vote": vote,
            "weight": FAMILY_WEIGHTS["trend"], "reason": reason,
            "checks": [{**check, "state": agreeing[check["state"]]} for check in checks],
            "indicators": {"close": _r(price), "ema20": _r(ema_fast), "ema50": _r(ema_slow),
                           "ema20_slope": _r(slope_abs), "atr14": _r(atr)}}


def family_momentum(closed) -> dict:
    """One momentum vote: RSI(14) and the 5-candle change (in ATR) must agree."""
    need = FAMILY_MIN_CLOSED_BARS["momentum"]
    closes = _closes(closed)
    if len(closes) < need:
        return _abstain("momentum", f"needs ≥ {need} closed candles for RSI({RSI_PERIOD}) "
                                    f"and ATR({ATR_PERIOD}); {len(closes)} available")
    rsi = _indicators.rsi_series(closes, RSI_PERIOD)[-1]
    atr = _indicators.atr_series(closed, ATR_PERIOD)[-1]
    if rsi is None or atr is None or atr <= 0:
        return _abstain("momentum", "RSI(14) or ATR(14) is undefined on the closed candles")
    rsi_state = 1 if rsi >= RSI_BULL_AT else (-1 if rsi <= RSI_BEAR_AT else 0)
    change = closes[-1] - closes[-1 - ROC_BARS]
    roc = change / atr
    roc_state = 1 if roc >= ROC_MIN_ATR else (-1 if roc <= -ROC_MIN_ATR else 0)
    words = {1: "bullish", -1: "bearish", 0: "neutral"}
    checks = [
        {"label": "RSI(14)", "state": rsi_state,
         "detail": f"{rsi:.1f} ({words[rsi_state]}: bull ≥ {RSI_BULL_AT:g}, bear ≤ {RSI_BEAR_AT:g})"},
        {"label": f"{ROC_BARS}-candle change / ATR(14)", "state": roc_state,
         "detail": f"{change:+.2f} = {roc:+.2f} × ATR (bull ≥ +{ROC_MIN_ATR:g}, bear ≤ −{ROC_MIN_ATR:g})"},
    ]
    if rsi_state == roc_state and rsi_state != 0:
        vote = VOTE_BULL if rsi_state > 0 else VOTE_BEAR
        reason = f"RSI and the {ROC_BARS}-candle push agree {words[rsi_state]} → one {words[rsi_state]} momentum vote"
    elif rsi_state == 0 and roc_state == 0:
        vote = VOTE_NEUTRAL
        reason = "RSI is in its neutral band and the push is inside 0.5 ATR → no momentum vote"
    else:
        vote = VOTE_NEUTRAL
        reason = (f"RSI reads {words[rsi_state]} but the {ROC_BARS}-candle push reads "
                  f"{words[roc_state]} → the two disagree, no momentum vote")
    return {"family": "momentum", "label": FAMILY_LABELS["momentum"], "vote": vote,
            "weight": FAMILY_WEIGHTS["momentum"], "reason": reason,
            "checks": [{**check, "state": words[check["state"]]} for check in checks],
            "indicators": {"rsi14": _r(rsi, 1), "atr14": _r(atr),
                           f"change_{ROC_BARS}_bars": _r(change), "change_atr": _r(roc)}}


def family_structure(closed) -> dict:
    """One price-structure vote: range position and swing (HH/HL vs LH/LL)."""
    need = FAMILY_MIN_CLOSED_BARS["structure"]
    if len(closed) < need:
        return _abstain("structure", f"needs ≥ {need} closed candles for the "
                                     f"{STRUCTURE_WINDOW}-candle range and the swing; "
                                     f"{len(closed)} available")
    window = closed[-STRUCTURE_WINDOW:]
    price = float(closed[-1]["close"])
    high = max(float(b["high"]) for b in window)
    low = min(float(b["low"]) for b in window)
    span = high - low
    position = ((price - low) / span) if span > 0 else 0.5
    pos_state = (1 if position >= RANGE_UPPER_THIRD
                 else -1 if position <= RANGE_LOWER_THIRD else 0)
    recent = closed[-SWING_BARS:]
    prior = closed[-2 * SWING_BARS:-SWING_BARS]
    recent_high, recent_low = max(float(b["high"]) for b in recent), min(float(b["low"]) for b in recent)
    prior_high, prior_low = max(float(b["high"]) for b in prior), min(float(b["low"]) for b in prior)
    hh_ll = recent_high > prior_high and recent_low > prior_low
    lh_ll = recent_high < prior_high and recent_low < prior_low
    swing_state = 1 if hh_ll else (-1 if lh_ll else 0)
    words = {1: "bullish", -1: "bearish", 0: "neutral"}
    checks = [
        {"label": f"{STRUCTURE_WINDOW}-candle range position", "state": pos_state,
         "detail": f"{position * 100:.0f}% of {low:.2f}–{high:.2f} "
                   f"(bull ≥ {RANGE_UPPER_THIRD * 100:.0f}%, bear ≤ {RANGE_LOWER_THIRD * 100:.0f}%)"},
        {"label": f"{SWING_BARS}-candle swing vs prior {SWING_BARS}", "state": swing_state,
         "detail": ("higher high + higher low" if swing_state > 0 else
                    "lower high + lower low" if swing_state < 0 else "no clean HH/HL or LH/LL")},
    ]
    if pos_state == swing_state and pos_state != 0:
        vote = VOTE_BULL if pos_state > 0 else VOTE_BEAR
        reason = f"Range position and swing both read {words[pos_state]} → one {words[pos_state]} structure vote"
    else:
        vote = VOTE_NEUTRAL
        reason = (f"Range position reads {words[pos_state]} and the swing reads "
                  f"{words[swing_state]} → no structure vote")
    return {"family": "structure", "label": FAMILY_LABELS["structure"], "vote": vote,
            "weight": FAMILY_WEIGHTS["structure"], "reason": reason,
            "checks": [{**check, "state": words[check["state"]]} for check in checks],
            "indicators": {"close": _r(price), "range_high": _r(high), "range_low": _r(low),
                           "range_pos_pct": round(position * 100.0, 1),
                           "swing": "HH/HL" if swing_state > 0 else "LH/LL" if swing_state < 0 else "mixed"}}


FAMILY_FUNCS = {"trend": family_trend, "momentum": family_momentum,
                "structure": family_structure}


def evaluate_families(closed) -> list[dict]:
    """Evaluate the three families independently on the same closed candles."""
    return [FAMILY_FUNCS[family](closed) for family in FAMILY_ORDER]


def combine_votes(families) -> tuple[str, str, dict]:
    """Per-timeframe outcome from the families' votes (equal weights).

    Returns `(outcome, reason, tally)`; `tally` counts families, never the
    indicators inside them. Cautions never enter this function.
    """
    tally = {VOTE_BULL: 0, VOTE_BEAR: 0, VOTE_NEUTRAL: 0, VOTE_ABSTAIN: 0}
    for family in families:
        tally[family["vote"]] = tally.get(family["vote"], 0) + 1
    evaluated = tally[VOTE_BULL] + tally[VOTE_BEAR] + tally[VOTE_NEUTRAL]
    names = {VOTE_BULL: "bullish", VOTE_BEAR: "bearish", VOTE_NEUTRAL: "no vote",
             VOTE_ABSTAIN: "abstain"}
    if evaluated < MIN_AGREEING_FAMILIES:
        missing = [f["label"] for f in families if f["vote"] == VOTE_ABSTAIN]
        return (OUTCOME_INSUFFICIENT,
                f"Only {evaluated} of {len(FAMILY_ORDER)} families could evaluate "
                f"({', '.join(missing)} lack enough closed candles); two are required.",
                tally)
    bulls = [f["label"] for f in families if f["vote"] == VOTE_BULL]
    bears = [f["label"] for f in families if f["vote"] == VOTE_BEAR]
    if tally[VOTE_BULL] >= MIN_AGREEING_FAMILIES:
        others = [f"{f['label']} ({names[f['vote']]})" for f in families if f["vote"] != VOTE_BULL]
        return (OUTCOME_BULLISH,
                f"{' and '.join(bulls)} vote bullish" + (f"; {', '.join(others)}" if others else "")
                + " → two independent families agree", tally)
    if tally[VOTE_BEAR] >= MIN_AGREEING_FAMILIES:
        others = [f"{f['label']} ({names[f['vote']]})" for f in families if f["vote"] != VOTE_BEAR]
        return (OUTCOME_BEARISH,
                f"{' and '.join(bears)} vote bearish" + (f"; {', '.join(others)}" if others else "")
                + " → two independent families agree", tally)
    if bulls and bears:
        return (OUTCOME_NO_CONSENSUS,
                f"Families conflict: {', '.join(bulls)} bullish vs {', '.join(bears)} bearish",
                tally)
    if bulls or bears:
        lone = bulls or bears
        return (OUTCOME_NO_CONSENSUS,
                f"Only {', '.join(lone)} votes {names[VOTE_BULL] if bulls else names[VOTE_BEAR]}; "
                f"no second family agrees", tally)
    return OUTCOME_NO_CONSENSUS, "No family casts a directional vote", tally


def volatility_caution(tf: str, closed) -> dict | None:
    """ATR(14) vs its trailing mean on closed candles — a label, never a vote."""
    atr_all = _indicators.atr_series(closed, ATR_PERIOD)
    valid = [v for v in atr_all if v is not None and v > 0]
    if len(valid) < 20:
        return None
    current = valid[-1]
    window = valid[-VOL_LOOKBACK:]
    average = sum(window) / len(window)
    if average <= 0:
        return None
    ratio = current / average
    if ratio >= VOL_EXPANDING_AT:
        label, detail = "Volatility expanding", "wider candles and more noise"
    elif ratio <= VOL_COMPRESSED_AT:
        label, detail = "Volatility compressed", "tight range; moves can be abrupt when it releases"
    else:
        return None
    return {"kind": "volatility", "tf": tf, "label": f"{label} ({tf})",
            "detail": (f"ATR(14) {current:.2f} is {ratio:.2f}× its trailing "
                       f"{len(window)}-candle mean on {tf} — {detail}. "
                       f"Caution label only; it adds no vote."),
            "ratio": _r(ratio), "atr14": _r(current)}


# --------------------------------------------------------------------------- #
# per-timeframe result
# --------------------------------------------------------------------------- #
def timeframe_result(tf: str, bars, *, now: datetime | None = None,
                     minute_block: dict | None = None, source: str | None = None,
                     error: str | None = None) -> dict:
    """Evaluate one timeframe fail-closed and return its labelled result."""
    base = {"tf": tf, "label": TF_LABELS[tf], "role": TF_ROLES[tf],
            "bar_seconds": BAR_SECONDS[tf], "source": source, "error": error}
    if error and not bars:
        return {**base, "status": "unavailable", "outcome": OUTCOME_INSUFFICIENT,
                "outcome_code": "insufficient", "reason": error,
                "votes": {VOTE_BULL: 0, VOTE_BEAR: 0, VOTE_NEUTRAL: 0, VOTE_ABSTAIN: 3},
                "families": [_abstain(f, "no candle history for this timeframe")
                             for f in FAMILY_ORDER],
                "candles": None, "feed_check": None}

    state = split_candles(bars, tf, now=now)
    candles = {
        "total": len(bars or []),
        "closed": len(state["closed"]),
        "forming": len(state["forming"]),
        "invalid": len(state["invalid"]),
        "future": len(state["future"]),
        "monotonic": state["monotonic"],
        "gaps": state["gaps"],
        "last_closed_time": state["last_closed_time"],
        "last_closed_closes_at": state["last_closed_closes_at"],
        "last_closed_close": _r(state["last_closed_close"]),
        "forming_bar": ({k: v for k, v in state["forming"][-1].items()
                         if k in ("time", "open", "high", "low", "close", "incomplete", "bucket_end")}
                        if state["forming"] else None),
        "stale": state["stale"],
        "age_seconds": state["age_seconds"],
        "stale_after_seconds": state["stale_after_seconds"],
        "closed_grace_seconds": CLOSED_GRACE_SECONDS,
    }

    # 1m reuses the Gold page's M1 verification; it is never relaxed here.
    feed_check = None
    feed_error = None
    feed_stale = False
    if tf == FAST_TF:
        minute_block = minute_block or {}
        feed_check = minute_block.get("feed_check")
        if not minute_block.get("available") or not minute_block.get("feed_ok"):
            feed_error = (minute_block.get("feed_error")
                          or "the 1m feed did not pass the Gold page's M1 verification")
        else:
            # The Gold page's stale flag is authoritative for 1m as well.
            feed_stale = bool(minute_block.get("stale"))

    def result(status, outcome, reason, families=None, votes=None, closed=None):
        families = families if families is not None else [
            _abstain(f, reason) for f in FAMILY_ORDER]
        tally = votes or {VOTE_BULL: 0, VOTE_BEAR: 0, VOTE_NEUTRAL: 0, VOTE_ABSTAIN: 3}
        candles_out = dict(candles)
        if closed:
            candles_out["_closed_bars"] = closed   # internal: volatility label only
        return {**base, "status": status, "outcome": outcome,
                "outcome_code": _outcome_code(outcome), "reason": reason,
                "votes": tally, "families": families, "candles": candles_out,
                "feed_check": feed_check}

    if state["future"]:
        return result("invalid", OUTCOME_INSUFFICIENT,
                      f"{len(state['future'])} candle(s) are dated ahead of this host's clock; "
                      "timestamps disagree with the series and no vote is taken")
    if feed_error:
        return result("insufficient", OUTCOME_INSUFFICIENT,
                      f"1m feed verification failed: {feed_error}")
    if not state["monotonic"]:
        return result("invalid", OUTCOME_INSUFFICIENT,
                      "closed candle timestamps are not strictly increasing (duplicates or "
                      "out-of-order stamps); no vote is taken")
    if not state["closed"]:
        return result("insufficient", OUTCOME_INSUFFICIENT,
                      "no definitely closed candle is available yet (every candle is still forming)")
    if state["stale"] or feed_stale:
        after = state["stale_after_seconds"]
        return result("stale", OUTCOME_INSUFFICIENT,
                      f"stale: the newest closed {tf} candle ended at "
                      f"{state['last_closed_closes_at']} UTC"
                      + (f", more than {after // 60} min ago" if state["stale"] else
                         " (the Gold page's M1 block is flagged stale)")
                      + "; no vote is taken")

    families = evaluate_families(state["closed"])
    outcome, reason, tally = combine_votes(families)
    return result("ok", outcome, reason, families, tally, closed=state["closed"])


# --------------------------------------------------------------------------- #
# cross-timeframe comparison (never a majority count)
# --------------------------------------------------------------------------- #
def _relation(primary: str | None, other: str | None) -> str:
    if other == OUTCOME_INSUFFICIENT:
        return "insufficient"
    if primary not in DIRECTIONAL_OUTCOMES or other not in DIRECTIONAL_OUTCOMES:
        return "neutral"
    return "agrees" if other == primary else "conflicts"


def cross_timeframe(by_tf: dict) -> dict:
    """Describe agreement/conflict of 15m/1h (and 1m) against the 5m context."""
    primary = by_tf.get(PRIMARY_TF) or {}
    primary_outcome = primary.get("outcome")
    primary_dir = _direction_word(primary_outcome)
    higher = []
    for tf in HIGHER_TFS:
        row = by_tf.get(tf) or {}
        outcome = row.get("outcome")
        higher.append({"tf": tf, "label": TF_LABELS[tf], "role": TF_ROLES[tf],
                       "outcome": outcome, "status": row.get("status"),
                       "relation": _relation(primary_outcome, outcome),
                       "direction": _direction_word(outcome), "reason": row.get("reason")})
    fast_row = by_tf.get(FAST_TF) or {}
    fast_outcome = fast_row.get("outcome")
    fast = {"tf": FAST_TF, "label": TF_LABELS[FAST_TF], "role": TF_ROLES[FAST_TF],
            "outcome": fast_outcome, "status": fast_row.get("status"),
            "direction": _direction_word(fast_outcome),
            "relation": _relation(primary_outcome, fast_outcome),
            "reason": fast_row.get("reason"),
            "note": "Fast timing only: a 1m read is reported against the 5m context and "
                    "never changes the picture below or overrides 15m/1h."}

    context_rows = [by_tf.get(tf) or {} for tf in CONTEXT_TFS]
    directional = [row for row in context_rows if row.get("outcome") in DIRECTIONAL_OUTCOMES]
    counts = {"bullish": sum(1 for r in directional if r.get("outcome") == OUTCOME_BULLISH),
              "bearish": sum(1 for r in directional if r.get("outcome") == OUTCOME_BEARISH)}
    evaluated = sum(1 for row in context_rows if row.get("outcome") != OUTCOME_INSUFFICIENT)

    if primary_outcome == OUTCOME_INSUFFICIENT or not primary:
        picture, direction = PICTURE_INSUFFICIENT, None
        description = ("The 5m main context has no usable closed-candle data, so no "
                       "cross-timeframe picture is drawn. " + (primary.get("reason") or ""))
    elif primary_dir is None:
        picture, direction = PICTURE_NO_DIRECTION, None
        reads = [f"{h['label']} {h['outcome'].lower()}" for h in higher
                 if h["outcome"] in DIRECTIONAL_OUTCOMES]
        description = (f"The 5m main context has no directional consensus "
                       f"({primary.get('reason')}). "
                       + (f"Higher timeframes read {', '.join(reads)} — context without a "
                          "primary direction, so nothing is aligned." if reads else
                          "Neither higher timeframe offers a direction to compare against."))
    else:
        direction = primary_dir
        conflicts = [h["label"] for h in higher if h["relation"] == "conflicts"]
        agrees = [h["label"] for h in higher if h["relation"] == "agrees"]
        if conflicts:
            picture = PICTURE_CONFLICT
            description = (f"Conflict: 5m is {direction} but {', '.join(conflicts)} read "
                           f"the other way" + (f" ({', '.join(agrees)} agree with 5m)" if agrees else "")
                           + ". Timeframes disagree; no cross-timeframe direction is claimed.")
        elif agrees:
            picture = PICTURE_ALIGNED
            description = (f"Aligned (descriptive): 5m is {direction} and {', '.join(agrees)} "
                           f"agree; no higher timeframe conflicts. This is agreement between "
                           "timeframes, not a probability or proof of edge.")
        else:
            picture = PICTURE_SINGLE
            description = (f"Single timeframe: 5m is {direction}, but neither 15m nor 1h has a "
                           "directional read to confirm or contradict it. No higher-timeframe "
                           "confirmation is claimed.")

    label = {"bullish": "bullish", "bearish": "bearish"}.get(direction or "", "")
    headline = {"ALIGNED": f"Aligned {label} across timeframes (descriptive)",
                "CONFLICT": f"Timeframe conflict — 5m {label} vs higher timeframe",
                "SINGLE TIMEFRAME": f"5m {label} without higher-timeframe confirmation",
                "NO DIRECTION": "No directional consensus on the 5m context",
                "INSUFFICIENT DATA": "Insufficient data for a cross-timeframe picture"}[picture]
    return {
        "primary_tf": PRIMARY_TF, "primary_label": TF_LABELS[PRIMARY_TF],
        "primary_outcome": primary_outcome, "primary_reason": primary.get("reason"),
        "higher": higher, "fast": fast, "context_tfs": list(CONTEXT_TFS),
        "picture": picture, "direction": direction, "headline": headline,
        "description": description,
        # Descriptive counts only — explicitly not a probability.
        "directional_count": counts, "context_evaluated": evaluated,
        "context_total": len(CONTEXT_TFS),
        "count_note": (f"{counts['bullish'] + counts['bearish']} of {len(CONTEXT_TFS)} context "
                       f"timeframes (5m/15m/1h) have a direction; this is a count, not a "
                       "probability and not a majority vote."),
        "note": TIMEFRAME_NOTE,
    }


def build_cautions(by_tf: dict) -> list[dict]:
    """Volatility and data-quality labels. Never a vote; never counted."""
    cautions = []
    for tf in TF_ORDER:
        row = by_tf.get(tf) or {}
        if not row:
            continue
        candles = row.get("candles") or {}
        if row.get("status") == "stale":
            cautions.append({"kind": "data", "tf": tf, "label": f"Stale {tf} candles",
                             "detail": row.get("reason")})
        elif row.get("status") in ("unavailable", "invalid", "insufficient"):
            cautions.append({"kind": "data", "tf": tf, "label": f"{tf} data {row.get('status')}",
                             "detail": row.get("reason")})
        if row.get("status") == "ok" and candles.get("forming"):
            bar = candles.get("forming_bar") or {}
            cautions.append({"kind": "data", "tf": tf,
                             "label": f"{tf}: forming candle excluded",
                             "detail": (f"the newest {tf} candle ({bar.get('time')} UTC) is still "
                                        "forming and is not used for any vote")})
        if row.get("status") == "ok" and candles.get("invalid"):
            cautions.append({"kind": "data", "tf": tf, "label": f"{tf}: invalid candles excluded",
                             "detail": f"{candles.get('invalid')} candle(s) failed OHLC validation and were dropped"})
        if row.get("status") == "ok" and candles.get("gaps"):
            cautions.append({"kind": "data", "tf": tf, "label": f"{tf}: gaps in closed candles",
                             "detail": f"{candles.get('gaps')} gap(s) longer than three candles "
                                       "(session break or missing history); indicators bridge them"})
        if row.get("status") == "ok" and row.get("families"):
            abstain = [f["label"] for f in row["families"] if f.get("vote") == VOTE_ABSTAIN]
            if abstain:
                cautions.append({"kind": "data", "tf": tf, "label": f"{tf}: family abstention",
                                 "detail": f"{', '.join(abstain)} could not evaluate on the closed candles"})
            closed = candles.get("_closed_bars")
            notice = volatility_caution(tf, closed) if closed else None
            if notice:
                cautions.append(notice)
    return cautions


# --------------------------------------------------------------------------- #
# assembly
# --------------------------------------------------------------------------- #
def from_bars(bars_by_tf: dict, *, symbol: str, source_mode: str,
              now: datetime | None = None, minute_block: dict | None = None,
              failed: list | None = None, source_descriptions: dict | None = None,
              display_symbol: str | None = None, source_label: str | None = None,
              data_description: str | None = None, time_basis: str | None = None,
              server_offset_seconds: int | None = None) -> dict:
    """Build the consensus payload from already-fetched candles (no I/O)."""
    current = _utc_now(now)
    errors = {str(item.get("tf")): item.get("error")
              for item in (failed or []) if isinstance(item, dict) and item.get("tf")}
    by_tf, results = {}, []
    for tf in TF_ORDER:
        bars = (bars_by_tf or {}).get(tf) or []
        results.append(timeframe_result(
            tf, bars, now=current, minute_block=minute_block if tf == FAST_TF else None,
            source=(source_descriptions or {}).get(tf) or source_label,
            error=errors.get(tf)))
    for row in results:
        by_tf[row["tf"]] = row
    cautions = build_cautions(by_tf)
    for row in results:
        if row.get("candles"):
            row["candles"].pop("_closed_bars", None)
    cross = cross_timeframe(by_tf)
    available = any(row["status"] == "ok" for row in results)
    return {
        "available": available,
        "module": "gold_consensus",
        "symbol": symbol,
        "display_symbol": display_symbol or f"Gold (MT5 broker {symbol})",
        "source_mode": source_mode,
        "source_label": source_label or f"MT5 broker OHLC candles ({symbol})",
        "data_description": data_description or f"configured MT5 broker symbol {symbol}",
        "config_key": "config.SYMBOL",
        "time_basis": time_basis or "not stated by the candle view",
        "server_offset_seconds": server_offset_seconds,
        "families": [{"key": key, "label": FAMILY_LABELS[key],
                      "weight": FAMILY_WEIGHTS[key],
                      "indicators": FAMILY_INDICATORS[key],
                      "rule": FAMILY_RULES[key],
                      "min_closed_bars": FAMILY_MIN_CLOSED_BARS[key]}
                     for key in FAMILY_ORDER],
        "rules": list(RULES),
        "weights_note": WEIGHTS_NOTE,
        "timeframe_note": TIMEFRAME_NOTE,
        "timeframes": [{"key": tf, "label": TF_LABELS[tf], "role": TF_ROLES[tf],
                        "bar_seconds": BAR_SECONDS[tf],
                        "stale_after_seconds": STALE_AFTER_SECONDS[tf]} for tf in TF_ORDER],
        "results": results,
        "by_tf": by_tf,
        "cross": cross,
        "headline": {"label": cross["headline"], "picture": cross["picture"],
                     "direction": cross["direction"],
                     "primary_tf": PRIMARY_TF},
        "cautions": cautions,
        "minute_check": ((minute_block or {}).get("feed_check") if minute_block else None),
        "disclaimer": DISCLAIMER,
        "no_fallback_note": NO_FALLBACK_NOTE,
        "failed": [item for item in (failed or [])
                   if isinstance(item, dict) and item.get("tf") in TF_ORDER],
        "generated_at": current.strftime("%Y-%m-%d %H:%M:%S UTC"),
    }


def build(view: dict | None, *, now: datetime | None = None) -> dict:
    """Build the consensus from one `gold_view.build()` result.

    Only the configured-symbol MT5 candle path is accepted: a view with any
    other `source_mode` is rejected fail-closed, and a missing `bars_by_tf`
    (the view was built without `include_bars=True`) yields no votes. This
    function never fetches anything itself.
    """
    view = view or {}
    symbol = str(view.get("symbol") or "GOLD")
    source_mode = str(view.get("source_mode") or "").lower()
    current = _utc_now(now)
    if source_mode != "mt5":
        return unavailable(
            symbol, source_mode or "unknown",
            reason=("Gold Consensus reads the configured-symbol MT5 candle path only; "
                    f"a '{source_mode or 'unknown'}' source is not accepted — no Yahoo, "
                    "public spot quote, local fixture or other symbol is substituted."),
            now=current, display_symbol=view.get("display_symbol"),
            time_basis=view.get("time_basis"),
            server_offset_seconds=view.get("server_offset_seconds"))
    bars_by_tf = view.get("bars_by_tf")
    if not isinstance(bars_by_tf, dict):
        return unavailable(
            symbol, source_mode,
            reason=("the Gold candle view carried no candle series for the consensus "
                    "(built without include_bars=True); no vote is invented"),
            now=current, display_symbol=view.get("display_symbol"),
            source_label=view.get("source_label"),
            data_description=view.get("data_description"), time_basis=view.get("time_basis"),
            server_offset_seconds=view.get("server_offset_seconds"))
    return from_bars(
        bars_by_tf, symbol=symbol, source_mode=source_mode, now=current,
        minute_block=view.get("minute") or {}, failed=view.get("failed") or [],
        source_descriptions={row.get("tf"): row.get("source_description")
                             for row in (view.get("rows") or []) if row.get("tf")},
        display_symbol=view.get("display_symbol"),
        source_label=view.get("source_label"),
        data_description=view.get("data_description"),
        time_basis=view.get("time_basis"),
        server_offset_seconds=view.get("server_offset_seconds"))


def unavailable(symbol: str, source_mode: str, *, reason: str,
                now: datetime | None = None, display_symbol: str | None = None,
                source_label: str | None = None, data_description: str | None = None,
                time_basis: str | None = None, server_offset_seconds: int | None = None) -> dict:
    """A fail-closed payload: every timeframe INSUFFICIENT DATA, no votes."""
    current = _utc_now(now)
    results = [timeframe_result(tf, [], now=current, error=reason) for tf in TF_ORDER]
    by_tf = {row["tf"]: row for row in results}
    return {
        "available": False,
        "module": "gold_consensus",
        "symbol": symbol,
        "display_symbol": display_symbol or f"Gold (MT5 broker {symbol})",
        "source_mode": source_mode,
        "source_label": source_label or f"MT5 broker OHLC candles ({symbol})",
        "data_description": data_description or f"configured MT5 broker symbol {symbol}",
        "config_key": "config.SYMBOL",
        "time_basis": time_basis or "not stated by the candle view",
        "server_offset_seconds": server_offset_seconds,
        "families": [{"key": key, "label": FAMILY_LABELS[key],
                      "weight": FAMILY_WEIGHTS[key],
                      "indicators": FAMILY_INDICATORS[key],
                      "rule": FAMILY_RULES[key],
                      "min_closed_bars": FAMILY_MIN_CLOSED_BARS[key]}
                     for key in FAMILY_ORDER],
        "rules": list(RULES),
        "weights_note": WEIGHTS_NOTE,
        "timeframe_note": TIMEFRAME_NOTE,
        "timeframes": [{"key": tf, "label": TF_LABELS[tf], "role": TF_ROLES[tf],
                        "bar_seconds": BAR_SECONDS[tf],
                        "stale_after_seconds": STALE_AFTER_SECONDS[tf]} for tf in TF_ORDER],
        "results": results,
        "by_tf": by_tf,
        "cross": cross_timeframe(by_tf),
        "headline": {"label": "Insufficient data for a cross-timeframe picture",
                     "picture": PICTURE_INSUFFICIENT, "direction": None,
                     "primary_tf": PRIMARY_TF},
        "cautions": [{"kind": "data", "tf": None, "label": "No usable candle history",
                      "detail": reason}],
        "minute_check": None,
        "reason": reason,
        "disclaimer": DISCLAIMER,
        "no_fallback_note": NO_FALLBACK_NOTE,
        "failed": [],
        "generated_at": current.strftime("%Y-%m-%d %H:%M:%S UTC"),
    }
