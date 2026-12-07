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

import hashlib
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

# --- volume / stop-run context (descriptive only) ------------------------- #
# Fixed, source-level rules. These describe the last closed candle's activity
# and location; they never add/remove a vote, a quality gate or an order.
VOLUME_LOOKBACK = 50             # prior closed candles for the volume baseline
VOLUME_SPIKE_Z = 2.0             # volume > mean + 2 * population stdev
VOLUME_CHANNEL_BARS = 20         # prior channel high/low (current bar excluded)
VOLUME_LEVEL_TOLERANCE_ATR = 0.25
VOLUME_MIN_CLOSED_BARS = VOLUME_LOOKBACK + 1
VOLUME_RULE = (
    f"Volume context: the last closed candle's volume is compared with the prior "
    f"{VOLUME_LOOKBACK} closed candles (spike = mean + {VOLUME_SPIKE_Z:g} population "
    f"stdev). The baseline is rolling, not time-of-day adjusted, so session opens "
    f"can read as abnormal. Location is measured against the prior "
    f"{VOLUME_CHANNEL_BARS}-bar channel with a {VOLUME_LEVEL_TOLERANCE_ATR:g}×ATR(14) "
    f"tolerance. An upthrust (high above the prior channel high, close back below) or "
    f"spring (low below the prior channel low, close back above) is a possible stop-run. "
    f"Closed candles only; the forming candle is never used."
)
VOLUME_CONTEXT_NOTE = (
    "Volume and stop-run observations are descriptive context only: they never "
    "add or remove a vote, a quality gate, a setup state or an order."
)
VOLUME_SOURCE_NOTE = (
    "Broker candle volume on spot/CFD feeds is a tick/quote-activity proxy, not "
    "centralized futures contract volume; it is specific to this feed and must be "
    "forward-tested before any rule is trusted."
)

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

# --- A+ Consensus Trade Setup card (read-only manual reference) ----------- #
# Fixed, source-level institutional Gold (XAUUSD) price-action rules for the
# top-of-page setup card on `/gold/consensus`. Never feeds any engine/order.
SETUP_SESSION_START_UTC = 7     # London Open (07:00 UTC)
SETUP_SESSION_END_UTC = 20      # NY Close before daily rollover (20:00 UTC)
SETUP_FRIDAY_CUTOFF_UTC = 20    # Friday 20:00 UTC weekend flat boundary
SETUP_VALID_BARS_5M = 6         # Setup validity window: 6 × 5m closed bars (30 min)
SETUP_SWING_BARS_5M = 10        # 10-candle 5m swing structure anchor
SETUP_SL_BUFFER_ATR = 0.25      # Structural stop buffer in 5m ATR(14)
SETUP_SL_MIN_ATR = 1.50         # Volatility stop floor (1.5× 5m ATR)
SETUP_SL_MAX_ATR = 2.20         # Volatility stop cap (2.2× 5m ATR)
SETUP_BE_TRIGGER_R = 1.5        # Move stop to breakeven at +1.5R (TP1)
SETUP_TP1_R = 1.5               # TP1 scale-out / breakeven lock (+1.5R)
SETUP_TP2_R = 2.5               # TP2 primary target (+2.5R)
SETUP_TP3_R = 3.5               # TP3 trend-runner target (+3.5R)
SETUP_MAX_STRETCH_ATR = 0.65    # Max distance from 5m EMA(20) before stalking limit dip
SETUP_RSI_OVERBOUGHT = 72.0     # Avoid buying stretched 5m impulse; wait for dip
SETUP_RSI_OVERSOLD = 28.0       # Avoid selling stretched 5m flush; wait for rally

SETUP_STATE_ACTIONABLE = "A+ SETUP READY"
SETUP_STATE_STALKING = "WAIT FOR ENTRY / PULLBACK"
SETUP_STATE_WAIT = "WAIT FOR GOOD CONDITIONS"
SETUP_STATE_UNAVAILABLE = "UNAVAILABLE"

SETUP_DISCLAIMER = (
    "Read-only reference setup derived from closed MT5 broker candles — not an "
    "automated order, not broker bid/ask, and not evidence of live edge. Wait "
    "patiently until every checklist gate is green, verify live broker spread "
    "and news independently, and never enter after the validity window expires."
)

# A level fingerprint is an identity, not a trading rule. It lets the page and
# Telegram tell whether two cards carry the same Entry/SL/TP geometry even
# though each is anchored to a different closed 5m candle.
SETUP_LEVEL_KEYS = ("side", "order_type", "entry", "stop_loss",
                    "tp1", "tp2", "tp3")


def _levels_fingerprint(plan: dict | None) -> str | None:
    """Short stable id for a plan's trade levels; ``None`` without a plan."""
    if not plan:
        return None
    raw = "|".join(str(plan.get(key)) for key in SETUP_LEVEL_KEYS)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _setup_identity(symbol: str, side: str | None, anchor: str | None,
                    plan: dict | None) -> dict:
    """Identify the setup (side + anchor) and its exact level revision."""
    if not side or not plan:
        return {"setup_id": None, "levels_id": None, "levels_as_of": anchor}
    safe_symbol = str(symbol or "GOLD").replace("|", "/")
    safe_anchor = str(anchor or "unknown").replace("|", "/")
    return {
        "setup_id": f"{safe_symbol}|{side}|{safe_anchor}",
        "levels_id": _levels_fingerprint(plan),
        "levels_as_of": anchor,
    }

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
def split_candles(bars, tf: str, *, now: datetime | None = None,
                  bar_seconds: int | None = None,
                  stale_after_seconds: int | None = None) -> dict:
    """Separate definitely-closed candles from forming/invalid ones.

    Returns a dict with `closed` (chronological `(stamp, bar)` tuples),
    `forming`, `invalid`, `future`, `monotonic`, `last_closed_time`,
    `last_closed_close`, `age_seconds`, `stale`, `stale_after_seconds` and
    `gaps` (adjacent closed candles further apart than 3 × the timeframe).
    Nothing is repaired or interpolated: a candle either qualifies or is
    reported as excluded.

    `bar_seconds` / `stale_after_seconds` default to this module's Gold
    timeframe maps. A sibling consensus with its own timeframe layout (the
    Bitcoin Consensus tab) passes its own fixed values and inherits these
    exact same closed/forming/invalid/stale rules — one state machine, two
    instruments; nothing here is relaxed when the caller supplies its own.
    """
    seconds = int(bar_seconds if bar_seconds is not None else BAR_SECONDS[tf])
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
    stale_after = int(stale_after_seconds if stale_after_seconds is not None
                      else STALE_AFTER_SECONDS[tf])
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
# volume / stop-run context — labels only, never a vote or gate
# --------------------------------------------------------------------------- #
def _volume_context_unavailable(tf: str, reason: str) -> dict:
    return {
        "tf": tf, "label": TF_LABELS[tf], "available": False,
        "status": "unavailable", "reason": reason, "bars": 0,
        "lookback": VOLUME_LOOKBACK, "channel_bars": VOLUME_CHANNEL_BARS,
        "threshold_z": VOLUME_SPIKE_Z,
        "tolerance_atr": VOLUME_LEVEL_TOLERANCE_ATR,
        "spike": False, "patterns": [], "pattern": None,
        "localization": None,
        "source_note": VOLUME_SOURCE_NOTE,
    }


