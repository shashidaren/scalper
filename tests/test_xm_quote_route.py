#!/usr/bin/env python3
"""XM quote page and API never reach Yahoo or the trading bridge."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from fastapi.testclient import TestClient


class XMRouteTests(unittest.TestCase):
    def test_api_and_page_render_read_only_snapshot(self):
        snapshot = {"source": "XM MT5", "connected": True, "error": None,
                    "quotes": {"GOLD": {"bid": 2500.0, "ask": 2501.0,
                                        "status": "stale", "seconds_since_change": 60},
                               "BTCUSD": {"bid": 60000.0, "ask": 60040.0,
                                          "status": "recently changed", "seconds_since_change": 3}}}
        with patch.object(dashboard.xm_quotes, "read_snapshot", return_value=snapshot), \
             patch.object(dashboard.btc_view, "build", side_effect=AssertionError("public feed used")), \
             patch.object(dashboard, "_ReadOnlyMT5GoldFeed", side_effect=AssertionError("bridge used")):
            with TestClient(dashboard.app) as client:
                api = client.get("/api/xm/quotes")
                page = client.get("/xm")
        self.assertEqual(api.json(), snapshot)
        self.assertEqual(page.status_code, 200)
        for text in ("XM broker quotes", "BTCUSD", "60000.00", "GOLD", "stale", "public-market feeds"):
            self.assertIn(text, page.text)

    def test_unavailable_page_does_not_use_fallback(self):
        snapshot = {"source": "XM MT5", "connected": False, "error": "XM quote feed unavailable", "quotes": {}}
        with patch.object(dashboard.xm_quotes, "read_snapshot", return_value=snapshot), \
             patch.object(dashboard.btc_view, "build", side_effect=AssertionError("public feed used")):
            with TestClient(dashboard.app) as client:
                page = client.get("/xm")
        self.assertEqual(page.status_code, 200)
        self.assertIn("XM quote feed unavailable", page.text)
        self.assertIn("No public-price fallback", page.text)


if __name__ == "__main__":
    unittest.main()
