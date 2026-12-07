#!/usr/bin/env python3
"""Read-only **Bitcoin Consensus** for the dashboard's `/btc/consensus` tab.

The Bitcoin sibling of the Gold Consensus (`gold_consensus.py`): three
evidence families — trend, momentum and price structure — each evaluated on
**definitely closed** candles and combined into one descriptive per-timeframe
outcome, then *compared* across timeframes (never majority-counted).

Bitcoin-specific design (fixed in source before any live read)
--------------------------------------------------------------
* **Timeframe layout.** `btc_view` serves no 1m series, so the whole ladder
  shifts one step up: 5m = fast timing, **15m = main context**, 1h and 4h =
  higher-timeframe context. A 5m read is reported against the 15m context and
  never overrules 15m/1h/4h.
* **Data path.** The same `btc_view` BTC-USD candle path the `/btc` tab uses
  (its local `data/btc_view/` fixtures or the public Yahoo Finance / Coinbase /
  Kraken / Binance fallbacks), fetched and cached by `dashboard` and injected
  here via `btc_view.build(include_bars=True)`. This module performs no I/O of
  any kind: no network, no files, no config, no MT5/RPyC, no engine state. A
  view whose symbol is not BTC-USD, or that carries no `bars_by_tf`, is
  rejected fail-closed and nothing is invented.
* **Fast-timing gate.** The Gold page's M1 verification has no 1m analogue
  here; the 5m fast-timing vote instead exists only when `check_fast_feed()`
  passes for the same build (bar count, span, 5-minute alignment, duplicates,
  clock sanity and a 5m→15m bucket close cross-check). Nothing is relaxed.
* **24/7 market.** Bitcoin has no session gate and no weekend cutoff: the
  Gold card's London/NY window and Friday gap protection do not apply. The
  A+ checklist's third gate is therefore "market open" (always green) and the
  weekend thin-book condition is a caution **label only**.
* **Setup geometry** is anchored on the 15m main context (EMA(20), 10-candle
  swing, ATR(14)) with a deliberately wider BTC stop band (1.75–2.75×ATR vs
  Gold's 1.50–2.20×) because crypto intraday wicks run deeper; the R-multiples
  (TP1 +1.5R / TP2 +2.5R / TP3 +3.5R, breakeven at +1.5R) match the repo's
  measured convention and the Gold card.

What this module is not
-----------------------
* Not a signal, strategy gate, probability or evidence of edge. It describes
  what closed candles already printed. Nothing here feeds the engine, and no
  order, sizing, account/position read, `TRADING_MODE` or execution setting is
  touched.
* Not a data source. The votes come from exactly one closed surface:
  `btc_consensus.build(view)` accepts only a `btc_view.build(include_bars=True)`
  result for `btc_view.SYMBOL` (BTC-USD). No other symbol, no MT5 bridge and
  no engine path is ever consulted.

The three families, their indicators and the vote arithmetic are the SAME
fixed rules as the Gold Consensus — imported from `gold_consensus` (the pure
consensus-rules core) so the two tabs cannot drift apart; only the timeframe
layout, the fast-timing gate, the market handling, the volume wording and the
setup geometry above are Bitcoin-specific.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

import btc_view as _indicators   # shared pure-Python EMA / RSI / ATR
import gold_consensus as _core   # shared family votes + closed-candle rules

# --- timeframes ----------------------------------------------------------- #
# One step up from Gold's 1m/5m/15m/1h: btc_view has no 1m feed and crypto is
# read on these windows. Fixed before any live read.
TF_ORDER = ("5m", "15m", "1h", "4h")
TF_LABELS = {"5m": "5m", "15m": "15m", "1h": "1h", "4h": "4h"}
TF_ROLES = {
    "5m": "Fast timing",
    "15m": "Main context",
    "1h": "Higher-timeframe context",
    "4h": "Higher-timeframe context",
}
BAR_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}
PRIMARY_TF = "15m"
FAST_TF = "5m"
CONTEXT_TFS = ("15m", "1h", "4h")     # compared with each other; 5m is not counted
HIGHER_TFS = ("1h", "4h")
PUBLIC_SYMBOL = _indicators.SYMBOL    # "BTC-USD" — the default, public path
XM_SYMBOL = "BTCUSD"                  # XM Global's CFD ticker
SOURCE_PUBLIC = "btc_view"
SOURCE_XM = "xm_mt5"
SYMBOL = PUBLIC_SYMBOL                # kept: existing callers/tests read this
SUPPORTED_SYMBOLS = (PUBLIC_SYMBOL, XM_SYMBOL)

# Stale after six candles of the timeframe's own size, like the Gold consensus's
# higher timeframes (the Gold 1m keeps its own page-level limit; BTC's 5m is not
# a derived window, so six bars is the rule here too).
STALE_AFTER_SECONDS = {tf: 6 * BAR_SECONDS[tf] for tf in TF_ORDER}

# --- evidence families (shared with the Gold Consensus) -------------------- #
FAMILY_ORDER = _core.FAMILY_ORDER
FAMILY_LABELS = _core.FAMILY_LABELS
FAMILY_WEIGHTS = _core.FAMILY_WEIGHTS
FAMILY_MIN_CLOSED_BARS = _core.FAMILY_MIN_CLOSED_BARS
MIN_AGREEING_FAMILIES = _core.MIN_AGREEING_FAMILIES

FAMILY_RULES = {
    "trend": _core.FAMILY_RULES["trend"],
    "momentum": _core.FAMILY_RULES["momentum"],
    "structure": _core.FAMILY_RULES["structure"],
}
FAMILY_INDICATORS = _core.FAMILY_INDICATORS

# --- candle state --------------------------------------------------------- #
CLOSED_GRACE_SECONDS = _core.CLOSED_GRACE_SECONDS
FUTURE_TOLERANCE_SECONDS = _core.FUTURE_TOLERANCE_SECONDS

OUTCOME_BULLISH = _core.OUTCOME_BULLISH
OUTCOME_BEARISH = _core.OUTCOME_BEARISH
OUTCOME_NO_CONSENSUS = _core.OUTCOME_NO_CONSENSUS
OUTCOME_INSUFFICIENT = _core.OUTCOME_INSUFFICIENT
DIRECTIONAL_OUTCOMES = _core.DIRECTIONAL_OUTCOMES

VOTE_BULL = _core.VOTE_BULL
VOTE_BEAR = _core.VOTE_BEAR
VOTE_NEUTRAL = _core.VOTE_NEUTRAL
VOTE_ABSTAIN = _core.VOTE_ABSTAIN

PICTURE_ALIGNED = _core.PICTURE_ALIGNED
PICTURE_CONFLICT = _core.PICTURE_CONFLICT
PICTURE_SINGLE = _core.PICTURE_SINGLE
PICTURE_NO_DIRECTION = _core.PICTURE_NO_DIRECTION
PICTURE_INSUFFICIENT = _core.PICTURE_INSUFFICIENT

# --- 5m fast-timing feed check (BTC analogue of the Gold page's M1 check) -- #
# Fixed, source-level data-quality gates. A failure withholds the 5m vote with
# the reason; it never touches 15m/1h/4h and never invents data.
FAST_CHECK_MIN_BARS = 60             # ≥ 5 h of 5m bars before the fast vote may speak
FAST_CHECK_MIN_SPAN_MINUTES = 120    # and at least 2 h of real span
FAST_CHECK_MIN_ALIGNED_RATIO = 0.97  # stamps exactly five minutes apart
FAST_CHECK_MIN_UNIQUE_RATIO = 0.99   # no duplicate stamps
FAST_CHECK_MAX_FUTURE_MINUTES = 2.0  # newest bar further ahead than this = clock problem
CROSS_CHECK_MAX_PCT = 0.35           # 5m→15m bucket close agreement, as the M1-vs-M5 check
FAST_CHECK_NOTE = (
    "The 5m fast-timing vote exists only when its feed check passed on the same "
    f"build: ≥ {FAST_CHECK_MIN_BARS} bars, ≥ {FAST_CHECK_MIN_SPAN_MINUTES} min span, "
    f"≥ {FAST_CHECK_MIN_ALIGNED_RATIO * 100:.0f}% of stamps exactly 5 minutes apart, "
    f"≥ {FAST_CHECK_MIN_UNIQUE_RATIO * 100:.0f}% unique stamps, no future-dated bars, "
    "and, when shared buckets are available, the 5m tape aggregating to the "
    "native 15m closes within "
    f"{CROSS_CHECK_MAX_PCT}% on their shared buckets. A failure withholds the 5m "
    "vote with the reason; 15m/1h/4h are unaffected."
)

# --- volume / stop-run context (descriptive only) ------------------------- #
# Same fixed rules as the Gold consensus; only the source note is Bitcoin's.
VOLUME_LOOKBACK = _core.VOLUME_LOOKBACK
VOLUME_SPIKE_Z = _core.VOLUME_SPIKE_Z
VOLUME_CHANNEL_BARS = _core.VOLUME_CHANNEL_BARS
VOLUME_LEVEL_TOLERANCE_ATR = _core.VOLUME_LEVEL_TOLERANCE_ATR
VOLUME_MIN_CLOSED_BARS = _core.VOLUME_MIN_CLOSED_BARS
VOLUME_RULE = (
    f"Volume context: the last closed candle's volume is compared with the prior "
    f"{VOLUME_LOOKBACK} closed candles (spike = mean + {VOLUME_SPIKE_Z:g} population "
    f"stdev). The baseline is rolling and Bitcoin has no session break, so weekend "
    f"thin books can read as quiet rather than abnormal. Location is measured "
    f"against the prior {VOLUME_CHANNEL_BARS}-bar channel with a "
    f"{VOLUME_LEVEL_TOLERANCE_ATR:g}×ATR(14) tolerance. An upthrust (high above the "
    f"prior channel high, close back below) or spring (low below the prior channel "
    f"low, close back above) is a possible stop-run — a frequent crypto pattern on "
    f"thin weekend books. Closed candles only; the forming candle is never used."
)
VOLUME_CONTEXT_NOTE = (
    "Volume and stop-run observations are descriptive context only: they never "
    "add or remove a vote, a quality gate, a setup state or an order."
)
VOLUME_SOURCE_NOTE = (
    "Exchange candle volume is per-venue base-BTC spot volume (Yahoo aggregates "
    "several venues; Coinbase, Kraken and Binance report their own books) — a "
    "fragmented local total, not a global one, and perpetual-futures venues that "
    "dominate price discovery are not in it. A CFD broker's tick volume differs "
    "again. Forward-test before any rule is trusted."
)

# --- A+ Consensus Trade Setup card (read-only manual reference) ----------- #
# Fixed, source-level Bitcoin (BTC-USD) price-action rules for the top-of-page
# setup card on `/btc/consensus`. Never feeds any engine/order. Anchored on the
# 15m main context because that is the timeframe the consensus is read from.
SETUP_VALID_BARS = 6                 # Setup validity: 6 × 15m closed bars (90 min)
SETUP_SWING_BARS = 10                # 10-candle 15m swing structure anchor
SETUP_SL_BUFFER_ATR = 0.30           # Structural stop buffer in 15m ATR(14)
SETUP_SL_MIN_ATR = 1.75              # Volatility stop floor — BTC wicks run deeper than Gold's 1.5×
SETUP_SL_MAX_ATR = 2.75              # Volatility stop cap — wider than Gold's 2.2× for the same reason
SETUP_BE_TRIGGER_R = 1.5             # Move stop to breakeven at +1.5R (TP1)
SETUP_TP1_R = 1.5                    # TP1 scale-out / breakeven lock (+1.5R)
SETUP_TP2_R = 2.5                    # TP2 primary target (+2.5R)
SETUP_TP3_R = 3.5                    # TP3 trend-runner target (+3.5R)
SETUP_MAX_STRETCH_ATR = 0.75         # Max distance from 15m EMA(20) before stalking a limit dip
SETUP_RSI_OVERBOUGHT = 75.0          # BTC momentum RSI runs hotter than Gold's 72
SETUP_RSI_OVERSOLD = 25.0
# ATR floor for the volatility gate: the 15m ATR must cover the reference CFD
# spread several times or the stop ladder is noise. Derived from btc_view's
# REF_CFD_SPREAD_USD ($40), not fitted to any inspected tape.
SETUP_MIN_ATR_USD = 3.0 * _indicators.REF_CFD_SPREAD_USD   # $120

SETUP_STATE_ACTIONABLE = "A+ SETUP READY"
SETUP_STATE_STALKING = "WAIT FOR ENTRY / PULLBACK"
SETUP_STATE_WAIT = "WAIT FOR GOOD CONDITIONS"
SETUP_STATE_UNAVAILABLE = "UNAVAILABLE"

SETUP_DISCLAIMER = (
    "Read-only reference setup derived from closed BTC-USD candles — not an "
    "automated order, not broker bid/ask, and not evidence of live edge. Bitcoin "
    "trades 24/7 and this card is valid across any hour; wait patiently until "
    "every checklist gate is green, verify live broker spread and news "
    "independently (some CFD brokers pause BTCUSD briefly at Sunday rollover), "
    "and never enter after the validity window expires."
)

DISCLAIMER = ("Descriptive read of closed candles only — not a trade signal, not a "
              "probability, not evidence of edge, and not an instruction to buy or sell. "
              "No order, strategy gate or engine input reads this page.")
NO_FALLBACK_NOTE = ("One candle source per build: either the public BTC-USD path "
                    "(local data/btc_view/ fixtures or Yahoo Finance / Coinbase / Kraken / "
                    "Binance) or the broker's own XM BTCUSD CFD snapshot, never both and "
                    "never an automatic switch between them. No engine state is consulted; "
                    "missing or unverifiable data is reported as such, never invented.")
NO_FALLBACK_NOTE_XM = ("XM BTCUSD (CFD) only — the publisher's private MT5 snapshot, converted "
                       "to UTC from recorded broker-clock evidence. There is NO public "
                       "BTC-USD fallback and no MT5/RPyC connection here: if the snapshot or "
                       "the clock evidence is missing, stale or does not cover the candles, "
                       "the page says so and casts no vote.")
XM_PRICE_BASIS_NOTE = ("Price basis: XM Global Limited's BTCUSD CFD — an over-the-counter "
                       "contract priced by the broker's own book with its own spreads, "
                       "financing and possible brief pauses (e.g. Sunday rollover), NOT spot "
                       "BTC-USD and not any exchange's last trade.")
XM_VOLUME_NOTE = ("Volume on this page is XM broker TICK COUNT — the number of quote updates, "
                  "not base-BTC exchange volume, and not comparable with the public feed's "
                  "per-venue volume.")
XM_TIME_NOTE = ("UTC timestamps are broker-clock labels with a recorded offset removed "
                "(winter +02:00, summer +03:00). The switch instant is bounded by "
                "observations, not observed, and no coverage exists before the record. H4/D1 "
                "bars keep the broker's day boundary, so they are not UTC-aligned days.")
WEIGHTS_NOTE = ("Family weights are equal (trend 1, momentum 1, structure 1). A "
                "directional outcome needs at least two distinct families to agree; their votes may be correlated because they use "
                "the same price history. Volatility and data-quality labels never add a vote.")
TIMEFRAME_NOTE = ("Timeframes are compared, not counted: 15m is the main context, 1h and "
                  "4h are higher-timeframe context, 5m is fast timing only. A 5m result "
                  "never overrides 15m/1h/4h. Any 'n of m' figure is a descriptive "
                  "count, not a probability.")

RULES = [
    "Votes use definitely closed candles only; a forming candle is shown and excluded, "
    "stale/invalid data gets no vote.",
    "The 5m fast-timing vote exists only when the 5m feed check passed on the same build "
    "(bar count, span, alignment, duplicates, clock and, when possible, "
    "5m→15m bucket close cross-check); "
    "a failed check withholds the 5m vote with the reason.",
    "Each family casts at most one vote per timeframe, however many of its indicators agree.",
    "Per timeframe: two or more bullish votes → BULLISH; two or more bearish → BEARISH; "
    "votes in both directions, or no pair agreeing → MIXED / NO CONSENSUS; fewer than two "
    "families able to evaluate → INSUFFICIENT DATA.",
    "Volatility and data-quality observations add caution labels only; they never add or "
    "remove a bullish or bearish vote.",
    "Cross-timeframe agreement or conflict is stated explicitly against the 15m context; "
    "timeframes are never summed into a majority and 5m never overrules a higher timeframe.",
    "Bitcoin trades 24/7: there is no session gate, no Friday cutoff and no weekend close. "
    "The weekend thin-book condition is a caution label only.",
]


# --------------------------------------------------------------------------- #
# helpers (the shared consensus-rules core)
# --------------------------------------------------------------------------- #
_utc_now = _core._utc_now
_parse_utc = _core._parse_utc
_fmt_utc = _core._fmt_utc
_r = _core._r
_valid_bar = _core._valid_bar
_closes = _core._closes
_outcome_code = _core._outcome_code
_direction_word = _core._direction_word
_abstain = _core._abstain
evaluate_families = _core.evaluate_families
combine_votes = _core.combine_votes
volatility_caution = _core.volatility_caution


def split_candles(bars, tf: str, *, now: datetime | None = None) -> dict:
    """The shared closed-candle state machine on the Bitcoin timeframe maps.

    Identical rules to the Gold consensus (`gold_consensus.split_candles`):
    closed window + 5 s grace, forming/invalid/future-dated excluded and
    labelled, non-monotonic series rejected, stale after six bars of the
    timeframe's own size.
    """
    return _core.split_candles(
        bars, tf, now=now,
        bar_seconds=BAR_SECONDS[tf],
        stale_after_seconds=STALE_AFTER_SECONDS[tf],
    )


# --------------------------------------------------------------------------- #
# 5m fast-timing feed check — BTC analogue of the Gold page's M1 verification
# --------------------------------------------------------------------------- #
def _resample_bucket_closes(bars, bucket_seconds: int) -> dict:
    """{bucket_start_epoch: close of the last bar inside the bucket}."""
    out: dict[int, float] = {}
    for bar in bars or []:
        stamp = _parse_utc((bar or {}).get("time"))
        try:
            close = float((bar or {}).get("close"))
        except (TypeError, ValueError):
            continue
        if stamp is None or not math.isfinite(close):
            continue
        bucket = int(stamp.timestamp()) // bucket_seconds * bucket_seconds
        out[bucket] = close
    return out


def check_fast_feed(bars_fast, bars_primary=None, *, now: datetime | None = None) -> dict:
    """Decide whether the 5m fast-timing vote may be cast (BTC's M1 check).

    Returns `{'ok': True, ...stats}` or `{'ok': False, 'reason': ...}`. Every
    check is a hard gate: a failure withholds only the 5m vote — never
    15m/1h/4h — and nothing is repaired or interpolated.
    """
    bars = list(bars_fast or [])
    stats = {
        "bars": len(bars),
        "min_required_bars": FAST_CHECK_MIN_BARS,
        "min_required_span_minutes": FAST_CHECK_MIN_SPAN_MINUTES,
    }
    if len(bars) < FAST_CHECK_MIN_BARS:
        return {**stats, "ok": False,
                "reason": (f"5m feed has {len(bars)} bars; at least "
                           f"{FAST_CHECK_MIN_BARS} are required before the 5m "
                           "fast-timing vote is published.")}
    stamps = [_parse_utc(b.get("time")) for b in bars]
    if any(s is None for s in stamps):
        return {**stats, "ok": False,
                "reason": "5m feed contains bars with unparseable timestamps."}
    ordered = sorted(stamps)
    span_minutes = (ordered[-1] - ordered[0]).total_seconds() / 60.0
    stats["span_minutes"] = round(span_minutes, 1)
    if span_minutes < FAST_CHECK_MIN_SPAN_MINUTES:
        return {**stats, "ok": False,
                "reason": (f"5m feed spans {span_minutes:.0f} min; "
                           f"{FAST_CHECK_MIN_SPAN_MINUTES} min are required.")}
    gaps = [(ordered[i + 1] - ordered[i]).total_seconds() for i in range(len(ordered) - 1)]
    aligned = sum(1 for gap in gaps if gap == 300.0)
    aligned_ratio = aligned / len(gaps) if gaps else 0.0
    unique_ratio = len(set(ordered)) / len(ordered)
    stats.update({"aligned_ratio": round(aligned_ratio, 4),
                  "unique_ratio": round(unique_ratio, 4)})
    if aligned_ratio < FAST_CHECK_MIN_ALIGNED_RATIO:
        return {**stats, "ok": False,
                "reason": (f"only {aligned_ratio * 100:.1f}% of 5m stamps are five "
                           "minutes apart; the feed is not a clean 5m series.")}
    if unique_ratio < FAST_CHECK_MIN_UNIQUE_RATIO:
        return {**stats, "ok": False,
                "reason": "5m feed contains duplicate timestamps."}

    stats["last_bar_time"] = bars[-1].get("time")
    last_dt = stamps[-1] if stamps[-1] is not None else None
    if last_dt is not None:
        age_minutes = (_utc_now(now) - last_dt).total_seconds() / 60.0
        stats["age_minutes"] = round(age_minutes, 1)
        if age_minutes < -FAST_CHECK_MAX_FUTURE_MINUTES:
            return {**stats, "ok": False,
                    "reason": ("the newest 5m bar is dated in the future "
                               f"({age_minutes:.1f} min ahead); timestamps disagree "
                               "with this host's clock.")}

    # Cross-check: aggregate the 5m tape into the 15m buckets it shares with the
    # provider's own 15m feed and compare the two closes, like-for-like buckets.
    agreed = None
    if bars_primary:
        native = _resample_bucket_closes(bars_primary, BAR_SECONDS[PRIMARY_TF])
        derived = _resample_bucket_closes(bars, BAR_SECONDS[PRIMARY_TF])
        shared = sorted(set(native) & set(derived))[-3:]
        if shared:
            bucket = shared[-1]
            reference = native[bucket]
            if reference:
                diff_pct = abs(derived[bucket] - reference) / abs(reference) * 100.0
                stats["cross_check_pct"] = round(diff_pct, 3)
                stats["cross_check_bucket"] = _fmt_utc(bucket)
                if diff_pct > CROSS_CHECK_MAX_PCT:
                    return {**stats, "ok": False,
                            "reason": (f"the 5m feed aggregates to a {stats['cross_check_bucket']} "
                                       f"UTC 15m close of {derived[bucket]:.2f}, but the 15m "
                                       f"feed says {reference:.2f} ({diff_pct:.2f}% apart, limit "
                                       f"{CROSS_CHECK_MAX_PCT}%); the two feeds are not "
                                       "describing the same tape.")}
                agreed = round(100.0 - diff_pct, 2)
    stats["cross_check_ok"] = True if agreed is not None else None
    return {**stats, "ok": True}


# --------------------------------------------------------------------------- #
# per-timeframe result
# --------------------------------------------------------------------------- #
def timeframe_result(tf: str, bars, *, now: datetime | None = None,
                     fast_check: dict | None = None, source: str | None = None,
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
                "candles": None, "fast_check": None}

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

    # The 5m fast-timing vote reuses the feed check; it is never relaxed here.
    row_fast_check = fast_check if tf == FAST_TF else None
    fast_error = None
    if tf == FAST_TF:
        fast_check = fast_check or {}
        if not fast_check.get("ok"):
            fast_error = (fast_check.get("reason")
                          or "the 5m feed did not pass the fast-timing feed check")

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
                "fast_check": row_fast_check}

    if state["future"]:
        return result("invalid", OUTCOME_INSUFFICIENT,
                      f"{len(state['future'])} candle(s) are dated ahead of this host's clock; "
                      "timestamps disagree with the series and no vote is taken")
    if fast_error:
        return result("insufficient", OUTCOME_INSUFFICIENT,
                      f"5m fast-timing feed check failed: {fast_error}")
    if not state["monotonic"]:
        return result("invalid", OUTCOME_INSUFFICIENT,
                      "closed candle timestamps are not strictly increasing (duplicates or "
                      "out-of-order stamps); no vote is taken")
    if not state["closed"]:
        return result("insufficient", OUTCOME_INSUFFICIENT,
                      "no definitely closed candle is available yet (every candle is still forming)")
    if state["stale"]:
        after = state["stale_after_seconds"]
        return result("stale", OUTCOME_INSUFFICIENT,
                      f"stale: the newest closed {tf} candle ended at "
                      f"{state['last_closed_closes_at']} UTC, more than "
                      f"{after // 60} min ago; no vote is taken")

    families = evaluate_families(state["closed"])
    outcome, reason, tally = combine_votes(families)
    return result("ok", outcome, reason, families, tally, closed=state["closed"])


# --------------------------------------------------------------------------- #
# cross-timeframe comparison (never a majority count)
# --------------------------------------------------------------------------- #
def _relation(primary: str | None, other: str | None) -> str:
    return _core._relation(primary, other)


def cross_timeframe(by_tf: dict) -> dict:
    """Describe agreement/conflict of 1h/4h (and 5m) against the 15m context."""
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
            "note": "Fast timing only: a 5m read is reported against the 15m context and "
                    "never changes the picture below or overrides 1h/4h."}

    context_rows = [by_tf.get(tf) or {} for tf in CONTEXT_TFS]
    directional = [row for row in context_rows if row.get("outcome") in DIRECTIONAL_OUTCOMES]
    counts = {"bullish": sum(1 for r in directional if r.get("outcome") == OUTCOME_BULLISH),
              "bearish": sum(1 for r in directional if r.get("outcome") == OUTCOME_BEARISH)}
    evaluated = sum(1 for row in context_rows if row.get("outcome") != OUTCOME_INSUFFICIENT)

    if primary_outcome == OUTCOME_INSUFFICIENT or not primary:
        picture, direction = PICTURE_INSUFFICIENT, None
        description = ("The 15m main context has no usable closed-candle data, so no "
                       "cross-timeframe picture is drawn. " + (primary.get("reason") or ""))
    elif primary_dir is None:
        picture, direction = PICTURE_NO_DIRECTION, None
        reads = [f"{h['label']} {h['outcome'].lower()}" for h in higher
                 if h["outcome"] in DIRECTIONAL_OUTCOMES]
        description = (f"The 15m main context has no directional consensus "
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
            description = (f"Conflict: 15m is {direction} but {', '.join(conflicts)} read "
                           f"the other way" + (f" ({', '.join(agrees)} agree with 15m)" if agrees else "")
                           + ". Timeframes disagree; no cross-timeframe direction is claimed.")
        elif agrees:
            picture = PICTURE_ALIGNED
            description = (f"Aligned (descriptive): 15m is {direction} and {', '.join(agrees)} "
                           f"agree; no higher timeframe conflicts. This is agreement between "
                           "timeframes, not a probability or proof of edge.")
        else:
            picture = PICTURE_SINGLE
            description = (f"Single timeframe: 15m is {direction}, but neither 1h nor 4h has a "
                           "directional read to confirm or contradict it. No higher-timeframe "
                           "confirmation is claimed.")

    label = {"bullish": "bullish", "bearish": "bearish"}.get(direction or "", "")
    headline = {"ALIGNED": f"Aligned {label} across timeframes (descriptive)",
                "CONFLICT": f"Timeframe conflict — 15m {label} vs higher timeframe",
                "SINGLE TIMEFRAME": f"15m {label} without higher-timeframe confirmation",
                "NO DIRECTION": "No directional consensus on the 15m context",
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
                       f"timeframes (15m/1h/4h) have a direction; this is a count, not a "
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
                                       "(missing history); indicators bridge them"})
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

    Same fixed rules as the Gold consensus (`gold_consensus.volume_context_for`):
    rolling baseline on the prior ``VOLUME_LOOKBACK`` closed candles, channel on
    the prior ``VOLUME_CHANNEL_BARS``, current candle = the last definitely
    closed one. A label for the A+ card and the JSON payload, never predictive.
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

    atr = _indicators.atr_series(bars, _core.ATR_PERIOD)[-1]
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


def _fast_volume_localization(bar_primary, closed_fast) -> dict | None:
    """Pinpoint the 5m bar carrying the most volume inside a 15m spike bar."""
    start = _parse_utc((bar_primary or {}).get("time"))
    if start is None:
        return None
    start_ts = start.timestamp()
    end_ts = start_ts + BAR_SECONDS[PRIMARY_TF]
    inside = []
    for bar in closed_fast or []:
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
        "detail": (f"the 15m spike is concentrated in the 5m bar at {_fmt_utc(peak_ts)} UTC "
                   f"({share:.1f}% of the 15m volume across {len(inside)} closed 5m bars)"),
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
        primary["localization"] = _fast_volume_localization(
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
    """Translate the 15m volume label into A+ timing text. Never a gate."""
    ctx = ((volume_context or {}).get("timeframes") or {}).get(PRIMARY_TF) or {}
    if not ctx.get("available"):
        return None
    patterns = list(ctx.get("patterns") or [])
    relation = "neutral"
    if side == "BUY":
        if "upthrust" in patterns:
            relation = "caution"
            read = ("the last closed 15m candle swept the prior swing high and closed back "
                    "below it on abnormal volume — a possible buy-stop run (common on thin "
                    "crypto books); avoid chasing and wait for a closed reclaim.")
        elif "spring" in patterns:
            relation = "watch"
            read = ("the last closed 15m candle swept the prior swing low and reclaimed it on "
                    "abnormal volume — a possible sell-stop run; a closed reclaim can support "
                    "the long timing, but never confirms it.")
        elif ctx.get("spike") and ctx.get("at_swing_high"):
            relation = "caution"
            read = ("abnormal 15m volume printed at the prior swing high — possible stop-run "
                    "activity; wait for a closed rejection or reclaim rather than chasing.")
        elif ctx.get("spike"):
            read = ("abnormal 15m volume printed away from the prior swing high — no "
                    "directional timing claim is made.")
        else:
            read = "15m volume is not abnormal on the last closed candle."
    elif side == "SELL":
        if "spring" in patterns:
            relation = "caution"
            read = ("the last closed 15m candle swept the prior swing low and closed back above "
                    "it on abnormal volume — a possible sell-stop run (common on thin crypto "
                    "books); avoid chasing and wait for a closed rejection.")
        elif "upthrust" in patterns:
            relation = "watch"
            read = ("the last closed 15m candle swept the prior swing high and rejected it on "
                    "abnormal volume — a possible buy-stop run; a closed rejection can support "
                    "the short timing, but never confirms it.")
        elif ctx.get("spike") and ctx.get("at_swing_low"):
            relation = "caution"
            read = ("abnormal 15m volume printed at the prior swing low — possible stop-run "
                    "activity; wait for a closed rejection or reclaim rather than chasing.")
        elif ctx.get("spike"):
            read = ("abnormal 15m volume printed away from the prior swing low — no "
                    "directional timing claim is made.")
        else:
            read = "15m volume is not abnormal on the last closed candle."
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
# A+ Consensus Trade Setup — Entry, Stop Loss, TP Ladder, Wait Gates, Validity
# --------------------------------------------------------------------------- #
def _market_gate(current: datetime) -> dict:
    """Bitcoin is 24/7: no session gate, no Friday cutoff — labels only.

    The Gold card's London/NY window and weekend-gap cutoff describe a market
    that closes. Bitcoin does not: this gate is always open, and the weekend
    thin-book condition is reported as a caution label so a trader can size
    around it — never as a block the market itself does not impose.
    """
    wd = current.weekday()          # Mon=0 .. Sun=6
    hm = current.strftime("%H:%M")
    weekend_thin = wd >= 5
    if weekend_thin:
        name = "Weekend Thin Book (market never closes)"
        detail = (f"Current UTC {hm} is weekend: Bitcoin trades 24/7, but the book is "
                  "thinner — wider wicks and stop runs are more common. Caution label "
                  "only; the market is open and this gate never blocks.")
    elif 7 <= current.hour < 21:
        name = "Deep-Liquidity Hours (EU / US)"
        detail = (f"Current UTC {hm} is inside the deeper-liquidity EU/US window "
                  "(07:00–21:00 UTC). Bitcoin trades 24/7 regardless.")
    else:
        name = "Off-Peak Hours (market never closes)"
        detail = (f"Current UTC {hm} is off-peak: thinner books and wider wicks than the "
                  "EU/US window, but the market is open. Caution label only.")
    return {
        "open": True,
        "weekend_thin": weekend_thin,
        "window": "24/7 — Bitcoin trades around the clock (no session gate)",
        "name": name,
        "detail": detail,
    }


def _build_side_plan(*, side: str, closed_15m: list[dict], ema20: float,
                     ema50: float, atr14: float, rsi14: float | None,
                     active: bool) -> dict:
    """Compute closed-candle Entry, Entry Zone, Stop Loss, BE, and TP1/TP2/TP3.

    Same shape as the Gold card's plan, anchored on the 15m main context with
    Bitcoin's wider stop band (1.75–2.75×ATR) and stretch limits (0.75×ATR,
    RSI 75/25) — fixed here, not fitted to any inspected tape.
    """
    sign = 1.0 if side == "BUY" else -1.0
    price = float(closed_15m[-1]["close"])
    swing_bars = closed_15m[-SETUP_SWING_BARS:]
    swing_low = min(float(b["low"]) for b in swing_bars)
    swing_high = max(float(b["high"]) for b in swing_bars)
    window_20 = closed_15m[-_core.STRUCTURE_WINDOW:]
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
            order_type = "Buy Near 15m EMA(20) Value Zone"
            zone_lo = ema20 - 0.15 * atr14
            zone_hi = max(price, ema20 + 0.45 * atr14)
            trigger = (f"15m closed inside the EMA(20) value zone ({zone_lo:.2f}–{zone_hi:.2f}) "
                       "with trend & HTF alignment.")
        elif dist_ema20_atr > SETUP_MAX_STRETCH_ATR or (rsi14 is not None and rsi14 >= SETUP_RSI_OVERBOUGHT):
            entry = ema20 + 0.15 * atr14
            order_type = "Buy Limit on Pullback to 15m EMA(20)"
            zone_lo = ema20 - 0.15 * atr14
            zone_hi = ema20 + 0.35 * atr14
            trigger = (f"15m close ({price:.2f}) is stretched {dist_ema20_atr:+.2f}×ATR above EMA(20) "
                       f"({ema20:.2f}) — do not chase; stalk pullback into {zone_lo:.2f}–{zone_hi:.2f}.")
        else:
            entry = ema20 + 0.10 * atr14
            order_type = "Buy Stop on 15m Close Reclaiming EMA(20)"
            zone_lo = ema20
            zone_hi = ema20 + 0.30 * atr14
            trigger = (f"Wait for a definitely closed 15m candle reclaiming {entry:.2f} "
                       f"(15m EMA20 {ema20:.2f} + 0.10×ATR).")

        struct_sl = swing_low - SETUP_SL_BUFFER_ATR * atr14
        raw_dist = entry - struct_sl
        if raw_dist < SETUP_SL_MIN_ATR * atr14:
            sl_dist = SETUP_SL_MIN_ATR * atr14
            sl_basis = (f"{SETUP_SL_MIN_ATR:.2f}× 15m ATR(14) volatility floor "
                        f"(10-candle low {swing_low:.2f} is tighter than {SETUP_SL_MIN_ATR:.2f}×ATR)")
        elif raw_dist > SETUP_SL_MAX_ATR * atr14:
            sl_dist = SETUP_SL_MAX_ATR * atr14
            sl_basis = (f"{SETUP_SL_MAX_ATR:.2f}× 15m ATR(14) max stop cap "
                        f"(10-candle low {swing_low:.2f} is wider than {SETUP_SL_MAX_ATR:.2f}×ATR)")
        else:
            sl_dist = raw_dist
            sl_basis = (f"Below 10-candle 15m swing low ({swing_low:.2f}) "
                        f"minus {SETUP_SL_BUFFER_ATR:.2f}×ATR buffer")
        invalidation = (f"Setup invalidated if a 15m candle closes below SL ({entry - sl_dist:.2f}) "
                        f"or 1h/4h consensus flips BEARISH.")
    else:
        if -SETUP_MAX_STRETCH_ATR <= dist_ema20_atr <= 0.30 and (rsi14 is None or rsi14 > SETUP_RSI_OVERSOLD):
            entry = price
            order_type = "Sell Near 15m EMA(20) Supply Zone"
            zone_lo = min(price, ema20 - 0.45 * atr14)
            zone_hi = ema20 + 0.15 * atr14
            trigger = (f"15m closed inside the EMA(20) supply zone ({zone_lo:.2f}–{zone_hi:.2f}) "
                       "with bearish trend & HTF alignment.")
        elif dist_ema20_atr < -SETUP_MAX_STRETCH_ATR or (rsi14 is not None and rsi14 <= SETUP_RSI_OVERSOLD):
            entry = ema20 - 0.15 * atr14
            order_type = "Sell Limit on Rally to 15m EMA(20)"
            zone_lo = ema20 - 0.35 * atr14
            zone_hi = ema20 + 0.15 * atr14
            trigger = (f"15m close ({price:.2f}) is stretched {abs(dist_ema20_atr):.2f}×ATR below EMA(20) "
                       f"({ema20:.2f}) — do not chase; stalk rally into {zone_lo:.2f}–{zone_hi:.2f}.")
        else:
            entry = ema20 - 0.10 * atr14
            order_type = "Sell Stop on 15m Close Breaking Below EMA(20)"
            zone_lo = ema20 - 0.30 * atr14
            zone_hi = ema20
            trigger = (f"Wait for a definitely closed 15m candle breaking below {entry:.2f} "
                       f"(15m EMA20 {ema20:.2f} − 0.10×ATR).")

        struct_sl = swing_high + SETUP_SL_BUFFER_ATR * atr14
        raw_dist = struct_sl - entry
        if raw_dist < SETUP_SL_MIN_ATR * atr14:
            sl_dist = SETUP_SL_MIN_ATR * atr14
            sl_basis = (f"{SETUP_SL_MIN_ATR:.2f}× 15m ATR(14) volatility floor "
                        f"(10-candle high {swing_high:.2f} is tighter than {SETUP_SL_MIN_ATR:.2f}×ATR)")
        elif raw_dist > SETUP_SL_MAX_ATR * atr14:
            sl_dist = SETUP_SL_MAX_ATR * atr14
            sl_basis = (f"{SETUP_SL_MAX_ATR:.2f}× 15m ATR(14) max stop cap "
                        f"(10-candle high {swing_high:.2f} is wider than {SETUP_SL_MAX_ATR:.2f}×ATR)")
        else:
            sl_dist = raw_dist
            sl_basis = (f"Above 10-candle 15m swing high ({swing_high:.2f}) "
                        f"plus {SETUP_SL_BUFFER_ATR:.2f}×ATR buffer")
        invalidation = (f"Setup invalidated if a 15m candle closes above SL ({entry + sl_dist:.2f}) "
                        f"or 1h/4h consensus flips BULLISH.")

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

    band_lo = min(sl_r, tp3_r, price)
    band_hi = max(sl_r, tp3_r, price)
    band_span = max(0.01, band_hi - band_lo)

    def _pos(val: float) -> float:
        return round(max(0.0, min(100.0, (val - band_lo) / band_span * 100.0)), 1)

    return {
        "side": side,
        "active": bool(active),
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
            f"1R risk = ${risk_pts:.2f} per BTC. At TP1 ({tp1_r:.2f}, +{SETUP_TP1_R:g}R), "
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


def unavailable_trade_setup(symbol: str, *, reason: str, now: datetime | None = None,
                            source_mode: str = SOURCE_PUBLIC) -> dict:
    """Fail-closed setup card when closed 15m candles of the chosen source are unavailable.

    The wording names the instrument the caller asked for: an XM page must never
    tell the trader it is waiting for BTC-USD (spot) candles it never reads.
    """
    current = _utc_now(now)
    market = _market_gate(current)
    feed = _feed_name(symbol, source_mode)
    return {
        "available": False,
        "symbol": symbol,
        "status": SETUP_STATE_UNAVAILABLE,
        "status_code": "unavailable",
        "status_badge": "muted",
        "actionable": False,
        "can_wait": True,
        "side": None,
        "headline": f"Stand aside — waiting for verified closed 15m {feed} candles",
        "wait_reason": reason,
        "patience_note": (
            f"We wait until we get good conditions: verified closed {feed} candles, "
            "aligned 15m + 1h/4h consensus, and a clean 15m EMA(20) pullback entry. "
            "Bitcoin trades 24/7 — there is always another candle."
        ),
        "primary": None,
        "scenarios": {"buy": None, "sell": None},
        "checklist": [],
        "gates_passed": 0,
        "gates_total": 6,
        "missing_conditions": [reason],
        "validity": {
            "valid_bars": SETUP_VALID_BARS,
            "bar_tf": PRIMARY_TF,
            "window_minutes": SETUP_VALID_BARS * BAR_SECONDS[PRIMARY_TF] // 60,
            "anchor_closed_at": None,
            "expires_at": None,
            "remaining_seconds": None,
            "remaining_minutes": None,
            "next_close_reeval_at": None,
            "next_close_in_seconds": None,
            "expired": True,
            "summary": f"No active setup clock — waiting for fresh closed 15m {feed} candles.",
            "invalidation_rules": [
                f"Setup expires automatically after {SETUP_VALID_BARS} closed 15m candles "
                f"({SETUP_VALID_BARS * BAR_SECONDS[PRIMARY_TF] // 60} minutes) from the anchor 15m close.",
                "Invalidated immediately if a closed 15m candle breaches Stop Loss or 1h/4h flips into CONFLICT.",
                "No weekend cutoff: Bitcoin trades through the weekend; the thin-book label is caution only.",
                f"Invalidated if the {feed} feed goes stale or the 5m fast-timing check fails.",
            ],
        },
        "market": market,
        "volume_timing": None,
        "disclaimer": SETUP_DISCLAIMER,
        **_source_stamp(symbol, source_mode),
    }


def _feed_name(symbol: str, source_mode: str) -> str:
    """The instrument named in setup prose: `BTC-USD` (public) or `XM BTCUSD (CFD)`.

    The public wording must stay byte-identical to what the page has always
    said; only the XM path swaps in the broker's own instrument.
    """
    return f"XM {symbol} (CFD)" if source_mode == SOURCE_XM else symbol


def _source_stamp(symbol: str, source_mode: str) -> dict:
    """Which instrument fed this card — read by the Telegram sender, never a vote."""
    broker = source_mode == SOURCE_XM
    return {"source_mode": source_mode,
            "price_basis": "cfd" if broker else "spot-ish public reference",
            "source_symbol": symbol}


def build_trade_setup(by_tf: dict, cross: dict, closed_by_tf: dict, *,
                      symbol: str, now: datetime | None = None,
                      volume_context: dict | None = None,
                      source_mode: str = SOURCE_PUBLIC) -> dict:
    """Build the top-of-page A+ setup card from closed BTC-USD candles."""
    current = _utc_now(now)
    row_primary = by_tf.get(PRIMARY_TF) or {}
    closed_15m = (closed_by_tf or {}).get(PRIMARY_TF) or []
    if row_primary.get("status") != "ok" or len(closed_15m) < FAMILY_MIN_CLOSED_BARS["trend"]:
        reason = (row_primary.get("reason")
                  or f"Needs ≥ {FAMILY_MIN_CLOSED_BARS['trend']} definitely closed 15m candles "
                     "to anchor EMA(20/50), ATR(14) and 10-bar swing structure.")
        return unavailable_trade_setup(symbol, reason=reason, now=current,
                                       source_mode=source_mode)

    closes_15m = _closes(closed_15m)
    ema20_all = _indicators.ema_series(closes_15m, _core.EMA_FAST)
    ema50_all = _indicators.ema_series(closes_15m, _core.EMA_SLOW)
    atr_all = _indicators.atr_series(closed_15m, _core.ATR_PERIOD)
    rsi_all = _indicators.rsi_series(closes_15m, _core.RSI_PERIOD)
    ema20 = ema20_all[-1] if ema20_all else None
    ema50 = ema50_all[-1] if ema50_all else None
    atr14 = atr_all[-1] if atr_all else None
    rsi14 = rsi_all[-1] if rsi_all else None
    if ema20 is None or ema50 is None or atr14 is None or atr14 <= 0:
        return unavailable_trade_setup(
            symbol,
            reason="15m EMA(20/50) or ATR(14) is zero/undefined on closed candles — cannot compute valid SL/TP.",
            now=current, source_mode=source_mode,
        )

    # Validity clock anchored to the newest definitely closed 15m candle.
    candles_meta = row_primary.get("candles") or {}
    closes_at_txt = candles_meta.get("last_closed_closes_at")
    closes_at_dt = _parse_utc(closes_at_txt)
    window_secs = SETUP_VALID_BARS * BAR_SECONDS[PRIMARY_TF]
    now_ts = current.timestamp()
    next_close_ts = (int(now_ts) // BAR_SECONDS[PRIMARY_TF] + 1) * BAR_SECONDS[PRIMARY_TF]
    next_close_in = max(0, int(round(next_close_ts - now_ts)))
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
        side="BUY", closed_15m=closed_15m, ema20=ema20, ema50=ema50,
        atr14=atr14, rsi14=rsi14, active=(side == "BUY" and picture == PICTURE_ALIGNED),
    )
    sell_plan = _build_side_plan(
        side="SELL", closed_15m=closed_15m, ema20=ema20, ema50=ema50,
        atr14=atr14, rsi14=rsi14, active=(side == "SELL" and picture == PICTURE_ALIGNED),
    )
    candidate = buy_plan if side == "BUY" else (sell_plan if side == "SELL" else None)

    # --- 6-Gate A+ Readiness Checklist ----------------------------------- #
    checklist = []
    # Gate 1: Cross-timeframe alignment (15m + 1h/4h ALIGNED, zero HTF conflict)
    g1_ok = picture == PICTURE_ALIGNED and side in ("BUY", "SELL")
    higher_summary = ", ".join(f"{h['label']} {h['outcome']}" for h in (cross.get("higher") or []))
    checklist.append({
        "key": "mtf_alignment",
        "label": "1. Multi-timeframe consensus aligned (15m + 1h/4h)",
        "passed": g1_ok,
        "state": "pass" if g1_ok else "wait",
        "detail": (f"Picture is {picture} ({side}); {higher_summary}."
                   if g1_ok else
                   f"Picture is {picture} (15m: {row_primary.get('outcome')}; {higher_summary}) — "
                   "require ALIGNED 15m + ≥1 higher timeframe with zero HTF conflict."),
    })

    # Gate 2: Primary 15m conviction (≥ 2 of 3 distinct families agreeing)
    votes_15m = row_primary.get("votes") or {}
    agree_15m = votes_15m.get("bullish" if side == "BUY" else "bearish", 0) if side else max(
        votes_15m.get("bullish", 0), votes_15m.get("bearish", 0)
    )
    g2_ok = side is not None and agree_15m >= MIN_AGREEING_FAMILIES
    checklist.append({
        "key": "family_conviction",
        "label": "2. 15m family conviction (≥ 2 of 3 families)",
        "passed": g2_ok,
        "state": "pass" if g2_ok else "wait",
        "detail": (f"{agree_15m} of 3 distinct families agree {direction} on closed 15m candles."
                   if g2_ok else
                   f"15m votes: {votes_15m.get('bullish', 0)} bull / {votes_15m.get('bearish', 0)} bear / "
                   f"{votes_15m.get('neutral', 0)} neutral — wait for ≥ 2 families to agree."),
    })

    # Gate 3: Market open. Bitcoin is 24/7 — always green; the weekend thin
    # book is a label (see `market`), never a block the market does not impose.
    market = _market_gate(current)
    g3_ok = True
    checklist.append({
        "key": "market_open",
        "label": "3. Market open — Bitcoin trades 24/7 (no session gate)",
        "passed": g3_ok,
        "state": "pass",
        "detail": market["detail"],
    })

    # Gate 4: 15m ATR volatility regime healthy (not ultra-compressed squeeze,
    # and wide enough vs the $40 reference CFD spread)
    vol_notice_15m = volatility_caution(PRIMARY_TF, closed_15m)
    compressed_15m = bool(vol_notice_15m and "compressed" in vol_notice_15m["label"].lower())
    g4_ok = not compressed_15m and atr14 >= SETUP_MIN_ATR_USD
    checklist.append({
        "key": "volatility_regime",
        "label": "4. Healthy 15m ATR(14) volatility regime (not compressed)",
        "passed": g4_ok,
        "state": "pass" if g4_ok else "wait",
        "detail": (f"15m ATR(14) is ${atr14:.2f}/BTC (≥ ${SETUP_MIN_ATR_USD:.0f} = "
                   f"3× the ${_indicators.REF_CFD_SPREAD_USD:.0f} reference CFD spread)"
                   + (f" ({vol_notice_15m['label']}: {vol_notice_15m['ratio']}× mean — size conservatively)."
                      if vol_notice_15m and not compressed_15m else " — clean range vs spread.")
                   if g4_ok else
                   (vol_notice_15m["detail"] if vol_notice_15m else
                    f"15m ATR(14) ${atr14:.2f} is below the ${SETUP_MIN_ATR_USD:.0f} "
                    "volatility floor — the stop ladder is noise at this range.")),
    })

    # Gate 5: Value-zone location (not chasing stretched impulse)
    if candidate is not None:
        g5_ok = not candidate["stretched"] and candidate["in_entry_zone"]
        g5_detail = (
            f"15m close ${candidate['reference_close']:.2f} is inside entry zone "
            f"${candidate['entry_zone_low']:.2f}–${candidate['entry_zone_high']:.2f} "
            f"(RSI {candidate['rsi14'] if candidate['rsi14'] is not None else '—'})."
            if g5_ok else candidate["trigger"]
        )
    else:
        g5_ok = False
        g5_detail = (f"15m close ${closes_15m[-1]:.2f} vs EMA(20) ${ema20:.2f} — "
                     "waiting for directional consensus first.")
    checklist.append({
        "key": "entry_location",
        "label": "5. Unstretched 15m EMA(20) value zone (no impulse chasing)",
        "passed": g5_ok,
        "state": "pass" if g5_ok else "wait",
        "detail": g5_detail,
    })

    # Gate 6: Fast 5m timing confirmation (not actively opposing the 15m setup)
    row_5m = by_tf.get(FAST_TF) or {}
    fast_rel = (cross.get("fast") or {}).get("relation")
    g6_ok = row_5m.get("status") == "ok" and fast_rel != "conflicts"
    if g6_ok:
        g6_detail = (f"5m fast timing is {row_5m.get('outcome')} ({fast_rel} with 15m) — "
                     "no counter-spike against entry.")
    elif row_5m.get("status") != "ok":
        g6_detail = f"5m feed check unavailable/stale ({row_5m.get('status')}) — wait for verified 5m timing."
    else:
        g6_detail = (f"5m reads {row_5m.get('outcome')} (conflicts with 15m {direction}) — "
                     "wait 15–45 minutes for the 5m counter-move to finish before entering.")
    checklist.append({
        "key": "fast_timing_5m",
        "label": "6. 5m fast timing confirmation (verified & not opposing 15m)",
        "passed": g6_ok,
        "state": "pass" if g6_ok else "wait",
        "detail": g6_detail,
    })

    gates_passed = sum(1 for item in checklist if item["passed"])
    gates_total = len(checklist)
    missing = [item["detail"] for item in checklist if not item["passed"]]
    if expired:
        missing.insert(0, "Setup window expired or its close time is unavailable — wait for a fresh closed 15m candle.")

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
                       "bid/ask spread and the news calendar before any manual execution.")
    elif core_aligned and g3_ok and g4_ok:
        status = SETUP_STATE_STALKING
        status_code = "stalking"
        status_badge = "up" if side == "BUY" else "down"
        actionable = False
        primary = candidate
        headline = (f"{side} Consensus Aligned — Wait for Entry Zone "
                    f"${primary['entry_zone_low']:.2f}–${primary['entry_zone_high']:.2f} / 5m Timing")
        wait_reason = " ".join(missing)
    else:
        status = SETUP_STATE_WAIT
        status_code = "wait"
        status_badge = "flat"
        actionable = False
        primary = candidate if (g1_ok and g2_ok) else None
        if picture == PICTURE_CONFLICT:
            headline = "Stand Aside & Wait — 15m Conflicts With Higher Timeframe (1h/4h)"
        elif picture in (PICTURE_NO_DIRECTION, PICTURE_SINGLE):
            headline = "Stand Aside & Wait for Good Conditions — No Multi-Timeframe Alignment Yet"
        else:
            headline = "Stand Aside & Wait for Good Conditions — Quality Gates Incomplete"
        wait_reason = missing[0] if missing else "Waiting for all 6 A+ confluence gates to align."

    window_minutes = SETUP_VALID_BARS * BAR_SECONDS[PRIMARY_TF] // 60
    validity_summary = (
        f"Valid for {SETUP_VALID_BARS} closed 15m candles ({window_minutes} min) "
        f"from {closes_at_txt} UTC → expires {expires_txt} UTC "
        f"({rem_mins:.1f} min remaining; next 15m candle closes in {next_close_in}s at {_fmt_utc(next_close_ts)} UTC)."
        if closes_at_txt and expires_txt and not expired else
        "Setup window expired — wait for the next closed 15m candle re-evaluation."
    )
    if status == SETUP_STATE_WAIT:
        validity_summary = (
            f"No active trade trigger right now — re-evaluates on the next 15m candle close "
            f"at {_fmt_utc(next_close_ts)} UTC (in {next_close_in}s). Once all gates align, a setup "
            f"remains valid for {SETUP_VALID_BARS} closed 15m candles ({window_minutes} min) "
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
        "consensus_direction": direction,
        "picture": picture,
        "headline": headline,
        "wait_reason": wait_reason,
        "patience_note": (
            "Capital preservation rule: sitting on hands IS a position. Bitcoin trades "
            "24/7, so there is always another candle — wait until 15m + 1h/4h align, "
            "enter near the 15m EMA(20) value zone instead of chasing, lock breakeven "
            f"at +{SETUP_BE_TRIGGER_R:g}R (TP1), and stand down as soon as the "
            f"{window_minutes}-minute validity window expires."
        ),
        "primary": primary,
        "scenarios": {"buy": buy_plan, "sell": sell_plan},
        "checklist": checklist,
        "gates_passed": gates_passed,
        "gates_total": gates_total,
        "missing_conditions": missing,
        "validity": {
            "valid_bars": SETUP_VALID_BARS,
            "bar_tf": PRIMARY_TF,
            "window_minutes": window_minutes,
            "anchor_closed_time": candles_meta.get("last_closed_time"),
            "anchor_closed_at": closes_at_txt,
            "expires_at": expires_txt,
            "remaining_seconds": rem_secs,
            "remaining_minutes": rem_mins,
            "next_close_reeval_at": _fmt_utc(next_close_ts),
            "next_close_in_seconds": next_close_in,
            "expired": expired,
            "summary": validity_summary,
            "invalidation_rules": [
                f"Time expiry: valid for at most {SETUP_VALID_BARS} closed 15m candles "
                f"({window_minutes} min, until {expires_txt or 'next window'} UTC) without filling.",
                "Price invalidation: cancelled immediately if a closed 15m candle breaches the Stop Loss level.",
                "Consensus invalidation: cancelled if 15m loses consensus or 1h/4h flips into CONFLICT.",
                "No weekend cutoff: Bitcoin trades through the weekend (24/7) — the thin-book "
                "label is extra caution, never a market close.",
            ],
        },
        "market": market,
        "volume_timing": _volume_timing(volume_context, side if primary is not None else None),
        "disclaimer": SETUP_DISCLAIMER,
        **_source_stamp(symbol, source_mode),
    }


# --------------------------------------------------------------------------- #
# assembly
# --------------------------------------------------------------------------- #
def _families_payload() -> list[dict]:
    return [{"key": key, "label": FAMILY_LABELS[key], "weight": FAMILY_WEIGHTS[key],
             "indicators": FAMILY_INDICATORS[key], "rule": FAMILY_RULES[key],
             "min_closed_bars": FAMILY_MIN_CLOSED_BARS[key]} for key in FAMILY_ORDER]


def _timeframes_payload() -> list[dict]:
    return [{"key": tf, "label": TF_LABELS[tf], "role": TF_ROLES[tf],
             "bar_seconds": BAR_SECONDS[tf],
             "stale_after_seconds": STALE_AFTER_SECONDS[tf]} for tf in TF_ORDER]


def from_bars(bars_by_tf: dict, *, symbol: str, source_mode: str,
              now: datetime | None = None, fast_check: dict | None = None,
              failed: list | None = None, source_descriptions: dict | None = None,
              display_symbol: str | None = None, source_label: str | None = None,
              data_description: str | None = None, time_basis: str | None = None,
              reason: str | None = None) -> dict:
    """Build the consensus payload from already-fetched candles (no I/O).

    `reason` is the page-level fail-closed explanation and is always present in
    the payload: `templates/btc_consensus.html` prints `c.reason` inside its
    ``{% if not c.available %}`` block, and a payload built from bars without it
    rendered a bare "…." sentence (or raised under StrictUndefined). A specific
    reason is passed by `unavailable()`/`build()`; otherwise it is derived from
    the timeframe rows so an empty series always explains itself.
    """
    current = _utc_now(now)
    errors = {str(item.get("tf")): item.get("error")
              for item in (failed or []) if isinstance(item, dict) and item.get("tf")}
    bars_by_tf = bars_by_tf or {}
    if fast_check is None:
        fast_check = check_fast_feed(
            bars_by_tf.get(FAST_TF) or [], bars_by_tf.get(PRIMARY_TF) or [], now=current)
    by_tf, results = {}, []
    for tf in TF_ORDER:
        bars = bars_by_tf.get(tf) or []
        results.append(timeframe_result(
            tf, bars, now=current, fast_check=fast_check if tf == FAST_TF else None,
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
        volume_context=volume_context, source_mode=source_mode,
    )
    available = any(row["status"] == "ok" for row in results)
    broker = source_mode == SOURCE_XM
    if reason is None and not available:
        primary = by_tf.get(PRIMARY_TF) or {}
        reason = (primary.get("reason")
                  or "No timeframe has enough definitely closed, verified candle history.")
    return {
        "available": available,
        "reason": reason,
        "module": "btc_consensus",
        "symbol": symbol,
        "display_symbol": display_symbol or f"Bitcoin ({symbol})",
        "source_mode": source_mode,
        "source_label": source_label or (f"XM MT5 {XM_SYMBOL} candles" if broker
                                         else f"BTC-USD candles ({symbol})"),
        "data_description": data_description or (f"XM broker {XM_SYMBOL} CFD candles" if broker
                                                 else f"BTC-USD candle series ({symbol})"),
        "config_key": "BTC_CLOCK_SOURCE" if broker else "btc_view.SYMBOL",
        "price_basis_note": XM_PRICE_BASIS_NOTE if broker else None,
        "volume_source_note": XM_VOLUME_NOTE if broker else VOLUME_SOURCE_NOTE,
        "clock_note": XM_TIME_NOTE if broker else None,
        "time_basis": time_basis or "UTC (btc_view candle stamps)",
        "families": _families_payload(),
        "rules": list(RULES),
        "weights_note": WEIGHTS_NOTE,
        "timeframe_note": TIMEFRAME_NOTE,
        "timeframes": _timeframes_payload(),
        "results": results,
        "by_tf": by_tf,
        "cross": cross,
        "trade_setup": trade_setup,
        "volume_context": volume_context,
        "headline": {"label": cross["headline"], "picture": cross["picture"],
                     "direction": cross["direction"],
                     "primary_tf": PRIMARY_TF},
        "cautions": cautions,
        "fast_check": fast_check,
        "fast_check_note": FAST_CHECK_NOTE,
        "disclaimer": DISCLAIMER,
        "no_fallback_note": NO_FALLBACK_NOTE_XM if broker else NO_FALLBACK_NOTE,
        "failed": [item for item in (failed or [])
                   if isinstance(item, dict) and item.get("tf") in TF_ORDER],
        "generated_at": current.strftime("%Y-%m-%d %H:%M:%S UTC"),
    }


def build(view: dict | None, *, now: datetime | None = None) -> dict:
    """Build the consensus from one `btc_view.build(include_bars=True)` result.

    The closed surface is exactly the BTC-USD candle path of `btc_view`: a view
    whose `symbol` is not `btc_view.SYMBOL`, or that carries no `bars_by_tf`
    (built without `include_bars=True`), is rejected fail-closed and no vote is
    invented. This function never fetches anything itself.
    """
    view = view or {}
    symbol = str(view.get("symbol") or SYMBOL)
    source_mode = str(view.get("source_mode") or SOURCE_PUBLIC)
    current = _utc_now(now)
    if symbol not in SUPPORTED_SYMBOLS:
        return unavailable(
            symbol,
            reason=(f"Bitcoin Consensus reads BTC-USD or XM BTCUSD candles only; "
                    f"'{symbol}' is not accepted — no other symbol is substituted."),
            now=current, display_symbol=view.get("display_symbol"),
            time_basis=view.get("time_basis"), source_mode=source_mode)
    if source_mode not in (SOURCE_PUBLIC, SOURCE_XM):
        return unavailable(
            symbol,
            reason=(f"unknown candle source '{source_mode}' — the consensus reads the public "
                    "BTC-USD path or the XM MT5 snapshot, never anything else."),
            now=current, display_symbol=view.get("display_symbol"),
            time_basis=view.get("time_basis"), source_mode=source_mode)
    expected = XM_SYMBOL if source_mode == SOURCE_XM else PUBLIC_SYMBOL
    if symbol != expected:
        return unavailable(
            symbol,
            reason=(f"the '{source_mode}' source carries {expected} candles, but this view "
                    f"claims '{symbol}' — a mismatched source is refused rather than "
                    "relabelled across instruments."),
            now=current, display_symbol=view.get("display_symbol"),
            time_basis=view.get("time_basis"), source_mode=source_mode)
    bars_by_tf = view.get("bars_by_tf")
    if not isinstance(bars_by_tf, dict):
        return unavailable(
            symbol,
            reason=("the BTC-USD candle view carried no candle series for the consensus "
                    "(built without include_bars=True); no vote is invented"),
            now=current, display_symbol=view.get("display_symbol"),
            source_label=view.get("source_label"),
            data_description=view.get("data_description"),
            time_basis=view.get("time_basis"), source_mode=source_mode)
    rows = view.get("rows") or []
    known_sources = sorted({str(row.get("source")) for row in rows
                            if isinstance(row, dict) and row.get("source")})
    broker = source_mode == SOURCE_XM
    source_label = view.get("source_label") or (
        f"XM MT5 {symbol} candles" if broker else
        ("BTC-USD candles (" + ", ".join(known_sources) + ")" if known_sources
         else f"BTC-USD candles ({symbol})"))
    data_description = view.get("data_description") or (
        f"XM broker {symbol} CFD candles" if broker else
        ("public BTC-USD exchange candles (btc_view: " + ", ".join(known_sources) + ")"
         if known_sources else f"BTC-USD candle series ({symbol})"))
    return from_bars(
        bars_by_tf, symbol=symbol, source_mode=source_mode, now=current,
        reason=view.get("reason"),
        failed=view.get("failed") or [],
        source_descriptions={row.get("tf"): row.get("source")
                             for row in rows if row.get("tf")},
        display_symbol=view.get("display_symbol") or f"Bitcoin ({symbol})",
        source_label=source_label, data_description=data_description,
        time_basis=view.get("time_basis") or "UTC — public BTC-USD candle stamps")


def unavailable(symbol: str, *, reason: str, now: datetime | None = None,
                display_symbol: str | None = None, source_label: str | None = None,
                data_description: str | None = None, time_basis: str | None = None,
                source_mode: str = SOURCE_PUBLIC) -> dict:
    """A fail-closed payload: every timeframe INSUFFICIENT DATA, no votes."""
    current = _utc_now(now)
    broker = source_mode == SOURCE_XM
    fast_check = {"ok": False, "reason": reason}
    results = [timeframe_result(tf, [], now=current, error=reason) for tf in TF_ORDER]
    by_tf = {row["tf"]: row for row in results}
    return {
        "available": False,
        "module": "btc_consensus",
        "symbol": symbol,
        "display_symbol": display_symbol or f"Bitcoin ({symbol})",
        "source_mode": source_mode,
        "source_label": source_label or (f"XM MT5 {symbol} candles" if broker
                                         else f"BTC-USD candles ({symbol})"),
        "data_description": data_description or (f"XM broker {symbol} CFD candles" if broker
                                                 else f"BTC-USD candle series ({symbol})"),
        "config_key": "BTC_CLOCK_SOURCE" if broker else "btc_view.SYMBOL",
        "price_basis_note": XM_PRICE_BASIS_NOTE if broker else None,
        "volume_source_note": XM_VOLUME_NOTE if broker else VOLUME_SOURCE_NOTE,
        "clock_note": XM_TIME_NOTE if broker else None,
        "time_basis": time_basis or ("UTC from recorded broker-clock evidence" if broker
                                     else "UTC (btc_view candle stamps)"),
        "families": _families_payload(),
        "rules": list(RULES),
        "weights_note": WEIGHTS_NOTE,
        "timeframe_note": TIMEFRAME_NOTE,
        "timeframes": _timeframes_payload(),
        "results": results,
        "by_tf": by_tf,
        "cross": cross_timeframe(by_tf),
        "trade_setup": unavailable_trade_setup(symbol, reason=reason, now=current,
                                               source_mode=source_mode),
        "volume_context": {
            "available": False,
            "timeframes": {},
            "primary_tf": PRIMARY_TF,
            "labels": [],
            "rule": VOLUME_RULE,
            "note": VOLUME_CONTEXT_NOTE,
            "source_note": XM_VOLUME_NOTE if broker else VOLUME_SOURCE_NOTE,
            "reason": reason,
        },
        "headline": {"label": "Insufficient data for a cross-timeframe picture",
                     "picture": PICTURE_INSUFFICIENT, "direction": None,
                     "primary_tf": PRIMARY_TF},
        "cautions": [{"kind": "data", "tf": None, "label": "No usable candle history",
                      "detail": reason}],
        "fast_check": fast_check,
        "fast_check_note": FAST_CHECK_NOTE,
        "reason": reason,
        "disclaimer": DISCLAIMER,
        "no_fallback_note": NO_FALLBACK_NOTE_XM if broker else NO_FALLBACK_NOTE,
        "failed": [],
        "generated_at": current.strftime("%Y-%m-%d %H:%M:%S UTC"),
    }
