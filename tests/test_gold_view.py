#!/usr/bin/env python3
"""Unit tests for `gold_view` — the dashboard's read-only `/gold` price reference.

What has to hold (the 2026-11-30 404 fix, pinned):
  * the requested symbol is `GC=F` (COMEX gold future) and the retired
    `XAUUSD=X` (Yahoo answers HTTP 404 for it) is never put on the wire;
  * Yahoo `query1.finance.yahoo.com` is tried first and
    `query2.finance.yahoo.com` is the host fallback, with every host's error
    reported when both fail — never an invented price;
  * the clean public spot proxy (`api.gold-api.com`) only *labels* the newest
    5m/15m close, is fetched once per build, is cached including its failure,
    and is labelled a public proxy (never XM's bid/ask) on every surface;
  * local `data/gold_view/` fixtures win, receive no live overlay, and let the
    view run offline;
  * strict read-only / stdlib-only: no `config`/MT5 import, no `logs/` or
    research-CSV access, zero files written, fail closed when offline;
  * the shared analytics never print "Bitcoin" on a Gold page;
  * the 1m/2m/3m/4m block is built only from a *verified* GC=F 1m feed: the
    native 1m series is aggregated in UTC buckets, a partly-formed bucket is
    flagged incomplete, an old print is flagged stale, and a failed check
    (bar count, alignment, duplicates, close disagreement with 5m) withholds
    1m-4m with the reason stated while 5m+ keep rendering;
  * the read-only volatility/rapid-move notices are pure observations with
    fixed thresholds, are labelled as neither predictions nor signals, and
    appear only when a threshold is actually met.

Hermetic: zero external network calls (urllib is faked).
Run:  python3 tests/test_gold_view.py      # exit 0 = PASS
"""
from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gold_view  # noqa: E402

RESULTS = []
T0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
DELTAS = {"1m": timedelta(minutes=1), "5m": timedelta(minutes=5),
          "15m": timedelta(minutes=15), "1h": timedelta(hours=1),
          "4h": timedelta(hours=4), "1d": timedelta(days=1)}


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    RESULTS.append(bool(ok))


def make_bars(n=90, start=3600.0, step=1.0, delta=timedelta(hours=1)):
    out = []
    for i in range(n):
        c = start + i * step
        out.append({
            "time": (T0 + i * delta).strftime("%Y-%m-%d %H:%M"),
            "open": round(c - 0.5, 2),
            "high": round(c + 4.0, 2),
            "low": round(c - 3.0, 2),
            "close": round(c, 2),
            "volume": 500.0,
        })
    return out


def fake_quote(timeout=None):
    return {"price": 3696.5, "provider": "api.gold-api.com",
            "updated_at": "2026-11-30T03:14:29Z",
            "label": gold_view.SPOT_PROXY_LABEL}


def tape_1m(n=620, start=3600.0, step=0.05):
    """A 1m tape whose 5m aggregation is the same series the 5m mock returns."""
    return make_bars(n, start=start, step=step, delta=timedelta(minutes=1))


def fake_fetcher(tf):
    if tf in ("2m", "3m", "4m", "4h"):
        raise RuntimeError(f"{tf} is derived, never fetched")
    if tf == "1m":
        return {"symbol": gold_view.SYMBOL, "bars": tape_1m(),
                "source": "mock", "meta": {"name": "Gold futures (GC=F)"}}
    if tf == "5m":
        return {"symbol": gold_view.SYMBOL,
                "bars": gold_view.resample_minute_bars(tape_1m(), 5),
                "source": "mock", "meta": {"name": "Gold futures (GC=F)"}}
    return {"symbol": gold_view.SYMBOL, "bars": make_bars(delta=DELTAS[tf]),
            "source": "mock", "meta": {"name": "Gold futures (GC=F)"}}


TAPE_NOW = T0 + timedelta(minutes=620) + timedelta(seconds=20)


class FakeMT5GoldFetcher:
    """Broker-candle fixture matching the adapter's source metadata contract."""
    source_mode = "mt5"
    symbol = "GOLD"

    def __init__(self):
        self.calls = []

    def __call__(self, tf):
        self.calls.append(tf)
        if tf in ("2m", "3m", "4m", "4h"):
            raise RuntimeError(f"{tf} is derived, never fetched")
        if tf == "1m":
            bars = tape_1m()
        elif tf == "5m":
            bars = gold_view.resample_minute_bars(tape_1m(), 5)
        elif tf == "15m":
            bars = gold_view.resample_minute_bars(tape_1m(), 15)
        else:
            bars = make_bars(90, delta=DELTAS[tf])
        return {
            "symbol": self.symbol,
            "bars": bars,
            "source": f"MT5 broker OHLC ({self.symbol})",
            "market": f"MT5 broker candle feed ({self.symbol})",
            "meta": {"name": "Gold", "symbol": self.symbol,
                    "currency": "USD", "exchange": "MT5 broker"},
        }


# --------------------------------------------------------------------------- #
# faked transport: records every URL, answers from a routing table
# --------------------------------------------------------------------------- #
class _Response:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def yahoo_payload(symbol="GC=F", n=40, base=3650.0):
    stamps = [1764000000 + i * 3600 for i in range(n)]
    quote = {
        "open": [base + i for i in range(n)],
        "high": [base + i + 3 for i in range(n)],
        "low": [base + i - 3 for i in range(n)],
        "close": [base + i for i in range(n)],
        "volume": [25] * n,
    }
    return json.dumps({"chart": {"result": [{
        "meta": {"currency": "USD", "symbol": symbol, "exchangeName": "CMX",
                 "shortName": "Gold Feb 27"},
        "timestamp": stamps,
        "indicators": {"quote": [quote]},
    }], "error": None}}).encode()


