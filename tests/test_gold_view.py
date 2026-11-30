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
  * the shared analytics never print "Bitcoin" on a Gold page.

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
DELTAS = {"5m": timedelta(minutes=5), "15m": timedelta(minutes=15),
          "1h": timedelta(hours=1), "4h": timedelta(hours=4), "1d": timedelta(days=1)}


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


def fake_fetcher(tf):
    if tf == "4h":
        raise RuntimeError("no native 4h bar source")
    return {"symbol": gold_view.SYMBOL, "bars": make_bars(delta=DELTAS[tf]),
            "source": "mock", "meta": {"name": "Gold futures (GC=F)"}}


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
              and len(offline["failed"]) == 5)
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
          failing["available"] is False and len(failing["failed"]) == 5
          and "boom" in failing["failed"][0]["error"])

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
                       "urllib", "concurrent", "datetime", "pathlib", "btc_view"},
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
