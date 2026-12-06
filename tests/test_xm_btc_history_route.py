#!/usr/bin/env python3
"""Staged BTCUSD history routes use only the local XM snapshot."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from fastapi.testclient import TestClient


class HistoryRouteTests(unittest.TestCase):
    def test_api_and_page_do_not_call_public_feed_or_bridge(self):
        fake = {"source": "XM MT5", "symbol": "BTCUSD", "tf": "5m", "available": True,
                "error": None, "bars": [{"broker_time": "2026-12-06 23:00", "open": 10,
                                           "high": 11, "low": 9, "close": 10, "tick_volume": 2}],
                "publisher_age_seconds": 2}
        with patch.object(dashboard.xm_quotes, "read_btc_history", return_value=fake) as reader, \
             patch.object(dashboard.btc_view, "build", side_effect=AssertionError("public feed used")), \
             patch.object(dashboard, "_ReadOnlyMT5GoldFeed", side_effect=AssertionError("bridge used")):
            with TestClient(dashboard.app) as client:
                response = client.get("/api/xm/btc/candles?tf=5m")
                page = client.get("/xm/btc")
        self.assertEqual(response.json(), fake)
        reader.assert_called_once_with("5m")
        self.assertEqual(page.status_code, 200)
        for text in ("XM BTCUSD candles", "not verified UTC", "may still be forming",
                     "no Yahoo", "freshness unverified", "public-market data path"):
            self.assertIn(text, page.text)

    def test_unavailable_api_has_no_public_fallback(self):
        with patch.dict("os.environ", {"XM_BTC_HISTORY_FILE": "/nonexistent-xm-btc-snapshot"}), \
             patch.object(dashboard.btc_view, "build", side_effect=AssertionError("public feed used")):
            with TestClient(dashboard.app) as client:
                result = client.get("/api/xm/btc/candles?tf=5m").json()
        self.assertFalse(result["available"])
        self.assertEqual(result["bars"], [])


if __name__ == "__main__":
    unittest.main()
