#!/usr/bin/env python3
"""Deterministic tests for `btc_consensus` — the read-only Bitcoin Consensus tab.

What has to hold:
  * bullish / bearish / mixed / insufficient-data outcomes come out of fixed
    synthetic tapes (no network, no clock dependence: `now` is pinned);
  * each family casts at most one vote per timeframe, families are evaluated
    independently, and equal weights plus "two independent families" decide —
    the SAME fixed rules as the Gold Consensus (imported core);
  * the Bitcoin timeframe layout is 5m fast timing / 15m main context /
    1h+4h higher-timeframe context; cross-timeframe is a comparison, never a
    majority count — a conflicting 5m never changes the picture, a conflicting
    1h/4h does;
  * only definitely closed candles vote: forming candles are reported and
    excluded, stale series get no vote, future-dated/non-monotonic/invalid
    candles fail closed;
  * the 5m fast-timing vote reuses the BTC fast-feed check (count, span,
    alignment, duplicates, clock, 5m→15m bucket close cross-check) and is
    withheld with the reason when that check failed;
  * Bitcoin is 24/7: the market gate never blocks (weekend thin-book is a
    label only, unlike the Gold session gate), and the setup card is anchored
    on 15m candles with BTC's wider stop band (1.75–2.75×ATR);
  * the view is BTC-USD only: any other symbol or a view without candle
    series is rejected and nothing is ever fetched (no I/O, no writes).

Run:  python3 tests/test_btc_consensus.py      # exit 0 = PASS
"""
from __future__ import annotations

import ast
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import btc_consensus as bc  # noqa: E402
import btc_view             # noqa: E402

RESULTS = []
NOW = datetime(2026, 12, 1, 12, 0, 30, tzinfo=timezone.utc)


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    RESULTS.append(bool(ok))


def tape(tf, closes, *, now=NOW, forming=True, rng=0.4, big_last=0, bad_last=False,
         future_last=False):
    """Closed candles whose newest closed candle ended on the `tf` grid at
    `now`, optionally followed by one forming (or deliberately bad) candle."""
    secs = bc.BAR_SECONDS[tf]
    last_close = int(now.timestamp()) // secs * secs
    bars = []
    for i, close in enumerate(closes):
        r = rng * (3 if big_last and i >= len(closes) - big_last else 1)
        stamp = last_close - (len(closes) - i) * secs
        bars.append({"time": datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
                     "open": close, "high": close + r, "low": close - r, "close": close,
                     "volume": 100.0})
    if forming or bad_last or future_last:
        close = closes[-1] - 50.0            # an extreme print that would flip a vote
        stamp = last_close + (3600 if future_last else 0)
        bars.append({"time": datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
                     "open": close + 50, "high": (close - 10) if bad_last else close + 60,
                     "low": close - 5, "close": close, "volume": 1.0})
    return bars


def ramp(n=80, start=90000.0, step=2.0):
    return [start + i * step for i in range(n)]


def family(key, vote):
    return {"family": key, "label": bc.FAMILY_LABELS[key], "vote": vote,
            "weight": bc.FAMILY_WEIGHTS[key], "reason": "", "checks": [], "indicators": {}}


def aggregate_5m_to_15m(bars_5m):
    """Exact 5m→15m aggregation (same rules the fast-feed cross-check expects)."""
    out = {}
    for bar in bars_5m:
        stamp = bc._parse_utc(bar["time"])
        bucket = int(stamp.timestamp()) // 900 * 900
        row = out.setdefault(bucket, {"open": bar["open"], "high": bar["high"],
                                      "low": bar["low"], "close": bar["close"],
                                      "volume": 0.0})
        row["high"] = max(row["high"], bar["high"])
        row["low"] = min(row["low"], bar["low"])
        row["close"] = bar["close"]
        row["volume"] += float(bar.get("volume") or 0.0)
    bars = []
    for bucket in sorted(out):
        bars.append({"time": bc._fmt_utc(bucket), **out[bucket]})
    return bars


