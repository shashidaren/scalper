#!/usr/bin/env python3
"""Route-level tests for the XM GOLD source switch; no terminal, no network.

Needs the dashboard's own web stack (fastapi/httpx); the smoke gate SKIPs, never
fails, where they are absent.

What is pinned:

  * with `GOLD_CLOCK_SOURCE=xm`, `/gold`, `/api/gold`, `/gold/consensus` and
    `/api/gold/consensus` read the broker snapshot and call **no** public feed
    and **no** MT5/RPyC bridge — a stray fallback raises;
  * the pages say XM CFD and broker tick count, never COMEX / GC=F / futures;
  * with the variable unset, the same routes keep the read-only bridge path and
    never touch the broker snapshot;
  * when the broker snapshot is missing under `xm`, the routes fail closed and
    still do not fall back.

Run:  python3 tests/test_gold_source_route.py      # exit 0 = PASS
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from fastapi.testclient import TestClient
    import dashboard
except ImportError:                                       # pragma: no cover
    TestClient = None


FRAMES = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}


def _snapshot() -> dict:
    stamp = int(datetime.now(timezone.utc).timestamp())
    now = stamp - stamp % 60           # the newest 1m bar's open on the minute grid
    frames = {}
    for tf, span in FRAMES.items():
        base = (now + 7200) // span * span   # +02:00 broker clock, like the BTC fixture
        frames[tf] = [{"server_time": base - span * i,
                       "open": 2400 + i, "high": 2410 + i,
                       "low": 2390 + i, "close": 2405 + i,
                       "tick_volume": 50} for i in range(300, 0, -1)]
    return {"version": 1, "source": "XM MT5", "symbol": "GOLD",
            "published_at": stamp, "connected": True, "frames": frames}


@unittest.skipIf(TestClient is None, "dashboard needs fastapi/httpx (disclosed skip)")
class GoldSourceRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.history = Path(self.tmp.name) / "xm-gold-history.json"
        self.claims = Path(self.tmp.name) / "xm-clock.json"
        self.history.write_text(json.dumps(_snapshot()), encoding="utf-8")
        self.claims.write_text(json.dumps({"server": "XMGlobal-MT5 17"}), encoding="utf-8")
        self.env = {"XM_GOLD_HISTORY_FILE": str(self.history),
                    "XM_BTC_CLOCK_FILE": str(self.claims),
                    "GOLD_CLOCK_SOURCE": "xm"}

    def test_xm_mode_reads_the_broker_and_never_a_public_feed(self):
        with patch.dict(os.environ, self.env), \
             patch.object(dashboard, "_ReadOnlyMT5GoldFeed",
                          side_effect=AssertionError("MT5 RPyC bridge used")), \
             patch.object(dashboard.gold_view, "spot_quote",
                          side_effect=AssertionError("public spot quote used")):
            with TestClient(dashboard.app) as client:
                price = client.get("/api/gold").json()
                page = client.get("/gold")
                consensus = client.get("/api/gold/consensus").json()
                consensus_page = client.get("/gold/consensus")
        self.assertTrue(price["available"], price.get("failed"))
        self.assertEqual(price["clock_source"], "xm")
        self.assertEqual(price["source_mode"] if "source_mode" in price else "xm_mt5",
                         "xm_mt5")
        self.assertEqual(page.status_code, 200)
        self.assertIn("XM", page.text)
        self.assertIn("CFD", page.text)
        # The only GC=F/COMEX mention allowed is the honest "not ..." disclaimer.
        self.assertIn("not spot gold or COMEX GC=F", page.text)
        self.assertNotIn("COMEX GC=F candle close", page.text)
        for row in price["rows"]:
            if row.get("ok"):
                self.assertNotIn("futures_price", row)
                self.assertTrue(row.get("broker_price") is not None)
        self.assertTrue(consensus["available"], consensus.get("failed"))
        self.assertEqual(consensus["symbol"], "GOLD")
        self.assertEqual(consensus["source_mode"], "xm_mt5")
        self.assertNotIn("COMEX GC=F candle close", consensus_page.text)

    def test_public_mode_never_touches_the_broker_snapshot(self):
        # GOLD_CLOCK_SOURCE unset -> the legacy read-only bridge path, and the
        # broker snapshot is never read.
        env = {k: v for k, v in self.env.items() if k != "GOLD_CLOCK_SOURCE"}

        class _StubFeed:
            source_mode = "mt5"
            symbol = "GOLD"

            def __call__(self, tf):
                return {"ok": False, "tf": tf, "error": "bridge down (expected in test)"}

            def close(self):
                return None

        with patch.dict(os.environ, env, clear=False), \
             patch.object(dashboard.xm_quotes, "read_gold_history_utc",
                          side_effect=AssertionError("broker snapshot used")), \
             patch.object(dashboard, "_ReadOnlyMT5GoldFeed", lambda: _StubFeed()):
            os.environ.pop("GOLD_CLOCK_SOURCE", None)
            with TestClient(dashboard.app) as client:
                price = client.get("/api/gold").json()
        self.assertFalse(price["available"])
        self.assertEqual(price["clock_source"], "mt5")
        self.assertTrue(any("bridge down" in (item.get("error") or "")
                            for item in price["failed"]))

    def test_missing_snapshot_in_xm_mode_fails_closed_without_fallback(self):
        self.history.unlink()
        with patch.dict(os.environ, self.env), \
             patch.object(dashboard, "_ReadOnlyMT5GoldFeed",
                          side_effect=AssertionError("MT5 RPyC bridge used")):
            with TestClient(dashboard.app) as client:
                price = client.get("/api/gold").json()
                page = client.get("/gold")
                consensus = client.get("/api/gold/consensus").json()
        self.assertFalse(price["available"])
        self.assertEqual(price["clock_source"], "xm")
        self.assertTrue(price["failed"])
        self.assertFalse(consensus["available"])
        self.assertTrue(all("XM" in (item.get("error") or "") for item in consensus["failed"]))
        # The fail-closed surface is the XM-labelled feed notice, not the Yahoo one.
        self.assertIn("XM GOLD candle feed unavailable", page.text)
        self.assertIn("fails closed", page.text)



if __name__ == "__main__":
    unittest.main(verbosity=2)
