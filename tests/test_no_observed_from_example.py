#!/usr/bin/env python3
"""No operator instruction may teach a hard-coded `--observed-from` date.

The 2026-12-07 incident: the box was instructed to run

    --write-clock --from-snapshot --observed-from 2026-12-06T16:00:00Z

That value was fine the day it was written and wrong within days. A daily candle
counts only once it is *wholly* inside the window, so a value 1–2 days old leaves
fewer than the two daily candles the 1D frame needs, `current_plate()` trims to
almost nothing, and `/gold` and `/btc` silently withhold the 1D frame. The frame
does not recover as time passes — the window moves forward with the clock.

`tools/xm_btc_probe.py` was fixed in #108 (default = oldest candle across every
frame, `MIN_OBSERVED_FROM_AGE` refusal, `--write-clock` refuses such a value).
Two instructions kept teaching the trap anyway, in files an operator copies from:

  * `tools/xm_clock_evidence.py --help` — "e.g. 2026-12-06T16:00:00Z"
  * `docs/xm_quote_feed.md` — a paste-ready `<YYYY-MM-DDTHH:MM:SSZ>` recipe

This pins the whole class: no help string and no operator recipe may carry a
concrete `--observed-from` timestamp. Prose that explains the trap is allowed —
this test looks for an *assignable* value after the flag, not the flag itself.

Run:  python3 tests/test_no_observed_from_example.py    # exit 0 = PASS
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PASSED, FAILED = [], []

# Files an operator copies a command out of.
OPERATOR_DOCS = [
    "RUNBOOK.md",
    "docs/xm_quote_feed.md",
    "docs/xm_clock_evidence_2026-12-06.json",   # prose only, sanity
]
# Modules whose --help an operator reads.
HELP_MODULES = [
    "tools/xm_btc_probe.py",
    "tools/xm_clock_evidence.py",
]

# A date-shaped literal: a real timestamp, a YYYY-... placeholder, or a bare
# ISO date. The first draft of this test required the value to sit immediately
# after the flag and therefore MISSED the very defect it exists for — the old
# help said "..., e.g. 2026-12-06T16:00:00Z", with the date a few words later.
DATELIKE = re.compile(r"(\d{4}-\d{2}-\d{2}[T ][\d:]+Z?|YYYY-MM-DD|\d{4}-\d{2}-\d{2})")


def check(name, ok, detail=""):
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""))


def main() -> int:
    print("== 1. no operator doc hands out a --observed-from value")
    for rel in OPERATOR_DOCS:
        path = ROOT / rel
        if not path.exists():
            continue
        # Only copy-pasteable code blocks matter: prose that explains the trap
        # (and may cite the incident date) is the point of the fix.
        in_fence, hits = False, []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence and "--observed-from" in line:
                found = DATELIKE.findall(line)
                if found:
                    hits.append(line.strip()[:90])
        check(f"{rel} teaches no concrete value in a command", not hits, str(hits[:2]))

    print("== 2. no --help text hands one out either")
    # Read the declared help STRING, not rendered output: argparse wraps text, so
    # a rendered line can split the flag from its example and hide it.
    import ast
    for rel in HELP_MODULES:
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        helps = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and getattr(node.func, "attr", "") == "add_argument"):
                flags = [a.value for a in node.args
                         if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                if "--observed-from" not in flags:
                    continue
                for kw in node.keywords:
                    if kw.arg == "help" and isinstance(kw.value, ast.Constant):
                        helps.append(str(kw.value.value))
        check(f"{rel} declares --observed-from", bool(helps), "flag not found")
        joined = " ".join(helps)
        hits = DATELIKE.findall(joined)
        check(f"{rel} --help teaches no concrete value", not hits, str(hits[:3]))
        check(f"{rel} --help still says what it is for",
              len(joined) > 40, joined[:60])

    print("== 3. the guidance that remains is the safe one")
    feed = (ROOT / "docs" / "xm_quote_feed.md").read_text(encoding="utf-8")
    check("xm_quote_feed says to omit it",
          "Omit --observed-from" in feed or "omit --observed-from" in feed.lower())
    check("xm_quote_feed explains why a short window breaks 1D",
          "1D" in feed and ("withhold" in feed or "withholds" in feed))
    runbook = (ROOT / "RUNBOOK.md").read_text(encoding="utf-8")
    check("RUNBOOK says to omit it", "Omit --observed-from" in runbook)
    check("RUNBOOK warns an example date goes stale",
          "Never" in runbook and "paste a date" in runbook)

    print("== 4. the tool itself still refuses the bad value (the real guard)")
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "probe", ROOT / "tools" / "xm_btc_probe.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    check("a 3-day minimum age is enforced", probe.MIN_OBSERVED_FROM_AGE == 3 * 86400,
          str(probe.MIN_OBSERVED_FROM_AGE))

    print()
    print(f"{len(PASSED)} passed; {len(FAILED)} failed")
    if FAILED:
        print("FAILED: " + ", ".join(FAILED))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
