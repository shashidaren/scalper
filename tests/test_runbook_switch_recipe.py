#!/usr/bin/env python3
"""The RUNBOOK's switch-on recipe must actually switch the thing on.

`docs`/`RUNBOOK.md` tells an operator to edit `/etc/scalper/xm-clock.env` with
`sed` and then restart the dashboards. Two ways that goes wrong silently:

  1. **A sed that matches nothing exits 0.** The recipe used to look for
     `^# BTC_CLOCK_SOURCE=xm` exactly. If the example file ever writes
     `#   BTC_CLOCK_SOURCE=xm` (it documents both switches in a comment block),
     the substitution silently does nothing, the service restarts with the old
     value, and the operator believes the switch is on. (This is the *shape* of
     the 2026-12-07 defect; the exact line does match today, which is why this
     test pins the property rather than a line number.)
  2. **`install` overwrites the file.** Step 3 of the BTCUSD section installs the
     example over `/etc/scalper/xm-clock.env`. Re-reading the BTCUSD section
     after switching GOLD on therefore **silently reverts GOLD** to commented.

This test executes the recipe's shell lines (with paths redirected to a temp
file) instead of eyeballing the Markdown: a recipe is code, and it should be
tested as code.

Run:  python3 tests/test_runbook_switch_recipe.py    # exit 0 = PASS
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = ROOT / "RUNBOOK.md"
EXAMPLE = ROOT / "services" / "scalper-xm-clock.env.example"
PASSED, FAILED = [], []


def check(name, ok, detail=""):
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""))


def fenced_blocks(text: str):
    return re.findall(r"```(?:bash|sh)?\n(.*?)```", text, re.S)


def recipe_lines(text: str, *, flag: str):
    """The shell lines in the block whose sed actually targets `flag`.

    Keyed on the sed line, not on the flag appearing anywhere in the block: the
    BTCUSD recipe now *mentions* GOLD_CLOCK_SOURCE in a comment (explaining that
    re-installing reverts it), and matching on any mention picked the wrong block.
    """
    for block in fenced_blocks(text):
        sed_lines = [ln for ln in block.splitlines()
                     if "sed -i" in ln and flag in ln]
        if sed_lines:
            return [ln for ln in block.splitlines()
                    if ln.strip() and not ln.lstrip().startswith("#")]
    return []


def run(lines, env_file: Path):
    """Run the sed/grep lines against a temp file; skip install/systemctl/curl."""
    out = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(("install ", "systemctl ", "curl ", "mt5env/", "cd ",
                               "[", "cat ", "grep -qx")):
            # `install`/restart/curl are not exercised here; the grep proof is.
            if stripped.startswith("grep -qx"):
                out.append(subprocess.run(stripped.replace("/etc/scalper/xm-clock.env", str(env_file)),
                                          shell=True, capture_output=True, text=True))
            continue
        if "sed -i" in stripped:
            cmd = stripped.replace("/etc/scalper/xm-clock.env", str(env_file))
            out.append(subprocess.run(cmd, shell=True, capture_output=True, text=True))
        elif stripped.endswith("\\") or stripped.startswith("||") or stripped.startswith("[ -f"):
            continue
    return out


def value(env_file: Path, key: str):
    for line in env_file.read_text().splitlines():
        if line.strip() == f"{key}=xm":
            return True
    return False


def main() -> int:
    text = RUNBOOK.read_text(encoding="utf-8")
    example = EXAMPLE.read_text(encoding="utf-8")

    print("== 1. the recipe's sed is tolerant of the example's own spacing")
    # Whatever the example writes (commented, indented, or already set), the
    # recipe must end with the switch uncommented.
    btc_lines = recipe_lines(text, flag="BTC_CLOCK_SOURCE")
    gold_lines = recipe_lines(text, flag="GOLD_CLOCK_SOURCE")
    check("BTCUSD recipe found", bool(btc_lines), "no fenced block with BTC_CLOCK_SOURCE + sed -i")
    check("GOLD recipe found", bool(gold_lines), "no fenced block with GOLD_CLOCK_SOURCE + sed -i")
    check("BTC sed tolerates optional comment/space",
          any(re.search(r"\^#\? ?\*", ln) for ln in btc_lines), str(btc_lines[:3]))
    check("GOLD sed tolerates optional comment/space",
          any(re.search(r"\^#\? ?\*", ln) for ln in gold_lines), str(gold_lines[:3]))

    print("== 2. executing the BTCUSD sed really sets the switch")
    with tempfile.TemporaryDirectory() as tmp:
        env_file = Path(tmp) / "xm-clock.env"
        shutil.copy(EXAMPLE, env_file)
        run(btc_lines, env_file)
        check("BTC_CLOCK_SOURCE=xm is uncommented", value(env_file, "BTC_CLOCK_SOURCE"),
              env_file.read_text()[:400])

    print("== 3. it also works when the line is already set, or written with spaces")
    for variant in ("# BTC_CLOCK_SOURCE=xm\n", "#   BTC_CLOCK_SOURCE=xm\n",
                    "BTC_CLOCK_SOURCE=xm\n", "#BTC_CLOCK_SOURCE=xm\n"):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "xm-clock.env"
            env_file.write_text("# header\n" + variant + "# GOLD_CLOCK_SOURCE=xm\n")
            run(btc_lines, env_file)
            check(f"handles {variant.strip()!r}", value(env_file, "BTC_CLOCK_SOURCE"),
                  env_file.read_text())

    print("== 4. the recipe proves the edit instead of trusting exit 0")
    check("BTCUSD recipe greps for the value",
          any(ln.strip().startswith("grep -qx 'BTC_CLOCK_SOURCE=xm'") for ln in btc_lines),
          str([ln for ln in btc_lines if "grep" in ln]))
    check("GOLD recipe greps for the value",
          any(ln.strip().startswith("grep -qx 'GOLD_CLOCK_SOURCE=xm'") for ln in gold_lines),
          str([ln for ln in gold_lines if "grep" in ln]))

    print("== 5. no recipe re-installs over a file that may already hold switches")
    check("BTCUSD install is guarded by [ -f ]",
          any(ln.strip().startswith("[ -f /etc/scalper/xm-clock.env ]") for ln in btc_lines),
          str([ln for ln in btc_lines if "install" in ln or "[ -f" in ln]))
    check("GOLD section does not install at all",
          not any("install " in ln for ln in gold_lines),
          str([ln for ln in gold_lines if "install" in ln]))

    print("== 6. both switches survive, in either order")
    for first, second in (("BTC", "GOLD"), ("GOLD", "BTC")):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "xm-clock.env"
            shutil.copy(EXAMPLE, env_file)
            run(btc_lines if first == "BTC" else gold_lines, env_file)
            run(gold_lines if second == "GOLD" else btc_lines, env_file)
            both = value(env_file, "BTC_CLOCK_SOURCE") and value(env_file, "GOLD_CLOCK_SOURCE")
            check(f"{first} then {second}: both switches on", both, env_file.read_text()[-300:])

    print("== 7. the example file itself never ships an active switch")
    check("example has no uncommented switch",
          not re.search(r"^[A-Z_]+CLOCK_SOURCE=", example, re.M),
          "the example would enable a feed on install")

    print()
    print(f"{len(PASSED)} passed; {len(FAILED)} failed")
    if FAILED:
        print("FAILED: " + ", ".join(FAILED))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
