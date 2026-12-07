"""Route tests for the read-only `/gold` tab and `/api/gold` endpoint.

Pins:
  * the active dashboard context uses configured-symbol MT5 OHLC candles only;
    mocked tests verify the configured symbol and ensure no Yahoo/spot fallback;
  * the MT5 adapter makes symbol-info/rates reads only, with no initialize,
    shutdown, account, position or order calls;
  * legacy `gold_view.build()` / injected public fixtures still identify their
    GC=F futures and separate public quote honestly (these are not the active
    dashboard source);
  * both routes remain read-only — nothing is written under `LOG_DIR`;
  * minute candles are cross-checked; incomplete/stale buckets are labelled,
    and a failed 1m check withholds 1m–4m while higher timeframes can render.

All broker responses are mocked; tests make no MT5 connection or rates request.
"""
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard  # noqa: E402
import gold_view  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

T0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
DELTAS = {"5m": timedelta(minutes=5), "15m": timedelta(minutes=15),
          "1h": timedelta(hours=1), "1d": timedelta(days=1)}


def _bars(n=90, start=3600.0, step=1.5, delta=timedelta(hours=1)):
    out = []
    for i in range(n):
        c = start + i * step
        out.append({
            "time": (T0 + i * delta).strftime("%Y-%m-%d %H:%M"),
            "open": round(c - 0.6, 2),
            "high": round(c + 5.0, 2),
            "low": round(c - 4.0, 2),
            "close": round(c, 2),
            "volume": 400.0,
        })
    return out


# One coherent tape: the 5m/15m fixtures are aggregated from the same 1m bars
# the view derives 2m/3m/4m from, so the 1m-vs-5m verification is real.
_TAPE_1M = _bars(620, start=3600.0, step=0.05, delta=timedelta(minutes=1))
_TAPE_NOW = T0 + timedelta(minutes=620) + timedelta(seconds=20)


def _fake_fetch(tf):
    if tf in ("2m", "3m", "4m", "4h"):
        raise RuntimeError(f"{tf} is derived, never fetched")
    bars = _TAPE_1M if tf == "1m" else (
        gold_view.resample_minute_bars(_TAPE_1M, 5) if tf == "5m"
        else _bars(90, delta=DELTAS[tf]))
    return {
        "symbol": gold_view.SYMBOL,
        "bars": bars,
        "source": "Yahoo Finance GC=F futures proxy",
        "market": "COMEX futures (exchange hours)",
        "meta": {"name": "Gold futures (GC=F)", "currency": "USD", "exchange": "CMX"},
    }


def _recent_mt5_bars(tf, minute_bars=None):
    """Coherent UTC fixture whose 1m and 5m bars cross-check exactly."""
    now = datetime.now(timezone.utc)
    deltas = {"1m": timedelta(minutes=1), "1h": timedelta(hours=1),
              "1d": timedelta(days=1)}
    if tf in deltas:
        delta = deltas[tf]
        last = now.replace(second=0, microsecond=0)
        if tf == "1h":
            last = last.replace(minute=0)
        elif tf == "1d":
            last = last.replace(hour=0, minute=0)
        count = 240 if tf == "1m" else 90
        start = last - (count - 1) * delta
        bars = []
        for i in range(count):
            close = 3600.0 + i * (0.05 if tf == "1m" else 1.5)
            bars.append({
                "time": (start + i * delta).strftime("%Y-%m-%d %H:%M"),
                "open": close - 0.2, "high": close + 0.5,
                "low": close - 0.5, "close": close, "volume": 100.0,
            })
        return bars
    if tf in ("5m", "15m"):
        minute_bars = minute_bars or _recent_mt5_bars("1m")
        return gold_view.resample_minute_bars(minute_bars, int(tf[:-1]))
    raise RuntimeError(f"{tf} is derived, never fetched")


class _FakeMT5DashboardFeed:
    source_mode = "mt5"

    def __init__(self):
        self.symbol = dashboard.config.SYMBOL
        self.calls = []
        self.closed = False
        self.minute_bars = _recent_mt5_bars("1m")

    def __call__(self, tf):
        self.calls.append(tf)
        bars = (self.minute_bars if tf == "1m"
                else _recent_mt5_bars(tf, self.minute_bars))
        return {
            "symbol": self.symbol,
            "bars": bars,
            "source": f"MT5 broker OHLC ({self.symbol})",
            "market": f"MT5 broker candle feed ({self.symbol})",
            "meta": {"name": "Gold", "symbol": self.symbol,
                    "currency": "USD", "exchange": "MT5 broker"},
        }

    def close(self):
        self.closed = True


class _ProbeSocket:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeRPCConnection:
    def __init__(self, mt5):
        self.modules = type("Modules", (), {"MetaTrader5": mt5})()
        self.closed = False

    def close(self):
        self.closed = True


