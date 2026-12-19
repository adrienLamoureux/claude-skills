"""Tests for the trim try and the outside repair (driver.py, dispatcher.py), run through the CLI with the
fake claude (no real model call). `LadderCase` is the base the later ladder tests import.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_ladder.py
"""
from __future__ import annotations

import json
import re
import signal
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gates  # noqa: E402
import identities  # noqa: E402
import store  # noqa: E402
import test_dispatcher  # noqa: E402
from test_dispatcher import sharpen  # noqa: E402

SHORT = "def add(a, b):\n    return a + b\n"
LONG = "def add(a, b):\n" + "".join(f"    x{i} = {i}\n" for i in range(12)) + "    return a + b\n"
MUL = "def mul(a, b):\n    return a * b\n"
STUB = "def {0}(a, b):\n    raise NotImplementedError\n"
TEST = ("import unittest\nfrom calc.{0} import {0}\n\n\nclass T(unittest.TestCase):\n"
        "    def test_{0}(self):\n        self.assertEqual({0}(2, 3), {1})\n")
FILES = {"calc/__init__.py": "", "tests/__init__.py": "", "calc/add.py": STUB.format("add"),
         "calc/mul.py": STUB.format("mul"), "tests/test_add.py": TEST.format("add", 5),
         "tests/test_mul.py": TEST.format("mul", 7),  # stale: the product multiplies to 6
         ".gitignore": "__pycache__/\n.claude/\n"}
TICKETS = {"add": {"id": "add", "title": "Write add", "body": "Implement add in calc/add.py.",
                   "owns": ["calc/add.py"], "test": "python3 -m unittest tests.test_add", "max_lines": 8},
           "mul": {"id": "mul", "title": "Write mul", "body": "Implement mul in calc/mul.py.",
                   "owns": ["calc/mul.py"], "test": "python3 -m unittest tests.test_mul", "max_lines": 40}}
SLOW_FIX = "import time\n\ntime.sleep(4)\n" + TEST.format("mul", 6)  # the repair's gate takes a few seconds
OUTSIDE = {"action": "outside", "file": "tests/test_mul.py", "change": "expect 6", "reason": "stale test data"}


def verdict(**v) -> dict:
    return {"result": {"result": "Verdict.\n```json verdict\n" + json.dumps(v) + "\n```\n"}}


def write(path: str, text: str) -> dict:
    return {"write": {path: text}}


class LadderCase(test_dispatcher.DispatcherTest):
    """A product with two modules (calc/add.py, calc/mul.py) and two test files, and the fake claude."""

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "calc"
        for rel, text in FILES.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        gates.git(self.repo, "init", "-q")
        gates.git(self.repo, "add", "-A")
        gates.git(self.repo, *gates.GIT_ID, "commit", "-q", "--no-verify", "-m", "calc product")
        self.use("add", "mul")

    def use(self, *ids: str) -> None:
        self.tickets = self.tmp / "ladder.json"
        self.tickets.write_text(json.dumps({"version": 1, "tickets": [TICKETS[i] for i in ids]}))

    def tree(self, rel: str) -> str:
        try:
            return (self.repo / rel).read_text()
        except OSError:
            return ""

    def files_of(self, tid: str) -> list[str]:
        return gates.git(self.repo, "show", "--name-only", "--format=", gates.done_ids(self.repo)[tid]).split()

    def park_in_trim(self):
        """A pause asked while the build runs: the gate finds the work too big and the run parks in `trim`."""
        self.plan([dict(write("calc/add.py", LONG), sleep_s=4), dict(write("calc/add.py", SHORT), sleep_s=3)])
        self.use("add")
        p = self.start()
        self.wait_for(lambda: self.calls("start") and self.st()["step"])
        self.assertEqual(self.run_cli("pause").returncode, 0)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual((self.st()["status"], self.st()["step"], self.st()["script"]), ("paused", None, None))
        self.assertEqual(self.store()["add"]["state"], "trim")
        self.assertTrue(self.clean_tree())
        kept = self.state / "quarantine" / self.store()["add"]["kept"]
        self.assertEqual((kept / "calc/add.py").read_text(), LONG)  # nothing cleans it
        self.run_cli("resume")

    def finish_trim(self):
        p = self.start()
        self.wait_for(lambda: len(self.calls("start")) == 2 and self.tree("calc/add.py") == LONG)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "done")
        self.assertEqual(self.tree("calc/add.py"), SHORT)


for _name in dir(test_dispatcher.DispatcherTest):
    if _name.startswith("test"):
        setattr(LadderCase, _name, None)  # the inherited tests run in test_dispatcher.py


