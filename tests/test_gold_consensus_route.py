"""Route tests for the read-only, Gold-only `/gold/consensus` tab and
`/api/gold/consensus` endpoint.

Pins:
  * the tab uses configured-symbol MT5 OHLC candles only (the same read-only
    adapter and 60 s candle cache as `/gold`); no Yahoo, public spot quote,
    local fixture or other symbol is consulted and no such label appears;
  * the adapter makes symbol-info/rates reads only — no initialize, shutdown,
    account, position or order calls — and the consensus route never touches
    `TRADING_MODE`, the strategy, or any engine state;
  * Gold-only: on a non-Gold instance the tab fails closed without even
    constructing the feed, and the nav never links to it there;
  * a missing bridge/history fails closed: every timeframe reports
    INSUFFICIENT DATA with the source reason and nothing is invented;
  * both routes are read-only — nothing is written under `LOG_DIR`;
  * the JSON explains the rules, families and votes, and exposes no raw
    candle series.

All broker responses are mocked; tests make no MT5 connection or rates request.
Run:  python3 tests/test_gold_consensus_route.py      # exit 0 = PASS
"""
import ast
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard  # noqa: E402
import gold_consensus  # noqa: E402
import gold_view  # noqa: E402
import telegram_notify  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_CALLS = ("initialize", "symbol_select", "shutdown", "order_send",
                   "positions_get", "account_info", "symbol_info_tick")
PUBLIC_FEED_TOKENS = ("GC=F", "COMEX", "Yahoo Finance", "gold-api", "XAUUSD=X")


def _recent_bars(tf, now=None, step=0.05):
    """Coherent UTC fixture: 5m/15m are exact aggregates of the 1m tape so the
    existing M1-vs-M5 verification passes; 1h/1d are their own series."""
    now = now or datetime.now(timezone.utc)
    deltas = {"1m": timedelta(minutes=1), "1h": timedelta(hours=1), "1d": timedelta(days=1)}
    if tf in deltas:
        delta = deltas[tf]
        last = now.replace(second=0, microsecond=0)
        if tf == "1h":
            last = last.replace(minute=0)
        elif tf == "1d":
            last = last.replace(hour=0, minute=0)
        count = 900 if tf == "1m" else 120
        start = last - (count - 1) * delta
        return [{"time": (start + i * delta).strftime("%Y-%m-%d %H:%M"),
                 "open": 3600.0 + i * step, "high": 3600.5 + i * step,
                 "low": 3599.5 + i * step, "close": 3600.0 + i * step,
                 "volume": 100.0} for i in range(count)]
    if tf in ("5m", "15m"):
        return gold_view.resample_minute_bars(_recent_bars("1m", now, step), int(tf[:-1]))
    raise RuntimeError(f"{tf} is derived, never fetched")


class _FakeMT5DashboardFeed:
    source_mode = "mt5"

    def __init__(self):
        self.symbol = dashboard.config.SYMBOL
        self.calls = []
        self.closed = False

    def __call__(self, tf):
        self.calls.append(tf)
        return {
            "symbol": self.symbol,
            "bars": _recent_bars(tf),
            "source": f"MT5 broker OHLC ({self.symbol})",
            "market": f"MT5 broker candle feed ({self.symbol})",
            "meta": {"name": "Gold", "symbol": self.symbol,
                     "currency": "USD", "exchange": "MT5 broker"},
        }

    def close(self):
        self.closed = True


class _OfflineFeed:
    source_mode = "mt5"
    symbol = "GOLD"

    def __init__(self):
        self.calls = []
        self.closed = False

    def __call__(self, tf):
        self.calls.append(tf)
        raise RuntimeError("mock MT5 bridge unavailable")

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


