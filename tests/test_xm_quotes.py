#!/usr/bin/env python3
"""Hermetic coverage for the native Wine XM quote path; no network or MT5."""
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

spec = importlib.util.spec_from_file_location("producer", ROOT / "tools/mt5_xm_quotes.py")
producer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(producer)


class FakeMT5:
    def __init__(self):
        self.connected = True
        self.company = "XM Global Limited"
        self.server = "XMGlobal-MT5 17"
        self.path = "C:/Program Files/MetaTrader 5"
        self.ticks = {"GOLD": SimpleNamespace(bid=2400, ask=2401, time_msc=1000),
                      "BTCUSD": SimpleNamespace(bid=50000, ask=50040, time_msc=2000)}

    def terminal_info(self):
        return SimpleNamespace(connected=self.connected, path=self.path)

    def account_info(self):
        return SimpleNamespace(company=self.company, login=123456, password="secret",
                              server=self.server)

    def symbol_info_tick(self, name):
        return self.ticks.get(name)


class XMTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "quotes.json"
        self.mt5 = FakeMT5()
        self.sampler = producer.QuoteSampler()

    def test_warmup_advance_and_stale(self):
        first = self.sampler.sample(self.mt5, 1000)
        producer.atomic_write(str(self.path), first)
        result = xm_quotes.read_snapshot(self.path, now=1000)
        self.assertEqual(result["quotes"]["BTCUSD"]["status"], "waiting for an update")
        self.mt5.ticks["BTCUSD"].time_msc += 1
        second = self.sampler.sample(self.mt5, 1005)
        producer.atomic_write(str(self.path), second)
        result = xm_quotes.read_snapshot(self.path, now=1010)
        self.assertEqual(result["quotes"]["BTCUSD"]["status"], "recently changed")
        self.assertEqual(result["quotes"]["BTCUSD"]["seconds_since_change"], 5)
        self.assertEqual(result["quotes"]["GOLD"]["status"], "waiting for an update")
        # Writer alive, but unchanged tick gets stale independently.
        producer.atomic_write(str(self.path), self.sampler.sample(self.mt5, 1037))
        self.assertEqual(xm_quotes.read_snapshot(self.path, now=1037)["quotes"]["BTCUSD"]["status"], "stale")
        self.assertNotIn("123456", self.path.read_text())
        self.assertNotIn("secret", self.path.read_text())

    def test_disconnect_and_wrong_company_clear_observation(self):
        self.sampler.sample(self.mt5, 1000)
        self.mt5.ticks["BTCUSD"].time_msc += 1
        self.sampler.sample(self.mt5, 1001)
        self.mt5.connected = False
        disconnected = self.sampler.sample(self.mt5, 1002)
        self.assertFalse(disconnected["connected"])
        self.mt5.connected = True
        self.mt5.company = "Other broker"
        self.assertFalse(self.sampler.sample(self.mt5, 1003)["connected"])
        self.mt5.company = "XM Global Limited"
        row = self.sampler.sample(self.mt5, 1004)["quotes"]["BTCUSD"]
        self.assertIsNone(row["last_change_at"])

    def test_invalid_quotes_and_missing_symbol_fail_closed(self):
        self.mt5.ticks["GOLD"].ask = 1
        self.mt5.ticks["BTCUSD"].bid = float("nan")
        self.assertEqual(self.sampler.sample(self.mt5, 1000)["quotes"], {})
        self.mt5.ticks.pop("BTCUSD")
        self.assertEqual(self.sampler.sample(self.mt5, 1001)["quotes"], {})

    def test_reader_rejects_missing_corrupt_stale_future_and_bad_rows(self):
        self.assertFalse(xm_quotes.read_snapshot(self.path, now=1000)["connected"])
        self.path.write_text("not json")
        self.assertFalse(xm_quotes.read_snapshot(self.path, now=1000)["connected"])
        data = self.sampler.sample(self.mt5, 1000)
        producer.atomic_write(str(self.path), data)
        self.assertFalse(xm_quotes.read_snapshot(self.path, now=1031)["connected"])
        self.assertFalse(xm_quotes.read_snapshot(self.path, now=990)["connected"])
        data["quotes"]["GOLD"] = {"bid": 100, "ask": 99, "last_change_at": 1000}
        data["quotes"]["BTCUSD"]["last_change_at"] = 1100
        producer.atomic_write(str(self.path), data)
        result = xm_quotes.read_snapshot(self.path, now=1000)
        self.assertEqual(result["quotes"]["GOLD"]["status"], "unavailable")
        self.assertEqual(result["quotes"]["BTCUSD"]["status"], "clock inconsistent")
        self.path.write_text(json.dumps({"version": 1, "source": "XM MT5", "published_at": 1000,
                                         "connected": True, "quotes": []}))
        self.assertFalse(xm_quotes.read_snapshot(self.path, now=1000)["connected"])

    def test_publisher_stamps_terminal_identity_but_never_a_login(self):
        # Without a stamp, a stated server claim cannot be checked at all.
        data = self.sampler.sample(self.mt5, 1000)
        self.assertEqual(data["location"]["server"], "XMGlobal-MT5 17")
        self.assertEqual(data["location"]["path"], "C:/Program Files/MetaTrader 5")
        producer.atomic_write(str(self.path), data)
        raw = self.path.read_text()
        self.assertNotIn("123456", raw)
        self.assertNotIn("secret", raw)
        # The reader surfaces it for the probe/aggregator to compare.
        self.assertEqual(xm_quotes.read_snapshot(self.path, now=1000)["location"]["server"],
                         "XMGlobal-MT5 17")

    def test_no_trading_api_calls_in_producer(self):
        tree = ast.parse((ROOT / "tools/mt5_xm_quotes.py").read_text())
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(attrs & {"order_send", "order_check", "positions_get", "orders_get",
                                  "history_deals_get", "history_orders_get", "login"})


if __name__ == "__main__":
    unittest.main()
