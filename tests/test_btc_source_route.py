#!/usr/bin/env python3
"""Route-level tests for the XM BTCUSD source switch; no terminal, no network.

Needs the dashboard's own web stack (fastapi/httpx); the smoke gate SKIPs, never
fails, where they are absent.

What is pinned:

  * with `BTC_CLOCK_SOURCE=xm`, `/btc`, `/api/btc`, `/btc/consensus` and
    `/api/btc/consensus` read the broker snapshot and call **no** public feed
    and **no** MT5/RPyC bridge — a stray fallback raises;
  * the pages say BTCUSD / XM CFD, never spot BTC-USD, and the CFD's volume is
    named as tick count;
  * with the variable unset, the same routes keep the public path and never
    touch the broker snapshot;
  * when the broker snapshot is missing under `xm`, the routes fail closed and
    still do not fall back;
  * `/api/xm/btc/candles?utc=1` returns the converted, freshness-judged bars,
    while the default stays a labelled broker-clock preview.

Run:  python3 tests/test_btc_source_route.py      # exit 0 = PASS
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


FRAMES = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


def _snapshot() -> dict:
    stamp = int(datetime.now(timezone.utc).timestamp())
    now = stamp - stamp % 300          # the newest bar's open, on the 5m grid
    frames = {}
    for tf, span in FRAMES.items():
        base = (now + 7200) // span * span
        frames[tf] = [{"server_time": base - span * i,
                       "open": 90000 + i * 4, "high": 90500 + i * 4,
                       "low": 89800 + i * 4, "close": 90200 + i * 4,
                       "tick_volume": 9} for i in range(300, 0, -1)]
    return {"version": 1, "source": "XM MT5", "symbol": "BTCUSD",
            "published_at": stamp, "connected": True, "frames": frames}


@unittest.skipIf(TestClient is None, "dashboard needs fastapi/httpx (disclosed skip)")
class SourceRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.history = Path(self.tmp.name) / "xm-btc-history.json"
        self.claims = Path(self.tmp.name) / "xm-btc-clock.json"
        self.history.write_text(json.dumps(_snapshot()), encoding="utf-8")
        self.claims.write_text(json.dumps({"server": "XMGlobal-MT5 17"}), encoding="utf-8")
        self.env = {"XM_BTC_HISTORY_FILE": str(self.history),
                    "XM_BTC_CLOCK_FILE": str(self.claims),
                    "BTC_CLOCK_SOURCE": "xm"}

    def test_xm_mode_reads_the_broker_and_never_a_public_feed(self):
        with patch.dict(os.environ, self.env), \
             patch.object(dashboard.btc_view, "build",
                          side_effect=AssertionError("public BTC-USD feed used")), \
             patch.object(dashboard, "_ReadOnlyMT5GoldFeed",
                          side_effect=AssertionError("MT5 bridge used")):
            with TestClient(dashboard.app) as client:
                price = client.get("/api/btc").json()
                page = client.get("/btc")
                consensus = client.get("/api/btc/consensus").json()
                consensus_page = client.get("/btc/consensus")
        self.assertTrue(price["available"])
        self.assertEqual(price["symbol"], "BTCUSD")
        self.assertEqual(price["clock_source"], "xm")
        self.assertIn("CFD", price["price_basis"])
        self.assertEqual(page.status_code, 200)
        self.assertIn("BTCUSD", page.text)
        self.assertIn("broker tick count", page.text)
        self.assertTrue(consensus["available"])
        self.assertEqual(consensus["symbol"], "BTCUSD")
        self.assertEqual(consensus["source_mode"], "xm_mt5")
        self.assertIn("XM CFD, not spot", consensus_page.text)
        self.assertIn("NO public", consensus["no_fallback_note"])

    def test_a_window_that_does_not_span_the_hole_carries_no_warning(self):
        # The XM daily series loses 4 bars where the broker clock changed, which
        # makes the SERIES discontinuous — but the hole sits on 22-25 Oct while
        # the 7D/30D windows start in November. A "hole in the series" warning on
        # a window that never reaches the hole would be noise, and the earlier
        # claim that 30D spans 34 days was wrong for exactly that reason.
        with patch.dict(os.environ, self.env):
            with TestClient(dashboard.app) as client:
                body = client.get("/api/btc").json()
                page = client.get("/btc")
        self.assertTrue(body["available"])
        daily = [w for w in body["windows"] if w["label"] in ("7D", "30D")]
        self.assertTrue(daily, "expected the daily windows")
        for window in daily:
            self.assertNotIn("hole in the series", window["span_note"], window["label"])
        self.assertNotIn("hole in the series", page.text)

    def test_a_window_that_does_span_the_hole_says_so_on_the_page(self):
        # Same shape as the real series, but long enough that the 30D window
        # reaches back past the hole: now the label must be disclosed in the
        # rendered page, not only in the payload.
        with patch.dict(os.environ, self.env):
            view = dashboard.btc_view.build_xm(tf="1h", include_bars=True)
        daily = list((view.get("bars_by_tf") or {}).get("1d") or [])
        self.assertGreater(len(daily), 31)
        from datetime import timedelta
        first = datetime.strptime(daily[0]["time"], "%Y-%m-%d %H:%M")
        rebuilt, cursor = [], first
        for i in range(70):
            rebuilt.append({"time": cursor.strftime("%Y-%m-%d %H:%M"), "open": 100.0,
                            "high": 105.0, "low": 95.0, "close": 101.0, "volume": 1})
            cursor += timedelta(days=1)
            if i == 55:                     # one contiguous 4-day hole, inside
                cursor += timedelta(days=4)  # the last 30 bars
        note = dashboard.btc_view._window_span_note("Last 30 × 1D bars", rebuilt[-31:])
        self.assertIn("hole in the series", note)
        template = (ROOT / "templates" / "btc_price.html").read_text()
        self.assertIn("{{ w.span_note }}", template)
        self.assertIn("hole in the series", template)

    def test_public_mode_never_touches_the_broker_snapshot(self):
        env = {k: v for k, v in self.env.items() if k != "BTC_CLOCK_SOURCE"}
        with patch.dict(os.environ, env, clear=False), \
             patch.object(dashboard.xm_quotes, "read_btc_history_utc",
                          side_effect=AssertionError("broker snapshot used")), \
             patch.object(dashboard.btc_view, "build_xm",
                          side_effect=AssertionError("broker view used")), \
             patch.object(dashboard.btc_view, "build",
                          return_value={"available": False, "symbol": "BTC-USD",
                                        "rows": [], "failed": []}):
            os.environ.pop("BTC_CLOCK_SOURCE", None)
            with TestClient(dashboard.app) as client:
                price = client.get("/api/btc").json()
                consensus = client.get("/api/btc/consensus").json()
        self.assertEqual(price["clock_source"], "public")
        self.assertEqual(price["symbol"], "BTC-USD")
        self.assertEqual(consensus["symbol"], "BTC-USD")

    def test_missing_snapshot_in_xm_mode_fails_closed_without_fallback(self):
        self.history.unlink()
        with patch.dict(os.environ, self.env), \
             patch.object(dashboard.btc_view, "build",
                          side_effect=AssertionError("public feed used")):
            with TestClient(dashboard.app) as client:
                price = client.get("/api/btc").json()
                consensus = client.get("/api/btc/consensus").json()
        self.assertFalse(price["available"])
        self.assertEqual(price["clock_source"], "xm")
        self.assertTrue(price["failed"])
        self.assertFalse(consensus["available"])
        self.assertEqual(consensus["symbol"], "BTCUSD")
        # The honest surface is the per-timeframe failure list, not a made-up vote.
        self.assertTrue(consensus["failed"])
        self.assertTrue(all("XM" in (item["error"] or "") for item in consensus["failed"]))

    def test_staged_preview_offers_utc_on_request_only(self):
        with patch.dict(os.environ, self.env):
            with TestClient(dashboard.app) as client:
                labelled = client.get("/api/xm/btc/candles?tf=5m").json()
                converted = client.get("/api/xm/btc/candles?tf=5m&utc=1").json()
        self.assertTrue(labelled["available"])
        self.assertNotIn("utc_time", labelled["bars"][-1])
        self.assertTrue(converted["available"])
        self.assertTrue(converted["utc_ready"])
        self.assertIn("utc_time", converted["bars"][-1])
        self.assertIn("broker clock +02:00 removed", converted["utc_time_basis"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
