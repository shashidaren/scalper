#!/usr/bin/env python3
"""The clock-evidence expiry must be visible without Telegram.

`BTC_CLOCK_SOURCE=xm` converts BTC prices through the broker-clock evidence in
`docs/xm_clock_evidence_*.json`. That evidence expires (14 days after its newest
observation, or at the next DST switch). The only warning was a Telegram
message — and on the box `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` are unset, so
`run_once()` returns `not_configured`, the tool exits **0** and autosync logs
nothing. The date was going to pass in silence and the BTC pages would simply go
dark.

The published learning report is committed to git every autosync tick, so the
warning is mirrored there, where it cannot be missed and needs no credentials.

Pinned here:

  * the report carries the deadline and the days left;
  * it is silent while there is comfortable time;
  * it warns inside the window and escalates inside 3 days;
  * it reports unusable/unreadable evidence as `attention`, not as "ok";
  * it asks the **real** deadline tool rather than re-deriving the rule, so the
    two can never disagree about the date;
  * a missing/garbage evidence file does not crash the report.

Hermetic: a generated repo, injected clock, no network.

Run:  python3 tests/test_learning_report_clock_evidence.py    # exit 0 = PASS
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PASSED, FAILED = [], []

# The real evidence expires 2026-12-18T21:59:30Z; these clocks bracket it.
EXPIRY = datetime(2026, 12, 18, 21, 59, 30, tzinfo=timezone.utc)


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


def build_repo(root: Path, *, evidence: dict | None = None, copy_real: bool = False):
    """A repo the report can read: two books, two plans, and clock evidence."""
    for logs in (root / "logs", root / "btc" / "logs"):
        write_json(logs / "paper_account.json", {
            "balance": 300.0, "closed": 0, "wins": 0, "losses": 0,
            "time_exits": 0, "position": None, "updated_at": "2026-12-06 11:00:00"})
        (logs / "ledger.jsonl").write_text("", encoding="utf-8")
    books = {}
    for name in ("gold", "btc"):
        books[name] = {"verdict": "ok", "engine_status_age_min": 0.2,
                       "engine_connected": True, "mode": "FORWARD_TEST",
                       "spread_gate_state": "ok", "open_positions": 0}
    write_json(root / "logs" / "heartbeat.json",
               {"as_of_utc": "2026-12-06T12:00:00Z", "books": books})
    for name in ("gold", "btc"):
        write_json(root / "plans" / f"{name}.json",
                   {"book": name, "verdict": "NO-GO", "mode_expected": "FORWARD_TEST",
                    "next": "x", "phases": [{"id": "x", "status": "blocked", "title": "X"}]})
    target = root / "docs" / "xm_clock_evidence_2026-12-06.json"
    if copy_real:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((ROOT / "docs" / "xm_clock_evidence_2026-12-06.json").read_text(),
                          encoding="utf-8")
    elif evidence is not None:
        write_json(target, evidence)
    return root


def clock_alerts(report):
    return [a for a in report["alerts"] if "clock evidence" in a.get("message", "")]


def main() -> int:
    import tempfile
    tool = load_tool()

    print("== 1. the report carries the deadline, whatever the verdict")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), copy_real=True)
        report = tool.build_report(root, datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc))
        clock = report.get("clock_evidence") or {}
        check("the report has a clock_evidence row", bool(clock), str(report.get("clock_evidence")))
        check("it names the expiry", clock.get("expires_at") == "2026-12-18T21:59:30Z", str(clock.get("expires_at")))
        check("it names the last observation",
              clock.get("last_observation") == "2026-12-04T21:59:30Z", str(clock.get("last_observation")))
        # Whole days, floored: the number is quantised so the published report
        # does not change on every tick (2026-12-07 item 8). Eleven whole days
        # remain at this clock; the deadline itself is pinned in the check above.
        check("it counts the days left", clock.get("days_left") == 11,
              str(clock.get("days_left")))
        check("the evidence file is declared as a source",
              report["sources"].get("clock_evidence") == "docs/xm_clock_evidence_2026-12-06.json",
              str(report["sources"].get("clock_evidence")))

    print("== 2. it is quiet while there is comfortable time")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), copy_real=True)
        # 8 days out: inside the age limit but outside the 7-day window. A clock
        # earlier than the evidence's own last observation would be nonsense —
        # there was nothing to expire yet — so the quiet case is chosen after it.
        report = tool.build_report(root, EXPIRY - timedelta(days=8, hours=1))
        check("8 days out is 'ok'", report["clock_evidence"]["status"] == "ok",
              report["clock_evidence"]["status"])
        check("8 days out raises no alert", not clock_alerts(report), str(clock_alerts(report)))

    print("== 3. it warns inside the window")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), copy_real=True)
        report = tool.build_report(root, EXPIRY - timedelta(days=5, hours=1))
        alerts = clock_alerts(report)
        check("5 days out is 'expiring'", report["clock_evidence"]["status"] == "expiring",
              report["clock_evidence"]["status"])
        check("5 days out raises exactly one alert", len(alerts) == 1, str(alerts))
        check("5 days out is a warning", alerts and alerts[0]["severity"] == "warning", str(alerts))
        msg = alerts[0]["message"] if alerts else ""
        check("the alert names the expiry", "2026-12-18T21:59:30Z" in msg, msg)
        check("the alert says what breaks", "BTC pages" in msg or "BTC_CLOCK_SOURCE" in msg, msg)
        check("the alert says to re-record", "re-record" in msg, msg)
        check("the alert says Telegram is not guaranteed", "Telegram" in msg, msg)

    print("== 4. it escalates inside three days")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), copy_real=True)
        report = tool.build_report(root, EXPIRY - timedelta(days=2))
        alerts = clock_alerts(report)
        check("2 days out raises one alert", len(alerts) == 1, str(alerts))
        check("2 days out escalates to attention", alerts and alerts[0]["severity"] == "attention",
              str(alerts))

    print("== 5. expired evidence is reported as attention, not as healthy")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), copy_real=True)
        report = tool.build_report(root, EXPIRY + timedelta(days=1))
        clock = report["clock_evidence"]
        alerts = clock_alerts(report)
        check("after expiry the status is 'unusable'", clock["status"] == "unusable", clock["status"])
        check("after expiry there is an alert", len(alerts) == 1, str(alerts))
        check("after expiry it is attention", alerts and alerts[0]["severity"] == "attention", str(alerts))
        check("after expiry it says the pages are dark", alerts and "dark" in alerts[0]["message"],
              alerts[0]["message"] if alerts else "")

    print("== 6. it asks the real deadline tool, it does not re-derive the rule")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), copy_real=True)
        report = tool.build_report(root, datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc))
        spec = importlib.util.spec_from_file_location(
            "deadline_tool", ROOT / "tools" / "xm_clock_deadline_telegram.py")
        deadline_tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(deadline_tool)
        direct = deadline_tool.deadline(root / "docs" / "xm_clock_evidence_2026-12-06.json",
                                        now=datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc))
        expected = direct["expires_at"].strftime("%Y-%m-%dT%H:%M:%SZ")
        check("the report's expiry equals the tool's expiry",
              report["clock_evidence"]["expires_at"] == expected,
              f"{report['clock_evidence']['expires_at']} vs {expected}")

    print("== 7. a missing or unreadable evidence file does not crash the report")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp))            # no evidence file at all
        report = tool.build_report(root, datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc))
        clock = report.get("clock_evidence") or {}
        check("a missing file still yields a row", bool(clock), str(clock))
        check("a missing file is not called healthy", clock.get("status") != "ok", str(clock.get("status")))
        check("a missing file raises attention",
              any("clock" in a["message"] and a["severity"] == "attention"
                  for a in report["alerts"]), str(report["alerts"]))
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), evidence={"schema": 1, "runs": "not-a-list"})
        report = tool.build_report(root, datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc))
        check("malformed evidence does not raise", isinstance(report, dict))
        check("malformed evidence is not called healthy",
              (report.get("clock_evidence") or {}).get("status") != "ok",
              str(report.get("clock_evidence")))

    print("== 8. the same condition has one name, so the report is stable")
    # A committed report that changes with the checkout directory would make
    # autosync commit on every run ("an unchanged report does not add a commit").
    # Two readers see the same missing file: the tool's own OSError, and this
    # module's import path. They must produce the same row.
    with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
        root_a = build_repo(Path(tmp_a))         # no evidence file
        root_b = build_repo(Path(tmp_b))         # no evidence file, other path
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        clock_a = tool.build_report(root_a, now)["clock_evidence"]
        clock_b = tool.build_report(root_b, now)["clock_evidence"]
        check("two checkouts classify it identically", clock_a == clock_b,
              f"{clock_a} vs {clock_b}")
        check("a missing file is called 'missing'", clock_a.get("problem") == "missing",
              str(clock_a.get("problem")))
        blob = json.dumps(clock_a)
        check("the row carries no absolute path", tmp_a not in blob, blob)
        check("the row carries no OSError text", "Errno" not in blob, blob)

    print("== 9. the report still promotes nothing")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp), copy_real=True)
        report = tool.build_report(root, EXPIRY - timedelta(days=2))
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
