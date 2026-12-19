"""Tests for scenarios.py and verify.py. Temp dirs only, standard library only.

Run command:
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_verify.py
"""
from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scenarios  # noqa: E402
import verify  # noqa: E402
from scenarios import App, ScenarioError  # noqa: E402

PASS_PY = "import sys\nsys.exit(0)\n"
SERVER_PY = (
    "import http.server, os, socketserver, sys\n"
    "open(sys.argv[2], 'w').write(str(os.getpid()))\n"
    "class S(http.server.HTTPServer):\n"
    "    def server_bind(self):\n"
    "        socketserver.TCPServer.server_bind(self)  # skip getfqdn: slow on some hosts\n"
    "        self.server_name, self.server_port = '127.0.0.1', self.server_address[1]\n"
    "class H(http.server.BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        self.send_response(200 if self.path in ('/', '/hello') else 404)\n"
    "        self.end_headers()\n"
    "        self.wfile.write(b'hi')\n"
    "    def log_message(self, *a):\n"
    "        pass\n"
    "S(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n"
)
HTTP_PY = (
    "import os, sys, urllib.request\n"
    "body = urllib.request.urlopen(os.environ['FACTORY_APP_URL'] + '/hello', timeout=5).read()\n"
    "if body != b'hi':\n"
    "    print('SCENARIO: expected hi, got %r' % body)\n"
    "    sys.exit(1)\n"
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_dead(pid: int) -> bool:
    for _ in range(50):
        if not alive(pid):
            return True
        time.sleep(0.1)
    return False


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.root = self.tmp / "repo.scenarios"

    def milestone(self, mid: str, specs: dict[str, str], title: str = "a check") -> Path:
        mdir = self.root / mid
        mdir.mkdir(parents=True, exist_ok=True)
        entries = []
        for sid, source in specs.items():
            fname = sid.replace("-", "_") + ".py"
            (mdir / fname).write_text(source, encoding="utf-8")
            entries.append({"id": sid, "title": f"{title} {sid}", "run": f"python3 {fname}"})
        (mdir / "scenarios.json").write_text(json.dumps({"version": 1, "scenarios": entries}), encoding="utf-8")
        return mdir

    def cli_app(self) -> App:
        return App("cli", "python3 -m tally", "", "", "", "", 0.0)

    def http_app(self, port: int, start: str, ready_timeout_s: float = 10.0) -> App:
        return App("http", "", start, "", f"http://127.0.0.1:{port}", "/", ready_timeout_s)


class ScenarioTests(Base):
    def test_scenarios_root_default_and_inside_repo(self) -> None:
        self.assertEqual(scenarios.scenarios_root(self.repo, None), self.root)
        explicit = self.tmp / "elsewhere"
        self.assertEqual(scenarios.scenarios_root(self.repo, str(explicit)), explicit)
        with self.assertRaises(ValueError):
            scenarios.scenarios_root(self.repo, str(self.repo / "hidden"))
        with self.assertRaises(ValueError):
            scenarios.scenarios_root(self.repo, str(self.repo))

    def test_manifest_valid(self) -> None:
        mdir = self.milestone("m1", {"counts-words": PASS_PY})
        found = scenarios.load_manifest(mdir)
        self.assertEqual([s.id for s in found], ["counts-words"])
        self.assertEqual(found[0].run, "python3 counts_words.py")

    def test_manifest_errors(self) -> None:
        mdir = self.milestone("m1", {"a-one": PASS_PY})
        path = mdir / "scenarios.json"

        def put(entries: object, version: int = 1) -> None:
            path.write_text(json.dumps({"version": version, "scenarios": entries}), encoding="utf-8")

        good = {"id": "a-one", "title": "t", "run": "python3 a_one.py"}
        cases = {
            "empty list": [],
            "too many": [dict(good, id=f"s-{i}") for i in range(scenarios.MAX_SCENARIOS + 1)],
            "duplicate id": [good, dict(good)],
            "bad id": [dict(good, id="Bad_Id")],
            "multi-line title": [dict(good, title="a\nb")],
            "missing script": [dict(good, run="python3 nope.py")],
            "dotdot": [dict(good, run="python3 ../a_one.py")],
            "unsplittable": [dict(good, run="python3 'a_one.py")],
            "no run": [{"id": "a-one", "title": "t"}],
        }
        for name, entries in cases.items():
            with self.subTest(name):
                put(entries)
                with self.assertRaises(ScenarioError):
                    scenarios.load_manifest(mdir)
        put([good], version=2)
        with self.assertRaises(ScenarioError):
            scenarios.load_manifest(mdir)
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ScenarioError):
            scenarios.load_manifest(mdir)
        path.unlink()
        with self.assertRaises(ScenarioError):
            scenarios.load_manifest(mdir)

    def test_manifest_errors_never_carry_the_path(self) -> None:
        mdir = self.milestone("m1", {"a-one": PASS_PY})
        path = mdir / "scenarios.json"
        for text in (None, "{not json"):
            if text is None:
                path.unlink()
            else:
                path.write_text(text, encoding="utf-8")
            with self.assertRaises(ScenarioError) as ctx:
                scenarios.load_manifest(mdir)
            self.assertIn("scenarios.json", str(ctx.exception))
            self.assertNotIn(str(self.root), str(ctx.exception))
            self.assertNotIn(str(self.tmp), str(ctx.exception))

    def test_manifest_title_cap(self) -> None:
        mdir = self.milestone("m1", {"a-one": PASS_PY})
        path = mdir / "scenarios.json"
        entry = {"id": "a-one", "title": "t" * scenarios.MAX_TITLE_CHARS, "run": "python3 a_one.py"}
        path.write_text(json.dumps({"version": 1, "scenarios": [entry]}), encoding="utf-8")
        self.assertEqual(len(scenarios.load_manifest(mdir)[0].title), 200)
        entry["title"] += "t"
        path.write_text(json.dumps({"version": 1, "scenarios": [entry]}), encoding="utf-8")
        with self.assertRaises(ScenarioError):
            scenarios.load_manifest(mdir)

    def test_parse_app(self) -> None:
        cli = 'x\n```json factory-app\n{"kind": "cli", "cli": "python3 -m tally"}\n```\n'
        app = scenarios.parse_app(cli)
        self.assertEqual((app.kind, app.cli), ("cli", "python3 -m tally"))
        http = ('```json factory-app\n{"kind": "http", "start": "npm run start", '
                '"url": "http://localhost:4173/"}\n```\n')
        app = scenarios.parse_app(http)
        self.assertEqual((app.kind, app.url, app.ready, app.ready_timeout_s, app.build),
                         ("http", "http://localhost:4173", "/", 60.0, ""))

    def test_parse_app_errors(self) -> None:
        def block(obj: object) -> str:
            return "```json factory-app\n" + json.dumps(obj) + "\n```\n"

        bad = {
            "none": "no block here",
            "two": block({"kind": "cli", "cli": "x"}) * 2,
            "bad json": "```json factory-app\n{oops\n```\n",
            "kind": block({"kind": "gui"}),
            "cli missing": block({"kind": "cli"}),
            "http no start": block({"kind": "http", "url": "http://127.0.0.1:1234"}),
            "remote host": block({"kind": "http", "start": "x", "url": "http://example.com:80"}),
            "no port": block({"kind": "http", "start": "x", "url": "http://127.0.0.1"}),
            "timeout too big": block({"kind": "http", "start": "x", "url": "http://127.0.0.1:80",
                                      "ready_timeout_s": 301}),
            "ready no slash": block({"kind": "http", "start": "x", "url": "http://127.0.0.1:80",
                                     "ready": "health"}),
        }
        for name, text in bad.items():
            with self.subTest(name):
                with self.assertRaises(ScenarioError):
                    scenarios.parse_app(text)


