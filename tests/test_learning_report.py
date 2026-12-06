#!/usr/bin/env python3
"""Hermetic tests for the report-only paper-book review.

The tool must read published state and plans only, fail closed on inconsistent
ledger/account data, stay stable when the inputs do not change, and never write
trading configuration or select/promote a strategy.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_tool():
    spec = importlib.util.spec_from_file_location(
        "learning_report", ROOT / "tools" / "learning_report.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def write_ledger(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows),
                     encoding="utf-8")


def fake_plan(book: str, next_phase: str, status: str):
    return {
        "book": book,
        "verdict": "NO-GO",
        "mode_expected": "FORWARD_TEST",
        "next": next_phase,
        "phases": [{"id": next_phase, "status": status, "title": f"Next {book} phase"}],
    }


def make_repo(root: Path, *, gold_closed=3, gold_balance=105.0,
              gold_exits=None, heartbeat=True, gold_health="ok",
              btc_health="stale"):
    gold_logs = root / "logs"
    btc_logs = root / "btc" / "logs"
    if gold_exits is None:
        gold_exits = [
            {"event": "SIM_EXIT", "time": "2026-12-05 23:30:00", "profit": 100.0,
             "balance_after": 400.0, "reason": "TP"},
            {"event": "SIM_EXIT", "time": "2026-12-06 10:00:00", "profit": 10.0,
             "balance_after": 110.0, "reason": "TP"},
            {"event": "SIM_EXIT", "time": "2026-12-06 11:00:00", "profit": -5.0,
             "balance_after": 105.0, "reason": "SL"},
            {"event": "SIM_EXIT", "time": "2026-12-06 12:00:00", "profit": 0.0,
             "balance_after": 105.0, "reason": "BE"},
        ]
    write_json(gold_logs / "paper_account.json", {
        "balance": gold_balance, "closed": gold_closed, "wins": 1,
        "losses": 2, "time_exits": 0, "position": None,
        "updated_at": "2026-12-06 12:00:00",
    })
    write_ledger(gold_logs / "ledger.jsonl", gold_exits)
    write_json(btc_logs / "paper_account.json", {
        "balance": 300.0, "closed": 0, "wins": 0, "losses": 0,
        "time_exits": 0, "position": None, "updated_at": "2026-12-06 11:00:00",
    })
    write_ledger(btc_logs / "ledger.jsonl", [])
    (root / "plans").mkdir(parents=True, exist_ok=True)
    write_json(root / "plans" / "gold.json", fake_plan("gold", "gold-next", "blocked"))
    write_json(root / "plans" / "btc.json", fake_plan("btc", "btc-next", "parallel"))
    if heartbeat:
        write_json(root / "logs" / "heartbeat.json", {
            "as_of_utc": "2026-12-06T12:00:00Z",
            "books": {
                "gold": {
                    "verdict": gold_health, "engine_status_age_min": 0.2,
                    "engine_connected": True, "mode": "FORWARD_TEST",
                    "spread_gate_state": "ok", "open_positions": 0,
                },
                "btc": {
                    "verdict": btc_health, "engine_status_age_min": 720.0,
                    "engine_connected": True, "mode": "FORWARD_TEST",
                    "spread_gate_state": "ok", "open_positions": 1,
                },
            },
        })
    return root


class LearningReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="learning_report_")
        self.root = Path(self.tmp.name)
        self.tool = load_tool()
        self.now = datetime(2026, 12, 6, 12, 5, tzinfo=timezone.utc)
        make_repo(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_current_book_only_after_reset_and_metrics(self):
        report = self.tool.build_report(self.root, self.now)
        gold = report["books"]["gold"]
        self.assertEqual(gold["data_integrity"]["status"], "ok")
        self.assertEqual(gold["paper_account"]["closed"], 3)
        metrics = gold["performance"]
        self.assertEqual(metrics["closed"], 3)
        self.assertEqual(metrics["net_pnl"], 5.0)
        self.assertEqual(metrics["gross_profit"], 10.0)
        self.assertEqual(metrics["gross_loss"], 5.0)
        self.assertEqual(metrics["profit_factor"], 2.0)
        self.assertEqual((metrics["wins"], metrics["losses"], metrics["flat"]), (1, 1, 1))
        self.assertEqual(metrics["max_drawdown"], 5.0)
        self.assertEqual(metrics["last_exit_utc"], "2026-12-06T12:00:00Z")
        self.assertEqual(gold["utc_day"]["closed"], 3)
        self.assertEqual(gold["utc_day"]["net_pnl"], 5.0)

    def test_stale_heartbeat_is_reported_without_claiming_current_connection(self):
        report = self.tool.build_report(self.root, self.now)
        btc = report["books"]["btc"]
        self.assertEqual(btc["health"]["verdict"], "stale")
        self.assertEqual(btc["health"]["engine_status_age_min"], 720.0)
        self.assertTrue(any("verify on the MT5 host" in a["message"]
                            for a in btc["alerts"]))
        self.assertEqual(report["heartbeat_as_of_utc"], "2026-12-06T12:00:00Z")

    def test_position_count_mismatch_is_visible_when_health_is_fresh(self):
        make_repo(self.root, gold_health="ok")
        data = json.loads((self.root / "logs" / "heartbeat.json").read_text())
        data["books"]["gold"]["open_positions"] = 1
        write_json(self.root / "logs" / "heartbeat.json", data)
        report = self.tool.build_report(self.root, self.now)
        self.assertTrue(any("position count" in a["message"]
                            for a in report["books"]["gold"]["alerts"]))

    def test_balance_mismatch_fails_closed(self):
        make_repo(self.root, gold_balance=999.0)
        gold = self.tool.build_report(self.root, self.now)["books"]["gold"]
        self.assertEqual(gold["data_integrity"]["status"], "review")
        self.assertIsNone(gold["performance"])
        self.assertTrue(any("disagrees with last ledger balance" in issue
                            for issue in gold["data_integrity"]["issues"]))

    def test_closed_count_mismatch_fails_closed(self):
        make_repo(self.root, gold_closed=5)
        gold = self.tool.build_report(self.root, self.now)["books"]["gold"]
        self.assertEqual(gold["data_integrity"]["status"], "review")
        self.assertIsNone(gold["performance"])

    def test_malformed_ledger_fails_closed(self):
        with (self.root / "logs" / "ledger.jsonl").open("a") as stream:
            stream.write('{"event":"SIM_EXIT","profit":NaN}\n')
        gold = self.tool.build_report(self.root, self.now)["books"]["gold"]
        self.assertEqual(gold["data_integrity"]["status"], "review")
        self.assertIsNone(gold["performance"])

    def test_missing_heartbeat_is_unknown_not_ok(self):
        (self.root / "logs" / "heartbeat.json").unlink()
        report = self.tool.build_report(self.root, self.now)
        self.assertEqual(report["books"]["gold"]["health"]["verdict"], "unknown")
        self.assertEqual(report["books"]["btc"]["health"]["verdict"], "unknown")

    def test_zero_closed_trades_is_a_valid_zero_sample(self):
        btc = self.tool.build_report(self.root, self.now)["books"]["btc"]
        self.assertEqual(btc["data_integrity"]["status"], "ok")
        self.assertEqual(btc["performance"]["closed"], 0)
        self.assertEqual(btc["performance"]["net_pnl"], 0.0)
        self.assertIsNone(btc["performance"]["profit_factor"])

    def test_report_explicitly_remains_report_only(self):
        report = self.tool.build_report(self.root, self.now)
        policy = report["automation_policy"]
        self.assertEqual(policy["mode"], "report-only")
        self.assertFalse(policy["strategy_parameters_changed"])
        self.assertFalse(policy["orders_placed"])
        self.assertFalse(policy["automatic_promotion"])
        markdown = self.tool.render_markdown(report)
        self.assertIn("does not", markdown)
        self.assertIn("permission to trade live", markdown)
        self.assertIn("NO-GO", markdown)

    def test_rendered_money_formats_negative_values_conventionally(self):
        self.assertEqual(self.tool._fmt_money(-42.04), "-$42.04")
        self.assertEqual(self.tool._fmt_money(42.04), "$42.04")

    def test_read_only_command_does_not_create_report_artifacts(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.tool.main(["--repo", str(self.root)])
        self.assertEqual(rc, 0)
        self.assertIn("Automated paper-trading review", out.getvalue())
        self.assertFalse((self.root / "logs" / "learning_report.json").exists())
        self.assertFalse((self.root / "logs" / "learning_report.md").exists())

    def test_write_is_atomic_and_stable(self):
        report = self.tool.build_report(self.root, self.now)
        changed = self.tool.write_report(self.root, report)
        self.assertEqual(changed, (True, True))
        json_text = (self.root / "logs" / "learning_report.json").read_text()
        parsed = json.loads(json_text)
        self.assertEqual(parsed["report_date_utc"], "2026-12-06")
        self.assertFalse(any(self.root.rglob("*.tmp")))
        second = self.tool.write_report(self.root, report)
        self.assertEqual(second, (False, False))
        self.assertEqual((self.root / "logs" / "learning_report.json").read_text(), json_text)

    def test_json_cli_is_valid_and_does_not_write(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.tool.main(["--repo", str(self.root), "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["schema"], 1)
        self.assertFalse((self.root / "logs" / "learning_report.json").exists())

    def test_plan_status_is_reflected_without_advancing_it(self):
        report = self.tool.build_report(self.root, self.now)
        gold = report["books"]["gold"]["plan"]
        btc = report["books"]["btc"]["plan"]
        self.assertEqual((gold["verdict"], gold["next_phase_status"]), ("NO-GO", "blocked"))
        self.assertEqual((btc["verdict"], btc["next_phase_status"]), ("NO-GO", "parallel"))
        self.assertEqual(json.loads((self.root / "plans" / "gold.json").read_text())["next"],
                         "gold-next")


if __name__ == "__main__":
    unittest.main(verbosity=2)
