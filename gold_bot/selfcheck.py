"""Pre-flight sanity check — run this on the machine that actually trades.

    python3 -m gold_bot.selfcheck            # human report, exit 1 if broken
    python3 -m gold_bot.selfcheck --json     # machine-readable

Why this exists
---------------
A checklist in a document is a promise to remember. This is the checklist as
code: it inspects *this* checkout, *this* interpreter, *this* data and *this*
running server, and fails loudly when any of them drifted from what the code
expects. Run it before trusting a result, before deploying a change, and after
a change lands — the regression it is really aimed at is "the numbers looked
right on the test box because the test box had different data".

What it deliberately does NOT do
--------------------------------
It never decides whether the strategy is *good*. That is `gold_bot.evaluate`.
This answers only "is this installation sane", so a PASS here must never be
read as evidence of edge.

Design rules
------------
* **Standard library only**, like the rest of the runtime.
* **Never destructive.** No writes outside the temp dir, no network by
  default (`--network` opts in), never touches `data/GOLD_M5.csv`.
* **Every check says what to DO when it fails**, because "FAIL: gap" is not
  actionable at 2am.
"""

from __future__ import annotations

import argparse
import json
import os
import py_compile
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# Files the running bot must have. Missing one is not a warning.
REQUIRED = [
    "gold_bot/engine.py", "gold_bot/sources.py", "gold_bot/levels.py",
    "gold_bot/entries.py", "gold_bot/guide.py", "gold_bot/live_guide.py",
    "gold_bot/alerts.py", "gold_bot/live_alerts.py", "gold_bot/consensus.py",
    "gold_bot/consensus_eval.py", "gold_bot/structure.py",
    "gold_bot/structure_eval.py", "gold_bot/risk_estimate.py",
    "gold_bot/sessions.py", "gold_bot/poi.py", "gold_bot/choch.py",
    "gold_bot/choch_alerts.py", "gold_bot/choch_eval.py", "gold_bot/quicktest_eval.py",
    "gold_bot/london_zone.py", "gold_bot/london_zone_eval.py",
    "gold_bot/liquidity.py", "gold_bot/liquidity_alerts.py",
    "gold_bot/journal.py", "gold_bot/journal_report.py", "gold_bot/paper.py",
    "gold_bot/research_capture.py", "gold_bot/mt5_import.py",
    "gold_bot/mt5_research_import.py", "gold_bot/tick_import.py",
    "gold_bot/backfill.py", "gold_bot/backfill_yahoo.py", "gold_bot/depth.py",
    "gold_bot/server.py", "gold_bot/notify.py", "gold_bot/validate.py",
    "gold_bot/evaluate.py",
    "gold_bot/static/consensus.html", "gold_bot/static/consensus.js",
    "gold_bot/static/today.html", "gold_bot/static/trade_chart.html", "gold_bot/static/trade_chart.js",
    "gold_bot/static/trade_chart_helpers.js", "gold_bot/static/zone_visuals.js",
    "gold_bot/static/ui_helpers.js", "gold_bot/static/liquidity_beep.js",
    "data/GOLD_M5.csv", "data/xauusd_annual.csv",
    "CHANGELOG.md", "README.md",
]

# The strategy needs this many bars before it can act at all.
MIN_LIVE_BARS = 250


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    fix: str = ""
    fatal: bool = True


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, *a, **k) -> Check:
        c = Check(*a, **k)
        self.checks.append(c)
        return c

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if not c.ok]

    @property
    def broken(self) -> list[Check]:
        return [c for c in self.checks if not c.ok and c.fatal]

    @property
    def ok(self) -> bool:
        return not self.broken

    def text(self) -> str:
        lines = []
        for c in self.checks:
            mark = "PASS" if c.ok else ("FAIL" if c.fatal else "WARN")
            lines.append(f"[{mark}] {c.name}")
            if c.detail and (not c.ok or c.detail):
                for ln in str(c.detail).splitlines():
                    lines.append(f"       {ln}")
            if not c.ok and c.fix:
                for ln in str(c.fix).splitlines():
                    lines.append(f"       → {ln}")
        return "\n".join(lines)


# --------------------------------------------------------------- checks

def check_python(rep: Report) -> None:
    v = sys.version_info
    rep.add("python version",
            ok=v >= (3, 11),
            detail=f"{v.major}.{v.minor}.{v.micro} at {sys.executable}",
            fix="the repo targets 3.11+; install a newer interpreter")


