"""Route tests for the read-only `/gold` tab and `/api/gold` endpoint.

Pins (the 2026-11-30 Gold feed 404 fix):
  * `/gold` and `/api/gold` render on both dashboard instances (Gold `:8088`,
    BTC `:8089`) and report the live symbol `GC=F` — never `XAUUSD=X`, which
    Yahoo answers with HTTP 404;
  * the page states the instrument honestly: a COMEX futures proxy plus a
    clearly labelled public spot proxy, never XM's executable bid/ask, never a
    trade signal;
  * mocked public bars render rolling moves, UTC sessions, the MTF matrix and
    recent candles, and the gold analytics never say "Bitcoin";
  * when the feed is unreachable `/gold` fails closed: 200 OK, an honest
    notice naming `GC=F` and both Yahoo hosts, zero invented prices;
  * both routes are read-only — nothing is written under `LOG_DIR`.
"""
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


def _fake_fetch(tf):
    if tf == "4h":
        raise RuntimeError("4h is resampled from 1h")
    return {
        "symbol": gold_view.SYMBOL,
        "bars": _bars(90, delta=DELTAS[tf]),
        "source": "Yahoo Finance GC=F futures proxy",
        "market": "COMEX futures (exchange hours)",
        "meta": {"name": "Gold futures (GC=F)", "currency": "USD", "exchange": "CMX"},
    }


def _quote(timeout=None):
    return {"price": 3697.4, "provider": "api.gold-api.com",
            "updated_at": "2026-11-30T03:14:29Z",
            "label": gold_view.SPOT_PROXY_LABEL}


def _patched_gold_build(data_dir, *, quote=None):
    """A hermetic builder: mocked public bars plus an optional mocked quote."""
    real = gold_view.build

    def builder(**kwargs):
        kwargs.update({"data_dir": data_dir,
                       "cache": gold_view.BarCache(),
                       "spot_cache": gold_view.BarCache(),
                       "fetcher": _fake_fetch})
        if quote is not None:
            kwargs["spot_fetcher"] = quote
        return real(**kwargs)

    return builder


class GoldRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patcher = patch.object(dashboard, "LOG_DIR", self.root)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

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
        self.assertEqual(api.status_code, 200)
        body = api.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["symbol"], "GC=F")
        self.assertEqual(body["retired_symbols"], ["XAUUSD=X"])
        self.assertEqual(body["rows"], [])
        self.assertEqual(len(body["failed"]), 5)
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
        # A Gold tab must never inherit the BTC view's copy.
        self.assertNotIn("Bitcoin", page.text)
        self.assertNotIn("XAUUSD=X</strong>", page.text)

        body = api.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["symbol"], "GC=F")
        self.assertEqual(body["focus"]["tf"], "1h")
        self.assertEqual([r["tf"] for r in body["rows"]], ["5m", "15m", "1h", "4h", "1d"])
        self.assertTrue(any(w["label"] == "24H" for w in body["windows"]))
        self.assertEqual(len(body["sessions"]), 4)
        self.assertTrue(body["mtf"]["loaded"] == 5)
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
        self.assertEqual(list(self.root.iterdir()), [])

    def test_legacy_gold_context_still_uses_gold_view_defaults(self):
        self.assertEqual(dashboard.gold_view.DEFAULT_TF, gold_view.DEFAULT_TF)
        context = dashboard.gold_price_context()
        self.assertEqual(context["tab"], "gold")
        self.assertIn("gold", context)
        self.assertEqual(context["gold"]["symbol"], "GC=F")


if __name__ == "__main__":
    unittest.main()
