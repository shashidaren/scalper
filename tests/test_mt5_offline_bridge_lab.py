#!/usr/bin/env python3
"""Hermetic preflight tests for the incident-only offline bridge helper.

No Docker daemon, network, credentials, or trading state are used. These tests
exercise early fail-closed paths and parse embedded Python; they do not replace
an on-host Docker integration test.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "mt5_offline_bridge_lab.sh"
HASH = "a" * 64
ARGS = ["image", "installation", "bridge", "client", HASH, HASH]


class OfflineLabTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.log = root / "docker.log"
        docker = root / "docker"
        docker.write_text(
            '#!/bin/sh\n'
            'echo "$*" >> "$MOCK_DOCKER_LOG"\n'
            'if [ "$1" = inspect ]; then\n'
            '  for arg in "$@"; do last=$arg; done\n'
            '  case "$*" in *".Id"*) echo "$last"; exit 0;; esac\n'
            '  if [ "$last" = mt5 ] && [ "${MOCK_MT5_RUNNING:-0}" = 1 ]; then\n'
            '    echo true\n'
            '  else echo false; fi\n'
            '  exit 0\n'
            'fi\n'
            'echo "unexpected docker command" >&2\n'
            'exit 99\n'
        )
        docker.chmod(0o755)
        systemctl = root / "systemctl"
        systemctl.write_text('#!/bin/sh\necho "${MOCK_SERVICE_STATE:-failed}"\n')
        systemctl.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{root}:/usr/bin:/bin", MOCK_DOCKER_LOG=str(self.log))

    def run_script(self, *args: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True,
                              text=True, env=dict(self.env, **extra), timeout=10)

    def docker_commands(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_shell_and_embedded_python_parse(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
        source = SCRIPT.read_text()
        snippets = re.findall(r"<<'PY'\n(.*?)\nPY", source, re.S)
        snippets += re.findall(r"python3 -c '\n(.*?)\n'(?=\s)", source, re.S)
        self.assertEqual(len(snippets), 5)
        for snippet in snippets:
            ast.parse(snippet)

    def test_client_reaches_initialize_with_classic_service(self):
        """Execute the embedded client against a fake RPyC API, without sockets."""
        package = Path(self.tmp.name) / "rpyc"
        (package / "core").mkdir(parents=True)
        (package / "core" / "__init__.py").write_text("")
        (package / "core" / "service.py").write_text(
            "class ClassicService: pass\nclass SlaveService: pass\n")
        (package / "__init__.py").write_text(r'''
from .core.service import ClassicService
__version__ = "fake"
class MT5:
    def initialize(self, path, **kwargs):
        assert path == r'C:\MT5\terminal64.exe'
        assert kwargs == {'timeout': 10000, 'portable': True}
        return True
    def version(self):
        return (1, 2, 3)
class Modules:
    MetaTrader5 = MT5()
class Conn:
    def __init__(self, service):
        if service is ClassicService:
            self.modules = Modules()
    def ping(self, timeout):
        assert timeout == 5
    def close(self):
        pass
def connect(host, port, service=None, config=None):
    assert (host, port) == ('127.0.0.1', 18812)
    assert service is None or service is ClassicService
    assert config == {'sync_request_timeout': 5 if service is None else 15}
    return Conn(service)
''')
        snippets = re.findall(r"<<'PY'\n(.*?)\nPY", SCRIPT.read_text(), re.S)
        client = snippets[-1]
        result = subprocess.run([sys.executable, "-B", "-c", client], text=True,
                                capture_output=True, timeout=10,
                                env=dict(self.env, PYTHONPATH=self.tmp.name))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for marker in ("BASIC_PING: OK", "CLASSIC_SERVICE_CONNECT: OK",
                       "MT5_MODULE: imported", "MT5_INITIALIZE: OK", "MT5_VERSION:"):
            self.assertIn(marker, result.stdout)

    def test_usage_and_invalid_hash_do_not_call_docker(self):
        self.assertEqual(self.run_script().returncode, 2)
        bad = self.run_script(*ARGS[:-1], "not-a-hash")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("invalid SHA-256", bad.stderr)
        self.assertEqual(self.docker_commands(), [])

    def test_running_production_aborts_before_creation(self):
        result = self.run_script(*ARGS, MOCK_MT5_RUNNING="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mt5 is running", result.stderr)
        self.assertEqual(len(self.docker_commands()), 1)
        self.assertTrue(self.docker_commands()[0].startswith("inspect "))

    def test_production_container_cannot_be_used_as_source(self):
        result = self.run_script("image", "mt5", "bridge", "client", HASH, HASH)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("production container cannot be a lab source", result.stderr)
        self.assertTrue(all(c.startswith("inspect ") for c in self.docker_commands()))

    def test_active_bot_aborts_before_creation(self):
        result = self.run_script(*ARGS, MOCK_SERVICE_STATE="active")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scalper-bot is active", result.stderr)
        commands = self.docker_commands()
        self.assertEqual(len(commands), 6)
        self.assertTrue(all(c.startswith("inspect ") for c in commands))


if __name__ == "__main__":
    unittest.main()