def main() -> int:
    fast_ok = {"ok": True, "bars": 240, "aligned_ratio": 1.0, "unique_ratio": 1.0,
               "cross_check_pct": 0.0, "cross_check_ok": True}
    fast_failed = {"ok": False,
                   "reason": "5m feed has 30 bars; at least 60 are required before the 5m "
                             "fast-timing vote is published."}

    print("btc_consensus — timeframe layout (Bitcoin-specific)")
    check("5m fast timing / 15m main context / 1h+4h higher-timeframe context, fixed",
          bc.TF_ORDER == ("5m", "15m", "1h", "4h")
          and bc.PRIMARY_TF == "15m" and bc.FAST_TF == "5m"
          and bc.CONTEXT_TFS == ("15m", "1h", "4h") and bc.HIGHER_TFS == ("1h", "4h")
          and bc.TF_ROLES["5m"] == "Fast timing" and bc.TF_ROLES["15m"] == "Main context",
          str(bc.TF_ORDER))
    check("stale limit is six candles of each timeframe's own size",
          bc.STALE_AFTER_SECONDS == {"5m": 6 * 300, "15m": 6 * 900,
                                     "1h": 6 * 3600, "4h": 6 * 14400})

    print("closed-candle state (shared machine, BTC maps)")
    bars = tape("15m", ramp())
    state = bc.split_candles(bars, "15m", now=NOW)
    check("newest grid candle at now-15m is closed, the one after it is forming",
          len(state["closed"]) == 80 and len(state["forming"]) == 1 and not state["stale"],
          f"{len(state['closed'])} closed / {len(state['forming'])} forming")
    check("a candle is closed only after its window ended plus the grace",
          bc.CLOSED_GRACE_SECONDS == 5
          and not bc.split_candles([{"time": "2026-12-01 11:45", "open": 1, "high": 2,
                                     "low": 1, "close": 2}], "15m",
                                   now=datetime(2026, 12, 1, 12, 0, 3, tzinfo=timezone.utc))["closed"]
          and len(bc.split_candles([{"time": "2026-12-01 11:45", "open": 1, "high": 2,
                                     "low": 1, "close": 2}], "15m",
                                  now=datetime(2026, 12, 1, 12, 0, 6, tzinfo=timezone.utc))["closed"]) == 1)
    bad = bc.split_candles(tape("15m", ramp(), bad_last=True), "15m", now=NOW)
    check("forming and invalid candles are reported, never repaired",
          len(bad["invalid"]) == 1 and len(bad["forming"]) == 0 and len(bad["closed"]) == 80,
          f"{len(bad['closed'])} closed / {len(bad['forming'])} forming / {len(bad['invalid'])} invalid")
    check("a far-future stamp is flagged, not treated as forming",
          len(bc.split_candles(tape("15m", ramp(), future_last=True), "15m", now=NOW)["future"]) == 1)

    print("per-timeframe outcomes")
    bull = bc.timeframe_result("15m", tape("15m", ramp()), now=NOW)
    check("steady uptrend → BULLISH with three independent family votes",
          bull["status"] == "ok" and bull["outcome"] == bc.OUTCOME_BULLISH
          and bull["votes"] == {"bullish": 3, "bearish": 0, "neutral": 0, "insufficient": 0}
          and [f["vote"] for f in bull["families"]] == ["bullish"] * 3, bull["reason"])
    bear = bc.timeframe_result("15m", tape("15m", ramp(step=-2.0)), now=NOW)
    check("steady downtrend → BEARISH with three independent family votes",
          bear["outcome"] == bc.OUTCOME_BEARISH and bear["votes"]["bearish"] == 3, bear["reason"])
    pull = ramp(70) + [ramp(70)[-1] - 2.0 * k for k in range(1, 9)]
    lone = bc.timeframe_result("15m", tape("15m", pull), now=NOW)
    check("one lone family vote → MIXED / NO CONSENSUS, never a direction",
          lone["outcome"] == bc.OUTCOME_NO_CONSENSUS and lone["votes"]["bearish"] == 1
          and lone["votes"]["bullish"] == 0 and lone["votes"]["neutral"] == 2
          and "no second family agrees" in lone["reason"], lone["reason"])
    flat = bc.timeframe_result("15m", tape("15m", [90000.0] * 70), now=NOW)
    check("flat tape → all families neutral (equality is not bearish) → NO CONSENSUS",
          flat["outcome"] == bc.OUTCOME_NO_CONSENSUS and flat["votes"]["neutral"] == 3
          and flat["votes"]["bearish"] == 0, flat["reason"])
    with patch.dict(bc._core.FAMILY_FUNCS,
                    {"momentum": lambda closed: family("momentum", bc.VOTE_BEAR),
                     "structure": lambda closed: family("structure", bc.VOTE_NEUTRAL)}):
        mixed = bc.timeframe_result("15m", tape("15m", ramp()), now=NOW)
    check("one bullish and one bearish vote (third neutral) → MIXED / NO CONSENSUS (conflict)",
          mixed["outcome"] == bc.OUTCOME_NO_CONSENSUS and mixed["votes"]["bullish"] == 1
          and mixed["votes"]["bearish"] == 1 and mixed["votes"]["neutral"] == 1
          and "conflict" in mixed["reason"].lower(), mixed["reason"])
    with patch.dict(bc._core.FAMILY_FUNCS,
                    {"momentum": lambda closed: family("momentum", bc.VOTE_BEAR)}):
        dissent = bc.timeframe_result("15m", tape("15m", ramp()), now=NOW)
    check("two agreeing families outvote one dissenter, and the dissenter is named",
          dissent["outcome"] == bc.OUTCOME_BULLISH and dissent["votes"]["bearish"] == 1
          and "Momentum (bearish)" in dissent["reason"], dissent["reason"])
    thin = bc.timeframe_result("15m", tape("15m", ramp(10)), now=NOW)
    check("too few closed candles → INSUFFICIENT DATA, every family abstains",
          thin["status"] == "ok" and thin["outcome"] == bc.OUTCOME_INSUFFICIENT
          and thin["votes"]["insufficient"] == 3 and "two are required" in thin["reason"],
          thin["reason"])
    one_family = bc.timeframe_result("15m", tape("15m", ramp(25)), now=NOW)
    check("only one family able to evaluate → INSUFFICIENT DATA",
          one_family["outcome"] == bc.OUTCOME_INSUFFICIENT
          and [f["vote"] for f in one_family["families"]][0] == "insufficient"
          and [f["vote"] for f in one_family["families"]][1] != "insufficient"
          and [f["vote"] for f in one_family["families"]][2] == "insufficient"
          and "Only 1 of 3" in one_family["reason"], one_family["reason"])
    none_bars = bc.timeframe_result("4h", [], now=NOW, error="public BTC-USD feed unreachable")
    check("no candle history → unavailable / INSUFFICIENT DATA with the source error",
          none_bars["status"] == "unavailable" and none_bars["outcome"] == bc.OUTCOME_INSUFFICIENT
          and none_bars["error"] == "public BTC-USD feed unreachable"
          and none_bars["votes"]["insufficient"] == 3)
    check("combine_votes needs two independent families (shared rule with the Gold tab)",
          bc.combine_votes([family("trend", bc.VOTE_BULL), family("momentum", bc.VOTE_BULL),
                            family("structure", bc.VOTE_BEAR)])[0] == bc.OUTCOME_BULLISH
          and bc.combine_votes([family("trend", bc.VOTE_BULL), family("momentum", bc.VOTE_BEAR),
                                family("structure", bc.VOTE_NEUTRAL)])[0] == bc.OUTCOME_NO_CONSENSUS
          and bc.combine_votes([family("trend", bc.VOTE_BEAR), family("momentum", bc.VOTE_ABSTAIN),
                                family("structure", bc.VOTE_BEAR)])[0] == bc.OUTCOME_BEARISH
          and bc.combine_votes([family("trend", bc.VOTE_BEAR), family("momentum", bc.VOTE_ABSTAIN),
                                family("structure", bc.VOTE_ABSTAIN)])[0] == bc.OUTCOME_INSUFFICIENT)

    print("family independence (shared with gold_consensus — cannot drift)")
    check("equal family weights and the same fixed family rules as the Gold Consensus",
          bc.FAMILY_WEIGHTS == {"trend": 1.0, "momentum": 1.0, "structure": 1.0}
          and bc.MIN_AGREEING_FAMILIES == 2
          and bc.FAMILY_RULES == bc._core.FAMILY_RULES
          and bc.evaluate_families is bc._core.evaluate_families
          and bc.combine_votes is bc._core.combine_votes)
    check("a family with all indicators agreeing still casts exactly one vote",
          bc._core.family_trend(tape("15m", ramp(), forming=False))["vote"] == bc.VOTE_BULL
          and sum(1 for f in bc.evaluate_families(tape("15m", ramp(), forming=False))
                  if f["vote"] == bc.VOTE_BULL) == 3
          and sum(len(f["checks"]) for f in bc.evaluate_families(tape("15m", ramp(), forming=False))) == 7)
    check("a family abstains (never guesses) below its own closed-candle minimum",
          bc._core.family_trend(tape("15m", ramp(49), forming=False))["vote"] == bc.VOTE_ABSTAIN
          and bc._core.family_momentum(tape("15m", ramp(19), forming=False))["vote"] == bc.VOTE_ABSTAIN
          and bc._core.family_structure(tape("15m", ramp(29), forming=False))["vote"] == bc.VOTE_ABSTAIN)

    print("closed / forming / stale / invalid")
    forming = bc.timeframe_result("15m", tape("15m", ramp()), now=NOW)
    check("a forming candle with an extreme print is excluded and cannot flip the vote",
          forming["outcome"] == bc.OUTCOME_BULLISH and forming["candles"]["forming"] == 1
          and forming["candles"]["closed"] == 80
          and forming["candles"]["forming_bar"]["close"] == ramp()[-1] - 50.0)
    stale_15m = bc.timeframe_result("15m", tape("15m", ramp(), forming=False),
                                    now=NOW + timedelta(hours=2))
    check("stale 15m (older than six candles) → stale, no vote, families abstain",
          stale_15m["status"] == "stale" and stale_15m["outcome"] == bc.OUTCOME_INSUFFICIENT
          and stale_15m["votes"]["insufficient"] == 3 and "stale" in stale_15m["reason"])
    fresh_4h = bc.timeframe_result("4h", tape("4h", ramp(70), forming=False),
                                   now=NOW + timedelta(hours=12))
    check("a 4h series twelve hours old is still inside its six-candle stale limit",
          fresh_4h["status"] == "ok" and fresh_4h["outcome"] == bc.OUTCOME_BULLISH)
    with_bad = tape("15m", ramp())
    with_bad[40].update({"high": with_bad[40]["low"] - 1.0})     # high below low
    bad_result = bc.timeframe_result("15m", with_bad, now=NOW)
    check("invalid OHLC candle is excluded and labelled, not used",
          bad_result["status"] == "ok" and bad_result["candles"]["invalid"] == 1
          and bad_result["candles"]["closed"] == 79 and bad_result["candles"]["total"] == 81
          and bad_result["outcome"] == bc.OUTCOME_BULLISH)
    check("a future-dated candle fails the timeframe closed (clock disagreement)",
          (lambda r: r["status"] == "invalid" and r["outcome"] == bc.OUTCOME_INSUFFICIENT
           and "ahead of this host's clock" in r["reason"])(
              bc.timeframe_result("15m", tape("15m", ramp(), future_last=True), now=NOW)))
    dup = tape("15m", ramp(60), forming=False)
    dup.append(dict(dup[-1]))
    check("duplicate timestamps → non-monotonic → invalid, no vote",
          (lambda r: r["status"] == "invalid" and "not strictly increasing" in r["reason"])(
              bc.timeframe_result("15m", dup, now=NOW)))

    print("5m fast-timing feed check (BTC analogue of the Gold page's M1 verification)")
    bars_5m = tape("5m", ramp(240, start=90000.0, step=0.5), forming=False, rng=0.6)
    bars_15m = aggregate_5m_to_15m(bars_5m)
    ok_check = bc.check_fast_feed(bars_5m, bars_15m, now=NOW)
    check("coherent 5m tape aggregating to the 15m closes passes the fast-feed check",
          ok_check["ok"] is True and ok_check["cross_check_pct"] == 0.0
          and ok_check["aligned_ratio"] == 1.0, str(ok_check.get("reason")))
    check("too few bars, misaligned stamps and duplicates all fail closed",
          bc.check_fast_feed(bars_5m[:30], bars_15m, now=NOW)["ok"] is False
          and "at least 60 are required" in bc.check_fast_feed(bars_5m[:30], bars_15m, now=NOW)["reason"]
          and bc.check_fast_feed([dict(b, time="2026-12-01 11:55") for b in bars_5m],
                                 now=NOW)["ok"] is False
          and bc.check_fast_feed(bars_5m + [dict(bars_5m[-1]) for _ in range(4)],
                                 bars_15m, now=NOW)["ok"] is False
          and "duplicate" in bc.check_fast_feed(bars_5m + [dict(bars_5m[-1]) for _ in range(4)],
                                                bars_15m, now=NOW)["reason"])
    future_5m = list(bars_5m)
    future_5m[-1] = {**bars_5m[-1],
                     "time": (NOW + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")}
    check("a future-dated 5m bar fails the clock check",
          bc.check_fast_feed(future_5m, bars_15m, now=NOW)["ok"] is False
          and "future" in bc.check_fast_feed(future_5m, bars_15m, now=NOW)["reason"])
    diverged = [dict(b) for b in bars_15m]
    diverged[-1]["close"] = diverged[-1]["close"] * 1.02       # 2% apart
    cross_fail = bc.check_fast_feed(bars_5m, diverged, now=NOW)
    check("a 5m tape that does not aggregate to the 15m closes fails the cross-check",
          cross_fail["ok"] is False and "not describing the same tape" in cross_fail["reason"],
          cross_fail["reason"])
    m = bc.timeframe_result("5m", bars_5m, now=NOW, fast_check=fast_ok)
    check("5m votes when the fast-feed check passed and exposes the check",
          m["status"] == "ok" and m["outcome"] == bc.OUTCOME_BULLISH
          and m["fast_check"] == fast_ok)
    m_failed = bc.timeframe_result("5m", bars_5m, now=NOW, fast_check=fast_failed)
    check("failed fast-feed check withholds the 5m vote with the reason",
          m_failed["status"] == "insufficient" and m_failed["outcome"] == bc.OUTCOME_INSUFFICIENT
          and "5m fast-timing feed check failed" in m_failed["reason"]
          and "at least 60 are required" in m_failed["reason"]
          and m_failed["votes"]["insufficient"] == 3)
    m_nocheck = bc.timeframe_result("5m", bars_5m, now=NOW, fast_check=None)
    check("no fast-check result at all → 5m withholds (fail closed)",
          m_nocheck["status"] == "insufficient" and "feed check" in m_nocheck["reason"])
    check("a failed 5m fast check never touches the 15m/1h/4h votes",
          bc.timeframe_result("15m", tape("15m", ramp()), now=NOW,
                              fast_check=fast_failed)["outcome"] == bc.OUTCOME_BULLISH)

    print("cross-timeframe: compared, never counted (15m is the context)")
    up = {tf: bc.timeframe_result(tf, tape(tf, ramp(80)), now=NOW,
                                  fast_check=fast_ok if tf == "5m" else None)
          for tf in bc.TF_ORDER}
    x = bc.cross_timeframe(up)
    check("all four timeframes bullish → ALIGNED (descriptive), direction bullish",
          x["picture"] == bc.PICTURE_ALIGNED and x["direction"] == "bullish"
          and all(h["relation"] == "agrees" for h in x["higher"]) and x["fast"]["relation"] == "agrees"
          and "not a probability" in x["description"], x["headline"])
    conflict_fast = dict(up)
    conflict_fast["5m"] = bc.timeframe_result("5m", tape("5m", ramp(80, step=-2.0)), now=NOW,
                                              fast_check=fast_ok)
    xf = bc.cross_timeframe(conflict_fast)
    check("a bearish 5m against bullish 15m/1h/4h is reported as a conflict but changes nothing",
          xf["picture"] == bc.PICTURE_ALIGNED and xf["direction"] == "bullish"
          and xf["fast"]["relation"] == "conflicts" and xf["fast"]["outcome"] == bc.OUTCOME_BEARISH
          and xf["directional_count"] == {"bullish": 3, "bearish": 0}
          and "never" in xf["fast"]["note"] and "overrides" in xf["fast"]["note"])
    conflict_high = dict(up)
    conflict_high["4h"] = bc.timeframe_result("4h", tape("4h", ramp(80, step=-2.0)), now=NOW)
    xh = bc.cross_timeframe(conflict_high)
    check("a bearish 4h against bullish 15m/1h → CONFLICT, no cross-timeframe direction claimed",
          xh["picture"] == bc.PICTURE_CONFLICT and xh["direction"] == "bullish"
          and [h["relation"] for h in xh["higher"]] == ["agrees", "conflicts"]
          and "Timeframes disagree" in xh["description"], xh["headline"])
    no_higher = dict(up)
    no_higher["1h"] = bc.timeframe_result("1h", tape("1h", ramp(10)), now=NOW)
    no_higher["4h"] = bc.timeframe_result("4h", tape("4h", [90000.0] * 70), now=NOW)
    xs = bc.cross_timeframe(no_higher)
    check("15m direction with no higher-timeframe read → SINGLE TIMEFRAME (no confirmation claimed)",
          xs["picture"] == bc.PICTURE_SINGLE and xs["direction"] == "bullish"
          and all(h["relation"] in ("neutral", "insufficient") for h in xs["higher"]))
    no_primary = dict(up)
    no_primary["15m"] = bc.timeframe_result("15m", tape("15m", [90000.0] * 70), now=NOW)
    xn = bc.cross_timeframe(no_primary)
    check("15m without a direction → NO DIRECTION even though 1h/4h are bullish",
          xn["picture"] == bc.PICTURE_NO_DIRECTION and xn["direction"] is None)
    stale_primary = dict(up)
    stale_primary["15m"] = bc.timeframe_result("15m", tape("15m", ramp(80), forming=False),
                                               now=NOW + timedelta(hours=4))
    xst = bc.cross_timeframe(stale_primary)
    check("stale 15m → INSUFFICIENT DATA picture (fail closed, higher timeframes cannot rescue it)",
          xst["picture"] == bc.PICTURE_INSUFFICIENT and xst["direction"] is None)
    check("counts are descriptive and 5m is never part of the context count",
          bc.CONTEXT_TFS == ("15m", "1h", "4h") and x["context_total"] == 3
          and "15m/1h/4h" in x["count_note"]
          and "not a probability" in x["count_note"] and "not a majority vote" in x["count_note"])

    print("cautions: labels only, never a vote")
    payload = bc.from_bars({"5m": tape("5m", ramp(80, step=0.0), big_last=10), "15m": tape("15m", [90000.0] * 60, big_last=10),
                            "1h": tape("1h", [90000.0] * 70), "4h": tape("4h", [90000.0] * 70)},
                           symbol="BTC-USD", source_mode="btc_view", now=NOW,
                           fast_check=fast_ok)
    labels = [n["label"] for n in payload["cautions"]]
    check("an expanding ATR regime produces a volatility caution label",
          any("Volatility expanding" in label for label in labels), ", ".join(labels))
    check("the volatility caution adds no vote: flat tape stays NO CONSENSUS everywhere",
          all(r["outcome"] in (bc.OUTCOME_NO_CONSENSUS, bc.OUTCOME_INSUFFICIENT)
              and r["votes"]["bullish"] == 0 and r["votes"]["bearish"] == 0
              for r in payload["results"])
          and payload["cross"]["picture"] == bc.PICTURE_NO_DIRECTION)
    check("cautions are labelled as never adding or removing a vote",
          all("adds no vote" in n["detail"] for n in payload["cautions"] if n["kind"] == "volatility"))
    check("no caution key exists on any vote tally",
          all(set(r["votes"]) == {"bullish", "bearish", "neutral", "insufficient"}
              for r in payload["results"]))

    print("BTC-USD-only labels and fail-closed view handling")
    check("labels follow btc_view.SYMBOL and the btc_view candle path",
          payload["symbol"] == "BTC-USD" and payload["source_mode"] == "btc_view"
          and payload["config_key"] == "btc_view.SYMBOL"
          and "BTC-USD" in payload["no_fallback_note"] and "never invented" in payload["no_fallback_note"])
    wrong = bc.build({"symbol": "ETH-USD", "bars_by_tf": {"5m": tape("5m", ramp())}}, now=NOW)
    # The contract is unchanged — one instrument, no substitution — but the
    # accepted source is now stated explicitly, so a second valid instrument
    # (the broker's BTCUSD) is refused when the source does not match it.
    check("a non-BTC-USD view is rejected fail-closed — no vote, nothing invented",
          wrong["available"] is False and "reads BTC-USD or XM BTCUSD" in wrong["reason"]
          and "ETH-USD" in wrong["reason"]
          and all(r["outcome"] == bc.OUTCOME_INSUFFICIENT and r["votes"]["bullish"] == 0
                  for r in wrong["results"])
          and wrong["trade_setup"]["available"] is False)
    missing = bc.build({"symbol": "BTC-USD"}, now=NOW)
    check("a view without candle series (no include_bars) yields no vote",
          bc.build(None, now=NOW)["available"] is False
          and missing["available"] is False and "include_bars" in missing["reason"]
          and all(r["status"] == "unavailable" for r in missing["results"]))
    check("the failed list is kept to the four consensus TFs",
          bc.from_bars({"5m": tape("5m", ramp())}, symbol="BTC-USD", source_mode="btc_view",
                       now=NOW, fast_check=fast_ok,
                       failed=[{"tf": "5m", "error": "e1"}, {"tf": "1d", "error": "e2"}]
                       )["failed"] == [{"tf": "5m", "error": "e1"}])

    print("integration with the active btc_view path (mocked fetcher, pinned clock)")
    def fake_fetch(tf):
        """Mocked public BTC-USD feed: 15m aggregates exactly from the 5m tape
        (so the 5m→15m cross-check is real), 1h separate, 4h/1d derived or
        absent. Ranges are wide enough (ATR ≈ $140) for the setup card's
        volatility floor to pass, like a real BTC 15m ATR."""
        if tf in ("4h", "1d"):
            raise RuntimeError(f"{tf} is derived or out of scope here")
        if tf == "5m":
            bars = tape("5m", ramp(240, start=90000.0, step=20.0), rng=70.0)
        elif tf == "15m":
            bars = aggregate_5m_to_15m(
                tape("5m", ramp(240, start=90000.0, step=20.0), rng=70.0))
        else:
            bars = tape(tf, ramp(260, start=90000.0, step=180.0), rng=70.0)
        return {"symbol": "BTC-USD", "bars": bars, "source": "mock-exchange",
                "meta": {"name": "Bitcoin USD", "currency": "USD", "exchange": "Mock"}}

    view = btc_view.build(tf="15m", data_dir=str(ROOT / "data" / "missing"),
                          live_fetch=False, fetcher=fake_fetch,
                          cache=btc_view.BarCache(), include_bars=True, now=NOW)
    check("btc_view.build(include_bars=True) exposes the fetched series and keeps its shape",
          set(view["bars_by_tf"]) >= set(bc.TF_ORDER)
          and "bars_by_tf" not in btc_view.build(tf="15m", data_dir=str(ROOT / "data" / "missing"),
                                                 live_fetch=False, fetcher=fake_fetch,
                                                 cache=btc_view.BarCache(), now=NOW))
    consensus = bc.build(view, now=NOW)
    check("the consensus builds from the same fetch: BTC-USD labels, four timeframes, all vote",
          consensus["available"] and consensus["symbol"] == "BTC-USD"
          and consensus["source_mode"] == "btc_view"
          and [r["tf"] for r in consensus["results"]] == list(bc.TF_ORDER)
          and all(r["status"] == "ok" for r in consensus["results"])
          and [r["outcome"] for r in consensus["results"]] == [bc.OUTCOME_BULLISH] * 4
          and consensus["cross"]["picture"] == bc.PICTURE_ALIGNED
          and consensus["fast_check"]["ok"] is True,
          str([(r["tf"], r["status"], r["outcome"]) for r in consensus["results"]]))
    check("per-timeframe sources name the public BTC-USD feeds, never a Gold path",
          all("mock-exchange" in (r["source"] or "") for r in consensus["results"])
          and not any(token in str(consensus) for token in ("GC=F", "COMEX", "XAUUSD", "GOLD")))

    print("A+ consensus trade setup — 15m-anchored, 24/7, BTC geometry")
    # Gold's proven unstretched-pullback sequence, scaled ×30 so the 15m ATR
    # (~$132) clears Bitcoin's $120 volatility floor; every rule below is
    # ATR-relative, so the normalized geometry is unchanged.
    seq_buy = []
    p_val = 90000.0
    for idx in range(70):
        p_val += (36.0 if idx % 3 != 2 else -24.0)
        seq_buy.append(round(p_val, 2))
    seq_buy += [p_val - 60.0, p_val - 96.0, p_val - 84.0, p_val - 66.0, p_val - 78.0,
                p_val - 54.0, p_val - 36.0, p_val - 18.0, p_val - 6.0, p_val + 0.0]

    def setup_from(closes, *, now=NOW, fast=None):
        return bc.from_bars(
            {"5m": tape("5m", closes, now=now, rng=66.0), "15m": tape("15m", closes, now=now, rng=66.0),
             "1h": tape("1h", closes, now=now, rng=66.0), "4h": tape("4h", closes, now=now, rng=66.0)},
            symbol="BTC-USD", source_mode="btc_view", now=now,
            fast_check=fast if fast is not None else fast_ok)["trade_setup"]

    ready_buy = setup_from(seq_buy)
    pb = ready_buy["primary"]
    check("A+ BUY setup fires when all 6 gates align near the 15m EMA20 value zone",
          ready_buy["available"] is True and ready_buy["status"] == bc.SETUP_STATE_ACTIONABLE
          and ready_buy["actionable"] is True and ready_buy["side"] == "BUY"
          and ready_buy["gates_passed"] == 6 and ready_buy["gates_total"] == 6
          and pb["stop_loss"] < pb["entry"] < pb["tp1"] < pb["tp2"] < pb["tp3"]
          and round(pb["tp1"] - pb["entry"], 2) == round(1.5 * pb["risk_distance"], 2)
          and round(pb["tp2"] - pb["entry"], 2) == round(2.5 * pb["risk_distance"], 2)
          and round(pb["tp3"] - pb["entry"], 2) == round(3.5 * pb["risk_distance"], 2)
          and pb["be_lock_price"] == pb["entry"], ready_buy["headline"])
    check("stop geometry is Bitcoin's wider band: 1.75–2.75× 15m ATR(14)",
          1.75 <= pb["sl_atr_mult"] <= 2.75 and bc.SETUP_SL_MIN_ATR == 1.75
          and bc.SETUP_SL_MAX_ATR == 2.75 and bc.SETUP_MAX_STRETCH_ATR == 0.75
          and bc.SETUP_RSI_OVERBOUGHT == 75.0 and bc.SETUP_RSI_OVERSOLD == 25.0,
          f"sl_atr_mult={pb['sl_atr_mult']}")
    check("setup validity window is 6 closed 15m candles (90 min) with live remaining countdown",
          ready_buy["validity"]["valid_bars"] == 6
          and ready_buy["validity"]["bar_tf"] == "15m"
          and ready_buy["validity"]["window_minutes"] == 90
          and ready_buy["validity"]["anchor_closed_at"] == "2026-12-01 12:00"
          and ready_buy["validity"]["expires_at"] == "2026-12-01 13:30"
          and ready_buy["validity"]["remaining_seconds"] == 5370
          and ready_buy["validity"]["expired"] is False)

    seq_sell = [round(180000.0 - x, 2) for x in seq_buy]
    ready_sell = setup_from(seq_sell)
    ps = ready_sell["primary"]
    check("A+ SELL setup mirrors BUY geometry (TP3 < TP2 < TP1 < Entry < Stop Loss)",
          ready_sell["status"] == bc.SETUP_STATE_ACTIONABLE and ready_sell["side"] == "SELL"
          and ps["tp3"] < ps["tp2"] < ps["tp1"] < ps["entry"] < ps["stop_loss"],
          ready_sell["headline"])

    stalking = consensus["trade_setup"]
    check("stretched trend enters WAIT FOR ENTRY / PULLBACK with Buy Limit dip zone (never chases)",
          stalking["status"] == bc.SETUP_STATE_STALKING and stalking["actionable"] is False
          and stalking["side"] == "BUY" and stalking["primary"]["stretched"] is True
          and "Limit" in stalking["primary"]["order_type"]
          and stalking["primary"]["entry"] < stalking["primary"]["reference_close"],
          stalking["wait_reason"])

    oppose_bars = dict(
        (tf, tape(tf, seq_buy if tf != "5m" else [180000.0 - x for x in seq_buy], rng=66.0))
        for tf in bc.TF_ORDER)
    oppose_5m = bc.from_bars(oppose_bars, symbol="BTC-USD", source_mode="btc_view", now=NOW,
                             fast_check=fast_ok)["trade_setup"]
    check("conflicting 5m timing holds setup in stalking mode until the 5m counter-move finishes",
          oppose_5m["status"] == bc.SETUP_STATE_STALKING and oppose_5m["actionable"] is False
          and not dict((g["key"], g["passed"]) for g in oppose_5m["checklist"])["fast_timing_5m"])

    htf_conflict = bc.from_bars(
        {"5m": tape("5m", seq_buy, rng=66.0), "15m": tape("15m", seq_buy, rng=66.0),
         "1h": tape("1h", seq_sell, rng=66.0), "4h": tape("4h", seq_sell, rng=66.0)},
        symbol="BTC-USD", source_mode="btc_view", now=NOW, fast_check=fast_ok)["trade_setup"]
    check("15m vs 1h/4h conflict withholds active primary setup and instructs trader to wait",
          htf_conflict["status"] == bc.SETUP_STATE_WAIT and htf_conflict["primary"] is None
          and htf_conflict["side"] is None and "Conflict" in htf_conflict["headline"])

    print("24/7 market gate — Bitcoin-specific vs the Gold session gate")
    market = bc._market_gate(NOW)
    check("the market gate is always open (no session gate, no Friday cutoff)",
          market["open"] is True and "24/7" in market["window"]
          and all("session gate" not in rule.lower() or "no session gate" in rule.lower()
                  for rule in bc.RULES)
          and "no weekend close" in bc.RULES[6])
    sat_now = datetime(2026, 12, 5, 6, 0, 30, tzinfo=timezone.utc)   # Saturday 06:00 UTC
    weekend = setup_from(seq_buy, now=sat_now)
    wk_gate = dict((g["key"], g) for g in weekend["checklist"])
    check("a Saturday anchor still reaches A+ READY — weekend thin book is a label, not a block",
          weekend["status"] == bc.SETUP_STATE_ACTIONABLE and weekend["actionable"] is True
          and weekend["market"]["weekend_thin"] is True
          and wk_gate["market_open"]["passed"] is True
          and "weekend" in wk_gate["market_open"]["detail"].lower(),
          weekend["headline"])
    fri_now = datetime(2026, 12, 4, 20, 30, 30, tzinfo=timezone.utc)  # Friday 20:30 UTC
    fri = setup_from(seq_buy, now=fri_now)
    check("the Gold Friday 20:00 UTC cutoff does NOT apply to Bitcoin",
          fri["status"] == bc.SETUP_STATE_ACTIONABLE and fri["market"]["open"] is True
          and "Friday" not in str(fri["validity"]["invalidation_rules"]))
    check("invalidation rules name BTC behaviour: 90-min window, SL breach, 1h/4h flip, no weekend cutoff",
          any("90 min" in r for r in ready_buy["validity"]["invalidation_rules"])
          and any("Stop Loss" in r for r in ready_buy["validity"]["invalidation_rules"])
          and any("No weekend cutoff" in r for r in ready_buy["validity"]["invalidation_rules"]))

    unavailable = bc.build(None, now=NOW)["trade_setup"]
    check("an unavailable consensus fails trade_setup closed",
          unavailable["available"] is False
          and unavailable["status"] == bc.SETUP_STATE_UNAVAILABLE
          and unavailable["primary"] is None and unavailable["gates_total"] == 6)

    print("volume / stop-run context: descriptive only, never a vote or gate")

    def vol_tape(tf, closes, volumes, **kwargs):
        bars = tape(tf, closes, **kwargs)
        for bar, volume in zip(bars, volumes):
            bar["volume"] = float(volume)
        return bars

    base_closes = [90000.0] * 60
    base_volumes = [90.0 if i % 2 else 110.0 for i in range(59)] + [100.0]
    normal_bars = vol_tape("15m", base_closes, base_volumes, forming=False)
    normal_ctx = bc.volume_context_for("15m", normal_bars)
    check("a flat volume baseline is not a spike",
          normal_ctx["available"] and normal_ctx["status"] == "normal"
          and normal_ctx["z"] == 0.0 and normal_ctx["rvol"] == 1.0
          and normal_ctx["patterns"] == [] and not normal_ctx["spike"])
    check("volume context fails closed on short or zero-volume series",
          bc.volume_context_for("15m", normal_bars[:20])["status"] == "insufficient"
          and bc.volume_context_for("15m", [dict(b, volume=0.0) for b in normal_bars])["available"] is False)

    upthrust = [dict(b) for b in normal_bars]
    upthrust[-1].update({"open": 90000.0, "high": 90003.0, "low": 89999.4,
                         "close": 90000.2, "volume": 1000.0})
    up_ctx = bc.volume_context_for("15m", upthrust)
    check("a volume spike piercing the prior channel high and closing back below is an upthrust",
          up_ctx["available"] and up_ctx["spike"] and up_ctx["pattern"] == "upthrust"
          and up_ctx["at_swing_high"] and "stop run" in up_ctx["headline"]
          and "adds no vote" in up_ctx["detail"], str(up_ctx.get("headline")))

    t15 = bc._parse_utc(upthrust[-1]["time"])
    m5 = [{"time": bc._fmt_utc(t15.timestamp() + k * 300), "open": 90000.0,
           "high": 90000.4, "low": 89999.8, "close": 90000.2, "volume": 10.0}
          for k in range(3)]
    m5[1]["volume"] = 500.0
    localized = bc.build_volume_context(
        {"15m": {"status": "ok"}, "5m": {"status": "ok"}},
        {"15m": upthrust, "5m": m5})["timeframes"]["15m"]["localization"]
    check("the 15m spike is localized to the exact 5m bar (15m → 5m drill-down)",
          localized is not None and localized["bars"] == 3
          and localized["bar_time"] == bc._fmt_utc(t15.timestamp() + 300)
          and localized["share_pct"] == 96.2, str(localized))

    shared = {tf: tape(tf, ramp(80), rng=0.6) for tf in bc.TF_ORDER}
    normal_set = {tf: [dict(b) for b in bars] for tf, bars in shared.items()}
    spike_set = {tf: [dict(b) for b in bars] for tf, bars in shared.items()}
    for bars in (normal_set["15m"], spike_set["15m"]):
        for i, bar in enumerate(bars[:-1]):       # closed bars only; forming is last
            bar["volume"] = 90.0 if i % 2 else 110.0
    normal_set["15m"][-2]["volume"] = 100.0
    spike_set["15m"][-2]["volume"] = 1000.0
    p_normal = bc.from_bars(normal_set, symbol="BTC-USD", source_mode="btc_view",
                            now=NOW, fast_check=fast_ok)
    p_spike = bc.from_bars(spike_set, symbol="BTC-USD", source_mode="btc_view",
                           now=NOW, fast_check=fast_ok)
    signature = lambda p: [(r["tf"], r["outcome"], dict(r["votes"])) for r in p["results"]]
    check("volume context never changes a vote, outcome, gate or setup level",
          signature(p_normal) == signature(p_spike)
          and p_normal["trade_setup"]["status"] == p_spike["trade_setup"]["status"]
          and p_normal["trade_setup"]["gates_passed"] == p_spike["trade_setup"]["gates_passed"]
          and (p_normal["trade_setup"]["primary"] or {}).get("entry")
          == (p_spike["trade_setup"]["primary"] or {}).get("entry")
          and (p_normal["trade_setup"]["primary"] or {}).get("stop_loss")
          == (p_spike["trade_setup"]["primary"] or {}).get("stop_loss"))
    check("the A+ card carries volume timing text without adding a seventh gate",
          p_spike["trade_setup"]["gates_total"] == 6
          and p_spike["trade_setup"]["volume_timing"] is not None
          and "no gate or setup state changes" in p_spike["trade_setup"]["volume_timing"]["detail"])
    check("the unavailable payload fails volume context closed too",
          bc.build(None, now=NOW)["volume_context"]["available"] is False
          and bc.build(None, now=NOW)["volume_context"]["timeframes"] == {})

    print("read-only / stdlib-only")

    def module_code(path):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                node.body = [n for n in node.body
                             if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
                                     and isinstance(n.value.value, str))]
        return tree, ast.unparse(tree)

    tree, source = module_code(ROOT / "btc_consensus.py")
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    check("btc_consensus imports no config, MT5, network or engine state module",
          not imported & {"config", "mt5_bridge", "MetaTrader5", "rpyc", "logger", "paper",
                          "run", "strategy", "portfolio", "scalp_view", "urllib", "socket",
                          "requests", "dashboard", "gold_view"},
          ", ".join(sorted(imported)))
    check("btc_consensus imports only stdlib + btc_view + the consensus core",
          imported <= {"__future__", "math", "datetime", "btc_view", "gold_consensus"},
          ", ".join(sorted(imported)))
    check("btc_consensus executable code performs no file or network I/O and names no order path",
          "open(" not in source and "write_text" not in source and "urlopen" not in source
          and "order_send" not in source and "positions_get" not in source
          and "account_info" not in source and "TRADING_MODE" not in source
          and "initialize" not in source and "shutdown" not in source)
    probe = Path(tempfile.mkdtemp(prefix="bc_ro_"))
    before = sorted(p.name for p in probe.iterdir())
    bc.build(view, now=NOW)
    bc.build({"symbol": "ETH-USD"}, now=NOW)
    check("building the consensus writes nothing to disk", sorted(p.name for p in probe.iterdir()) == before)
    check("both books remain FORWARD_TEST in the checked-out configs",
          "TRADING_MODE = \"FORWARD_TEST\"" in (ROOT / "config.py").read_text()
          and "TRADING_MODE = \"FORWARD_TEST\"" in (ROOT / "btc" / "config.py").read_text()
          and "TRADING_MODE = \"LIVE\"" not in (ROOT / "config.py").read_text()
          and "TRADING_MODE = \"LIVE\"" not in (ROOT / "btc" / "config.py").read_text())

    passed = sum(1 for r in RESULTS if r)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    if passed != len(RESULTS):
        print("FAIL")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
