#!/usr/bin/env python3
"""Hermetic tests for the XM broker-clock evidence builder; no terminal, no network.

The point of these tests is not "the maths runs" but that the tool refuses to
turn an observation into a claim it cannot support:

  * the in-repo evidence file is what the doc says it is (runs, gap, provenance);
  * a switch instant is never invented — summer and winter observations become
    two disjoint intervals and the unobserved band between them is uncovered;
  * the converter, not the shot caller, is the gate: a candle in that band, off
    the broker-clock grid, in the future or too old raises `ClockError`;
  * evidence that predates a rule switch, or is a month old, is refused rather
    than assumed to still describe the current plate;
  * trimming for long daily series is explicit, counted, and can never drop the
    newest candle; the live edge can be extended by exactly one forming bar.

Run:  python3 tests/test_xm_clock_evidence.py        # exit 0 = PASS
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import xm_btc_clock  # noqa: E402
from tools import xm_clock_evidence as ev  # noqa: E402

EVIDENCE_PATH = ROOT / "docs" / "xm_clock_evidence_2026-12-06.json"
EVIDENCE = ev._load(str(EVIDENCE_PATH))
NOW = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)


def series(tf: str, *, count: int = 4, price: float = 90000.0, now: datetime = NOW,
           offset: int = 7200, shift: int = 0) -> list[dict]:
    span = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}[tf]
    base = (int(now.timestamp()) + offset) // span * span + shift
    return [{"server_time": base - span * i, "open": price, "high": price + 50,
             "low": price - 50, "close": price + 10, "tick_volume": 7}
            for i in range(count, 0, -1)]


def snapshot(tf: str, bars: list[dict], *, now: datetime = NOW) -> dict:
    return {"available": True, "source": "XM MT5", "symbol": "BTCUSD", "tf": tf,
            "published_at": int(now.timestamp()), "bars": bars}


class EvidenceFileTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))

    def test_checked_in_evidence_matches_the_documented_capture(self):
        self.assertEqual(self.data["kind"], "xm-broker-clock-evidence")
        self.assertEqual(self.data["provenance"]["repository"], "shashidaren/gold-trading-bot")
        self.assertEqual(self.data["provenance"]["ref"],
                         "f01a084321eca9a96f550bf655cbad680602f591")
        self.assertEqual(self.data["capture"]["first_observation_utc"], "2026-10-13T15:48:30Z")
        self.assertEqual(self.data["capture"]["last_observation_utc"], "2026-12-04T21:59:30Z")
        self.assertEqual(self.data["capture"]["observations"], 36195)
        # The bare CSV reader stayed out of the repository: only counts are kept.
        for entry in self.data["capture"]["files"]:
            self.assertEqual(set(entry), {"name", "rows_total", "rows_used"})

    def test_the_switch_is_bounded_never_observed(self):
        self.assertEqual(len(self.data["runs"]), 2)
        summer, winter = self.data["runs"]
        self.assertEqual(summer["offset_seconds"], 10800)
        self.assertEqual(winter["offset_seconds"], 7200)
        change = self.data["changes"][0]
        self.assertEqual(change["last_observation_utc"], "2026-10-23T20:59:30Z")
        self.assertEqual(change["first_observation_utc"], "2026-10-25T22:00:30Z")
        self.assertTrue(change["gap_is_weekend"])
        self.assertNotIn("switch_at", change)          # no invented instant
        # Only the valid, non-flag rows are behind the runs.
        self.assertGreater(summer["observations"], 8000)
        self.assertGreater(winter["observations"], 27000)

    def test_both_plates_are_converted_and_the_band_is_not(self):
        built = ev.build_intervals(self.data, now=NOW, server="XMGlobal-MT5 17")
        self.assertEqual([item["offset_seconds"] for item in built["intervals"]],
                         [10800, 7200])
        self.assertEqual(built["current_offset_label"], "+02:00")
        band = built["uncovered_bands_utc"][0]["between_utc"]
        self.assertEqual(band, ["2026-10-23T20:59:30Z", "2026-10-25T22:00:30Z"])
        # A summer candle converts with +03:00 …
        summer = int(datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc).timestamp()) + 10800
        out = xm_btc_clock.convert_history(
            snapshot("1h", [dict(b, server_time=summer + 3600 * i) for i, b in
                            enumerate(series("1h", count=2))]),
            built["intervals"], now=NOW.timestamp())
        self.assertEqual(out["bars"][0]["utc_epoch"], summer - 10800)
        # … and a candle inside the unobserved band is refused, not guessed.
        bandy = int(datetime(2026, 10, 24, 12, 0, tzinfo=timezone.utc).timestamp()) + 7200
        with self.assertRaises(xm_btc_clock.ClockError):
            xm_btc_clock.convert_history(
                snapshot("1h", [dict(b, server_time=bandy + 3600 * i) for i, b in
                                enumerate(series("1h", count=2))]),
                built["intervals"], now=NOW.timestamp())


class IntervalGuardTests(unittest.TestCase):
    def setUp(self):
        self.evidence = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))

    def test_a_server_must_be_stated(self):
        with self.assertRaises(ev.EvidenceError):
            ev.build_intervals(self.evidence, now=NOW)
        built = ev.build_intervals(self.evidence, now=NOW, server="  XMGlobal-MT5 17 ")
        self.assertIn("XMGlobal-MT5 17", built["intervals"][-1]["source"])

    def test_month_old_and_pre_switch_evidence_is_refused(self):
        with self.assertRaises(ev.EvidenceError) as caught:
            ev.build_intervals(self.evidence, now=datetime(2027, 4, 2, tzinfo=timezone.utc),
                               server="s")
        self.assertIn("old", str(caught.exception))
        aged = json.loads(json.dumps(self.evidence))
        aged["runs"][-1]["last_observation_utc"] = "2027-03-25T23:00:00Z"
        with self.assertRaises(ev.EvidenceError) as caught:
            ev.build_intervals(aged, now=datetime(2027, 4, 2, tzinfo=timezone.utc), server="s")
        self.assertIn("changed offset", str(caught.exception))

    def test_other_zone_plates_are_refused(self):
        spoof = json.loads(json.dumps(self.evidence))
        spoof["runs"][0]["offset_seconds"] = 5400
        with self.assertRaises(ev.EvidenceError):
            ev.build_intervals(spoof, now=NOW, server="s")

    def test_observed_from_only_narrows_the_window(self):
        built = ev.build_intervals(self.evidence, now=NOW, server="s",
                                   observed_from=datetime(2026, 12, 1, tzinfo=timezone.utc))
        interval = built["intervals"][-1]
        self.assertGreaterEqual(interval["server_start"] - 7200,
                                int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(interval["server_start"] % 900, 0)
        unclipped = ev.build_intervals(self.evidence, now=NOW, server="s")["intervals"][-1]
        self.assertGreater(interval["server_start"], unclipped["server_start"])

    def test_window_cannot_start_after_now(self):
        with self.assertRaises(ev.EvidenceError):
            ev.build_intervals(self.evidence, now=NOW, server="s",
                               observed_from=NOW + timedelta(days=1))


class FreshnessTests(unittest.TestCase):
    def test_a_closed_current_candle_passes_and_nothing_else_does(self):
        ok = ev.candle_freshness([{"server_time": b["server_time"]} for b in series("5m")],
                                 timeframe="5m", now=NOW, offset_seconds=7200)
        self.assertTrue(ok["ok"], ok["reasons"])
        self.assertFalse(ok["newest_looks_forming"])
        cases = {
            "stale": (series("5m", shift=-6 * 3600), "delayed"),
            "future": (series("5m", shift=3 * 3600), "future"),
            "off-grid": (series("5m", shift=120), "grid"),
        }
        for name, (bars, needle) in cases.items():
            with self.subTest(name=name):
                verdict = ev.candle_freshness(
                    [{"server_time": b["server_time"]} for b in bars],
                    timeframe="5m", now=NOW, offset_seconds=7200)
                self.assertFalse(verdict["ok"])
                self.assertTrue(any(needle in reason for reason in verdict["reasons"]),
                                verdict["reasons"])

    def test_a_forming_candle_is_labelled_not_hidden(self):
        bars = [{"server_time": b["server_time"]} for b in series("5m", count=2)]
        bars.append({"server_time": (int(NOW.timestamp()) + 7200) // 300 * 300})
        verdict = ev.candle_freshness(bars, timeframe="5m", now=NOW, offset_seconds=7200)
        self.assertTrue(verdict["ok"])
        self.assertTrue(verdict["newest_looks_forming"])

    def test_unknown_timeframe_is_an_error(self):
        with self.assertRaises(ev.EvidenceError):
            ev.candle_freshness([], timeframe="2m", now=NOW, offset_seconds=7200)


class TrimAndEdgeTests(unittest.TestCase):
    def setUp(self):
        self.evidence = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
        self.built = ev.build_intervals(self.evidence, now=NOW, server="s")

    def test_trim_drops_older_bars_counts_them_and_keeps_the_newest(self):
        daily = [{"server_time": b["server_time"]} for b in
                 series("1d", count=300, now=NOW, offset=7200, shift=-86400)]
        trimmed = ev.trim_to_intervals(daily, self.built["intervals"], timeframe="1d")
        self.assertEqual(trimmed["kept"] + trimmed["dropped"], len(daily))
        self.assertEqual(trimmed["bars"][-1], daily[-1])
        self.assertTrue(trimmed["kept"] >= 2)
        # Every dropped bar is accounted for exactly once: either older than the
        # window or inside a hole between two kept bars. The note must say which
        # — calling a mid-series hole "older" is a false statement about the data.
        self.assertEqual(trimmed["dropped"], trimmed["older"] + trimmed["interior"])
        self.assertIn(f'{trimmed["kept"]} of {len(daily)}', trimmed["note"])
        self.assertIn(str(trimmed["kept"]), trimmed["note"])

    def test_trim_refuses_to_hide_a_newest_bar_outside_coverage(self):
        # 120 days back is before the first observed run, so even the newest
        # candle is outside coverage: that is a refusal, never a shorter chart.
        daily = [{"server_time": b["server_time"]} for b in
                 series("1d", count=3, now=NOW, offset=7200, shift=-120 * 86400)]
        with self.assertRaises(ev.EvidenceError):
            ev.trim_to_intervals(daily, self.built["intervals"], timeframe="1d")

    def test_live_edge_covers_the_bar_containing_now(self):
        # The edge is quantised to 15 minutes and can lag `now`, so a bar that
        # has already started (e.g. 23:10 at 23:12) must still fit.
        edge = self.built["intervals"][-1]["server_end"]
        late = datetime.fromtimestamp(ev._epoch(NOW) + 12 * 60, timezone.utc)
        extended = ev.extend_newest_interval(self.built["intervals"], now=late,
                                             timeframe="5m", offset_seconds=7200)
        self.assertEqual(extended[-1]["server_end"] - edge, 900)
        self.assertGreaterEqual(extended[-1]["server_end"], ev._epoch(late) + 7200)

    def test_live_edge_grows_to_the_next_whole_bar_only(self):
        # Coverage ends on a 15-minute boundary; the forming bar ends on the
        # timeframe's own boundary, which is later unless the two coincide.
        edge = self.built["intervals"][-1]["server_end"]
        self.assertEqual(edge % ev.QUANTUM, 0)
        for tf, span in (("5m", 300), ("15m", 900), ("1h", 3600), ("4h", 14400), ("1d", 86400)):
            extended = ev.extend_newest_interval(self.built["intervals"], now=NOW,
                                                 timeframe=tf, offset_seconds=7200)
            broker_now = ev._epoch(NOW) + 7200
            expected = broker_now - broker_now % span + span
            self.assertEqual(extended[-1]["server_end"], expected, tf)
            # Bars and coverage live on the broker clock (an epoch of the
            # broker's wall time), so the end must sit on a boundary of the
            # span itself — not on UTC's grid plus the offset.
            self.assertEqual(extended[-1]["server_end"] % span, 0, tf)
            self.assertGreater(extended[-1]["server_end"], edge, tf)
            self.assertLessEqual(extended[-1]["server_end"], edge + ev.QUANTUM + span, tf)
            self.assertTrue(extended[-1]["live_edge"])
        self.assertNotIn("live_edge", self.built["intervals"][-1])
        extended = ev.extend_newest_interval(self.built["intervals"], now=NOW,
                                             timeframe="5m", offset_seconds=7200)
        with self.assertRaises(ev.EvidenceError):
            ev.extend_newest_interval(extended, now=NOW, timeframe="5m", offset_seconds=7200)
        with self.assertRaises(ev.EvidenceError):
            ev.extend_newest_interval(self.built["intervals"], now=NOW + timedelta(hours=2),
                                      timeframe="5m", offset_seconds=7200)
        with self.assertRaises(ev.EvidenceError):
            ev.extend_newest_interval(self.built["intervals"], now=NOW, timeframe="2m",
                                      offset_seconds=7200)


class RecordTests(unittest.TestCase):
    def test_record_uses_only_valid_rows_and_counts_the_rest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "quotes-2026-10-25.csv"
            path.write_text(
                "ts_utc,bid,ask,srv_offset_s,flags\n"
                "2026-10-25 21:59:00,1,2,10800,\n"
                "2026-10-25 21:59:30,1,2,10800,STALE\n"
                "2026-10-25 22:00:00,1,2,,NOOFFSET\n"
                "2026-10-25 22:00:30,1,2,7200,\n", encoding="utf-8")
            data = ev.record([path])
        self.assertEqual(data["capture"]["observations"], 2)
        self.assertEqual(data["capture"]["files"][0]["rows_total"], 4)
        self.assertEqual(data["capture"]["files"][0]["rows_used"], 2)
        self.assertEqual([run["offset_seconds"] for run in data["runs"]], [10800, 7200])
        self.assertEqual(data["changes"][0]["gap_seconds"], 90)

    def test_record_refuses_conflicting_or_impossible_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "quotes-x.csv"
            path.write_text("ts_utc,bid,ask,srv_offset_s,flags\n"
                            "2026-10-25 22:00:00,1,2,7201,\n", encoding="utf-8")
            with self.assertRaises(ev.EvidenceError):
                ev.record([path])
            path.write_text("ts_utc,bid,ask,srv_offset_s,flags\n"
                            "2026-10-25 22:00:00,1,2,7200,\n"
                            "2026-10-25 22:00:00,1,2,10800,\n", encoding="utf-8")
            with self.assertRaises(ev.EvidenceError):
                ev.record([path])

    def test_cli_self_test_passes(self):
        self.assertEqual(ev.self_test(), 0)


class BrokerGridTests(unittest.TestCase):
    """The live edge must be found on the broker's grid, not on UTC's.

    Taken from a real probe run on the box: at 02:17:58Z with a +02:00 broker
    clock, the newest 4h bar opens at broker 04:00 and runs to 08:00. Coverage
    was computed by flooring UTC and adding the offset back, which only agrees
    with broker alignment when the offset divides the span — true for
    5m/15m/1h, false for 4h and 1d. So the 4h frame was refused for hours at a
    time with "ends beyond the proven clock coverage".
    """

    NOW = datetime(2026, 12, 7, 2, 17, 58, tzinfo=timezone.utc)

    def test_a_4h_bar_opening_at_broker_0400_is_covered_to_broker_0800(self):
        built = ev.build_intervals(EVIDENCE, now=self.NOW, server="XMGlobal-MT5 17",
                                   require_server=False)
        offset = built["current_offset_seconds"]
        self.assertEqual(offset, 7200)
        for tf, span in (("5m", 300), ("15m", 900), ("1h", 3600),
                         ("4h", 14400), ("1d", 86400)):
            intervals = ev.extend_newest_interval(
                built["intervals"], now=self.NOW, timeframe=tf, offset_seconds=offset)
            newest = (int(self.NOW.timestamp()) + offset) // span * span
            bars = [{"server_time": newest - span * i, "open": 100.0, "high": 105.0,
                     "low": 95.0, "close": 101.0, "tick_volume": 5}
                    for i in range(299, -1, -1)]
            snapshot = {"available": True, "source": "XM MT5", "symbol": "BTCUSD",
                        "tf": tf, "bars": bars,
                        "published_at": int(self.NOW.timestamp())}
            try:
                xm_btc_clock.convert_history(snapshot, intervals,
                                             now=self.NOW.timestamp())
            except xm_btc_clock.ClockError:
                # A long series still legitimately needs a trim — for 4h/1d that
                # is the bar straddling the DST switch. What must never happen is
                # the NEWEST bar falling outside coverage, which is what the old
                # UTC-aligned formula caused on this very timestamp.
                trimmed = ev.trim_to_intervals(bars, intervals, timeframe=tf)
                self.assertEqual(trimmed["bars"][-1]["server_time"], newest, tf)

    def test_offsets_that_do_not_divide_the_span_are_the_only_ones_that_break(self):
        # Pin the arithmetic, not just the outcome: for every offset on the
        # yearly cycle, broker alignment and "floor UTC then add" agree exactly
        # when offset % span == 0.
        for offset in (0, 3600, 7200, 10800):
            for span in (300, 900, 3600, 14400, 86400):
                now = int(self.NOW.timestamp())
                naive = (now - now % span) + span + offset
                broker = (now + offset - (now + offset) % span) + span
                if offset % span == 0:
                    self.assertEqual(naive, broker, (offset, span))


class RightEdgeSweepTests(unittest.TestCase):
    """No minute of the day may kill the probe, whatever the broker sends.

    The crash on the box depended on the host clock: a 4h frame reaching the trim
    for half of every day, a 1d frame for two hours of it. One hand-picked instant
    cannot find that, and neither can a test that only inspects the helpers — the
    bug was in the probe's error handling. So this drives the real `probe()` at
    steps across a day and requires it to return a report every time instead of
    raising.
    """

    def test_the_probe_returns_a_report_for_every_bar_the_broker_could_send(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import xm_btc_probe
        raised = []
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "xm-btc-history.json"
            claims = Path(tmp) / "xm-btc-clock.json"
            claims.write_text(json.dumps({"server": "XMGlobal-MT5 17"}), encoding="utf-8")
            for step in range(0, 24 * 60, 20):
                moment = datetime(2026, 12, 7, tzinfo=timezone.utc) + timedelta(minutes=step)
                stamp = int(moment.timestamp())
                frames = {}
                for tf, span in (("4h", 14400), ("1d", 86400)):
                    newest = (stamp + 7200) // span * span + span   # one bar ahead
                    frames[tf] = [{"server_time": newest - span * i, "open": 100.0,
                                   "high": 105.0, "low": 95.0, "close": 101.0,
                                   "tick_volume": 5} for i in range(300, 0, -1)]
                snapshot.write_text(json.dumps({
                    "version": 1, "source": "XM MT5", "symbol": "BTCUSD",
                    "connected": True, "published_at": stamp, "frames": frames,
                    "location": {"server": "XMGlobal-MT5 17", "path": "C:/MT5"},
                }), encoding="utf-8")
                try:
                    report = xm_btc_probe.probe(
                        ("4h", "1d"), now=moment,
                        evidence_path=EVIDENCE_PATH, convert=True,
                        history_path=snapshot, claims_path=claims,
                        quotes_path=Path(tmp) / "no-quotes.json")
                except Exception as exc:                        # noqa: BLE001
                    raised.append((moment.strftime("%H:%M"), type(exc).__name__, str(exc)[:60]))
                    continue
                self.assertIn("frames", report)
                for row in report["frames"].values():
                    # Every frame either converted or refused with a reason.
                    self.assertTrue(row["convert"].get("ok") or row["convert"].get("error"),
                                    row)
        self.assertEqual(raised, [], f"{len(raised)} instants raised: {raised[:3]}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
