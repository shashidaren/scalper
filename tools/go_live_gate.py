#!/usr/bin/env python3
"""Fail-closed go-live gate — the single pre-live checklist for both books.

Purpose (2026-12-06 expert-scalper charter, docs/expert_scalper_charter_2026-12-06.md):
one read-only command that answers "is this book ready for the USER's go-live
decision?" — never "approved". Passing this gate is necessary, not sufficient:
the flip itself still needs the user's signed decision recorded in STATUS.md
(AGENTS.md: nothing here auto-approves, promotes, or claims readiness).

    python3 tools/go_live_gate.py                 # both books, human output
    python3 tools/go_live_gate.py --book gold
    python3 tools/go_live_gate.py --book btc --json
    python3 tools/go_live_gate.py --root DIR --now 2026-12-06T16:00:00Z   # tests

Exit code: 0 = READY FOR USER DECISION (every check PASS), 1 = NOT READY.

The checks are the §6 gate from docs/live_readiness_review_2026-10-23.md plus
the hard rules in plans/*.json, evaluated against files already in the repo:

  1. plan_verdict     plans/<book>.json verdict is not NO-GO
  2. mode             TRADING_MODE is still FORWARD_TEST (a LIVE book is
                      reported as already-live, which fails this pre-live gate)
  3. data_integrity   current-book balance chain in the ledger is intact and
                      agrees with paper_account.json (tools/check_data.py rules)
  4. engine_liveness  published heartbeat is fresh and says ok for this book
  5. forward_cohort   current-book paper cohort: n >= 300 AND bootstrap 95%
                      mean-R CI above zero AND PF >= 1.25 (§6.2 + the
                      BREAKOUT-B gate numbers in plans/gold.json). Raw closed
                      count alone never passes: the CI must exclude zero.
  6. cold_oos         docs/go_live_evidence/<book>.json cold_oos block:
                      n >= 100, mean-R CI low > 0, >= 4/4 walk-forward folds
                      positive, report file present (§6.1)
  7. demo_drill       evidence demo_drill block: >= 20 demo trades, kill
                      switch drilled, report file present (§6.3/§6.4)
  8. separate_account isolated ACCOUNT_MODE or evidence account.separate=true
                      (plans/*.json: never LIVE on the shared XM account first)
  9. equity_floor     EQUITY_FLOOR_ENABLED on (or absent = risk_guard default
                      True; explicit False fails)

Evidence file template: docs/go_live_evidence/TEMPLATE.json. The gate reads
only gold.json / btc.json there; the template itself is never evidence.

Read-only and stdlib-only (the two configs cannot be imported together, so
config values are parsed textually — same approach as tools/execution_plan.py).
Missing or broken inputs FAIL CLOSED: they produce FAIL checks, not crashes
and never a pass. No file is written, no order is touched, TRADING_MODE is
never changed by this tool.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT_DEFAULT = Path(__file__).resolve().parent.parent

BOOKS = {
    "gold": {"plan": "plans/gold.json", "config": "config.py", "logs": "logs"},
    "btc": {"plan": "plans/btc.json", "config": "btc/config.py", "logs": "btc/logs"},
}

# §6 gate numbers (docs/live_readiness_review_2026-10-23.md) — cited, not tuned.
COHORT_MIN_N = 300          # §6.2 "~300+ paper trades ... or CI excludes zero"
COHORT_MIN_PF = 1.25        # plans/gold.json BREAKOUT-B gate (PF >= 1.25)
OOS_MIN_N = 100             # §6.1 "n >= 100"
OOS_MIN_WF_FOLDS = 4        # §6.1 "4/4 walk-forward quarters positive"
DRILL_MIN_TRADES = 20       # §6.3 "20 trades at 0.01 lots"
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20261206   # fixed: the gate must be reproducible run-to-run


# --------------------------------------------------------------------------
# small helpers (fail-closed: anything unreadable becomes None/FAIL upstream)
# --------------------------------------------------------------------------

def _load_json(path: Path):
    try:
        return json.loads(path.read_text(errors="replace"))
    except Exception:
        return None


def _finite(x) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _config_text(root: Path, book: str) -> str:
    try:
        return (root / BOOKS[book]["config"]).read_text(errors="replace")
    except Exception:
        return ""


def _config_value(text: str, pattern: str):
    m = re.search(pattern, text, flags=re.MULTILINE)
    return m.group(1) if m else None


def _account_mode(text: str) -> str:
    env = os.getenv("ACCOUNT_MODE", "").strip().lower()
    if env in ("shared", "isolated"):
        return env
    m = re.search(r'getenv\(\s*"ACCOUNT_MODE"\s*,\s*"([^"]*)"', text)
    mode = (m.group(1) if m else "shared").strip().lower()
    return mode if mode in ("shared", "isolated") else "shared"


def _parse_ts(value):
    """ISO8601 (with Z) or 'YYYY-MM-DD HH:MM:SS' -> aware datetime | None."""
    if not value or not isinstance(value, str):
        return None
    txt = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        try:
            dt = datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _read_ledger_pairs(logs: Path):
    """(entry, exit) pairs in file order. Unpaired entries are dropped."""
    path = logs / "ledger.jsonl"
    if not path.exists():
        return []
    pairs, pending = [], None
    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("event") == "SIM_ENTRY":
            pending = row
        elif row.get("event") == "SIM_EXIT" and pending is not None:
            pairs.append((pending, row))
            pending = None
    return pairs


def _bootstrap_mean_ci(values, resamples=BOOTSTRAP_RESAMPLES, seed=BOOTSTRAP_SEED):
    """Deterministic bootstrap 95% CI for the mean. Returns (lo, hi)."""
    if not values:
        return (None, None)
    rng = random.Random(seed)
    n = len(values)
    means = []
    for _ in range(resamples):
        means.append(sum(values[rng.randrange(n)] for _ in range(n)) / n)
    means.sort()
    lo = means[int(0.025 * len(means))]
    hi = means[min(len(means) - 1, int(0.975 * len(means)))]
    return (lo, hi)


def _check(cid, ok, detail):
    return {"id": cid, "status": "PASS" if ok else "FAIL", "detail": detail}


# --------------------------------------------------------------------------
# per-check evaluations
# --------------------------------------------------------------------------

def _check_plan(root: Path, book: str):
    data = _load_json(root / BOOKS[book]["plan"])
    if not isinstance(data, dict) or "verdict" not in data:
        return _check("plan_verdict", False,
                      f"{BOOKS[book]['plan']} missing/unreadable/no verdict (fail-closed)")
    verdict = str(data.get("verdict", ""))
    if "NO-GO" in verdict.upper():
        return _check("plan_verdict", False,
                      f"plans verdict is {verdict!r} — {str(data.get('verdict_reason', ''))[:160]}")
    return _check("plan_verdict", True, f"plans verdict is {verdict!r} (no NO-GO)")


def _check_mode(text: str):
    mode = _config_value(text, r'^\s*TRADING_MODE\s*=\s*["\']([^"\']+)["\']')
    if mode is None:
        return _check("mode", False, "TRADING_MODE not found in config (fail-closed)")
    if mode == "FORWARD_TEST":
        return _check("mode", True, "TRADING_MODE=FORWARD_TEST (pre-live gate)")
    if mode == "LIVE":
        return _check("mode", False,
                      "TRADING_MODE=LIVE — book is already live; this gate is pre-live only")
    return _check("mode", False, f"TRADING_MODE={mode!r} is neither FORWARD_TEST nor LIVE")


def _current_book(root: Path, book: str):
    """(pairs_current, paper_state, problems) — current book = last `closed` exits."""
    logs = root / BOOKS[book]["logs"]
    paper = _load_json(logs / "paper_account.json")
    pairs = _read_ledger_pairs(logs)
    problems = []
    if not isinstance(paper, dict):
        return [], None, ["paper_account.json missing/unreadable"]
    closed = paper.get("closed")
    if not isinstance(closed, int) or closed < 0:
        return [], paper, [f"paper_account.closed={closed!r} is not a non-negative int"]
    if closed > len(pairs):
        problems.append(f"paper closed={closed} but ledger has only {len(pairs)} paired exits")
        return [], paper, problems
    return (pairs[-closed:] if closed else []), paper, problems


def _check_integrity(pairs, paper):
    if paper is None:
        return _check("data_integrity", False, "paper_account.json missing/unreadable")
    if not _finite(paper.get("balance")):
        return _check("data_integrity", False, f"paper balance={paper.get('balance')!r} not finite")
    prev = None
    for i, (_en, ex) in enumerate(pairs):
        if not _finite(ex.get("profit")) or not _finite(ex.get("balance_after")):
            return _check("data_integrity", False, f"exit #{i} has non-finite profit/balance_after")
        if prev is not None and abs((prev + float(ex["profit"])) - float(ex["balance_after"])) > 0.011:
            return _check("data_integrity", False,
                          f"balance chain breaks at current-book exit #{i}: "
                          f"{prev:.2f} + {float(ex['profit']):.2f} != {float(ex['balance_after']):.2f}")
        prev = float(ex["balance_after"])
    if pairs and abs(prev - float(paper["balance"])) > 0.011:
        return _check("data_integrity", False,
                      f"ledger final balance {prev:.2f} != paper balance {float(paper['balance']):.2f}")
    return _check("data_integrity", True,
                  f"current-book chain intact over {len(pairs)} exits, balance "
                  f"{float(paper['balance']):.2f} agrees paper<->ledger")


def _check_liveness(root: Path, book: str, now: datetime):
    hb = _load_json(root / "logs" / "heartbeat.json")
    if not isinstance(hb, dict):
        return _check("engine_liveness", False,
                      "logs/heartbeat.json missing/unreadable — liveness unknown (fail-closed)")
    as_of = _parse_ts(hb.get("as_of_utc"))
    stale_after = hb.get("stale_after_minutes")
    books = hb.get("books") if isinstance(hb.get("books"), dict) else {}
    mine = books.get(book) if isinstance(books.get(book), dict) else {}
    if as_of is None or not _finite(stale_after):
        return _check("engine_liveness", False, "heartbeat has no usable as_of_utc/stale_after_minutes")
    age_min = (now - as_of).total_seconds() / 60.0
    notes = "; ".join(str(n) for n in (hb.get("notes") or []))
    if hb.get("verdict") != "ok" or mine.get("verdict") != "ok":
        return _check("engine_liveness", False,
                      f"heartbeat verdict={hb.get('verdict')!r} book verdict={mine.get('verdict')!r} "
                      f"(as_of {hb.get('as_of_utc')}, age {age_min:.1f} min){'; ' + notes[:160] if notes else ''}")
    if age_min < 0 or age_min > float(stale_after):
        return _check("engine_liveness", False,
                      f"heartbeat age {age_min:.1f} min outside [0, {float(stale_after):.1f}] stale limit")
    return _check("engine_liveness", True,
                  f"heartbeat ok, age {age_min:.1f} min <= {float(stale_after):.1f} min stale limit")


def _cohort_stats(pairs, contract):
    profits = [float(ex["profit"]) for _en, ex in pairs if _finite(ex.get("profit"))]
    gross_win = sum(p for p in profits if p > 0)
    gross_loss = -sum(p for p in profits if p < 0)
    pf = (gross_win / gross_loss) if gross_loss > 0 else float("inf")
    rs = []
    for en, ex in pairs:
        try:
            risk = float(en["sl_dist"]) * float(en.get("volume", 0.01)) * contract
        except (KeyError, TypeError, ValueError):
            continue
        if risk > 0 and _finite(ex.get("profit")):
            rs.append(float(ex["profit"]) / risk)
    mean_r = (sum(rs) / len(rs)) if rs else None
    lo, hi = _bootstrap_mean_ci(rs) if rs else (None, None)
    return {"n": len(pairs), "n_r": len(rs), "net": sum(profits), "pf": pf,
            "mean_r": mean_r, "ci_low": lo, "ci_high": hi}


def _check_cohort(pairs, text):
    raw = _config_value(text, r"^\s*CONTRACT_SIZE\s*=\s*([0-9.]+)")
    if raw is None:
        return _check("forward_cohort", False, "CONTRACT_SIZE not found in config (fail-closed)"), None
    stats = _cohort_stats(pairs, float(raw))
    pf_txt = "inf" if math.isinf(stats["pf"]) else f"{stats['pf']:.3f}"
    if stats["mean_r"] is None:
        return _check("forward_cohort", False,
                      f"no usable R values in current book (n={stats['n']})"), stats
    detail = (f"current book n={stats['n']} net={stats['net']:+.2f} PF={pf_txt} "
              f"meanR={stats['mean_r']:+.4f} bootstrap95%=[{stats['ci_low']:+.3f}, {stats['ci_high']:+.3f}] "
              f"(gate: n>={COHORT_MIN_N}, CI low>0, PF>={COHORT_MIN_PF})")
    ok = (stats["n"] >= COHORT_MIN_N and stats["ci_low"] is not None
          and stats["ci_low"] > 0 and stats["pf"] >= COHORT_MIN_PF)
    return _check("forward_cohort", ok, detail), stats


def _evidence(root: Path, book: str):
    return _load_json(root / "docs" / "go_live_evidence" / f"{book}.json")


def _report_exists(root: Path, rel) -> bool:
    if not rel or not isinstance(rel, str):
        return False
    return (root / rel).exists()


def _check_cold_oos(root: Path, book: str, ev):
    if not isinstance(ev, dict):
        return _check("cold_oos", False,
                      f"docs/go_live_evidence/{book}.json missing — no cold-OOS evidence on file (fail-closed)")
    oos = ev.get("cold_oos") if isinstance(ev.get("cold_oos"), dict) else {}
    problems = []
    if not (isinstance(oos.get("n"), int) and oos["n"] >= OOS_MIN_N):
        problems.append(f"n={oos.get('n')!r} < {OOS_MIN_N}")
    if not (_finite(oos.get("mean_r_ci_low")) and float(oos["mean_r_ci_low"]) > 0):
        problems.append(f"mean_r_ci_low={oos.get('mean_r_ci_low')!r} not > 0")
    pos, tot = oos.get("walk_forward_positive"), oos.get("walk_forward_total")
    if not (isinstance(pos, int) and isinstance(tot, int) and tot >= OOS_MIN_WF_FOLDS and pos == tot):
        problems.append(f"walk-forward {pos!r}/{tot!r} is not >= {OOS_MIN_WF_FOLDS}/{OOS_MIN_WF_FOLDS}")
    if not _report_exists(root, oos.get("report")):
        problems.append(f"report {oos.get('report')!r} not present in repo")
    if problems:
        return _check("cold_oos", False, "; ".join(problems))
    return _check("cold_oos", True,
                  f"cold OOS n={oos['n']}, CI low {float(oos['mean_r_ci_low']):+.3f}, "
                  f"WF {pos}/{tot}, report {oos['report']}")


def _check_demo_drill(root: Path, book: str, ev):
    if not isinstance(ev, dict):
        return _check("demo_drill", False,
                      f"docs/go_live_evidence/{book}.json missing — no demo-drill evidence on file (fail-closed)")
    d = ev.get("demo_drill") if isinstance(ev.get("demo_drill"), dict) else {}
    problems = []
    if d.get("done") is not True:
        problems.append("done is not true")
    if not (isinstance(d.get("trades"), int) and d["trades"] >= DRILL_MIN_TRADES):
        problems.append(f"trades={d.get('trades')!r} < {DRILL_MIN_TRADES}")
    if d.get("kill_switch_drilled") is not True:
        problems.append("kill_switch_drilled is not true")
    if not _report_exists(root, d.get("report")):
        problems.append(f"report {d.get('report')!r} not present in repo")
    if problems:
        return _check("demo_drill", False, "; ".join(problems))
    return _check("demo_drill", True,
                  f"demo drill {d['trades']} trades, kill switch drilled, report {d['report']}")


def _check_separate_account(text: str, ev):
    mode = _account_mode(text)
    ev_separate = isinstance(ev, dict) and isinstance(ev.get("account"), dict) \
        and ev["account"].get("separate") is True
    if mode == "isolated":
        return _check("separate_account", True, f"ACCOUNT_MODE=isolated (own account/pool)")
    if ev_separate:
        return _check("separate_account", True,
                      "evidence account.separate=true (separate live account on file)")
    return _check("separate_account", False,
                  f"ACCOUNT_MODE={mode} and no separate-account evidence — plans forbid "
                  "first LIVE on the shared XM account")


def _check_equity_floor(text: str):
    if not text.strip():
        return _check("equity_floor", False, "config file missing/unreadable (fail-closed)")
    raw = _config_value(text, r"^\s*EQUITY_FLOOR_ENABLED\s*=\s*(True|False)")
    if raw is None:
        return _check("equity_floor", True,
                      "not set in config — risk_guard default is enabled (getattr default True)")
    if raw == "True":
        return _check("equity_floor", True, "EQUITY_FLOOR_ENABLED=True in config")
    return _check("equity_floor", False, "EQUITY_FLOOR_ENABLED=False in config")


# --------------------------------------------------------------------------
# gate driver
# --------------------------------------------------------------------------

def evaluate_book(root: Path, book: str, now: datetime) -> dict:
    text = _config_text(root, book)
    pairs, paper, problems = _current_book(root, book)
    ev = _evidence(root, book)
    cohort_check, stats = _check_cohort(pairs, text)
    checks = [
        _check_plan(root, book),
        _check_mode(text),
    ]
    if problems:
        checks.append(_check("data_integrity", False, "; ".join(problems)))
        checks.append(_check("forward_cohort", False,
                             "cannot size current book: " + "; ".join(problems)))
    else:
        checks.append(_check_integrity(pairs, paper))
        checks.append(cohort_check)
    # Keep canonical order regardless of the integrity branch above.
    order = ["plan_verdict", "mode", "data_integrity", "engine_liveness",
             "forward_cohort", "cold_oos", "demo_drill", "separate_account",
             "equity_floor"]
    rest = [
        _check_liveness(root, book, now),
        _check_cold_oos(root, book, ev),
        _check_demo_drill(root, book, ev),
        _check_separate_account(text, ev),
        _check_equity_floor(text),
    ]
    by_id = {c["id"]: c for c in checks + rest}
    checks = [by_id[cid] for cid in order]
    ready = all(c["status"] == "PASS" for c in checks)
    return {"book": book, "ready_for_user_decision": ready, "checks": checks,
            "cohort": stats}


def _fmt_pf(pf):
    return "inf" if pf is None or (isinstance(pf, float) and math.isinf(pf)) else f"{pf:.3f}"


def render_human(results) -> str:
    lines = []
    for res in results:
        lines.append(f"=== {res['book'].upper()} ===")
        for c in res["checks"]:
            lines.append(f"  [{c['status']}] {c['id']}: {c['detail']}")
        if res["ready_for_user_decision"]:
            lines.append("  VERDICT: READY FOR USER DECISION — every gate check passes. "
                         "This is not approval: going live still needs your signed "
                         "decision in STATUS.md (AGENTS.md).")
        else:
            failed = ", ".join(c["id"] for c in res["checks"] if c["status"] != "PASS")
            lines.append(f"  VERDICT: NOT READY — failing: {failed}. Do not go live.")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--book", choices=["gold", "btc", "all"], default="all")
    ap.add_argument("--root", default=str(ROOT_DEFAULT))
    ap.add_argument("--now", default=None,
                    help="ISO8601 clock override (tests/repro; default: real UTC now)")
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args(argv)

    root = Path(args.root)
    if args.now:
        now = _parse_ts(args.now)
        if now is None:
            print(f"go_live_gate: --now {args.now!r} is not a parseable timestamp",
                  file=sys.stderr)
            return 2
    else:
        now = datetime.now(timezone.utc)

    books = ["gold", "btc"] if args.book == "all" else [args.book]
    results = [evaluate_book(root, b, now) for b in books]

    if args.as_json:
        payload = {"as_of_utc": now.isoformat().replace("+00:00", "Z"),
                   "books": []}
        for res in results:
            stats = dict(res["cohort"] or {})
            if isinstance(stats.get("pf"), float) and math.isinf(stats["pf"]):
                stats["pf"] = "inf"
            payload["books"].append({
                "book": res["book"],
                "ready_for_user_decision": res["ready_for_user_decision"],
                "checks": res["checks"], "cohort": stats})
        print(json.dumps(payload, indent=2))
    else:
        print(render_human(results))

    return 0 if all(r["ready_for_user_decision"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
