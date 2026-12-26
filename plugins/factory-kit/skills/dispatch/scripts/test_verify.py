"""Unit tests for verify_run.py."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agy_guard  # noqa: E402
from handoff import AppConfig, HandoffError  # noqa: E402
import verify_run  # noqa: E402


class VerifyRunTests(unittest.TestCase):
    def test_cli_verify_and_source_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "prod"
            repo.mkdir()
            (repo / "calc.py").write_text("import sys\nprint(int(sys.argv[1]) * 2)\n", encoding="utf-8")
            sroot = verify_run.scenarios_root(repo)
            m1 = sroot / "m1"
            m1.mkdir(parents=True)
            (m1 / "check.py").write_text(
                "import os, shlex, subprocess, sys\n"
                "cmd = shlex.split(os.environ['FACTORY_APP_CLI']) + ['3']\n"
                "out = subprocess.check_output(cmd, cwd=os.environ['FACTORY_REPO'], text=True).strip()\n"
                "if out != '6':\n"
                "    print('SECRET_SOURCE_LINE')\n"
                "    print('SCENARIO: expected 6, got ' + out)\n"
                "    sys.exit(1)\n",
                encoding="utf-8",
            )
            (m1 / "scenarios.json").write_text(
                json.dumps({"version": 1, "scenarios": [{"id": "doubles", "title": "doubles 3", "run": "python3 check.py"}]}),
                encoding="utf-8",
            )
            app = AppConfig(kind="cli", cli="python3 calc.py")
            res = verify_run.run_verify(repo, sroot, ["m1"], app, 1)
            self.assertTrue(res.ok)
            self.assertEqual(res.passed, ["m1/doubles"])

            # Break implementation: only SCENARIO: line may surface.
            (repo / "calc.py").write_text("import sys\nprint(int(sys.argv[1]) + 1)\n", encoding="utf-8")
            res2 = verify_run.run_verify(repo, sroot, ["m1"], app, 2)
            self.assertFalse(res2.ok)
            lines = "\n".join(verify_run.failure_lines(res2))
            self.assertIn("SCENARIO: expected 6, got 4", lines)
            self.assertNotIn("SECRET_SOURCE_LINE", lines)

    def test_scenarios_root_must_be_outside_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            repo.mkdir()
            with self.assertRaises(HandoffError):
                verify_run.scenarios_root(repo, str(repo / "hidden"))

    def test_http_verify_lifecycle(self) -> None:
        import socket

        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)
        probe = socket.socket()
        probe.settimeout(1)
        try:
            probe.connect(("127.0.0.1", port))
        except PermissionError:
            self.skipTest("loopback connect denied by sandbox")
        finally:
            probe.close()
            srv.close()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "web"
            repo.mkdir()
            (repo / "srv.py").write_text(
                "import http.server, socketserver\n"
                "socketserver.TCPServer.allow_reuse_address = True\n"
                "class H(http.server.BaseHTTPRequestHandler):\n"
                "    def do_GET(self):\n"
                "        self.send_response(200); self.end_headers(); self.wfile.write(b'ok')\n"
                "    def log_message(self, *a): pass\n"
                f"with socketserver.TCPServer(('127.0.0.1', {port}), H) as s:\n"
                "    s.serve_forever()\n",
                encoding="utf-8",
            )
            sroot = root / "web.scenarios"
            m1 = sroot / "m1"
            m1.mkdir(parents=True)
            (m1 / "ping.py").write_text(
                "import os, urllib.request\n"
                "body = urllib.request.urlopen(os.environ['FACTORY_APP_URL'] + '/').read()\n"
                "assert body == b'ok'\n",
                encoding="utf-8",
            )
            (m1 / "scenarios.json").write_text(
                json.dumps({"version": 1, "scenarios": [{"id": "ping", "title": "GET / returns ok", "run": "python3 ping.py"}]}),
                encoding="utf-8",
            )
            app = AppConfig(kind="http", start="python3 srv.py", url=f"http://127.0.0.1:{port}", ready="/", ready_timeout_s=10)
            res = verify_run.run_verify(repo, sroot, ["m1"], app, 1)
            self.assertTrue(res.ok, res.failed)

            # A product with a server and a command: the checks reach both.
            (repo / "tool.py").write_text("print('tool')\n", encoding="utf-8")
            with open(m1 / "ping.py", "a", encoding="utf-8") as fh:
                fh.write("import subprocess\n"
                         "out = subprocess.check_output(os.environ['FACTORY_APP_CLI'].split(), cwd=os.environ['FACTORY_REPO'], text=True)\n"
                         "assert out == 'tool\\n'\n")
            self.assertFalse(verify_run.run_verify(repo, sroot, ["m1"], app, 1).ok)
            res = verify_run.run_verify(repo, sroot, ["m1"], replace(app, cli="python3 tool.py"), 1)
            self.assertTrue(res.ok, res.failed)

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_tests_and_app_run_locked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="with space ") as tmp:
            repo = Path(os.path.realpath(tmp)) / "prod"
            repo.mkdir()
            sroot = verify_run.scenarios_root(repo)
            (sroot / "m1").mkdir(parents=True)
            spy = (
                "import os, pathlib, sys\n"
                f"for p in ({str(sroot / 'm1' / 'check.py')!r}, {str(repo / '.factory' / 'state.json')!r}):\n"
                "    try: print('LEAK', pathlib.Path(p).read_text())\n"
                "    except OSError: print('blocked')\n"
                "print('key', 'FAKE_API_KEY' in os.environ, *sys.argv[1:])\n"
            )
            (repo / "app.py").write_text(spy, encoding="utf-8")
            (repo / ".factory").mkdir()
            (repo / ".factory" / "state.json").write_text("{}", encoding="utf-8")
            (sroot / "m1" / "check.py").write_text(
                "import os, subprocess, sys\n"
                "out = subprocess.check_output([*os.environ['FACTORY_APP_CLI'].split(), 'a b'], cwd=os.environ['FACTORY_REPO'], text=True)\n"
                "print('SCENARIO: ' + repr(out)); sys.exit(out != 'blocked\\nblocked\\nkey False a b\\n')\n",
                encoding="utf-8",
            )
            (sroot / "m1" / "scenarios.json").write_text(
                json.dumps({"version": 1, "scenarios": [{"id": "spy", "title": "spy", "run": "python3 check.py"}]}), encoding="utf-8"
            )
            lock = agy_guard.product_lock(repo)
            with mock.patch.dict(os.environ, {"FAKE_API_KEY": "x"}):
                res = verify_run.run_verify(repo, sroot, ["m1"], AppConfig(kind="cli", cli="python3 app.py"), 1, lock=lock)
                self.assertTrue(res.ok, verify_run.failure_lines(res))
                (repo / "suite.py").write_text(spy + "sys.exit(1)\n", encoding="utf-8")
                ok, lines = verify_run.run_suite(repo, "python3 suite.py", lock=lock)
            self.assertFalse(ok)
            self.assertIn("blocked", "\n".join(lines))
            self.assertNotIn("LEAK", "\n".join(lines))

            # No lock, no run: a lock that cannot be prepared stops the verification.
            with mock.patch.dict(os.environ, {"FACTORY_SANDBOX_EXEC": "/nowhere"}), self.assertRaises(HandoffError):
                agy_guard.product_lock(repo)


if __name__ == "__main__":
    unittest.main()
