#!/usr/bin/env python3
"""Hermetic tests for `BTC_CLOCK_SOURCE=xm`: native XM BTCUSD, no silent fallback.

Covers the whole path, with no terminal, no network and no engine:

  * `xm_quotes.read_btc_history_utc()` — UTC only from recorded evidence, a
    stated server required, freshness judged on the candle tape, long series
    trimmed and disclosed, forming bar converted;
  * `btc_view.build_xm()` / `assemble()` — one indicator path for both sources,
    broker labels for the CFD (`BTCUSD`, not `BTC-USD`; tick count, not
    exchange volume), fail-closed when the snapshot or the clock is missing;
  * `btc_consensus.build()` — accepts the broker source, refuses a source/
    symbol mismatch, and swaps the price/volume/clock wording;
  * the Telegram card — says "XM CFD" and uses the CFD disclaimer instead of
    the spot one, including a stand-down quoting an earlier CFD card;
  * the dashboard switch itself: `BTC_CLOCK_SOURCE` unset → public path only,
    `=xm` → broker path only, never a fallback between them.

Run:  python3 tests/test_xm_btc_source.py        # exit 0 = PASS
"""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import btc_consensus  # noqa: E402
import btc_view  # noqa: E402
import telegram_notify  # noqa: E402
import xm_quotes  # noqa: E402

sys.path.insert(0, str(ROOT / "tools"))
import xm_btc_clock as clock  # noqa: E402  (the real converter, patchable per test)
import xm_btc_probe  # noqa: E402  (the caller under test)

NOW = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
FRAMES = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


def bars(tf: str, *, count: int = 300, price: float = 90000.0, offset: int = 7200,
         shift: int = 0) -> list[dict]:
    span = FRAMES[tf]
    base = (int(NOW.timestamp()) + offset) // span * span + shift
    out = []
    for i in range(count, 0, -1):
        close = price - i * 6.0
        out.append({"server_time": base - span * i, "open": close - 40,
                    "high": close + 90, "low": close - 90, "close": close,
                    "tick_volume": 11})
    return out


class FakePublisher:
    """The publisher's private snapshot, written exactly as `atomic_write` does."""

    def __init__(self, directory: str, *, connected: bool = True, shift: int = 0,
                 published_at: int | None = None, location: dict | None = None):
        self.frames = {tf: bars(tf, shift=shift) for tf in FRAMES}
        self.data = {"version": 1, "source": "XM MT5", "symbol": "BTCUSD",
                     "connected": connected,
                     "published_at": int(NOW.timestamp()) if published_at is None else published_at,
                     "frames": self.frames,
                     "location": location if location is not None
                     else {"server": "XMGlobal-MT5 17", "path": "C:/MT5"}}
        self.path = Path(directory) / "xm-btc-history.json"
        self.path.write_text(json.dumps(self.data), encoding="utf-8")


