#!/usr/bin/env python3
"""The published report must not change just because time passed.

`logs/learning_report.json` is rewritten by autosync every tick and committed
only when its bytes differ. Two of its numbers were derived from the wall clock
with sub-hour precision:

    "age_hours": 34.61 -> 35.11      (paper account age)
    "days_left": 11.34 -> 11.32      (broker-clock evidence)

so the file differed on **every** 15-minute tick and autosync committed every
run. Twelve consecutive `data collection` commits on 2026-12-07 were nothing but
these two numbers moving. It also broke `tests/test_autosync.sh`, whose
"an unchanged report does not add a commit" case failed roughly one run in
three depending on where the clock sat — a flaky deploy gate that rolls back
good merges.

The fix quantises both to their own reporting granularity (whole hours for the
paper age, whole days for the evidence deadline) and floors them.

Pinned here:

  * ten consecutive 15-minute ticks produce at most one change per hour, not
    one per tick;
  * the change that does happen is a real boundary crossing (34 -> 35), never a
    fraction of an hour;
  * a genuine change in the books still rewrites the report immediately;
  * both numbers keep their meaning (an age is still an age).

Run:  python3 tests/test_learning_report_determinism.py    # exit 0 = PASS
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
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


def build_repo(root: Path):
    """A published tree with a paper account that is NOT freshly written."""
    for logs in (root / "logs", root / "btc" / "logs"):
        write_json(logs / "paper_account.json", {
            "balance": 300.0, "closed": 0, "wins": 0, "losses": 0, "time_exits": 0,
            "position": None, "updated_at": "2026-12-06 04:23:00"})
        (logs / "ledger.jsonl").write_text("", encoding="utf-8")
    books = {name: {"verdict": "ok", "engine_status_age_min": 0.2,
                    "engine_connected": True, "mode": "FORWARD_TEST",
                    "spread_gate_state": "ok", "open_positions": 0}
             for name in ("gold", "btc")}
    write_json(root / "logs" / "heartbeat.json",
               {"as_of_utc": "2026-12-07T13:00:00Z", "books": books})
    for name in ("gold", "btc"):
        write_json(root / "plans" / f"{name}.json",
                   {"book": name, "verdict": "NO-GO", "mode_expected": "FORWARD_TEST",
                    "next": "x", "phases": [{"id": "x", "status": "blocked", "title": "X"}]})
    evidence = root / "docs" / "xm_clock_evidence_2026-12-06.json"
    src = ROOT / "docs" / "xm_clock_evidence_2026-12-06.json"
    if src.exists():
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return root


def main() -> int:
    tool = load_tool()
    base = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)

    print("== 1. ten 15-minute ticks do not rewrite the report ten times")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp))
        texts, ages = [], []
        for i in range(10):
            report = tool.build_report(root, base + timedelta(minutes=15 * i))
            texts.append(tool._json_text(report))
            ages.append(tuple(report["books"][b]["paper_account"]["age_hours"]
                              for b in ("gold", "btc")))
        changes = sum(1 for a, b in zip(texts, texts[1:]) if a != b)
        check("at most two changes in ten ticks", changes <= 2, f"{changes} changes")
        check("not one change per tick", changes < 9, f"{changes} changes")

    print("== 2. what changes is a real hour boundary, not a fraction")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp))
        ages = []
        for i in range(10):
            r = tool.build_report(root, base + timedelta(minutes=15 * i))
            ages.append(r["books"]["gold"]["paper_account"]["age_hours"])
        check("every reported age is a whole hour",
              all(a is None or float(a).is_integer() for a in ages), str(ages))
        steps = {round(b - a, 6) for a, b in zip(ages, ages[1:])}
        check("an age only ever steps by whole hours",
              steps <= {0.0, 1.0}, f"steps seen: {sorted(steps)}")

    print("== 3. the evidence deadline is whole days")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp))
        days = []
        for i in range(10):
            r = tool.build_report(root, base + timedelta(minutes=15 * i))
            ce = r.get("clock_evidence") or {}
            days.append(ce.get("days_left"))
        check("days_left is a whole number",
              all(d is None or float(d).is_integer() for d in days), str(days))
        steps = {round(b - a, 6) for a, b in zip(days, days[1:])
                 if a is not None and b is not None}
        check("days_left only steps by whole days",
              steps <= {0.0, -1.0}, f"steps seen: {sorted(steps)}")

    print("== 4. a real change is still published immediately")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp))
        first = tool._json_text(tool.build_report(root, base))
        # The book closes a trade: balance, closed count and mtime all move.
        write_json(root / "logs" / "paper_account.json", {
            "balance": 310.0, "closed": 1, "wins": 1, "losses": 0, "time_exits": 0,
            "position": None, "updated_at": "2026-12-07 14:00:00"})
        (root / "logs" / "ledger.jsonl").write_text(
            json.dumps({"event": "SIM_EXIT", "time": "2026-12-07 14:00:00",
                        "profit": 10.0, "balance_after": 310.0, "reason": "TP"}) + "\n",
            encoding="utf-8")
        second = tool._json_text(tool.build_report(root, base + timedelta(minutes=1)))
        check("a closed trade still rewrites the report", first != second)

    print("== 5. nothing was lost from the report")
    with tempfile.TemporaryDirectory() as tmp:
        root = build_repo(Path(tmp))
        r = tool.build_report(root, base)
        check("age_hours is still reported per book",
              all(r["books"][b]["paper_account"]["age_hours"] is not None
                  for b in ("gold", "btc")))
        check("the clock deadline is still reported",
              (r.get("clock_evidence") or {}).get("expires_at") is not None)
        check("the report is still report-only",
              (r.get("automation_policy") or {}).get("mode") == "report-only")

    print()
    print(f"{len(PASSED)} passed; {len(FAILED)} failed")
    if FAILED:
        print("FAILED: " + ", ".join(FAILED))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
