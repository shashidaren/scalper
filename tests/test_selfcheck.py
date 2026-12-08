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
    assert "live CSV loads" in names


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
    assert all(c.ok for c in r.checks), r.text()