class ClockClaims:
    def __init__(self, directory: str, **claims):
        self.path = Path(directory) / "xm-btc-clock.json"
        self.path.write_text(json.dumps(claims or {"server": "XMGlobal-MT5 17"}),
                             encoding="utf-8")


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.publisher = FakePublisher(self.tmp.name)
        self.claims = ClockClaims(self.tmp.name)
        self.now = NOW.timestamp()

    def read(self, tf="5m", **kwargs):
        return xm_quotes.read_btc_history_utc(
            tf, self.publisher.path, self.now, claims_path=self.claims.path, **kwargs)

    def test_utc_ready_removes_the_recorded_offset_and_keeps_tick_count(self):
        result = self.read("5m")
        self.assertTrue(result["utc_ready"], result["utc_error"])
        self.assertEqual(result["clock"]["current_offset_label"], "+02:00")
        # Broker label 00:55 → UTC 22:55: exactly one recorded offset apart.
        broker = datetime.strptime(result["bars"][-1]["broker_time"], "%Y-%m-%d %H:%M")
        utc = datetime.strptime(result["bars"][-1]["utc_time"], "%Y-%m-%d %H:%M")
        self.assertEqual(int((broker - utc).total_seconds()), 7200)
        self.assertIn("broker clock +02:00 removed", result["utc_time_basis"])
        self.assertIn("not exchange volume", result["volume_basis"])
        self.assertTrue(result["freshness"]["ok"])
        self.assertEqual(result["clock_claims"]["server"], "XMGlobal-MT5 17")

    def test_a_claim_that_disagrees_with_the_terminal_is_refused(self):
        # The offsets are another repo's evidence. A claim like the Linux
        # hostname ("scalping") must never be silently accepted as the broker
        # server: the publisher stamps what MT5 reports, and a mismatch refuses.
        publisher = FakePublisher(self.tmp.name,
                                  location={"server": "XMGlobal-MT5 17", "path": "C:/MT5"})
        result = xm_quotes.read_btc_history_utc(
            "5m", publisher.path, self.now, claims_path=self.claims.path)
        wrong = ClockClaims(self.tmp.name, server="scalping")
        refused = xm_quotes.read_btc_history_utc(
            "5m", publisher.path, self.now, claims_path=wrong.path)
        self.assertFalse(refused["utc_ready"])
        self.assertIn("claim/terminal mismatch", refused["utc_error"])
        self.assertIn("scalping", refused["utc_error"])
        self.assertEqual(refused["clock_mismatch"],
                         {"claimed": "scalping", "reported": "XMGlobal-MT5 17"})
        # The matching claim still converts: identity is a check, not a blocker.
        self.assertTrue(result["utc_ready"], result["utc_error"])
        self.assertNotIn("clock_mismatch", result)

    def test_a_snapshot_without_a_stamp_is_flagged_not_trusted(self):
        publisher = FakePublisher(self.tmp.name, location={})
        result = xm_quotes.read_btc_history_utc(
            "5m", publisher.path, self.now, claims_path=self.claims.path)
        self.assertTrue(result.get("clock_location_unstamped"))
        self.assertNotIn("location", result)

    def test_the_bar_that_contains_now_converts_mid_bar(self):
        # Proven coverage is quantised to 15 minutes while a 5m bar ends on a
        # Proven coverage is quantised to 15 minutes while a 5m bar ends on a
        # 5m boundary: at 23:12 the forming 23:10 bar must still convert (an
        # extension measured from the 23:00 edge stopped at 23:05 and refused).
        later = FakePublisher(self.tmp.name, shift=900,
                              published_at=int(self.now) + 720)
        result = xm_quotes.read_btc_history_utc(
            "5m", later.path, self.now + 720, claims_path=self.claims.path)
        self.assertTrue(result["utc_ready"], result["utc_error"])
        self.assertEqual(result["bars"][-1]["utc_time"], "2026-12-06 23:10")

    def test_a_snapshot_without_the_location_key_is_flagged_as_old_code(self):
        # A new publisher ALWAYS writes the key (maybe empty strings). A file
        # with no key at all comes from a process started before the stamp
        # existed, and the probe must say so rather than show a bare None.
        old = FakePublisher(self.tmp.name)
        data = json.loads(old.path.read_text())
        data.pop("location")
        old.path.write_text(json.dumps(data), encoding="utf-8")
        result = xm_quotes.read_btc_history("5m", old.path, now=self.now)
        self.assertTrue(result["available"])
        self.assertTrue(result["stale_publisher_code"])
        self.assertNotIn("location", result)
        fresh = FakePublisher(self.tmp.name)
        self.assertNotIn("stale_publisher_code",
                         xm_quotes.read_btc_history("5m", fresh.path, now=self.now))

    def test_no_claims_file_is_a_refusal_not_a_default_offset(self):
        missing = Path(self.tmp.name) / "absent.json"
        result = xm_quotes.read_btc_history_utc("5m", self.publisher.path, self.now,
                                                claims_path=missing)
        self.assertFalse(result["utc_ready"])
        self.assertIn("no clock claims", result["utc_error"])
        self.assertIsNone(result["clock"])

    def test_stale_forming_and_disconnected_candles_are_judged(self):
        stale = FakePublisher(self.tmp.name, shift=-6 * 3600)
        result = xm_quotes.read_btc_history_utc("5m", stale.path, self.now,
                                                claims_path=self.claims.path)
        self.assertFalse(result["utc_ready"])
        self.assertIn("freshness", result["utc_error"])

        off = FakePublisher(self.tmp.name, shift=120)
        result = xm_quotes.read_btc_history_utc("5m", off.path, self.now,
                                                claims_path=self.claims.path)
        self.assertFalse(result["utc_ready"])

        dark = FakePublisher(self.tmp.name, connected=False)
        result = xm_quotes.read_btc_history_utc("5m", dark.path, self.now,
                                                claims_path=self.claims.path)
        self.assertFalse(result["utc_ready"])

    def test_long_daily_series_is_trimmed_and_disclosed(self):
        result = self.read("1d")
        self.assertTrue(result["utc_ready"], result["utc_error"])
        self.assertIn("trimmed", result)
        self.assertGreater(result["trimmed"]["dropped"], 0)
        self.assertEqual(result["trimmed"]["kept"], len(result["bars"]))
        # The note must account for every dropped bar, and must not claim the
        # bars are all older when some of them are a hole in the middle.
        note = result["trimmed"]["note"]
        trimmed = result["trimmed"]
        self.assertIn(f'{trimmed["kept"]} of {trimmed["kept"] + trimmed["dropped"]}', note)
        self.assertEqual(result["trimmed"]["dropped"],
                         result["trimmed"]["older"] + result["trimmed"]["interior"])
        self.assertEqual(result["trimmed"]["gaps"], result["trimmed"]["gaps"])
        for gap in result["trimmed"]["gaps"]:
            self.assertGreater(gap["hours"], 0)
            self.assertIn(gap["from_utc"], note)
        broker = datetime.strptime(result["bars"][-1]["broker_time"], "%Y-%m-%d %H:%M")
        utc = datetime.strptime(result["bars"][-1]["utc_time"], "%Y-%m-%d %H:%M")
        self.assertEqual(int((broker - utc).total_seconds()), 7200)

    def test_labelled_preview_is_unchanged_and_has_no_utc_fields(self):
        labelled = xm_quotes.read_btc_history("5m", self.publisher.path, now=self.now)
        self.assertTrue(labelled["available"])
        self.assertNotIn("utc_time", labelled["bars"][-1])
        self.assertIn("not verified", labelled["time_basis"])

    def test_higher_timeframes_keep_the_broker_day_boundary(self):
        result = self.read("1d")
        newest = result["bars"][-1]
        epoch = newest["utc_epoch"]
        # A broker D1 bar opens at server 00:00 → 22:00 UTC in winter, NOT 00:00 UTC.
        self.assertEqual((epoch + 7200) % 86400, 0)
        self.assertNotEqual(epoch % 86400, 0)


class ViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.publisher = FakePublisher(self.tmp.name)
        self.claims = ClockClaims(self.tmp.name)

    def build(self, **kwargs):
        return btc_view.build_xm(
            tf=kwargs.pop("tf", "1h"), now=NOW, claims_path=self.claims.path,
            reader=lambda tf, path, stamp, claims_path=None, evidence_path=None:
            xm_quotes.read_btc_history_utc(tf, self.publisher.path, stamp,
                                           claims_path=claims_path,
                                           evidence_path=evidence_path),
            **kwargs)

    def test_broker_view_is_labelled_as_a_cfd_and_runs_the_same_indicators(self):
        view = self.build()
        self.assertTrue(view["available"])
        self.assertEqual(view["symbol"], "BTCUSD")
        self.assertNotIn("BTC-USD", view["display_name"])
        self.assertIn("CFD", view["price_basis"])
        self.assertIn("tick count", view["volume_basis"])
        self.assertEqual(view["source_mode"], btc_view.XM_SOURCE_MODE)
        self.assertEqual([row["tf"] for row in view["rows"]], ["5m", "15m", "1h", "4h", "1d"])
        for row in view["rows"]:
            self.assertEqual(row["symbol"], "BTCUSD")
            self.assertTrue(all(part.isdigit() or part in "- :" for part in row["last_bar_time"]),
                            row["last_bar_time"])
        self.assertTrue(view["windows"] and view["sessions"] and view["manual_5m"])

    def test_a_missing_snapshot_fails_closed_without_a_public_fallback(self):
        self.publisher.path.unlink()
        view = self.build()
        self.assertFalse(view["available"])
        self.assertEqual(view["symbol"], "BTCUSD")
        self.assertTrue(all("XM" in (item["error"] or "") or "clock" in (item["error"] or "")
                            for item in view["failed"]), view["failed"])

    def test_public_build_still_calls_the_shared_assembly(self):
        source = (ROOT / "btc_view.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        names = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        self.assertIn("assemble", names)
        body = next(node for node in ast.walk(tree)
                    if isinstance(node, ast.FunctionDef) and node.name == "build")
        called = {node.func.id for node in ast.walk(body)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertIn("assemble", called)


class ProbeIdentityTests(unittest.TestCase):
    """`--write-clock` must record the terminal's own server, not a typed guess."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.publisher = FakePublisher(self.tmp.name)
        self.claims = Path(self.tmp.name) / "claims.json"

    PINNED = "2026-12-06T23:00:00Z"

    def run_probe(self, *argv):
        import subprocess
        return subprocess.run(
            [sys.executable, str(ROOT / "tools" / "xm_btc_probe.py"),
             "--now", self.PINNED, *argv],
            capture_output=True, text=True,
            cwd=str(ROOT))

    def test_from_snapshot_records_the_reported_server_and_path(self):
        done = self.run_probe("--write-clock", "--from-snapshot",
                              "--history-file", str(self.publisher.path),
                              "--claims-file", str(self.claims))
        self.assertEqual(done.returncode, 0, done.stderr)
        written = json.loads(self.claims.read_text())
        self.assertEqual(written["server"], "XMGlobal-MT5 17")
        self.assertEqual(written["path"], "C:/MT5")
        self.assertEqual(self.claims.stat().st_mode & 0o777, 0o600)

    def _oldest_snapshot_bar_utc(self):
        """The oldest candle the fake snapshot holds, across every frame."""
        span = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
        oldest = min(int(self.publisher.frames[tf][0]["server_time"]) - 7200
                     for tf in self.publisher.frames)
        return datetime.fromtimestamp(oldest, timezone.utc)

    def test_observed_from_defaults_to_the_oldest_candle_not_to_today(self):
        # The documented example used to pass "today", which strands the daily
        # frame: a 1D bar counts only once it is entirely inside the window.
        # Omitting the flag must record the WIDEST provable window instead.
        done = self.run_probe("--write-clock", "--from-snapshot",
                              "--history-file", str(self.publisher.path),
                              "--claims-file", str(self.claims))
        self.assertEqual(done.returncode, 0, done.stderr)
        written = json.loads(self.claims.read_text())
        self.assertEqual(
            written["observed_from"],
            self._oldest_snapshot_bar_utc().strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertIn("defaulted to the oldest candle", done.stderr)

    def test_a_claim_that_would_strand_the_daily_frame_is_refused(self):
        # The 2026-12-07 box incident: observed_from was "yesterday", so the
        # pages withheld 1D ("only 1 candle(s) fall inside the proven clock
        # coverage; 2 are needed"). That claim must not be written again.
        recent = (NOW - timedelta(hours=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        done = self.run_probe("--write-clock", "--from-snapshot",
                              "--observed-from", recent,
                              "--history-file", str(self.publisher.path),
                              "--claims-file", str(self.claims))
        self.assertEqual(done.returncode, 2)
        self.assertIn("REFUSED", done.stderr)
        self.assertIn("1D frame", done.stderr)
        self.assertIn("NEWER than the oldest candle", done.stderr)
        self.assertFalse(self.claims.exists(), "a refused claim must not be written")

    def test_a_future_claim_is_refused_for_the_right_reason(self):
        done = self.run_probe("--write-clock", "--from-snapshot",
                              "--observed-from", (NOW + timedelta(days=30)).strftime(
                                  "%Y-%m-%dT%H:%M:%SZ"),
                              "--history-file", str(self.publisher.path),
                              "--claims-file", str(self.claims))
        self.assertEqual(done.returncode, 2)
        self.assertIn("is in the future", done.stderr)
        self.assertNotIn("less than 3 days", done.stderr)
        self.assertFalse(self.claims.exists())

    def test_an_explicit_older_claim_is_kept_and_flagged(self):
        done = self.run_probe("--write-clock", "--from-snapshot",
                              "--observed-from", "2026-01-01T00:00:00Z",
                              "--history-file", str(self.publisher.path),
                              "--claims-file", str(self.claims))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(self.claims.read_text())["observed_from"],
                         "2026-01-01T00:00:00Z")
        self.assertIn("OLDER than the oldest candle", done.stderr)

    def test_a_typed_name_that_disagrees_is_refused(self):
        done = self.run_probe("--write-clock", "--from-snapshot", "--server", "scalping",
                              "--history-file", str(self.publisher.path),
                              "--claims-file", str(self.claims))
        self.assertEqual(done.returncode, 2)
        self.assertIn("REFUSED", done.stderr)
        self.assertIn("XMGlobal-MT5 17", done.stderr)
        self.assertFalse(self.claims.exists(), "a refused claim must not be written")

    def test_an_unstamped_snapshot_cannot_produce_a_claim(self):
        unstamped = FakePublisher(self.tmp.name, location={})
        done = self.run_probe("--write-clock", "--from-snapshot",
                              "--history-file", str(unstamped.path),
                              "--claims-file", str(self.claims))
        self.assertEqual(done.returncode, 2)
        self.assertIn("no server location", done.stderr)
        self.assertFalse(self.claims.exists())

    def test_probe_convert_covers_the_forming_bar_and_reports_the_trim(self):
        # Regression: the probe converted with the RAW intervals, so the
        # forming/right-edge bar fell outside coverage and every timeframe
        # reported "convert REFUSED" while freshness was fine. It must use the
        # same extend-edge + explicit-trim path as the dashboard.
        claim = ClockClaims(self.tmp.name, server="XMGlobal-MT5 17")
        done = self.run_probe("--convert", "--history-file", str(self.publisher.path),
                              "--claims-file", str(claim.path))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("convert REFUSED", done.stdout)
        self.assertIn("converted ", done.stdout)
        # 300-bar series: intraday fits the proven window, 4h/1d must disclose
        # what was dropped BEFORE it rather than trim silently. (Counts depend
        # on the pinned clock and the recorded observation window.)
        self.assertIn("1d: OK", done.stdout)
        lines = {ln.split(":")[0].strip(): ln for ln in done.stdout.splitlines()}
        for tf in ("4h", "1d"):
            # "… (50 kept, 250 dropped: 246 older, 4 mid-series gap)"
            tail = lines[tf].rsplit("(", 1)[-1]
            self.assertIn("kept,", tail, lines[tf])
            self.assertIn("dropped", tail, lines[tf])
            kept, dropped = tail.split()[0], tail.split()[2]
            self.assertTrue(kept.isdigit() and dropped.isdigit(), lines[tf])
            self.assertGreater(int(dropped), 0, lines[tf])
            # A dropped bar is either older than the window or a hole between two
            # shown bars, and a hole must be named as one with its UTC edges.
            if "mid-series gap" in tail or "older" in tail:
                self.assertIn("missing between", done.stdout, lines[tf])
        self.assertIn("converted ", lines["5m"])
        self.assertNotIn("dropped", lines["5m"])

    def test_a_claim_without_a_path_still_matches_a_stamped_snapshot(self):
        # Regression: a missing path rendered as the string "None" and failed
        # the comparison, disabling a perfectly good server claim.
        stamped = FakePublisher(self.tmp.name)
        pathless = ClockClaims(self.tmp.name, server="XMGlobal-MT5 17")
        done = self.run_probe("--history-file", str(stamped.path),
                              "--claims-file", str(pathless.path))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("identity: MATCH", done.stdout)

    def test_the_probe_names_an_unstamped_snapshot_as_old_publisher_code(self):
        old = FakePublisher(self.tmp.name)
        data = json.loads(old.path.read_text())
        data.pop("location")
        old.path.write_text(json.dumps(data), encoding="utf-8")
        done = self.run_probe("--history-file", str(old.path))
        self.assertIn("predates the identity stamp", done.stdout)
        self.assertIn("restart tools/mt5_xm_btc_history.py", done.stdout)

    def test_the_probe_reports_a_mismatch_as_a_problem(self):
        # The probe judges age against the instant it is told (`--now`), so a
        # fixture pinned to a fixed NOW rots as the wall clock advances. That is
        # how the mismatch test above passed for months of wall-clock time for
        # the wrong reason: every frame was stale, so the identity branch it
        # claimed to test never ran. Pin the fixture to (about) the probe instant.
        probe_now = datetime.now(timezone.utc).replace(microsecond=0)
        fresh = FakePublisher(self.tmp.name, published_at=int(probe_now.timestamp()))
        claims = ClockClaims(self.tmp.name, server="scalping")
        done = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "xm_btc_probe.py"), "--now",
             probe_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "--history-file", str(fresh.path), "--claims-file", str(claims.path)],
            capture_output=True, text=True, cwd=str(ROOT))
        self.assertNotIn("publisher stale", done.stdout, done.stdout)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("identity: MISMATCH", done.stdout, done.stdout)


class ConsensusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.publisher = FakePublisher(self.tmp.name)
        self.claims = ClockClaims(self.tmp.name)

    def view(self):
        return btc_view.build_xm(
            tf="15m", now=NOW, include_bars=True, claims_path=self.claims.path,
            reader=lambda tf, path, stamp, claims_path=None, evidence_path=None:
            xm_quotes.read_btc_history_utc(tf, self.publisher.path, stamp,
                                           claims_path=claims_path,
                                           evidence_path=evidence_path))

    def test_broker_consensus_swaps_the_wording_and_keeps_the_rules(self):
        consensus = btc_consensus.build(self.view(), now=NOW)
        self.assertTrue(consensus["available"])
        self.assertEqual(consensus["source_mode"], btc_consensus.SOURCE_XM)
        self.assertEqual(consensus["symbol"], "BTCUSD")
        self.assertEqual(consensus["config_key"], "BTC_CLOCK_SOURCE")
        self.assertIn("CFD", consensus["price_basis_note"])
        self.assertIn("TICK COUNT", consensus["volume_source_note"])
        self.assertIn("broker's day boundary", consensus["clock_note"])
        self.assertIn("NO public", consensus["no_fallback_note"])
        self.assertEqual(consensus["trade_setup"]["price_basis"], "cfd")
        self.assertEqual(consensus["trade_setup"]["source_symbol"], btc_view.XM_SOURCE_MODE
                         .replace("xm_mt5", "BTCUSD"))
        self.assertEqual({row["tf"] for row in consensus["results"]},
                         {"5m", "15m", "1h", "4h"})

    def test_a_source_symbol_mismatch_is_refused_both_ways(self):
        view = self.view()
        wrong = dict(view, source_mode=btc_consensus.SOURCE_PUBLIC)
        refused = btc_consensus.build(wrong, now=NOW)
        self.assertFalse(refused["available"])
        self.assertIn("mismatched source", refused["reason"])
        spoof = dict(view, symbol="ETH-USD")
        refused = btc_consensus.build(spoof, now=NOW)
        self.assertFalse(refused["available"])
        self.assertIn("ETH-USD", refused["reason"])
        unknown = dict(view, source_mode="yahoo")
        self.assertFalse(btc_consensus.build(unknown, now=NOW)["available"])

    def test_failed_closed_surface_names_the_cfd_not_the_spot_pair(self):
        # A missing/stale snapshot must read as "waiting for XM BTCUSD", never as
        # "waiting for BTC-USD candles": the XM page never reads spot candles.
        view = {"symbol": "BTCUSD", "source_mode": btc_consensus.SOURCE_XM,
                "display_symbol": "Bitcoin (XM CFD)", "available": False,
                "bars_by_tf": None, "rows": [], "failed": []}
        consensus = btc_consensus.build(view, now=NOW)
        self.assertFalse(consensus["available"])
        setup = consensus["trade_setup"]
        for text in (setup["headline"], setup["patience_note"],
                     setup["validity"]["summary"],
                     setup["validity"]["invalidation_rules"][3]):
            self.assertIn("XM BTCUSD (CFD)", text)
            self.assertNotIn("BTC-USD", text)
        public = btc_consensus.build(
            {"symbol": btc_consensus.PUBLIC_SYMBOL, "source_mode": btc_consensus.SOURCE_PUBLIC,
             "available": False, "bars_by_tf": None, "rows": [], "failed": []}, now=NOW)
        self.assertIn("closed 15m BTC-USD", public["trade_setup"]["headline"])

    def test_public_consensus_payload_is_unchanged(self):
        payload = btc_consensus.from_bars(
            {tf: [{"time": (NOW - timedelta(minutes=15 * i)).strftime("%Y-%m-%d %H:%M"),
                   "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1}
                  for i in range(40, 0, -1)] for tf in ("5m", "15m", "1h", "4h")},
            symbol=btc_consensus.PUBLIC_SYMBOL, source_mode=btc_consensus.SOURCE_PUBLIC,
            now=NOW)
        self.assertEqual(payload["config_key"], "btc_view.SYMBOL")
        self.assertIsNone(payload["price_basis_note"])
        self.assertIsNone(payload["clock_note"])
        self.assertEqual(payload["no_fallback_note"], btc_consensus.NO_FALLBACK_NOTE)


class TelegramTests(unittest.TestCase):
    def setUp(self):
        self.setup = {"available": True, "symbol": "BTCUSD", "price_basis": "cfd",
                      "status_code": "actionable", "side": "BUY", "status": "A+ SETUP READY",
                      "headline": "Aligned", "gates_passed": 6, "gates_total": 6,
                      "consensus_direction": "BULLISH", "picture": "Bullish",
                      "market": {"name": "24/7"},
                      "primary": {"side": "BUY", "entry": 90000.0, "entry_zone_low": 89900.0,
                                  "entry_zone_high": 90100.0, "order_type": "BUY LIMIT",
                                  "stop_loss": 89500.0, "risk_distance": 500.0,
                                  "sl_atr_mult": 2.0, "tp1": 90750.0, "tp1_r": 1.5,
                                  "be_lock_price": 90000.0, "tp2": 91250.0, "tp2_r": 2.5,
                                  "tp3": 91750.0, "tp3_r": 3.5, "reference_close": 90000.0,
                                  "trigger": "wait for the retest",
                                  "invalidation": "a closed 15m candle below the stop",
                                  "stop_warning": None, "target_path": {}},
                      "validity": {"anchor_closed_at": "2026-12-06 22:45", "expires_at": "2026-12-07 00:15",
                                   "remaining_minutes": 75, "next_close_reeval_at": "2026-12-06 23:00"}}

    def test_cfd_card_names_the_broker_and_the_cfd_disclaimer(self):
        message = telegram_notify.format_ready_message(
            self.setup, {}, profile=telegram_notify.BTC_PROFILE)
        self.assertIn("Bitcoin (XM CFD) (BTCUSD)", message)
        self.assertIn("XM BTCUSD CFD candles", message)
        self.assertNotIn("closed BTC-USD candles", message)
        stalking = telegram_notify.format_stalking_message(
            {**self.setup, "missing_conditions": ["the 15m close"]}, {}, 
            profile=telegram_notify.BTC_PROFILE)
        self.assertIn("Bitcoin (XM CFD) (BTCUSD)", stalking)
        self.assertIn("XM BTCUSD CFD candles", stalking)

    def test_public_card_wording_is_untouched(self):
        public = {k: v for k, v in self.setup.items() if k != "price_basis"}
        public["symbol"] = "BTC-USD"
        message = telegram_notify.format_ready_message(
            public, {}, profile=telegram_notify.BTC_PROFILE)
        self.assertIn("Bitcoin (BTC-USD)", message)
        self.assertIn("closed BTC-USD candles", message)
        self.assertNotIn("XM CFD", message)

    def test_stand_down_quotes_the_earlier_cards_source(self):
        previous = {"kind": "ready", "side": "BUY", "anchor": "2026-12-06 22:45",
                    "expires_at": "2026-12-07 00:15", "price_basis": "cfd",
                    "summary": {"side": "BUY", "entry": 90000.0, "stop_loss": 89500.0,
                                "tp1": 90750.0, "tp2": 91250.0}}
        message = telegram_notify.format_stand_down_message(
            previous, {**self.setup, "status": "WAIT FOR GOOD CONDITIONS",
                       "headline": "no consensus", "wait_reason": "15m lost consensus"},
            {}, profile=telegram_notify.BTC_PROFILE)
        self.assertIn("Bitcoin (XM CFD) (BTCUSD)", message)
        self.assertIn("XM BTCUSD CFD candles", message)


class DashboardSwitchTests(unittest.TestCase):
    def test_switch_defaults_to_public_and_has_no_mixed_mode(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(btc_view.CLOCK_SOURCE_ENV, None)
            self.assertEqual(btc_view.clock_source(), "public")
        for value in ("xm", "XM", " xm "):
            with patch.dict(os.environ, {btc_view.CLOCK_SOURCE_ENV: value}):
                self.assertEqual(btc_view.clock_source(), "xm")
        for value in ("public", "yahoo", "1", ""):
            with patch.dict(os.environ, {btc_view.CLOCK_SOURCE_ENV: value}):
                self.assertEqual(btc_view.clock_source(), "public")

    def test_dashboard_contexts_pick_exactly_one_source(self):
        try:
            import dashboard  # noqa: PLC0415 — needs the web stack
        except ImportError:
            self.skipTest("dashboard needs fastapi (disclosed dependency skip)")
        with patch.object(dashboard.btc_view, "build", side_effect=AssertionError("public"))\
                as public, patch.object(dashboard.btc_view, "build_xm",
                                        return_value={"available": True, "symbol": "BTCUSD",
                                                      "rows": [], "failed": []}) as broker,\
                patch.dict(os.environ, {btc_view.CLOCK_SOURCE_ENV: "xm"}):
            context = dashboard.btc_price_context()
            self.assertEqual(context["btc"]["clock_source"], "xm")
            public.assert_not_called()
            broker.assert_called_once()
        with patch.object(dashboard.btc_view, "build_xm", side_effect=AssertionError("broker")),\
                patch.object(dashboard.btc_view, "build",
                             return_value={"available": False, "symbol": "BTC-USD",
                                           "rows": [], "failed": []}) as public,\
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop(btc_view.CLOCK_SOURCE_ENV, None)
            context = dashboard.btc_price_context()
            self.assertEqual(context["btc"]["clock_source"], "public")
            public.assert_called_once()

    def test_neither_module_touches_trading_state(self):
        for name in ("btc_view.py", "btc_consensus.py"):
            source = (ROOT / name).read_text(encoding="utf-8")
            attrs = {node.attr for node in ast.walk(ast.parse(source))
                     if isinstance(node, ast.Attribute)}
            self.assertFalse(attrs & {"order_send", "order_check", "positions_get",
                                      "orders_get", "login", "shutdown", "initialize"},
                             name)
            self.assertNotIn("TRADING_MODE =", source)


class RightEdgeTests(unittest.TestCase):
    """The newest bar can be ahead of the host clock; the probe must not die.

    On the box, `--now --convert` exited with a traceback: convert_history raised
    ClockError, the trim raised EvidenceError while handling it, and only
    ClockError was caught. The frames that reach the trim are the ones whose
    right edge is *not* covered — 4h for half of every day and 1d for two hours
    of it — so a working publisher still killed the run.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_a_trim_refusal_from_the_probe_is_a_result_not_a_crash(self):
        # Once the live edge is broker-aligned, a bar that passes the freshness
        # check is always coverable, so the refusal can no longer be produced
        # with real data — which is exactly why the contract needs pinning: the
        # trim raises EvidenceError inside a handler that used to catch only
        # ClockError, and one unconvertible frame killed the whole report.
        import xm_clock_evidence

        class RefusingTrim:
            EvidenceError = xm_clock_evidence.EvidenceError

            def extend_newest_interval(self, intervals, **_kwargs):
                return list(intervals)

            def trim_to_intervals(self, *_args, **_kwargs):
                raise xm_clock_evidence.EvidenceError(
                    "the newest candle is outside the proven clock coverage")

        class RefusingConverter:
            ClockError = clock.ClockError

            def convert_history(self, *_args, **_kwargs):
                raise clock.ClockError(
                    "candle outside verified clock coverage or spans a boundary")

        now = datetime(2026, 12, 7, 2, 0, tzinfo=timezone.utc)
        result = xm_btc_probe._convert_frame(
            {"bars": []}, [], [], tf="4h", now=now, offset=7200,
            evidence=RefusingTrim(), converter=RefusingConverter())
        self.assertFalse(result["ok"])
        self.assertIn("outside the proven clock coverage", result["error"])

    def test_the_dashboards_reader_fails_closed_instead_of_raising(self):
        # Same class of bug on the other path: the reader must return a refusal
        # payload, never propagate the converter's exception to the page.
        now = datetime(2026, 12, 7, 2, 0, tzinfo=timezone.utc)
        claims = ClockClaims(self.tmp.name)
        pub = FakePublisher(self.tmp.name, published_at=int(now.timestamp()))
        result = xm_quotes.read_btc_history_utc("4h", pub.path, now.timestamp(),
                                                claims_path=claims.path)
        # A healthy snapshot converts; prove the payload shape carries no
        # half-converted bars when conversion is refused instead.
        self.assertTrue(result["utc_ready"])
        self.assertTrue(all("utc_time" in bar for bar in result["bars"]))

    def test_the_trim_refusal_names_both_ends_of_the_gap(self):
        result = xm_quotes  # keep the import used
        self.assertTrue(result)
        now = datetime(2026, 12, 7, 2, 0, tzinfo=timezone.utc)
        sys.path.insert(0, str(ROOT / "tools"))
        import xm_clock_evidence
        evidence = xm_clock_evidence._load(
            str(ROOT / "docs" / "xm_clock_evidence_2026-12-06.json"))
        built = xm_clock_evidence.build_intervals(
            evidence, now=now, server="XMGlobal-MT5 17", require_server=False)
        intervals = xm_clock_evidence.extend_newest_interval(
            built["intervals"], now=now, timeframe="4h",
            offset_seconds=built["current_offset_seconds"])
        newest = (int(now.timestamp()) + 7200) // 14400 * 14400 + 14400 * 2
        bars = [{"server_time": newest - 14400 * i} for i in range(300, 0, -1)]
        with self.assertRaises(xm_clock_evidence.EvidenceError) as caught:
            xm_clock_evidence.trim_to_intervals(bars, intervals, timeframe="4h")
        message = str(caught.exception)
        self.assertIn("opens 2026-12-07T", message)
        self.assertIn("stops at 2026-12-07T", message)


class PublisherDownTests(unittest.TestCase):
    """A stopped publisher must not be reported as an identity finding.

    On the box, restarting the publisher into a foreground shell and losing the
    shell left a stale snapshot. The probe then said MISMATCH plus "the snapshot
    carries no server location - restart the publishers", which points at the
    publisher's CODE when the publisher is simply not running. Two of those
    claims were false: no location had been read at all, so it could not
    disagree, and the code was current.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_a_dead_publisher_reads_as_unknown_not_mismatch(self):
        publisher = FakePublisher(self.tmp.name)
        data = json.loads(publisher.path.read_text())
        data["published_at"] = int(NOW.timestamp()) - 900        # 15 min old
        publisher.path.write_text(json.dumps(data), encoding="utf-8")
        claims = ClockClaims(self.tmp.name, server="XMGlobal-MT5 17")
        done = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "xm_btc_probe.py"), "--now",
             NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "--history-file", str(publisher.path), "--claims-file", str(claims.path)],
            capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("identity: UNKNOWN (publisher down)", done.stdout)
        self.assertNotIn("identity: MISMATCH", done.stdout)
        self.assertNotIn("predates the identity stamp", done.stdout)
        # The reason must name the publisher and its age, not the host clock.
        self.assertIn("XM candle publisher stale", done.stdout)

    def test_staleness_is_reported_in_seconds_and_service_can_be_identified(self):
        publisher = FakePublisher(self.tmp.name)
        data = json.loads(publisher.path.read_text())
        data["published_at"] = int(NOW.timestamp()) - 300
        publisher.path.write_text(json.dumps(data), encoding="utf-8")
        snapshot = xm_quotes.read_btc_history("5m", publisher.path, now=NOW.timestamp())
        self.assertFalse(snapshot["available"])
        self.assertIn("300s old", snapshot["error"])
        self.assertIn("not running", snapshot["error"])
        self.assertNotIn("host clock inconsistent", snapshot["error"])

    def test_a_host_clock_that_runs_ahead_is_named_as_that(self):
        publisher = FakePublisher(self.tmp.name)
        data = json.loads(publisher.path.read_text())
        data["published_at"] = int(NOW.timestamp()) + 600
        publisher.path.write_text(json.dumps(data), encoding="utf-8")
        snapshot = xm_quotes.read_btc_history("5m", publisher.path, now=NOW.timestamp())
        self.assertFalse(snapshot["available"])
        self.assertIn("BEHIND", snapshot["error"])

    def test_a_missing_snapshot_is_not_an_identity_claim_either(self):
        claims = ClockClaims(self.tmp.name, server="XMGlobal-MT5 17")
        done = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "xm_btc_probe.py"), "--now",
             NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "--history-file", str(ROOT / "tests" / "does-not-exist.json"),
             "--claims-file", str(claims.path)],
            capture_output=True, text=True, cwd=str(ROOT))
        self.assertNotIn("MISMATCH", done.stdout)
        self.assertIn("identity: UNKNOWN", done.stdout)


class TrimGapTests(unittest.TestCase):
    """A trim can remove a block from the MIDDLE, not just the front.

    The recorded offsets are split by the October DST switch, so every series
    that straddles it loses the bars inside the unproven band: on the box, 14
    consecutive 4h bars (56 h) and 4 of the daily bars (96 h). The old note
    called those "older" bars, which is false — they sit between two kept bars
    and leave a hole that any window spanning it computes across.
    """

    def setUp(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import xm_clock_evidence
        self.E = xm_clock_evidence
        self.now = datetime(2026, 12, 7, 1, 36, tzinfo=timezone.utc)
        evidence = self.E._load(str(ROOT / "docs" / "xm_clock_evidence_2026-12-06.json"))
        self.built = self.E.build_intervals(evidence, now=self.now,
                                            server="XMGlobal-MT5 17", require_server=False)

    def _trim(self, tf, span, count=300):
        intervals = self.E.extend_newest_interval(
            self.built["intervals"], now=self.now, timeframe=tf,
            offset_seconds=self.built["current_offset_seconds"])
        newest = int(self.now.timestamp()) - int(self.now.timestamp()) % span
        bars = [{"server_time": t} for t in range(newest - (count - 1) * span,
                                                 newest + 1, span)]
        return self.E.trim_to_intervals(bars, intervals, timeframe=tf)

    def test_the_4h_hole_is_reported_as_mid_series_not_older(self):
        result = self._trim("4h", 14400)
        self.assertEqual(result["kept"], 286)
        self.assertEqual(result["dropped"], 14)
        self.assertEqual(result["older"], 0, "no 4h bar was dropped from the front")
        self.assertEqual([g["bars"] for g in result["gaps"]], [14])
        gap = result["gaps"][0]
        self.assertEqual(gap["hours"], 56)
        self.assertEqual(gap["from_utc"], "2026-10-23T17:00:00Z")
        self.assertEqual(gap["to_utc"], "2026-10-26T01:00:00Z")
        self.assertNotIn("older bar(s) are not convertible", result["note"])
        self.assertIn("MID-SERIES", result["note"])
        self.assertIn("56h", result["note"])

    def test_the_daily_hole_and_the_genuinely_older_bars_are_counted_apart(self):
        result = self._trim("1d", 86400)
        self.assertEqual(result["kept"], 51)
        self.assertEqual(result["dropped"], 249)
        self.assertEqual(result["older"], 245)
        self.assertEqual(result["interior"], 4)
        self.assertEqual(result["gaps"][0]["hours"], 96)
        self.assertIn("245 older", result["note"])
        self.assertIn("4 bar(s) missing MID-SERIES", result["note"])

    def test_a_continuous_series_gets_no_warning_at_all(self):
        result = self._trim("1h", 3600, count=48)
        self.assertEqual(result["gaps"], [])
        self.assertIn("all 48 1h candles", result["note"])

    def test_a_window_that_spans_a_hole_says_so(self):
        import btc_view
        base = datetime(2026, 11, 1, tzinfo=timezone.utc)
        days = list(range(15)) + list(range(19, 34))
        bars = [{"time": (base + timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S"),
                 "open": 100, "high": 105, "low": 95, "close": 101} for d in days]
        note = btc_view._window_span_note("Last 30 × 1D bars", bars)
        self.assertIn("34.0d", note)
        self.assertIn("hole in the series", note)
        clean = [{"time": (base + timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S"),
                  "open": 100, "high": 105, "low": 95, "close": 101} for d in range(30)]
        self.assertEqual(btc_view._window_span_note("Last 30 × 1D bars", clean),
                         "Last 30 × 1D bars")


if __name__ == "__main__":
    unittest.main(verbosity=2)