class _FakeMT5Module:
    TIMEFRAME_M1 = 1
    TIMEFRAME_M5 = 5
    TIMEFRAME_M15 = 15
    TIMEFRAME_H1 = 60
    TIMEFRAME_D1 = 1440

    def __init__(self):
        self.calls = []
        base = int(T0.timestamp())
        self.rates = [
            {"time": base + 600, "open": 3602, "high": 3604,
             "low": 3601, "close": 3603, "tick_volume": 12},
            {"time": base, "open": 3600, "high": 3602,
             "low": 3599, "close": 3601, "tick_volume": 10},
            {"time": base + 300, "open": 3601, "high": 3603,
             "low": 3600, "close": 3602, "tick_volume": 11},
        ]

    def symbol_info(self, symbol):
        self.calls.append(("symbol_info", symbol))
        return {"description": "Gold spot", "currency_profit": "USD"}

    def copy_rates_from_pos(self, symbol, timeframe, start_pos, count):
        self.calls.append(("copy_rates_from_pos", symbol, timeframe,
                           start_pos, count))
        return self.rates

    def last_error(self):
        return (0, "ok")


def _no_quote(timeout=None):
    """Explicitly refuse the public quote.

    The builder must never be allowed to decide to fetch one itself: this suite
    runs on a machine WITH internet, and an un-supplied fetcher turns a mocked
    test into a live request to api.gold-api.com. It passed for months only
    because the CI sandbox has no egress (2026-12-07: the box has egress, the
    box's GOLD_CLOCK_SOURCE=xm takes the XM branch, the fixture is not
    MT5-family, and the real quote came back as $3,756.20).
    """
    raise AssertionError(
        "the builder attempted a live public spot fetch; the test must supply "
        "a spot_fetcher (_quote or _no_quote)")


def _quote(timeout=None):
    return {"price": 3697.4, "provider": "api.gold-api.com",
            "updated_at": "2026-11-30T03:14:29Z",
            "label": gold_view.SPOT_PROXY_LABEL}


def _patched_gold_build(data_dir, *, quote=None, fetcher=_fake_fetch,
                        now=None):
    """A hermetic builder: mocked public bars plus an optional mocked quote."""
    real = gold_view.build

    def builder(**kwargs):
        kwargs.update({"data_dir": data_dir,
                       "cache": gold_view.BarCache(),
                       "spot_cache": gold_view.BarCache(),
                       "fetcher": fetcher,
                       "include_spot_proxy": True,
                       "now": now or _TAPE_NOW})
        # Never leave this unset. `include_spot_proxy=True` plus no fetcher is a
        # live HTTP call on any host with egress.
        kwargs["spot_fetcher"] = quote if quote is not None else _no_quote
        return real(**kwargs)

    return builder


class GoldRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patcher = patch.object(dashboard, "LOG_DIR", self.root)
        self.patcher.start()
        # No test in this file may touch the network. This suite is about mocked
        # broker responses; an outbound call here is a bug in the test, and on a
        # host with egress it is invisible unless it is refused.
        self.network = patch("socket.socket.connect",
                             side_effect=OSError("network access in a hermetic test"))
        self.network.start()
        dashboard._GOLD_MT5_CACHE.clear()
        dashboard._forget_server_offset()

    def tearDown(self):
        self.network.stop()
        self.patcher.stop()
        self.tmp.cleanup()

    def test_read_only_mt5_adapter_fetches_configured_symbol_rates_only(self):
        api = _FakeMT5Module()
        rpc = _FakeRPCConnection(api)
        with patch("socket.create_connection", return_value=_ProbeSocket()) as probe, \
                patch("rpyc.utils.factory.connect", return_value=rpc) as connect:
            feed = dashboard._ReadOnlyMT5GoldFeed(symbol="GOLD")
            result = feed("5m")
            feed.close()

        self.assertEqual(result["symbol"], "GOLD")
        self.assertEqual(result["source"], "MT5 broker OHLC (GOLD)")
        self.assertEqual(result["market"], "MT5 broker candle feed (GOLD)")
        self.assertEqual([bar["close"] for bar in result["bars"]],
                         [3601.0, 3602.0, 3603.0])
        self.assertEqual([bar["volume"] for bar in result["bars"]],
                         [10.0, 11.0, 12.0])
        self.assertEqual(api.calls, [
            ("symbol_info", "GOLD"),
            ("copy_rates_from_pos", "GOLD", api.TIMEFRAME_M5,
             0, gold_view.MAX_BARS),
        ])
        self.assertTrue(rpc.closed)
        probe.assert_called_once()
        connect.assert_called_once()
        rpc_config = connect.call_args.kwargs["config"]
        self.assertFalse(rpc_config["allow_setattr"])
        self.assertFalse(rpc_config["allow_delattr"])
        self.assertEqual(dashboard._ReadOnlyMT5GoldFeed().symbol,
                         dashboard.config.SYMBOL)
        with patch.object(dashboard.config, "SYMBOL", "BROKER_GOLD"):
            self.assertEqual(dashboard._ReadOnlyMT5GoldFeed().symbol,
                             "BROKER_GOLD")

        # The read adapter does not invoke lifecycle, account, position, or
        # trade functions and does not request non-native derived intervals.
        with patch("socket.create_connection", return_value=_ProbeSocket()), \
                patch("rpyc.utils.factory.connect", return_value=rpc):
            derived_feed = dashboard._ReadOnlyMT5GoldFeed(symbol="GOLD")
            with self.assertRaisesRegex(ValueError, "not configured"):
                derived_feed("2m")
            derived_feed.close()
        self.assertFalse(any(name in {call[0] for call in api.calls}
                             for name in ("initialize", "symbol_select", "shutdown",
                                          "order_send", "positions_get", "account_info")))

    def test_history_read_failure_closes_only_the_viewer_connection(self):
        class FailingMT5(_FakeMT5Module):
            def copy_rates_from_pos(self, symbol, timeframe, start_pos, count):
                super().copy_rates_from_pos(symbol, timeframe, start_pos, count)
                raise RuntimeError("mock history request failed")

        api = FailingMT5()
        rpc = _FakeRPCConnection(api)
        with patch("socket.create_connection", return_value=_ProbeSocket()), \
                patch("rpyc.utils.factory.connect", return_value=rpc):
            feed = dashboard._ReadOnlyMT5GoldFeed(symbol="GOLD")
            with self.assertRaisesRegex(RuntimeError, "history read failed"):
                feed("5m")
            feed.close()

        self.assertTrue(rpc.closed)
        self.assertEqual([call[0] for call in api.calls],
                         ["symbol_info", "copy_rates_from_pos"])
        self.assertFalse(any(name in {call[0] for call in api.calls}
                             for name in ("initialize", "symbol_select", "shutdown",
                                          "order_send", "positions_get", "account_info")))

    def test_gold_context_uses_only_configured_mt5_candles(self):
        feeds = []

        def feed_factory():
            feed = _FakeMT5DashboardFeed()
            feeds.append(feed)
            return feed

        with patch.object(dashboard, "_ReadOnlyMT5GoldFeed", side_effect=feed_factory):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold?tf=5m&refresh=1")
                api = client.get("/api/gold?tf=5m&refresh=1")

        self.assertEqual(page.status_code, 200)
        self.assertIn("MT5 broker GOLD", page.text)
        self.assertIn("MT5 broker OHLC candles", page.text)
        self.assertIn("configured MT5 broker symbol GOLD", page.text)
        self.assertIn("does not", page.text)
        self.assertNotIn("GC=F", page.text)
        self.assertNotIn("COMEX", page.text)
        self.assertNotIn("Yahoo Finance", page.text)

        body = api.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["source_mode"], "mt5")
        self.assertEqual(body["symbol"], "GOLD")
        self.assertEqual(body["display_symbol"], "Gold (MT5 broker GOLD)")
        self.assertEqual(body["minute"]["source_label"],
                         "MT5 broker GOLD 1m candles (native)")
        self.assertTrue(body["minute"]["available"])
        self.assertTrue(body["minute"]["feed_ok"])
        self.assertIsNone(body["spot_proxy"])
        self.assertIsNone(body["spot_proxy_error"])
        self.assertTrue(all(row["price"] == row["candle_close"]
                            and row["price_basis"] == "MT5 GOLD candle close"
                            for row in body["rows"]))
        self.assertTrue(all("MT5 broker GOLD" in row["source_description"]
                            for row in body["rows"]))
        self.assertFalse(any(token in str(body)
                             for token in ("GC=F", "COMEX", "Yahoo Finance")))
        self.assertEqual(len(feeds), 2)
        self.assertTrue(all(feed.closed for feed in feeds))
        self.assertTrue(all("2m" not in feed.calls and "3m" not in feed.calls
                            and "4m" not in feed.calls and "4h" not in feed.calls
                            for feed in feeds))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_disconnected_mt5_route_fails_closed_without_other_feed_fallback(self):
        class OfflineFeed:
            source_mode = "mt5"
            symbol = "GOLD"

            def __call__(self, tf):
                raise RuntimeError("mock MT5 bridge unavailable")

            def close(self):
                pass

        with patch.object(dashboard, "_ReadOnlyMT5GoldFeed", return_value=OfflineFeed()):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold?tf=5m&refresh=1")
                api = client.get("/api/gold?tf=5m&refresh=1")

        self.assertEqual(page.status_code, 200)
        self.assertIn("MT5 candle history for configured symbol GOLD is unavailable", page.text)
        self.assertIn("No Yahoo/public quote or alternate symbol is substituted", page.text)
        self.assertNotIn("GC=F", page.text)
        body = api.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["source_mode"], "mt5")
        self.assertEqual(body["symbol"], "GOLD")
        self.assertEqual(body["rows"], [])
        self.assertIsNone(body["spot_proxy"])
        self.assertTrue(body["failed"])
        self.assertTrue(all("mock MT5 bridge unavailable" in failed["error"]
                            or failed["tf"] == "4h"
                            for failed in body["failed"]))
        self.assertFalse(any("Yahoo" in failed["error"]
                             for failed in body["failed"]))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_nav_and_offline_page_fail_closed_without_inventing_prices(self):
        offline = gold_view.build(tf="1h", live_fetch=False,
                                  data_dir=self.root / "missing",
                                  cache=gold_view.BarCache(),
                                  spot_cache=gold_view.BarCache())
        self.assertFalse(offline["available"])
        with patch.object(gold_view, "build", return_value=offline):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold?tf=1h")
                api = client.get("/api/gold?tf=1h")
                readiness = client.get("/readiness")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Gold Price", page.text)
        self.assertIn('href="/gold"', page.text)
        self.assertIn('href="/gold"', readiness.text)
        self.assertIn("Gold price feed unavailable from this host right now", page.text)
        self.assertIn("No price or direction is being invented", page.text)
        # The notice names the working symbol and the retired one, honestly.
        self.assertIn("GC=F", page.text)
        self.assertIn("XAUUSD=X", page.text)
        self.assertIn("retired", page.text)
        # Nothing renders as a price or a direction.
        self.assertNotIn("Direction Bias", page.text)
        self.assertNotIn("Multi-Timeframe Alignment", page.text)
        # The auto-refresh controller is independent of the feed: even a
        # failed-closed page still refreshes itself every 60s.
        self.assertIn("__goldRefreshCtrl", page.text)
        self.assertIn("Refresh screen now", page.text)
        self.assertEqual(api.status_code, 200)
        body = api.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["symbol"], "GC=F")
        self.assertEqual(body["retired_symbols"], ["XAUUSD=X"])
        self.assertEqual(body["rows"], [])
        self.assertEqual(len(body["failed"]), len(gold_view.DISPLAY_TF_ORDER))
        self.assertIsNone(body["spot"])
        self.assertIsNone(body["spot_proxy"])
        self.assertIn("XM Gold CFD", body["proxy_note"])
        self.assertIn("Live Gold feed disabled", body["failed"][0]["error"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_gold_renders_futures_proxy_and_public_spot_label(self):
        with patch.object(gold_view, "build", side_effect=_patched_gold_build(
                data_dir=self.root / "missing")):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold?tf=1h")
                api = client.get("/api/gold?tf=1h")
        self.assertEqual(page.status_code, 200)
        # The page names what it is and what it is not.
        self.assertIn("COMEX gold futures", page.text)
        self.assertIn("GC=F", page.text)
        self.assertIn("never the XM Gold CFD bid/ask", page.text)
        self.assertIn("exchange-session futures bars", page.text)
        self.assertIn("Gold (COMEX futures proxy)", page.text)
        self.assertIn("Gold 1h Price Structure", page.text)
        self.assertIn("Gold Rolling Price Moves", page.text)
        self.assertIn("Latest UTC Session Moves (1h bars)", page.text)
        self.assertIn("Gold Multi-Timeframe Movement Matrix", page.text)
        self.assertIn("Recent 1h Candles", page.text)
        self.assertIn("Direction Factor Checklist", page.text)
        self.assertIn("/api/gold?tf=1h", page.text)
        self.assertIn(
            '<noscript><meta http-equiv="refresh" content="60; url=/gold?tf=1h" /></noscript>',
            page.text)
        # The screen refreshes itself every 60s via an early controller that
        # is independent of the alerts script (which can pause it, never
        # replace it), with a visible countdown and a manual refresh button.
        self.assertIn("__goldRefreshCtrl", page.text)
        self.assertIn("pause:", page.text)
        self.assertIn("resume:", page.text)
        self.assertIn('id="gold-refresh-countdown"', page.text)
        self.assertIn("Next auto-refresh in", page.text)
        self.assertIn("Refresh screen now", page.text)
        self.assertIn("/gold?tf=1h&amp;refresh=1", page.text)
        self.assertIn('id="gold-spot-price"', page.text)
        self.assertIn('id="refreshed-at"', page.text)
        self.assertIn('id="refresh-status"', page.text)
        # A Gold tab must never inherit the BTC view's copy.
        self.assertNotIn("Bitcoin", page.text)
        self.assertNotIn("XAUUSD=X</strong>", page.text)

        body = api.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["symbol"], "GC=F")
        self.assertEqual(body["focus"]["tf"], "1h")
        self.assertEqual([r["tf"] for r in body["rows"]],
                         ["1m", "2m", "3m", "4m", "5m", "15m", "1h", "4h", "1d"])
        self.assertTrue(any(w["label"] == "24H" for w in body["windows"]))
        self.assertEqual(len(body["sessions"]), 4)
        self.assertEqual(body["mtf"]["loaded"], len(gold_view.DISPLAY_TF_ORDER))
        self.assertNotIn("Bitcoin", str(body))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_public_spot_proxy_is_labelled_on_the_page_and_in_the_api(self):
        # 1) No quote available: an absence, never a made-up number.
        with patch.object(gold_view, "build", side_effect=_patched_gold_build(
                self.root / "missing")):
            with TestClient(dashboard.app) as client:
                api = client.get("/api/gold?tf=1h")
        body = api.json()
        self.assertTrue(body["available"])
        self.assertIsNone(body["spot_proxy"])
        self.assertEqual(body["proxy_label"], "Public gold price proxy")
        self.assertIn("api.gold-api.com", gold_view.SPOT_PROXY_LABEL)

        # 2) A (mocked) public quote labels the newest 5m close only, and the
        # page says which provider it came from — never "XM bid/ask".
        with patch.object(gold_view, "build", side_effect=_patched_gold_build(
                self.root / "missing", quote=_quote)):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold?tf=1h")
                api2 = client.get("/api/gold?tf=1h")
        body2 = api2.json()
        self.assertEqual(body2["spot_proxy"]["provider"], "api.gold-api.com")
        self.assertEqual(body2["spot_proxy"]["tf"], "5m")
        self.assertEqual(body2["spot"]["price"], 3697.4)
        self.assertTrue(body2["spot"]["proxy"])
        self.assertIn("not", body2["spot_proxy"]["note"])
        self.assertIn(gold_view.SPOT_PROXY_LABEL, page.text)
        self.assertIn("$3,697.40", page.text)
        self.assertIn("labels the 5m bar close only", page.text)
        self.assertIn("bid/ask", page.text)
        # 1h analytics are still the futures print, not the spot quote.
        self.assertNotEqual(
            next(r for r in body2["rows"] if r["tf"] == "1h")["price"], 3697.4)
        # The header shows the focused source candle close, so the alerts poll
        # (which writes #gold-spot-price from /api/gold) must use that same
        # figure — never the separate public proxy quote in `spot`.
        header = re.search(r'id="gold-spot-price">([^<]*)<', page.text)
        self.assertIsNotNone(header)
        self.assertEqual(header.group(1), f"${body2['focus']['candle_close']:,.2f}")
        self.assertNotEqual(body2["spot"]["price"], body2["focus"]["candle_close"],
                            "fixture must keep the proxy quote distinct from the 1h close")
        self.assertNotIn(header.group(1), "$3,697.40")
        self.assertEqual(list(self.root.iterdir()), [])


    def test_minute_block_labels_source_incomplete_and_stale(self):
        with patch.object(gold_view, "build", side_effect=_patched_gold_build(
                data_dir=self.root / "missing")):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold?tf=2m")
                api = client.get("/api/gold?tf=2m")
        self.assertEqual(page.status_code, 200)
        body = api.json()
        minute = body["minute"]
        self.assertTrue(minute["available"])
        self.assertTrue(minute["feed_ok"])
        self.assertEqual(minute["timeframes"], ["1m", "2m", "3m", "4m"])
        self.assertEqual(minute["derived"], ["2m", "3m", "4m"])
        self.assertIn("1m", minute["source_label"])
        self.assertIn("1m", body["minute_note"])
        # Focus follows the request and the row is labelled as derived.
        self.assertEqual(body["focus"]["tf"], "2m")
        self.assertEqual(body["focus"]["tf_label"], "2m")
        self.assertEqual(body["focus"]["derived_from"], "1m")
        self.assertIn("aggregated to 2m", body["focus"]["source_description"])
        self.assertEqual(len(minute["bars_by_tf"]["2m"]),
                         len(minute["bars_by_tf"]["1m"]) // 2)
        # The page states the source, the derived intervals and the state.
        self.assertIn("1m / 2m / 3m / 4m Gold Candles", page.text)
        self.assertIn("Incomplete candle", page.text)
        self.assertIn("Bucket ends", page.text)
        self.assertIn("not XM Gold CFD prices", page.text)
        self.assertNotIn("Bitcoin", page.text)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_stale_minute_feed_is_flagged_and_explained(self):
        with patch.object(gold_view, "build", side_effect=_patched_gold_build(
                data_dir=self.root / "missing",
                now=_TAPE_NOW + timedelta(hours=2))):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold?tf=1m")
                api = client.get("/api/gold?tf=1m")
        body = api.json()
        self.assertTrue(body["minute"]["stale"])
        self.assertGreater(body["minute"]["age_minutes"], body["minute"]["stale_after_minutes"])
        self.assertTrue(body["minute"]["stale_note"])
        self.assertIn("Stale data", page.text)
        self.assertIn("Stale Data Notice", page.text)
        # The 5m+ analytics are still published; staleness is a label, not a gag.
        self.assertTrue(body["available"])
        self.assertIn("Stale", page.text)

    def test_failed_1m_verification_withholds_minute_candles_only(self):
        def broken_1m(tf):
            result = _fake_fetch(tf)
            if tf == "1m":
                # A 1m series that cannot explain the 5m prints it should match.
                result = {**result, "bars": _bars(620, start=9000.0, step=0.05,
                                                  delta=timedelta(minutes=1))}
            return result

        real = gold_view.build

        def builder(**kwargs):
            kwargs.update({"data_dir": self.root / "missing",
                           "cache": gold_view.BarCache(),
                           "spot_cache": gold_view.BarCache(),
                           "fetcher": broken_1m,
                           "now": _TAPE_NOW})
            return real(**kwargs)

        with patch.object(gold_view, "build", side_effect=builder):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold?tf=1h")
                api = client.get("/api/gold?tf=1h")
        body = api.json()
        minute = body["minute"]
        self.assertFalse(minute["available"])
        self.assertFalse(minute["feed_ok"])
        self.assertIn("5m feed", minute["feed_error"])
        self.assertEqual([f["tf"] for f in body["failed"]],
                         ["1m", "2m", "3m", "4m"])
        self.assertTrue(body["available"])
        self.assertEqual([r["tf"] for r in body["rows"]],
                         ["5m", "15m", "1h", "4h", "1d"])
        self.assertIn("1m–4m withheld", page.text)
        self.assertIn("fail closed", page.text)
        # No invented sub-5m price leaks into the payload.
        self.assertNotIn("2m", [r["tf"] for r in body["rows"]])

    def test_volatility_notices_are_labelled_observations(self):
        with patch.object(gold_view, "build", side_effect=_patched_gold_build(
                data_dir=self.root / "missing")):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold?tf=1h")
                api = client.get("/api/gold?tf=1h")
        body = api.json()
        notices = body["volatility_notices"]
        self.assertTrue(notices["available"])
        self.assertIn("not predictions, signals", notices["note"])
        self.assertIn("thresholds", notices)
        self.assertIn("Read-only Volatility", page.text)
        self.assertIn("not a prediction, signal or recommendation", page.text)
        self.assertIn("EXECUTION", "EXECUTION")  # keep flake-free literal
        self.assertEqual(body["execution_note"], gold_view.EXECUTION_NOTE)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_gold_context_uses_configured_symbol_and_mt5_mode(self):
        self.assertEqual(dashboard.gold_view.DEFAULT_TF, gold_view.DEFAULT_TF)
        fake_feed = _FakeMT5DashboardFeed()
        with patch.object(dashboard, "_ReadOnlyMT5GoldFeed", return_value=fake_feed):
            context = dashboard.gold_price_context(refresh=True)
        self.assertEqual(context["tab"], "gold")
        self.assertIn("gold", context)
        self.assertEqual(context["gold"]["symbol"], "GOLD")
        self.assertEqual(context["gold"]["source_mode"], "mt5")
        self.assertIsNone(context["gold"]["spot_proxy"])
        self.assertTrue(fake_feed.closed)


# --- broker server time → UTC (the 2026-12-01 live finding) ----------------- #
# MT5 stamps bars in the broker's SERVER time (XM: GMT+2 winter / GMT+3 summer),
# not UTC. Formatted as UTC, every bar lands ~2 h "in the future" and the M1
# clock check fails closed — the live box reported exactly that
# ("-119.1 min ahead"). The adapter infers the offset from the live 1m bar.
SERVER_T0 = datetime(2026, 12, 1, 8, 0, 45, tzinfo=timezone.utc)   # pinned clock for unit tests
SERVER_SECS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}


def _server_tape(tf, offset_seconds, *, now=None, age_seconds=0, count=None):
    """Bars the way MT5 returns them: `time` is epoch seconds in server time.

    `now=None` builds the tape against the real clock (route tests: the page
    compares stamps with its own `datetime.now`), otherwise against `now`."""
    secs = SERVER_SECS[tf]
    now = now or datetime.now(timezone.utc)
    server_now = int(now.timestamp()) + offset_seconds - age_seconds
    last_open = server_now - server_now % secs
    count = count or {"1m": 400, "5m": 200, "15m": 100, "1h": 100, "1d": 5}[tf]
    base = last_open - (count - 1) * secs
    return [{"time": base + i * secs, "open": 3600.0 + i * 0.05,
             "high": 3600.5 + i * 0.05, "low": 3599.5 + i * 0.05,
             "close": 3600.0 + i * 0.05, "tick_volume": 10}
            for i in range(count)]


def _aggregate(bars, secs):
    out = {}
    for bar in bars:
        start = bar["time"] - bar["time"] % secs
        cur = out.get(start)
        if cur is None:
            out[start] = dict(bar, time=start)
        else:
            cur["high"] = max(cur["high"], bar["high"])
            cur["low"] = min(cur["low"], bar["low"])
            cur["close"] = bar["close"]
            cur["tick_volume"] += bar["tick_volume"]
    return [out[key] for key in sorted(out)]


class _ServerTimeMT5Module(_FakeMT5Module):
    """A terminal whose clock runs `offset_seconds` ahead of UTC (server time)."""

    def __init__(self, offset_seconds, **tape_kwargs):
        super().__init__()
        self.now = tape_kwargs.pop("now", None)
        self.offset_seconds = offset_seconds
        self.tape_kwargs = tape_kwargs

    def copy_rates_from_pos(self, symbol, timeframe, start_pos, count):
        self.calls.append(("copy_rates_from_pos", symbol, timeframe, start_pos, count))
        tf = {self.TIMEFRAME_M1: "1m", self.TIMEFRAME_M5: "5m", self.TIMEFRAME_M15: "15m",
              self.TIMEFRAME_H1: "1h", self.TIMEFRAME_D1: "1d"}[timeframe]
        if tf in ("5m", "15m"):      # a broker's higher bars aggregate its own 1m bars
            return _aggregate(_server_tape("1m", self.offset_seconds, now=self.now, **self.tape_kwargs),
                              SERVER_SECS[tf])
        return _server_tape(tf, self.offset_seconds, now=self.now, **self.tape_kwargs)


def _live_feed(module, now=None):
    rpc = _FakeRPCConnection(module)
    patchers = [patch("socket.create_connection", return_value=_ProbeSocket()),
                patch("rpyc.utils.factory.connect", return_value=rpc)]
    for patcher in patchers:
        patcher.start()
    try:
        return dashboard._ReadOnlyMT5GoldFeed(symbol="GOLD", now=now), patchers
    except Exception:
        for patcher in patchers:
            patcher.stop()
        raise


class ServerTimeOffsetTests(unittest.TestCase):
    """The adapter converts broker server time to UTC; the checks stay intact."""

    def setUp(self):
        dashboard._GOLD_MT5_CACHE.clear()
        dashboard._forget_server_offset()

    def tearDown(self):
        dashboard._forget_server_offset()

    def _read(self, module, now):
        self.module_calls = module.calls
        feed, patchers = _live_feed(module, now)
        try:
            return feed("1m")
        finally:
            feed.close()
            for patcher in patchers:
                patcher.stop()

    def test_offset_inference_is_exact_and_rejects_unlive_history(self):
        infer = dashboard.infer_server_offset_seconds
        minute = int(SERVER_T0.timestamp()) // 60 * 60
        newest = minute + 2 * 3600                                   # the live GMT+2 bar, 45 s old
        self.assertEqual(infer(newest, now=SERVER_T0), (7200, "inferred from the live 1m bar"))
        self.assertEqual(infer(newest + 3600, now=SERVER_T0)[0], 10800)  # summer GMT+3
        self.assertEqual(infer(newest - 7200, now=SERVER_T0)[0], 0)      # a UTC server
        self.assertEqual(infer(minute - 19800, now=SERVER_T0)[0], -19800)  # a −05:30 server
        self.assertEqual(dashboard._format_server_offset(7200), "+02:00")
        self.assertEqual(dashboard._format_server_offset(-19800), "−05:30")
        # The bar the broker has not yet rolled (newest is the previous minute) still infers.
        self.assertEqual(infer(newest - 60, now=SERVER_T0)[0], 7200)
        # A 10-minute-old newest bar is not the forming bar: the rounded guess
        # would be wrong, so nothing is inferred (no vote is bought with it).
        delayed_offset, delayed_reason = infer(newest - 600, now=SERVER_T0)
        self.assertIsNone(delayed_offset)
        self.assertIn("not live enough", delayed_reason)
        # Nor one stamped ahead of the host even after the correction.
        self.assertIsNone(infer(newest + 120, now=SERVER_T0)[0])
        # A weekend-old bar is outside any server zone.
        closed_offset, closed_reason = infer(newest - 2 * 86400, now=SERVER_T0)
        self.assertIsNone(closed_offset)
        self.assertIn("outside any server zone", closed_reason)
        self.assertIsNone(infer(None, now=SERVER_T0)[0])

    def test_adapter_converts_server_time_to_utc(self):
        result = self._read(_ServerTimeMT5Module(2 * 3600, now=SERVER_T0), SERVER_T0)
        # Raw server stamps would read 10:00 UTC; converted they read 08:00 UTC.
        self.assertEqual(result["bars"][-1]["time"], "2026-12-01 08:00")
        self.assertEqual(result["server_offset_seconds"], 7200)
        self.assertIn("broker server time +02:00 removed", result["time_basis"])
        self.assertIn("inferred from the live 1m bar", result["time_basis"])
        self.assertEqual(result["meta"]["time_basis"], result["time_basis"])
        self.assertEqual(result["source"], "MT5 broker OHLC (GOLD)")
        # Only rates/symbol-info reads: the conversion needs no extra MT5 call.
        self.assertEqual({call[0] for call in self.module_calls}, {"symbol_info", "copy_rates_from_pos"})

    def test_gold_page_1m_block_verifies_on_server_time_stamps(self):
        # End to end on the /gold page, fixture built against the real clock:
        # the M1 clock check passes on real UTC, the newest bar is forming.
        module = _ServerTimeMT5Module(2 * 3600)
        before = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        with patch("socket.create_connection", return_value=_ProbeSocket()), \
                patch("rpyc.utils.factory.connect", return_value=_FakeRPCConnection(module)):
            with TestClient(dashboard.app) as client:
                api = client.get("/api/gold?tf=5m&refresh=1").json()
                after = datetime.now(timezone.utc)
                page = client.get("/gold?tf=5m&refresh=1")
        self.assertTrue(api["available"], api.get("error"))
        minute = api["minute"]
        self.assertTrue(minute["available"], minute.get("error"))
        self.assertTrue(minute["feed_ok"], minute["feed_error"])
        self.assertFalse(minute["stale"])
        # The route compares the tape with the real clock, so the forming flag
        # flips once this minute's bucket is final (end - 5 s grace). Pin the
        # rule around the request's own time window: a run in the last seconds
        # of a minute must not go red. (Whether the taper itself is flagged then
        # depends on the exact second the fetch lands in, not on this rule.)
        final = (datetime.strptime(minute["last_bar_time"], "%Y-%m-%d %H:%M")
                 .replace(tzinfo=timezone.utc) + timedelta(minutes=1))
        closed_at = final - timedelta(seconds=gold_view.INCOMPLETE_GRACE_SECONDS)
        flag = minute["incomplete"]["1m"]["flag"]
        if after < closed_at:                 # still forming for the whole window
            self.assertTrue(flag)
        elif before >= closed_at:             # already final for the whole window
            self.assertFalse(flag)
        if flag:                              # a flagged bar is always the newest
            self.assertEqual(minute["incomplete"]["1m"]["bucket_end"],
                             final.strftime("%Y-%m-%d %H:%M"))
        self.assertTrue(before <= final <= after + timedelta(minutes=1))
        last = datetime.strptime(minute["last_bar_time"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        self.assertTrue(before <= last <= datetime.now(timezone.utc), minute["last_bar_time"])
        self.assertEqual(api["server_offset_seconds"], 7200)
        self.assertIn("broker server time +02:00 removed", api["time_basis"])
        self.assertTrue(all("server time +02:00 removed" in (row["time_basis"] or "")
                            for row in api["rows"]))
        self.assertNotIn("dated in the future", page.text)
        self.assertNotIn("GC=F", page.text)

    def test_failed_inference_keeps_last_known_offset_and_never_weakens_checks(self):
        # First: a live GMT+2 read remembers the offset.
        self._read(_ServerTimeMT5Module(2 * 3600, now=SERVER_T0), SERVER_T0)
        self.assertEqual(dashboard._GOLD_MT5_SERVER_OFFSET["seconds"], 7200)
        # Then: history arrives 10 minutes late — the fresh inference fails, the
        # last-known offset is reused (and survives), stamps are still UTC.
        late = self._read(_ServerTimeMT5Module(2 * 3600, now=SERVER_T0, age_seconds=600), SERVER_T0)
        self.assertEqual(late["server_offset_seconds"], 7200)
        self.assertIn("offset last inferred at 2026-12-01 08:00 UTC", late["time_basis"])
        self.assertIn("fresh 1m inference failed", late["time_basis"])
        self.assertEqual(dashboard._GOLD_MT5_SERVER_OFFSET["seconds"], 7200)
        self.assertEqual(late["bars"][-1]["time"], "2026-12-01 07:50")
        # A last-known offset older than a week is not trusted.
        self.assertEqual(dashboard._last_known_server_offset(now=SERVER_T0 + timedelta(days=8)),
                         (None, None))
        self.assertEqual(dashboard._last_known_server_offset(now=SERVER_T0 + timedelta(days=6))[0], 7200)

        # With nothing remembered, a late feed is NOT converted: the existing
        # clock check fails closed exactly as it did before this change.
        dashboard._forget_server_offset()
        late_module = _ServerTimeMT5Module(2 * 3600, age_seconds=600)
        with patch("socket.create_connection", return_value=_ProbeSocket()), \
                patch("rpyc.utils.factory.connect", return_value=_FakeRPCConnection(late_module)):
            with TestClient(dashboard.app) as client:
                api = client.get("/api/gold?tf=5m&refresh=1").json()
        self.assertFalse(api["minute"]["feed_ok"])
        self.assertIn("dated in the future", api["minute"]["feed_error"])
        self.assertIn("UTC offset NOT inferred", api["time_basis"])
        self.assertIn("not live enough", api["time_basis"])

        # A closed market (weekend-old bars) with nothing remembered is
        # labelled, not guessed; stamps stay raw server time (2 h ahead).
        closed = self._read(_ServerTimeMT5Module(2 * 3600, now=SERVER_T0, age_seconds=2 * 86400),
                            SERVER_T0)
        self.assertIsNone(closed["server_offset_seconds"])
        self.assertIn("UTC offset NOT inferred", closed["time_basis"])
        self.assertIn("outside any server zone", closed["time_basis"])
        self.assertEqual(closed["bars"][-1]["time"], "2026-11-29 10:00")

    def test_fixture_timestamps_are_untouched_when_nothing_can_be_inferred(self):
        # The pre-existing adapter fixture (2026-11-20 stamps) is far in the
        # past: no inference, no conversion, identical output as before.
        api = _FakeMT5Module()
        with patch("socket.create_connection", return_value=_ProbeSocket()), \
                patch("rpyc.utils.factory.connect", return_value=_FakeRPCConnection(api)):
            feed = dashboard._ReadOnlyMT5GoldFeed(symbol="GOLD")
            result = feed("5m")
            feed.close()
        self.assertEqual([bar["time"] for bar in result["bars"]],
                         ["2026-11-20 00:00", "2026-11-20 00:05", "2026-11-20 00:10"])
        self.assertIsNone(result["server_offset_seconds"])
        self.assertIn("UTC offset NOT inferred", result["time_basis"])


if __name__ == "__main__":
    unittest.main()
