"""Regression tests for ``scripts/check_wine_mt5.sh`` Python discovery.

The script runs on the MT5 server under Wine, which is not available here,
so these tests build a temporary fake Wine prefix (plain files) and put a
fake ``wine`` executable first on ``PATH``. The fake ``wine`` records the
interpreter it was handed and, like the real server failure, dies with
"No pyvenv.cfg file" when handed a venv launcher template/stub.

Covered: the exact reported layout (``Lib/venv/scripts/nt/python.exe``
inside a real ``Python311`` install must not win over the real
``python.exe`` beside it), deeply nested installs, venv-only prefixes
(fail without ever calling wine), a valid venv as fallback, real-install
markers beating a bare earlier-sorting copy, the preserved
``$HOME/.wine`` default, and the preserved no-python error.

Nothing here touches a real Wine prefix, MT5, or the network.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "check_wine_mt5.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="bash is required to run the check script"
)

FAKE_WINE = """#!/bin/sh
# Record the interpreter path (first argument) the script picked.
printf '%s\\n' "$1" >> "$FAKE_WINE_LOG"
# Emulate the server failure for venv launcher templates/stubs handed to us:
# Lib/venv/scripts/nt/python.exe and Scripts/python.exe with no pyvenv.cfg
# in the venv root both die with "No pyvenv.cfg file".
case "$1" in
  */Lib/venv/*|*/lib/venv/*|*/scripts/nt/*|*/Scripts/nt/*)
    echo "No pyvenv.cfg file" >&2
    exit 1
    ;;
esac
dir=$(dirname -- "$1")
base=$(basename -- "$dir" | tr '[:upper:]' '[:lower:]')
if [ "$base" = "scripts" ]; then
  if [ ! -f "$(dirname -- "$dir")/pyvenv.cfg" ]; then
    echo "No pyvenv.cfg file" >&2
    exit 1
  fi
fi
echo "fake wine: ran $1"
exit 0
"""


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake\n")
    return path


def real_install(prefix: Path, *parts: str, exe_name: str = "python.exe") -> Path:
    """Create a fake real Windows Python install: exe beside Lib/ and DLLs/."""
    install = prefix.joinpath(*parts)
    exe = touch(install / exe_name)
    (install / "Lib").mkdir(parents=True, exist_ok=True)
    (install / "DLLs").mkdir(parents=True, exist_ok=True)
    return exe


def run_check(tmp_path: Path, prefix: Path | None, home: Path | None = None):
    """Run the script against a fake prefix; return (result, wine_log_path)."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    wine = bin_dir / "wine"
    wine.write_text(FAKE_WINE, encoding="utf-8")
    wine.chmod(0o755)
    log = tmp_path / "wine-invocations.log"

    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(bin_dir), env.get("PATH", "")])
    env["FAKE_WINE_LOG"] = str(log)
    if prefix is not None:
        env["WINEPREFIX"] = str(prefix)
    else:
        env.pop("WINEPREFIX", None)
    if home is not None:
        env["HOME"] = str(home)

    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env=env,
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result, log


def wine_calls(log: Path) -> list[str]:
    if not log.exists():
        return []
    return [line for line in log.read_text(encoding="utf-8").splitlines() if line]


# ---------------------------------------------------------------------------
# the reported server layout
# ---------------------------------------------------------------------------
def test_real_python_wins_over_lib_venv_template(tmp_path):
    prefix = tmp_path / ".mt5"
    real = real_install(prefix, "drive_c", "Program Files", "Python311")
    # Ships inside every real install; the old `find ... | head -1` picked it.
    template = touch(
        prefix
        / "drive_c"
        / "Program Files"
        / "Python311"
        / "Lib"
        / "venv"
        / "scripts"
        / "nt"
        / "python.exe"
    )

    result, log = run_check(tmp_path, prefix)

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"WINEPREFIX={prefix}" in result.stdout
    assert f"python: {real}" in result.stdout
    assert wine_calls(log) == [str(real)]
    assert str(template) not in wine_calls(log)
    assert "No pyvenv.cfg file" not in result.stdout + result.stderr


def test_finds_deeply_nested_python_install(tmp_path):
    prefix = tmp_path / ".mt5"
    # Far deeper than the old three-level search reached; odd casing too.
    real = real_install(
        prefix,
        "drive_c",
        "users",
        "root",
        "AppData",
        "Local",
        "Programs",
        "Python",
        "Python311",
        exe_name="PYTHON.EXE",
    )
    # A shallower venv launcher must not shadow the deep real install.
    touch(
        prefix
        / "drive_c"
        / "Program Files"
        / "Python311"
        / "Lib"
        / "venv"
        / "scripts"
        / "nt"
        / "python.exe"
    )

    result, log = run_check(tmp_path, prefix)

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"python: {real}" in result.stdout
    assert wine_calls(log) == [str(real)]


def test_real_install_markers_beat_bare_earlier_copy(tmp_path):
    prefix = tmp_path / ".mt5"
    # Sorts first, but has no Lib/DLLs install markers beside it.
    touch(prefix / "drive_c" / "aaa" / "python.exe")
    real = real_install(prefix, "drive_c", "zzz", "Python311")

    result, log = run_check(tmp_path, prefix)

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"python: {real}" in result.stdout
    assert wine_calls(log) == [str(real)]


# ---------------------------------------------------------------------------
# venv launchers are never handed to wine
# ---------------------------------------------------------------------------
def test_only_venv_launchers_fail_without_calling_wine(tmp_path):
    prefix = tmp_path / ".mt5"
    touch(
        prefix
        / "drive_c"
        / "Program Files"
        / "Python311"
        / "Lib"
        / "venv"
        / "scripts"
        / "nt"
        / "python.exe"
    )
    # A venv Scripts stub with no pyvenv.cfg in its venv root.
    touch(prefix / "drive_c" / "goldvenv" / "Scripts" / "python.exe")

    result, log = run_check(tmp_path, prefix)

    assert result.returncode == 1
    assert "FAIL: no Windows python.exe in the prefix." in result.stdout
    assert "Install Python 3.11 (Windows amd64) with wine" in result.stdout
    assert wine_calls(log) == []


def test_valid_venv_python_used_when_no_real_install(tmp_path):
    prefix = tmp_path / ".mt5"
    venv_root = prefix / "drive_c" / "goldvenv"
    venv_python = touch(venv_root / "Scripts" / "python.exe")
    touch(venv_root / "pyvenv.cfg")

    result, log = run_check(tmp_path, prefix)

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"python: {venv_python}" in result.stdout
    assert wine_calls(log) == [str(venv_python)]


# ---------------------------------------------------------------------------
# preserved defaults and errors
# ---------------------------------------------------------------------------
def test_no_python_preserves_error_and_skips_wine(tmp_path):
    prefix = tmp_path / ".mt5"
    (prefix / "drive_c").mkdir(parents=True)

    result, log = run_check(tmp_path, prefix)

    assert result.returncode == 1
    assert "FAIL: no Windows python.exe in the prefix." in result.stdout
    assert "Install Python 3.11 (Windows amd64) with wine" in result.stdout
    assert wine_calls(log) == []


def test_default_wineprefix_is_home_dot_wine(tmp_path):
    home = tmp_path / "home"
    real = real_install(home, ".wine", "drive_c", "Program Files", "Python311")

    result, log = run_check(tmp_path, prefix=None, home=home)

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"WINEPREFIX={home / '.wine'}" in result.stdout
    assert f"python: {real}" in result.stdout
    assert wine_calls(log) == [str(real)]


def test_script_stays_read_only():
    source = SCRIPT.read_text(encoding="utf-8")
    # No order-placement tokens (built dynamically, as in the other tests).
    for token in ("order_" + "send", "order_" + "check", "order_" + "modify",
                  "positions_" + "close", "trade_" + "request"):
        assert token not in source
    # The existing read-only MetaTrader5 check is still the payload.
    assert "import MetaTrader5 as mt5" in source
    assert "mt5.initialize()" in source
    assert "mt5.shutdown()" in source