def volume_context_for(tf: str, closed) -> dict:
    """Describe the last closed candle's volume and channel location.

    The baseline uses the prior ``VOLUME_LOOKBACK`` closed candles only, the
    channel uses the prior ``VOLUME_CHANNEL_BARS`` closed candles only, and the
    current candle is the last definitely closed one. Nothing here is
    predictive: it is a label for the A+ card and the JSON payload.
    """
    bars = list(closed or [])
    base = {
        "tf": tf, "label": TF_LABELS[tf], "available": False,
        "status": "unavailable", "reason": None, "bars": len(bars),
        "lookback": VOLUME_LOOKBACK, "channel_bars": VOLUME_CHANNEL_BARS,
        "threshold_z": VOLUME_SPIKE_Z,
        "tolerance_atr": VOLUME_LEVEL_TOLERANCE_ATR,
        "spike": False, "patterns": [], "pattern": None,
        "localization": None,
        "source_note": VOLUME_SOURCE_NOTE,
    }
    if not bars:
        return {**base, "reason": f"no definitely closed {tf} candles"}
    if len(bars) < VOLUME_MIN_CLOSED_BARS:
        return {**base, "status": "insufficient",
                "reason": (f"needs ≥ {VOLUME_MIN_CLOSED_BARS} closed {tf} candles for a "
                           f"{VOLUME_LOOKBACK}-bar volume baseline and a "
                           f"{VOLUME_CHANNEL_BARS}-bar channel; {len(bars)} available")}
    volumes = []
    for bar in bars:
        try:
            value = float(bar.get("volume") or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        volumes.append(value if math.isfinite(value) and value > 0 else 0.0)
    if not any(volumes):
        return {**base, "reason": f"the {tf} candle series carries no volume on this feed"}

    baseline = volumes[-VOLUME_LOOKBACK - 1:-1]
    last_volume = volumes[-1]
    mean = sum(baseline) / len(baseline)
    stdev = math.sqrt(sum((v - mean) ** 2 for v in baseline) / len(baseline))
    z = (last_volume - mean) / stdev if stdev > 0 else 0.0
    rvol = last_volume / mean if mean > 0 else None

    atr = _indicators.atr_series(bars, ATR_PERIOD)[-1]
    if atr is None or atr <= 0:
        return {**base, "status": "insufficient",
                "reason": f"ATR(14) is undefined on the closed {tf} candles"}
    channel = bars[-VOLUME_CHANNEL_BARS - 1:-1]
    channel_high = max(float(b["high"]) for b in channel)
    channel_low = min(float(b["low"]) for b in channel)
    last = bars[-1]
    high, low, close = float(last["high"]), float(last["low"]), float(last["close"])
    tolerance = VOLUME_LEVEL_TOLERANCE_ATR * atr
    at_high = high >= channel_high - tolerance
    at_low = low <= channel_low + tolerance

    patterns = []
    if high > channel_high and close < channel_high:
        patterns.append("upthrust")
    if low < channel_low and close > channel_low:
        patterns.append("spring")
    if close > channel_high:
        patterns.append("breakout")
    if close < channel_low:
        patterns.append("breakdown")
    if at_high and at_low:
        location = "both_extremes"
    elif at_high:
        location = "prior_swing_high"
    elif at_low:
        location = "prior_swing_low"
    else:
        location = "inside_range"

    spike = z >= VOLUME_SPIKE_Z
    status = "spike" if spike else ("elevated" if z >= 1.0 else "normal")
    if spike and "upthrust" in patterns:
        headline = "Volume spike + upthrust at the prior swing high — possible buy-stop run"
    elif spike and "spring" in patterns:
        headline = "Volume spike + spring at the prior swing low — possible sell-stop run"
    elif spike and "breakout" in patterns:
        headline = "Volume spike on a close above the prior channel high"
    elif spike and "breakdown" in patterns:
        headline = "Volume spike on a close below the prior channel low"
    elif spike and at_high:
        headline = "Volume spike at the prior swing high"
    elif spike and at_low:
        headline = "Volume spike at the prior swing low"
    elif spike:
        headline = "Volume spike inside the prior range"
    elif "upthrust" in patterns:
        headline = "Upthrust at the prior swing high on normal volume"
    elif "spring" in patterns:
        headline = "Spring at the prior swing low on normal volume"
    else:
        headline = "No abnormal volume on the last closed candle"

    detail = (
        f"{tf} closed volume {last_volume:g} vs the prior {VOLUME_LOOKBACK}-bar mean "
        f"{mean:g} (z={z:+.1f}"
        + (f", {rvol:.2f}×" if rvol is not None else "")
        + f"); prior {VOLUME_CHANNEL_BARS}-bar channel {channel_low:.2f}–{channel_high:.2f}, "
          f"ATR(14) {atr:.2f}; location {location.replace('_', ' ')}. "
        + (f"Pattern: {', '.join(patterns)}. " if patterns
           else "No channel break or reclaim pattern. ")
        + "Context only — adds no vote and changes no gate."
    )
    return {
        **base,
        "available": True,
        "status": status,
        "reason": None,
        "last_volume": _r(last_volume),
        "baseline_mean": _r(mean),
        "baseline_stdev": _r(stdev),
        "z": _r(z),
        "rvol": _r(rvol),
        "atr14": _r(atr),
        "channel_high": _r(channel_high),
        "channel_low": _r(channel_low),
        "distance_to_high_atr": _r((channel_high - close) / atr),
        "distance_to_low_atr": _r((close - channel_low) / atr),
        "at_swing_high": bool(at_high),
        "at_swing_low": bool(at_low),
        "location": location,
        "patterns": patterns,
        "pattern": patterns[0] if patterns else None,
        "spike": bool(spike),
        "headline": headline,
        "detail": detail,
    }


def _m1_volume_localization(bar_5m, closed_1m) -> dict | None:
    """Pinpoint the 1m bar carrying the most volume inside a 5m spike bar."""
    start = _parse_utc((bar_5m or {}).get("time"))
    if start is None:
        return None
    start_ts = start.timestamp()
    end_ts = start_ts + BAR_SECONDS[PRIMARY_TF]
    inside = []
    for bar in closed_1m or []:
        stamp = _parse_utc(bar.get("time"))
        if stamp is None:
            continue
        ts = stamp.timestamp()
        if not start_ts <= ts < end_ts:
            continue
        try:
            volume = float(bar.get("volume") or 0.0)
        except (TypeError, ValueError):
            volume = 0.0
        inside.append((ts, volume if math.isfinite(volume) and volume > 0 else 0.0))
    total = sum(volume for _, volume in inside)
    if not inside or total <= 0:
        return None
    peak_ts, peak_volume = max(inside, key=lambda item: item[1])
    share = peak_volume / total * 100.0
    return {
        "bar_time": _fmt_utc(peak_ts),
        "volume": _r(peak_volume),
        "bars": len(inside),
        "total_volume": _r(total),
        "share_pct": _r(share, 1),
        "detail": (f"the 5m spike is concentrated in the 1m bar at {_fmt_utc(peak_ts)} UTC "
                   f"({share:.1f}% of the 5m volume across {len(inside)} closed 1m bars)"),
    }


def build_volume_context(by_tf: dict, closed_by_tf: dict) -> dict:
    """Per-timeframe volume/stop-run labels from closed candles (no I/O)."""
    contexts = {}
    for tf in TF_ORDER:
        row = by_tf.get(tf) or {}
        closed = (closed_by_tf or {}).get(tf)
        if row.get("status") == "ok" and closed:
            contexts[tf] = volume_context_for(tf, closed)
        else:
            contexts[tf] = _volume_context_unavailable(
                tf, row.get("reason") or f"no usable closed {tf} candles")
            contexts[tf]["bars"] = len(closed or [])
    primary = contexts[PRIMARY_TF]
    if primary.get("available") and primary.get("spike"):
        primary["localization"] = _m1_volume_localization(
            (closed_by_tf.get(PRIMARY_TF) or [None])[-1],
            (closed_by_tf or {}).get(FAST_TF) or [])
    labels = [
        {"kind": "volume", "tf": tf, "label": f"{tf}: {contexts[tf]['headline']}",
         "detail": contexts[tf]["detail"]}
        for tf in TF_ORDER
        if contexts[tf].get("available")
        and (contexts[tf].get("spike") or contexts[tf].get("patterns"))
    ]
    available = any(ctx.get("available") for ctx in contexts.values())
    return {
        "available": available,
        "timeframes": contexts,
        "primary_tf": PRIMARY_TF,
        "labels": labels,
        "rule": VOLUME_RULE,
        "note": VOLUME_CONTEXT_NOTE,
        "source_note": VOLUME_SOURCE_NOTE,
        "reason": None if available else contexts[PRIMARY_TF].get("reason"),
    }


def _volume_timing(volume_context: dict | None, side: str | None) -> dict | None:
    """Translate the 5m volume label into A+ timing text. Never a gate."""
    ctx = ((volume_context or {}).get("timeframes") or {}).get(PRIMARY_TF) or {}
    if not ctx.get("available"):
        return None
    patterns = list(ctx.get("patterns") or [])
    relation = "neutral"
    if side == "BUY":
        if "upthrust" in patterns:
            relation = "caution"
            read = ("the last closed 5m candle swept the prior swing high and closed back "
                    "below it on abnormal volume — a possible buy-stop run; avoid chasing "
                    "and wait for a closed reclaim.")
        elif "spring" in patterns:
            relation = "watch"
            read = ("the last closed 5m candle swept the prior swing low and reclaimed it on "
                    "abnormal volume — a possible sell-stop run; a closed reclaim can support "
                    "the long timing, but never confirms it.")
        elif ctx.get("spike") and ctx.get("at_swing_high"):
            relation = "caution"
            read = ("abnormal 5m volume printed at the prior swing high — possible stop-run "
                    "activity; wait for a closed rejection or reclaim rather than chasing.")
        elif ctx.get("spike"):
            read = ("abnormal 5m volume printed away from the prior swing high — no "
                    "directional timing claim is made.")
        else:
            read = "5m volume is not abnormal on the last closed candle."
    elif side == "SELL":
        if "spring" in patterns:
            relation = "caution"
            read = ("the last closed 5m candle swept the prior swing low and closed back above "
                    "it on abnormal volume — a possible sell-stop run; avoid chasing and wait "
                    "for a closed rejection.")
        elif "upthrust" in patterns:
            relation = "watch"
            read = ("the last closed 5m candle swept the prior swing high and rejected it on "
                    "abnormal volume — a possible buy-stop run; a closed rejection can support "
                    "the short timing, but never confirms it.")
        elif ctx.get("spike") and ctx.get("at_swing_low"):
            relation = "caution"
            read = ("abnormal 5m volume printed at the prior swing low — possible stop-run "
                    "activity; wait for a closed rejection or reclaim rather than chasing.")
        elif ctx.get("spike"):
            read = ("abnormal 5m volume printed away from the prior swing low — no "
                    "directional timing claim is made.")
        else:
            read = "5m volume is not abnormal on the last closed candle."
    else:
        read = (f"{ctx.get('headline')}. No directional setup is active; volume context is "
                "shown for reference only.")
    return {
        "tf": PRIMARY_TF,
        "spike": bool(ctx.get("spike")),
        "patterns": patterns,
        "location": ctx.get("location"),
        "relation": relation,
        "headline": ctx.get("headline"),
        "z": ctx.get("z"),
        "rvol": ctx.get("rvol"),
        "detail": read + " Context only — no gate or setup state changes.",
    }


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
# A+ Consensus Trade Setup — Entry, Stop Loss, TP Ladder, Wait Gates, Validity
# --------------------------------------------------------------------------- #
def _session_gate(current: datetime) -> dict:
    """Evaluate institutional Gold liquidity session & weekend-gap window (UTC)."""
    wd = current.weekday()          # Mon=0 .. Sun=6
    hour = current.hour
    hm = current.strftime("%H:%M")
    if wd in (5, 6) or (wd == 4 and hour >= SETUP_FRIDAY_CUTOFF_UTC):
        return {
            "in_session": False,
            "weekend_blocked": True,
            "window": f"{SETUP_SESSION_START_UTC:02d}:00–{SETUP_SESSION_END_UTC:02d}:00 UTC (Mon–Fri, flat Fri {SETUP_FRIDAY_CUTOFF_UTC:02d}:00 UTC)",
            "name": "Weekend Close / Gap Protection",
            "detail": (f"Current UTC {hm} is inside the Friday {SETUP_FRIDAY_CUTOFF_UTC:02d}:00 → "
                       f"Monday {SETUP_SESSION_START_UTC:02d}:00 UTC weekend protection window; "
                       "avoid new Gold positions across weekend reopening gaps."),
        }
    if SETUP_SESSION_START_UTC <= hour < 12:
        sess_name = "London Session"
    elif 12 <= hour < 17:
        sess_name = "London / New York Overlap (Prime Gold Liquidity)"
    elif 17 <= hour < SETUP_SESSION_END_UTC:
        sess_name = "New York Afternoon Session"
    else:
        sess_name = "Asian / Rollover Off-Peak"

    in_sess = SETUP_SESSION_START_UTC <= hour < SETUP_SESSION_END_UTC
    if in_sess:
        detail = (f"{sess_name} active ({hm} UTC inside "
                  f"{SETUP_SESSION_START_UTC:02d}:00–{SETUP_SESSION_END_UTC:02d}:00 UTC prime window).")
    elif hour >= 20:
        detail = (f"Off-peak / daily rollover ({hm} UTC): spreads widen around 21:00–22:00 UTC "
                  f"swap break. Wait for London Open at {SETUP_SESSION_START_UTC:02d}:00 UTC.")
    else:
        detail = (f"Asian session ({hm} UTC): thinner Gold range and higher false-break rate. "
                  f"Wait for London Open at {SETUP_SESSION_START_UTC:02d}:00 UTC.")
    return {
        "in_session": in_sess,
        "weekend_blocked": False,
        "window": f"{SETUP_SESSION_START_UTC:02d}:00–{SETUP_SESSION_END_UTC:02d}:00 UTC",
        "name": sess_name,
        "detail": detail,
    }


def _build_side_plan(*, side: str, closed_5m: list[dict], ema20: float,
                     ema50: float, atr14: float, rsi14: float | None,
                     active: bool) -> dict:
    """Compute closed-candle Entry, Entry Zone, Stop Loss, BE, and TP1/TP2/TP3."""
    sign = 1.0 if side == "BUY" else -1.0
    price = float(closed_5m[-1]["close"])
    swing_bars = closed_5m[-SETUP_SWING_BARS_5M:]
    swing_low = min(float(b["low"]) for b in swing_bars)
    swing_high = max(float(b["high"]) for b in swing_bars)
    window_20 = closed_5m[-STRUCTURE_WINDOW:]
    high_20 = max(float(b["high"]) for b in window_20)
    low_20 = min(float(b["low"]) for b in window_20)

    dist_ema20_atr = (price - ema20) / atr14
    stretched = (
        (side == "BUY" and (dist_ema20_atr > SETUP_MAX_STRETCH_ATR
                            or (rsi14 is not None and rsi14 >= SETUP_RSI_OVERBOUGHT)))
        or (side == "SELL" and (dist_ema20_atr < -SETUP_MAX_STRETCH_ATR
                                or (rsi14 is not None and rsi14 <= SETUP_RSI_OVERSOLD)))
    )

    if side == "BUY":
        if -0.30 <= dist_ema20_atr <= SETUP_MAX_STRETCH_ATR and (rsi14 is None or rsi14 < SETUP_RSI_OVERBOUGHT):
            entry = price
            order_type = "Buy Near 5m EMA(20) Value Zone"
            zone_lo = ema20 - 0.15 * atr14
            zone_hi = max(price, ema20 + 0.45 * atr14)
            trigger = (f"5m closed inside the EMA(20) value zone ({zone_lo:.2f}–{zone_hi:.2f}) "
                       "with trend & HTF alignment.")
        elif dist_ema20_atr > SETUP_MAX_STRETCH_ATR or (rsi14 is not None and rsi14 >= SETUP_RSI_OVERBOUGHT):
            entry = ema20 + 0.15 * atr14
            order_type = "Buy Limit on Pullback to 5m EMA(20)"
            zone_lo = ema20 - 0.15 * atr14
            zone_hi = ema20 + 0.35 * atr14
            trigger = (f"5m close ({price:.2f}) is stretched {dist_ema20_atr:+.2f}×ATR above EMA(20) "
                       f"({ema20:.2f}) — do not chase; stalk pullback into {zone_lo:.2f}–{zone_hi:.2f}.")
        else:
            entry = ema20 + 0.10 * atr14
            order_type = "Buy Stop on 5m Close Reclaiming EMA(20)"
            zone_lo = ema20
            zone_hi = ema20 + 0.30 * atr14
            trigger = (f"Wait for a definitely closed 5m candle reclaiming {entry:.2f} "
                       f"(5m EMA20 {ema20:.2f} + 0.10×ATR).")

        struct_sl = swing_low - SETUP_SL_BUFFER_ATR * atr14
        raw_dist = entry - struct_sl
        stop_too_wide = raw_dist > SETUP_SL_MAX_ATR * atr14
        stop_warning = None
        if raw_dist < SETUP_SL_MIN_ATR * atr14:
            sl_dist = SETUP_SL_MIN_ATR * atr14
            sl_basis = (f"{SETUP_SL_MIN_ATR:.2f}× 5m ATR(14) volatility floor "
                        f"(10-candle low {swing_low:.2f} is tighter than {SETUP_SL_MIN_ATR:.2f}×ATR)")
        elif stop_too_wide:
            # Never pull the stop inside the structure it is meant to sit
            # behind. Keep the honest structural distance and let the setup
            # gate stand aside when that distance exceeds the A+ risk cap.
            sl_dist = raw_dist
            sl_basis = (f"Below 10-candle 5m swing low ({swing_low:.2f}) "
                        f"minus {SETUP_SL_BUFFER_ATR:.2f}×ATR buffer; structural "
                        f"risk is {raw_dist / atr14:.2f}×ATR, beyond the "
                        f"{SETUP_SL_MAX_ATR:.2f}×ATR A+ cap")
            stop_warning = (
                f"Structural SL requires {raw_dist / atr14:.2f}×ATR, beyond the "
                f"{SETUP_SL_MAX_ATR:.2f}×ATR A+ cap — stand aside rather than "
                "tighten the stop inside the 10-candle swing low."
            )
        else:
            sl_dist = raw_dist
            sl_basis = (f"Below 10-candle 5m swing low ({swing_low:.2f}) "
                        f"minus {SETUP_SL_BUFFER_ATR:.2f}×ATR buffer")
        invalidation = (f"Setup invalidated if a 5m candle closes below SL ({entry - sl_dist:.2f}) "
                        f"or 15m/1h consensus flips BEARISH.")
    else:
        if -SETUP_MAX_STRETCH_ATR <= dist_ema20_atr <= 0.30 and (rsi14 is None or rsi14 > SETUP_RSI_OVERSOLD):
            entry = price
            order_type = "Sell Near 5m EMA(20) Supply Zone"
            zone_lo = min(price, ema20 - 0.45 * atr14)
            zone_hi = ema20 + 0.15 * atr14
            trigger = (f"5m closed inside the EMA(20) supply zone ({zone_lo:.2f}–{zone_hi:.2f}) "
                       "with bearish trend & HTF alignment.")
        elif dist_ema20_atr < -SETUP_MAX_STRETCH_ATR or (rsi14 is not None and rsi14 <= SETUP_RSI_OVERSOLD):
            entry = ema20 - 0.15 * atr14
            order_type = "Sell Limit on Rally to 5m EMA(20)"
            zone_lo = ema20 - 0.35 * atr14
            zone_hi = ema20 + 0.15 * atr14
            trigger = (f"5m close ({price:.2f}) is stretched {abs(dist_ema20_atr):.2f}×ATR below EMA(20) "
                       f"({ema20:.2f}) — do not chase; stalk rally into {zone_lo:.2f}–{zone_hi:.2f}.")
        else:
            entry = ema20 - 0.10 * atr14
            order_type = "Sell Stop on 5m Close Breaking Below EMA(20)"
            zone_lo = ema20 - 0.30 * atr14
            zone_hi = ema20
            trigger = (f"Wait for a definitely closed 5m candle breaking below {entry:.2f} "
                       f"(5m EMA20 {ema20:.2f} − 0.10×ATR).")

        struct_sl = swing_high + SETUP_SL_BUFFER_ATR * atr14
        raw_dist = struct_sl - entry
        stop_too_wide = raw_dist > SETUP_SL_MAX_ATR * atr14
        stop_warning = None
        if raw_dist < SETUP_SL_MIN_ATR * atr14:
            sl_dist = SETUP_SL_MIN_ATR * atr14
            sl_basis = (f"{SETUP_SL_MIN_ATR:.2f}× 5m ATR(14) volatility floor "
                        f"(10-candle high {swing_high:.2f} is tighter than {SETUP_SL_MIN_ATR:.2f}×ATR)")
        elif stop_too_wide:
            sl_dist = raw_dist
            sl_basis = (f"Above 10-candle 5m swing high ({swing_high:.2f}) "
                        f"plus {SETUP_SL_BUFFER_ATR:.2f}×ATR buffer; structural "
                        f"risk is {raw_dist / atr14:.2f}×ATR, beyond the "
                        f"{SETUP_SL_MAX_ATR:.2f}×ATR A+ cap")
            stop_warning = (
                f"Structural SL requires {raw_dist / atr14:.2f}×ATR, beyond the "
                f"{SETUP_SL_MAX_ATR:.2f}×ATR A+ cap — stand aside rather than "
                "tighten the stop inside the 10-candle swing high."
            )
        else:
            sl_dist = raw_dist
            sl_basis = (f"Above 10-candle 5m swing high ({swing_high:.2f}) "
                        f"plus {SETUP_SL_BUFFER_ATR:.2f}×ATR buffer")
        invalidation = (f"Setup invalidated if a 5m candle closes above SL ({entry + sl_dist:.2f}) "
                        f"or 15m/1h consensus flips BULLISH.")

    entry_r = round(entry, 2)
    risk_pts = max(0.10, round(sl_dist, 2))
    sl_r = round(entry_r - sign * risk_pts, 2)
    risk_pts = round(abs(entry_r - sl_r), 2)
    tp1_dist = round(SETUP_TP1_R * risk_pts, 2)
    tp2_dist = round(SETUP_TP2_R * risk_pts, 2)
    tp3_dist = round(SETUP_TP3_R * risk_pts, 2)
    tp1_r = round(entry_r + sign * tp1_dist, 2)
    tp2_r = round(entry_r + sign * tp2_dist, 2)
    tp3_r = round(entry_r + sign * tp3_dist, 2)
    z_lo = round(min(zone_lo, zone_hi), 2)
    z_hi = round(max(zone_lo, zone_hi), 2)
    in_zone = z_lo <= price <= z_hi

    # Target-path context: a fixed R multiple says nothing about what sits
    # between entry and the target. Warn when the 20-candle range extreme is
    # in the way; never move the target or turn this label into a gate.
    obstructed = []
    for label, target in (("TP1", tp1_r), ("TP2", tp2_r), ("TP3", tp3_r)):
        if side == "BUY" and entry_r < high_20 < target:
            obstructed.append(label)
        elif side == "SELL" and target < low_20 < entry_r:
            obstructed.append(label)
    if obstructed:
        level = high_20 if side == "BUY" else low_20
        kind = "range high" if side == "BUY" else "range low"
        target_warning = (
            f"20-candle 5m {kind} {level:.2f} sits between entry and "
            f"{', '.join(obstructed)} — the R target(s) are beyond a recent "
            "range extreme; do not assume the path is clear."
        )
    else:
        target_warning = None
    target_path = {
        "range_high_20": _r(high_20),
        "range_low_20": _r(low_20),
        "obstructed_targets": obstructed,
        "clear": not obstructed,
        "warning": target_warning,
        "note": ("Descriptive 20-candle range-location check only; it never "
                 "moves a target, changes a gate or proves a clear path."),
    }

    band_lo = min(sl_r, tp3_r, price)
    band_hi = max(sl_r, tp3_r, price)
    band_span = max(0.01, band_hi - band_lo)

    def _pos(val: float) -> float:
        return round(max(0.0, min(100.0, (val - band_lo) / band_span * 100.0)), 1)

    return {
        "side": side,
        "active": bool(active and not stop_too_wide),
        "geometry_valid": not bool(stop_too_wide),
        "stretched": bool(stretched),
        "in_entry_zone": bool(in_zone),
        "order_type": order_type,
        "reference_close": _r(price),
        "entry": _r(entry_r),
        "entry_zone_low": _r(z_lo),
        "entry_zone_high": _r(z_hi),
        "distance_to_entry": _r(entry_r - price),
        "stop_loss": _r(sl_r),
        "risk_distance": _r(risk_pts),
        "sl_atr_mult": _r(risk_pts / atr14) if atr14 > 0 else None,
        "sl_basis": sl_basis,
        "stop_too_wide": bool(stop_too_wide),
        "stop_within_cap": not bool(stop_too_wide),
        "stop_warning": stop_warning,
        "target_path": target_path,
        "be_trigger_r": SETUP_BE_TRIGGER_R,
        "be_trigger_price": _r(tp1_r),
        "be_lock_price": _r(entry_r),
        "tp1": _r(tp1_r),
        "tp1_r": SETUP_TP1_R,
        "tp1_distance": _r(tp1_dist),
        "tp2": _r(tp2_r),
        "tp2_r": SETUP_TP2_R,
        "tp2_distance": _r(tp2_dist),
        "tp3": _r(tp3_r),
        "tp3_r": SETUP_TP3_R,
        "tp3_distance": _r(tp3_dist),
        "ema20": _r(ema20),
        "ema50": _r(ema50),
        "atr14": _r(atr14),
        "rsi14": _r(rsi14, 1),
        "swing_low_10": _r(swing_low),
        "swing_high_10": _r(swing_high),
        "range_high_20": _r(high_20),
        "range_low_20": _r(low_20),
        "trigger": trigger,
        "invalidation": invalidation,
        "management": (
            f"1R risk = ${risk_pts:.2f}/oz. At TP1 ({tp1_r:.2f}, +{SETUP_TP1_R:g}R), "
            f"ratchet Stop Loss to breakeven ({entry_r:.2f}); primary target TP2 "
            f"({tp2_r:.2f}, +{SETUP_TP2_R:g}R); runner target TP3 ({tp3_r:.2f}, +{SETUP_TP3_R:g}R)."
        ),
        "ladder": {
            "min": _r(band_lo),
            "max": _r(band_hi),
            "sl_pct": _pos(sl_r),
            "entry_pct": _pos(entry_r),
            "tp1_pct": _pos(tp1_r),
            "tp2_pct": _pos(tp2_r),
            "tp3_pct": _pos(tp3_r),
            "close_pct": _pos(price),
        },
    }


def unavailable_trade_setup(symbol: str, *, reason: str, now: datetime | None = None) -> dict:
    """Fail-closed setup card when closed 5m MT5 candles are unavailable or stale."""
    current = _utc_now(now)
    session = _session_gate(current)
    return {
        "available": False,
        "symbol": symbol,
        "status": SETUP_STATE_UNAVAILABLE,
        "status_code": "unavailable",
        "status_badge": "muted",
        "actionable": False,
        "can_wait": True,
        "side": None,
        "setup_id": None,
        "levels_id": None,
        "levels_as_of": None,
        "headline": "Stand aside — waiting for verified closed 5m MT5 Gold candles",
        "wait_reason": reason,
        "patience_note": (
            "We wait until we get good conditions: verified closed MT5 candles, "
            "aligned 5m + 15m/1h consensus, London/NY session liquidity, and a "
            "clean EMA(20) pullback entry."
        ),
        "primary": None,
        "scenarios": {"buy": None, "sell": None},
        "setup_warnings": [],
        "checklist": [],
        "gates_passed": 0,
        "gates_total": 6,
        "missing_conditions": [reason],
        "validity": {
            "valid_bars_5m": SETUP_VALID_BARS_5M,
            "window_minutes": SETUP_VALID_BARS_5M * 5,
            "anchor_closed_at": None,
            "expires_at": None,
            "remaining_seconds": None,
            "remaining_minutes": None,
            "next_5m_reeval_at": None,
            "next_5m_in_seconds": None,
            "expired": True,
            "summary": "No active setup clock — waiting for fresh closed 5m MT5 candles.",
            "invalidation_rules": [
                "Setup expires automatically after 6 closed 5m candles (30 minutes) from the anchor 5m close.",
                "Invalidated immediately if a closed 5m candle breaches Stop Loss or 15m/1h flips into CONFLICT.",
                "Invalidated at Friday 20:00 UTC weekend-gap cutoff or if feed becomes stale.",
            ],
        },
        "session": session,
        "volume_timing": None,
        "disclaimer": SETUP_DISCLAIMER,
    }


def build_trade_setup(by_tf: dict, cross: dict, closed_by_tf: dict, *,
                      symbol: str, now: datetime | None = None,
                      volume_context: dict | None = None) -> dict:
    """Build the top-of-page Best Trade Setup card from closed MT5 candles."""
    current = _utc_now(now)
    row_5m = by_tf.get(PRIMARY_TF) or {}
    closed_5m = (closed_by_tf or {}).get(PRIMARY_TF) or []
    if row_5m.get("status") != "ok" or len(closed_5m) < FAMILY_MIN_CLOSED_BARS["trend"]:
        reason = (row_5m.get("reason")
                  or f"Needs ≥ {FAMILY_MIN_CLOSED_BARS['trend']} definitely closed 5m candles "
                     "to anchor EMA(20/50), ATR(14) and 10-bar swing structure.")
        return unavailable_trade_setup(symbol, reason=reason, now=current)

    closes_5m = _closes(closed_5m)
    ema20_all = _indicators.ema_series(closes_5m, EMA_FAST)
    ema50_all = _indicators.ema_series(closes_5m, EMA_SLOW)
    atr_all = _indicators.atr_series(closed_5m, ATR_PERIOD)
    rsi_all = _indicators.rsi_series(closes_5m, RSI_PERIOD)
    ema20 = ema20_all[-1] if ema20_all else None
    ema50 = ema50_all[-1] if ema50_all else None
    atr14 = atr_all[-1] if atr_all else None
    rsi14 = rsi_all[-1] if rsi_all else None
    if ema20 is None or ema50 is None or atr14 is None or atr14 <= 0:
        return unavailable_trade_setup(
            symbol,
            reason="5m EMA(20/50) or ATR(14) is zero/undefined on closed candles — cannot compute valid SL/TP.",
            now=current,
        )

    # Validity clock anchored to the newest definitely closed 5m candle.
    candles_meta = row_5m.get("candles") or {}
    closes_at_txt = candles_meta.get("last_closed_closes_at")
    closes_at_dt = _parse_utc(closes_at_txt)
    window_secs = SETUP_VALID_BARS_5M * BAR_SECONDS["5m"]
    now_ts = current.timestamp()
    next_5m_ts = (int(now_ts) // BAR_SECONDS["5m"] + 1) * BAR_SECONDS["5m"]
    next_5m_in = max(0, int(round(next_5m_ts - now_ts)))
    if closes_at_dt is not None:
        anchor_ts = closes_at_dt.timestamp()
        expires_ts = anchor_ts + window_secs
        rem_secs = max(0, int(round(expires_ts - now_ts)))
        rem_mins = round(rem_secs / 60.0, 1)
        expired = rem_secs <= 0
        expires_txt = _fmt_utc(expires_ts)
    else:
        rem_secs, rem_mins, expired, expires_txt = 0, 0.0, True, None

    picture = cross.get("picture")
    direction = cross.get("direction")          # 'bullish', 'bearish', or None
    side = "BUY" if direction == "bullish" else ("SELL" if direction == "bearish" else None)

    buy_plan = _build_side_plan(
        side="BUY", closed_5m=closed_5m, ema20=ema20, ema50=ema50,
        atr14=atr14, rsi14=rsi14, active=(side == "BUY" and picture == PICTURE_ALIGNED),
    )
    sell_plan = _build_side_plan(
        side="SELL", closed_5m=closed_5m, ema20=ema20, ema50=ema50,
        atr14=atr14, rsi14=rsi14, active=(side == "SELL" and picture == PICTURE_ALIGNED),
    )
    candidate = buy_plan if side == "BUY" else (sell_plan if side == "SELL" else None)
    identity = _setup_identity(symbol, side, closes_at_txt, candidate)
    if candidate is not None:
        candidate.update(identity)

    # --- 6-Gate A+ Readiness Checklist ----------------------------------- #
    checklist = []
    # Gate 1: Cross-timeframe alignment (5m + 15m/1h ALIGNED, zero HTF conflict)
    g1_ok = picture == PICTURE_ALIGNED and side in ("BUY", "SELL")
    higher_summary = ", ".join(f"{h['label']} {h['outcome']}" for h in (cross.get("higher") or []))
    checklist.append({
        "key": "mtf_alignment",
        "label": "1. Multi-timeframe consensus aligned (5m + 15m/1h)",
        "passed": g1_ok,
        "state": "pass" if g1_ok else "wait",
        "detail": (f"Picture is {picture} ({side}); {higher_summary}."
                   if g1_ok else
                   f"Picture is {picture} (5m: {row_5m.get('outcome')}; {higher_summary}) — "
                   "require ALIGNED 5m + ≥1 higher timeframe with zero HTF conflict."),
    })

    # Gate 2: Primary 5m conviction (≥ 2 of 3 independent families agreeing)
    votes_5m = row_5m.get("votes") or {}
    agree_5m = votes_5m.get("bullish" if side == "BUY" else "bearish", 0) if side else max(
        votes_5m.get("bullish", 0), votes_5m.get("bearish", 0)
    )
    g2_ok = side is not None and agree_5m >= MIN_AGREEING_FAMILIES
    checklist.append({
        "key": "family_conviction",
        "label": "2. Independent 5m family conviction (≥ 2 of 3 families)",
        "passed": g2_ok,
        "state": "pass" if g2_ok else "wait",
        "detail": (f"{agree_5m} of 3 independent families agree {direction} on closed 5m candles."
                   if g2_ok else
                   f"5m votes: {votes_5m.get('bullish', 0)} bull / {votes_5m.get('bearish', 0)} bear / "
                   f"{votes_5m.get('neutral', 0)} neutral — wait for ≥ 2 families to agree."),
    })

    # Gate 3: Session & weekend liquidity window (07:00–20:00 UTC Mon–Fri)
    session = _session_gate(current)
    g3_ok = bool(session["in_session"]) and not bool(session["weekend_blocked"])
    checklist.append({
        "key": "session_liquidity",
        "label": "3. Prime London / NY Gold session (07:00–20:00 UTC, no weekend gap)",
        "passed": g3_ok,
        "state": "pass" if g3_ok else "wait",
        "detail": session["detail"],
    })

    # Gate 4: 5m ATR volatility regime healthy (not ultra-compressed squeeze)
    vol_notice_5m = volatility_caution("5m", closed_5m)
    compressed_5m = bool(vol_notice_5m and "compressed" in vol_notice_5m["label"].lower())
    g4_ok = not compressed_5m and atr14 >= 0.50
    checklist.append({
        "key": "volatility_regime",
        "label": "4. Healthy 5m ATR(14) volatility regime (not compressed)",
        "passed": g4_ok,
        "state": "pass" if g4_ok else "wait",
        "detail": (f"5m ATR(14) is ${atr14:.2f}/oz"
                   + (f" ({vol_notice_5m['label']}: {vol_notice_5m['ratio']}× mean — size conservatively)."
                      if vol_notice_5m and not compressed_5m else " — clean range vs spread.")
                   if g4_ok else
                   (vol_notice_5m["detail"] if vol_notice_5m else f"5m ATR(14) ${atr14:.2f} too thin.")),
    })

    # Gate 5: Value-zone location (not chasing stretched impulse > 0.65×ATR from EMA20)
    if candidate is not None:
        location_ok = not candidate["stretched"] and candidate["in_entry_zone"]
        g5_ok = location_ok and not candidate["stop_too_wide"]
        if candidate["stop_too_wide"]:
            g5_detail = candidate["stop_warning"]
        elif location_ok:
            g5_detail = (
                f"5m close ${candidate['reference_close']:.2f} is inside entry zone "
                f"${candidate['entry_zone_low']:.2f}–${candidate['entry_zone_high']:.2f} "
                f"(RSI {candidate['rsi14'] if candidate['rsi14'] is not None else '—'})."
            )
        else:
            g5_detail = candidate["trigger"]
    else:
        g5_ok = False
        g5_detail = (f"5m close ${closes_5m[-1]:.2f} vs EMA(20) ${ema20:.2f} — "
                     "waiting for directional consensus first.")
    checklist.append({
        "key": "entry_location",
        "label": "5. Unstretched EMA(20) entry + structural stop inside the A+ cap",
        "passed": g5_ok,
        "state": "pass" if g5_ok else "wait",
        "detail": g5_detail,
    })

    # Gate 6: Fast 1m timing confirmation (not actively opposing 5m setup)
    row_1m = by_tf.get(FAST_TF) or {}
    fast_rel = (cross.get("fast") or {}).get("relation")
    g6_ok = row_1m.get("status") == "ok" and fast_rel != "conflicts"
    if g6_ok:
        g6_detail = (f"1m fast timing is {row_1m.get('outcome')} ({fast_rel} with 5m) — "
                     "no counter-spike against entry.")
    elif row_1m.get("status") != "ok":
        g6_detail = f"1m verification unavailable/stale ({row_1m.get('status')}) — wait for verified 1m timing."
    else:
        g6_detail = (f"1m reads {row_1m.get('outcome')} (conflicts with 5m {direction}) — "
                     "wait 1–3 minutes for the 1m counter-move to finish before entering.")
    checklist.append({
        "key": "fast_timing_1m",
        "label": "6. 1m fast timing confirmation (verified & not opposing 5m)",
        "passed": g6_ok,
        "state": "pass" if g6_ok else "wait",
        "detail": g6_detail,
    })

    gates_passed = sum(1 for item in checklist if item["passed"])
    gates_total = len(checklist)
    missing = [item["detail"] for item in checklist if not item["passed"]]

    # --- State decision: A+ READY vs STALKING vs WAIT FOR GOOD CONDITIONS -- #
    core_aligned = g1_ok and g2_ok and not expired
    if core_aligned and g3_ok and g4_ok and g5_ok and g6_ok:
        status = SETUP_STATE_ACTIONABLE
        status_code = "actionable"
        status_badge = "up-strong" if side == "BUY" else "down-strong"
        actionable = True
        primary = candidate
        headline = (f"A+ {side} Setup Aligned — Entry ${primary['entry']:.2f} • "
                    f"SL ${primary['stop_loss']:.2f} • TP1 ${primary['tp1']:.2f} / TP2 ${primary['tp2']:.2f}")
        wait_reason = ("All 6 quality gates are aligned on closed candles. Confirm live broker "
                       "bid/ask spread and economic calendar before any manual execution.")
    elif core_aligned and g3_ok and g4_ok and not (
            candidate is not None and candidate["stop_too_wide"]
        ):
        status = SETUP_STATE_STALKING
        status_code = "stalking"
        status_badge = "up" if side == "BUY" else "down"
        actionable = False
        primary = candidate
        headline = (f"{side} Consensus Aligned — Wait for Entry Zone "
                    f"${primary['entry_zone_low']:.2f}–${primary['entry_zone_high']:.2f} / 1m Timing")
        wait_reason = " ".join(missing)
    else:
        status = SETUP_STATE_WAIT
        status_code = "wait"
        status_badge = "flat"
        actionable = False
        primary = candidate if (g1_ok and g2_ok) else None
        if picture == PICTURE_CONFLICT:
            headline = "Stand Aside & Wait — 5m Conflicts With Higher Timeframe (15m/1h)"
        elif candidate is not None and candidate["stop_too_wide"] and g3_ok and g4_ok:
            headline = "Stand Aside — Structural Stop Is Wider Than the A+ Risk Cap"
        elif picture in (PICTURE_NO_DIRECTION, PICTURE_SINGLE):
            headline = "Stand Aside & Wait for Good Conditions — No Multi-Timeframe Alignment Yet"
        elif not g3_ok:
            headline = f"Stand Aside & Wait for Prime Liquidity ({session['name']})"
        else:
            headline = "Stand Aside & Wait for Good Conditions — Quality Gates Incomplete"
        wait_reason = missing[0] if missing else "Waiting for all 6 A+ confluence gates to align."

    validity_summary = (
        f"Valid for {SETUP_VALID_BARS_5M} closed 5m candles ({SETUP_VALID_BARS_5M * 5} min) "
        f"from {closes_at_txt} UTC → expires {expires_txt} UTC "
        f"({rem_mins:.1f} min remaining; next 5m candle closes in {next_5m_in}s at {_fmt_utc(next_5m_ts)} UTC)."
        if closes_at_txt and expires_txt and not expired else
        "Setup window expired — wait for the next closed 5m candle re-evaluation."
    )
    if status == SETUP_STATE_WAIT:
        validity_summary = (
            f"No active trade trigger right now — re-evaluates on the next 5m candle close "
            f"at {_fmt_utc(next_5m_ts)} UTC (in {next_5m_in}s). Once all gates align, a setup "
            f"remains valid for {SETUP_VALID_BARS_5M} closed 5m candles ({SETUP_VALID_BARS_5M * 5} min) "
            "or until structure / consensus breaks."
        )

    return {
        "available": True,
        "symbol": symbol,
        "status": status,
        "status_code": status_code,
        "status_badge": status_badge,
        "actionable": actionable,
        "can_wait": True,
        "side": side if primary is not None else None,
        "setup_id": identity["setup_id"] if primary is not None else None,
        "levels_id": identity["levels_id"] if primary is not None else None,
        "levels_as_of": identity["levels_as_of"] if primary is not None else None,
        "setup_warnings": [w for w in (
            (primary or {}).get("stop_warning"),
            ((primary or {}).get("target_path") or {}).get("warning"),
        ) if w],
        "consensus_direction": direction,
        "picture": picture,
        "headline": headline,
        "wait_reason": wait_reason,
        "patience_note": (
            "Capital preservation rule: sitting on hands IS a position. Wait until "
            "5m + 15m/1h align inside 07:00–20:00 UTC, enter near 5m EMA(20) value "
            "instead of chasing breakouts, lock breakeven at +1.5R (TP1), and stand "
            "down immediately if the 30-minute validity window expires."
        ),
        "primary": primary,
        "scenarios": {"buy": buy_plan, "sell": sell_plan},
        "checklist": checklist,
        "gates_passed": gates_passed,
        "gates_total": gates_total,
        "missing_conditions": missing,
        "validity": {
            "valid_bars_5m": SETUP_VALID_BARS_5M,
            "window_minutes": SETUP_VALID_BARS_5M * 5,
            "anchor_closed_time": candles_meta.get("last_closed_time"),
            "anchor_closed_at": closes_at_txt,
            "expires_at": expires_txt,
            "remaining_seconds": rem_secs,
            "remaining_minutes": rem_mins,
            "next_5m_reeval_at": _fmt_utc(next_5m_ts),
            "next_5m_in_seconds": next_5m_in,
            "expired": expired,
            "summary": validity_summary,
            "invalidation_rules": [
                f"Time expiry: valid for at most {SETUP_VALID_BARS_5M} closed 5m candles "
                f"({SETUP_VALID_BARS_5M * 5} min, until {expires_txt or 'next window'} UTC) without filling.",
                "Price invalidation: cancelled immediately if a closed 5m candle breaches the Stop Loss level.",
                "Consensus invalidation: cancelled if 5m loses consensus or 15m/1h flips into CONFLICT.",
                f"Session cutoff: stand down before Friday {SETUP_FRIDAY_CUTOFF_UTC:02d}:00 UTC weekend close "
                "and 21:00–22:00 UTC daily rollover spread widening.",
            ],
        },
        "session": session,
        "volume_timing": _volume_timing(volume_context, side if primary is not None else None),
        "disclaimer": SETUP_DISCLAIMER,
    }


# --------------------------------------------------------------------------- #
# assembly
# --------------------------------------------------------------------------- #
def from_bars(bars_by_tf: dict, *, symbol: str, source_mode: str,
              now: datetime | None = None, minute_block: dict | None = None,
              failed: list | None = None, source_descriptions: dict | None = None,
              display_symbol: str | None = None, source_label: str | None = None,
              data_description: str | None = None, time_basis: str | None = None,
              server_offset_seconds: int | None = None,
              reason: str | None = None) -> dict:
    """Build the consensus payload from already-fetched candles (no I/O).

    `reason` is the page-level fail-closed explanation and is always present in
    the payload: the template prints `c.reason` inside its
    ``{% if not c.available %}`` block, and a payload without the key rendered
    an empty sentence (or raised under StrictUndefined). `unavailable()` sets a
    specific reason; this builder derives one from the timeframe rows so an
    empty/half-filled series always explains itself.
    """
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
    closed_by_tf = {}
    for row in results:
        if row.get("candles"):
            closed_bars = row["candles"].pop("_closed_bars", None)
            if closed_bars:
                closed_by_tf[row["tf"]] = closed_bars
    cross = cross_timeframe(by_tf)
    volume_context = build_volume_context(by_tf, closed_by_tf)
    trade_setup = build_trade_setup(
        by_tf, cross, closed_by_tf, symbol=symbol, now=current,
        volume_context=volume_context,
    )
    available = any(row["status"] == "ok" for row in results)
    if reason is None and not available:
        primary = by_tf.get(PRIMARY_TF) or {}
        reason = (primary.get("reason")
                  or "No timeframe has enough definitely closed, verified candle history.")
    return {
        "available": available,
        "reason": reason,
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
        "trade_setup": trade_setup,
        "volume_context": volume_context,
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
    if source_mode not in ("mt5", "xm_mt5"):
        return unavailable(
            symbol, source_mode or "unknown",
            reason=("Gold Consensus reads the configured-symbol MT5/XM candle path "
                    f"only; a '{source_mode or 'unknown'}' source is not accepted — "
                    "no Yahoo, public spot quote, local fixture or other symbol is "
                    "substituted."),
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
        bars_by_tf, symbol=symbol, source_mode=source_mode, now=current, reason=view.get("reason"),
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
        "trade_setup": unavailable_trade_setup(symbol, reason=reason, now=current),
        "volume_context": {
            "available": False,
            "timeframes": {},
            "primary_tf": PRIMARY_TF,
            "labels": [],
            "rule": VOLUME_RULE,
            "note": VOLUME_CONTEXT_NOTE,
            "source_note": VOLUME_SOURCE_NOTE,
            "reason": reason,
        },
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