class VerifyCliTests(Base):
    def test_cli_pass_writes_verify_json(self) -> None:
        self.milestone("m1", {"ok-one": PASS_PY})
        result = verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1)
        self.assertTrue(result.ok)
        self.assertEqual(result.passed, ["m1/ok-one"])
        report = json.loads((self.root / "m1" / "runs" / "verify-1.json").read_text(encoding="utf-8"))
        self.assertTrue(report["ok"])
        self.assertFalse((self.root / "app.json").exists())

    def test_cli_fail_keeps_only_scenario_lines(self) -> None:
        source = ("import sys\nprint('SCENARIO: expected 4, got 3')\n"
                  "print('SECRET source line')\nraise RuntimeError('boom')\n")
        self.milestone("m1", {"bad-one": source})
        result = verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1)
        self.assertFalse(result.ok)
        self.assertEqual(result.failed[0]["id"], "m1/bad-one")
        self.assertEqual(result.failed[0]["lines"], ["SCENARIO: expected 4, got 3"])
        self.assertNotIn("SECRET", json.dumps(result.failed))
        log = (self.root / "m1" / "runs" / "bad-one-1.log").read_text(encoding="utf-8")
        self.assertIn("Traceback", log)
        self.assertNotIn("Traceback", (self.root / "m1" / "runs" / "verify-1.json").read_text(encoding="utf-8"))

    def test_scenario_lines_capped(self) -> None:
        source = "import sys\nfor i in range(9):\n    print('SCENARIO: ' + 'x' * 500)\nsys.exit(1)\n"
        self.milestone("m1", {"loud": source})
        result = verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1)
        lines = result.failed[0]["lines"]
        self.assertEqual(len(lines), 5)
        self.assertTrue(all(len(ln) <= 200 for ln in lines))

    def test_timeout(self) -> None:
        self.milestone("m1", {"slow": "import time\ntime.sleep(30)\n"})
        t0 = time.monotonic()
        result = verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1, scenario_timeout_s=1)
        self.assertLess(time.monotonic() - t0, 15)
        self.assertEqual(result.failed[0]["lines"], ["SCENARIO: timed out after 1 s"])

    def test_no_scenario_line_gives_exit_code(self) -> None:
        self.milestone("m1", {"plain": "import sys\nprint('no marker')\nsys.exit(3)\n"})
        result = verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1)
        self.assertEqual(result.failed[0]["lines"], ["SCENARIO: exited 3"])

    def test_env_has_repo_and_cli(self) -> None:
        source = ("import os, sys\n"
                  f"ok = os.environ['FACTORY_REPO'] == {str(self.repo)!r} "
                  "and os.environ['FACTORY_APP_CLI'] == 'python3 -m tally' "
                  "and 'FACTORY_APP_URL' not in os.environ\n"
                  "sys.exit(0 if ok else 1)\n")
        self.milestone("m1", {"env-check": source})
        self.assertTrue(verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1).ok)

    def test_earlier_milestones_run_too(self) -> None:
        self.milestone("m1", {"first": PASS_PY})
        self.milestone("m2", {"second": PASS_PY})
        result = verify.run_verify(self.repo, self.root, ["m1", "m2"], self.cli_app(), 2)
        self.assertEqual(result.passed, ["m1/first", "m2/second"])
        self.assertTrue((self.root / "m2" / "runs" / "verify-2.json").is_file())
        self.milestone("m1", {"first": "print('SCENARIO: regressed')\nraise SystemExit(1)\n"})
        result = verify.run_verify(self.repo, self.root, ["m1", "m2"], self.cli_app(), 3)
        self.assertEqual([f["id"] for f in result.failed], ["m1/first"])
        self.assertEqual(result.passed, ["m2/second"])

    def test_missing_manifest_is_a_failure(self) -> None:
        self.milestone("m2", {"second": PASS_PY})
        result = verify.run_verify(self.repo, self.root, ["m1", "m2"], self.cli_app(), 1)
        self.assertFalse(result.ok)
        self.assertEqual(result.failed[0]["id"], "m1")
        self.assertEqual(result.passed, ["m2/second"])

    def test_stale_app_group_killed(self) -> None:
        self.milestone("m1", {"ok-one": PASS_PY})
        # a stand-in that keeps its name: a Homebrew python re-executes itself as Python.app after start
        stale = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        self.addCleanup(lambda: (stale.poll() is None) and stale.kill())
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "app.json").write_text(  # an old record: no `start`
            json.dumps({"pid": stale.pid, "pgid": stale.pid, "argv0": "/bin/sleep"}), encoding="utf-8")
        verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1)
        self.assertFalse((self.root / "app.json").exists())
        self.assertTrue(wait_dead(stale.pid))

    def _reexec_stale(self) -> subprocess.Popen:
        """A group leader whose ps command no longer names the binary it was started with."""
        script = self.tmp / "reexec.py"
        script.write_text("import os\nos.execv('/bin/sleep', ['sleep', '60'])\n", encoding="utf-8")
        stale = subprocess.Popen([sys.executable, str(script)], start_new_session=True)
        self.addCleanup(lambda: (stale.kill(), stale.wait()))
        for _ in range(100):
            ps = subprocess.run(["ps", "-o", "command=", "-p", str(stale.pid)],
                                capture_output=True, text=True).stdout
            if ps.strip().startswith("sleep") or "/bin/sleep" in ps:
                break
            time.sleep(0.05)
        else:
            self.fail("the stale app did not re-exec")
        time.sleep(1.1)  # well past the start, as after a real crash
        return stale

    def test_stale_app_killed_after_reexec_changed_its_command(self) -> None:
        self.milestone("m1", {"ok-one": PASS_PY})
        stale = self._reexec_stale()
        self.assertFalse(verify.runner.orphan_alive(stale.pid, stale.pid, "python3"))
        start = verify._proc_start(stale.pid)
        self.assertTrue(start)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "app.json").write_text(json.dumps(
            {"pid": stale.pid, "pgid": stale.pid, "argv0": "python3", "start": start}), encoding="utf-8")
        verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1)
        self.assertFalse((self.root / "app.json").exists())
        self.assertTrue(wait_dead(stale.pid))

    def test_stale_app_start_time_is_timezone_independent(self) -> None:
        stale = self._reexec_stale()
        with mock.patch.dict(os.environ, {"TZ": "Pacific/Auckland"}):
            start = verify._proc_start(stale.pid)
        self.assertTrue(start)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "app.json").write_text(json.dumps(
            {"pid": stale.pid, "pgid": stale.pid, "argv0": "python3", "start": start}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"TZ": "America/Los_Angeles"}):
            self.assertEqual(verify._proc_start(stale.pid), start)
            verify.stop_orphan_app(self.root)
        self.assertFalse((self.root / "app.json").exists())
        self.assertTrue(wait_dead(stale.pid))

    def test_stale_app_with_reused_pid_is_not_killed(self) -> None:
        self.milestone("m1", {"ok-one": PASS_PY})
        other = self._reexec_stale()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "app.json").write_text(json.dumps(
            {"pid": other.pid, "pgid": other.pid, "argv0": "sleep",
             "start": "Mon Jan  1 00:00:00 2001"}), encoding="utf-8")
        verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1)
        self.assertFalse((self.root / "app.json").exists())
        self.assertIsNone(other.poll())
        self.assertTrue(alive(other.pid))

    def test_stale_app_json_for_another_command_is_not_killed(self) -> None:
        self.milestone("m1", {"ok-one": PASS_PY})
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                 start_new_session=True)
        self.addCleanup(lambda: (other.kill(), other.wait()))
        self.root.mkdir(parents=True, exist_ok=True)
        for record in ({"pid": other.pid, "pgid": other.pid, "argv0": "definitely-not-this-binary"},
                       {"pid": other.pid, "pgid": other.pid}):
            (self.root / "app.json").write_text(json.dumps(record), encoding="utf-8")
            verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1)
            self.assertFalse((self.root / "app.json").exists())
            self.assertIsNone(other.poll())
            self.assertTrue(alive(other.pid))

    def test_app_json_records_argv0(self) -> None:
        self.milestone("m1", {"ok-one": PASS_PY})
        port = free_port()
        seen: dict = {}
        real = verify._wait_ready

        def spy(proc, app):
            seen.update(json.loads((self.root / "app.json").read_text(encoding="utf-8")))
            return real(proc, app)

        server = self.tmp / "server.py"
        server.write_text(SERVER_PY, encoding="utf-8")
        start = f"{shlex.quote(sys.executable)} {shlex.quote(str(server))} {port} {shlex.quote(str(self.tmp / 'p'))}"
        with mock.patch.object(verify, "_wait_ready", spy):
            verify.run_verify(self.repo, self.root, ["m1"], self.http_app(port, start), 1)
        self.assertEqual(seen["argv0"], sys.executable)
        self.assertTrue(seen["start"])
        self.assertEqual(seen["pid"], seen["pgid"])

    def test_timeout_with_detached_child_holding_the_pipe_returns(self) -> None:
        pidfile = self.tmp / "detached.pid"
        source = ("import subprocess, sys, time\n"
                  "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)'],\n"
                  "                     start_new_session=True)\n"
                  f"open({str(pidfile)!r}, 'w').write(str(c.pid))\n"
                  "time.sleep(60)\n")
        self.milestone("m1", {"slow": source})

        def reap() -> None:
            try:
                os.kill(int(pidfile.read_text(encoding="utf-8")), 9)
            except (OSError, ValueError):
                pass

        self.addCleanup(reap)
        t0 = time.monotonic()
        with mock.patch.object(verify, "KILL_GRACE_S", 1.0):
            result = verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1, scenario_timeout_s=2)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertEqual(result.failed[0]["lines"], ["SCENARIO: timed out after 2 s"])

    def test_timeout_kills_scenario_children(self) -> None:
        pidfile = self.tmp / "child.pid"
        source = ("import subprocess, sys, time\n"
                  "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                  f"open({str(pidfile)!r}, 'w').write(str(c.pid))\n"
                  "time.sleep(60)\n")
        self.milestone("m1", {"slow": source})
        result = verify.run_verify(self.repo, self.root, ["m1"], self.cli_app(), 1, scenario_timeout_s=2)
        self.assertEqual(result.failed[0]["lines"], ["SCENARIO: timed out after 2 s"])
        self.assertTrue(wait_dead(int(pidfile.read_text(encoding="utf-8"))))

    def test_stop_orphan_app_ignores_garbage(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "app.json").write_text("not json", encoding="utf-8")
        verify.stop_orphan_app(self.root)
        self.assertFalse((self.root / "app.json").exists())
        verify.stop_orphan_app(self.root)  # absent file is fine


