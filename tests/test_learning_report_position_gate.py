#!/usr/bin/env python3
"""The position-count check must not be suppressed by staleness.

`heartbeat.json` and `paper_account.json` disagree on whether a book holds a
position — on the box, btc published `open_positions: 1` from a 32-hour-old
snapshot while `paper_account.json` said `position: null`.

The report already had a check for that disagreement, but it was gated on
`health["verdict"] == "ok"`. That is backwards: `stale` means the heartbeat is a
*stale snapshot*, which is precisely when its position count cannot be trusted
against a live paper account. The one signal built to catch this was switched
off by the very condition that causes it.

Pinned here:

  * the disagreement is reported when the engine health is `stale`;
  * it is reported when the engine health is `unknown`;
  * it is still reported when the engine is `ok` (no regression);
  * the alert names the verdict and the heartbeat's `as_of`, so an operator can
    tell a live disagreement from a frozen one;
  * agreement stays silent in every verdict — no new noise;
  * an absent position count on either side is not reported as a disagreement.

Hermetic: a generated repo, injected clock, no network, no live files.

Run:  python3 tests/test_learning_report_position_gate.py    # exit 0 = PASS
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PASSED, FAILED = [], []


def check(name, ok, detail=""):
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""))


def load_tool():
    spec = importlib.util.spec_from_file_location(
        "learning_report", ROOT / "tools" / "learning_report.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def build_repo(root: Path, *, btc_verdict, btc_positions, btc_position_open,
               heartbeat_as_of="2026-12-06T12:00:00Z"):
    """A minimal published tree: one btc paper account + one heartbeat."""
    logs = root / "btc" / "logs"
    write_json(logs / "paper_account.json", {
        "balance": 300.0, "closed": 0, "wins": 0, "losses": 0, "time_exits": 0,
        "position": {"side": "BUY", "entry": 1.0} if btc_position_open else None,
        "updated_at": "2026-12-06 11:00:00",
    })
    (logs / "ledger.jsonl").write_text("", encoding="utf-8")
    gold_logs = root / "logs"
    write_json(gold_logs / "paper_account.json", {
        "balance": 300.0, "closed": 0, "wins": 0, "losses": 0, "time_exits": 0,
        "position": None, "updated_at": "2026-12-06 11:00:00",
    })
    (gold_logs / "ledger.jsonl").write_text("", encoding="utf-8")
    books = {
        "gold": {"verdict": "ok", "engine_status_age_min": 0.2,
                 "engine_connected": True, "mode": "FORWARD_TEST",
                 "spread_gate_state": "ok", "open_positions": 0},
    }
    btc_row = {"verdict": btc_verdict, "engine_status_age_min": 720.0,
               "engine_connected": True, "mode": "FORWARD_TEST",
               "spread_gate_state": "ok"}
    if btc_positions is not None:
        btc_row["open_positions"] = btc_positions
    books["btc"] = btc_row
    write_json(root / "logs" / "heartbeat.json",
               {"as_of_utc": heartbeat_as_of, "books": books})
    write_json(root / "plans" / "gold.json",
               {"book": "gold", "verdict": "NO-GO", "mode_expected": "FORWARD_TEST",
                "next": "g", "phases": [{"id": "g", "status": "blocked", "title": "G"}]})
    write_json(root / "plans" / "btc.json",
               {"book": "btc", "verdict": "NO-GO", "mode_expected": "FORWARD_TEST",
                "next": "b", "phases": [{"id": "b", "status": "blocked", "title": "B"}]})
    return root


def position_alerts(report, book):
    return [a for a in report["books"][book]["alerts"]
            if "position count" in a.get("message", "")]


def main() -> int:
    import tempfile
    tool = load_tool()
    now = datetime(2026, 12, 6, 13, 0, tzinfo=timezone.utc)

    print("== 1. the defect: a stale engine still reports the disagreement")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), btc_verdict="stale",
                          btc_positions=1, btc_position_open=False)
        report = tool.build_report(root, now)
        alerts = position_alerts(report, "btc")
        check("stale + disagreement is reported", len(alerts) == 1, str(report["books"]["btc"]["alerts"]))
        msg = alerts[0]["message"] if alerts else ""
        check("the alert names the verdict", "stale" in msg, msg)
        check("the alert names the snapshot time", "2026-12-06T12:00:00Z" in msg, msg)
        check("the alert carries the engine age", "720.0 min" in msg, msg)
        check("the alert says to reconcile on the host", "reconcile on the host" in msg, msg)
        check("a stale-source disagreement is not merely 'warning'",
              alerts and alerts[0]["severity"] == "attention", str(alerts))

    print("== 2. an unknown engine health reports it too")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), btc_verdict="unknown",
                          btc_positions=1, btc_position_open=False)
        alerts = position_alerts(tool.build_report(root, now), "btc")
        check("unknown + disagreement is reported", len(alerts) == 1)

    print("== 3. a fresh engine is unchanged (no regression)")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), btc_verdict="ok",
                          btc_positions=1, btc_position_open=False)
        alerts = position_alerts(tool.build_report(root, now), "btc")
        check("ok + disagreement is still reported", len(alerts) == 1)
        check("a fresh disagreement stays a warning",
              alerts and alerts[0]["severity"] == "warning", str(alerts))

    print("== 4. agreement stays silent in every verdict")
    for verdict in ("ok", "stale", "unknown"):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_repo(Path(tmp), btc_verdict=verdict,
                              btc_positions=0, btc_position_open=False)
            alerts = position_alerts(tool.build_report(root, now), "btc")
            check(f"{verdict} + agreement raises nothing", not alerts, str(alerts))

    print("== 5. one open position on both sides is agreement, not a mismatch")
    for verdict in ("ok", "stale"):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_repo(Path(tmp), btc_verdict=verdict,
                              btc_positions=1, btc_position_open=True)
            alerts = position_alerts(tool.build_report(root, now), "btc")
            check(f"{verdict} + both open raises nothing", not alerts, str(alerts))

    print("== 6. a missing count is 'unknown', never a fabricated mismatch")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), btc_verdict="stale",
                          btc_positions=None, btc_position_open=False)
        alerts = position_alerts(tool.build_report(root, now), "btc")
        check("absent open_positions raises nothing", not alerts, str(alerts))

    print("== 7. the report still says it promotes nothing")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), btc_verdict="stale",
                          btc_positions=1, btc_position_open=False)
        report = tool.build_report(root, now)
        policy = report.get("automation_policy") or {}
        check("policy is report-only", policy.get("mode") == "report-only", str(policy))
        check("no automatic promotion", policy.get("automatic_promotion") is False, str(policy))

    print()
    print(f"{len(PASSED)} passed; {len(FAILED)} failed")
    if FAILED:
        print("FAILED: " + ", ".join(FAILED))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
