#!/usr/bin/env python3
"""Unit tests for tools/go_live_gate.py — the fail-closed pre-live gate.

Hermetic: every scenario builds a fake checkout in a temp dir. Nothing reads
the real logs/, plans/ or configs (a bad paper day must never red-line the
deploy gate — tools/smoke_test.py contract).

Load-bearing properties:
  * a NO-GO plan verdict, a LIVE mode, a broken balance chain, a stale
    heartbeat, an under-powered cohort, or missing evidence each FAIL the gate
    (missing inputs fail closed, never crash, never pass);
  * an all-pass fixture (300-trade powered cohort + cold-OOS + demo-drill +
    separate-account evidence) is READY — and is still only "ready for the
    user decision", never an approval;
  * R maths uses each book's own CONTRACT_SIZE (gold 100, btc 1);
  * --json output parses and carries per-check statuses.

Run:  python3 tests/test_go_live_gate.py      # exit 0 = PASS
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = []
NOW = "2026-12-06T16:00:00Z"


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    RESULTS.append(bool(ok))


def load_tool():
    spec = importlib.util.spec_from_file_location(
        "go_live_gate", ROOT / "tools" / "go_live_gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GATE = load_tool()


def run_gate(root: Path, book="gold", as_json=False):
    argv = ["--root", str(root), "--now", NOW, "--book", book]
    if as_json:
        argv.append("--json")
    out = io.StringIO()
    with redirect_stdout(out):
        code = GATE.main(argv)
    return code, out.getvalue()


def ledger_rows(pairs_spec, contract_risk=10.0, start=300.0):
    """pairs_spec: list of profit amounts. Entries carry sl_dist so that
    risk_money = sl_dist * volume * contract == contract_risk (10.0):
    gold contract 100 -> sl_dist 10 at 0.01 lots; btc contract 1 -> 1000."""
    return pairs_spec


def make_book(tmp: Path, book="gold", *, verdict="GO-CANDIDATE", mode="FORWARD_TEST",
              contract=100.0, sl_dist=10.0, profits=None, heartbeat_verdict="ok",
              book_heartbeat_verdict="ok", evidence="full", break_chain_at=None,
              equity_floor="True", account_default="shared"):
    """Build a fake checkout for one book. Default fixture is ALL-PASS for
    gold: 300 trades (240 x +25.00 TP, 60 x -10.00 SL), fresh heartbeat,
    full evidence. Pass overrides to break exactly one gate at a time."""
    if profits is None:
        profits = [25.0] * 240 + [-10.0] * 60
    is_gold = book == "gold"
    book_dir = tmp if is_gold else tmp / "btc"
    logs = book_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (tmp / "plans").mkdir(parents=True, exist_ok=True)
    (tmp / "plans" / f"{book}.json").write_text(json.dumps(
        {"verdict": verdict, "verdict_reason": "fixture"}))
    cfg = tmp / ("config.py" if is_gold else "btc/config.py")
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        f'TRADING_MODE = "{mode}"\n'
        f"CONTRACT_SIZE = {contract}\n"
        f"EQUITY_FLOOR_ENABLED = {equity_floor}\n"
        f'ACCOUNT_MODE = os.getenv("ACCOUNT_MODE", "{account_default}")\n')
    # ledger + paper state with a chaining balance (unless told to break it)
    rows, bal = [], 300.0
    for i, p in enumerate(profits):
        rows.append({"event": "SIM_ENTRY", "side": "BUY", "entry": 100.0,
                     "sl_dist": sl_dist, "volume": 0.01,
                     "time": "2026-12-01 10:00:00"})
        bal += p
        shown = bal + (5.0 if break_chain_at == i else 0.0)
        rows.append({"event": "SIM_EXIT", "side": "BUY",
                     "reason": "TP" if p > 0 else "SL", "profit": p,
                     "balance_after": round(shown, 2), "time": "2026-12-01 11:00:00"})
    (logs / "ledger.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows))
    wins = sum(1 for p in profits if p > 0)
    (logs / "paper_account.json").write_text(json.dumps(
        {"balance": round(bal, 2), "position": None, "closed": len(profits),
         "wins": wins, "losses": len(profits) - wins,
         "updated_at": "2026-12-01 11:00:00"}))
    # heartbeat lives in the gold logs/ of a real checkout, both books inside
    hb_books = {book: {"verdict": book_heartbeat_verdict}}
    (tmp / "logs").mkdir(parents=True, exist_ok=True)
    (tmp / "logs" / "heartbeat.json").write_text(json.dumps(
        {"as_of_utc": NOW, "verdict": heartbeat_verdict,
         "stale_after_minutes": 10.0, "books": hb_books, "notes": []}))
    # evidence
    ev_dir = tmp / "docs" / "go_live_evidence"
    ev_dir.mkdir(parents=True, exist_ok=True)
    (tmp / "docs").mkdir(exist_ok=True)
    (tmp / "docs" / "oos_report.md").write_text("# cold oos\n")
    (tmp / "docs" / "drill_report.md").write_text("# demo drill\n")
    if evidence == "full":
        (ev_dir / f"{book}.json").write_text(json.dumps({
            "cold_oos": {"n": 150, "mean_r_ci_low": 0.05,
                         "walk_forward_positive": 4, "walk_forward_total": 4,
                         "report": "docs/oos_report.md"},
            "demo_drill": {"done": True, "trades": 20,
                           "kill_switch_drilled": True,
                           "report": "docs/drill_report.md"},
            "account": {"separate": True}}))
    elif evidence == "weak-oos":
        (ev_dir / f"{book}.json").write_text(json.dumps({
            "cold_oos": {"n": 40, "mean_r_ci_low": -0.1,
                         "walk_forward_positive": 2, "walk_forward_total": 4,
                         "report": "docs/oos_report.md"},
            "demo_drill": {"done": True, "trades": 20,
                           "kill_switch_drilled": True,
                           "report": "docs/drill_report.md"},
            "account": {"separate": True}}))
    # evidence == "none": write nothing
    return tmp


def statuses(out_json_text):
    data = json.loads(out_json_text)
    book = data["books"][0]
    return {c["id"]: c["status"] for c in book["checks"]}, book


def main() -> int:
    saved_mode = os.environ.pop("ACCOUNT_MODE", None)
    try:
        print("all-pass fixture is READY (exit 0), every check PASS")
        with tempfile.TemporaryDirectory() as td:
            make_book(Path(td))
            code, out = run_gate(Path(td), as_json=True)
            st, book = statuses(out)
            check("all-pass exit 0", code == 0, f"exit={code}")
            check("all-pass ready flag", book["ready_for_user_decision"] is True)
            check("all 9 checks PASS", all(v == "PASS" for v in st.values()),
                  str(st))
            check("cohort n=300 PF>=1.25 CI>0",
                  book["cohort"]["n"] == 300 and book["cohort"]["pf"] >= 1.25
                  and book["cohort"]["ci_low"] > 0,
                  str(book["cohort"]))

        print("each broken input fails closed, one gate at a time")
        cases = [
            ("NO-GO plan verdict", dict(verdict="NO-GO"), "plan_verdict"),
            ("LIVE mode", dict(mode="LIVE"), "mode"),
            ("broken balance chain", dict(break_chain_at=100), "data_integrity"),
            ("stale heartbeat verdict", dict(book_heartbeat_verdict="stale"),
             "engine_liveness"),
            ("no evidence file", dict(evidence="none"), "cold_oos"),
            ("weak cold OOS", dict(evidence="weak-oos"), "cold_oos"),
            ("equity floor off", dict(equity_floor="False"), "equity_floor"),
            ("under-powered cohort (CI spans 0, PF<1.25)",
             dict(profits=[10.0] * 160 + [-10.0] * 140), "forward_cohort"),
            ("too few trades (n=162 like today's gold book)",
             dict(profits=[25.0] * 120 + [-10.0] * 42), "forward_cohort"),
        ]
        for label, kw, failing in cases:
            with tempfile.TemporaryDirectory() as td:
                make_book(Path(td), **kw)
                code, out = run_gate(Path(td), as_json=True)
                st, book = statuses(out)
                check(f"{label}: exit 1 + {failing} FAIL",
                      code == 1 and st.get(failing) == "FAIL"
                      and book["ready_for_user_decision"] is False,
                      f"exit={code} {failing}={st.get(failing)}")
        # no-evidence also fails the drill (both read the same missing file)
        with tempfile.TemporaryDirectory() as td:
            make_book(Path(td), evidence="none")
            _code, out = run_gate(Path(td), as_json=True)
            st, _book = statuses(out)
            check("no evidence also fails demo_drill + separate_account",
                  st["demo_drill"] == "FAIL" and st["separate_account"] == "FAIL",
                  str(st))

        print("isolated ACCOUNT_MODE satisfies separate_account without evidence")
        with tempfile.TemporaryDirectory() as td:
            make_book(Path(td), evidence="none", account_default="isolated")
            _code, out = run_gate(Path(td), as_json=True)
            st, _book = statuses(out)
            check("isolated -> separate_account PASS", st["separate_account"] == "PASS")

        print("BTC contract size: R uses CONTRACT_SIZE=1.0 (sl_dist 1000, risk $10)")
        with tempfile.TemporaryDirectory() as td:
            make_book(Path(td), book="btc", contract=1.0, sl_dist=1000.0)
            code, out = run_gate(Path(td), book="btc", as_json=True)
            st, book = statuses(out)
            check("btc all-pass READY", code == 0 and st["forward_cohort"] == "PASS",
                  f"exit={code} meanR={book['cohort']['mean_r']}")
            check("btc meanR = +1.8 (240x2.5R, 60x-1R over 300)",
                  abs(book["cohort"]["mean_r"] - 1.8) < 1e-9,
                  str(book["cohort"]["mean_r"]))

        print("empty/missing root fails closed without crashing")
        with tempfile.TemporaryDirectory() as td:
            code, out = run_gate(Path(td), as_json=True)
            st, book = statuses(out)
            check("empty root exit 1, all FAIL", code == 1
                  and all(v == "FAIL" for v in st.values()), str(st))
            check("empty root human render works",
                  "NOT READY" in run_gate(Path(td))[1])

        print("bad --now is a usage error (exit 2), not a pass")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = GATE.main(["--root", str(ROOT), "--now", "not-a-time"])
        check("bad --now exit 2", code == 2, f"exit={code}")

        print("real checkout: gate runs and says NOT READY today (both books NO-GO)")
        out = io.StringIO()
        with redirect_stdout(out):
            code = GATE.main(["--book", "all"])
        text = out.getvalue()
        check("real repo exit 1", code == 1, f"exit={code}")
        check("real repo gold NOT READY + plan_verdict named",
              "GOLD" in text and "NOT READY" in text and "plan_verdict" in text)
        check("real repo verdict language never says APPROVED",
              "APPROVED" not in text.upper().replace("NOT APPROVED", ""))
    finally:
        if saved_mode is not None:
            os.environ["ACCOUNT_MODE"] = saved_mode

    failed = RESULTS.count(False)
    print(f"\ngo-live gate: {'ALL PASS' if not failed else 'FAILURES'} "
          f"({len(RESULTS) - failed}/{len(RESULTS)})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