class Ladder(LadderCase):
    def test_size_only_failure_is_trimmed_not_failed(self):
        self.use("add")
        self.plan([write("calc/add.py", LONG), dict(write("calc/add.py", SHORT), sleep_s=3)])
        p = self.start()
        self.wait_for(lambda: len(self.calls("start")) == 2 and self.tree("calc/add.py") == LONG)  # the trim sees them
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "done")
        add = self.store()["add"]
        self.assertEqual((add["state"], add["tier"], add["gate_failures"], add["trimmed"]), ("done", 0, 0, True))
        self.assertEqual([g["ok"] for g in self.gate_log()], [False, True])
        self.assertIn("size: ", self.gate_log()[0]["lines"][0])
        self.assertEqual(self.models(), ["haiku", "haiku"])
        self.assertIn("passed its test but is too big", self.prompt(1))
        self.assertNotIn("too big", self.prompt(0))
        self.assertEqual(self.files_of("add"), ["calc/add.py"])
        self.assertTrue(self.clean_tree())

    def outside_run(self, *more: dict, steps: int | None = None):
        self.use("mul")
        self.plan([write("calc/mul.py", MUL), write("calc/mul.py", MUL), verdict(**OUTSIDE), *more])
        return self.run_cli("run", "--max-steps", str(steps)) if steps else self.run_cli()

    def test_outside_repair_then_blocked_ticket_passes(self):
        self.use("mul")
        self.plan([write("calc/mul.py", MUL), write("calc/mul.py", MUL), verdict(**OUTSIDE),
                   write("tests/test_mul.py", TEST.format("mul", 6))])
        self.finished(self.run_cli())
        self.assertEqual(self.commits(), ["mul", "repair-1"])
        self.assertEqual(self.files_of("repair-1"), ["tests/test_mul.py"])  # one commit each, its own files only
        self.assertEqual(self.files_of("mul"), ["calc/mul.py"])
        self.assertEqual([(r["ticket"], r["role"]) for r in self.runs()],
                         [("mul", "builder"), ("mul", "builder"), ("mul", "judge"), ("repair-1", "builder")])
        mul, repair = self.store()["mul"], self.store()["repair-1"]  # no third builder session for mul
        self.assertEqual((mul["state"], repair["state"], repair["repair_for"]), ("done", "done", "mul"))
        self.assertIn(store.CONTRACT_RULE, repair["body"])
        self.assertTrue(self.clean_tree())

    def test_an_edit_made_while_the_run_was_stopped_is_quarantined_not_overwritten(self):
        """SIGTERM while the repair's gate runs: the blocked ticket then stands at its gate on a clean tree.
        A file of its own the user edits before the restart must end in quarantine, not be overwritten."""
        self.use("mul")
        self.plan([write("calc/mul.py", MUL), write("calc/mul.py", MUL), verdict(**OUTSIDE),
                   write("tests/test_mul.py", SLOW_FIX)])
        p = self.start()
        self.wait_for(lambda: len(self.calls("start")) == 4 and (self.st().get("script") or {}).get("ticket") == "repair-1")
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual((self.st()["status"], self.store()["repair-1"]["state"]), ("stopped", "done"))
        self.assertTrue(self.clean_tree())
        mine = "# my own edit\n" + MUL
        (self.repo / "calc/mul.py").write_text(mine)
        self.finished(self.run_cli())
        saved = list((self.state / "quarantine").glob("mul-r*-before*"))
        self.assertEqual([(s / "calc/mul.py").read_text() for s in saved], [mine])  # the edit is not lost
        note = [x for g in self.gate_log() for x in g["lines"] if "calc/mul.py" in x and saved[0].name in x]
        self.assertEqual(len(note), 1, "the gate log says where it went")
        self.assertEqual((self.store()["mul"]["state"], self.tree("calc/mul.py")), ("done", MUL))  # the kept work won
        self.assertEqual(self.commits(), ["mul", "repair-1"])
        self.assertTrue(self.clean_tree())

    def stop_at_the_repair_gate(self) -> None:
        """Run until the repair's build is done: repair-1 stands at its gate, the blocked files are in the tree."""
        self.finished(self.outside_run(write("tests/test_mul.py", TEST.format("mul", 6)), steps=4), "stopped")
        self.assertEqual((self.store()["repair-1"]["state"], self.store()["mul"]["state"]), ("gate", "wait"))
        self.assertEqual(sorted(gates.changed(self.repo)), ["calc/mul.py", "tests/test_mul.py"])

    def test_an_edit_made_while_an_outside_repair_stands_at_its_gate_is_saved_not_deleted(self):
        self.stop_at_the_repair_gate()
        (self.repo / "calc/add.py").write_text("# my edit\n" + SHORT)
        (self.repo / "notes.txt").write_text("my notes\n")
        (self.repo / "calc/mul.py").write_text("# my edit of the blocked file\n" + MUL)
        self.finished(self.run_cli())
        saved = list((self.state / "quarantine").glob("repair-1-r*-before*"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(sorted(str(f.relative_to(saved[0])) for f in saved[0].rglob("*") if f.is_file()),
                         ["calc/add.py", "calc/mul.py", "notes.txt"])  # the repair's own file is not copied
        self.assertEqual((saved[0] / "calc/add.py").read_text(), "# my edit\n" + SHORT)
        self.assertEqual((saved[0] / "calc/mul.py").read_text(), "# my edit of the blocked file\n" + MUL)
        note = [x for g in self.gate_log() for x in g["lines"] if saved[0].name in x]
        self.assertEqual(len(note), 1, "the gate log names the folder")
        self.assertEqual(self.commits(), ["mul", "repair-1"])
        self.assertEqual(self.files_of("repair-1"), ["tests/test_mul.py"])
        self.assertTrue(self.clean_tree())

    def test_an_edit_stays_in_the_tree_when_its_copy_fails(self):
        self.stop_at_the_repair_gate()
        (self.repo / "notes.txt").write_text("my notes\n")
        quarantine = self.state / "quarantine"
        quarantine.chmod(0o500)  # the copy cannot be made
        self.addCleanup(quarantine.chmod, 0o700)
        self.run_cli()
        self.assertEqual(self.store()["repair-1"]["state"], "gate")  # the gate did not finish
        self.assertEqual((self.repo / "notes.txt").read_text(), "my notes\n")  # not deleted without a copy

    def test_a_repair_gate_with_no_user_edit_copies_nothing(self):
        self.stop_at_the_repair_gate()
        self.finished(self.run_cli())
        self.assertEqual(list((self.state / "quarantine").glob("*-before*")), [])
        self.assertEqual(self.commits(), ["mul", "repair-1"])
        self.assertFalse(any("quarantine/" in x for g in self.gate_log() for x in g["lines"]))

    def test_failed_outside_repair_asks_once(self):
        p = self.outside_run({}, {}, sharpen("Change tests/test_mul.py so that it expects 6."))
        self.finished(p, "needs-user")
        tickets = self.store()
        self.assertEqual((tickets["repair-1"]["state"], tickets["mul"]["state"]), ("dropped", "needs-user"))
        self.assertIn("repair-1", tickets["mul"]["note"])
        self.assertEqual(self.notify().count("needs-user"), 1)
        self.assertEqual(self.commits(), [])
        self.assertTrue(self.clean_tree())

    def test_later_commit_on_a_kept_file_means_rebuild(self):
        self.finished(self.outside_run(write("calc/mul.py", MUL), steps=3), "stopped")
        self.assertEqual(self.store()["mul"]["state"], "wait")
        (self.repo / "tests/test_mul.py").write_text(TEST.format("mul", 6))  # the user fixes the test and edits mul
        (self.repo / "calc/mul.py").write_text("# by hand\n" + MUL)
        gates.git(self.repo, "add", "-A")
        gates.git(self.repo, *gates.GIT_ID, "commit", "-q", "-m", "user fix")
        self.finished(self.run_cli())
        tickets = self.store()
        self.assertEqual((tickets["mul"]["state"], tickets["repair-1"]["state"]), ("done", "dropped"))
        self.assertEqual(self.commits(), ["mul"])
        self.assertEqual(gates.git(self.repo, "log", "--format=%s").split("\n")[1], "user fix")
        self.assertEqual(self.tree("tests/test_mul.py"), TEST.format("mul", 6))  # the user's commit survives
        self.assertEqual(len(self.calls("start")), 4)  # the kept work was not restored: mul built again

    def test_judge_prompt_matches_store_rule(self):
        prompt = identities.load_identity("judge", identities.IDENTITIES_DIR).prompt
        self.assertIn(store.CONTRACT_RULE, prompt)
        form = json.loads(re.search(r'(\{"action": "outside".*?\})', prompt).group(1))
        self.assertEqual(sorted(form), ["action", "change", "file", "reason"])
        self.assertTrue(all(store._text(v) for v in form.values()))

    def test_pause_before_trim_keeps_the_files(self):
        self.park_in_trim()
        self.finish_trim()
        self.assertIn("too big", self.prompt(1))
        self.assertEqual((self.store()["add"]["tier"], self.store()["add"]["gate_failures"]), (0, 0))

    def test_pause_in_repair_still_gates_the_blocked_ticket(self):
        self.use("mul", "add")
        self.plan([write("calc/mul.py", MUL), write("calc/mul.py", MUL), verdict(**OUTSIDE),
                   dict(write("tests/test_mul.py", TEST.format("mul", 6)), sleep_s=4)])
        p = self.start()
        self.wait_for(lambda: len(self.calls("start")) == 4 and self.st()["step"])
        self.assertEqual(self.run_cli("pause").returncode, 0)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "paused")
        self.assertEqual(self.commits(), ["mul", "repair-1"])  # the blocked ticket's gate ran before the stop
        self.assertEqual(len(self.calls("start")), 4)
        self.assertEqual((self.store()["mul"]["state"], self.store()["add"]["state"]), ("done", "todo"))
        self.assertTrue(self.clean_tree())

    def test_config_added_during_a_pause_in_trim_survives(self):
        self.park_in_trim()
        self.assertFalse((self.state / "ignored-protected.json").exists())  # taken again at the next start
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude/mine.json").write_text("{}")
        self.finish_trim()
        self.assertEqual((self.repo / ".claude/mine.json").read_text(), "{}")


if __name__ == "__main__":
    unittest.main()
