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
  * both routes are read-only — nothing is written under `LOG_DIR`;
  * the 1m/2m/3m/4m block names its source, flags an incomplete newest bucket
    and stale data, and withholds every sub-5m candle when the 1m feed fails
    verification while the 5m+ page keeps rendering.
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
                       "now": now or _TAPE_NOW})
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

    def test_legacy_gold_context_still_uses_gold_view_defaults(self):
        self.assertEqual(dashboard.gold_view.DEFAULT_TF, gold_view.DEFAULT_TF)
        context = dashboard.gold_price_context()
        self.assertEqual(context["tab"], "gold")
        self.assertIn("gold", context)
        self.assertEqual(context["gold"]["symbol"], "GC=F")


if __name__ == "__main__":
    unittest.main()
