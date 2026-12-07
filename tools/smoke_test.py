#!/usr/bin/env python3
"""Deploy gate for tools/autosync.sh — the scalper's `smoke_test.py`.

Autosync reads only this script's exit code (0 = deploy, non-zero = roll back to
the pre-merge SHA), so the checks have to be:

  * **hermetic** — every test below uses a temp dir or pure arithmetic. Nothing
    reads the live `logs/`, the live config state, or the MT5 bridge. A scenario
    that goes red because the paper book had a bad day would roll back a good
    deploy;
  * **fast** — it runs while the engine is stopped, so a wedged check is an
    outage;
  * **honest about skips** — a missing optional dependency is reported as SKIP,
    but the engine-import check below is the thing that decides whether the
    environment can run the bot at all.

What it proves:
  1. every tracked `*.py` still parses;
  2. the engine's own modules import (pandas, numpy, rpyc included);
  3. the pure-logic suites pass (spread gate, risk sizer, paper guards);
  4. the BTC instance suites pass (preflight, edge screen, strategy, deploy
     service policy).

    python3 tools/smoke_test.py            # exit 0 = PASS
    python3 tools/smoke_test.py --list     # show the checks
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "venv", "mt5env", "logs", "data",
             "__pycache__", "node_modules", "quarantine"}

ENGINE_MODULES = [
    "config", "logger", "strategy", "paper", "spread_gate", "risk_sizer",
    "portfolio", "live_ledger", "live_position", "risk_guard", "mt5_bridge", "run",
    # Read-only projections behind the dashboard's SCALP, Gold Price, Gold
    # Consensus, BTC Price and Bitcoin Consensus tabs. Imported here so a
    # syntax-OK module that cannot resolve its own imports still fails the gate.
    "scalp_view", "btc_view", "gold_view", "gold_consensus", "btc_consensus",
    # Telegram transport + dedup rules behind the /gold/consensus status line
    # and tools/gold_consensus_telegram.py (stdlib-only; imports no engine).
    "telegram_notify",
]

# (label, argv-relative-to-root, modules that must be importable)
SCRIPTS = [
    ("spread gate", ["tests/test_spread_gate.py"], []),
    ("risk sizer", ["tests/test_risk_sizer.py"], []),
    ("paper guards", ["tests/test_paper_guards.py"], []),
    ("live position guards", ["tests/test_live_position_guards.py"], []),
    ("mt5 SLTP primitives", ["tests/test_mt5_bridge_sltp.py"], []),
    ("risk guard", ["tests/test_risk_guard.py"], []),
    ("repair tool", ["tests/test_repair_phantom_ledger.py"], []),
    ("check_data", ["tests/test_check_data.py"], []),
    ("heartbeat", ["tests/test_heartbeat.py"], []),
    ("ledger export", ["tests/test_ledger_export.py"], []),
    ("learning report", ["tests/test_learning_report.py"], []),
    # The position-count check used to be gated on engine health "ok", so it was
    # silent exactly when the heartbeat was a stale snapshot.
    ("learning report position gate",
     ["tests/test_learning_report_position_gate.py"], []),
    # The clock-evidence deadline used to be warned about by Telegram only; with
    # no bot token that warning was silent. It is mirrored in the published report.
    ("learning report clock evidence",
     ["tests/test_learning_report_clock_evidence.py"], []),
    # The published report must not change because time passed: two wall-clock
    # ages used to churn it every tick, which made autosync commit every run and
    # made its "unchanged report" case flake ~1 run in 3.
    ("learning report determinism",
     ["tests/test_learning_report_determinism.py"], []),
    # A hard-coded --observed-from date in an operator recipe ages into the
    # refusal within days and silently withholds the 1D frame (2026-12-07).
    ("no observed-from example", ["tests/test_no_observed_from_example.py"], []),
    # The switch-on recipe edits a live env file with sed; a sed that matches
    # nothing exits 0, and a re-install silently reverts the other switch.
    ("runbook switch recipe", ["tests/test_runbook_switch_recipe.py"], []),
    ("scalp view", ["tests/test_scalp_view.py"], []),
    ("btc view", ["tests/test_btc_view.py"], []),
    ("XM quote snapshot", ["tests/test_xm_quotes.py"], []),
    ("XM quote route", ["tests/test_xm_quote_route.py"], ["fastapi", "httpx"]),
    ("XM BTC history snapshot", ["tests/test_xm_btc_history.py"], []),
    ("XM BTC clock conversion", ["tests/test_xm_btc_clock.py"], []),
    ("XM BTC history route", ["tests/test_xm_btc_history_route.py"], ["fastapi", "httpx"]),
    # Broker-clock evidence (`tools/xm_clock_evidence.py`): the in-repo record,
    # bounded switch intervals, the unobserved band, freshness, explicit trim
    # and the one-bar live edge. Stdlib-only, pinned clock, no files of its own.
    ("XM clock evidence", ["tests/test_xm_clock_evidence.py"], []),
    # `BTC_CLOCK_SOURCE=xm` end to end (reader → btc_view → btc_consensus →
    # Telegram card) plus the dashboard switch. Stdlib-only and hermetic; the
    # one route-level check inside it is skipped when fastapi is absent.
    ("XM BTC source", ["tests/test_xm_btc_source.py"], []),
    # The switch at route level: xm mode reads only the broker snapshot, public
    # mode reads only the public feed, and neither ever falls back to the other.
    ("XM BTC source route", ["tests/test_btc_source_route.py"], ["fastapi", "httpx"]),
    # /gold is the Gold Price reference tab. Its view suite is stdlib-only and
    # fakes urllib, so a wrong symbol (the 2026-11-30 XAUUSD=X HTTP 404), a
    # lost query2 host fallback or an unlabelled public price proxy fails the
    # gate without any network access.
    ("gold view", ["tests/test_gold_view.py"], []),
    # Gold Consensus (/gold/consensus): closed-candle votes, family
    # independence, cross-timeframe comparison, fail-closed states and the
    # no-public-fallback rule. stdlib-only and clock-pinned, like the view suite.
    ("gold consensus", ["tests/test_gold_consensus.py"], []),
    # The accuracy replay in research/ is a measurement tool, not a rule. Its
    # own suite pins the arithmetic it reports (the TP1 scale-out, worst-case
    # stop-first, unfilled entries) and, importantly, that the higher
    # timeframes are cut on their CLOSE so a still-forming 15m/1h bucket can
    # never leak into a result. stdlib-only, no network, no clock.
    ("gold consensus accuracy", ["tests/test_gold_consensus_accuracy.py"], []),
    # Bitcoin Consensus (/btc/consensus): the same closed-candle vote contract
    # adapted to BTC-USD — 24/7 market gate (no session gate, no Friday
    # cutoff), 5m fast-check feed guard, BTC setup geometry and the no-fallback
    # rule against any Gold/MT5 substitution. stdlib-only and clock-pinned.
    ("btc consensus", ["tests/test_btc_consensus.py"], []),
    # Telegram notifier for the A+ setup card (telegram_notify.py +
    # tools/gold_consensus_telegram.py): .env parsing with quotes, masked
    # secrets, HTML-escaped Entry/SL/TP cards, a fake Bot API (200 / 400 parse
    # retry / 401 / 429 / network), transition + dedup rules, the one-shot
    # runner, and the viewer-only AST boundary. stdlib-only, no network.
    ("telegram notify", ["tests/test_telegram_notify.py"], []),
    # Bitcoin Telegram notifier (tools/btc_consensus_telegram.py + the
    # BTC_PROFILE half of telegram_notify.py): the 15m-anchored / 90-minute
    # card, its own dedup state file (Gold's is never read), the
    # TELEGRAM_BTC_ENABLED switch, the one-shot runner and the viewer-only AST
    # boundary. stdlib-only, no network, no feed.
    ("btc telegram notify", ["tests/test_btc_consensus_telegram.py"], []),
    # Engine liveness alerts reuse the autosync cadence and shared Bot API
    # transport; state-transition, retry, masking and viewer-only guarantees
    # are all pinned with a fake sender and local file mtimes.
    ("engine-health Telegram", ["tests/test_engine_health_telegram.py"], []),
    # Read-only /readiness, /gold and /btc routes: need the dashboard's own web
    # deps — the gate SKIPs (never fails) where fastapi/httpx are not installed.
    # A failed page must answer 500 and must not echo the traceback (it used to
    # do both: status 200 + the checkout path in the body, so a broken page
    # looked healthy to any uptime check). Hermetic: a fake builder raises.
    ("dashboard error page", ["tests/test_dashboard_error_page.py"], ["fastapi", "httpx"]),
    # A liveness probe must answer without rendering a page, must not fail on a
    # quiet market, and must not quote a broken source. Hermetic: sources patch.
    ("dashboard health", ["tests/test_dashboard_health.py"], ["fastapi", "httpx"]),
    ("readiness", ["tests/test_readiness.py"], ["fastapi", "httpx"]),
    ("gold route", ["tests/test_gold_route.py"], ["fastapi", "httpx"]),
    ("gold consensus route", ["tests/test_gold_consensus_route.py"], ["fastapi", "httpx", "rpyc"]),
    ("btc consensus route", ["tests/test_btc_consensus_route.py"], ["fastapi", "httpx", "rpyc"]),
    ("btc route", ["tests/test_btc_route.py"], ["fastapi", "httpx"]),
    # plans/gold.json + plans/btc.json are the machine-readable roadmaps behind
    # "follow execution plan <book>". A rotted plan must fail the deploy gate,
    # not surprise the next session.
    ("execution plan", ["tests/test_execution_plan.py"], []),
    # Fail-closed pre-live gate (tools/go_live_gate.py): hermetic fixtures pin
    # that a NO-GO verdict / LIVE mode / broken chain / stale heartbeat /
    # under-powered cohort / missing evidence each FAIL, and that the tool
    # never crashes or passes on missing inputs. Stdlib-only, no clock reads
    # (--now injected), no real logs/ access.
    ("go-live gate", ["tests/test_go_live_gate.py"], []),
    ("offline bridge lab preflight", ["tests/test_mt5_offline_bridge_lab.py"], []),
    ("btc preflight", ["btc/preflight_test.py"], ["pandas", "numpy"]),
    ("btc edge screen", ["btc/edge_screen_test.py"], ["pandas", "numpy"]),
    # The 2026-10-31 screen behind BTC-ORB-EU-H1 and the freeze tool that guards
    # the reserved untouched window. Both are stdlib-only and self-testing, so a
    # broken screen or a broken cutoff guard fails the deploy gate instead of a
    # research session.
    ("btc session screen", ["btc/session_screen.py", "--self-test"], []),
    ("btc freeze", ["btc/freeze.py", "--self-test"], []),
    ("btc phase2 orb", ["btc/phase2_orb.py", "--self-test"], []),
    ("btc strategy", ["btc/strategy_btc_test.py"], ["pandas", "numpy", "rpyc"]),
    ("deploy service policy", ["tests/test_deploy_services.sh"], []),
    # Skipped inside autosync's own gate: this suite runs autosync.sh, and
    # autosync runs this gate. Bounded either way, but there is no point
    # paying for eight sandboxes during a deploy.
    ("autosync", ["tests/test_autosync.sh"], []),
]

TIMEOUT = 300
# A path that cannot exist: `load_env_vars()` then leaves every switch at its
# shipped default, so the gate never depends on the host's own config.
ISOLATED_ENV_VARS_FILE = Path("/nonexistent/scalper-gate/isolated.env")


def _python_files():
    for path in sorted(ROOT.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        yield path


def check_syntax():
    bad = []
    for path in _python_files():
        try:
            # compile() only: never leaves a __pycache__ behind in a gate that
            # can run against a read-only-ish checkout.
            compile(path.read_text(errors="replace"), str(path), "exec")
        except SyntaxError as e:
            bad.append(f"{path.relative_to(ROOT)}:{e.lineno}: {e.msg}")
        except Exception as e:                       # unreadable file
            bad.append(f"{path.relative_to(ROOT)}: {e}")
    return bad


def check_imports():
    sys.path.insert(0, str(ROOT))
    bad = []
    for name in ENGINE_MODULES:
        try:
            __import__(name)
        except Exception as e:
            bad.append(f"{name}: {type(e).__name__}: {e}")
    return bad


def check_script(label, rel_argv, needs):
    missing = [m for m in needs if importlib.util.find_spec(m) is None]
    if missing:
        return "SKIP", f"missing {', '.join(missing)}"
    argv = list(rel_argv)
    if argv[0].endswith(".sh"):
        cmd = ["bash"] + [str(ROOT / argv[0])] + argv[1:]
    else:
        cmd = [sys.executable] + [str(ROOT / argv[0])] + argv[1:]
    try:
        # Hermetic gate environment. The dashboard switches (BTC/GOLD_CLOCK_SOURCE)
        # are read from /etc/scalper/xm-clock.env when a suite imports
        # `dashboard` -> `xm_quotes` -> `load_env_vars()`. On the box that file
        # has the XM feed switched ON, so route suites written for the default
        # (off) path asserted against the live path and failed — which is why
        # installing httpx on the box turned the gate red. Point the lookup at a
        # path that does not exist: the suites then test the shipped default,
        # exactly as they do on a machine with no XM configuration.
        # The live configuration is tested separately; see
        # docs/defect_checklist_2026-12-07.md (item 11).
        env = dict(os.environ)
        env["ENV_VARS_FILE"] = str(ISOLATED_ENV_VARS_FILE)
        env.pop("BTC_CLOCK_SOURCE", None)
        env.pop("GOLD_CLOCK_SOURCE", None)
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                              text=True, timeout=TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        return "FAIL", f"timed out after {TIMEOUT}s"
    if proc.returncode == 0:
        tail = (proc.stdout or "").strip().splitlines()
        return "PASS", tail[-1] if tail else ""
    tail = (proc.stderr or proc.stdout or "").strip().splitlines()
    return "FAIL", f"exit {proc.returncode}: {tail[-1] if tail else 'no output'}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list", action="store_true", help="list the checks and exit")
    args = ap.parse_args(argv)

    if args.list:
        print("syntax: every *.py parses")
        print(f"imports: {', '.join(ENGINE_MODULES)}")
        for label, rel, needs in SCRIPTS:
            print(f"script: {label} ({rel[0]}" + (f", needs {', '.join(needs)})" if needs else ")"))
        return 0

    print(f"smoke test — {ROOT}")
    results = []

    print("  syntax")
    bad = check_syntax()
    if bad:
        for b in bad[:10]:
            print(f"    [FAIL] {b}")
        results.append(("syntax", False))
    else:
        print("    [PASS] every *.py parses")
        results.append(("syntax", True))

    print("  engine imports")
    bad = check_imports()
    if bad:
        for b in bad:
            print(f"    [FAIL] {b}")
        results.append(("imports", False))
    else:
        print(f"    [PASS] {len(ENGINE_MODULES)} modules import")
        results.append(("imports", True))

    print("  suites")
    skipped_labels: list[str] = []
    for label, rel, needs in SCRIPTS:
        if label == "autosync" and os.environ.get("AUTOSYNC_SMOKE") == "1":
            print("    [SKIP] autosync — would recurse inside the autosync gate")
            skipped_labels.append(label)
            results.append((label, True))
            continue
        status, detail = check_script(label, rel, needs)
        print(f"    [{status}] {label}" + (f" — {detail}" if detail else ""))
        if status == "SKIP":
            skipped_labels.append(label)
        # A SKIP still counts as "did not fail" — hard-failing on an optional
        # dependency rolled back every merge on a box without pandas
        # (2026-12-01). What it must never do is read as *verified*: see the
        # summary, which names every suite that did not run.
        results.append((label, status != "FAIL"))

    failed = [name for name, ok in results if not ok]
    skipped = sum(1 for _, _, needs in SCRIPTS
                  if needs and any(importlib.util.find_spec(m) is None for m in needs))
    print()
    if skipped_labels:
        # The point of this line: `PASSED (52 checks, 10 skipped)` read like a
        # green board while ten route suites — including the ones covering
        # /health and the error page — had never executed on the box. Name them.
        print(f"NOT RUN (missing dependencies): {', '.join(skipped_labels)}")
    if failed:
        print(f"SMOKE TEST FAILED: {', '.join(failed)}")
        if skipped:
            print(f"({skipped} suite(s) skipped for missing optional modules)")
        return 1
    ran = len(results) - len(skipped_labels)
    if skipped_labels:
        print(f"SMOKE TEST PASSED ({len(results)} checks, but only {ran} actually ran; "
              f"{len(skipped_labels)} skipped - see NOT RUN above)")
    else:
        print(f"SMOKE TEST PASSED ({len(results)} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