def check_files(rep: Report) -> None:
    missing = [p for p in REQUIRED if not (ROOT / p).exists()]
    rep.add("required files",
            ok=not missing,
            detail="all present" if not missing else f"missing: {', '.join(missing)}",
            fix="git pull — or you are on a partial checkout")


def check_compiles(rep: Report) -> None:
    """Every module must parse under THIS interpreter.

    Catches the class of failure where a merge left a syntax error and only
    the live process noticed (that has happened in this repo).
    """
    bad = []
    for path in sorted((ROOT / "gold_bot").glob("*.py")):
        try:
            py_compile.compile(str(path), doraise=True,
                               cfile=os.path.join(tempfile.gettempdir(),
                                                  path.stem + ".pyc"))
        except py_compile.PyCompileError as exc:
            bad.append(f"{path.name}: {str(exc).splitlines()[0]}")
    rep.add("modules compile", ok=not bad,
            detail="all parse" if not bad else "\n".join(bad),
            fix="a syntax error will stop the server booting; fix it before deploying")


def check_imports(rep: Report) -> None:
    mods = [
        "engine", "sources", "levels", "entries", "guide", "live_guide",
        "alerts", "live_alerts", "consensus", "consensus_eval", "structure",
        "structure_eval", "risk_estimate", "server", "notify", "validate",
        "evaluate", "sessions", "poi", "choch", "choch_alerts", "choch_eval", "quicktest_eval",
        "london_zone", "london_zone_eval",
        "liquidity", "liquidity_alerts",
        "journal", "journal_report", "paper", "research_capture",
        "mt5_import", "mt5_research_import", "tick_import",
        "backfill", "backfill_yahoo", "depth",
    ]
    bad = []
    for m in mods:
        try:
            __import__(f"gold_bot.{m}")
        except Exception as exc:                      # noqa: BLE001
            bad.append(f"{m}: {type(exc).__name__}: {exc}")
    rep.add("modules import", ok=not bad,
            detail=f"all {len(mods)} import" if not bad else "\n".join(bad),
            fix="an import error means a missing dependency or a broken module")


def check_git(rep: Report) -> None:
    """Is this checkout actually the commit we think it is?"""
    try:
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=5)
        dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"],
                               capture_output=True, text=True, timeout=5)
        if head.returncode != 0:
            raise OSError(head.stderr.strip() or "git failed")
        sha = head.stdout.strip()
        changes = [l for l in dirty.stdout.splitlines() if l.strip()]
        rep.add("checkout commit", ok=True, detail=f"{sha}"
                + (f"  (+{len(changes)} uncommitted)" if changes else "  (clean)"))
        if changes:
            rep.add("uncommitted changes", ok=True, fatal=False,
                    detail=f"{len(changes)} file(s) differ from the commit",
                    fix="autosync commits its own changes; hand edits here are "
                        "lost on the next pull")
    except (OSError, subprocess.SubprocessError) as exc:
        rep.add("checkout commit", ok=False, detail=str(exc),
                fix="not a git checkout — autosync cannot update it",
                fatal=False)


