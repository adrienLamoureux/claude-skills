"""Tests for the whole-suite check between tickets (driver.py, dispatcher.py, flow.py), run through the CLI
with the fake claude (no real model call). The product is the two-module calculator of test_ladder.py.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_ladder_suite.py
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import driver  # noqa: E402
import fixture  # noqa: E402
import gates  # noqa: E402
import test_ladder  # noqa: E402
from pause import request_pause  # noqa: E402
from store import CONTRACT_RULE  # noqa: E402
from test_ladder import MUL, TEST, TICKETS, verdict, write  # noqa: E402

SUITE = "python3 -m unittest discover -s tests -t ."
ADD = "def add(a, b):\n    return a + b\n"
BROKEN = "def add(a, b):\n    return a + b + (1 if a == b else 0)\n"  # add(2, 3) is still 5; add(3, 3) is not 6
RED = "test_mul (tests.test_mul.T.test_mul)"
SLOW = ("import sys, time\nfrom pathlib import Path\nif 'BROKEN' in Path('calc/add.py').read_text():\n"
        "    time.sleep(2)\n    print('FAIL: test_x (tests.test_x.T.test_x)')\n    sys.exit(1)\n")


def mul_test(expect: str) -> str:
    return ("import unittest\nfrom calc.add import add\nfrom calc.mul import mul\n\n\nclass T(unittest.TestCase):\n"
            f"    def test_mul(self):\n        self.assertEqual(mul(2, 3), {expect})\n")


def app(suite: str) -> str:
    block = json.dumps({"kind": "cli", "cli": "python3 -m tally", "suite": suite})
    return f"# Architecture\n\n```json factory-app\n{block}\n```\n"


class SuiteCase(test_ladder.LadderCase):
    """A calculator whose tests are all green: mul(2, 3) must equal add(3, 3)."""

    def setUp(self):
        super().setUp()
        self.commit({"calc/add.py": ADD, "calc/mul.py": MUL, "tests/test_mul.py": mul_test("add(3, 3)")})
        self.use("add", "mul")

    def commit(self, files: dict[str, str]) -> None:
        for rel, text in files.items():
            (self.repo / rel).write_text(text)
        gates.git(self.repo, "add", "-A")
        gates.git(self.repo, *gates.GIT_ID, "commit", "-q", "--no-verify", "-m", "user")

    def go(self, *extra: str):
        return self.run_cli("run", "--suite", SUITE, *extra)

    def checks(self) -> list[dict]:
        path = self.state / "suite.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def summary(self) -> list[tuple]:
        return [(c["after"], c["ok"], c["repair"]) for c in self.checks()]


class LadderSuite(SuiteCase):
    def test_red_test_is_repaired_before_next_ticket(self):
        self.plan([write("calc/add.py", BROKEN), write("calc/add.py", ADD), write("calc/mul.py", MUL + "# built\n")])
        self.finished(self.go())
        self.assertEqual(self.commits(), ["mul", "repair-1", "add"])
        self.assertEqual([(r["ticket"], r["role"]) for r in self.runs()],
                         [("add", "builder"), ("repair-1", "builder"), ("mul", "builder")])
        self.assertEqual(self.summary(), [("", True, ""), ("add", False, "repair-1"), ("mul", True, "")])
        repair = self.store()["repair-1"]  # a repair's own commit starts no check: three runs, not four
        self.assertEqual((repair["repairs"], repair["owns"], repair["test"]), ([RED], ["tests/test_mul.py", "calc/add.py"], SUITE))
        self.assertIn(CONTRACT_RULE, repair["body"])
        self.assertIn("Repair the suite after add", self.prompt(1))
        self.assertEqual(self.files_of("repair-1"), ["calc/add.py"])
        self.assertNotIn("suite-red", self.notify())
        self.assertEqual(json.loads((self.state / "suite.json").read_text())["red"], [])
        self.assertTrue(self.clean_tree())

    def test_suite_red_at_start_is_repaired_first(self):
        self.commit({"tests/test_mul.py": mul_test("7")})  # the user left a stale test
        self.use("add")
        self.plan([write("tests/test_mul.py", mul_test("add(3, 3)")), write("calc/add.py", ADD + "# built\n")])
        self.finished(self.go())
        self.assertEqual(self.commits(), ["add", "repair-1"])
        self.assertEqual(self.runs()[0]["ticket"], "repair-1")
        self.assertEqual(self.store()["repair-1"]["owns"], ["tests/test_mul.py"])
        self.assertEqual(self.summary(), [("", False, "repair-1"), ("add", True, "")])

    def test_no_tests_yet_is_quiet(self):
        gates.git(self.repo, "rm", "-rq", "tests")
        self.commit({})
        first = {"id": "first", "title": "First", "body": "Write add and its test.", "owns": ["calc/*.py", "tests/*.py"],
                 "test": "python3 -m unittest tests.test_add", "max_lines": 40}
        self.tickets.write_text(json.dumps({"version": 1, "tickets": [first]}))
        self.plan([{"write": {"tests/__init__.py": "", "tests/test_add.py": TEST.format("add", 5)}}])
        self.finished(self.go())
        self.assertEqual(list(self.store()), ["first"])
        self.assertEqual(self.summary(), [("", False, ""), ("first", True, "")])
        self.assertEqual(self.checks()[0]["red"], 0)  # exited nonzero, named no test: not saved as red
        self.assertNotIn("suite-red", self.notify())

    def test_a_suite_that_timed_out_never_passes_a_repair(self):
        """The check after your commit timed out (saved as red); the repair's gate times out too: not a pass."""
        self.commit({"hang.py": "import time\ntime.sleep(30)\n"})
        cmd = "python3 hang.py"
        d = driver.FactoryDriver(self.repo, self.state, tickets=self.tickets, suite=cmd, gate_timeout_s=1)
        d.suite_state.checked(cmd, d._head(), False, ["suite: timed out"])
        rid = d.store.add_repair(title="Repair", body="b", owns=["tests/test_mul.py"], test=cmd, repairs=[RED])
        (self.repo / "tests/test_mul.py").write_text(mul_test("7"))
        d.store.mark(rid, "gate")
        d.run_gate(driver.Step(f"{rid}:gate:1", "gate", "", rid))
        self.assertEqual((self.store()[rid]["state"], self.commits()), ("todo", []))
        self.assertIn("suite: still red: suite: timed out", self.gate_log()[-1]["lines"])

    def test_an_anonymous_red_is_repaired_once_the_suite_was_green(self):
        """An unknown runner gives `suite: exited 1`; the repair that turns the whole suite green passes."""
        anon = "import sys\nfrom pathlib import Path\nsys.exit(1 if 'BROKEN' in Path('calc/add.py').read_text() else 0)\n"
        self.commit({"anon.py": anon})
        self.plan([write("calc/add.py", ADD + "# BROKEN\n"), write("calc/add.py", ADD), write("calc/mul.py", MUL + "# built\n")])
        self.finished(self.run_cli("run", "--suite", "python3 anon.py"))
        self.assertEqual(self.commits(), ["mul", "repair-1", "add"])
        self.assertEqual(self.store()["repair-1"]["repairs"], ["suite: exited 1"])

    def test_a_first_ticket_without_tests_gets_no_repair(self):
        """New product: a scaffold ticket adds no test, so the suite still exits 1 with no test named."""
        gates.git(self.repo, "rm", "-rq", "tests")
        self.commit({})
        scaffold = {"id": "style", "title": "Styles", "body": "Write the styles.", "owns": ["calc/*.css"],
                    "test": "python3 -c pass", "max_lines": 40}
        tests = {"id": "tests", "title": "Tests", "body": "Write add's test.", "owns": ["tests/*.py"],
                 "test": "python3 -m unittest tests.test_add", "max_lines": 40}
        self.tickets.write_text(json.dumps({"version": 1, "tickets": [scaffold, tests]}))
        self.plan([write("calc/style.css", "a {}\n"),
                   {"write": {"tests/__init__.py": "", "tests/test_add.py": TEST.format("add", 5)}}])
        self.finished(self.go())
        self.assertEqual(list(self.store()), ["style", "tests"])
        self.assertEqual(self.summary(), [("", False, ""), ("style", False, ""), ("tests", True, "")])
        self.assertNotIn("suite-red", self.notify())

    def test_a_crash_after_a_green_suite_is_told_once_and_the_run_goes_on(self):
        """The suite was green; the user commits a change that makes it exit 1 with no test named. The
        user chose: tell once, then build the tickets (the same red on the next check is not told again)."""
        anon = "import sys\nfrom pathlib import Path\nsys.exit(1 if 'BROKEN' in Path('calc/add.py').read_text() else 0)\n"
        self.commit({"anon.py": anon})
        cmd = "python3 anon.py"
        first = driver.FactoryDriver(self.repo, self.state, tickets=self.tickets, suite=cmd)
        first.run_suite(first.next_step())  # the first check: green
        self.assertEqual(self.summary(), [("", True, "")])
        self.assertTrue(json.loads((self.state / "suite.json").read_text())["seen"])
        self.commit({"calc/add.py": ADD + "# BROKEN\n"})  # no ticket made this commit
        self.plan([write("calc/add.py", ADD + "# BROKEN\n# built\n"), write("calc/mul.py", MUL + "# built\n")])
        self.finished(self.run_cli("run", "--suite", cmd))
        self.assertEqual(self.commits(), ["mul", "add"])
        self.assertEqual(self.notify().count("suite-red"), 1)
        self.assertEqual([c["told"] for c in self.checks()], [[], ["suite: exited 1"], [], []])
        self.assertEqual(sorted(self.store()), ["add", "mul"])  # no repair ticket

    def test_a_new_product_that_never_had_a_test_stays_quiet_on_every_ticket(self):
        gates.git(self.repo, "rm", "-rq", "tests")
        self.commit({})
        both = [{"id": i, "title": i, "body": "Write it.", "owns": [f"calc/{i}.py"], "test": "python3 -c pass",
                 "max_lines": 40} for i in ("add", "mul")]
        self.tickets.write_text(json.dumps({"version": 1, "tickets": both}))
        self.plan([write("calc/add.py", ADD + "# built\n"), write("calc/mul.py", MUL + "# built\n")])
        self.finished(self.go())
        self.assertEqual([c["red"] for c in self.checks()], [0, 0, 0])
        self.assertFalse((self.state / "suite.json").exists() and json.loads((self.state / "suite.json").read_text())["seen"])
        self.assertNotIn("suite-red", self.notify())

    def test_a_test_path_with_brackets_is_told_not_repaired(self):
        """`app/[id]/page.test.ts` read as an owns pattern does not match itself: no repair could pass."""
        page = "app/[id]/page.test.ts"
        (self.repo / "app/[id]").mkdir(parents=True)
        self.commit({page: "test\n", "fail.py": f"print('FAIL  {page} > renders')\nraise SystemExit(1)\n"})
        d = driver.FactoryDriver(self.repo, self.state, tickets=self.tickets, suite="python3 fail.py")
        step = d.next_step()
        self.assertEqual(step.kind, "suite")
        d.run_suite(step)
        self.assertEqual(sorted(self.store()), ["add", "mul"])  # no repair ticket
        self.assertEqual(self.checks()[0]["told"], [f"{page} > renders"])
        self.assertIn(page, d.alerts[0])

    def test_repair_never_creates_a_repair(self):
        (self.repo / "tests/test_mul.py").write_text(mul_test("7"))
        sha = gates.commit(self.repo, "repair-1", "Repair it")  # HEAD is a repair's commit and a test is red
        record = {"id": "repair-1", "title": "Repair it", "body": "b", "owns": ["tests/test_mul.py"], "test": SUITE,
                  "state": "done", "commit": sha, "repair_for": "ghost"}
        self.state.mkdir()
        (self.state / "tickets.json").write_text(json.dumps({"version": 1, "tickets": [record, TICKETS["add"]]}))
        self.tickets = None
        self.plan([write("calc/add.py", ADD + "# built\n")])
        self.finished(self.go())  # the run goes on
        self.assertEqual(sorted(self.store()), ["add", "repair-1"])
        self.assertEqual(self.commits(), ["add", "repair-1"])
        self.assertEqual(self.notify().count("suite-red"), 1)  # told once; the later check finds it already red
        self.assertIn(RED, self.notify())
        self.assertEqual(self.summary(), [("repair-1", False, ""), ("add", False, "")])
        self.assertEqual(self.checks()[0]["told"], [RED])

    def test_dropped_suite_repair_is_told(self):
        drop = verdict(action="drop", reason="cannot be fixed")
        self.use("add")
        self.plan([write("calc/add.py", BROKEN), {}, {}, drop])
        self.finished(self.go())
        self.assertEqual(self.store()["repair-1"]["state"], "dropped")
        self.assertIn(f"suite-red \u2014 repair-1 was dropped; still red: {RED}", self.notify())
        self.assertEqual(self.commits(), ["add"])

    def test_suite_command_from_architecture(self):
        repo = fixture.make_idea_product(self.tmp / "idea")
        arch = repo / "docs/architecture.md"
        from_key = driver.FactoryDriver(repo, self.tmp / "idea-state")
        self.assertEqual(from_key._suite_cmd(), "")  # nothing planned yet
        arch.write_text(app(SUITE))
        self.assertEqual(from_key._suite_cmd(), SUITE)
        self.assertEqual(driver.FactoryDriver(repo, self.tmp / "idea-state", suite="")._suite_cmd(), "")
        self.assertEqual(driver.FactoryDriver(repo, self.tmp / "idea-state", suite="npm test")._suite_cmd(), "npm test")
        with self.assertRaises(driver.UsageError):
            driver.FactoryDriver(repo, self.tmp / "idea-state", suite="bash test.sh")
        (repo / "docs/spec.md").write_text("spec\n")
        self.assertEqual(from_key.flow._docs_problem(), "")
        arch.write_text(app("bash all.sh"))
        self.assertEqual(from_key._suite_cmd(), "")
        self.assertIn("app.suite", from_key.flow._docs_problem())
        (self.repo / "docs").mkdir()
        (self.repo / "docs/architecture.md").write_text(app(SUITE))  # tickets mode never reads it
        self.assertEqual(driver.FactoryDriver(self.repo, self.tmp / "s", tickets=self.tickets)._suite_cmd(), "")

    def test_pause_lets_the_suite_finish(self):
        self.commit({"slow_suite.py": SLOW})
        self.use("add")
        self.plan([write("calc/add.py", ADD + "# BROKEN\n")])
        p = self.start("--suite", "python3 slow_suite.py")
        self.wait_for(lambda: (self.state / "state.json").exists() and self.commits() == ["add"]
                      and (self.st().get("script") or {}).get("kind") == "suite")
        self.assertEqual(self.run_cli("pause").returncode, 0)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual((self.st()["status"], self.st()["step"], self.st()["script"]), ("paused", None, None))
        self.assertEqual(self.store()["repair-1"]["state"], "todo")  # the red result added a ticket, no session built it
        self.assertEqual(len(self.calls("start")), 1)
        self.assertEqual(self.summary(), [("", True, ""), ("add", False, "repair-1")])
        self.assertTrue(self.clean_tree())

    def test_pause_leaves_a_start_suite_for_resume(self):
        self.use("add")
        self.plan([write("calc/add.py", ADD + "# built\n")])
        self.state.mkdir()
        request_pause(self.state)
        self.assertEqual(self.go().returncode, 0)
        self.assertEqual((self.st()["status"], self.st()["script"]), ("paused", None))
        self.assertEqual((self.checks(), self.calls("start")), ([], []))  # the first step after resume
        self.run_cli("resume")
        self.finished(self.go())
        self.assertEqual(self.summary(), [("", True, ""), ("add", True, "")])


if __name__ == "__main__":
    unittest.main()