class VerifyHttpTests(Base):
    def server_cmd(self, port: int) -> tuple[str, Path]:
        server = self.tmp / "server.py"
        server.write_text(SERVER_PY, encoding="utf-8")
        pidfile = self.tmp / "server.pid"
        return f"{shlex.quote(sys.executable)} {shlex.quote(str(server))} {port} {shlex.quote(str(pidfile))}", pidfile

    def test_http_ready_pass_and_group_gone(self) -> None:
        self.milestone("m1", {"says-hi": HTTP_PY})
        port = free_port()
        start, pidfile = self.server_cmd(port)
        result = verify.run_verify(self.repo, self.root, ["m1"], self.http_app(port, start), 1)
        self.assertTrue(result.ok, result.failed)
        self.assertFalse((self.root / "app.json").exists())
        self.assertTrue(wait_dead(int(pidfile.read_text(encoding="utf-8"))))
        self.assertTrue((self.root / "m1" / "runs" / "app-1.log").is_file())

    def test_http_scenario_fail_still_stops_app(self) -> None:
        self.milestone("m1", {"says-hi": HTTP_PY.replace("b'hi'", "b'nope'")})
        port = free_port()
        start, pidfile = self.server_cmd(port)
        result = verify.run_verify(self.repo, self.root, ["m1"], self.http_app(port, start), 1)
        self.assertEqual(result.failed[0]["lines"], ["SCENARIO: expected hi, got b'hi'"])
        self.assertTrue(wait_dead(int(pidfile.read_text(encoding="utf-8"))))

    def test_http_never_ready(self) -> None:
        self.milestone("m1", {"says-hi": HTTP_PY})
        port = free_port()
        start = f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(60)'"
        result = verify.run_verify(self.repo, self.root, ["m1"], self.http_app(port, start, 1), 1)
        self.assertFalse(result.ok)
        self.assertEqual(result.passed, [])
        self.assertEqual(result.failed[0]["id"], "app")
        self.assertEqual(result.failed[0]["lines"], [f"app: not ready at http://127.0.0.1:{port} after 1 s"])
        self.assertFalse((self.root / "app.json").exists())

    def test_http_port_in_use(self) -> None:
        self.milestone("m1", {"says-hi": HTTP_PY})
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            result = verify.run_verify(self.repo, self.root, ["m1"], self.http_app(port, "true"), 1)
        self.assertEqual(result.failed[0]["lines"], [f"app: 127.0.0.1:{port} in use before start"])

    def test_build_timeout_kills_build_children(self) -> None:
        self.milestone("m1", {"says-hi": HTTP_PY})
        pidfile = self.tmp / "build-child.pid"
        build = self.tmp / "build.py"
        build.write_text("import subprocess, sys, time\n"
                         "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                         "open(sys.argv[1], 'w').write(str(c.pid))\n"
                         "time.sleep(60)\n", encoding="utf-8")
        port = free_port()
        app = self.http_app(port, "true")
        app.build = f"{shlex.quote(sys.executable)} {shlex.quote(str(build))} {shlex.quote(str(pidfile))}"
        result = verify.run_verify(self.repo, self.root, ["m1"], app, 1, build_timeout_s=2)
        self.assertEqual(result.failed[0]["lines"], ["app: build timed out after 2 s"])
        self.assertTrue(wait_dead(int(pidfile.read_text(encoding="utf-8"))))

    def test_ready_poll_ignores_proxy_env(self) -> None:
        hits: list[bytes] = []
        proxy = socket.socket()
        proxy.bind(("127.0.0.1", 0))
        proxy.listen(5)
        self.addCleanup(proxy.close)

        def serve() -> None:
            while True:
                try:
                    conn, _ = proxy.accept()
                except OSError:
                    return
                with conn:
                    hits.append(conn.recv(4096))
                    conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n")

        threading.Thread(target=serve, daemon=True).start()
        proxy_url = f"http://127.0.0.1:{proxy.getsockname()[1]}"
        env = {"http_proxy": proxy_url, "HTTP_PROXY": proxy_url}
        with mock.patch.dict(os.environ, env):
            self.assertFalse(verify._ready(f"http://127.0.0.1:{free_port()}/"))
        self.assertEqual(hits, [])

    def test_http_build_failure(self) -> None:
        self.milestone("m1", {"says-hi": HTTP_PY})
        port = free_port()
        app = self.http_app(port, "true")
        app.build = f"{shlex.quote(sys.executable)} -c 'raise SystemExit(4)'"
        result = verify.run_verify(self.repo, self.root, ["m1"], app, 1)
        self.assertEqual(result.failed[0]["lines"], ["app: build exited 4"])


class FailureLinesTests(unittest.TestCase):
    def test_format(self) -> None:
        result = verify.VerifyResult(False, [], [
            {"id": "m1/a-one", "title": "counts 4", "lines": ["SCENARIO: expected 4, got 3"]},
            {"id": "app", "title": "app start", "lines": ["app: not ready"]},
        ])
        self.assertEqual(verify.failure_lines(result), [
            "- m1/a-one: counts 4", "  SCENARIO: expected 4, got 3", "- app: app start", "  app: not ready"])

    def test_cap(self) -> None:
        failed = [{"id": f"m1/s-{i}", "title": "t", "lines": ["SCENARIO: x"] * 5} for i in range(12)]
        lines = verify.failure_lines(verify.VerifyResult(False, [], failed))
        self.assertEqual(len(lines), 40)
        self.assertEqual(lines[0], "- m1/s-0: t")


if __name__ == "__main__":
    unittest.main()
