#!/usr/bin/env python3
"""Hermetic XM BTCUSD staged candle tests, with no real terminal or network."""
import ast
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import xm_quotes

spec = importlib.util.spec_from_file_location("history_producer", ROOT / "tools/mt5_xm_btc_history.py")
producer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(producer)


class InstallRecipeTests(unittest.TestCase):
    """The docs' install step must ship every file the publisher imports.

    The publishers are INSTALLED out of the repo (copied to the MT5 home) and
    run from there, so a sibling import that the recipe does not copy fails at
    start-up on the box with ModuleNotFoundError - not in any test that runs
    from the checkout, where the sibling is simply present.
    """

    def test_every_local_import_of_each_publisher_is_installed_by_the_recipe(self):
        doc = (ROOT / "docs" / "xm_quote_feed.md").read_text()
        installs = [line for line in doc.splitlines() if "install -o scalper-mt5" in line]
        self.assertEqual(len(installs), 2, "expected one install step per publisher")
        # Each install is continued on the next line; join the pair.
        joined = []
        for i, line in enumerate(doc.splitlines()):
            if "install -o scalper-mt5" in line:
                joined.append(line + " " + doc.splitlines()[i + 1])
        for name in ("mt5_xm_quotes", "mt5_xm_btc_history"):
            source = (ROOT / "tools" / f"{name}.py").read_text()
            tree = ast.parse(source)
            local = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    local |= {a.name for a in node.names}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    local.add(node.module.split(".")[0])
            siblings = {m for m in local
                        if (ROOT / "tools" / f"{m}.py").exists()}
            self.assertIn("mt5_location", siblings, f"{name} should share the helper")
            step = next(j for j in joined if f"{name}.py" in j)
            for sibling in siblings:
                self.assertIn(f"{sibling}.py", step,
                              f"the {name} install step does not copy {sibling}.py")


class FakeMT5:
    TIMEFRAME_M1 = 1
    TIMEFRAME_M5 = 5
    TIMEFRAME_M15 = 15
    TIMEFRAME_H1 = 60
    TIMEFRAME_H4 = 240
    TIMEFRAME_D1 = 1440

    def __init__(self):
        self.connected = True
        self.company = "XM Global Limited"
        self.calls = []
        self.rows = [{"time": 1796598000, "open": 100, "high": 105, "low": 99,
                      "close": 104, "tick_volume": 9},
                     {"time": 1796598300, "open": 104, "high": 106, "low": 102,
                      "close": 103, "tick_volume": 2}]

    def terminal_info(self):
        return SimpleNamespace(connected=self.connected)

    def account_info(self):
        return SimpleNamespace(company=self.company, login=123456, password="secret")

    def copy_rates_from_pos(self, symbol, timeframe, start, count):
        self.calls.append((symbol, timeframe, start, count))
        return self.rows


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "history.json"
        self.mt5 = FakeMT5()

    def write(self, data):
        producer.atomic_write(str(self.path), data)

    def test_broker_clock_preserved_and_account_data_excluded(self):
        data = producer.sample(self.mt5, now=1796592000)
        self.assertEqual(len(self.mt5.calls), 5)
        self.assertTrue(all(call[0] == "BTCUSD" and call[2:] == (0, 300) for call in self.mt5.calls))
        self.write(data)
        result = xm_quotes.read_btc_history("5m", self.path, now=1796592005)
        self.assertTrue(result["available"])
        self.assertEqual(result["bars"][0]["server_time"], 1796598000)
        self.assertEqual(result["bars"][0]["broker_time"], "2026-12-06 23:00")
        self.assertIn("not verified", result["time_basis"])
        self.assertNotIn("123456", self.path.read_text())
        self.assertNotIn("secret", self.path.read_text())

    def test_disconnected_wrong_broker_and_invalid_rows(self):
        self.mt5.connected = False
        self.assertFalse(producer.sample(self.mt5, now=1000)["connected"])
        self.assertEqual(self.mt5.calls, [])
        self.mt5.connected, self.mt5.company = True, "Other broker"
        self.assertFalse(producer.sample(self.mt5, now=1000)["connected"])
        self.mt5.company = "XM Global Limited"
        self.mt5.rows[1]["time"] = self.mt5.rows[0]["time"]
        self.assertEqual(producer.sample(self.mt5, now=1000)["frames"], {})
        self.mt5.rows[1]["time"] += 300
        self.mt5.rows[1]["high"] = 1
        self.assertEqual(producer.sample(self.mt5, now=1000)["frames"], {})
        self.mt5.rows[1]["high"] = float("nan")
        self.assertEqual(producer.sample(self.mt5, now=1000)["frames"], {})

    def test_reader_fails_closed_on_missing_stale_future_bad_source_and_bad_bars(self):
        now = 1796592000
        self.assertFalse(xm_quotes.read_btc_history("5m", self.path, now=now)["available"])
        data = producer.sample(self.mt5, now=now)
        self.write(data)
        self.assertFalse(xm_quotes.read_btc_history("5m", self.path, now=now + 91)["available"])
        self.assertFalse(xm_quotes.read_btc_history("5m", self.path, now=now - 10)["available"])
        self.assertFalse(xm_quotes.read_btc_history("1m", self.path, now=now)["available"])
        data["symbol"] = "GOLD"
        self.write(data)
        self.assertFalse(xm_quotes.read_btc_history("5m", self.path, now=now)["available"])
        data["symbol"] = "BTCUSD"
        data["frames"]["5m"][1]["server_time"] = data["frames"]["5m"][0]["server_time"]
        self.write(data)
        self.assertFalse(xm_quotes.read_btc_history("5m", self.path, now=now)["available"])
        self.path.write_text(json.dumps({"version": 1, "source": "XM MT5", "symbol": "BTCUSD",
                                         "connected": True, "published_at": now, "frames": []}))
        self.assertFalse(xm_quotes.read_btc_history("5m", self.path, now=now)["available"])

    def test_gold_publisher_writes_gold_snapshot_and_reader_accepts_it(self):
        data = producer.sample_gold(self.mt5, now=1796592000)
        self.assertEqual([call[0] for call in self.mt5.calls],
                         ["GOLD"] * 5)
        self.assertEqual(set(data["frames"]), {"1m", "5m", "15m", "1h", "1d"})
        self.assertEqual(data["symbol"], "GOLD")
        self.write(data)
        result = xm_quotes.read_gold_history("1m", self.path, now=1796592005)
        self.assertTrue(result["available"])
        self.assertEqual(result["symbol"], "GOLD")
        self.assertEqual(result["bars"][0]["server_time"], 1796598000)
        self.assertNotIn("123456", self.path.read_text())
        # And the BTC reader refuses a GOLD snapshot (no cross-symbol reads).
        self.assertFalse(xm_quotes.read_btc_history("5m", self.path, now=1796592005)["available"])

    def test_gold_publisher_honours_the_same_connection_gate(self):
        self.mt5.connected = False
        self.assertFalse(producer.sample_gold(self.mt5, now=1000)["connected"])
        self.assertEqual(self.mt5.calls, [])
        self.mt5.connected, self.mt5.company = True, "Other broker"
        self.assertFalse(producer.sample_gold(self.mt5, now=1000)["connected"])

    def test_no_trading_calls(self):
        tree = ast.parse((ROOT / "tools/mt5_xm_btc_history.py").read_text())
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(attrs & {"order_send", "order_check", "positions_get", "orders_get",
                                  "history_deals_get", "history_orders_get", "login"})


if __name__ == "__main__":
    unittest.main()