def yahoo_1m_payload(symbol="GC=F", now=None, minutes=200, base=3600.0):
    """A `period1`/`period2` 1m chart payload, aligned to whole minutes."""
    end = int((now or T0).timestamp())
    stamps = [end - (minutes - i) * 60 for i in range(minutes)]
    quote = {
        "open": [base + i * 0.05 for i in range(minutes)],
        "high": [base + i * 0.05 + 0.4 for i in range(minutes)],
        "low": [base + i * 0.05 - 0.4 for i in range(minutes)],
        "close": [base + i * 0.05 for i in range(minutes)],
        "volume": [3] * minutes,
    }
    return json.dumps({"chart": {"result": [{
        "meta": {"currency": "USD", "symbol": symbol, "exchangeName": "CMX",
                 "shortName": "Gold Feb 27", "dataGranularity": "1m"},
        "timestamp": stamps,
        "indicators": {"quote": [quote]},
    }], "error": None}}).encode()


class FakeNet:
    """Patch urllib.request.urlopen; `routes` maps a URL substring to a result.

    A route is `http_error` (raise HTTPError), an int (raise HTTPError with that
    code), bytes (a 200 response) or an Exception instance to raise.
    """

    def __init__(self, routes, default=404):
        self.routes = routes
        self.default = default
        self.urls = []

    def __call__(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.urls.append(url)
        for needle, result in self.routes.items():
            if needle in url:
                return self._answer(url, result)
        return self._answer(url, self.default)

    @staticmethod
    def _answer(url, result):
        if isinstance(result, Exception):
            raise result
        if isinstance(result, int):
            raise urllib.error.HTTPError(url, result, "error", {}, io.BytesIO(b""))
        return _Response(result)

    def count(self, needle):
        return sum(1 for u in self.urls if needle in u)


def install(net):
    original = urllib.request.urlopen
    urllib.request.urlopen = net
    return original


def main() -> int:
    # ------------------------------------------------- symbol & timeframe pins
    print("retired symbol & timeframe normalization")
    check("SYMBOL is the COMEX gold future GC=F", gold_view.SYMBOL == "GC=F",
          gold_view.SYMBOL)
    check("XAUUSD=X is retired and is not the requested symbol",
          "XAUUSD=X" in gold_view.RETIRED_SYMBOLS and gold_view.SYMBOL != "XAUUSD=X")
    check("normalize_tf accepts 5m/15m/1h/4h/1d",
          all(gold_view.normalize_tf(t) == t for t in ("5m", "15m", "1h", "4h", "1d")))
    check("normalize_tf falls back to 1h", gold_view.normalize_tf("bogus") == "1h")

    print("chart URL: GC=F encoded, both Yahoo hosts, no retired symbol")
    for host in gold_view.YAHOO_HOSTS:
        url = gold_view.chart_url(host, gold_view.SYMBOL, "1h")
        check(f"{host} URL quotes GC%3DF and 60m/3mo",
              host in url and "/v8/finance/chart/GC%3DF" in url
              and "interval=60m" in url and "range=3mo" in url
              and "XAUUSD" not in url, url)
        check(f"{host} builds 5m and 1d URLs",
              "interval=5m" in gold_view.chart_url(host, gold_view.SYMBOL, "5m")
              and "interval=1d" in gold_view.chart_url(host, gold_view.SYMBOL, "1d"))
    try:
        gold_view.chart_url(gold_view.YAHOO_HOSTS[0], gold_view.SYMBOL, "4h")
        check("4h has no native Yahoo interval", False)
    except ValueError:
        check("4h has no native Yahoo interval (raises)", True)
    check("query2 is the documented host fallback",
          gold_view.YAHOO_HOSTS == ("query1.finance.yahoo.com", "query2.finance.yahoo.com"))

    # ------------------------------------------------------- host fallback
    print("Yahoo host fallback (query1 404 -> query2 serves GC=F)")
    net = FakeNet({
        "query1.finance.yahoo.com": 404,
        "query2.finance.yahoo.com": yahoo_payload(),
        "api.gold-api.com": json.dumps({"price": 3693.9,
                                        "updatedAt": "2026-11-30T03:14:29Z",
                                        "symbol": "XAU"}).encode(),
    })
    original = install(net)
    try:
        temp = Path(tempfile.mkdtemp(prefix="gv_"))
        res = gold_view.fetch_bars("5m", data_dir=temp / "missing",
                                   cache=gold_view.BarCache())
        hourly = gold_view.fetch_bars("1h", data_dir=temp / "missing",
                                      cache=gold_view.BarCache())
        check("fetch_bars succeeds after the query1 404", res["ok"] is True, res.get("error", ""))
        check("both Yahoo hosts were tried", net.count("query1.finance.yahoo.com") >= 1
              and net.count("query2.finance.yahoo.com") >= 1)
        check("no request ever used the retired XAUUSD=X symbol",
              not any("XAUUSD" in u for u in net.urls))
        check("fetch_bars names GC=F in its source",
              "GC=F" in res["source"] and "GC=F" in hourly["source"], res["source"])
        check("fetch_bars returns raw candles (no overlay, no invented bar)",
              "spot_proxy" not in res and res["bars"][-1].get("proxy_spot") is None)
        check("meta keeps the GC=F host", res["meta"].get("host") == "query2.finance.yahoo.com",
              str(res["meta"].get("host")))
        check("market is labelled COMEX futures, not a spot/XM feed",
              "COMEX futures" in res["market"], res["market"])
    finally:
        urllib.request.urlopen = original

    # ------------------------------------------------------- spot overlay
    print("public spot proxy: labels the newest bar, never invents bars")
    parsed = {"symbol": "GC=F", "bars": make_bars(5, start=3600.0), "source": "Yahoo Finance GC=F futures proxy",
              "meta": {}}
    labelled = gold_view.apply_spot_proxy(parsed, {"price": 3699.5, "provider": "api.gold-api.com"})
    check("newest bar close becomes the quoted price",
          labelled["bars"][-1]["close"] == 3699.5)
    check("newest bar is flagged proxy_spot", labelled["bars"][-1].get("proxy_spot") is True)
    check("earlier bars are untouched", labelled["bars"][:-1] == parsed["bars"][:-1])
    check("the envelope contains the quote",
          labelled["bars"][-1]["high"] >= 3699.5 and labelled["bars"][-1]["low"] <= 3699.5)
    check("source and note label the proxy and disclaim XM's bid/ask",
          "public spot proxy" in labelled["source"]
          and "api.gold-api.com" in labelled["spot_note"]
          and "not XM's bid/ask" in labelled["spot_note"])
    unchanged = gold_view.apply_spot_proxy(parsed, {"price": None})
    check("a quote without a price is ignored (no fabrication)", unchanged == parsed)

    def spot_quote(**kw):
        return gold_view.spot_quote(fetcher=lambda timeout: {"price": 3701.25,
                                                             "provider": "api.gold-api.com",
                                                             "updated_at": "2026-11-30T03:14:29Z"},
                                    **kw)

    cache = gold_view.BarCache()
    first = spot_quote(cache=cache)
    second = spot_quote(cache=cache)
    check("spot quote is cached for the TTL window",
          first["ok"] is True and second["ok"] is True and second["price"] == 3701.25)
    miss_cache = gold_view.BarCache()
    bad = gold_view.spot_quote(fetcher=lambda timeout: (_ for _ in ()).throw(RuntimeError("offline")),
                               cache=miss_cache)
    bad_again = gold_view.spot_quote(fetcher=lambda timeout: {"price": 1.0}, cache=miss_cache)
    check("a failed quote fails closed and the miss is cached",
          bad["ok"] is False and bad_again["ok"] is False and "offline" in bad["error"],
          bad.get("error", ""))

    # ------------------------------------------------------- full build
    print("build(): 5 timeframes, GC=F analytics, one shared quote")
    temp = Path(tempfile.mkdtemp(prefix="gv_build_"))
    network = FakeNet({
        "query1.finance.yahoo.com": yahoo_payload(),
        "api.gold-api.com": json.dumps({"price": 3698.0,
                                        "updatedAt": "2026-11-30T03:14:29Z"}).encode(),
    })
    original = install(network)
    try:
        view = gold_view.build(tf="1h", data_dir=temp / "missing",
                               cache=gold_view.BarCache(), spot_cache=gold_view.BarCache())
        check("build is available with all 5 timeframes",
              view["available"] is True
              and [r["tf"] for r in view["rows"]] == ["5m", "15m", "1h", "4h", "1d"],
              str([r["tf"] for r in view["rows"]]))
        check("symbol is GC=F and the focus follows the request",
              view["symbol"] == "GC=F" and view["focus"]["tf"] == "1h")
        check("one spot quote serves the whole build", network.count("gold-api.com") == 1,
              f"{network.count('gold-api.com')} calls")
        check("only the 5m/15m bars carry the proxy label",
              view["spot_proxy"]["tf"] == "5m"
              and next(r for r in view["rows"] if r["tf"] == "5m")["price"] == 3698.0
              and next(r for r in view["rows"] if r["tf"] == "1h")["price"] != 3698.0)
        check("spot feeds the header card and is flagged as a proxy",
              view["spot"]["price"] == 3698.0 and view["spot"]["proxy"] is True)
        check("spot_proxy carries the provider, label and provenance",
              view["spot_proxy"]["provider"] == "api.gold-api.com"
              and view["spot_proxy"]["label"].startswith("Public spot price proxy")
              and view["spot_proxy"]["candles_from_yahoo"] is True)
        check("every surface is labelled a public proxy, not XM bid/ask",
              "XM Gold CFD" in view["proxy_note"] and "XM Gold CFD" in view["instrument_note"]
              and view["proxy_label"] == "Public gold price proxy")
        check("the retired symbol is published as retired",
              view["retired_symbols"] == ["XAUUSD=X"])
        check("rolling windows and 4 sectors of sessions compute",
              any(w["label"] == "24H" for w in view["windows"])
              and [s["key"] for s in view["sessions"]] == ["asia", "eu", "us", "late"])
        check("no Gold page text says Bitcoin", "Bitcoin" not in json.dumps(view, default=str))
        check("rows are named Gold, not Bitcoin USD",
              all(r["name"] != "Bitcoin USD" for r in view["rows"]))
        check("no file was written by a build", list(temp.iterdir()) == [])
    finally:
        urllib.request.urlopen = original

    # ------------------------------------------------------- fail closed
    print("fail closed: both Yahoo hosts down invents nothing")
    down = FakeNet({
        "query1.finance.yahoo.com": 404,
        "query2.finance.yahoo.com": urllib.error.URLError("timed out"),
        "api.gold-api.com": json.dumps({"price": 3698.0}).encode(),
    })
    original = install(down)
    try:
        offline = gold_view.build(tf="1h", data_dir=temp / "missing",
                                  cache=gold_view.BarCache(), spot_cache=gold_view.BarCache())
        check("build fails closed with available=False and no rows",
              offline["available"] is False and offline["rows"] == []
              and len(offline["failed"]) == len(gold_view.DISPLAY_TF_ORDER) == 9)
        first_error = offline["failed"][0]["error"]
        check("the error names GC=F and both hosts",
              "GC=F" in first_error and "query1" in first_error and "query2" in first_error,
              first_error[:160])
        check("no spot proxy was fetched when there is no candle feed",
              down.count("gold-api.com") == 0)
        check("no spot price / direction was invented",
              offline["spot"] is None and offline["spot_proxy"] is None
              and offline["focus"] is None)
        check("the offline MTF sentence says Gold", "Bitcoin" not in offline["mtf"]["summary"],
              offline["mtf"]["summary"])
        check("the retired symbol is still never requested by a failed feed",
              not any("XAUUSD" in u for u in down.urls))
    finally:
        urllib.request.urlopen = original

    disabled = gold_view.build(tf="1h", data_dir=temp / "missing", live_fetch=False,
                               cache=gold_view.BarCache(), spot_cache=gold_view.BarCache())
    check("live_fetch=False fails closed with an explicit reason",
          disabled["available"] is False
          and "Live Gold feed disabled" in disabled["failed"][0]["error"])

    # ------------------------------------------------------- local fixtures
    print("local fixtures win offline and receive no live overlay")
    fixture_dir = Path(tempfile.mkdtemp(prefix="gv_csv_"))
    with open(fixture_dir / "XAUUSD_1h.csv", "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["time", "open", "high", "low", "close", "volume"])
        for bar in make_bars(70, start=3500.0):
            writer.writerow([bar["time"], bar["open"], bar["high"], bar["low"],
                             bar["close"], bar["volume"]])
    local = gold_view.fetch_bars("1h", data_dir=fixture_dir, live_fetch=False,
                                 cache=gold_view.BarCache())
    check("XAUUSD_<tf>.csv loads offline",
          local["ok"] is True and local["source"] == "local gold_view CSV")
    check("a local fixture is labelled as one, not as futures",
          "local fixture" in local["market"])
    needs_network = FakeNet({"query1.finance.yahoo.com": AssertionError("network used")})
    original = install(needs_network)
    try:
        local_view = gold_view.build(tf="1h", data_dir=fixture_dir, live_fetch=False,
                                     cache=gold_view.BarCache(),
                                     spot_cache=gold_view.BarCache())
        check("a fixture-only build needs no network",
              local_view["available"] is True and needs_network.urls == [])
        check("a local fixture never receives the public spot overlay",
              local_view["spot_proxy"] is None
              and next(r for r in local_view["rows"] if r["tf"] == "1h")["price"] != 3698.0)
    finally:
        urllib.request.urlopen = original

    # ------------------------------------------------------- injected fetcher
    print("injected fetcher / cache semantics (offline test seam)")
    mocked = gold_view.build(tf="4h", data_dir=temp / "missing", fetcher=fake_fetcher,
                             cache=gold_view.BarCache(), spot_cache=gold_view.BarCache(),
                             spot_fetcher=fake_quote)
    check("a mocked 4h focus resamples from 1h",
          mocked["available"] is True and mocked["focus"]["tf"] == "4h"
          and "1h→4h resample" in mocked["focus"]["source"], mocked["focus"]["source"])
    check("a mocked build labels the 5m close from the public proxy",
          mocked["spot_proxy"]["tf"] == "5m"
          and mocked["spot_proxy"]["candles_from_yahoo"] is False
          and mocked["spot"]["proxy"] is True
          and next(r for r in mocked["rows"] if r["tf"] == "5m")["price"] == 3696.5)
    check("the futures close is unchanged on the other timeframes",
          next(r for r in mocked["rows"] if r["tf"] == "1h")["price"] != 3696.5)
    no_quote = gold_view.build(tf="1h", data_dir=temp / "missing", fetcher=fake_fetcher,
                               cache=gold_view.BarCache(), spot_cache=gold_view.BarCache(),
                               spot_fetcher=lambda timeout: (_ for _ in ()).throw(RuntimeError("proxy down")))
    check("a dead public proxy degrades to honest absences, never a made-up price",
          no_quote["available"] is True and no_quote["spot_proxy"] is None
          and "proxy down" in (no_quote["spot_proxy_error"] or "")
          and next(r for r in no_quote["rows"] if r["tf"] == "5m")["price"] != 3696.5)

    counting = {"n": 0}

    def counted(tf):
        counting["n"] += 1
        return fake_fetcher(tf)

    ttl = gold_view.BarCache(ttl_seconds=60.0)
    gold_view.build(tf="1h", data_dir=temp / "missing", fetcher=counted, cache=ttl,
                    spot_cache=gold_view.BarCache(), spot_fetcher=fake_quote)
    calls_before = counting["n"]
    gold_view.build(tf="1h", data_dir=temp / "missing", fetcher=counted, cache=ttl,
                    spot_cache=gold_view.BarCache(), spot_fetcher=fake_quote)
    check("the TTL cache prevents redundant fetches",
          counting["n"] - calls_before <= 1, f"{calls_before} -> {counting['n']}")
    gold_view.build(tf="1h", data_dir=temp / "missing", fetcher=counted, cache=ttl,
                    refresh=True, spot_cache=gold_view.BarCache(),
                    spot_fetcher=fake_quote)
    check("refresh=True bypasses the cache", counting["n"] - calls_before >= 4,
          f"{calls_before} -> {counting['n']}")

    failing = gold_view.build(tf="1h", data_dir=temp / "missing",
                              fetcher=lambda tf: (_ for _ in ()).throw(RuntimeError("boom")),
                              cache=gold_view.BarCache(), spot_cache=gold_view.BarCache(),
                              spot_fetcher=fake_quote)
    check("a throwing fetcher fails closed, no invented bars",
          failing["available"] is False
          and len(failing["failed"]) == len(gold_view.DISPLAY_TF_ORDER)
          and "boom" in failing["failed"][0]["error"])

    # ------------------------------------------- live 1m path (urllib faked)
    print("live 1m path: windowed request, 5m cross-check, derived bars")
    live_now = T0 + timedelta(minutes=200, seconds=20)
    five_from_1m = gold_view.resample_minute_bars(
        [{"time": (T0 + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M"),
          "open": 3600.0 + i * 0.05, "high": 3600.4 + i * 0.05,
          "low": 3599.6 + i * 0.05, "close": 3600.0 + i * 0.05, "volume": 3.0}
         for i in range(200)], 5)
    five_payload = json.dumps({"chart": {"result": [{
        "meta": {"currency": "USD", "symbol": "GC=F", "exchangeName": "CMX"},
        "timestamp": [int(datetime.strptime(b["time"], "%Y-%m-%d %H:%M")
                          .replace(tzinfo=timezone.utc).timestamp()) for b in five_from_1m],
        "indicators": {"quote": [{
            "open": [b["open"] for b in five_from_1m],
            "high": [b["high"] for b in five_from_1m],
            "low": [b["low"] for b in five_from_1m],
            "close": [b["close"] for b in five_from_1m],
            "volume": [15] * len(five_from_1m),
        }]},
    }], "error": None}}).encode()
    net = FakeNet({
        "interval=1m": yahoo_1m_payload(now=live_now),
        "interval=5m": five_payload,
        "query1.finance.yahoo.com": yahoo_payload(),   # 15m / 1h / 1d
    })
    original = install(net)
    try:
        live = gold_view.build(tf="4m", data_dir=Path(tempfile.mkdtemp(prefix="gv_live_")),
                               cache=gold_view.BarCache(), spot_cache=gold_view.BarCache(),
                               spot_fetcher=fake_quote, now=live_now)
        check("the 1m feed is requested as a bounded window, not a bare range",
              any("interval=1m" in u and "period1=" in u and "period2=" in u
                  for u in net.urls),
              next((u for u in net.urls if "interval=1m" in u), "")[:120])
        check("the 1m request is URL-quoted for GC=F and carries includePrePost=false",
              all("GC%3DF" in u and "includePrePost=false" in u
                  for u in net.urls if "interval=1m" in u))
        check("the native 5m request keeps its plain range= shape",
              any("interval=5m" in u and "range=5d" in u and "period1" not in u
                  for u in net.urls))
        check("a real 1m payload verifies against the provider's own 5m JSON",
              live["minute"]["feed_ok"] is True, str(live["minute"].get("feed_error")))
        check("2m/3m/4m are built from that payload, 5m+ still native",
              len(live["minute"]["bars_by_tf"]["1m"]) == 200
              and len(live["minute"]["bars_by_tf"]["4m"]) == 50
              and [r["tf"] for r in live["rows"]]
              == ["1m", "2m", "3m", "4m", "5m", "15m", "1h", "4h", "1d"])
        check("the live minute rows keep their own labels and source text",
              next(r for r in live["rows"] if r["tf"] == "4m")["tf_label"] == "4m"
              and next(r for r in live["rows"] if r["tf"] == "4m")["derived_from"] == "1m"
              and "aggregated to 4m" in next(r for r in live["rows"]
                                             if r["tf"] == "4m")["source_description"])
    finally:
        urllib.request.urlopen = original

    # ------------------------------------------------------- 1m -> 2/3/4m
    print("minute timeframes: 1m feed verified, 2m/3m/4m aggregated in UTC buckets")
    check("1m is a native Yahoo interval and 2m/3m/4m are declared derived",
          gold_view.TIMEFRAMES["1m"]["yahoo_interval"] == "1m"
          and all(gold_view.TIMEFRAMES[tf].get("derive_from") == "1m"
                  for tf in gold_view.DERIVED_MINUTE_TFS))
    check("normalize_tf accepts 1m/2m/3m/4m and still falls back to 1h",
          all(gold_view.normalize_tf(t) == t for t in gold_view.MINUTE_TFS)
          and gold_view.normalize_tf("bogus") == "1h")
    url_1m = gold_view.chart_url("query1.finance.yahoo.com", gold_view.SYMBOL, "1m")
    check("the 1m request asks Yahoo for GC=F 1m bars",
          "interval=1m" in url_1m and "GC%3DF" in url_1m, url_1m)
    p1, p2 = gold_view.minute_periods("2m", TAPE_NOW)
    check("a resampled window is a whole number of bars wide",
          (p2 - p1) % (2 * 60) == 0 and p2 == int(TAPE_NOW.timestamp()))

    raw = tape_1m(60)
    two = gold_view.resample_minute_bars(raw, 2)
    three = gold_view.resample_minute_bars(raw, 3)
    four = gold_view.resample_minute_bars(raw, 4)
    check("2m/3m/4m aggregations halve//third//quarter the bar count",
          len(two) == 30 and len(three) == 20 and len(four) == 15,
          f"{len(two)}/{len(three)}/{len(four)}")
    check("aggregate O/H/L/C come from the source prints only",
          two[0]["open"] == raw[0]["open"] and two[0]["open"] != raw[0]["close"]
          and two[0]["close"] == raw[1]["close"]
          and two[0]["high"] == max(raw[0]["high"], raw[1]["high"])
          and two[0]["low"] == min(raw[0]["low"], raw[1]["low"])
          and two[0]["volume"] == raw[0]["volume"] + raw[1]["volume"])
    check("buckets are UTC-aligned (a 4m bar starts on a multiple of 4 minutes)",
          all(int(b["time"][-2:]) % 4 == 0 for b in four))
    misaligned = [dict(b) for b in raw]
    misaligned[5]["time"] = "not-a-time"
    skipped = gold_view.resample_minute_bars(misaligned, 2)
    check("an unparseable 1m stamp is skipped, never guessed",
          len(skipped) == len(gold_view.resample_minute_bars(raw, 2))
          and sum(b["bars"] for b in skipped) == len(raw) - 1
          and all(b["minute_bars"] >= 1 for b in gold_view.annotate_minute_bars(
              skipped, "2m", now=TAPE_NOW)["bars"]))

    feed = gold_view.check_1m_feed(tape_1m(), now=TAPE_NOW,
                                   bars_5m=gold_view.resample_minute_bars(tape_1m(), 5))
    check("a clean 1m feed passes verification", feed["ok"] is True, str(feed.get("reason")))
    check("verification reports bar count, span, alignment and the 5m cross-check",
          feed["bars"] == 620 and feed["aligned_ratio"] == 1.0
          and feed["cross_check_pct"] is not None
          and feed["min_required_bars"] == gold_view.MIN_1M_BARS)
    check("a short 1m feed is refused with its reason",
          gold_view.check_1m_feed(tape_1m(30), now=TAPE_NOW)["ok"] is False
          and "at least" in gold_view.check_1m_feed(tape_1m(30), now=TAPE_NOW)["reason"])
    dupes = tape_1m(200)
    for i in range(10, 60):
        dupes[i]["time"] = dupes[9]["time"]
    dupe_check = gold_view.check_1m_feed(dupes, now=TAPE_NOW)
    check("duplicate stamps are refused",
          dupe_check["ok"] is False and dupe_check["unique_ratio"] < gold_view.MIN_1M_UNIQUE_RATIO,
          str(dupe_check.get("reason")))
    gappy = [b for i, b in enumerate(tape_1m(300)) if i % 3]
    check("a series that is not 1-minute aligned is refused",
          gold_view.check_1m_feed(gappy, now=TAPE_NOW)["ok"] is False)
    check("a close that contradicts the 5m feed is refused",
          gold_view.check_1m_feed(tape_1m(start=9000.0), now=TAPE_NOW,
                                  bars_5m=gold_view.resample_minute_bars(tape_1m(), 5))["ok"] is False)
    check("a bar stamped in the future is refused",
          gold_view.check_1m_feed(tape_1m(), now=T0)["ok"] is False)

    # incomplete / stale flags
    # `two` ends with the bucket 00:58-01:00; `now` is 30 s into that bucket.
    ann = gold_view.annotate_minute_bars(two, "2m", now=T0 + timedelta(minutes=59, seconds=30))
    check("a bucket still forming is flagged incomplete",
          ann["incomplete"] is True and ann["incomplete_bar"]["time"] == two[-1]["time"]
          and ann["incomplete_bar"]["bucket_end"] == "2026-11-20 01:00")
    closed = gold_view.annotate_minute_bars(two, "2m", now=T0 + timedelta(minutes=61))
    check("a bucket that has closed is not flagged incomplete", closed["incomplete"] is False)
    check("a fresh feed is not stale", closed["stale"] is False, str(closed["age_minutes"]))
    old = gold_view.annotate_minute_bars(two, "2m", now=T0 + timedelta(hours=3))
    check("an old print is stale and its age is reported",
          old["stale"] is True and old["age_minutes"] > gold_view.STALE_AFTER_MINUTES)
    check("a stale note never guesses a single cause",
          "session may be" in gold_view._stale_market_note(T0 + timedelta(hours=1)) or
          "session is closed" in gold_view._stale_market_note(T0 + timedelta(hours=1)))

    print("build(): the minute block, incomplete flags and fail-closed behaviour")
    minute_view = gold_view.build(tf="3m", data_dir=temp / "missing", fetcher=fake_fetcher,
                                  cache=gold_view.BarCache(),
                                  spot_cache=gold_view.BarCache(),
                                  spot_fetcher=fake_quote, now=TAPE_NOW)
    block = minute_view["minute"]
    check("every display timeframe renders, 1m-4m included",
          [r["tf"] for r in minute_view["rows"]]
          == ["1m", "2m", "3m", "4m", "5m", "15m", "1h", "4h", "1d"],
          str([r["tf"] for r in minute_view["rows"]]))
    check("2m/3m/4m rows are labelled as derived from 1m",
          all(r["derived_from"] == "1m" for r in minute_view["rows"] if r["tf"] in ("2m", "3m", "4m"))
          and next(r for r in minute_view["rows"] if r["tf"] == "2m")["tf_label"] == "2m")
    check("the minute block names the 1m feed as its source",
          block["available"] and block["feed_ok"]
          and block["source_tf"] == "1m" and "1m" in block["source_label"])
    check("each minute timeframe states how it was produced",
          all("1m" in r["source_description"] for r in minute_view["rows"]
              if r["tf"] in gold_view.MINUTE_TFS))
    check("the focus follows a sub-5m request", minute_view["focus"]["tf"] == "3m"
          and minute_view["tf"] == "3m")
    check("1m-4m data is labelled a futures proxy, not XM prices",
          "not XM Gold CFD prices" in minute_view["minute_note"]
          and "NOT executable XM prices" in minute_view["execution_note"]
          and "futures" in minute_view["minute_note"].lower())
    check("at least one bucket can be reported incomplete at a live-looking time",
          isinstance(block["incomplete"]["3m"]["flag"], bool)
          and block["incomplete"]["3m"]["flag"] is True,
          str(block["incomplete"]["3m"]))
    check("a stale minute feed carries a stale flag and an explanation",
          gold_view.build(tf="1m", data_dir=temp / "missing", fetcher=fake_fetcher,
                          cache=gold_view.BarCache(), spot_cache=gold_view.BarCache(),
                          now=TAPE_NOW + timedelta(hours=3))["minute"]["stale"] is True)

    def broken_1m(tf):
        payload = fake_fetcher(tf)
        if tf == "1m":
            payload = {**payload, "bars": tape_1m(start=9000.0)}
        return payload

    withheld = gold_view.build(tf="1h", data_dir=temp / "missing", fetcher=broken_1m,
                               cache=gold_view.BarCache(), spot_cache=gold_view.BarCache(),
                               spot_fetcher=fake_quote, now=TAPE_NOW)
    check("a failed 1m verification withholds 1m-4m and says why",
          withheld["minute"]["available"] is False
          and withheld["minute"]["feed_ok"] is False
          and "5m feed" in withheld["minute"]["feed_error"])
    check("the withheld minute timeframes appear as failed, not borrowed",
          [f["tf"] for f in withheld["failed"]] == ["1m", "2m", "3m", "4m"])
    check("5m and slower still render when only the 1m feed is bad",
          [r["tf"] for r in withheld["rows"]] == ["5m", "15m", "1h", "4h", "1d"])

    print("volatility / rapid-move notices (observations, never signals)")
    quiet = gold_view.compute_volatility_notices(
        bars_5m=make_bars(60, step=0.2, delta=timedelta(minutes=5)))
    check("a quiet tape raises no notice", quiet["available"] is True
          and quiet["notices"] == [] and "threshold" in quiet["reason"])
    check("the notices carry the fixed thresholds they are measured against",
          quiet["thresholds"]["fast_bar_atr_mult"] == gold_view.NOTICE_FAST_BAR_MULT
          and quiet["thresholds"]["min_gap_pct"] == gold_view.NOTICE_MIN_GAP_PCT)
    check("the disclaimer refuses prediction and signal framing",
          "not predictions, signals" in quiet["note"])
    spike = make_bars(60, step=0.2, delta=timedelta(minutes=5))
    spike[-1] = {**spike[-1], "open": 3611.0, "high": 3660.0, "low": 3610.0, "close": 3658.0}
    loud = gold_view.compute_volatility_notices(bars_5m=spike)
    labels = [n["label"] for n in loud["notices"]]
    check("a rapid move on the newest 5m bar is reported with its size",
          "Rapid move" in labels
          and any("× ATR(14)" in n["observed"] for n in loud["notices"]))
    check("every notice says what has already printed, never what comes next",
          all("will" not in n["detail"].lower() and "target" not in n["detail"].lower()
              for n in loud["notices"]))
    with_gap = tape_1m(10)
    with_gap[-1] = {**with_gap[-1], "open": 3800.0, "high": 3801.0, "low": 3799.0, "close": 3800.0}
    gap_read = gold_view.compute_volatility_notices(bars_1m=with_gap, bars_5m=spike)
    check("a jump between prints is reported as a gap, with its size",
          any(n["key"] == "gap" and "%" in n["observed"] for n in gap_read["notices"]))
    check("no 5m feed means no observation at all",
          gold_view.compute_volatility_notices()["available"] is False)
    check("notices never alter engine or strategy state (pure dict out)",
          isinstance(loud, dict) and set(loud) == set(quiet))

    # ------------------------------------------ configured MT5 candle source
    print("read-only MT5 broker candles for the configured symbol")
    mt5_fetcher = FakeMT5GoldFetcher()
    public_quote_calls = []
    mt5_view = gold_view.build(
        tf="5m", data_dir=temp / "missing", live_fetch=False,
        fetcher=mt5_fetcher, cache=gold_view.BarCache(),
        include_spot_proxy=False,
        spot_fetcher=lambda timeout: public_quote_calls.append(timeout),
        now=TAPE_NOW,
    )
    check("MT5 feed returns all display intervals, with 2m/3m/4m and 4h derived",
          mt5_view["available"]
          and [row["tf"] for row in mt5_view["rows"]]
          == list(gold_view.DISPLAY_TF_ORDER)
          and all(tf in mt5_fetcher.calls for tf in ("1m", "5m", "15m", "1h", "1d"))
          and not any(tf in mt5_fetcher.calls for tf in ("2m", "3m", "4m", "4h")))
    check("the configured broker symbol and MT5 provenance label every row",
          mt5_view["source_mode"] == "mt5" and mt5_view["symbol"] == "GOLD"
          and "MT5 broker OHLC (GOLD)" in mt5_view["source_label"]
          and all("MT5 broker GOLD" in row["source_description"]
                  for row in mt5_view["rows"]),
          str([row["source_description"] for row in mt5_view["rows"]]))
    check("MT5 prices stay on the candle close; no futures or proxy price is applied",
          all(row["price"] == row["candle_close"] == row["broker_price"]
              and "futures_price" not in row
              and row["price_basis"] == "MT5 GOLD candle close"
              for row in mt5_view["rows"])
          and mt5_view["spot_proxy"] is None and mt5_view["spot_proxy_error"] is None
          and mt5_view["retired_symbols"] == [])
    check("MT5 mode never requests the unrelated public spot quote",
          public_quote_calls == [] and mt5_view["spot"] is not None
          and mt5_view["spot"]["price"] == mt5_view["focus"]["candle_close"])
    check("MT5 minute-derived bars are labelled and cross-checked",
          mt5_view["minute"]["available"] and mt5_view["minute"]["feed_ok"]
          and "MT5 broker GOLD 1m" in mt5_view["minute"]["source_label"]
          and mt5_view["minute"]["market"] == "MT5 broker candle feed (GOLD)"
          and all("MT5 broker GOLD" in row["source_description"]
                  for row in mt5_view["rows"] if row["tf"] in gold_view.MINUTE_TFS))
    check("MT5 labels contain no Yahoo, COMEX or GC=F provenance",
          all(token not in str(mt5_view)
              for token in ("Yahoo Finance", "COMEX", "GC=F")))

    def disconnected_mt5(tf):
        raise RuntimeError("mock MT5 bridge offline")
    disconnected_mt5.source_mode = "mt5"
    disconnected_mt5.symbol = "GOLD"
    disconnected = gold_view.build(
        tf="5m", data_dir=None, live_fetch=False, fetcher=disconnected_mt5,
        cache=gold_view.BarCache(), include_spot_proxy=False,
        spot_fetcher=lambda timeout: public_quote_calls.append(timeout),
        now=TAPE_NOW,
    )
    check("an offline MT5 bridge fails closed with no Yahoo or spot substitution",
          disconnected["available"] is False
          and disconnected["source_mode"] == "mt5"
          and disconnected["symbol"] == "GOLD"
          and disconnected["rows"] == []
          and all("Yahoo" not in failure["error"]
                  for failure in disconnected["failed"])
          and sum("mock MT5 bridge offline" in failure["error"]
                  for failure in disconnected["failed"]) == len(gold_view.DISPLAY_TF_ORDER) - 1
          and public_quote_calls == [])

    # ------------------------------------------------------- read-only
    print("read-only / stdlib-only")
    import ast

    def module_code(path):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef,
                                 ast.AsyncFunctionDef, ast.ClassDef)):
                node.body = [n for n in node.body
                             if not (isinstance(n, ast.Expr)
                                     and isinstance(n.value, ast.Constant)
                                     and isinstance(n.value.value, str))]
        return tree, ast.unparse(tree)

    tree, source = module_code(ROOT / "gold_view.py")
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    check("gold_view imports no config, MT5 or engine state module",
          not imported & {"config", "mt5_bridge", "MetaTrader5", "rpyc", "logger",
                          "paper", "run", "strategy", "portfolio", "scalp_view"},
          ", ".join(sorted(imported)))
    check("gold_view imports only stdlib + the shared btc_view indicators",
          imported <= {"__future__", "csv", "json", "math", "threading", "time",
                       "urllib", "concurrent", "datetime", "pathlib", "btc_view", "os"},
          ", ".join(sorted(imported)))
    check("gold_view never reads engine logs or research CSVs",
          "logs/" not in source and "GOLD_M5" not in source and "ledger" not in source)
    check("XAUUSD=X survives in executable code only as the retired constant",
          source.count("XAUUSD=X") == 1 and list(gold_view.RETIRED_SYMBOLS) == ["XAUUSD=X"],
          f"{source.count('XAUUSD=X')} executable occurrences")
    probe = Path(tempfile.mkdtemp(prefix="gv_ro_"))
    before = sorted(p.name for p in probe.iterdir())
    gold_view.build(tf="1h", data_dir=probe, fetcher=fake_fetcher,
                    cache=gold_view.BarCache(), spot_cache=gold_view.BarCache(),
                    spot_fetcher=fake_quote)
    check("a full build writes nothing to disk", sorted(p.name for p in probe.iterdir()) == before)

    passed = sum(1 for r in RESULTS if r)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    if passed != len(RESULTS):
        print("FAIL")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