def check_live_data(rep: Report) -> None:
    """Inspect the legacy bundled CSV fixture (live dashboard uses MT5 only)."""
    path = DATA / "GOLD_M5.csv"
    if not path.exists():
        rep.add("legacy fixture CSV exists", ok=False, detail=str(path),
                fix="run scripts/refresh_data.sh or restore the file")
        return
    try:
        from . import engine
        bars = engine.load_bars(path)
    except Exception as exc:                          # noqa: BLE001
        rep.add("legacy fixture CSV loads", ok=False, detail=f"{type(exc).__name__}: {exc}",
                fix="the file is corrupt; re-download with refresh_data.sh")
        return

    rep.add("legacy fixture CSV loads", ok=True,
            detail=f"{len(bars)} usable bars (legacy fixture; live UI uses MT5 bridge)")

    if len(bars) < MIN_LIVE_BARS:
        rep.add("enough history to trade", ok=False,
                detail=f"{len(bars)} bars, need >= {MIN_LIVE_BARS}",
                fix="the strategy cannot warm up; let the feed run or extend the file")
        return
    rep.add("enough history to trade", ok=True, detail=f"{len(bars)} bars")

    age_h = (datetime.now(timezone.utc).replace(tzinfo=None)
             - bars[-1]["time"]).total_seconds() / 3600
    fresh = age_h < 26          # a weekend is ~50h, so 26h is "current session"
    rep.add("feed is current", ok=fresh,
            detail=f"newest bar {bars[-1]['time']} ({age_h:.1f} h old)",
            fix="scripts/refresh_data.sh — if it fails, `python -m "
                "gold_bot.sources --check` will say which host is blocked",
            fatal=False)

    # gap sanity: the bug that made daily data untradeable
    nominal = engine.dominant_interval(bars)
    rep.add("bar spacing recognised", ok=nominal > 0,
            detail=f"dominant interval {nominal:.0f}s "
                   f"({nominal / 60:.0f} min)",
            fix="the file mixes timeframes or has duplicate timestamps")
    if nominal:
        probe = engine.bars_since_gap(bars, len(bars) - 1)
        rep.add("gap rule sane on this feed", ok=probe in (None, 0, 1, 2, 3),
                detail=f"bars_since_gap at head = {probe}",
                fix="if every bar reports 0, the gap threshold is wrong for "
                    "this timeframe (this exact bug blocked all daily trades)")


def check_reference(rep: Report) -> None:
    """Cross-check the live bars against verified price history."""
    ref_path = DATA / "xauusd_annual.csv"
    if not ref_path.exists():
        rep.add("price reference present", ok=False, fatal=False,
                detail=str(ref_path),
                fix="restore data/xauusd_annual.csv so bars can be verified")
        return
    try:
        from . import engine, validate
        ref = validate.load_reference(ref_path)
        bars = engine.load_bars(DATA / "GOLD_M5.csv")
        res = validate.check_against_reference(bars, ref)
    except Exception as exc:                          # noqa: BLE001
        rep.add("price reference usable", ok=False, fatal=False,
                detail=f"{type(exc).__name__}: {exc}")
        return
    if res.violations:
        rep.add("bars inside real history", ok=False,
                detail=f"{len(res.violations)} bar(s) outside the verified "
                       f"envelope\n" + res.summary(),
                fix="the data is not what it claims to be; re-download it")
    elif res.years_checked:
        rep.add("bars inside real history", ok=True,
                detail=f"checked {res.bars_checked} bars in "
                       f"{', '.join(res.years_checked)}")
    else:
        rep.add("bars inside real history", ok=True, fatal=False,
                detail=f"NOT verifiable: {', '.join(res.uncovered_years) or 'no'} "
                       f"year(s) not covered by the reference",
                fix="expected for a live feed dated beyond the reference; the "
                    "bars are unverified, not proven bad")


def check_server(rep: Report) -> None:
    """Is the process actually serving, and which build?"""
    import urllib.request
    port = int(os.environ.get("GOLD_BOT_PORT", "8080"))
    url = f"http://127.0.0.1:{port}/health"
    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            body = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:                          # noqa: BLE001
        rep.add("server responding", ok=False, fatal=False,
                detail=f"{url}: {type(exc).__name__}",
                fix="is the bot running? scripts/restart_engine.sh")
        return
    live = body.get("live_mt5") or {}
    bars_count = live.get("bars", body.get("bars", "?"))
    rep.add("server responding", ok=True,
            detail=f"build {body.get('build', {}).get('commit', '?')}, "
                   f"{bars_count} live bars")
    try:
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
        running = body.get("build", {}).get("commit")
        if head and running and running != "unknown":
            if running == head:
                rep.add("server runs this checkout", ok=True,
                        detail=f"server {running} / checkout {head}")
            else:
                # A stale process is common and NOT a reason to distrust the
                # box: autosync restarts the engine when bot CODE changes, so
                # a checkout that only gained data/CSV/doc commits (autosync
                # commits every 15 min) is legitimately still served by the
                # previous build. Only code drift is a warning.
                code = subprocess.run(
                    ["git", "-C", str(ROOT), "diff", "--name-only",
                     f"{running}..{head}", "--", "gold_bot", "scripts"],
                    capture_output=True, text=True, timeout=5).stdout.split()
                rep.add("server runs this checkout", ok=not code, fatal=False,
                        detail=f"server {running} / checkout {head}"
                               + ("" if not code else
                                  f"; code changed since: {', '.join(code[:6])}"),
                        fix=("scripts/restart_engine.sh — the running process "
                             "predates these code changes" if code else
                             "nothing to do: no code change since that build; "
                             "autosync restarts on code changes only. To pick up "
                             "data/doc commits too: scripts/restart_engine.sh"))
    except (OSError, subprocess.SubprocessError):
        pass


