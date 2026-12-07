#!/usr/bin/env python3
"""Hermetic, fail-closed broker-clock conversion tests; no real MT5 or data."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.xm_btc_clock import ClockError, convert_history, validate_intervals
from xm_quotes import read_btc_history


class ClockTests(unittest.TestCase):
    def setUp(self):
        self.start = 1796598000
        self.period = {"server_start": self.start - 3600,
                       "server_end": self.start + 86400,
                       "offset_seconds": 7200,
                       "source": "synthetic verified server interval"}
        self.snapshot = {"available": True, "source": "XM MT5", "symbol": "BTCUSD", "tf": "5m",
                         "published_at": 1796592000,
                         "bars": [{"server_time": self.start + 300 * i, "open": 100,
                                   "high": 105, "low": 98, "close": 102, "tick_volume": 12}
                                  for i in range(2)]}

    @staticmethod
    def convert(snapshot, intervals):
        return convert_history(snapshot, intervals, now=1796592000)

    def test_valid_conversion_preserves_broker_time_and_tick_volume(self):
        result = self.convert(self.snapshot, [self.period])
        first = result["bars"][0]
        self.assertEqual(first["utc_epoch"], self.start - 7200)
        self.assertEqual(first["server_time"], self.start)
        self.assertEqual(first["time"], datetime.fromtimestamp(self.start - 7200, timezone.utc).strftime("%Y-%m-%d %H:%M"))
        self.assertEqual(first["tick_volume"], 12)
        self.assertNotIn("volume", first)
        self.assertIn("not exchange volume", result["volume_basis"])
        self.assertEqual(self.snapshot["bars"][0]["server_time"], self.start)

    def test_conversion_accepts_actual_reader_result(self):
        payload = {"version": 1, "source": "XM MT5", "symbol": "BTCUSD",
                   "published_at": 1796592000, "connected": True,
                   "frames": {"5m": self.snapshot["bars"]}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            snapshot = read_btc_history("5m", path, now=1796592000)
            self.assertTrue(snapshot["available"])
            result = self.convert(snapshot, [self.period])
        self.assertEqual(result["bars"][0]["utc_epoch"], self.start - 7200)

    def test_stale_or_future_publisher_and_subminute_candle_rejected(self):
        for published in (1796591909, 1796592003, float("nan"), None):
            with self.subTest(published=published), self.assertRaises(ClockError):
                self.convert({**self.snapshot, "published_at": published}, [self.period])
        bars = [dict(self.snapshot["bars"][0]),
                {**self.snapshot["bars"][1], "server_time": self.start + 301}]
        with self.assertRaises(ClockError):
            self.convert({**self.snapshot, "bars": bars}, [self.period])

    def test_no_default_or_unbounded_offset(self):
        with self.assertRaises(ClockError):
            self.convert(self.snapshot, [])
        for entry in ({**self.period, "source": ""}, {**self.period, "server_end": 9999999999},
                      {**self.period, "offset_seconds": 7201}, {**self.period, "offset_seconds": True}):
            with self.subTest(entry=entry), self.assertRaises(ClockError):
                validate_intervals([entry])

    def test_offset_boundary_gap_and_overlap_fail_closed(self):
        too_short = {**self.period, "server_end": self.start + 300}
        with self.assertRaises(ClockError):
            self.convert(self.snapshot, [too_short])
        crossing = {**self.period, "server_end": self.start + 450}
        with self.assertRaises(ClockError):
            self.convert(self.snapshot, [crossing])
        left = {"server_start": self.start - 3600, "server_end": self.start,
                "offset_seconds": 7200, "source": "test"}
        right = {"server_start": self.start - 1, "server_end": self.start + 3600,
                 "offset_seconds": 7200, "source": "test"}
        with self.assertRaises(ClockError):
            validate_intervals([left, right])
        # Disjoint server labels can nonetheless map backwards into UTC.
        right["server_start"] = self.start
        right["offset_seconds"] = 10800
        with self.assertRaises(ClockError):
            validate_intervals([left, right])

    def test_native_four_hour_boundary_is_not_reanchored(self):
        self.snapshot["tf"] = "4h"
        self.snapshot["bars"][1]["server_time"] = self.start + 14400
        result = self.convert(self.snapshot, [self.period])
        self.assertEqual(result["bars"][0]["utc_epoch"], self.start - 7200)
        self.assertEqual(result["bars"][1]["utc_epoch"] - result["bars"][0]["utc_epoch"], 14400)

    def test_reject_wrong_source_bad_values_and_duplicate_times(self):
        for field, value in (("available", False), ("source", "yahoo"), ("symbol", "BTC-USD"), ("tf", "2m")):
            s = {**self.snapshot, field: value}
            with self.subTest(field=field), self.assertRaises(ClockError):
                self.convert(s, [self.period])
        for change in ({"server_time": self.start}, {"high": float("nan")}, {"tick_volume": -1},
                       {"low": 110}, {"open": True}):
            bars = [dict(self.snapshot["bars"][0]), {**self.snapshot["bars"][1], **change}]
            with self.subTest(change=change), self.assertRaises(ClockError):
                self.convert({**self.snapshot, "bars": bars}, [self.period])


if __name__ == "__main__":
    unittest.main()
