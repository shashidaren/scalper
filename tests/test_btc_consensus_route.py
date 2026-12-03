"""Route tests for the Bitcoin Consensus tab — /btc/consensus and /api/btc/consensus.

This mirrors tests/test_gold_consensus_route.py: the FastAPI routes are exercised
through a TestClient with the public BTC-USD fetcher mocked at the btc_view.build
boundary, proving the tab renders the full descriptive report, fails closed when
the feeds die, writes nothing to LOG_DIR, touches no trading state, and the JSON
payload stays vote-only (no raw candle series). The page is a decision helper,
not a trade signal.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import btc_view  # noqa: E402
import dashboard  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


class _FeedFailure(Exception):
    """A dead public feed — exactly what btc_view surfaces as a failed source."""


def _fake_fetch(tf, *, fail=False):
    """Deterministic public BTC-USD candle tape keyed to the timeframe."""
    if fail:
        raise _FeedFailure(f"mock public feed down for {tf}")
    secs = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}.get(tf, 300)
    now = datetime.now(tz=timezone.utc)
    last_close = int(now.timestamp() // secs * secs)
    bars = []
    for i in range(260):
        stamp = last_close - (260 - i) * secs
        base = 90000.0 + i * 12.0
        bars.append({
            "time": datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "open": round(base, 2), "high": round(base + 40.0, 2),
            "low": round(base - 40.0, 2), "close": round(base + 8.0, 2),
            "tick_volume": 100.0 + (i % 7) * 5.0,
        })
    return {"symbol": "BTC-USD", "bars": bars, "source": "mock multi-feed aggregator",
            "meta": {"name": "Bitcoin USD", "currency": "USD", "exchange": "Mock"}}


def _build_with(fake, **extra):
    """A btc_view.build call with the public fetcher and a non-existent data dir."""
    def build(**kw):
        kw["fetcher"] = fake
        kw["data_dir"] = "/nonexistent-btc-consensus-route-test"
        kw["cache"] = btc_view.BarCache()   # isolate each test from the shared cache
        kw.update(extra)
        return _real_build(**kw)
    return build


_real_build = btc_view.build


class BitcoinConsensusRouteTests(unittest.TestCase):
    maxDiff = None

    FORBIDDEN_CALLS = {"order_send", "positions_get", "account_info",
                       "symbol_select", "copy_ticks_from", "trade_buy", "trade_sell"}
    # For Bitcoin the public feeds ARE the source — naming them is honest.
    # What must never appear is a Gold/MT5 substitution or a library fallback.
    PUBLIC_FEED_TOKENS = {"yfinance", "alphavantage", "XAUUSD", "GC=F", "GOLD"}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.patcher = patch.object(dashboard, "LOG_DIR", self.root)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_page_and_json_render_from_mocked_public_feeds(self):
        with patch.object(btc_view, "build", side_effect=_build_with(_fake_fetch)):
            with TestClient(dashboard.app) as client:
                page = client.get("/btc/consensus")
                api = client.get("/api/btc/consensus")
                readiness = client.get("/readiness")
                home = client.get("/")

        self.assertEqual(page.status_code, 200)
        self.assertIn("— Bitcoin Consensus", page.text)
        self.assertIn("Bitcoin Consensus", page.text)
        self.assertIn('href="/btc/consensus"', page.text)
        self.assertIn('href="/btc/consensus"', readiness.text)
        self.assertIn('href="/btc/consensus"', home.text)
        self.assertIn("public BTC-USD exchange candles", page.text)
        self.assertIn("BTC-USD candles (mock multi-feed aggregator)", page.text)
        self.assertIn("Bitcoin trades 24/7", page.text)
        self.assertIn("not a trade signal, not a probability, not evidence of edge", page.text)
        self.assertIn("A+ Bitcoin Consensus Trade Setup", page.text)
        self.assertIn('id="consensus-volume-context"', page.text)
        self.assertIn("Volume &amp; Stop-Run Context", page.text)
        self.assertIn('id="consensus-trade-setup"', page.text)
        self.assertIn('id="consensus-alerts"', page.text)
        self.assertIn('id="consensus-alert-toggle"', page.text)
        self.assertIn('id="consensus-alert-test"', page.text)
        self.assertIn("Test 3 Beeps", page.text)
        self.assertIn("playThreeBeeps", page.text)
        self.assertIn("3 beeps on A+ SETUP READY", page.text)
        self.assertIn("How Long Is This Setup Valid?", page.text)
        self.assertIn("6-Gate A+ Condition Checklist", page.text)
        self.assertIn("Cross-Timeframe Picture", page.text)
        self.assertIn("Per-Timeframe Outcomes", page.text)
        self.assertIn("Family Detail — Individual Votes and Reasons", page.text)
        self.assertIn("Caution Labels — Volatility", page.text)
        self.assertIn("How the Consensus Is Formed", page.text)
        self.assertIn("A 5m result never overrides 15m/1h/4h", page.text)
        self.assertIn("Fast timing", page.text)
        self.assertIn("Main context", page.text)
        self.assertIn("Higher-timeframe context", page.text)
        for tf in ("5m", "15m", "1h", "4h"):
            self.assertIn(f"consensus-tf-{tf}", page.text)
        self.assertIn("/api/btc/consensus", page.text)

        self.assertEqual(api.status_code, 200)
        body = api.json()
        self.assertEqual(body["module"], "btc_consensus")
        self.assertEqual(body["symbol"], "BTC-USD")
        self.assertEqual([r["tf"] for r in body["results"]],
                         ["5m", "15m", "1h", "4h"])
        tf_roles = {row["key"]: row["role"] for row in body["timeframes"]}
        self.assertEqual(tf_roles,
                         {"5m": "Fast timing", "15m": "Main context",
                          "1h": "Higher-timeframe context",
                          "4h": "Higher-timeframe context"})
        self.assertTrue(all(r["status"] in ("ok", "insufficient") for r in body["results"]))
        self.assertTrue(all(r["outcome_code"] in ("bullish", "bearish", "mixed",
                                                  "neutral", "insufficient")
                            for r in body["results"]))
        self.assertIn(body["cross"]["picture"],
                      ("ALIGNED", "MIXED", "SINGLE", "NO DIRECTION", "CONFLICT",
                       "INSUFFICIENT", "UNAVAILABLE"))
        self.assertIn("trade_setup", body)
        self.assertIn("status", body["trade_setup"])
        self.assertIn("volume_timing", body["trade_setup"])
        self.assertEqual(body["trade_setup"]["validity"]["window_minutes"], 90)
        self.assertEqual(body["trade_setup"]["validity"]["valid_bars"], 6)
        self.assertIn("invalidation_rules", body["trade_setup"]["validity"])
        self.assertIn("volume_context", body)
        self.assertIn("fast_check", body)
        market = body["trade_setup"]["market"]
        self.assertIn("weekend_thin", market)
        self.assertIn("no session gate", market["window"])
        self.assertIn("no weekend close", " ".join(body["rules"]))
        self.assertIn("never summed into a majority", " ".join(body["rules"]))
        self.assertIn("24/7", " ".join(body["rules"]))
        # Vote-only payload — no raw candle series is shipped to the browser.
        serialized = json.dumps(body)
        self.assertNotIn("bars_by_tf", body)
        self.assertTrue(all("_closed_bars" not in r["candles"] for r in body["results"]))
        self.assertFalse(any(token in serialized for token in self.FORBIDDEN_CALLS))
        self.assertEqual(list(self.root.iterdir()), [], "read-only: nothing under LOG_DIR")

    def test_fast_check_surfaces_reason_and_withholds_the_5m_vote_only(self):
        # 5m feed with every other bar missing — the fast check must fail closed
        # on the 5m grid/spacing and the 15m/1h/4h votes must be untouched.
        def holed(tf, **kw):
            feed = _fake_fetch(tf, **kw)
            if tf == "5m":
                feed = dict(feed, bars=feed["bars"][::2])
            return feed

        with patch.object(btc_view, "build", side_effect=_build_with(holed)):
            with TestClient(dashboard.app) as client:
                api = client.get("/api/btc/consensus")
                page = client.get("/btc/consensus")

        self.assertEqual(api.status_code, 200)
        body = api.json()
        self.assertFalse(body["fast_check"]["ok"])
        self.assertIn("five minutes apart", body["fast_check"]["reason"])
        results = {r["tf"]: r for r in body["results"]}
        self.assertEqual(results["5m"]["status"], "insufficient")
        self.assertIn("feed", results["5m"]["reason"])
        for tf in ("15m", "1h", "4h"):
            self.assertEqual(results[tf]["status"], "ok")
        self.assertIn("fast-feed check", page.text)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_offline_fails_closed_writes_nothing_and_invents_no_votes(self):
        def dead_fetch(tf, **kw):
            raise _FeedFailure(f"every public feed is down for {tf}")

        with patch.object(btc_view, "build", side_effect=_build_with(dead_fetch)):
            with TestClient(dashboard.app) as client:
                page = client.get("/btc/consensus")
                api = client.get("/api/btc/consensus")

        self.assertEqual(page.status_code, 200)
        self.assertIn("No vote taken — fail closed", page.text)
        self.assertIn("Stand aside — waiting for verified closed 15m BTC-USD candles", page.text)
        self.assertNotIn("A+ BUY Setup Aligned", page.text)
        self.assertNotIn("Direction Bias", page.text)
        self.assertEqual(api.status_code, 200)
        body = api.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["symbol"], "BTC-USD")
        self.assertTrue(all(r["status"] == "unavailable" for r in body["results"]))
        self.assertTrue(all(r["outcome_code"] == "insufficient"
                            for r in body["results"]))
        self.assertFalse(body["trade_setup"]["available"])
        self.assertEqual(body["trade_setup"]["status"], "UNAVAILABLE")
        self.assertEqual(body["trade_setup"]["status_code"], "unavailable")
        self.assertFalse(body["volume_context"]["available"])
        self.assertFalse(body["fast_check"]["ok"])
        self.assertFalse(any(token in json.dumps(body) for token in self.PUBLIC_FEED_TOKENS))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_consensus_never_returns_candle_series_or_trading_calls(self):
        with patch.object(btc_view, "build", side_effect=_build_with(_fake_fetch)):
            with TestClient(dashboard.app) as client:
                body = client.get("/api/btc/consensus").json()

        serialized = json.dumps(body)
        self.assertNotIn("bars_by_tf", body)
        self.assertNotIn("candle_history", serialized)
        self.assertTrue(all({"total", "closed", "forming", "stale",
                             "last_closed_close"} <= set(r["candles"])
                            for r in body["results"]))
        self.assertFalse(any(token in serialized for token in self.FORBIDDEN_CALLS))
        # The mock fetcher was used read-only: no order or account path is named.
        self.assertNotIn("order_send", serialized)
        self.assertNotIn("positions_get", serialized)

    def test_nav_offers_bitcoin_consensus_on_both_instances(self):
        with patch.object(btc_view, "build", side_effect=_build_with(_fake_fetch)):
            for symbol in ("GOLD", "BTCUSD"):
                with patch.object(dashboard.config, "SYMBOL", symbol):
                    with TestClient(dashboard.app) as client:
                        pages = {path: client.get(path).text
                                 for path in ("/", "/gold", "/scalp", "/btc",
                                              "/btc/consensus", "/readiness")}
                for path, text in pages.items():
                    self.assertIn('href="/btc/consensus"', text,
                                  f"{path} must link the Bitcoin Consensus tab ({symbol})")

    def test_page_route_changes_no_trading_state(self):
        before_mode = dashboard.config.TRADING_MODE
        before_spread = dashboard.config.MAX_SPREAD_POINTS
        with patch.object(btc_view, "build", side_effect=_build_with(_fake_fetch)):
            with TestClient(dashboard.app) as client:
                client.get("/btc/consensus")
                client.get("/api/btc/consensus")
        self.assertEqual(dashboard.config.TRADING_MODE, before_mode)
        self.assertEqual(dashboard.config.MAX_SPREAD_POINTS, before_spread)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
