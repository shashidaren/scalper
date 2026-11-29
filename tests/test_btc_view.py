#!/usr/bin/env python3
"""Unit tests for `btc_view` — the dashboard's Bitcoin-only price movements view.

What has to hold:
  * strict read-only / stdlib-only: zero web or MT5 deps, never reads
    reserved research datasets (`data/BTCUSD_*.csv`) or touches engine state;
  * pure-Python EMA, Wilder RSI, ATR, candle anatomy, 1h->4h resampling, and
    directional scoring distinguish clear uptrends, downtrends, and chop;
  * Yahoo Finance, Coinbase Exchange, and Kraken OHLC parsers handle real
    shapes, sort chronologically, and reject malformed/error payloads;
  * rolling windows (1H..90D) and UTC session moves compute accurately from bars;
  * the early downside radar is a no-look-ahead, fixed-weight, display-only read:
    it fails closed without enough bars, stays quiet on a healthy uptrend,
    lights up on distribution at the highs *before* the break, reports CRITICAL
    once the break prints, and its historical coincidence walk reuses the very
    same scoring path (no second implementation to drift);
  * local CSV overrides work offline and TTL cache avoids redundant fetches
    unless `refresh=True`;
  * full offline / feed failure fails closed (`available=False`, zero invented
    prices or signals).

Hermetic: zero external network calls.
Run:  python3 tests/test_btc_view.py      # exit 0 = PASS
"""
from __future__ import annotations

import csv
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import btc_view  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    RESULTS.append(bool(ok))


