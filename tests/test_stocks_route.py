"""Route tests for the read-only /stocks tab and /api/stocks endpoint.

Pins:
  * `/stocks` and `/api/stocks` work for both Gold and BTC dashboard instances;
  * navigation bar links to `/stocks` across routes;
  * mocked/local bars render the market breadth, focused MTF panel, and table;
  * when market feeds are unreachable, `/stocks` fails closed (200 OK, honest
    unavailable notice, zero invented prices) and writes nothing to LOG_DIR.
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard  # noqa: E402
import stocks_view  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def _bars(n=80, start=100.0, step=0.35):
    t0 = datetime(2026, 9, 1, tzinfo=timezone.utc)
    out = []
    for i in range(n):
        c = start + i * step
        out.append({
            "time": (t0 + timedelta(days=i)).strftime("%Y-%m-%d %H:%M"),
            "open": round(c - 0.2, 2),
            "high": round(c + 0.5, 2),
            "low": round(c - 0.4, 2),
            "close": round(c, 2),
            "volume": 500_000.0,
        })
    return out


class StocksRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patcher = patch.object(dashboard, "LOG_DIR", self.root)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_nav_includes_stocks_tab_and_renders_offline_safely(self):
        offline_payload = stocks_view.build(
            symbols="SPY,QQQ",
            tf="1d",
            live_fetch=False,
            data_dir=self.root / "missing",
            cache=stocks_view.BarCache(),
        )
        with patch.object(stocks_view, "build", return_value=offline_payload):
            with TestClient(dashboard.app) as client:
                r = client.get("/stocks?symbols=SPY,QQQ")
                api = client.get("/api/stocks?symbols=SPY,QQQ")
                rd = client.get("/readiness")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Stocks Direction", r.text)
        self.assertIn("Live stock quotes unavailable", r.text)
        self.assertIn('href="/stocks"', r.text)
        self.assertIn('href="/stocks"', rd.text)
        self.assertEqual(api.status_code, 200)
        self.assertFalse(api.json()["available"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_stocks_renders_analysis_for_gold_and_btc_instances(self):
        cache = stocks_view.BarCache()

        def fake_fetch(sym, tf):
            step = -0.35 if sym == "TSLA" else 0.4
            start = 220.0 if sym == "TSLA" else 100.0
            return {
                "symbol": sym,
                "bars": _bars(80, start=start, step=step),
                "source": "mock",
                "meta": {"name": f"{sym} Test", "currency": "USD", "exchange": "NMS"},
            }

        real_build = stocks_view.build

        def patched_build(**kw):
            kw["fetcher"] = fake_fetch
            kw["cache"] = cache
            kw["data_dir"] = self.root / "missing"
            return real_build(**kw)

        with patch.object(stocks_view, "build", side_effect=patched_build):
            with TestClient(dashboard.app) as client:
                resp = client.get("/stocks?symbols=NVDA,TSLA&tf=1d&focus=TSLA")
                api = client.get("/api/stocks?symbols=NVDA,TSLA&tf=1d&focus=TSLA")
            with patch.object(dashboard.config, "SYMBOL", "BTCUSD"), \
                 patch.object(dashboard, "DASHBOARD_TITLE", "Bitcoin Scalper Dashboard"):
                with TestClient(dashboard.app) as client:
                    btc_resp = client.get("/stocks?symbols=COIN,MSTR&tf=1h")

        self.assertEqual(resp.status_code, 200)
        self.assertIn("Focused Stock Breakdown — TSLA", resp.text)
        self.assertIn("NVDA", resp.text)
        self.assertIn("Multi-Timeframe Alignment (TSLA)", resp.text)
        self.assertIn("Read-Only Analytics", resp.text)
        self.assertEqual(api.status_code, 200)
        body = api.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["focus"]["symbol"], "TSLA")
        self.assertEqual(body["breadth"]["loaded"], 2)

        self.assertEqual(btc_resp.status_code, 200)
        self.assertIn("Bitcoin Scalper Dashboard — Stocks Direction", btc_resp.text)
        self.assertIn("COIN", btc_resp.text)
        self.assertIn("MSTR", btc_resp.text)


if __name__ == "__main__":
    unittest.main()