def check_core(rep: Report) -> None:
    """Run the dependency-free smoke tests.

    This is the check that works on a bare runtime box. `tests/` needs
    pytest; this needs nothing, so "we never installed pytest for this
    interpreter" can no longer mean "no code was ever executed here".
    """
    try:
        from . import selftest
        c = selftest.run()
    except Exception as exc:                          # noqa: BLE001
        rep.add("core behaviour", ok=False,
                detail=f"{type(exc).__name__}: {exc}",
                fix="the package cannot even be exercised; fix imports first")
        return
    if c.failed:
        rep.add("core behaviour", ok=False,
                detail="\n".join(f"{n}: {why}" for n, why in c.failed),
                fix="decision-critical logic is broken — do not trade this build")
    else:
        rep.add("core behaviour", ok=True,
                detail=f"{c.passed} smoke checks passed (no pytest needed)")


def check_tests(rep: Report) -> None:
    """Run the suite in a subprocess so a hang cannot wedge the check.

    CORRECTED 2026-12-08: this reported ``(no output)`` and failed a
    production box that was perfectly sane — ``pytest`` simply is not
    installed on the runtime interpreter, and CPython writes
    ``No module named pytest`` to **stderr**, which the original only ever
    read from stdout. A diagnostic that hides the diagnosis is worse than no
    check: it reads as "your tests are red" when the truth is "you never ran
    them here".

    So: no pytest is a *skip*, a red suite is a *failure*, and whichever it
    is, the reason is shown.
    """
    try:
        out = subprocess.run([sys.executable, "-m", "pytest", "-q", "--no-header"],
                             cwd=str(ROOT), capture_output=True, text=True,
                             timeout=300)
    except FileNotFoundError:
        rep.add("test suite", ok=True, fatal=False,
                detail=f"skipped — no pytest module for {sys.executable}",
                fix="runtime boxes do not need it; to run the suite install "
                    "pytest into the same interpreter")
        return
    except subprocess.TimeoutExpired:
        rep.add("test suite", ok=False, detail="timed out after 300s",
                fix="a hanging suite usually means a test waits on the network")
        return

    combined = ((out.stdout or "") + "\n" + (out.stderr or "")).strip()
    lines = [ln for ln in combined.splitlines() if ln.strip()]
    tail = lines[-1] if lines else "(no output on either stream)"

    missing = "No module named pytest" in combined or "no module named pytest" in combined.lower()
    if missing:
        rep.add("test suite", ok=True, fatal=False,
                detail=f"skipped — pytest is not installed for {sys.executable}",
                fix="this box runs the bot, not the tests. To verify the code "
                    "itself install pytest for the same interpreter, or run "
                    "the suite in a checkout that has it.")
        return

    rep.add("test suite", ok=(out.returncode == 0), detail=tail,
            fix="do not deploy on a red suite")