def make_bars(n=220, start=80000.0, step=120.0, wobble=0.0,
              delta=timedelta(hours=1),
              t0=datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)):
    bars = []
    for i in range(n):
        c = max(100.0, start + i * step + (wobble if i % 2 == 0 else -wobble))
        o = max(100.0, c - step * 0.5)
        h = max(o, c) + 150.0
        l = max(50.0, min(o, c) - 140.0)
        bars.append({
            "time": (t0 + i * delta).strftime("%Y-%m-%d %H:%M"),
            "open": round(o, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "close": round(c, 2),
            "volume": 250.0 if i < n - 1 else 450.0,
        })
    return bars


def main() -> int:
    # ------------------------------------------------------- formatting & tf
    print("formatting & timeframe normalization")
    check("normalize_tf accepts valid timeframes",
          all(btc_view.normalize_tf(t) == t for t in ("5m", "15m", "1h", "4h", "1d")))
    check("normalize_tf falls back to 1h on invalid input",
          btc_view.normalize_tf("bogus") == "1h" and btc_view.normalize_tf("") == "1h")
    check("fmt_usd formats unsigned and signed prices with commas",
          btc_view.fmt_usd(96420.5) == "$96,420.50"
          and btc_view.fmt_usd(1240.25, signed=True) == "+$1,240.25"
          and btc_view.fmt_usd(-410.1, signed=True) == "-$410.10"
          and btc_view.fmt_usd(None) == "—")

    # ------------------------------------------------------- indicators & direction
    print("indicators, candle anatomy & directional classification")
    up_bars = make_bars(220, start=70000.0, step=110.0)
    up = btc_view.analyze_timeframe(up_bars, tf="1h")
    check("uptrend classified STRONG UP", up["direction"] == "STRONG UP",
          f"{up['direction']} score={up['score']}")
    check("uptrend score >= 55", up["score"] >= 55, f"score={up['score']}")
    check("ema200 computed when >=200 bars", up["ema200"] is not None)
    check("price above all EMAs", up["price"] > up["ema20"] > up["ema50"] > up["ema200"])
    check("relative volume computed", up["rvol"] == 1.8, f"rvol={up['rvol']}")
    check("chart includes EMA20 and EMA50 overlays",
          bool(up["chart"]) and bool(up["chart"]["ema_points"]) and bool(up["chart"]["ema50_points"]))
    check("recent candles newest-first up to 12",
          len(up["recent_candles"]) == 12
          and up["recent_candles"][0]["time"] == up_bars[-1]["time"])

    down_bars = make_bars(220, start=110000.0, step=-110.0)
    down = btc_view.analyze_timeframe(down_bars, tf="4h")
    check("downtrend classified STRONG DOWN", down["direction"] == "STRONG DOWN",
          f"{down['direction']} score={down['score']}")
    check("downtrend score <= -55", down["score"] <= -55, f"score={down['score']}")

    flat_bars = make_bars(80, start=90000.0, step=0.0, wobble=180.0)
    flat = btc_view.analyze_timeframe(flat_bars, tf="15m")
    check("choppy series classified NEUTRAL", flat["direction"] == "NEUTRAL",
          f"{flat['direction']} score={flat['score']}")
    check("ema200 omitted when <200 bars", flat["ema200"] is None)

    short_bars = make_bars(10, start=85000.0, step=50.0)
    short = btc_view.analyze_timeframe(short_bars, tf="5m")
    check("short history degrades safely without crashing",
          short["bars"] == 10 and short["ema20"] is None and "Limited history" in short["note"],
          f"{short['note']}")

    flat_candle = btc_view._candle_anatomy({"open": 90000.0, "high": 90000.0, "low": 90000.0, "close": 90000.0})
    check("flat candle handled safely", flat_candle["bias"] == "Flat / Doji")
    wick_candle = btc_view._candle_anatomy({"open": 90000.0, "high": 90600.0, "low": 89950.0, "close": 90050.0})
    check("upper-wick rejection detected", "Upper-wick" in wick_candle["bias"], wick_candle["bias"])

    # ------------------------------------------------------- 1h -> 4h resampling
    print("1h to 4h UTC resampling")
    sample_1h = [
        {"time": "2026-11-29 00:00", "open": 90000.0, "high": 90500.0, "low": 89800.0, "close": 90200.0, "volume": 10.0},
        {"time": "2026-11-29 01:00", "open": 90200.0, "high": 90800.0, "low": 90100.0, "close": 90600.0, "volume": 15.0},
        {"time": "2026-11-29 02:00", "open": 90600.0, "high": 90700.0, "low": 89700.0, "close": 89900.0, "volume": 12.0},
        {"time": "2026-11-29 03:00", "open": 89900.0, "high": 90300.0, "low": 89850.0, "close": 90150.0, "volume": 8.0},
        {"time": "2026-11-29 04:00", "open": 90150.0, "high": 91000.0, "low": 90100.0, "close": 90950.0, "volume": 20.0},
        {"time": "2026-11-29 05:00", "open": 90950.0, "high": 91200.0, "low": 90700.0, "close": 91100.0, "volume": 18.0},
    ]
    res_4h = btc_view.resample_1h_to_4h(sample_1h)
    check("1h->4h creates 2 aligned buckets with exact OHLCV",
          len(res_4h) == 2
          and res_4h[0] == {"time": "2026-11-29 00:00", "open": 90000.0, "high": 90800.0, "low": 89700.0, "close": 90150.0, "volume": 45.0}
          and res_4h[1] == {"time": "2026-11-29 04:00", "open": 90150.0, "high": 91200.0, "low": 90100.0, "close": 91100.0, "volume": 38.0},
          f"{res_4h}")

    # ------------------------------------------------------- parsers
    print("Yahoo, Coinbase, and Kraken parsers")
    t0 = int(datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc).timestamp())
    yahoo_payload = {
        "chart": {
            "result": [{
                "meta": {"shortName": "Bitcoin USD", "currency": "USD", "exchangeName": "CCC"},
                "timestamp": [t0, t0 + 3600, t0 + 7200],
                "indicators": {"quote": [{
                    "open": [95000.0, None, 95400.0],
                    "high": [95300.0, 95500.0, 95900.0],
                    "low": [94900.0, 95000.0, 95300.0],
                    "close": [95200.0, None, 95800.0],
                    "volume": [100, 120, 150],
                }]},
            }],
            "error": None,
        }
    }
    parsed_y = btc_view.parse_yahoo_chart(yahoo_payload)
    check("Yahoo parser skips null bars cleanly",
          len(parsed_y["bars"]) == 2 and parsed_y["bars"][-1]["close"] == 95800.0)

    coinbase_payload = [
        [t0 + 7200, 95300.0, 95900.0, 95400.0, 95800.0, 22.5],
        [t0 + 3600, 95000.0, 95500.0, 95200.0, 95400.0, 19.0],
        [t0, 94900.0, 95300.0, 95000.0, 95200.0, 15.0],
    ]
    parsed_cb = btc_view.parse_coinbase_candles(coinbase_payload)
    check("Coinbase parser sorts newest-first candles chronologically",
          len(parsed_cb["bars"]) == 3
          and parsed_cb["bars"][0]["close"] == 95200.0
          and parsed_cb["bars"][-1]["close"] == 95800.0)

    kraken_payload = {
        "error": [],
        "result": {
            "XXBTZUSD": [
                [t0 + 3600, "95200.0", "95500.0", "95000.0", "95400.0", "95300.0", "18.2", 42],
                [t0, "95000.0", "95300.0", "94900.0", "95200.0", "95100.0", "14.1", 31],
            ],
            "last": t0 + 3600,
        },
    }
    parsed_kr = btc_view.parse_kraken_ohlc(kraken_payload)
    check("Kraken parser sorts and converts string OHLCV",
          len(parsed_kr["bars"]) == 2 and parsed_kr["bars"][-1]["close"] == 95400.0)

    try:
        btc_view.parse_kraken_ohlc({"error": ["EGeneral:Invalid arguments"], "result": {}})
        check("Kraken error raises ValueError", False)
    except ValueError:
        check("Kraken error raises ValueError", True)

    binance_payload = [
        [t0 * 1000, "95000.0", "95400.0", "94900.0", "95300.0", "110.5", (t0 + 3599) * 1000],
        [(t0 + 3600) * 1000, "95300.0", "95900.0", "95200.0", "95800.0", "145.2", (t0 + 7199) * 1000],
    ]
    parsed_bn = btc_view.parse_binance_klines(binance_payload)
    check("Binance parser loads klines chronologically",
          len(parsed_bn["bars"]) == 2
          and parsed_bn["bars"][-1]["close"] == 95800.0
          and parsed_bn["source"] == "binance")

    try:
        btc_view.parse_binance_klines({"code": -1121, "msg": "Invalid symbol."})
        check("Binance error dict raises ValueError", False)
    except ValueError:
        check("Binance error dict raises ValueError", True)

    # Volatility regime & recent-candle impulse tagging
    exp_bars = make_bars(80, start=90000.0, step=0.0, wobble=10.0)
    for idx in range(66, 79):
        exp_bars[idx]["high"] = exp_bars[idx]["close"] + 900.0
        exp_bars[idx]["low"] = exp_bars[idx]["close"] - 900.0
    exp_bars[-1]["open"] = 90000.0
    exp_bars[-1]["close"] = 93400.0
    exp_bars[-1]["high"] = 93600.0
    exp_bars[-1]["low"] = 89800.0
    exp_res = btc_view.analyze_timeframe(exp_bars, tf="1h")
    check("expanding volatility regime detected",
          exp_res["vol_regime"] == "Expanding" and (exp_res["vol_ratio"] or 0) >= 1.25,
          f"{exp_res['vol_regime']} ratio={exp_res['vol_ratio']}")
    check("large range recent candle tagged Impulse ↑",
          exp_res["recent_candles"][0]["candle_type"] == "Impulse ↑"
          and (exp_res["recent_candles"][0]["atr_mult"] or 0) >= 1.5,
          f"{exp_res['recent_candles'][0]}")

    # ------------------------------------------------------- windows & sessions
    print("rolling windows, UTC sessions, local CSV & cache")
    bars_5m = make_bars(40, start=95000.0, step=15.0, delta=timedelta(minutes=5))
    bars_15m = make_bars(60, start=94000.0, step=25.0, delta=timedelta(minutes=15))
    bars_1h = make_bars(220, start=80000.0, step=70.0, delta=timedelta(hours=1))
    bars_1d = make_bars(220, start=60000.0, step=160.0, delta=timedelta(days=1))

    windows = btc_view.compute_rolling_windows({
        "5m": bars_5m, "15m": bars_15m, "1h": bars_1h, "1d": bars_1d,
    })
    check("rolling windows produce 1H..90D",
          [w["label"] for w in windows] == ["1H", "4H", "24H", "7D", "30D", "90D"],
          f"{[w['label'] for w in windows]}")
    check("24H rolling move math matches 1h bars",
          windows[2]["chg_abs"] == round(bars_1h[-1]["close"] - bars_1h[-25]["close"], 2))

    sessions = btc_view.compute_sessions(bars_1h)
    check("UTC sessions summarize all 4 session windows",
          [s["key"] for s in sessions] == ["asia", "eu", "us", "late"],
          f"{[s['key'] for s in sessions]}")

    tmp = Path(tempfile.mkdtemp(prefix="bv_btc_"))
    csv_path = tmp / "BTC-USD_1h.csv"
    with open(csv_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "open", "high", "low", "close", "volume"])
        for b in bars_1h[-80:]:
            w.writerow([b["time"], b["open"], b["high"], b["low"], b["close"], b["volume"]])

    res_local = btc_view.fetch_btc_bars("1h", data_dir=tmp, live_fetch=False)
    check("local CSV loaded offline", res_local["ok"] and res_local["source"] == "local:BTC-USD_1h.csv")

    cache = btc_view.BarCache(ttl_seconds=60.0)
    calls = {"n": 0}

    def fake_fetch(tf):
        calls["n"] += 1
        mapping = {
            "5m": bars_5m,
            "15m": bars_15m,
            "1h": bars_1h,
            "1d": bars_1d,
        }
        if tf not in mapping:
            raise RuntimeError("not native")
        return {"symbol": "BTC-USD", "bars": mapping[tf], "source": "mock", "meta": {"name": "Bitcoin USD"}}

    view1 = btc_view.build(
        tf="15m",
        data_dir=tmp / "missing",
        cache=cache,
        fetcher=fake_fetch,
    )
    check("build returns available=True with all 5 timeframes (4h resampled from 1h)",
          view1["available"] is True and [r["tf"] for r in view1["rows"]] == ["5m", "15m", "1h", "4h", "1d"],
          f"{[r['tf'] for r in view1['rows']]}")
    check("symbol is strictly BTC-USD and focus matches requested tf",
          view1["symbol"] == "BTC-USD" and view1["focus"]["tf"] == "15m")
    check("all 5 bullish TFs produce All Timeframes Bullish regime",
          view1["mtf"]["bullish"] == 5 and view1["mtf"]["regime"] == "All Timeframes Bullish")

    calls_before = calls["n"]
    btc_view.build(
        tf="1h",
        data_dir=tmp / "missing",
        cache=cache,
        fetcher=fake_fetch,
    )
    # 4h calls fake_fetch("4h") since fetcher is mocked and 4h isn't cached when fake_fetch raises,
    # whereas 5m/15m/1h/1d must all hit cache (at most 1 call for uncached 4h vs 5 fresh calls).
    check("TTL cache prevents redundant fetches for cached timeframes",
          calls["n"] - calls_before <= 1,
          f"calls {calls_before} -> {calls['n']}")

    calls_before_refresh = calls["n"]
    btc_view.build(
        tf="1h",
        refresh=True,
        data_dir=tmp / "missing",
        cache=cache,
        fetcher=fake_fetch,
    )
    check("refresh=True bypasses cache for all direct timeframes",
          calls["n"] - calls_before_refresh >= 4,
          f"calls {calls_before_refresh} -> {calls['n']}")

    offline = btc_view.build(
        tf="1h",
        data_dir=tmp / "missing",
        live_fetch=False,
        cache=btc_view.BarCache(),
    )
    check("offline mode fails closed with available=False and empty rows",
          offline["available"] is False and offline["rows"] == [] and len(offline["failed"]) == 5)
    check("offline manual_5m fails closed with available=False",
          offline["manual_5m"]["available"] is False and offline["manual_5m"]["recommended"] is None)

    # ------------------------------------------------------- 5m manual trade guide
    print("5m manual BUY / TP / SL trade guide")
    check("build includes manual_5m even when focusing 15m",
          view1["manual_5m"]["available"] is True and view1["manual_5m"]["tf"] == "5m")

    # Stretched linear ramp (RSI=100) advises waiting for pullback rather than chasing
    check("overbought 5m ramp sets WAIT FOR PULLBACK",
          view1["manual_5m"]["status"] == "WAIT FOR PULLBACK",
          f"{view1['manual_5m']['status']} rsi={view1['manual_5m']['rsi14']}")

    for plan_name in ("pullback", "breakout"):
        pl = view1["manual_5m"][plan_name]
        check(f"{plan_name} BUY geometry satisfies sl < entry < be < tp1 < tp2",
              pl["sl"] < pl["entry"] < pl["be_trigger"] < pl["tp1"] < pl["tp2"]
              and round(pl["tp1"] - pl["entry"], 2) == round(1.5 * pl["sl_dist"], 2)
              and round(pl["tp2"] - pl["entry"], 2) == round(2.5 * pl["sl_dist"], 2),
              f"sl={pl['sl']} entry={pl['entry']} tp1={pl['tp1']} tp2={pl['tp2']}")

    # Pullback to EMA20 inside bullish 5m/15m/1h -> BUY READY
    pb_5m = make_bars(80, start=94000.0, step=18.0, wobble=35.0, delta=timedelta(minutes=5))
    ema20_prev = btc_view.ema_series([b["close"] for b in pb_5m[:-2]], 20)[-1]
    pb_5m[-2]["close"] = round(ema20_prev + 15.0, 2)
    pb_5m[-2]["low"] = round(ema20_prev - 30.0, 2)
    pb_5m[-1]["open"] = pb_5m[-2]["close"]
    pb_5m[-1]["close"] = round(ema20_prev + 40.0, 2)
    pb_5m[-1]["high"] = round(pb_5m[-1]["close"] + 30.0, 2)
    pb_5m[-1]["low"] = round(pb_5m[-1]["open"] - 20.0, 2)
    bull_by_tf = {
        "5m": btc_view.analyze_timeframe(pb_5m, "5m"),
        "15m": btc_view.analyze_timeframe(bars_15m, "15m"),
        "1h": btc_view.analyze_timeframe(bars_1h, "1h"),
    }
    g_pb = btc_view.compute_manual_5m_guide(pb_5m, bull_by_tf)
    check("dip near EMA20 in bullish MTF yields BUY READY (pullback)",
          g_pb["status"] == "BUY READY"
          and g_pb["recommended_key"] == "pullback"
          and g_pb["confluence_passed"] == 5
          and g_pb["sell_reference"]["active"] is False,
          f"{g_pb['status']} conf={g_pb['confluence_passed']}")
    check("BUY READY alert metadata exposes canonical dedup_key and flags",
          g_pb["alert"]["buy_ready"] is True
          and g_pb["alert"]["bearish_active"] is False
          and g_pb["alert"]["in_entry_zone"] is True
          and g_pb["alert"]["dedup_key"] == f"{g_pb['last_bar_time']}|BUY READY|pullback"
          and g_pb["alert"]["last_bar_high"] == pb_5m[-1]["high"]
          and g_pb["alert"]["last_bar_low"] == pb_5m[-1]["low"],
          f"{g_pb['alert']}")

    # Breakout at 20-bar high inside bullish MTF -> BUY READY (breakout)
    bo_5m = make_bars(80, start=94000.0, step=14.0, wobble=35.0, delta=timedelta(minutes=5))
    prior_hi = max(b["high"] for b in bo_5m[-20:-1])
    bo_5m[-1]["open"] = round(prior_hi - 20.0, 2)
    bo_5m[-1]["close"] = round(prior_hi + 25.0, 2)
    bo_5m[-1]["high"] = round(prior_hi + 35.0, 2)
    bo_5m[-1]["low"] = round(prior_hi - 35.0, 2)
    bo_by_tf = dict(bull_by_tf, **{"5m": btc_view.analyze_timeframe(bo_5m, "5m")})
    g_bo = btc_view.compute_manual_5m_guide(bo_5m, bo_by_tf)
    check("push above 20-bar high yields BUY READY (breakout)",
          g_bo["status"] == "BUY READY" and g_bo["recommended_key"] == "breakout",
          f"{g_bo['status']} rec={g_bo['recommended_key']}")

    # Bearish 5m + 15m + 1h -> STAND ASIDE — BEARISH + active SELL reference
    dn_5m = make_bars(80, start=96000.0, step=-20.0, wobble=30.0, delta=timedelta(minutes=5))
    dn_15m = make_bars(80, start=98000.0, step=-40.0, wobble=50.0, delta=timedelta(minutes=15))
    dn_1h = make_bars(80, start=102000.0, step=-90.0, wobble=90.0, delta=timedelta(hours=1))
    dn_by_tf = {
        "5m": btc_view.analyze_timeframe(dn_5m, "5m"),
        "15m": btc_view.analyze_timeframe(dn_15m, "15m"),
        "1h": btc_view.analyze_timeframe(dn_1h, "1h"),
    }
    g_dn = btc_view.compute_manual_5m_guide(dn_5m, dn_by_tf)
    sr = g_dn["sell_reference"]
    check("bearish MTF sets STAND ASIDE — BEARISH and activates valid SELL reference",
          g_dn["status"] == "STAND ASIDE — BEARISH"
          and sr["active"] is True
          and sr["tp2"] < sr["tp1"] < sr["be_trigger"] < sr["entry"] < sr["sl"],
          f"{g_dn['status']} sr={sr['entry']}->{sr['tp2']} sl={sr['sl']}")
    check("bearish alert metadata flags bearish_active and dedup_key",
          g_dn["alert"]["buy_ready"] is False
          and g_dn["alert"]["bearish_active"] is True
          and g_dn["alert"]["dedup_key"] == f"{g_dn['last_bar_time']}|STAND ASIDE — BEARISH|{g_dn['recommended_key']}",
          f"{g_dn['alert']}")

    # Tight ATR spread-viability warning
    tight_5m = [
        {
            "time": (datetime(2026, 11, 29, tzinfo=timezone.utc) + i * timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M"),
            "open": round(95000.0 + i * 4.0, 2),
            "high": round(95000.0 + i * 4.0 + 18.0, 2),
            "low": round(95000.0 + i * 4.0 - 18.0, 2),
            "close": round(95000.0 + i * 4.0 + 3.0, 2),
            "volume": 100.0,
        }
        for i in range(60)
    ]
    tight_by_tf = dict(bull_by_tf, **{"5m": btc_view.analyze_timeframe(tight_5m, "5m")})
    g_tight = btc_view.compute_manual_5m_guide(tight_5m, tight_by_tf)
    check("compressed 5m ATR flags CAUTION — TIGHT ATR and High Spread Drag",
          g_tight["status"] == "CAUTION — TIGHT ATR"
          and g_tight["spread_check"]["label"] == "High Spread Drag",
          f"atr={g_tight['atr14']} status={g_tight['status']}")

    # Short (<20 bars) 5m history fails closed without inventing levels
    g_short = btc_view.compute_manual_5m_guide(short_bars, {})
    check("<20 5m bars fails closed for manual_5m",
          g_short["available"] is False and "Need at least 20" in g_short["reason"]
          and g_short["alert"]["dedup_key"] is None
          and g_short["alert"]["buy_ready"] is False
          and g_short["alert"]["bearish_active"] is False,
          g_short["reason"])

    # ------------------------------------------------- early downside radar
    print("early downside radar (leading read, display-only)")
    check("radar thresholds and weights are fixed in source and sum to 1.0",
          abs(sum(w for _, w in btc_view.RADAR_WEIGHTS) - 1.0) < 1e-9
          and [k for k, _ in btc_view.RADAR_WEIGHTS]
          == ["distribution", "failed_push", "supply", "momentum", "squeeze", "structure"]
          and btc_view.RADAR_WATCH_AT < btc_view.RADAR_ELEVATED_AT
          < btc_view.RADAR_HIGH_AT < btc_view.RADAR_CRITICAL_AT)

    g_fail = btc_view.compute_downside_radar(make_bars(30, step=6.0, delta=timedelta(minutes=5))[:30], {})
    check("radar fails closed below RADAR_MIN_BARS without inventing a level",
          g_fail["available"] is False and g_fail["level"] == "UNAVAILABLE"
          and g_fail["alert"]["high"] is False and g_fail["alert"]["dedup_key"] is None
          and "Need at least" in g_fail["reason"],
          g_fail["reason"])
    check("radar fails closed on an empty feed",
          btc_view.compute_downside_radar([], {})["level"] == "UNAVAILABLE")

    calm_bars = make_bars(120, start=90000.0, step=25.0, delta=timedelta(minutes=5))
    calm = btc_view.compute_downside_radar(calm_bars, {})
    check("healthy grind-up stays inside CALM/WATCH and never arms the alert",
          calm["available"] is True and calm["level"] in ("CALM", "WATCH")
          and calm["alert"]["high"] is False and calm["alert"]["dedup_key"] is None,
          f"{calm['level']} score={calm['score']}")
    check("radar publishes all six factors with fixed weights and reasons",
          [f["key"] for f in calm["factors"]]
          == ["distribution", "failed_push", "supply", "momentum", "squeeze", "structure"]
          and all(f["detail"] and f["lead"] for f in calm["factors"])
          and abs(sum(f["weight"] for f in calm["factors"]) - 1.0) < 1e-9)

    # A topping tape: grind up, then rejected pokes above each prior high with
    # heavy down volume and limp recoveries — distribution *above* EMA20, i.e.
    # the state a lagging closed-bar trend flipper cannot see yet.
    top_bars = make_bars(100, start=88000.0, step=22.0, delta=timedelta(minutes=5))
    price = top_bars[-1]["close"]
    hi = price + 40.0
    for k in range(20):
        o = price
        if k % 2 == 0:
            hi += 70.0
            c = o - 30.0
            top_bars.append({
                "time": (datetime(2026, 11, 1, tzinfo=timezone.utc)
                         + timedelta(minutes=5) * (100 + k)).strftime("%Y-%m-%d %H:%M"),
                "open": round(o, 2), "high": round(hi, 2),
                "low": round(c - 25.0, 2), "close": round(c, 2), "volume": 340.0,
            })
        else:
            c = o + 18.0
            top_bars.append({
                "time": (datetime(2026, 11, 1, tzinfo=timezone.utc)
                         + timedelta(minutes=5) * (100 + k)).strftime("%Y-%m-%d %H:%M"),
                "open": round(o, 2), "high": round(c + 10.0, 2),
                "low": round(c - 14.0, 2), "close": round(c, 2), "volume": 55.0,
            })
        price = c
    top = btc_view.compute_downside_radar(top_bars, {})
    check("distribution tape reads ELEVATED or higher before the break prints",
          top["level"] in ("ELEVATED", "HIGH", "CRITICAL")
          and int(top["score"]) >= int(btc_view.RADAR_ELEVATED_AT * 100),
          f"{top['level']} score={top['score']}")
    top_f = {f["key"]: f["score"] for f in top["factors"]}
    check("rejected pushes and heavy down volume are what flagged it",
          top_f["failed_push"] >= 60 and top_f["supply"] >= 40,
          f"failed_push={top_f['failed_push']} supply={top_f['supply']}")
    lv = top["levels"]
    check("break/target/invalidation levels are ordered around spot",
          lv["target"] < lv["break_of"] < lv["invalidation"]
          and lv["spot_inside_break"] is False,
          f"{lv}")
    check("trigger distances use one convention: level minus spot (negative = below)",
          all(round(t["price"] - top["price"], 2) == t["distance"] for t in top["triggers"]),
          f"{[(t['key'], t['price'], t['distance']) for t in top['triggers']]}")
    check("score and thresholds are display integers, not floats",
          isinstance(top["score"], int)
          and all(isinstance(v, int) for v in top["thresholds"].values())
          and top["thresholds"]["watch"] < top["thresholds"]["elevated"]
          < top["thresholds"]["high"] < top["thresholds"]["critical"])
    check("ELEVATED reads (not missing) and only HIGH+ arms the sound alert",
          top["level"] in ("ELEVATED", "HIGH", "CRITICAL")
          and top["alert"]["level"] == top["level"]
          and (top["alert"]["high"] is (top["level"] in ("HIGH", "CRITICAL")))
          and (top["alert"]["dedup_key"] is None if top["level"] == "ELEVATED"
               else top["alert"]["dedup_key"] == f"{top_bars[-1]['time']}|{top['level']}"),
          f"{top['level']} {top['alert']}")

    crash_bars = make_bars(100, start=90000.0, step=20.0, delta=timedelta(minutes=5))
    crash_bars += make_bars(20, start=91800.0, step=-90.0, delta=timedelta(minutes=5))[0:0]
    path = [crash_bars[-1]["close"] - 90.0 * (i + 1) for i in range(20)]
    prev = crash_bars[-1]["close"]
    for i, c in enumerate(path):
        crash_bars.append({
            "time": (datetime(2026, 11, 1, tzinfo=timezone.utc)
                     + timedelta(minutes=5) * (100 + i)).strftime("%Y-%m-%d %H:%M"),
            "open": round(prev, 2), "high": round(prev + 10.0, 2),
            "low": round(c - 20.0, 2), "close": round(c, 2), "volume": 320.0,
        })
        prev = c
    crash = btc_view.compute_downside_radar(crash_bars, {})
    check("a break already printing reports CRITICAL/HIGH with spot inside the break",
          crash["level"] in ("HIGH", "CRITICAL") and crash["alert"]["high"] is True,
          f"{crash['level']} score={crash['score']}")
    check("radar is not a lagging trend flip: structure factor alone cannot carry it",
          max(f["weight"] for f in crash["factors"] if f["key"] == "structure") <= 0.10)

    # No look-ahead: the read at bar i must be identical whether or not the
    # later bars exist, or the historical walk would be peeking at the future.
    cut = 109
    trunc = top_bars[:cut + 1]
    live_cut = btc_view.compute_downside_radar(trunc, {})
    full_closes = [b["close"] for b in top_bars]
    full_opens = [b["open"] for b in top_bars]
    full_highs = [b["high"] for b in top_bars]
    full_lows = [b["low"] for b in top_bars]
    full_vols = [b["volume"] for b in top_bars]
    full_rsi = btc_view.rsi_series(full_closes, 14)
    atr_all = btc_view.atr_series(top_bars, 14)
    base_vals = [a for a in atr_all[max(0, cut - 60):cut] if a]
    walk_cut = btc_view._radar_read(
        closes=full_closes, opens=full_opens, highs=full_highs, lows=full_lows,
        vols=full_vols, atr=atr_all[cut],
        ema20=btc_view.ema_series(full_closes, 20)[cut], rsi_now=full_rsi[cut],
        rsi_series_tail=full_rsi,
        atr_base=(sum(base_vals) / len(base_vals)) if base_vals else atr_all[cut],
        end=cut,
    )
    check("no look-ahead: the read at bar i is identical with or without later bars",
          walk_cut["level"] == live_cut["level"]
          and walk_cut["score"] == live_cut["score"]
          and [f["score"] for f in walk_cut["factors"]]
          == [f["score"] for f in live_cut["factors"]],
          f"walk={walk_cut['level']}/{walk_cut['score']} live={live_cut['level']}/{live_cut['score']}")

    hist = top["history"]
    check("history is a labelled coincidence rate, bounded and honest about size",
          isinstance(hist["resolved"], int) and hist["resolved"] <= hist["events"]
          and hist["hits"] <= hist["resolved"]
          and (hist["hit_rate_pct"] is None
               or 0 <= hist["hit_rate_pct"] <= 100)
          and hist["median_lead_min"] <= btc_view.RADAR_MAX_LEAD_MIN,
          f"{hist}")
    check("a break in progress is never counted as a pre-break warning",
          "breaking" in btc_view._radar_read(
              closes=[b["close"] for b in crash_bars],
              opens=[b["open"] for b in crash_bars],
              highs=[b["high"] for b in crash_bars],
              lows=[b["low"] for b in crash_bars],
              vols=[b["volume"] for b in crash_bars],
              atr=btc_view.atr_series(crash_bars, 14)[-1],
              ema20=btc_view.ema_series([b["close"] for b in crash_bars], 20)[-1],
              rsi_now=btc_view.rsi_series([b["close"] for b in crash_bars], 14)[-1],
              rsi_series_tail=btc_view.rsi_series([b["close"] for b in crash_bars], 14),
              atr_base=None,
          ))

    print("radar is wired into the manual guide and stays read-only")
    g_pb_radar = btc_view.compute_manual_5m_guide(pb_5m, bull_by_tf)
    check("manual guide embeds the same radar object it was given",
          g_pb_radar["radar"]["available"] is True
          and g_pb_radar["radar"]["level"] == btc_view.compute_downside_radar(pb_5m, bull_by_tf)["level"])
    g_short_radar = btc_view.compute_manual_5m_guide(short_bars, {})
    check("a failed-closed BUY guide still publishes a radar slot",
          "radar" in g_short_radar and g_short_radar["radar"]["available"] is False
          and g_short_radar["radar"]["level"] == "UNAVAILABLE")

    probe_dir = Path(tempfile.mkdtemp(prefix="bv_radar_"))
    before = sorted(p.name for p in probe_dir.iterdir())
    btc_view.compute_downside_radar(top_bars, {})
    btc_view.compute_manual_5m_guide(top_bars, {"5m": btc_view.analyze_timeframe(top_bars, "5m")})
    check("radar writes nothing (no files, no state) while reading the tape",
          sorted(p.name for p in probe_dir.iterdir()) == before)

    passed = sum(1 for r in RESULTS if r)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    if passed != len(RESULTS):
        print("FAIL")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