class _RecordingMT5Module:
    """Records every attribute access so a lifecycle/account/order call fails."""

    TIMEFRAME_M1 = 1
    TIMEFRAME_M5 = 5
    TIMEFRAME_M15 = 15
    TIMEFRAME_H1 = 60
    TIMEFRAME_D1 = 1440

    def __init__(self, base):
        self.calls = []
        self.base = base
        self.rates = [
            {"time": base + 600, "open": 3602, "high": 3604, "low": 3601, "close": 3603, "tick_volume": 12},
            {"time": base, "open": 3600, "high": 3602, "low": 3599, "close": 3601, "tick_volume": 10},
            {"time": base + 300, "open": 3601, "high": 3603, "low": 3600, "close": 3602, "tick_volume": 11},
        ]

    def symbol_info(self, symbol):
        self.calls.append(("symbol_info", symbol))
        return {"description": "Gold spot", "currency_profit": "USD"}

    def copy_rates_from_pos(self, symbol, timeframe, start_pos, count):
        self.calls.append(("copy_rates_from_pos", symbol, timeframe, start_pos, count))
        return self.rates

    def last_error(self):
        self.calls.append(("last_error",))
        return (0, "ok")

    def __getattr__(self, name):
        def _record(*args, **kwargs):
            self.calls.append((name, args))
            raise AssertionError(f"forbidden MT5 call: {name}")
        return _record


class GoldConsensusRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patcher = patch.object(dashboard, "LOG_DIR", self.root)
        self.patcher.start()
        dashboard._GOLD_MT5_CACHE.clear()
        dashboard._forget_server_offset()

    def tearDown(self):
        dashboard._forget_server_offset()
        self.patcher.stop()
        self.tmp.cleanup()

    def _pages(self, feed):
        with patch.object(dashboard, "_ReadOnlyMT5GoldFeed", return_value=feed):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold/consensus?refresh=1")
                api = client.get("/api/gold/consensus?refresh=1")
        return page, api

    def test_route_uses_configured_symbol_mt5_candles_and_labels(self):
        feed = _FakeMT5DashboardFeed()
        page, api = self._pages(feed)

        self.assertEqual(page.status_code, 200)
        self.assertIn("Gold Scalper Dashboard — Gold Consensus", page.text)
        self.assertIn("Gold Consensus", page.text)
        self.assertIn('href="/gold/consensus"', page.text)
        self.assertIn("MT5 broker OHLC (GOLD)", page.text)
        self.assertIn("MT5 broker OHLC candles for GOLD", page.text)
        self.assertIn("No Yahoo, public spot quote, local fixture or other symbol is substituted", page.text)
        self.assertIn("config.SYMBOL", page.text)
        self.assertIn("not a trade signal, not a probability, not evidence of edge", page.text)
        self.assertIn("A+ Gold Consensus Trade Setup", page.text)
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
        self.assertLess(page.text.index('id="consensus-trade-setup"'),
                        page.text.index('id="consensus-headline"'))
        self.assertIn("Cross-Timeframe Picture", page.text)
        self.assertIn("Per-Timeframe Outcomes", page.text)
        self.assertIn("Family Detail — Individual Votes and Reasons", page.text)
        self.assertIn("Caution Labels — Volatility", page.text)
        self.assertIn("How the Consensus Is Formed", page.text)
        self.assertIn("A 1m result never overrides 5m/15m/1h", page.text)
        self.assertIn("Fast timing", page.text)
        self.assertIn("Main context", page.text)
        self.assertIn("Higher-timeframe context", page.text)
        for role in ("1m", "5m", "15m", "1h"):
            self.assertIn(f"consensus-tf-{role}", page.text)
        self.assertIn("/api/gold/consensus", page.text)
        self.assertFalse(any(token in page.text for token in PUBLIC_FEED_TOKENS))
        self.assertNotIn("Bitcoin", page.text.split("BTC Price")[0])

        body = api.json()
        self.assertEqual(api.status_code, 200)
        self.assertTrue(body["available"])
        self.assertEqual(body["source_mode"], "mt5")
        self.assertEqual(body["symbol"], "GOLD")
        self.assertEqual(body["display_symbol"], "Gold (MT5 broker GOLD)")
        self.assertEqual(body["config_key"], "config.SYMBOL")
        self.assertEqual([r["tf"] for r in body["results"]], list(gold_consensus.TF_ORDER))
        self.assertEqual([t["role"] for t in body["timeframes"]],
                         ["Fast timing", "Main context", "Higher-timeframe context",
                          "Higher-timeframe context"])
        self.assertTrue(all(r["status"] == "ok" for r in body["results"]))
        self.assertTrue(all(r["outcome"] == "BULLISH" for r in body["results"]))
        self.assertEqual(body["cross"]["picture"], "ALIGNED")
        self.assertEqual(body["cross"]["direction"], "bullish")
        self.assertEqual(body["cross"]["context_tfs"], ["5m", "15m", "1h"])
        self.assertIn("trade_setup", body)
        self.assertIn("volume_context", body)
        self.assertTrue(body["volume_context"]["available"])
        self.assertTrue(body["volume_context"]["timeframes"]["5m"]["available"])
        self.assertIn("volume_timing", body["trade_setup"])
        self.assertTrue(body["trade_setup"]["available"])
        self.assertEqual(body["trade_setup"]["validity"]["valid_bars_5m"], 6)
        self.assertEqual(body["trade_setup"]["validity"]["window_minutes"], 30)
        self.assertEqual(body["trade_setup"]["gates_total"], 6)
        self.assertIsNotNone(body["trade_setup"]["primary"])
        self.assertLess(body["trade_setup"]["primary"]["stop_loss"],
                        body["trade_setup"]["primary"]["entry"])
        self.assertLess(body["trade_setup"]["primary"]["entry"],
                        body["trade_setup"]["primary"]["tp1"])
        self.assertLess(body["trade_setup"]["primary"]["tp1"],
                        body["trade_setup"]["primary"]["tp2"])
        self.assertEqual(body["headline"]["label"], body["cross"]["headline"])
        self.assertTrue(all("MT5 broker GOLD" in (r["source"] or "") for r in body["results"]))
        self.assertTrue(all(len(r["families"]) == 3 for r in body["results"]))
        self.assertTrue(all(f["weight"] == 1.0 for r in body["results"] for f in r["families"]))
        self.assertEqual([f["key"] for f in body["families"]], ["trend", "momentum", "structure"])
        self.assertTrue(all(f["weight"] == 1.0 for f in body["families"]))
        self.assertGreaterEqual(len(body["rules"]), 5)
        self.assertIn("never summed into a majority", " ".join(body["rules"]))
        self.assertFalse(any(token in str(body) for token in PUBLIC_FEED_TOKENS))
        self.assertNotIn("bars_by_tf", body)
        self.assertTrue(all("_closed_bars" not in r["candles"] for r in body["results"]))
        self.assertTrue(all(isinstance(r["candles"]["closed"], int) for r in body["results"]))

        # Same feed path as /gold: native intervals only, adapter closed after.
        self.assertEqual(set(feed.calls), {"1m", "5m", "15m", "1h", "1d"})
        self.assertTrue(all(tf not in feed.calls for tf in ("2m", "3m", "4m", "4h")))
        self.assertTrue(feed.closed)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_route_fails_closed_without_public_fallback(self):
        feed = _OfflineFeed()
        page, api = self._pages(feed)

        self.assertEqual(page.status_code, 200)
        self.assertIn("No vote taken — fail closed", page.text)
        self.assertIn("mock MT5 bridge unavailable", page.text)
        self.assertIn("No Yahoo feed, public spot quote, local fixture or alternate symbol", page.text)
        self.assertIn("INSUFFICIENT DATA", page.text)
        self.assertFalse(any(token in page.text for token in PUBLIC_FEED_TOKENS))

        body = api.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["source_mode"], "mt5")
        self.assertEqual(body["symbol"], "GOLD")
        self.assertEqual(body["cross"]["picture"], "INSUFFICIENT DATA")
        self.assertIsNone(body["cross"]["direction"])
        self.assertFalse(body["trade_setup"]["available"])
        self.assertEqual(body["trade_setup"]["status"], "UNAVAILABLE")
        self.assertIsNone(body["trade_setup"]["primary"])
        self.assertEqual(len(body["results"]), 4)
        self.assertTrue(all(r["status"] == "unavailable" for r in body["results"]))
        self.assertTrue(all(r["outcome"] == "INSUFFICIENT DATA" for r in body["results"]))
        self.assertTrue(all(r["votes"]["bullish"] == 0 and r["votes"]["bearish"] == 0
                            for r in body["results"]))
        self.assertTrue(all("mock MT5 bridge unavailable" in (r["error"] or "")
                            for r in body["results"]))
        self.assertFalse(any(token in str(body) for token in PUBLIC_FEED_TOKENS))
        self.assertTrue(feed.closed)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_gold_only_hidden_and_fail_closed_on_non_gold_instance(self):
        constructed = []

        def factory():
            feed = _FakeMT5DashboardFeed()
            constructed.append(feed)
            return feed

        with patch.object(dashboard, "_ReadOnlyMT5GoldFeed", side_effect=factory), \
                patch.object(dashboard.config, "SYMBOL", "BTCUSD"):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold/consensus")
                api = client.get("/api/gold/consensus").json()
                nav_pages = {path: client.get(path).text for path in ("/", "/scalp", "/readiness")}

        self.assertEqual(page.status_code, 200)
        self.assertIn("Gold Consensus is a Gold-only view", page.text)
        self.assertIn("configured symbol is BTCUSD", page.text)
        self.assertIn("No candle history is read and no vote is taken", page.text)
        self.assertFalse(constructed, "a non-Gold instance must not even build the MT5 feed")
        self.assertFalse(api["available"])
        self.assertEqual(api["symbol"], "BTCUSD")
        self.assertTrue(all(r["status"] == "unavailable" for r in api["results"]))
        for path, text in nav_pages.items():
            self.assertNotIn('href="/gold/consensus"', text, path)

        with patch.object(dashboard, "_ReadOnlyMT5GoldFeed", return_value=_FakeMT5DashboardFeed()):
            with TestClient(dashboard.app) as client:
                gold_nav = {path: client.get(path).text
                            for path in ("/", "/gold", "/scalp", "/readiness")}
        for path, text in gold_nav.items():
            self.assertIn('href="/gold/consensus"', text, path)
        self.assertEqual(dashboard.config_snapshot()["is_gold_book"], True)
        with patch.object(dashboard.config, "SYMBOL", "BTCUSD"):
            self.assertFalse(dashboard.config_snapshot()["is_gold_book"])

    def test_adapter_makes_read_only_calls_and_route_changes_no_trading_state(self):
        before_mode = dashboard.config.TRADING_MODE
        base = int(datetime(2026, 11, 20, tzinfo=timezone.utc).timestamp())
        api_module = _RecordingMT5Module(base)
        rpc = _FakeRPCConnection(api_module)
        with patch("socket.create_connection", return_value=_ProbeSocket()), \
                patch("rpyc.utils.factory.connect", return_value=rpc) as connect:
            page, response = self._pages_with_real_adapter()

        self.assertEqual(page.status_code, 200)
        names = {call[0] for call in api_module.calls}
        self.assertLessEqual(names, {"symbol_info", "copy_rates_from_pos", "last_error", "TIMEFRAME_M1",
                                     "TIMEFRAME_M5", "TIMEFRAME_M15", "TIMEFRAME_H1", "TIMEFRAME_D1"})
        self.assertFalse(names & set(FORBIDDEN_CALLS), str(names))
        # one short-lived adapter per request (page + JSON) → one symbol_info each
        self.assertEqual([call for call in api_module.calls if call[0] == "symbol_info"],
                         [("symbol_info", dashboard.config.SYMBOL)] * 2)
        rates = [call for call in api_module.calls if call[0] == "copy_rates_from_pos"]
        self.assertTrue(all(call[1] == dashboard.config.SYMBOL and call[3] == 0
                            and call[4] == gold_view.MAX_BARS
                            and call[2] in {api_module.TIMEFRAME_M1, api_module.TIMEFRAME_M5, api_module.TIMEFRAME_M15,
                                            api_module.TIMEFRAME_H1, api_module.TIMEFRAME_D1}
                            for call in rates))
        self.assertFalse(rpc_config_allows_writes(connect))
        self.assertTrue(rpc.closed)
        self.assertEqual(response.json()["source_mode"], "mt5")

        # No engine/trading state was touched by the route.
        self.assertEqual(dashboard.config.TRADING_MODE, before_mode)
        self.assertEqual(dashboard.config.TRADING_MODE, "FORWARD_TEST")
        self.assertEqual(list(self.root.iterdir()), [])
        source = (ROOT / "dashboard.py").read_text()
        tree = ast.parse(source)
        funcs = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                node.body = [n for n in node.body
                            if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
                                    and isinstance(n.value.value, str))]   # docstrings out
                funcs[node.name] = ast.unparse(node)
        segment = "\n".join(code for name, code in funcs.items()
                           if "consensus" in name.lower())
        for token in ("order_send", "positions_get", "account_info", "initialize(", "shutdown(",
                      "TRADING_MODE", "MT5Bridge", "symbol_select", "paper", "strategy"):
            self.assertNotIn(token, segment, token)
        self.assertIn("gold_view.build(", segment)
        self.assertIn("include_bars=True", segment)
        self.assertIn("include_spot_proxy=False", segment)
        self.assertIn("live_fetch=False", segment)
        self.assertIn("data_dir=None", segment)
        for path in (ROOT / "config.py", ROOT / "btc" / "config.py"):
            modes = re.findall(r'^TRADING_MODE\s*=\s*"([^"]+)"', path.read_text(), re.M)
            self.assertEqual(modes, ["FORWARD_TEST"], str(path))

    def _pages_with_real_adapter(self):
        with TestClient(dashboard.app) as client:
            page = client.get("/gold/consensus?refresh=1")
            api = client.get("/api/gold/consensus?refresh=1")
        return page, api

    def test_context_uses_shared_cache_and_is_deterministic_for_a_pinned_feed(self):
        feed = _FakeMT5DashboardFeed()
        with patch.object(dashboard, "_ReadOnlyMT5GoldFeed", return_value=feed):
            first = dashboard.gold_consensus_context(refresh=True)
            second = dashboard.gold_consensus_context(refresh=False)
        self.assertEqual(first["tab"], "gold_consensus")
        self.assertEqual(first["consensus"]["symbol"], "GOLD")
        self.assertEqual(first["config"]["is_gold_book"], True)
        self.assertEqual(first["consensus"]["available"], True)
        # Second build is served from the shared 60 s candle cache: no new reads.
        self.assertEqual(len(feed.calls), 5)
        self.assertEqual(second["consensus"]["by_tf"]["5m"]["outcome"],
                         first["consensus"]["by_tf"]["5m"]["outcome"])
        self.assertTrue(feed.closed)

    def test_page_and_api_report_the_telegram_notifier_status_without_secrets(self):
        """`telegram` in the context mirrors tools/gold_consensus_telegram.py:
        armed or not, the last card, masked identifiers — and the route itself
        never posts anything (the notifier is the only sender)."""
        # autosync exports the box's real TELEGRAM_* into the gate's environment
        # (EnvironmentFile=.env); the loader rightly prefers the process env, so
        # strip them here or "absent .env ⇒ not configured" only holds by hand.
        with patch.dict(os.environ, {}, clear=False):
            for key in [k for k in os.environ if k.startswith("TELEGRAM_")]:
                del os.environ[key]
            self._telegram_status_checks()

    def _telegram_status_checks(self):
        env_file = self.root / ".env"
        env_file.write_text('TELEGRAM_BOT_TOKEN="123456789:AAH-secret-token-xyz"\n'
                            'TELEGRAM_CHAT_ID="987654321"\n'
                            'TELEGRAM_TIMEZONE="Asia/Kuala_Lumpur"\n', encoding="utf-8")
        state_path = self.root / "telegram_setup_state.json"
        state = telegram_notify.default_state()
        state["last"] = {"kind": "ready", "side": "BUY", "anchor": "2026-12-01 10:35",
                         "sent_at": "2026-12-01T10:36:15Z", "sent_ts": 1.0, "expires_ts": 2.0,
                         "expires_at": "2026-12-01 11:05", "summary": {"entry": 2650.5}}
        # The notifier's latest evaluation: what it saw and why it is quiet.
        state["last_check"] = {"at": "2026-12-01T10:38:15Z", "status_code": "wait", "side": None,
                               "anchor": "2026-12-01 10:35", "action": "skip", "kind": None,
                               "reason": "no active setup (WAIT FOR GOOD CONDITIONS); nothing to say"}
        telegram_notify.save_state(state, state_path)
        feed = _FakeMT5DashboardFeed()
        with patch.object(telegram_notify, "ENV_FILE", env_file), \
                patch.object(telegram_notify, "STATE_PATH", state_path), \
                patch.object(dashboard, "_ReadOnlyMT5GoldFeed", return_value=feed):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold/consensus?refresh=1")
                api = client.get("/api/gold/consensus?refresh=1").json()
        text = page.text
        self.assertIn('id="consensus-telegram-status"', text)
        self.assertIn("Telegram: armed", text)
        self.assertIn("•••••4321", text)              # masked chat id, not the id
        self.assertIn("123456789:…xyz", text)        # masked bot token, not the token
        self.assertIn("(ready BUY)", text)           # the last card that went out
        self.assertIn("scalper-gold-telegram.timer", text)
        self.assertIn("Last check", text)            # why it is quiet right now
        self.assertIn("no active setup (WAIT FOR GOOD CONDITIONS)", text)
        self.assertTrue(api["telegram"]["configured"])
        self.assertEqual(api["telegram"]["last_side"], "BUY")
        self.assertEqual(api["telegram"]["last_check"]["status_code"], "wait")
        self.assertEqual(api["telegram"]["last_check"]["action"], "skip")
        # The configured zone name is reported as written; its label depends on
        # the host's tzdata (UTC fallback where absent), so compare like for like.
        self.assertEqual(api["telegram"]["timezone"], "Asia/Kuala_Lumpur")
        self.assertEqual(api["telegram"]["tz_label"],
                         telegram_notify.load_telegram_config(environ={}, env_file=env_file)["tz_label"])
        serialized = json.dumps(api)
        for secret in ("AAH-secret-token-xyz", "123456789:AAH", "987654321", "bot_token", "chat_id\""):
            self.assertNotIn(secret, text, secret)
            self.assertNotIn(secret, serialized, secret)
        # The page and the API only read: the two files this test wrote itself
        # are the whole contents of LOG_DIR.
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         [".env", "telegram_setup_state.json"])
        # Without a .env the page says so and never invents a chat.
        with patch.object(telegram_notify, "ENV_FILE", self.root / "absent.env"), \
                patch.object(telegram_notify, "STATE_PATH", state_path), \
                patch.object(dashboard, "_ReadOnlyMT5GoldFeed", return_value=_FakeMT5DashboardFeed()):
            context = dashboard.gold_consensus_context(refresh=False)
        self.assertFalse(context["telegram"]["configured"])
        self.assertEqual(set(context["telegram"]["missing"]), {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"})
        with patch.object(telegram_notify, "ENV_FILE", env_file), \
                patch.object(telegram_notify, "STATE_PATH", state_path), \
                patch.object(dashboard.config, "SYMBOL", "BTCUSD"):
            self.assertIsNone(dashboard.gold_consensus_context()["telegram"],
                              "a non-Gold instance reports no Telegram status")


def rpc_config_allows_writes(connect):
    config = connect.call_args.kwargs["config"]
    return bool(config.get("allow_setattr")) or bool(config.get("allow_delattr"))


# --- broker server time → UTC: the 2026-12-01 live finding ------------------- #
# MT5 stamps bars in the broker's SERVER time (XM: GMT+2 winter / GMT+3 summer),
# not UTC. Read as UTC, every bar lands ~2 h "in the future" and the shared M1
# clock check fails closed — the live box showed exactly that on this page:
# "1m data unavailable — the newest 1m bar is dated in the future (-119.1 min
# ahead)". The real adapter must infer the offset and correct the stamps so the
# existing checks pass on real UTC (never by tolerating future stamps).
SERVER_SECS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}


def _server_rates(tf, offset_seconds, *, age_seconds=0, step=0.05):
    """`copy_rates_from_pos` output: epoch `time` in SERVER time, live edge."""
    now = datetime.now(timezone.utc)
    secs = SERVER_SECS[tf]
    server_now = int(now.timestamp()) + offset_seconds - age_seconds
    last_open = server_now - server_now % secs
    if server_now - last_open < 5:
        # Guard both sides of the 5 s grace at once. The previous bar is
        # definitely closed only once `now >= its end + 5 s`, and the shifted
        # live-edge bar still counts as forming only while `now < its end + 5 s`
        # — so shift back a bar only when the clock is under 5 s into the
        # current one. The old `< 10` threshold left a 5-second hole (5–10 s
        # into the bar) where the shifted newest bar was already closed and
        # `forming == 1` failed on a clock boundary, not on a code regression.
        last_open -= secs
    count = {"1m": 900, "5m": 300, "15m": 200, "1h": 200, "1d": 5}[tf]
    base = last_open - (count - 1) * secs
    rates = [{"time": base + i * secs, "open": 3600.0 + i * step,
              "high": 3600.5 + i * step, "low": 3599.5 + i * step,
              "close": 3600.0 + i * step, "tick_volume": 10} for i in range(count)]
    if tf in ("5m", "15m"):     # a broker's higher bars aggregate its own 1m bars
        stamped = [{**bar, "time": datetime.fromtimestamp(bar["time"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M")}
                   for bar in _server_rates("1m", offset_seconds, age_seconds=age_seconds, step=step)]
        return [{"time": int(datetime.strptime(bar["time"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()),
                 "open": bar["open"], "high": bar["high"], "low": bar["low"], "close": bar["close"],
                 "tick_volume": int(bar.get("volume") or 0)}
                for bar in gold_view.resample_minute_bars(stamped, int(tf[:-1]))]
    return rates


class _ServerTimeMT5Module(_RecordingMT5Module):
    """Records every call; answers with server-time stamps (offset ahead of UTC)."""

    def __init__(self, offset_seconds, **tape_kwargs):
        super().__init__(base=0)
        self.offset_seconds = offset_seconds
        self.tape_kwargs = tape_kwargs

    def copy_rates_from_pos(self, symbol, timeframe, start_pos, count):
        self.calls.append(("copy_rates_from_pos", symbol, timeframe, start_pos, count))
        tf = {self.TIMEFRAME_M1: "1m", self.TIMEFRAME_M5: "5m", self.TIMEFRAME_M15: "15m",
              self.TIMEFRAME_H1: "1h", self.TIMEFRAME_D1: "1d"}[timeframe]
        return _server_rates(tf, self.offset_seconds, **self.tape_kwargs)


class GoldConsensusServerTimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patcher = patch.object(dashboard, "LOG_DIR", self.root)
        self.patcher.start()
        dashboard._GOLD_MT5_CACHE.clear()
        dashboard._forget_server_offset()

    def tearDown(self):
        dashboard._forget_server_offset()
        self.patcher.stop()
        self.tmp.cleanup()

    def _get(self, module):
        rpc = _FakeRPCConnection(module)
        with patch("socket.create_connection", return_value=_ProbeSocket()), \
                patch("rpyc.utils.factory.connect", return_value=rpc):
            with TestClient(dashboard.app) as client:
                page = client.get("/gold/consensus?refresh=1")
                api = client.get("/api/gold/consensus?refresh=1")
        return page, api

    def test_live_xm_server_time_stamps_are_corrected_and_the_1m_row_votes(self):
        # Winter GMT+2 — the exact condition behind the live "-119.1 min ahead".
        for offset_seconds in (2 * 3600, 3 * 3600, 0):
            dashboard._GOLD_MT5_CACHE.clear()
            dashboard._forget_server_offset()
            module = _ServerTimeMT5Module(offset_seconds)
            page, api = self._get(module)
            self.assertEqual(page.status_code, 200)
            consensus = api.json()          # the API body is the consensus dict itself
            self.assertEqual(consensus["source_mode"], "mt5")
            self.assertEqual(consensus["server_offset_seconds"], offset_seconds)
            self.assertIn(f"broker server time {dashboard._format_server_offset(offset_seconds)} removed",
                          consensus["time_basis"])
            self.assertIn("inferred from the live 1m bar", consensus["time_basis"])
            self.assertIn("Timestamps:", page.text)
            self.assertIn("broker server time", page.text)
            # The live symptom is gone and every timeframe votes on closed candles.
            self.assertNotIn("dated in the future", page.text)
            self.assertNotIn("1m data unavailable", page.text)
            by_tf = {row["tf"]: row for row in consensus["results"]}
            for tf in ("1m", "5m", "15m", "1h"):
                self.assertEqual(by_tf[tf]["status"], "ok", (tf, by_tf[tf]["reason"]))
                self.assertEqual(by_tf[tf]["outcome"], "BULLISH", tf)
                self.assertEqual(by_tf[tf]["candles"]["forming"], 1, tf)
            self.assertEqual(consensus["cross"]["picture"], "ALIGNED")
            # Only the read-only call set: the correction needs no extra MT5 call.
            names = {call[0] for call in module.calls}
            self.assertLessEqual(names, {"symbol_info", "copy_rates_from_pos", "last_error",
                                         "TIMEFRAME_M1", "TIMEFRAME_M5", "TIMEFRAME_M15",
                                         "TIMEFRAME_H1", "TIMEFRAME_D1"})
            self.assertFalse(names & set(FORBIDDEN_CALLS), str(names))

    def test_late_history_with_no_known_offset_still_fails_closed(self):
        module = _ServerTimeMT5Module(2 * 3600, age_seconds=600)
        page, api = self._get(module)
        consensus = api.json()
        self.assertIn("UTC offset NOT inferred", consensus["time_basis"])
        self.assertIn("not live enough", consensus["time_basis"])
        self.assertIn("dated in the future", page.text)
        by_tf = {row["tf"]: row for row in consensus["results"]}
        self.assertEqual(by_tf["1m"]["status"], "unavailable")
        self.assertIn("dated in the future", by_tf["1m"]["reason"])
        for tf in ("5m", "15m", "1h"):
            self.assertEqual(by_tf[tf]["status"], "invalid", tf)
            self.assertIn("dated ahead of this host's clock", by_tf[tf]["reason"])
        self.assertEqual(consensus["cross"]["picture"], "INSUFFICIENT DATA")
        self.assertNotEqual(dashboard.config.TRADING_MODE, None)   # untouched, still read-only

    def test_last_known_offset_survives_a_failed_inference(self):
        # Live read remembers +02:00 ...
        self._get(_ServerTimeMT5Module(2 * 3600))
        self.assertEqual(dashboard._GOLD_MT5_SERVER_OFFSET["seconds"], 7200)
        # ... a later 10-min-late read reuses it and reports the bars as STALE
        # (honest), not as "in the future", and the offset is not erased.
        page, api = self._get(_ServerTimeMT5Module(2 * 3600, age_seconds=600))
        consensus = api.json()
        self.assertEqual(dashboard._GOLD_MT5_SERVER_OFFSET["seconds"], 7200)
        self.assertIn("offset last inferred at", consensus["time_basis"])
        self.assertIn("fresh 1m inference failed", consensus["time_basis"])
        self.assertNotIn("dated in the future", page.text)
        by_tf = {row["tf"]: row for row in consensus["results"]}
        self.assertEqual(by_tf["1m"]["status"], "stale")
        # Both stale paths are honest: the clock rule ("more than 10 min ago")
        # or the adapter's own flag ("the Gold page's M1 block is flagged
        # stale"). The fixture (age_seconds=600) sits exactly on the 600 s
        # boundary and the two reads take their own datetime.now(), so either
        # wording can land first — assert the behaviour (1m stale, no vote),
        # accept either phrase (STATUS.md 2026-10-31 precedent).
        self.assertIn("stale:", by_tf["1m"]["reason"])
        self.assertTrue(
            "M1 block is flagged stale" in by_tf["1m"]["reason"]
            or "more than 10 min ago" in by_tf["1m"]["reason"],
            by_tf["1m"]["reason"])
        self.assertIn("no vote is taken", by_tf["1m"]["reason"])
        # the higher frames are judged by their own staleness rule (5m: 30 min),
        # never by a future-stamp rejection; the picture is built from them
        self.assertEqual(by_tf["5m"]["status"], "ok")
        self.assertNotIn("future", by_tf["5m"]["reason"] or "")
        self.assertEqual(consensus["cross"]["picture"], "ALIGNED")


if __name__ == "__main__":
    unittest.main()
