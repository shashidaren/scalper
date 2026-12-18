"""Tests for gold_bot.selfcheck — the pre-flight sanity gate.

A check that only ever passes is worthless, so these tests focus on the
failing paths: each one asserts that a specific kind of drift is caught and
reported with an actionable fix.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from gold_bot import selfcheck as S


def test_report_is_ok_when_no_fatal_failure():
    r = S.Report()
    r.add("a", ok=True)
    r.add("b", ok=False, fatal=False, fix="warn only")
    assert r.ok
    assert len(r.failed) == 1
    assert r.broken == []


def test_report_is_not_ok_when_a_fatal_failure_exists():
    r = S.Report()
    r.add("a", ok=False, fix="do something")
    assert not r.ok
    assert "FAIL" in r.text()
    assert "→ do something" in r.text()


def test_warnings_are_labelled_WARN_not_FAIL():
    r = S.Report()
    r.add("warn", ok=False, fatal=False, detail="x", fix="y")
    txt = r.text()
    assert txt.startswith("[WARN]")
    assert "[FAIL]" not in txt


def test_missing_file_is_caught(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "ROOT", tmp_path)
    r = S.Report()
    S.check_files(r)
    assert not r.ok
    assert "missing" in r.text()


def test_compile_failure_is_caught(monkeypatch, tmp_path):
    pkg = tmp_path / "gold_bot"
    pkg.mkdir()
    (pkg / "broken.py").write_text("def f(:\n    pass\n")
    monkeypatch.setattr(S, "ROOT", tmp_path)
    r = S.Report()
    S.check_compiles(r)
    assert not r.ok
    assert "broken.py" in r.text()


def test_compile_pass_is_reported_on_the_real_tree():
    r = S.Report()
    S.check_compiles(r)
    assert r.ok, r.text()


def test_import_failure_is_caught(monkeypatch):
    real = __import__

    def fake(name, *a, **k):
        if name == "gold_bot.engine":
            raise ImportError("boom")
        return real(name, *a, **k)

    monkeypatch.setattr("builtins.__import__", fake)
    r = S.Report()
    S.check_imports(r)
    assert not r.ok
    assert "engine" in r.text()


def test_python_version_check_reports_both_outcomes(monkeypatch):
    r = S.Report()
    S.check_python(r)
    assert r.checks[0].ok is (sys.version_info >= (3, 11))


def test_network_is_skipped_without_the_flag():
    r = S.Report()
    S.check_network(r, enabled=False)
    assert r.ok
    assert "skipped" in r.checks[0].detail


def test_network_failure_is_a_warning_not_a_blocker(monkeypatch):
    from gold_bot import sources
    monkeypatch.setattr(sources, "probe",
                        lambda url, timeout=None: {"ok": False, "error": "blocked"})
    r = S.Report()
    S.check_network(r, enabled=True)
    assert not r.checks[0].ok
    assert r.ok                      # a network block must not block a run
    assert "keeps running" in r.checks[0].fix


def test_json_output_is_valid_and_complete():
    out = subprocess.run(
        [sys.executable, "-m", "gold_bot.selfcheck", "--json", "--no-tests"],
        capture_output=True, text=True, cwd=str(S.ROOT), timeout=180)
    doc = json.loads(out.stdout)
    assert set(doc) >= {"ok", "generated", "checks"}
    names = {c["name"] for c in doc["checks"]}
    assert "modules compile" in names
    assert "legacy fixture CSV loads" in names


def test_exit_code_reflects_sanity():
    """Exit 0 when sane, 1 when not — so this can gate a deploy."""
    out = subprocess.run(
        [sys.executable, "-m", "gold_bot.selfcheck", "--no-tests"],
        capture_output=True, text=True, cwd=str(S.ROOT), timeout=180)
    assert out.returncode in (0, 1)
    if out.returncode == 0:
        assert "RESULT: SANE" in out.stdout
    else:
        assert "BLOCKING PROBLEM" in out.stdout


def test_never_writes_to_the_live_csv():
    """Guard: this must stay read-only on data/GOLD_M5.csv."""
    p = Path(S.ROOT) / "data" / "GOLD_M5.csv"
    before = p.stat().st_mtime_ns, p.stat().st_size
    subprocess.run([sys.executable, "-m", "gold_bot.selfcheck", "--no-tests"],
                   capture_output=True, text=True, cwd=str(S.ROOT), timeout=180)
    after = p.stat().st_mtime_ns, p.stat().st_size
    assert before == after, "selfcheck modified the live data file"


def test_gap_sanity_check_uses_the_real_feed():
    r = S.Report()
    S.check_live_data(r)
    names = [c.name for c in r.checks]
    assert "gap rule sane on this feed" in names
    # The bundled fixture goes stale by design as the calendar advances; that
    # freshness WARN is not what this test is about and must not fail by date.
    unexpected = [c.name for c in r.checks
                  if not c.ok and c.name != "feed is current"]
    assert not unexpected, r.text()


def test_missing_pytest_is_a_skip_not_a_failure(monkeypatch):
    """REGRESSION: a production box without pytest reported
    '[FAIL] test suite (no output)' and blocked — while being perfectly sane.

    CPython writes 'No module named pytest' to *stderr*, which the original
    check never read. A diagnostic that hides the diagnosis reads as 'your
    tests are red' when the truth is 'you never ran them here'.
    """
    import subprocess as _sp

    class R:
        returncode = 1
        stdout = ""
        stderr = "/usr/bin/python3: No module named pytest\n"

    monkeypatch.setattr(_sp, "run", lambda *a, **k: R())
    r = S.Report()
    S.check_tests(r)
    c = r.checks[0]
    assert c.ok, "missing pytest must not fail the gate"
    assert not c.fatal
    assert "not installed" in c.detail
    assert r.ok


def test_a_genuinely_red_suite_still_blocks(monkeypatch):
    import subprocess as _sp

    class R:
        returncode = 1
        stdout = "1 failed, 234 passed in 5s\n"
        stderr = ""

    monkeypatch.setattr(_sp, "run", lambda *a, **k: R())
    r = S.Report()
    S.check_tests(r)
    assert not r.ok
    assert "1 failed" in r.checks[0].detail


def test_core_behaviour_check_runs_without_pytest():
    r = S.Report()
    S.check_core(r)
    c = r.checks[0]
    assert c.ok, c.detail
    assert "no pytest needed" in c.detail


def test_core_behaviour_failure_blocks(monkeypatch):
    from gold_bot import selftest

    class Bad:
        passed = 0
        failed = [("sizing", "size exceeds cap")]

    monkeypatch.setattr(selftest, "run", lambda: Bad())
    r = S.Report()
    S.check_core(r)
    assert not r.ok
    assert "sizing" in r.checks[0].detail


def test_bridge_check_reports_unconfigured_token(monkeypatch):
    import urllib.request

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"configured": False}).encode()

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: R())
    r = S.Report()
    S.check_bridge(r)
    assert not r.checks[0].ok and "GOLD_MT5_INGEST_TOKEN" in r.checks[0].detail
    assert r.checks[0].fatal is False and r.ok


def test_bridge_check_surfaces_the_server_hint_when_waiting(monkeypatch):
    import urllib.request

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps({"configured": True, "connected": False,
                               "hint": "The server restarted 5s ago and holds "
                                       "no snapshot yet"}).encode()

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: R())
    r = S.Report()
    S.check_bridge(r)
    c = [c for c in r.checks if c.name == "mt5 bridge delivering"][0]
    assert not c.ok and "restarted" in c.detail
    assert r.ok                      # waiting for the EA is a warning, not fatal


def test_cron_check_reports_missing_jobs(monkeypatch):
    import subprocess as _sp

    class R:
        returncode = 1
        stdout = ""
        stderr = "no crontab for user\n"

    monkeypatch.setattr(_sp, "run", lambda *a, **k: R())
    r = S.Report()
    S.check_cron(r)
    assert not r.checks[0].ok and r.checks[0].fatal is False
    assert "install_autosync" in r.checks[0].fix


def test_cron_check_catches_a_missing_script_path(monkeypatch, tmp_path):
    import subprocess as _sp

    good = tmp_path / "scripts"
    good.mkdir()
    (good / "autosync.sh").write_text("#!/usr/bin/env bash\n")
    (good / "restart_engine.sh").write_text("#!/usr/bin/env bash\n")

    class R:
        returncode = 0
        stdout = (
            "*/15 * * * * bash -c 'set -e; set -a; . /etc/gold-scalper/x.env; "
            f"set +a; exec bash {good}/autosync.sh' >> /x.log 2>&1 # scalper-autosync\n"
            "@reboot sleep 20; bash /tmp/moved/restart_engine.sh >> /x.log 2>&1 # tag\n"
        )
        stderr = ""

    monkeypatch.setattr(_sp, "run", lambda *a, **k: R())
    r = S.Report()
    S.check_cron(r)
    c = r.checks[0]
    assert not c.ok and "/tmp/moved/restart_engine.sh" in c.detail


def test_cron_check_flags_stale_autosync_log(monkeypatch, tmp_path):
    import subprocess as _sp
    monkeypatch.setattr(S, "ROOT", tmp_path)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "autosync.sh").write_text("#!/usr/bin/env bash\n")
    out = tmp_path / "out"
    out.mkdir()
    log = out / "autosync.log"
    log.write_text("x\n")
    import os
    old = 1700000000
    os.utime(log, (old, old))

    class R:
        returncode = 0
        stdout = (
            f"*/15 * * * * bash {scripts}/autosync.sh >> {out}/autosync.log 2>&1 # scalper-autosync\n"
        )
        stderr = ""

    monkeypatch.setattr(_sp, "run", lambda *a, **k: R())
    r = S.Report()
    S.check_cron(r)
    c = r.checks[0]
    assert not c.ok and "45 min" in c.fix
