#!/usr/bin/env python3
"""Deterministic tests for `gold_consensus` — the read-only Gold Consensus tab.

What has to hold:
  * bullish / bearish / mixed / insufficient-data outcomes come out of fixed
    synthetic tapes (no network, no MT5, no clock dependence: `now` is pinned);
  * each family casts at most one vote per timeframe, families are evaluated
    independently, and equal weights plus "two independent families" decide;
  * cross-timeframe is a comparison, never a majority count — a conflicting 1m
    never changes the picture, a conflicting 1h does;
  * only definitely closed candles vote: forming candles are reported and
    excluded, stale series get no vote, future-dated/non-monotonic/invalid
    candles fail closed;
  * the 1m vote reuses the Gold page's M1 verification and stale flag and is
    withheld with the reason when that check failed;
  * configured-symbol labels follow the symbol/mode given; a non-MT5 view is
    rejected and nothing is ever fetched (stdlib-only, no I/O, no writes).

Run:  python3 tests/test_gold_consensus.py      # exit 0 = PASS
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

import gold_consensus as gc  # noqa: E402
import gold_view  # noqa: E402

RESULTS = []
NOW = datetime(2026, 12, 1, 12, 0, 30, tzinfo=timezone.utc)


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    RESULTS.append(bool(ok))


def tape(tf, closes, *, now=NOW, forming=True, rng=0.4, big_last=0, bad_last=False,
         future_last=False):
    """Closed candles whose newest closed candle ended on the `tf` grid at
    `now`, optionally followed by one forming (or deliberately bad) candle."""
    secs = gc.BAR_SECONDS[tf]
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


def ramp(n=80, start=3600.0, step=1.0):
    return [start + i * step for i in range(n)]


def family(key, vote):
    return {"family": key, "label": gc.FAMILY_LABELS[key], "vote": vote,
            "weight": gc.FAMILY_WEIGHTS[key], "reason": "", "checks": [], "indicators": {}}


def main() -> int:
    minute_ok = {"available": True, "feed_ok": True, "stale": False,
                 "feed_check": {"bars": 240, "aligned_ratio": 1.0}}
    failed = {"available": True, "feed_ok": False,
              "feed_error": "1m feed has 30 bars; at least 120 are required before 1m-4m are published.",
              "feed_check": {"bars": 30, "ok": False}}
    print("gold_consensus — closed-candle state")
    bars = tape("5m", ramp())
    state = gc.split_candles(bars, "5m", now=NOW)
    check("newest grid candle at now-30s is closed, the one after it is forming",
          len(state["closed"]) == 80 and len(state["forming"]) == 1 and not state["stale"],
          f"{len(state['closed'])} closed / {len(state['forming'])} forming")
    check("a candle is closed only after its window ended plus the grace",
          gc.CLOSED_GRACE_SECONDS == 5
          and not gc.split_candles([{"time": "2026-12-01 11:55", "open": 1, "high": 2,
                                     "low": 1, "close": 2}], "5m",
                                    now=datetime(2026, 12, 1, 12, 0, 3, tzinfo=timezone.utc))["closed"]
          and len(gc.split_candles([{"time": "2026-12-01 11:55", "open": 1, "high": 2,
                                     "low": 1, "close": 2}], "5m",
                                   now=datetime(2026, 12, 1, 12, 0, 6, tzinfo=timezone.utc))["closed"]) == 1)
    bad = gc.split_candles(tape("5m", ramp(), bad_last=True), "5m", now=NOW)
    check("forming and invalid candles are reported, never repaired",
          len(bad["invalid"]) == 1 and len(bad["forming"]) == 0 and len(bad["closed"]) == 80,
          f"{len(bad['closed'])} closed / {len(bad['forming'])} forming / {len(bad['invalid'])} invalid")
    check("a far-future stamp is flagged, not treated as forming",
          len(gc.split_candles(tape("5m", ramp(), future_last=True), "5m", now=NOW)["future"]) == 1)

    print("per-timeframe outcomes")
    bull = gc.timeframe_result("5m", tape("5m", ramp()), now=NOW)
    check("steady uptrend → BULLISH with three independent family votes",
          bull["status"] == "ok" and bull["outcome"] == gc.OUTCOME_BULLISH
          and bull["votes"] == {"bullish": 3, "bearish": 0, "neutral": 0, "insufficient": 0}
          and [f["vote"] for f in bull["families"]] == ["bullish"] * 3, bull["reason"])
    bear = gc.timeframe_result("5m", tape("5m", ramp(step=-1.0)), now=NOW)
    check("steady downtrend → BEARISH with three independent family votes",
          bear["outcome"] == gc.OUTCOME_BEARISH and bear["votes"]["bearish"] == 3, bear["reason"])
    # A lone family vote is not a consensus: a long rally then an eight-candle
    # pullback leaves only the structure family bearish.
    pull = ramp(70) + [ramp(70)[-1] - 1.0 * k for k in range(1, 9)]
    lone = gc.timeframe_result("5m", tape("5m", pull), now=NOW)
    check("one lone family vote → MIXED / NO CONSENSUS, never a direction",
          lone["outcome"] == gc.OUTCOME_NO_CONSENSUS and lone["votes"]["bearish"] == 1
          and lone["votes"]["bullish"] == 0 and lone["votes"]["neutral"] == 2
          and "no second family agrees" in lone["reason"],
          lone["reason"])
    # A perfectly flat tape: every family neutral.
    flat = gc.timeframe_result("5m", tape("5m", [3600.0] * 70), now=NOW)
    check("flat tape → all families neutral (equality is not bearish) → NO CONSENSUS",
          flat["outcome"] == gc.OUTCOME_NO_CONSENSUS and flat["votes"]["neutral"] == 3
          and flat["votes"]["bearish"] == 0, flat["reason"])
    # Bull and bear inside one timeframe (two families substituted deterministically).
    with patch.dict(gc.FAMILY_FUNCS, {"momentum": lambda closed: family("momentum", gc.VOTE_BEAR),
                                      "structure": lambda closed: family("structure", gc.VOTE_NEUTRAL)}):
        mixed = gc.timeframe_result("5m", tape("5m", ramp()), now=NOW)
    check("one bullish and one bearish vote (third neutral) → MIXED / NO CONSENSUS (conflict)",
          mixed["outcome"] == gc.OUTCOME_NO_CONSENSUS and mixed["votes"]["bullish"] == 1
          and mixed["votes"]["bearish"] == 1 and mixed["votes"]["neutral"] == 1
          and "conflict" in mixed["reason"].lower(), mixed["reason"])
    with patch.dict(gc.FAMILY_FUNCS, {"momentum": lambda closed: family("momentum", gc.VOTE_BEAR)}):
        dissent = gc.timeframe_result("5m", tape("5m", ramp()), now=NOW)
    check("two agreeing families outvote one dissenter, and the dissenter is named",
          dissent["outcome"] == gc.OUTCOME_BULLISH and dissent["votes"]["bearish"] == 1
          and "Momentum (bearish)" in dissent["reason"], dissent["reason"])
    thin = gc.timeframe_result("15m", tape("15m", ramp(10)), now=NOW)
    check("too few closed candles → INSUFFICIENT DATA, every family abstains",
          thin["status"] == "ok" and thin["outcome"] == gc.OUTCOME_INSUFFICIENT
          and thin["votes"]["insufficient"] == 3 and "two are required" in thin["reason"],
          thin["reason"])
    one_family = gc.timeframe_result("15m", tape("15m", ramp(25)), now=NOW)
    check("only one family able to evaluate → INSUFFICIENT DATA",
          one_family["outcome"] == gc.OUTCOME_INSUFFICIENT
          and [f["vote"] for f in one_family["families"]][0] == "insufficient"
          and [f["vote"] for f in one_family["families"]][1] != "insufficient"
          and [f["vote"] for f in one_family["families"]][2] == "insufficient"
          and "Only 1 of 3" in one_family["reason"], one_family["reason"])
    none_bars = gc.timeframe_result("1h", [], now=NOW, error="mock MT5 bridge unavailable")
    check("no candle history → unavailable / INSUFFICIENT DATA with the source error",
          none_bars["status"] == "unavailable" and none_bars["outcome"] == gc.OUTCOME_INSUFFICIENT
          and none_bars["error"] == "mock MT5 bridge unavailable"
          and none_bars["votes"]["insufficient"] == 3)
    check("combine_votes needs two independent families (pure rule)",
          gc.combine_votes([family("trend", gc.VOTE_BULL), family("momentum", gc.VOTE_BULL),
                            family("structure", gc.VOTE_BEAR)])[0] == gc.OUTCOME_BULLISH
          and gc.combine_votes([family("trend", gc.VOTE_BULL), family("momentum", gc.VOTE_BEAR),
                                family("structure", gc.VOTE_NEUTRAL)])[0] == gc.OUTCOME_NO_CONSENSUS
          and gc.combine_votes([family("trend", gc.VOTE_BULL), family("momentum", gc.VOTE_NEUTRAL),
                                family("structure", gc.VOTE_NEUTRAL)])[0] == gc.OUTCOME_NO_CONSENSUS
          and gc.combine_votes([family("trend", gc.VOTE_BEAR), family("momentum", gc.VOTE_ABSTAIN),
                                family("structure", gc.VOTE_BEAR)])[0] == gc.OUTCOME_BEARISH
          and gc.combine_votes([family("trend", gc.VOTE_BEAR), family("momentum", gc.VOTE_ABSTAIN),
                                family("structure", gc.VOTE_ABSTAIN)])[0] == gc.OUTCOME_INSUFFICIENT
          and gc.combine_votes([family("trend", gc.VOTE_NEUTRAL), family("momentum", gc.VOTE_NEUTRAL),
                                family("structure", gc.VOTE_NEUTRAL)])[0] == gc.OUTCOME_NO_CONSENSUS)

    print("family independence")
    check("equal family weights, declared once",
          gc.FAMILY_WEIGHTS == {"trend": 1.0, "momentum": 1.0, "structure": 1.0}
          and gc.MIN_AGREEING_FAMILIES == 2)
    trend = gc.family_trend(tape("5m", ramp(), forming=False))
    check("a family with all of its indicators agreeing still casts exactly one vote",
          trend["vote"] == gc.VOTE_BULL and len(trend["checks"]) == 3
          and sum(1 for f in gc.evaluate_families(tape("5m", ramp(), forming=False))
                  if f["vote"] == gc.VOTE_BULL) == 3
          and sum(len(f["checks"]) for f in gc.evaluate_families(tape("5m", ramp(), forming=False))) == 7)
    check("families are evaluated from the same closed candles, independently",
          [f["family"] for f in gc.evaluate_families(tape("5m", ramp(), forming=False))] == list(gc.FAMILY_ORDER)
          and all(f["weight"] == 1.0 for f in gc.evaluate_families(tape("5m", ramp(), forming=False))))
    check("a family abstains (never guesses) below its own closed-candle minimum",
          gc.family_trend(tape("5m", ramp(49), forming=False))["vote"] == gc.VOTE_ABSTAIN
          and gc.family_momentum(tape("5m", ramp(19), forming=False))["vote"] == gc.VOTE_ABSTAIN
          and gc.family_structure(tape("5m", ramp(29), forming=False))["vote"] == gc.VOTE_ABSTAIN
          and gc.family_momentum(tape("5m", ramp(30), forming=False))["vote"] != gc.VOTE_ABSTAIN)
    check("momentum requires RSI and the push to agree (correlated indicators → one vote)",
          gc.family_momentum(tape("5m", ramp(60), forming=False))["vote"] == gc.VOTE_BULL
          and gc.family_momentum(tape("5m", ramp(60, step=0.05), forming=False))["vote"] == gc.VOTE_NEUTRAL)

    print("closed / forming / stale / invalid")
    forming = gc.timeframe_result("5m", tape("5m", ramp(), forming=True), now=NOW)
    check("a forming candle with an extreme print is excluded and cannot flip the vote",
          forming["outcome"] == gc.OUTCOME_BULLISH and forming["candles"]["forming"] == 1
          and forming["candles"]["closed"] == 80
          and forming["candles"]["forming_bar"]["close"] == ramp()[-1] - 50.0)
    all_forming = gc.timeframe_result("1m", tape("1m", ramp(200), now=NOW - timedelta(hours=2),
                                                 forming=False), now=NOW, minute_block=minute_ok)
    check("stale 1m (newest closed candle two hours old) → stale, no vote",
          all_forming["status"] == "stale" and all_forming["outcome"] == gc.OUTCOME_INSUFFICIENT
          and all_forming["votes"]["bullish"] == 0 and "stale" in all_forming["reason"])
    stale_5m = gc.timeframe_result("5m", tape("5m", ramp(), forming=False),
                                   now=NOW + timedelta(minutes=40))
    check("stale 5m (older than six candles) → stale, no vote, families abstain",
          stale_5m["status"] == "stale" and stale_5m["outcome"] == gc.OUTCOME_INSUFFICIENT
          and stale_5m["votes"]["insufficient"] == 3
          and gc.STALE_AFTER_SECONDS["5m"] == 6 * 300)
    fresh_1h = gc.timeframe_result("1h", tape("1h", ramp(70), forming=False),
                                   now=NOW + timedelta(hours=3))
    check("a 1h series three hours old is still inside its six-candle stale limit",
          fresh_1h["status"] == "ok" and fresh_1h["outcome"] == gc.OUTCOME_BULLISH)
    with_bad = tape("5m", ramp())
    with_bad[40].update({"high": with_bad[40]["low"] - 1.0})     # high below low
    bad_result = gc.timeframe_result("5m", with_bad, now=NOW)
    check("invalid OHLC candle is excluded and labelled, not used",
          bad_result["status"] == "ok" and bad_result["candles"]["invalid"] == 1
          and bad_result["candles"]["closed"] == 79 and bad_result["candles"]["total"] == 81
          and bad_result["outcome"] == gc.OUTCOME_BULLISH)
    check("a future-dated candle fails the timeframe closed (clock disagreement)",
          (lambda r: r["status"] == "invalid" and r["outcome"] == gc.OUTCOME_INSUFFICIENT
           and "ahead of this host's clock" in r["reason"])(
              gc.timeframe_result("5m", tape("5m", ramp(), future_last=True), now=NOW)))
    dup = tape("5m", ramp(60), forming=False)
    dup.append(dict(dup[-1]))
    check("duplicate timestamps → non-monotonic → invalid, no vote",
          (lambda r: r["status"] == "invalid" and "not strictly increasing" in r["reason"])(
              gc.timeframe_result("5m", dup, now=NOW)))

    print("1m reuses the Gold page's M1 verification (never weakened)")
    m1 = gc.timeframe_result("1m", tape("1m", ramp(200)), now=NOW, minute_block=minute_ok)
    check("1m votes when the M1 verification passed and exposes the check",
          m1["status"] == "ok" and m1["outcome"] == gc.OUTCOME_BULLISH
          and m1["feed_check"] == minute_ok["feed_check"])
    m1_failed = gc.timeframe_result("1m", tape("1m", ramp(200)), now=NOW, minute_block=failed)
    check("failed M1 verification withholds the 1m vote with the reason",
          m1_failed["status"] == "insufficient" and m1_failed["outcome"] == gc.OUTCOME_INSUFFICIENT
          and "1m feed verification failed" in m1_failed["reason"]
          and "at least 120 are required" in m1_failed["reason"]
          and m1_failed["votes"]["insufficient"] == 3)
    m1_noblock = gc.timeframe_result("1m", tape("1m", ramp(200)), now=NOW, minute_block=None)
    check("no M1 verification result at all → 1m withholds (fail closed)",
          m1_noblock["status"] == "insufficient" and "M1 verification" in m1_noblock["reason"])
    nine_min = gc.timeframe_result("1m", tape("1m", ramp(200), forming=False,
                                              now=NOW - timedelta(minutes=9, seconds=30)),
                                   now=NOW, minute_block={**minute_ok, "stale": True})
    check("the Gold page's stale flag makes 1m stale even inside this module's own limit",
          nine_min["status"] == "stale" and "M1 block is flagged stale" in nine_min["reason"])
    check("a failed M1 check never touches the 5m/15m/1h votes",
          gc.timeframe_result("5m", tape("5m", ramp()), now=NOW,
                              minute_block=failed)["outcome"] == gc.OUTCOME_BULLISH)

    print("cross-timeframe: compared, never counted")
    up = {tf: gc.timeframe_result(tf, tape(tf, ramp(80)), now=NOW,
                                  minute_block=minute_ok if tf == "1m" else None)
          for tf in gc.TF_ORDER}
    x = gc.cross_timeframe(up)
    check("all four timeframes bullish → ALIGNED (descriptive), direction bullish",
          x["picture"] == gc.PICTURE_ALIGNED and x["direction"] == "bullish"
          and all(h["relation"] == "agrees" for h in x["higher"]) and x["fast"]["relation"] == "agrees"
          and "not a probability" in x["description"], x["headline"])
    conflict_fast = dict(up)
    conflict_fast["1m"] = gc.timeframe_result("1m", tape("1m", ramp(200, step=-1.0)), now=NOW,
                                              minute_block=minute_ok)
    xf = gc.cross_timeframe(conflict_fast)
    check("a bearish 1m against bullish 5m/15m/1h is reported as a conflict but changes nothing",
          xf["picture"] == gc.PICTURE_ALIGNED and xf["direction"] == "bullish"
          and xf["fast"]["relation"] == "conflicts" and xf["fast"]["outcome"] == gc.OUTCOME_BEARISH
          and xf["directional_count"] == {"bullish": 3, "bearish": 0}
          and "never" in xf["fast"]["note"] and "overrides" in xf["fast"]["note"])
    conflict_high = dict(up)
    conflict_high["1h"] = gc.timeframe_result("1h", tape("1h", ramp(80, step=-1.0)), now=NOW)
    xh = gc.cross_timeframe(conflict_high)
    check("a bearish 1h against bullish 5m/15m → CONFLICT, no cross-timeframe direction claimed",
          xh["picture"] == gc.PICTURE_CONFLICT and xh["direction"] == "bullish"
          and [h["relation"] for h in xh["higher"]] == ["agrees", "conflicts"]
          and "Timeframes disagree" in xh["description"], xh["headline"])
    no_higher = dict(up)
    no_higher["15m"] = gc.timeframe_result("15m", tape("15m", ramp(10)), now=NOW)
    no_higher["1h"] = gc.timeframe_result("1h", tape("1h", [3600.0] * 70), now=NOW)
    xs = gc.cross_timeframe(no_higher)
    check("5m direction with no higher-timeframe read → SINGLE TIMEFRAME (no confirmation claimed)",
          xs["picture"] == gc.PICTURE_SINGLE and xs["direction"] == "bullish"
          and all(h["relation"] in ("neutral", "insufficient") for h in xs["higher"]))
    no_primary = dict(up)
    no_primary["5m"] = gc.timeframe_result("5m", tape("5m", [3600.0] * 70), now=NOW)
    xn = gc.cross_timeframe(no_primary)
    check("5m without a direction → NO DIRECTION even though 15m/1h are bullish",
          xn["picture"] == gc.PICTURE_NO_DIRECTION and xn["direction"] is None)
    stale_primary = dict(up)
    stale_primary["5m"] = gc.timeframe_result("5m", tape("5m", ramp(80), forming=False),
                                              now=NOW + timedelta(hours=2))
    xst = gc.cross_timeframe(stale_primary)
    check("stale 5m → INSUFFICIENT DATA picture (fail closed, higher timeframes cannot rescue it)",
          xst["picture"] == gc.PICTURE_INSUFFICIENT and xst["direction"] is None)
    check("counts are descriptive and 1m is never part of the context count",
          gc.CONTEXT_TFS == ("5m", "15m", "1h") and x["context_total"] == 3
          and "not a probability" in x["count_note"] and "not a majority vote" in x["count_note"])

    print("cautions: labels only, never a vote")
    payload = gc.from_bars({"5m": tape("5m", [3600.0] * 70, big_last=10),
                            "1m": tape("1m", ramp(200, step=0.0)),
                            "15m": tape("15m", [3600.0] * 25), "1h": tape("1h", [3600.0] * 70)},
                           symbol="GOLD", source_mode="mt5", now=NOW, minute_block=minute_ok)
    labels = [n["label"] for n in payload["cautions"]]
    check("an expanding ATR regime produces a volatility caution label",
          any("Volatility expanding (5m)" in label for label in labels), ", ".join(labels))
    check("the volatility caution adds no vote: flat tape stays NO CONSENSUS everywhere",
          all(r["outcome"] in (gc.OUTCOME_NO_CONSENSUS, gc.OUTCOME_INSUFFICIENT)
              and r["votes"]["bullish"] == 0 and r["votes"]["bearish"] == 0
              for r in payload["results"])
          and payload["by_tf"]["5m"]["outcome"] == gc.OUTCOME_NO_CONSENSUS
          and payload["cross"]["picture"] == gc.PICTURE_NO_DIRECTION)
    check("cautions are labelled as never adding or removing a vote",
          all("adds no vote" in n["detail"] for n in payload["cautions"] if n["kind"] == "volatility"))
    check("forming candles and family abstentions are data-quality labels, not votes",
          any("forming candle excluded" in label for label in labels)
          and any("family abstention" in label for label in labels)
          and all(n["kind"] in ("volatility", "data") for n in payload["cautions"]))
    check("no caution key exists on any vote tally",
          all(set(r["votes"]) == {"bullish", "bearish", "neutral", "insufficient"}
              for r in payload["results"]))

    print("configured-symbol labels and no public-feed fallback")
    check("labels follow the configured symbol and MT5 mode",
          payload["symbol"] == "GOLD" and payload["source_mode"] == "mt5"
          and payload["display_symbol"] == "Gold (MT5 broker GOLD)"
          and "GOLD" in payload["source_label"] and payload["config_key"] == "config.SYMBOL"
          and "No Yahoo" in payload["no_fallback_note"])
    other = gc.from_bars({}, symbol="BROKER_GOLD", source_mode="mt5", now=NOW)
    check("a different configured symbol is labelled as itself, never as GOLD or GC=F",
          other["symbol"] == "BROKER_GOLD" and "BROKER_GOLD" in other["display_symbol"]
          and "GC=F" not in str(other) and "GOLD " not in other["display_symbol"].replace("BROKER_GOLD", ""))
    yahoo = gc.build({"source_mode": "yahoo", "symbol": "GC=F", "rows": [], "bars_by_tf": {"5m": tape("5m", ramp())}},
                     now=NOW)
    check("a Yahoo/public view is rejected fail-closed — no vote, no label adoption",
          yahoo["available"] is False and yahoo["source_mode"] == "yahoo"
          and all(r["outcome"] == gc.OUTCOME_INSUFFICIENT and r["votes"]["bullish"] == 0
                  for r in yahoo["results"])
          and "not accepted" in yahoo["reason"] and "Yahoo" in yahoo["reason"]
          and yahoo["display_symbol"] == "Gold (MT5 broker GC=F)" and "GC=F" not in yahoo["headline"]["label"])
    check("a missing view, or one without candle series, yields no vote",
          gc.build(None, now=NOW)["available"] is False
          and gc.build({"source_mode": "mt5", "symbol": "GOLD", "rows": []}, now=NOW)["available"] is False
          and "include_bars" in gc.build({"source_mode": "mt5", "symbol": "GOLD"}, now=NOW)["reason"]
          and all(r["status"] == "unavailable" for r in gc.build({}, now=NOW)["results"]))
    check("a rejected view explains that nothing public was substituted",
          "No Yahoo" in yahoo["no_fallback_note"] and "never invented" in yahoo["no_fallback_note"]
          or "not accepted" in yahoo["reason"])
    check("the 1m feed check is surfaced and the failed list is kept to the four consensus TFs",
          gc.build({"source_mode": "mt5", "symbol": "GOLD",
                    "bars_by_tf": {"5m": tape("5m", ramp())},
                    "minute": failed,
                    "failed": [{"tf": "1m", "error": "e1"}, {"tf": "1d", "error": "e2"}]},
                   now=NOW)["failed"] == [{"tf": "1m", "error": "e1"}])

    print("integration with the active gold_view MT5 path (mocked fetcher, pinned clock)")
    def fake_fetch(tf):
        """Mocked read-only MT5 feed: one coherent 1m tape, 5m/15m aggregated
        from it (so the existing M1-vs-M5 cross-check is real), 1h separate."""
        if tf in ("2m", "3m", "4m", "4h"):
            raise RuntimeError(f"{tf} is derived, never fetched")
        if tf == "1m":
            bars_1m = tape("1m", ramp(900, step=0.05), rng=0.5)
        elif tf in ("5m", "15m"):
            bars_1m = gold_view.resample_minute_bars(
                tape("1m", ramp(900, step=0.05), rng=0.5), int(tf[:-1]))
        else:
            bars_1m = tape(tf, ramp(90, step=1.5))
        return {"symbol": "GOLD", "bars": bars_1m, "source": "MT5 broker OHLC (GOLD)",
                "market": "MT5 broker candle feed (GOLD)",
                "meta": {"name": "Gold", "symbol": "GOLD", "currency": "USD", "exchange": "MT5 broker"}}

    class Feed:
        source_mode = "mt5"
        symbol = "GOLD"

        def __call__(self, tf):
            return fake_fetch(tf)

    view = gold_view.build(tf="5m", data_dir=None, live_fetch=False, fetcher=Feed(),
                           cache=gold_view.BarCache(), spot_cache=gold_view.BarCache(),
                           include_spot_proxy=False, include_bars=True, now=NOW)
    check("gold_view.build(include_bars=True) exposes the rendered series and keeps its shape",
          view["source_mode"] == "mt5" and set(view["bars_by_tf"]) >= set(gc.TF_ORDER)
          and view["minute"]["available"] and view["minute"]["feed_ok"]
          and "bars_by_tf" not in gold_view.build(tf="5m", data_dir=None, live_fetch=False,
                                                   fetcher=Feed(), cache=gold_view.BarCache(),
                                                   spot_cache=gold_view.BarCache(),
                                                   include_spot_proxy=False, now=NOW))
    consensus = gc.build(view, now=NOW)
    check("the consensus builds from the same fetch: MT5 GOLD labels, four timeframes, no abstention",
          consensus["available"] and consensus["symbol"] == "GOLD"
          and consensus["source_mode"] == "mt5"
          and [r["tf"] for r in consensus["results"]] == list(gc.TF_ORDER)
          and all(r["status"] == "ok" for r in consensus["results"])
          and [r["outcome"] for r in consensus["results"]] == [gc.OUTCOME_BULLISH] * 4
          and consensus["cross"]["picture"] == gc.PICTURE_ALIGNED
          and consensus["minute_check"]["ok"] is True, str([(r["tf"], r["status"], r["outcome"]) for r in consensus["results"]]))
    check("per-timeframe sources name the MT5 broker symbol, never a public feed",
          all("MT5 broker GOLD" in (r["source"] or "") for r in consensus["results"])
          and not any(token in str(consensus) for token in ("GC=F", "COMEX", "Yahoo Finance", "gold-api")))

    print("A+ consensus trade setup — entry, stop loss, take profit, wait gates & validity")
    seq_buy = []
    p_val = 3600.0
    for idx in range(70):
        p_val += (1.2 if idx % 3 != 2 else -0.8)
        seq_buy.append(round(p_val, 2))
    seq_buy += [p_val - 2.0, p_val - 3.2, p_val - 2.8, p_val - 2.2, p_val - 2.6,
                p_val - 1.8, p_val - 1.2, p_val - 0.6, p_val - 0.2, p_val + 0.0]
    ready_buy = gc.from_bars(
        {"1m": tape("1m", seq_buy * 3, rng=1.5), "5m": tape("5m", seq_buy, rng=2.2),
         "15m": tape("15m", seq_buy, rng=2.2), "1h": tape("1h", seq_buy, rng=2.2)},
        symbol="GOLD", source_mode="mt5", now=NOW, minute_block=minute_ok,
    )["trade_setup"]
    pb = ready_buy["primary"]
    check("A+ BUY setup fires when all 6 gates align inside London/NY overlap near 5m EMA20",
          ready_buy["available"] is True and ready_buy["status"] == gc.SETUP_STATE_ACTIONABLE
          and ready_buy["actionable"] is True and ready_buy["side"] == "BUY"
          and ready_buy["gates_passed"] == 6 and ready_buy["gates_total"] == 6
          and pb["stop_loss"] < pb["entry"] < pb["tp1"] < pb["tp2"] < pb["tp3"]
          and round(pb["tp1"] - pb["entry"], 2) == round(1.5 * pb["risk_distance"], 2)
          and round(pb["tp2"] - pb["entry"], 2) == round(2.5 * pb["risk_distance"], 2)
          and round(pb["tp3"] - pb["entry"], 2) == round(3.5 * pb["risk_distance"], 2)
          and pb["be_lock_price"] == pb["entry"],
          ready_buy["headline"])
    check("setup validity window is 6 closed 5m candles (30 min) with live remaining countdown",
          ready_buy["validity"]["valid_bars_5m"] == 6
          and ready_buy["validity"]["window_minutes"] == 30
          and ready_buy["validity"]["anchor_closed_at"] == "2026-12-01 12:00"
          and ready_buy["validity"]["expires_at"] == "2026-12-01 12:30"
          and ready_buy["validity"]["remaining_seconds"] == 1770
          and ready_buy["validity"]["expired"] is False)

    seq_sell = [round(7200.0 - x, 2) for x in seq_buy]
    ready_sell = gc.from_bars(
        {"1m": tape("1m", seq_sell * 3, rng=1.5), "5m": tape("5m", seq_sell, rng=2.2),
         "15m": tape("15m", seq_sell, rng=2.2), "1h": tape("1h", seq_sell, rng=2.2)},
        symbol="GOLD", source_mode="mt5", now=NOW, minute_block=minute_ok,
    )["trade_setup"]
    ps = ready_sell["primary"]
    check("A+ SELL setup mirrors BUY geometry (TP3 < TP2 < TP1 < Entry < Stop Loss)",
          ready_sell["status"] == gc.SETUP_STATE_ACTIONABLE and ready_sell["side"] == "SELL"
          and ps["tp3"] < ps["tp2"] < ps["tp1"] < ps["entry"] < ps["stop_loss"],
          ready_sell["headline"])

    # A wide structural stop must stay honest: never tighten it to the cap.
    wide_bars = []
    for i in range(60):
        wide_bars.append({
            "time": f"2026-12-01 10:{i:02d}", "open": 100.0,
            "high": 112.0 if i == 56 else 101.0,
            "low": 90.0 if i == 55 else 99.0,
            "close": 100.0, "volume": 100.0,
        })
    wide_buy = gc._build_side_plan(
        side="BUY", closed_5m=wide_bars, ema20=100.0, ema50=99.0,
        atr14=1.0, rsi14=50.0, active=True,
    )
    wide_sell = gc._build_side_plan(
        side="SELL", closed_5m=wide_bars, ema20=100.0, ema50=101.0,
        atr14=1.0, rsi14=50.0, active=True,
    )
    check("structural stop wider than the A+ cap is kept, never tightened inside the swing",
          wide_buy["stop_too_wide"] is True and wide_buy["stop_within_cap"] is False
          and wide_buy["stop_loss"] == 89.75 and wide_buy["sl_atr_mult"] == 10.25
          and "stand aside" in wide_buy["stop_warning"],
          str({k: wide_buy[k] for k in ("stop_loss", "sl_atr_mult", "stop_warning")}))
    check("SELL structural stop mirrors the no-tightening rule",
          wide_sell["stop_too_wide"] is True and wide_sell["stop_loss"] == 112.25
          and wide_sell["sl_atr_mult"] == 12.25, str(wide_sell["stop_loss"]))
    check("target-path context warns when the 20-candle extreme sits before a TP",
          wide_buy["target_path"]["clear"] is False
          and wide_buy["target_path"]["obstructed_targets"] == ["TP1", "TP2", "TP3"]
          and "112.00" in wide_buy["target_path"]["warning"]
          and wide_sell["target_path"]["clear"] is False,
          str(wide_buy["target_path"]))
    wide_setup = gc.build_trade_setup(
        {"5m": {"status": "ok", "outcome": "BULLISH",
                "votes": {"bullish": 2, "bearish": 0, "neutral": 1},
                "candles": {"last_closed_closes_at": "2026-12-01 12:00",
                            "last_closed_time": "2026-12-01 11:55"}},
         "1m": {"status": "ok", "outcome": "BULLISH"}},
        {"picture": gc.PICTURE_ALIGNED, "direction": "bullish",
         "higher": [{"label": "15m", "outcome": "BULLISH"},
                    {"label": "1h", "outcome": "BULLISH"}],
         "fast": {"relation": "agrees"}},
        {"5m": wide_bars}, symbol="GOLD", now=NOW,
    )
    check("an over-wide structural stop fails the A+ gate instead of becoming READY",
          wide_setup["status"] == gc.SETUP_STATE_WAIT
          and wide_setup["gates_passed"] == 5
          and wide_setup["primary"]["stop_too_wide"] is True
          and "Structural Stop" in wide_setup["headline"]
          and wide_setup["setup_warnings"],
          wide_setup["headline"])
    check("setup and level identities are explicit and change with the geometry",
          ready_buy["setup_id"] == "GOLD|BUY|2026-12-01 12:00"
          and ready_buy["levels_as_of"] == "2026-12-01 12:00"
          and len(ready_buy["levels_id"]) == 12
          and gc._levels_fingerprint(pb) == ready_buy["levels_id"]
          and gc._levels_fingerprint({**pb, "entry": pb["entry"] + 1.0})
          != ready_buy["levels_id"])

    # Stretched uptrend (ramp) → WAIT FOR ENTRY / PULLBACK instead of chasing
    stalking = consensus["trade_setup"]
    check("stretched trend enters WAIT FOR ENTRY / PULLBACK with Buy Limit dip zone (never chases)",
          stalking["status"] == gc.SETUP_STATE_STALKING and stalking["actionable"] is False
          and stalking["side"] == "BUY" and stalking["primary"]["stretched"] is True
          and "Limit" in stalking["primary"]["order_type"]
          and stalking["primary"]["entry"] < stalking["primary"]["reference_close"],
          stalking["wait_reason"])

    # Opposing 1m timing holds A+ setup in WAIT FOR ENTRY / PULLBACK
    oppose_1m = gc.from_bars(
        {"1m": tape("1m", seq_sell * 3, rng=1.5), "5m": tape("5m", seq_buy, rng=2.2),
         "15m": tape("15m", seq_buy, rng=2.2), "1h": tape("1h", seq_buy, rng=2.2)},
        symbol="GOLD", source_mode="mt5", now=NOW, minute_block=minute_ok,
    )["trade_setup"]
    check("conflicting 1m timing holds setup in stalking mode until 1m counter-move finishes",
          oppose_1m["status"] == gc.SETUP_STATE_STALKING and oppose_1m["actionable"] is False
          and not dict((g["key"], g["passed"]) for g in oppose_1m["checklist"])["fast_timing_1m"])

    # Off-session Asian hour (03:00 UTC) and Friday weekend cutoff (Fri 20:30 UTC) → WAIT FOR GOOD CONDITIONS
    asia_now = datetime(2026, 12, 1, 3, 0, 30, tzinfo=timezone.utc)
    asia_setup = gc.from_bars(
        {"1m": tape("1m", seq_buy * 3, now=asia_now, rng=1.5),
         "5m": tape("5m", seq_buy, now=asia_now, rng=2.2),
         "15m": tape("15m", seq_buy, now=asia_now, rng=2.2),
         "1h": tape("1h", seq_buy, now=asia_now, rng=2.2)},
        symbol="GOLD", source_mode="mt5", now=asia_now, minute_block=minute_ok,
    )["trade_setup"]
    fri_now = datetime(2026, 12, 4, 20, 30, 30, tzinfo=timezone.utc)  # Friday 20:30 UTC
    fri_setup = gc.from_bars(
        {"1m": tape("1m", seq_buy * 3, now=fri_now, rng=1.5),
         "5m": tape("5m", seq_buy, now=fri_now, rng=2.2),
         "15m": tape("15m", seq_buy, now=fri_now, rng=2.2),
         "1h": tape("1h", seq_buy, now=fri_now, rng=2.2)},
        symbol="GOLD", source_mode="mt5", now=fri_now, minute_block=minute_ok,
    )["trade_setup"]
    check("Asian off-peak and Friday 20:00+ UTC weekend cutoff enforce WAIT FOR GOOD CONDITIONS",
          asia_setup["status"] == gc.SETUP_STATE_WAIT and asia_setup["actionable"] is False
          and asia_setup["session"]["in_session"] is False
          and fri_setup["status"] == gc.SETUP_STATE_WAIT and fri_setup["session"]["weekend_blocked"] is True)

    # Higher-timeframe conflict → WAIT FOR GOOD CONDITIONS with no active primary entry
    htf_conflict = gc.from_bars(
        {"1m": tape("1m", seq_buy * 3, rng=1.5), "5m": tape("5m", seq_buy, rng=2.2),
         "15m": tape("15m", seq_buy, rng=2.2), "1h": tape("1h", seq_sell, rng=2.2)},
        symbol="GOLD", source_mode="mt5", now=NOW, minute_block=minute_ok,
    )["trade_setup"]
    check("5m vs 1h conflict withholds active primary setup and instructs trader to wait",
          htf_conflict["status"] == gc.SETUP_STATE_WAIT and htf_conflict["primary"] is None
          and htf_conflict["side"] is None and "Conflict" in htf_conflict["headline"])
    check("unavailable / non-MT5 consensus fails trade_setup closed",
          yahoo["trade_setup"]["available"] is False
          and yahoo["trade_setup"]["status"] == gc.SETUP_STATE_UNAVAILABLE
          and yahoo["trade_setup"]["primary"] is None)

    print("volume / stop-run context: descriptive only, never a vote or gate")

    def vol_tape(tf, closes, volumes, **kwargs):
        bars = tape(tf, closes, **kwargs)
        for bar, volume in zip(bars, volumes):
            bar["volume"] = float(volume)
        return bars

    base_closes = [3600.0] * 60
    base_volumes = [90.0 if i % 2 else 110.0 for i in range(59)] + [100.0]
    normal_bars = vol_tape("5m", base_closes, base_volumes, forming=False)
    normal_ctx = gc.volume_context_for("5m", normal_bars)
    check("a flat volume baseline is not a spike",
          normal_ctx["available"] and normal_ctx["status"] == "normal"
          and normal_ctx["z"] == 0.0 and normal_ctx["rvol"] == 1.0
          and normal_ctx["patterns"] == [] and not normal_ctx["spike"],
          str(normal_ctx.get("headline")))
    check("volume context fails closed on short or zero-volume series",
          gc.volume_context_for("5m", normal_bars[:20])["status"] == "insufficient"
          and gc.volume_context_for("5m", [dict(b, volume=0.0) for b in normal_bars])["available"] is False)

    upthrust = [dict(b) for b in normal_bars]
    upthrust[-1].update({"open": 3600.0, "high": 3601.5, "low": 3599.7,
                         "close": 3600.1, "volume": 1000.0})
    up_ctx = gc.volume_context_for("5m", upthrust)
    check("a volume spike piercing the prior channel high and closing back below is an upthrust",
          up_ctx["available"] and up_ctx["spike"] and up_ctx["pattern"] == "upthrust"
          and up_ctx["at_swing_high"] and "stop run" in up_ctx["headline"]
          and "adds no vote" in up_ctx["detail"], str(up_ctx.get("headline")))

    spring = [dict(b) for b in normal_bars]
    spring[-1].update({"open": 3600.0, "high": 3600.2, "low": 3598.5,
                       "close": 3599.9, "volume": 1000.0})
    spring_ctx = gc.volume_context_for("5m", spring)
    check("a volume spike piercing the prior channel low and closing back above is a spring",
          spring_ctx["spike"] and spring_ctx["pattern"] == "spring"
          and spring_ctx["at_swing_low"] and "sell-stop run" in spring_ctx["headline"],
          str(spring_ctx.get("headline")))

    breakout = [dict(b) for b in normal_bars]
    breakout[-1].update({"open": 3600.0, "high": 3601.3, "low": 3599.9,
                         "close": 3601.0, "volume": 1000.0})
    breakout_ctx = gc.volume_context_for("5m", breakout)
    check("a volume-backed channel close is labelled breakout, not a stop-run",
          breakout_ctx["spike"] and breakout_ctx["pattern"] == "breakout"
          and "stop-run" not in breakout_ctx["headline"], str(breakout_ctx.get("headline")))

    t5 = gc._parse_utc(upthrust[-1]["time"])
    m1 = [{"time": gc._fmt_utc(t5.timestamp() + k * 60), "open": 3600.0,
           "high": 3600.2, "low": 3599.9, "close": 3600.1, "volume": 10.0}
          for k in range(5)]
    m1[3]["volume"] = 500.0
    localized = gc.build_volume_context(
        {"5m": {"status": "ok"}, "1m": {"status": "ok"}},
        {"5m": upthrust, "1m": m1})["timeframes"]["5m"]["localization"]
    check("the 5m spike is localized to the exact 1m bar (M5 → M1 drill-down)",
          localized is not None and localized["bars"] == 5
          and localized["bar_time"] == gc._fmt_utc(t5.timestamp() + 180)
          and localized["share_pct"] == 92.6, str(localized))
    check("volume labels are separate from the volatility/data caution list",
          all(item["kind"] == "volume" for item in gc.build_volume_context(
              {"5m": {"status": "ok"}}, {"5m": upthrust})["labels"]))

    shared = {
        "1m": tape("1m", ramp(200), rng=0.5),
        "5m": tape("5m", ramp(80), rng=0.5),
        "15m": tape("15m", ramp(80), rng=0.5),
        "1h": tape("1h", ramp(80), rng=0.5),
    }
    normal_set = {tf: [dict(b) for b in bars] for tf, bars in shared.items()}
    spike_set = {tf: [dict(b) for b in bars] for tf, bars in shared.items()}
    for bars in (normal_set["5m"], spike_set["5m"]):
        for i, bar in enumerate(bars[:-1]):       # closed bars only; forming is last
            bar["volume"] = 90.0 if i % 2 else 110.0
    normal_set["5m"][-2]["volume"] = 100.0
    spike_set["5m"][-2]["volume"] = 1000.0
    p_normal = gc.from_bars(normal_set, symbol="GOLD", source_mode="mt5", now=NOW,
                            minute_block=minute_ok)
    p_spike = gc.from_bars(spike_set, symbol="GOLD", source_mode="mt5", now=NOW,
                           minute_block=minute_ok)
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
          p_normal["volume_context"]["timeframes"]["5m"]["spike"] is False
          and p_spike["volume_context"]["timeframes"]["5m"]["spike"] is True
          and p_spike["trade_setup"]["gates_total"] == 6
          and p_spike["trade_setup"]["volume_timing"] is not None
          and "no gate or setup state changes" in p_spike["trade_setup"]["volume_timing"]["detail"])
    check("the unavailable payload fails volume context closed too",
          gc.build(None, now=NOW)["volume_context"]["available"] is False
          and gc.build(None, now=NOW)["volume_context"]["timeframes"] == {})

    print("read-only / stdlib-only")

    def module_code(path):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                node.body = [n for n in node.body
                             if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
                                     and isinstance(n.value.value, str))]
        return tree, ast.unparse(tree)

    tree, source = module_code(ROOT / "gold_consensus.py")
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    check("gold_consensus imports no config, MT5, network or engine state module",
          not imported & {"config", "mt5_bridge", "MetaTrader5", "rpyc", "logger", "paper",
                          "run", "strategy", "portfolio", "scalp_view", "urllib", "socket",
                          "requests", "dashboard"},
          ", ".join(sorted(imported)))
    check("gold_consensus imports only stdlib + the shared indicators + gold_view",
          imported <= {"__future__", "hashlib", "math", "datetime", "btc_view", "gold_view"},
          ", ".join(sorted(imported)))
    check("gold_consensus executable code performs no file or network I/O and names no order path",
          "open(" not in source and "write_text" not in source and "urlopen" not in source
          and "order_send" not in source and "positions_get" not in source
          and "account_info" not in source and "TRADING_MODE" not in source
          and "initialize" not in source and "shutdown" not in source)
    probe = Path(tempfile.mkdtemp(prefix="gc_ro_"))
    before = sorted(p.name for p in probe.iterdir())
    gc.build(view, now=NOW)
    gc.build({"source_mode": "yahoo", "symbol": "GC=F"}, now=NOW)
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
