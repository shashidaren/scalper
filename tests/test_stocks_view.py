#!/usr/bin/env python3
"""Unit tests for `stocks_view` — the dashboard's STOCKS direction analyzer.

What has to hold:
  * strict read-only / stdlib-only: works with zero web or MT5 deps and never
    touches engine state;
  * symbol sanitization rejects unsafe characters, deduplicates, and caps
    watchlist length;
  * pure-Python EMA, Wilder RSI, ATR, range position, and directional scoring
    distinguish clear uptrends, downtrends, and flat/choppy series;
  * Yahoo Finance JSON and Stooq CSV parsers handle real shapes and reject
    malformed/short payloads cleanly;
  * local CSV bars work offline and TTL cache avoids redundant fetches unless
    `refresh=True`;
  * breadth & multi-timeframe alignment summarize correctly and fail closed
    when live fetch fails (never fabricating prices or signals).

Hermetic: zero external network calls.
Run:  python3 tests/test_stocks_view.py      # exit 0 = PASS
"""
from __future__ import annotations

import csv
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import stocks_view  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    RESULTS.append(bool(ok))


def make_trend_bars(n=220, start=100.0, step=0.4, wobble=0.0):
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    bars = []
    for i in range(n):
        c = start + i * step + (wobble if i % 2 == 0 else -wobble)
        c = max(1.0, c)
        o = max(1.0, c - step * 0.4)
        h = max(o, c) + 0.6
        l = max(0.5, min(o, c) - 0.5)
        bars.append({
            "time": (t0 + timedelta(days=i)).strftime("%Y-%m-%d %H:%M"),
            "open": round(o, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "close": round(c, 2),
            "volume": 1_000_000.0 if i < n - 1 else 1_800_000.0,
        })
    return bars


def main() -> int:
    # ------------------------------------------------------- symbol parsing
    print("symbol sanitization & preset groups")
    syms, grp, rej = stocks_view.parse_symbols("aapl, nvda AAPL;BAD$SYM ^vix 1155.kl")
    check("custom symbols normalized & deduplicated",
          syms == ["AAPL", "NVDA", "^VIX", "1155.KL"], f"{syms}")
    check("custom group tag", grp == "custom", f"{grp}")
    check("invalid token rejected", rej == ["BAD$SYM"], f"{rej}")

    p_syms, p_grp, p_rej = stocks_view.parse_symbols(None, group="macro")
    check("preset group resolved", p_grp == "macro" and "GLD" in p_syms and not p_rej)
    _, fallback_grp, _ = stocks_view.parse_symbols(None, group="unknown_group")
    check("unknown preset falls back to core", fallback_grp == "core")

    many = " ".join(f"T{i}" for i in range(40))
    capped, _, _ = stocks_view.parse_symbols(many, max_count=10)
    check("symbol list capped", len(capped) == 10, f"{len(capped)}")

    # ------------------------------------------------------- indicators & direction
    print("indicators & directional classification")
    up_bars = make_trend_bars(220, start=100.0, step=0.45)
    up = stocks_view.analyze_symbol("NVDA", up_bars, tf="1d", meta={"name": "NVIDIA"})
    check("uptrend classified STRONG UP", up["direction"] == "STRONG UP",
          f"{up['direction']} score={up['score']}")
    check("uptrend score >= 55", up["score"] >= 55, f"score={up['score']}")
    check("ema200 computed when >=200 bars", up["ema200"] is not None)
    check("price above all EMAs", up["price"] > up["ema20"] > up["ema50"] > up["ema200"])
    check("relative volume computed", up["rvol"] == 1.8, f"rvol={up['rvol']}")
    check("sparkline generated with EMA20 overlay",
          bool(up["sparkline"]) and bool(up["sparkline"]["ema_points"]))

    down_bars = make_trend_bars(220, start=250.0, step=-0.45)
    down = stocks_view.analyze_symbol("TSLA", down_bars, tf="1d")
    check("downtrend classified STRONG DOWN", down["direction"] == "STRONG DOWN",
          f"{down['direction']} score={down['score']}")
    check("downtrend score <= -55", down["score"] <= -55, f"score={down['score']}")

    flat_bars = make_trend_bars(80, start=100.0, step=0.0, wobble=0.8)
    flat = stocks_view.analyze_symbol("IWM", flat_bars, tf="1h")
    check("choppy series classified NEUTRAL", flat["direction"] == "NEUTRAL",
          f"{flat['direction']} score={flat['score']}")
    check("ema200 omitted when <200 bars", flat["ema200"] is None)

    short_bars = make_trend_bars(10, start=50.0, step=0.2)
    short = stocks_view.analyze_symbol("SHORT", short_bars, tf="5m")
    check("short history degrades safely without crashing",
          short["bars"] == 10 and short["ema20"] is None and "Limited history" in short["note"],
          f"{short['note']}")

    # ------------------------------------------------------- parsers
    print("Yahoo JSON and Stooq CSV parsing")
    t0 = int(datetime(2026, 11, 1, 14, 30, tzinfo=timezone.utc).timestamp())
    yahoo_payload = {
        "chart": {
            "result": [{
                "meta": {"shortName": "SPDR S&P 500", "currency": "USD", "exchangeName": "PCX"},
                "timestamp": [t0, t0 + 86400, t0 + 2 * 86400],
                "indicators": {"quote": [{
                    "open": [500.0, None, 502.0],
                    "high": [503.0, 504.0, 506.0],
                    "low": [499.0, 500.0, 501.0],
                    "close": [502.0, None, 505.0],
                    "volume": [1000, 1200, 1500],
                }]},
            }],
            "error": None,
        }
    }
    parsed_y = stocks_view.parse_yahoo_chart(yahoo_payload, "SPY")
    check("Yahoo parser skips null bars cleanly",
          len(parsed_y["bars"]) == 2 and parsed_y["meta"]["name"] == "SPDR S&P 500",
          f"bars={len(parsed_y['bars'])}")

    stooq_csv = (
        "Date,Open,High,Low,Close,Volume\n"
        "2026-11-24,100,102,99,101,50000\n"
        "2026-11-25,101,104,100,103,60000\n"
        "2026-11-26,103,105,102,104,70000\n"
    )
    parsed_s = stocks_view.parse_stooq_csv(stooq_csv, "AAPL")
    check("Stooq parser loads bars", len(parsed_s["bars"]) == 3 and parsed_s["bars"][-1]["close"] == 104.0)

    try:
        stocks_view.parse_yahoo_chart({"chart": {"result": None, "error": {"description": "Not found"}}}, "BAD")
        check("Yahoo error raises ValueError", False)
    except ValueError:
        check("Yahoo error raises ValueError", True)

    # ------------------------------------------------------- local CSV & cache
    print("local CSV loading, caching and fail-closed build")
    tmp = Path(tempfile.mkdtemp(prefix="sv_stocks_"))
    csv_path = tmp / "SPY_1d.csv"
    with open(csv_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "open", "high", "low", "close", "volume"])
        for b in up_bars[-60:]:
            w.writerow([b["time"], b["open"], b["high"], b["low"], b["close"], b["volume"]])

    res_local = stocks_view.fetch_symbol_bars("SPY", "1d", data_dir=tmp, live_fetch=False)
    check("local CSV loaded offline", res_local["ok"] and res_local["source"] == "local:SPY_1d.csv")

    cache = stocks_view.BarCache(ttl_seconds=60.0)
    calls = {"n": 0}

    def fake_fetch(sym, tf):
        calls["n"] += 1
        if sym == "FAIL":
            raise RuntimeError("boom")
        bars = down_bars if sym == "TSLA" else (flat_bars if sym == "IWM" else up_bars)
        return {"symbol": sym, "bars": bars, "source": "mock", "meta": {"name": sym}}

    view1 = stocks_view.build(
        symbols="SPY,TSLA,IWM,FAIL",
        tf="1d",
        focus="TSLA",
        data_dir=tmp / "missing",
        cache=cache,
        fetcher=fake_fetch,
    )
    check("build returns available=True when some symbols load", view1["available"] is True)
    check("failed symbol isolated in failed list",
          [f["symbol"] for f in view1["failed"]] == ["FAIL"])
    check("breadth counts 1 up / 1 flat / 1 down",
          (view1["breadth"]["bullish"], view1["breadth"]["neutral"], view1["breadth"]["bearish"])
          == (1, 1, 1),
          f"{view1['breadth']}")
    check("focused symbol matches requested focus",
          view1["focus"] is not None and view1["focus"]["symbol"] == "TSLA")
    check("MTF alignment covers 15m, 1h, 1d for focused ticker",
          [m["tf"] for m in view1["mtf"]] == ["15m", "1h", "1d"])

    calls_before = calls["n"]
    stocks_view.build(
        symbols="SPY,TSLA,IWM",
        tf="1d",
        focus="TSLA",
        data_dir=tmp / "missing",
        cache=cache,
        fetcher=fake_fetch,
    )
    check("TTL cache prevents redundant fetches", calls["n"] == calls_before,
          f"calls {calls_before} -> {calls['n']}")

    stocks_view.build(
        symbols="SPY,TSLA,IWM",
        tf="1d",
        focus="TSLA",
        refresh=True,
        data_dir=tmp / "missing",
        cache=cache,
        fetcher=fake_fetch,
    )
    check("refresh=True bypasses cache", calls["n"] > calls_before,
          f"calls {calls_before} -> {calls['n']}")

    offline = stocks_view.build(
        symbols="SPY,QQQ",
        tf="1d",
        data_dir=tmp / "missing",
        live_fetch=False,
        cache=stocks_view.BarCache(),
    )
    check("offline mode fails closed with available=False and empty rows",
          offline["available"] is False and offline["rows"] == [] and len(offline["failed"]) == 2)

    passed = sum(1 for r in RESULTS if r)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    if passed != len(RESULTS):
        print("FAIL")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