def check_js_tests(rep: Report) -> None:
    """Run JavaScript syntax and unit tests when node is available."""
    js_files = [
        "gold_bot/static/ui_helpers.js",
        "gold_bot/static/zone_visuals.js",
        "gold_bot/static/consensus.js",
        "gold_bot/static/trade_chart_helpers.js",
        "gold_bot/static/trade_chart.js",
        "gold_bot/static/liquidity_beep.js",
    ]
    try:
        for path in js_files:
            chk = subprocess.run(["node", "--check", path], cwd=str(ROOT),
                                 capture_output=True, text=True, timeout=30)
            if chk.returncode != 0:
                rep.add("javascript tests", ok=False,
                        detail=f"node --check failed on {path}: {(chk.stderr or chk.stdout).strip()}",
                        fix="fix JS syntax errors before deploying")
                return
        out = subprocess.run(
            ["node", "--test",
             "tests/js/zone_visuals.test.js",
             "tests/js/trade_chart.test.js",
             "tests/js/today_paper.test.js",
             "tests/js/liquidity_beep.test.js"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        rep.add("javascript tests", ok=True, fatal=False,
                detail="skipped — node is not installed",
                fix="install Node.js to execute JS syntax and unit tests")
        return
    except subprocess.TimeoutExpired:
        rep.add("javascript tests", ok=False, detail="timed out after 60s",
                fix="check for a hanging JS test")
        return
    tail = ((out.stdout or "") + "\n" + (out.stderr or "")).strip().splitlines()
    rep.add("javascript tests", ok=(out.returncode == 0),
            detail=tail[-1] if tail else "ok",
            fix="do not deploy on failing JS tests")


def check_engine_instances(rep: Report) -> None:
    """Every gold_bot on this box restarts as one process.

    ``scripts/restart_engine.sh`` kills every ``python* -m gold_bot`` and then
    starts a single engine in ITS OWN checkout. A second instance started from
    a different directory (a shadow/side checkout, a hand-run on another port)
    is therefore silently stopped by any autosync restart, and the surviving
    engine is the one this script was run from. That is worth a loud WARN.
    """
    me = os.getpid()
    try:
        out = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True,
                             text=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:      # noqa: BLE001
        rep.add("engine instances", ok=True, fatal=False,
                detail=f"could not list processes: {exc}")
        return

    found = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        pid, _, args = line.partition(" ")
        argv = args.split()
        # Only a real interpreter running the module: argv[0] must be python*.
        # Matching the raw command line would also hit a shell running this
        # very selfcheck, or a `tail -f` of a log.
        if not argv or not re.fullmatch(r"\S*python[0-9.]*", argv[0]):
            continue
        if argv[1:3] != ["-m", "gold_bot"]:
            continue
        try:
            if int(pid) == me:
                continue
            cwd = os.readlink(f"/proc/{pid.strip()}/cwd")
        except OSError:
            cwd = "?"
        port = re.search(r"--port\s+(\d+)", args)
        found.append(f"pid {pid} :{port.group(1) if port else '8080'} in {cwd}")

    if len(found) <= 1:
        rep.add("engine instances", ok=True,
                detail="\n".join(found) or "none running (start: scripts/restart_engine.sh)")
        return
    rep.add("engine instances", ok=False, fatal=False,
            detail=f"{len(found)} engines running:\n" + "\n".join(found),
            fix="scripts/restart_engine.sh stops ALL of them and starts one in "
                "the checkout it is run from. Run it from the checkout you "
                "actually run, or move the other instance to its own host/user.")


def check_cron(rep: Report) -> None:
    """Are the autosync / @reboot cron lines installed, valid, and running?"""
    try:
        out = subprocess.run(["crontab", "-l"], capture_output=True, text=True,
                             timeout=5)
    except (OSError, subprocess.SubprocessError):
        rep.add("cron jobs installed", ok=False, fatal=False,
                detail="crontab command not available on this host",
                fix="install cron (or run the bot manually: scripts/restart_engine.sh)")
        return
    lines = [l for l in out.stdout.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    sync = [l for l in lines if "autosync.sh" in l]
    boot = [l for l in lines if "restart_engine.sh" in l]
    if out.returncode != 0 or (not sync and not boot):
        rep.add("cron jobs installed", ok=False, fatal=False,
                detail="no autosync/restart_engine cron lines found for this user",
                fix="bash scripts/install_autosync.sh (installs */15 autosync + @reboot restart)")
        return
    problems = []
    for l in sync + boot:
        # last path-looking token that ends in .sh must exist
        paths = [w.strip("'\"") for w in l.split() if w.strip("'\"").endswith(".sh")]
        if not paths:
            problems.append(f"no script path in line: {l[:80]}")
        for path in paths:
            if not os.path.exists(path):
                problems.append(f"missing script in cron line: {path}")
        if l.count("'") % 2:
            problems.append(f"unbalanced quote: {l[:80]}")
    if problems:
        rep.add("cron jobs installed", ok=False, fatal=False,
                detail="\n".join(problems),
                fix="crontab -e — fix the path/quoting, or re-run scripts/install_autosync.sh")
        return
    detail = f"{len(sync)} autosync line(s), {len(boot)} @reboot line(s)"
    log = ROOT / "out" / "autosync.log"
    if sync and log.exists():
        try:
            mtime = datetime.fromtimestamp(log.stat().st_mtime, timezone.utc)
            age_min = (datetime.now(timezone.utc) - mtime).total_seconds() / 60
            detail += f"; last autosync log write {age_min:.0f} min ago"
            if age_min > 45:
                rep.add("cron jobs installed", ok=False, fatal=False,
                        detail=detail,
                        fix="autosync has not logged for over 45 min; check "
                            "'crontab -l', cron service, and tail out/autosync.log")
                return
        except OSError:
            pass
    rep.add("cron jobs installed", ok=True, detail=detail)


def check_telegram(rep: Report) -> None:
    """Is Telegram actually wired up, and would it send if it were?"""
    from . import notify
    tg = notify.Telegram()
    opt_in = os.environ.get("GOLD_LIVE_ALERTS", "0") == "1"
    env_note = "in the environment or .env at the repo root"
    if tg.enabled:
        rep.add("telegram credentials", ok=True,
                detail=f"token and chat id present; timezone {tg.tzname}")
    else:
        # Not fatal: the dashboard is the primary output and a read-only
        # install with no phone alerts is a legitimate setup.
        rep.add("telegram credentials", ok=False, fatal=False,
                detail="TELEGRAM_BOT_TOKEN and/or TELEGRAM_CHAT_ID not set "
                       f"({env_note})",
                fix="set both in the service environment or .env at the repo "
                    "root, then `python3 -m gold_bot.notify --test`")
    rep.add("telegram alerts opted in", ok=opt_in, fatal=False,
            detail="GOLD_LIVE_ALERTS=1" if opt_in else
                   "GOLD_LIVE_ALERTS is unset or not 1 — live alerts never send",
            fix="set GOLD_LIVE_ALERTS=1 in the same environment the service "
                "runs in, then restart the engine (scripts/restart_engine.sh)")
    liq_opt_in = os.environ.get("GOLD_LIQUIDITY_ALERTS", "0") == "1"
    rep.add("liquidity telegram alerts opted in", ok=liq_opt_in, fatal=False,
            detail="GOLD_LIQUIDITY_ALERTS=1" if liq_opt_in else
                   "GOLD_LIQUIDITY_ALERTS is unset or not 1 — liquidity-state "
                   "pushes never send (the /chart card still shows the state)",
            fix="set GOLD_LIQUIDITY_ALERTS=1 alongside GOLD_LIVE_ALERTS=1 in "
                "the same environment the service runs in, then restart the "
                "engine (scripts/restart_engine.sh)")


def check_bridge(rep: Report) -> None:
    """Would the live MT5 dashboard receive data, and if not, why not?"""
    import urllib.request
    port = int(os.environ.get("GOLD_BOT_PORT", "8080"))
    url = f"http://127.0.0.1:{port}/api/mt5/status"
    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            st = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:                          # noqa: BLE001
        rep.add("mt5 bridge status", ok=False, fatal=False,
                detail=f"{url}: {type(exc).__name__}",
                fix="is the bot running? scripts/restart_engine.sh")
        return
    if not st.get("configured"):
        rep.add("mt5 bridge token", ok=False, fatal=False,
                detail="GOLD_MT5_INGEST_TOKEN is unset or shorter than 32 chars "
                       "— every EA POST gets HTTP 503",
                fix="put GOLD_MT5_INGEST_TOKEN in /etc/gold-scalper/mt5-bridge.env "
                    "(mode 600), then bash scripts/restart_engine.sh")
        return
    rep.add("mt5 bridge token", ok=True,
            detail=f"configured; expected symbol {st.get('expected_symbol', 'GOLD')}")
    if st.get("connected"):
        rep.add("mt5 bridge delivering", ok=True,
                detail=f"{st.get('bars')} closed M5 bars, last "
                       f"{st.get('last_bar_utc')}, snapshot "
                       f"{st.get('received_age_seconds')}s old")
    else:
        # A fresh/rebooted server legitimately waits for the EA's next POST;
        # this is a warning with the exact reason, never a blocker.
        rep.add("mt5 bridge delivering", ok=False, fatal=False,
                detail=st.get("hint") or "no fresh snapshot in memory",
                fix="the snapshot lives in memory only: after a restart the EA "
                    "must post again. Check MT5 is open, the EA is attached to "
                    "GOLD M5 with Algo Trading on, and its endpoint points here. "
                    "Retry: curl -s localhost:%d/api/mt5/status" % port)


# Order-execution symbols that must never appear in the read-only EA. The
# bridge may read rates/ticks and POST to the dashboard — nothing else.
FORBIDDEN_EA_SYMBOLS = (
    "OrderSend", "OrderSendAsync", "OrderModify", "OrderClose",
    "OrderCloseBy", "OrderDelete", "PositionOpen", "PositionModify",
    "PositionClose", "CTrade", "Trade\\Trade.mqh", "OnTradeTransaction",
)


def check_bridge_read_only(rep: Report) -> None:
    """Static guarantee that the MT5 EA still has no order-execution path."""
    path = ROOT / "mt5" / "GoldReadOnlyBridge.mq5"
    if not path.exists():
        rep.add("mt5 EA is read-only", ok=False, fatal=False, detail=str(path),
                fix="restore mt5/GoldReadOnlyBridge.mq5; the dashboard needs it")
        return
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        rep.add("mt5 EA is read-only", ok=False, fatal=False,
                detail=f"{type(exc).__name__}: {exc}")
        return
    found = [symbol for symbol in FORBIDDEN_EA_SYMBOLS if symbol in text]
    rep.add("mt5 EA is read-only", ok=not found,
            detail=("no order-execution symbols in GoldReadOnlyBridge.mq5"
                    if not found else "found: " + ", ".join(found)),
            fix="the EA must only read rates/ticks and POST to the dashboard; "
                "remove the order path before deploying anything")


def check_network(rep: Report, enabled: bool) -> None:
    if not enabled:
        rep.add("feed reachable", ok=True, fatal=False,
                detail="skipped (pass --network to probe)")
        return
    from . import sources
    targets = [
        ("yahoo", "https://query1.finance.yahoo.com/v8/finance/chart/"
                  "GC%3DF?interval=1d&range=5d"),
        ("stooq", "https://stooq.com/q/d/l/?s=xauusd&i=d"),
    ]
    lines, any_ok = [], False
    for name, url in targets:
        res = sources.probe(url, timeout=6.0)
        lines.append(f"{name}: {'OK' if res['ok'] else res['error']}")
        any_ok = any_ok or res["ok"]
    rep.add("feed reachable", ok=any_ok, detail="\n".join(lines),
            fix="no feed reachable: `--check` on sources will diagnose; the bot "
                "keeps running on existing bars", fatal=False)


# ---------------------------------------------------------------- main

def run(network: bool = False, with_tests: bool = True) -> Report:
    rep = Report()
    check_python(rep)
    check_files(rep)
    check_compiles(rep)
    check_imports(rep)
    check_git(rep)
    check_live_data(rep)
    check_reference(rep)
    check_network(rep, network)
    check_core(rep)
    check_engine_instances(rep)
    check_telegram(rep)
    check_bridge(rep)
    check_bridge_read_only(rep)
    check_cron(rep)
    if with_tests:
        check_tests(rep)
        check_js_tests(rep)
    check_server(rep)
    return rep


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gold_bot.selfcheck")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--network", action="store_true",
                    help="also probe the data feeds (needs outbound access)")
    ap.add_argument("--no-tests", action="store_true",
                    help="skip the pytest run (faster on a small box)")
    a = ap.parse_args()

    rep = run(network=a.network, with_tests=not a.no_tests)

    if a.json:
        print(json.dumps({
            "ok": rep.ok,
            "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "checks": [{"name": c.name, "ok": c.ok, "fatal": c.fatal,
                        "detail": c.detail, "fix": c.fix}
                       for c in rep.checks],
        }, indent=1))
    else:
        print(f"sanity check — {ROOT}")
        print(f"python {sys.version.split()[0]}  ·  "
              f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC\n")
        print(rep.text())
        print()
        if rep.ok:
            n_warn = len(rep.failed)
            print(f"RESULT: SANE{'  (' + str(n_warn) + ' warning(s))' if n_warn else ''}")
            print("This says the install is consistent. It says nothing about "
                  "whether the strategy works —")
            print("that is `python3 -m gold_bot.evaluate`.")
        else:
            print(f"RESULT: {len(rep.broken)} BLOCKING PROBLEM(S)")
            print("Fix these before trusting any result from this machine.")

    raise SystemExit(0 if rep.ok else 1)


if __name__ == "__main__":
    main()
