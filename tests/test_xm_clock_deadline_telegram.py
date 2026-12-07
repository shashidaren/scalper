#!/usr/bin/env python3
"""Tests for the XM clock-deadline notifier; no network, no terminal.

What is pinned:

  * the predicted deadline is found by the SAME builder the reader uses, so it
    cannot drift from the refusal the pages will actually hit;
  * the warning fires once per band, does not repeat every 15 minutes, and a
    re-recorded evidence file starts a fresh band set instead of re-alerting;
  * an already-unusable evidence file alerts once and says why;
  * nothing is sent when the switch turns it off or credentials are absent;
  * the tool reads only the evidence JSON — no market data, no trading config,
    no account/order/session call.

Run:  python3 tests/test_xm_clock_deadline_telegram.py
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
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

import xm_clock_deadline_telegram as notifier  # noqa: E402

EVIDENCE = ROOT / "docs" / "xm_clock_evidence_2026-12-06.json"
SENDER_CFG = {"configured": True, "clock_alerts_enabled": True,
              "token_masked": "1234…", "chat_masked": "…5678"}


class Recorder:
    def __init__(self, ok: bool = True):
        self.messages: list[str] = []
        self.ok = ok

    def __call__(self, text: str) -> dict:
        self.messages.append(text)
        return {"ok": self.ok, "description": "ok" if self.ok else "rejected"}


class DeadlineTests(unittest.TestCase):
    def test_the_deadline_is_what_the_reader_will_actually_refuse_on(self):
        info = notifier.deadline(EVIDENCE, now=datetime(2026, 12, 7, tzinfo=timezone.utc))
        self.assertTrue(info["ok"], info)
        self.assertEqual(info["expires_at"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "2026-12-18T21:59:30Z")
        self.assertEqual(info["stated_rule"], "Europe/Athens")
        # ...and the reason quoted is the reader's own, not a re-worded copy.
        self.assertIn("newest observation", info["reason_after"])
        self.assertIn("re-record the evidence", info["reason_after"])

    def test_a_fresh_evidence_file_moves_the_deadline(self):
        data = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        data["runs"][-1]["last_observation_utc"] = "2026-12-20T00:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "evidence.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            info = notifier.deadline(path, now=datetime(2027, 1, 2, tzinfo=timezone.utc))
        self.assertTrue(info["ok"], info)
        self.assertEqual(info["expires_at"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "2027-01-03T00:00:00Z")
        self.assertIn("14 days", info["reason_after"])

        # Recorded today, the 14-day limit moves with it — the deadline is not a
        # constant, it is a property of the file.
        with tempfile.TemporaryDirectory() as tmp:
            data["runs"][-1]["last_observation_utc"] = "2027-01-02T00:00:00Z"
            path = Path(tmp) / "evidence.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            info = notifier.deadline(path, now=datetime(2027, 1, 2, tzinfo=timezone.utc))
        self.assertTrue(info["ok"], info)
        self.assertEqual(info["expires_at"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "2027-01-16T00:00:00Z")

    def test_the_earlier_of_the_age_and_the_switch_is_the_deadline(self):
        # 2027-03-28 01:00Z is the next +02:00 -> +03:00 switch on the stated
        # rule. Evidence recorded 2027-03-20 is still young on 27 March, so the
        # deadline must be the switch, not the 14 days that would allow April.
        data = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        data["runs"][-1]["last_observation_utc"] = "2027-03-20T00:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "evidence.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            info = notifier.deadline(path, now=datetime(2027, 3, 22, tzinfo=timezone.utc))
        self.assertTrue(info["ok"], info)
        self.assertTrue(info["expires_at"].strftime("%Y-%m-%d").startswith("2027-03-2"),
                        info["expires_at"])
        self.assertIn("changed offset", info["reason_after"])


class BandTests(unittest.TestCase):
    def test_bands_are_the_smallest_crossed_threshold(self):
        self.assertIsNone(notifier.band_for(30.0))
        self.assertIsNone(notifier.band_for(7.01))
        self.assertEqual(notifier.band_for(7.0), 7)
        self.assertEqual(notifier.band_for(4.9), 7)    # 3 is still ahead of us
        self.assertEqual(notifier.band_for(2.9), 3)
        self.assertEqual(notifier.band_for(0.9), 1)
        self.assertEqual(notifier.band_for(2.0), 3)
        self.assertEqual(notifier.band_for(0.5), 1)
        self.assertEqual(notifier.band_for(0.0), 0)
        self.assertEqual(notifier.band_for(-3.0), 0)   # expired still reports once


class RunOnceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state.json"

    def run_at(self, when: datetime, *, sender=None, dry_run=False):
        return notifier.run_once(cfg=SENDER_CFG, state_path=self.state, dry_run=dry_run,
                                 evidence_path=EVIDENCE, now=when, sender=sender)

    def test_it_stays_quiet_until_a_band_is_crossed(self):
        recorder = Recorder()
        quiet = self.run_at(datetime(2026, 12, 7, tzinfo=timezone.utc), sender=recorder)
        self.assertEqual(quiet["action"], "skip")
        self.assertEqual(recorder.messages, [])
        self.assertFalse(self.state.exists())

    def test_one_message_per_band_and_no_repeat_every_quarter_hour(self):
        recorder = Recorder()
        first = self.run_at(datetime(2026, 12, 12, tzinfo=timezone.utc), sender=recorder)
        self.assertEqual(first["action"], "send")
        self.assertEqual(first["band"], 7)
        self.assertEqual(len(recorder.messages), 1)
        self.assertIn("expires in", recorder.messages[0])
        # the same tick, twenty minutes later, and hours later: still one message
        for hours in (0.3, 6, 40):
            again = self.run_at(datetime(2026, 12, 12, tzinfo=timezone.utc)
                                + timedelta(hours=hours), sender=recorder)
            self.assertEqual(again["action"], "skip", again)
        self.assertEqual(len(recorder.messages), 1)
        # the next band does speak
        later = self.run_at(datetime(2026, 12, 16, tzinfo=timezone.utc), sender=recorder)
        self.assertEqual((later["action"], later["band"]), ("send", 3))
        self.assertEqual(len(recorder.messages), 2)

    def test_a_failed_send_is_retried_rather_than_recorded_as_sent(self):
        recorder = Recorder(ok=False)
        failed = self.run_at(datetime(2026, 12, 12, tzinfo=timezone.utc), sender=recorder)
        self.assertFalse(failed["sent"])
        self.assertFalse(self.state.exists(), "a rejected send must not burn the band")
        recorder.ok = True
        retried = self.run_at(datetime(2026, 12, 12, 1, tzinfo=timezone.utc), sender=recorder)
        self.assertTrue(retried["sent"])
        self.assertTrue(self.state.exists())

    def test_a_re_recorded_file_starts_a_new_band_set(self):
        recorder = Recorder()
        self.run_at(datetime(2026, 12, 12, tzinfo=timezone.utc), sender=recorder)
        self.assertEqual(len(recorder.messages), 1)
        fresh = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        fresh["runs"][-1]["last_observation_utc"] = "2026-12-24T00:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "evidence.json"
            path.write_text(json.dumps(fresh), encoding="utf-8")
            result = notifier.run_once(cfg=SENDER_CFG, state_path=self.state,
                                       evidence_path=path,
                                       now=datetime(2027, 1, 5, tzinfo=timezone.utc),
                                       sender=recorder)
        # New expiry date => a new band set => it speaks again, once.
        self.assertEqual(result["action"], "send")
        self.assertEqual(result["band"], 3)          # 2 days left in the NEW file
        self.assertEqual(len(recorder.messages), 2)

    def test_expired_evidence_alerts_once_and_says_the_pages_are_dark(self):
        recorder = Recorder()
        result = self.run_at(datetime(2026, 12, 25, tzinfo=timezone.utc), sender=recorder)
        self.assertEqual((result["action"], result["band"]), ("send", "broken"))
        self.assertEqual(result["key"][:7], "broken|")
        # The refusal text carries the evidence's AGE, so a key built from it
        # would re-alert every single day. One alert per evidence file.
        for day in (26, 27, 40, 90):
            again = self.run_at(datetime(2026, 12, day, tzinfo=timezone.utc)
                                if day < 28 else
                                datetime(2027, 1, day % 28 + 1, tzinfo=timezone.utc),
                                sender=recorder)
            self.assertEqual(again["action"], "skip", (day, again))
        self.assertEqual(len(recorder.messages), 1)
        self.assertIn("not usable", recorder.messages[0])
        again = self.run_at(datetime(2026, 12, 26, tzinfo=timezone.utc), sender=recorder)
        self.assertEqual(again["action"], "skip")
        self.assertEqual(len(recorder.messages), 1)

    def test_the_switch_and_missing_credentials_are_both_quiet(self):
        recorder = Recorder()
        off = notifier.run_once(cfg={**SENDER_CFG, "clock_alerts_enabled": False},
                                state_path=self.state, evidence_path=EVIDENCE,
                                now=datetime(2026, 12, 25, tzinfo=timezone.utc),
                                sender=recorder)
        self.assertEqual(off["action"], "skip")
        unset = notifier.run_once(cfg={"configured": False},
                                  state_path=self.state, evidence_path=EVIDENCE,
                                  now=datetime(2026, 12, 25, tzinfo=timezone.utc),
                                  sender=recorder)
        self.assertEqual(unset["action"], "not_configured")
        self.assertEqual(recorder.messages, [])

    def test_a_dry_run_sends_nothing_and_writes_nothing(self):
        recorder = Recorder()
        result = self.run_at(datetime(2026, 12, 25, tzinfo=timezone.utc),
                             sender=recorder, dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertEqual(recorder.messages, [])
        self.assertFalse(self.state.exists())

    def test_the_message_says_what_breaks_and_how_to_fix_it(self):
        recorder = Recorder()
        self.run_at(datetime(2026, 12, 12, tzinfo=timezone.utc), sender=recorder)
        text = recorder.messages[0]
        for phrase in ("BOTH dashboards", "go dark", "xm_clock_evidence.py record",
                       "BTC_CLOCK_SOURCE=xm", "--status"):
            self.assertIn(phrase, text)


class SurfaceTests(unittest.TestCase):
    """Read-only shape: this tool must not reach market data or the engine."""

    def test_it_imports_no_trading_module_and_calls_nothing_dangerous(self):
        import ast
        source = (ROOT / "tools" / "xm_clock_deadline_telegram.py").read_text()
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for forbidden in ("MetaTrader5", "rpyc", "config", "portfolio", "strategy"):
            self.assertNotIn(forbidden, imported)
        attrs = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        self.assertFalse(attrs & {"order_send", "order_check", "positions_get",
                                  "login", "initialize", "shutdown"})
        self.assertNotIn("TRADING_MODE =", source)

    def test_both_files_exist_where_autosync_expects_them(self):
        self.assertTrue((ROOT / "tools" / "xm_clock_deadline_telegram.py").is_file())
        # autosync only runs it if the file is present, so the name is the contract
        hook = (ROOT / "tools" / "autosync.sh").read_text()
        self.assertIn("tools/xm_clock_deadline_telegram.py", hook)


if __name__ == "__main__":
    unittest.main(verbosity=2)
