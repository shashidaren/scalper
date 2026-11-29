"""Route tests for the read-only /btc tab, /api/btc endpoint, and /stocks redirect.

Pins:
  * `/btc` and `/api/btc` work for both Gold (`:8088`) and BTC (`:8089`) dashboard instances;
  * navigation bar links to `/btc` ("BTC Price") across routes and no longer exposes Stocks;
  * legacy `/stocks` redirects cleanly to `/btc` and `/api/stocks` returns Bitcoin-only JSON;
  * mocked/local bars render rolling moves, UTC sessions, MTF matrix, and recent candles;
  * the Early Downside Radar panel renders, is exposed as `/api/btc` -> radar_5m, and
    inherits the same fail-closed / read-only behaviour as the rest of the view;
  * when market feeds are unreachable, `/btc` fails closed (200 OK, honest unavailable
    notice, zero invented prices) and writes nothing to LOG_DIR.
"""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import btc_view  # noqa: E402
import dashboard  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def _bars(n=80, start=90000.0, step=80.0, delta=timedelta(hours=1)):
    t0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    out = []
    for i in range(n):
        c = start + i * step
        out.append({
            "time": (t0 + i * delta).strftime("%Y-%m-%d %H:%M"),
            "open": round(c - step * 0.4, 2),
            "high": round(c + 150.0, 2),
            "low": round(c - 120.0, 2),
            "close": round(c, 2),
            "volume": 250.0,
        })
    return out


class BtcRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patcher = patch.object(dashboard, "LOG_DIR", self.root)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_nav_links_to_btc_and_renders_offline_safely(self):
        offline_payload = btc_view.build(
            tf="1h",
            live_fetch=False,
            data_dir=self.root / "missing",
            cache=btc_view.BarCache(),
        )
        with patch.object(btc_view, "build", return_value=offline_payload):
            with TestClient(dashboard.app) as client:
                r = client.get("/btc?tf=1h")
                api = client.get("/api/btc?tf=1h")
                legacy = client.get("/stocks?tf=15m", follow_redirects=False)
                legacy_api = client.get("/api/stocks")
                btc_alias = client.get("/bitcoin?tf=4h&refresh=1", follow_redirects=False)
                btc_alias_api = client.get("/api/bitcoin")
                rd = client.get("/readiness")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Bitcoin Price Movements", r.text)
        self.assertIn("Live Bitcoin price feed unavailable", r.text)
        self.assertIn('href="/btc"', r.text)
        self.assertIn('href="/btc"', rd.text)
        self.assertNotIn(">Stocks<", r.text)
        self.assertEqual(api.status_code, 200)
        self.assertFalse(api.json()["available"])
        self.assertFalse(api.json()["radar_5m"]["available"])
        self.assertEqual(api.json()["radar_5m"]["level"], "UNAVAILABLE")
        self.assertFalse(api.json()["radar_5m"]["alert"]["high"])
        self.assertEqual(legacy.status_code, 307)
        self.assertEqual(legacy.headers["location"], "/btc?tf=15m")
        self.assertEqual(legacy_api.status_code, 200)
        self.assertEqual(legacy_api.json()["symbol"], "BTC-USD")
        self.assertEqual(btc_alias.status_code, 307)
        self.assertEqual(btc_alias.headers["location"], "/btc?tf=4h&refresh=1")
        self.assertEqual(btc_alias_api.status_code, 200)
        self.assertEqual(btc_alias_api.json()["symbol"], "BTC-USD")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_btc_renders_price_movements_for_gold_and_btc_instances(self):
        cache = btc_view.BarCache()

        def fake_fetch(tf):
            if tf == "4h":
                raise RuntimeError("resample from 1h")
            step_map = {"5m": 15.0, "15m": 30.0, "1h": 90.0, "1d": 220.0}
            delta_map = {
                "5m": timedelta(minutes=5),
                "15m": timedelta(minutes=15),
                "1h": timedelta(hours=1),
                "1d": timedelta(days=1),
            }
            return {
                "symbol": "BTC-USD",
                "bars": _bars(80, start=88000.0, step=step_map[tf], delta=delta_map[tf]),
                "source": "mock",
                "meta": {"name": "Bitcoin USD", "currency": "USD", "exchange": "Mock"},
            }

        real_build = btc_view.build

        def patched_build(**kw):
            kw["fetcher"] = fake_fetch
            kw["cache"] = cache
            kw["data_dir"] = self.root / "missing"
            return real_build(**kw)

        with patch.object(btc_view, "build", side_effect=patched_build):
            with TestClient(dashboard.app) as client:
                resp = client.get("/btc?tf=4h")
                api = client.get("/api/btc?tf=4h")
                legacy_followed = client.get("/stocks")
            with patch.object(dashboard.config, "SYMBOL", "BTCUSD"), \
                 patch.object(dashboard, "DASHBOARD_TITLE", "Bitcoin Scalper Dashboard"):
                with TestClient(dashboard.app) as client:
                    btc_resp = client.get("/btc?tf=1h")

        self.assertEqual(resp.status_code, 200)
        self.assertIn("Bitcoin Price Movements", resp.text)
        self.assertIn("5m Manual Trade Guide — Possible BUY, TP &amp; SL", resp.text)
        self.assertIn("Possible BUY (Entry)", resp.text)
        self.assertIn("Stop Loss (SL", resp.text)
        self.assertIn("Take Profit 1 (1.5R + BE)", resp.text)
        self.assertIn("Take Profit 2 (2.5R)", resp.text)
        self.assertIn("Manual Position Size &amp; $ Risk Preview", resp.text)
        self.assertIn("Focus 5m Chart", resp.text)
        # Browser sound alert controls inside 5m Manual Trade Guide header
        self.assertIn('id="btc-alerts-toggle"', resp.text)
        self.assertIn("Alerts: OFF", resp.text)
        self.assertIn('id="btc-alerts-mute"', resp.text)
        self.assertIn('id="btc-alerts-volume"', resp.text)
        self.assertIn('id="btc-alerts-test"', resp.text)
        self.assertIn("Test Sound", resp.text)
        self.assertIn('id="btc-alerts-notify"', resp.text)
        self.assertIn('id="btc-alert-trig-buy"', resp.text)
        self.assertIn('id="btc-alert-trig-bear"', resp.text)
        self.assertIn('id="btc-alert-trig-levels"', resp.text)
        self.assertIn('id="btc-alerts-pin"', resp.text)
        self.assertIn("AudioContext", resp.text)
        self.assertIn("scalper_btc_manual_5m_alerts_v1", resp.text)
        self.assertIn("scalper_btc_manual_5m_alert_dedup_v1", resp.text)
        self.assertIn("/api/btc?tf=", resp.text)
        # Early Downside Radar panel + its alert chip
        self.assertIn("Early Downside Radar", resp.text)
        self.assertIn('id="radar-wrap"', resp.text)
        self.assertIn('id="radar-level-badge"', resp.text)
        self.assertIn('id="radar-factor-list"', resp.text)
        self.assertIn('id="radar-history"', resp.text)
        self.assertIn('id="btc-alert-trig-radar"', resp.text)
        self.assertIn("not</strong> a backtest", resp.text)
        self.assertIn("Bitcoin Rolling Price Moves", resp.text)
        self.assertIn("Latest UTC Session Price Moves", resp.text)
        self.assertIn("Bitcoin Multi-Timeframe Movement Matrix", resp.text)
        self.assertIn("Recent 4h Candles", resp.text)
        self.assertIn("<th>vs ATR</th>", resp.text)
        self.assertIn("<th>Type</th>", resp.text)
        self.assertIn('<noscript><meta http-equiv="refresh" content="60; url=/btc?tf=4h" /></noscript>', resp.text)
        self.assertIn("Bitcoin-Only Price Reference", resp.text)
        self.assertNotIn("Watchlist Direction Scanner", resp.text)
        self.assertNotIn("Custom symbols", resp.text)

        self.assertEqual(api.status_code, 200)
        body = api.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["symbol"], "BTC-USD")
        self.assertEqual(body["focus"]["tf"], "4h")
        self.assertEqual(len(body["rows"]), 5)
        self.assertTrue(any(w["label"] == "24H" for w in body["windows"]))
        self.assertEqual(len(body["sessions"]), 4)
        self.assertTrue(body["manual_5m"]["available"])
        self.assertEqual(body["manual_5m"]["tf"], "5m")
        self.assertIn("alert", body["manual_5m"])
        self.assertEqual(
            body["manual_5m"]["alert"]["dedup_key"],
            f"{body['manual_5m']['last_bar_time']}|{body['manual_5m']['status']}|{body['manual_5m']['recommended_key']}",
        )
        self.assertLess(body["manual_5m"]["recommended"]["sl"], body["manual_5m"]["recommended"]["entry"])
        self.assertLess(body["manual_5m"]["recommended"]["entry"], body["manual_5m"]["recommended"]["tp1"])
        self.assertLess(body["manual_5m"]["recommended"]["tp1"], body["manual_5m"]["recommended"]["tp2"])

        radar = body["radar_5m"]
        self.assertTrue(radar["available"])
        self.assertEqual(radar["tf"], "5m")
        self.assertEqual(radar["level"], body["manual_5m"]["radar"]["level"])
        self.assertEqual([f["key"] for f in radar["factors"]],
                         ["distribution", "failed_push", "supply", "momentum", "squeeze", "structure"])
        self.assertEqual([t["key"] for t in radar["triggers"]],
                         ["break_below", "measured_target", "invalidation"])
        self.assertLess(radar["levels"]["target"], radar["levels"]["break_of"])
        self.assertLess(radar["levels"]["break_of"], radar["levels"]["invalidation"])
        self.assertIn("not a completed trade signal", radar["note"])

        self.assertEqual(legacy_followed.status_code, 200)
        self.assertIn("Bitcoin Price Movements", legacy_followed.text)

        self.assertEqual(btc_resp.status_code, 200)
        self.assertIn("Bitcoin Scalper Dashboard — Bitcoin Price Movements", btc_resp.text)

    def test_btc_renders_cleanly_with_minimal_two_bar_history(self):
        min_bars = _bars(2, start=95000.0, step=150.0)
        cache = btc_view.BarCache()

        def fake_fetch(tf):
            if tf == "4h":
                raise RuntimeError("no native 4h")
            return {
                "symbol": "BTC-USD",
                "bars": min_bars,
                "source": "mock",
                "meta": {"name": "Bitcoin USD", "currency": "USD"},
            }

        real_build = btc_view.build

        def patched_build(**kw):
            kw["fetcher"] = fake_fetch
            kw["cache"] = cache
            kw["data_dir"] = self.root / "missing"
            return real_build(**kw)

        with patch.object(btc_view, "build", side_effect=patched_build):
            with TestClient(dashboard.app) as client:
                resp = client.get("/btc?tf=5m")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Limited history (2 bars)", resp.text)
        self.assertIn("Need at least 20", resp.text)
        self.assertIn("Early Downside Radar", resp.text)
        self.assertIn("Need at least 60", resp.text)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_btc_renders_bearish_short_reference_when_downtrending(self):
        cache = btc_view.BarCache()

        def fake_bear_fetch(tf):
            if tf == "4h":
                raise RuntimeError("resample from 1h")
            step_map = {"5m": -20.0, "15m": -40.0, "1h": -90.0, "1d": -220.0}
            delta_map = {
                "5m": timedelta(minutes=5),
                "15m": timedelta(minutes=15),
                "1h": timedelta(hours=1),
                "1d": timedelta(days=1),
            }
            return {
                "symbol": "BTC-USD",
                "bars": _bars(80, start=98000.0, step=step_map[tf], delta=delta_map[tf]),
                "source": "mock",
                "meta": {"name": "Bitcoin USD", "currency": "USD"},
            }

        real_build = btc_view.build

        def patched_build(**kw):
            kw["fetcher"] = fake_bear_fetch
            kw["cache"] = cache
            kw["data_dir"] = self.root / "missing"
            return real_build(**kw)

        with patch.object(btc_view, "build", side_effect=patched_build):
            with TestClient(dashboard.app) as client:
                resp = client.get("/btc?tf=5m")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("STAND ASIDE — BEARISH", resp.text)
        self.assertIn("Bearish Regime — 5m SELL (Short) Reference", resp.text)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
