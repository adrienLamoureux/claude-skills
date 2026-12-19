"""Tests for suite.py and the `suite` key of scenarios.parse_app. Temp dirs only, standard library only.

Run command:
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_suite.py
"""
from __future__ import annotations

import json
import os
import shlex
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scenarios  # noqa: E402
import suite  # noqa: E402
from scenarios import ScenarioError  # noqa: E402

UNITTEST_OUT = (
    "..F.E\n======================================================================\n"
    "FAIL: test_x (tests.test_a.T.test_x)\n----------------------------------------\n"
    "Traceback (most recent call last):\nAssertionError\n"
    "ERROR: test_y (tests.test_b.U.test_y)\n----------------------------------------\n"
    "FAIL: test_x (tests.test_a.T.test_x)\n"
)
PYTEST_OUT = (
    "=== short test summary info ===\nFAILED tests/test_a.py::test_x - assert 1 == 2\n"
    "ERROR tests/test_b.py::test_y - boom\nERROR tests/test_c.py\n"
)
VITEST_OUT = (
    " \x1b[31mFAIL\x1b[39m  web/Studio.test.tsx > renders the title\n"
    " FAIL  |unit| web/b.test.ts > adds up [2ms]\n"
    " FAIL  web/Studio.test.tsx > renders the title\n"
)
JEST_OUT = "FAIL src/a.test.js\n  ● a › works\nFAIL src/b.spec.ts (4.2 s)\n"
NODE_OUT = (
    "not ok 1 - adds up\n  ---\n  duration_ms: 1\nnot ok 2 - subtracts\n"
    "✖ failing tests:\n✖ divides (0.5ms)\n"
)


def script(path: Path, body: str) -> str:
    """Write a python script and return the command that runs it."""
    path.write_text(body, encoding="utf-8")
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(path))}"


class FailingIdsTest(unittest.TestCase):
    def test_unittest(self) -> None:
        self.assertEqual(suite.failing_ids(UNITTEST_OUT),
                         ["test_x (tests.test_a.T.test_x)", "test_y (tests.test_b.U.test_y)"])

    def test_pytest(self) -> None:
        self.assertEqual(suite.failing_ids(PYTEST_OUT),
                         ["tests/test_a.py::test_x", "tests/test_b.py::test_y", "tests/test_c.py"])

    def test_vitest(self) -> None:
        self.assertEqual(suite.failing_ids(VITEST_OUT),
                         ["web/Studio.test.tsx > renders the title", "web/b.test.ts > adds up"])

    def test_jest(self) -> None:
        self.assertEqual(suite.failing_ids(JEST_OUT), ["src/a.test.js", "src/b.spec.ts"])

    def test_node(self) -> None:
        self.assertEqual(suite.failing_ids(NODE_OUT), ["adds up", "subtracts", "divides"])

    def test_green_output_has_no_ids(self) -> None:
        self.assertEqual(suite.failing_ids("...\nOK\nPASS src/a.test.js\n"), [])


class RunTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.counter = self.tmp / "count"

    def runs(self) -> int:
        return len(self.counter.read_text().split()) if self.counter.exists() else 0

    def counting(self, body: str) -> str:
        prefix = f"open({str(self.counter)!r}, 'a').write('x ')\n"
        return script(self.tmp / "s.py", "import sys\n" + prefix + body)

    def test_green(self) -> None:
        res = suite.run(self.repo, self.counting("print('all good')\n"), 20)
        self.assertTrue(res.ok)
        self.assertEqual(res.failing, [])
        self.assertEqual(res.lines, ["all good"])
        self.assertEqual(self.runs(), 1)

    def test_red_must_repeat(self) -> None:
        always = self.counting("print('FAILED tests/a.py::t1')\nprint('FAILED tests/a.py::t2')\nsys.exit(1)\n")
        res = suite.run(self.repo, always, 20)
        self.assertFalse(res.ok)
        self.assertEqual(res.failing, ["tests/a.py::t1", "tests/a.py::t2"])
        self.assertEqual(self.runs(), 2)
        self.counter.unlink()
        flaky = self.counting("n = len(open(%r).read().split())\n"
                              "print('FAILED tests/a.py::t%%d' %% n)\nsys.exit(1 if n < 3 else 0)\n"
                              % str(self.counter))
        res = suite.run(self.repo, flaky, 20)
        self.assertTrue(res.ok, "different ids in the two runs are flaky")
        self.counter.unlink()
        once = self.counting("sys.exit(1 if len(open(%r).read().split()) == 1 else 0)\n" % str(self.counter))
        self.assertTrue(suite.run(self.repo, once, 20).ok)
        self.assertEqual(self.runs(), 2)
        self.counter.unlink()
        partly = self.counting("n = len(open(%r).read().split())\n"
                               "print('FAILED tests/a.py::stays')\nprint('FAILED tests/a.py::t%%d' %% n)\nsys.exit(1)\n"
                               % str(self.counter))
        self.assertEqual(suite.run(self.repo, partly, 20).failing, ["tests/a.py::stays"])

    def test_red_without_a_named_test_gets_one_id(self) -> None:
        res = suite.run(self.repo, self.counting("sys.exit(3)\n"), 20)
        self.assertEqual((res.ok, res.failing), (False, ["suite: exited 3"]))

    def test_timeout_kills_group_and_is_not_rerun(self) -> None:
        pidfile = self.tmp / "child.pid"
        body = ("import subprocess\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                f"open({str(pidfile)!r}, 'w').write(str(child.pid))\n"
                "print('working')\nsys.stdout.flush()\nchild.wait()\n")
        start = time.monotonic()
        res = suite.run(self.repo, self.counting(body), 1)
        self.assertLess(time.monotonic() - start, 30)
        self.assertEqual((res.ok, res.failing), (False, ["suite: timed out"]))
        self.assertEqual(self.runs(), 1, "a timeout is not run again")
        pid = int(pidfile.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail("the grandchild survived the timeout")

    def test_timeout_is_told_not_repaired(self) -> None:
        state = suite.SuiteState(self.tmp / "state")
        for ident in suite.NO_REPAIR:
            self.assertEqual(state.split([ident], set(), {}), ([], [ident]))

    def test_could_not_start(self) -> None:
        res = suite.run(self.repo, "/no/such/binary-xyz --all", 5)
        self.assertEqual((res.ok, res.failing), (False, ["suite: could not start"]))
        self.assertEqual(suite.run(self.repo, "  ", 5).failing, ["suite: could not start"])

    def test_runs_in_the_repo_with_ci_set(self) -> None:
        cmd = self.counting("import os\nprint(os.getcwd(), os.environ.get('CI'))\n")
        res = suite.run(self.repo, cmd, 20)
        self.assertEqual(res.lines, [f"{self.repo.resolve()} true"])

    def test_lines_are_the_last_30(self) -> None:
        res = suite.run(self.repo, self.counting("print('\\n'.join(str(i) for i in range(100)))\n"), 20)
        self.assertEqual(res.lines, [str(i) for i in range(70, 100)])

    def test_one_very_long_line_is_cut(self) -> None:
        """A 1.2 MB line must not reach the repair ticket: its text is passed on a command line."""
        huge = self.counting("print('FAILED tests/a.py::' + 'x' * 1200000)\nprint('y' * 1200000)\nsys.exit(1)\n")
        res = suite.run(self.repo, huge, 30)
        self.assertEqual(len(res.failing), 1)
        self.assertLessEqual(len(res.failing[0]), suite.LINE_MAX)
        self.assertTrue(res.lines and all(len(ln) <= suite.LINE_MAX for ln in res.lines))
        self.assertLessEqual(len(suite.failing_ids("FAILED tests/a.py::" + "t" * 1200000)[0]), suite.LINE_MAX)


class StateTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_due_on_new_sha_or_cmd(self) -> None:
        state = suite.SuiteState(self.tmp)
        self.assertTrue(state.due("npm test", "aaa"))
        self.assertFalse(state.due("", "aaa"))
        self.assertFalse(state.due("npm test", ""))
        state.checked("npm test", "aaa", True, [])
        self.assertFalse(state.due("npm test", "aaa"))
        self.assertTrue(state.due("npm test", "bbb"))
        self.assertTrue(state.due("npm run all", "aaa"))
        self.assertFalse(suite.SuiteState(self.tmp).due("npm test", "aaa"), "saved to disk")

    def test_checked_writes_the_contract_file(self) -> None:
        suite.SuiteState(self.tmp).checked("npm test", "abc", False, ["web/a.test.tsx > b"])
        data = json.loads((self.tmp / "suite.json").read_text())
        self.assertEqual(data, {"version": 1, "cmd": "npm test", "sha": "abc", "ok": False,
                                "red": ["web/a.test.tsx > b"], "seen": True})
        self.assertEqual(suite.SuiteState(self.tmp).red, ["web/a.test.tsx > b"])
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["suite.json"])

    def test_seen_is_set_for_good_by_a_green_check_or_a_named_test(self) -> None:
        state = suite.SuiteState(self.tmp)
        self.assertFalse(state.seen)
        state.checked("c", "1", False, [])
        state.checked("c", "2", False, ["suite: exited 1"])
        self.assertFalse(suite.SuiteState(self.tmp).seen, "a crash that names no test proves nothing")
        state.checked("c", "3", True, [])
        state.checked("c", "4", False, ["suite: exited 1"])
        self.assertTrue(suite.SuiteState(self.tmp).seen, "once seen, always seen")
        named = suite.SuiteState(self.tmp / "other")
        named.checked("c", "1", False, ["a.test.ts > b"])
        self.assertTrue(suite.SuiteState(self.tmp / "other").seen)

    def test_a_file_from_an_earlier_build_has_no_seen_and_is_read_by_its_content(self) -> None:
        path = self.tmp / "suite.json"
        old = {"version": 1, "cmd": "c", "sha": "s"}
        for ok, red, seen in ((True, [], True), (False, ["a.test.ts > b"], True), (False, [], False),
                              (False, ["suite: exited 1"], False), (False, ["suite: timed out"], False)):
            path.write_text(json.dumps({**old, "ok": ok, "red": red}))
            state = suite.SuiteState(self.tmp)
            self.assertEqual((state.cmd, state.red, state.seen), ("c", red, seen), (ok, red))
        self.assertFalse(suite.SuiteState(self.tmp / "none").seen, "a new product never had a test")

    def test_split_skips_red_and_open_and_stops_after_two_tries(self) -> None:
        state = suite.SuiteState(self.tmp)
        state.checked("c", "s", False, ["old"])
        ids = ["old", "open", "fresh", "tried-once", "tried-twice", "suite: timed out"]
        repair, tell = state.split(ids, {"open"}, {"tried-once": 1, "tried-twice": suite.MAX_TRIES})
        self.assertEqual(repair, ["fresh", "tried-once"])
        self.assertEqual(tell, ["tried-twice", "suite: timed out"])

    def test_broken_state_file_starts_empty(self) -> None:
        path = self.tmp / "suite.json"
        for text in ("", "{not json", "[]", '{"version": 0, "cmd": "x", "sha": "y", "red": []}',
                     '{"version": 1, "cmd": 5, "sha": "y", "red": []}',
                     '{"version": 1, "cmd": "x", "sha": "y", "red": [1]}'):
            path.write_text(text)
            state = suite.SuiteState(self.tmp)
            self.assertEqual(state.red, [], text)
            self.assertTrue(state.due("x", "y"), text)
        path.unlink()
        self.assertEqual(suite.SuiteState(self.tmp).red, [])

    def test_log_appends_lines(self) -> None:
        suite.log(self.tmp / "new", {"key": "suite:abc1234", "ok": True})
        suite.log(self.tmp / "new", {"key": "suite:def5678", "ok": False})
        lines = (self.tmp / "new" / "suite.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(ln)["key"] for ln in lines], ["suite:abc1234", "suite:def5678"])


class FilesOfTest(unittest.TestCase):
    def test_files_of(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            for rel in ("tests/test_a.py", "tests/test_b.py", "web/Studio.test.tsx", "src/a.test.js"):
                (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                (repo / rel).write_text("")
            (Path(tmp) / "outside.py").write_text("")
            ids = ["test_x (tests.test_a.T.test_x)", "tests/test_b.py::test_y",
                   "web/Studio.test.tsx > renders the title", "src/a.test.js", "missing/none.py::t",
                   "tests.test_a.T.test_z", "../outside.py", "suite: exited 1", "adds up"]
            self.assertEqual(suite.files_of(repo, ids),
                             ["tests/test_a.py", "tests/test_b.py", "web/Studio.test.tsx", "src/a.test.js"])
            self.assertEqual(suite.files_of(repo, ["/etc/hosts", "-x"]), [])


class ParseAppTest(unittest.TestCase):
    CLI = '# arch\n```json factory-app\n{"kind": "cli", "cli": "python3 -m tally"%s}\n```\n'
    HTTP = ('```json factory-app\n{"kind": "http", "start": "node s.js", '
            '"url": "http://127.0.0.1:4000"%s}\n```\n')

    def test_parse_app_suite_key(self) -> None:
        self.assertEqual(scenarios.parse_app(self.CLI % "").suite, "")
        self.assertEqual(scenarios.parse_app(self.CLI % ', "suite": " npm test "').suite, "npm test")
        self.assertEqual(scenarios.parse_app(self.HTTP % ', "suite": "npx vitest run"').suite, "npx vitest run")
        self.assertEqual(scenarios.parse_app(self.HTTP % "").suite, "")
        for text in (self.CLI % ', "suite": 5', self.HTTP % ', "suite": ["npm"]'):
            with self.assertRaises(ScenarioError):
                scenarios.parse_app(text)


if __name__ == "__main__":
    unittest.main()
