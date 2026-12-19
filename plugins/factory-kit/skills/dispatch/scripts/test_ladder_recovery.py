"""Tests for what survives a kill, a stop, a cancelled pause and an old state file, and for the bounded wait
after a limit with no reset time (driver.py, dispatcher.py). Fake claude only; each test kills only the
dispatcher it started (the fake child is cleaned up by the restart and by the test's own reaper).

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_ladder_recovery.py
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import driver  # noqa: E402
import gates  # noqa: E402
import test_ladder  # noqa: E402
import test_ladder_suite as suite_tests  # noqa: E402
from test_dispatcher import limit_event, sharpen  # noqa: E402
from test_ladder import LONG, MUL, OUTSIDE, SHORT, TEST, TICKETS, verdict, write  # noqa: E402
from test_ladder_suite import ADD, BROKEN, SUITE  # noqa: E402

WRONG = "def add(a, b):\n    return a - b\n"
FIXED = TEST.format("mul", 6)
WRAPPER = """import sys
sys.path.insert(0, {here!r})
import dispatcher, driver
from pause import clear_pause
real = driver.FactoryDriver.park


def park(self, dest):
    moved = real(self, dest)
    clear_pause(self.dir)  # the user resumed while the repo was being parked
    return moved


driver.FactoryDriver.park = park
sys.exit(dispatcher.main())
"""
SLOW_SUITE = ("import os, time\nfrom pathlib import Path\nmark = Path({mark!r})\nif not mark.exists():  # the first run only\n"
              "    mark.write_text(str(os.getpid()))\n    Path('results.xml').write_text('<testsuite/>')\n    time.sleep(60)\n")
OLD_TICKET = {"state": "todo", "round": 1, "tier": 0, "gate_failures": 0, "judged": False, "last_failure": [],
              "commit": "", "parent": "", "note": ""}  # the keys of 0.4.1 and 0.5.0 (no trim, kept, repairs ...)
OLD_STATE = {"version": 1, "pid": 4242, "slug": "textkit", "status": "stopped", "step": None, "last_beat": 0,
             "sleep_until": {}, "usage": {}, "failures": {}, "completed": [], "message": "stopped by signal"}


class Killed(Exception):
    """Stands for kill -9 at one point of the driver: nothing in run_gate catches it."""


class Recovery(test_ladder.LadderCase):
    def kill9(self, p: subprocess.Popen) -> None:
        os.kill(p.pid, signal.SIGKILL)  # the dispatcher this test started
        p.wait()

    def running(self, n: int, rel: str = "", text: str = "") -> bool:
        """The n-th fake session is running, and (optionally) has written its file."""
        return (len(self.calls("start")) == n and (not rel or self.tree(rel) == text) and bool(self.st()["step"])
                and bool(self.st()["step"]["child_pid"]))

    def trailers(self, *ids: str) -> None:
        self.assertEqual(sorted(self.commits()), sorted(ids))  # one Factory-Ticket trailer per ticket

    def new_driver(self, **kw) -> driver.FactoryDriver:
        return driver.FactoryDriver(self.repo, self.state, tickets=self.tickets, **kw)

    def after_the_repair_build(self) -> driver.FactoryDriver:
        """mul is in `wait`, repair-1 holds its fix in the tree and sits at its gate; the dispatcher has stopped."""
        self.use("mul")
        self.plan([write("calc/mul.py", MUL), write("calc/mul.py", MUL), verdict(**OUTSIDE), write("tests/test_mul.py", FIXED)])
        self.finished(self.run_cli("run", "--max-steps", "4"), "stopped")
        return self.new_driver()

    # ---- kill -9
    def test_kill_during_trim(self):
        self.use("add")
        self.plan([write("calc/add.py", LONG), {"partial": {"calc/add.py": "half\n"}, "sleep_s": 30},
                   dict(write("calc/add.py", SHORT), sleep_s=2)])
        p = self.start()
        self.wait_for(lambda: self.running(2, "calc/add.py", "half\n"))
        orphan = self.calls("start")[1]["pid"]
        self.kill9(p)
        os.kill(orphan, 0)  # the fake child outlived its dispatcher
        q = self.start()
        self.wait_for(lambda: len(self.calls("start")) == 3 and self.tree("calc/add.py") == LONG)  # restored again
        self.assertEqual(q.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "done")
        add = self.store()["add"]
        self.assertEqual((add["state"], add["tier"], add["gate_failures"], add["trimmed"]), ("done", 0, 0, True))
        self.assertEqual((self.st()["failures"], [r["outcome"] for r in self.runs()]),
                         ({}, ["progressed", "interrupted", "progressed"]))  # a kill is not a failed attempt
        self.assertEqual((self.state / "quarantine/002/calc/add.py").read_text(), "half\n")
        self.assertEqual((self.files_of("add"), self.tree("calc/add.py")), (["calc/add.py"], SHORT))
        self.trailers("add")

    def test_kill_during_outside_repair(self):
        self.use("mul")
        self.plan([write("calc/mul.py", MUL), write("calc/mul.py", MUL), verdict(**OUTSIDE),
                   {"partial": {"tests/test_mul.py": "half\n"}, "sleep_s": 30},
                   dict(write("tests/test_mul.py", FIXED), sleep_s=2)])
        p = self.start()
        self.wait_for(lambda: self.running(4, "tests/test_mul.py", "half\n"))
        self.assertEqual(self.tree("calc/mul.py"), MUL)  # the blocked files stand in the tree for the repair
        self.kill9(p)
        q = self.start()
        self.wait_for(lambda: len(self.calls("start")) == 5 and self.tree("calc/mul.py") == MUL)
        self.assertEqual(q.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "done")
        self.assertEqual(len(self.calls("start")), 5)  # no third builder session for mul
        self.assertEqual((self.files_of("repair-1"), self.files_of("mul")), (["tests/test_mul.py"], ["calc/mul.py"]))
        self.assertEqual(self.store()["mul"]["state"], "done")
        self.assertEqual((self.state / "quarantine/004/tests/test_mul.py").read_text(), "half\n")
        self.trailers("mul", "repair-1")
        self.assertTrue(self.clean_tree())

    def test_kill_before_the_failure_is_recorded(self):
        self.use("add")
        self.plan([write("calc/add.py", WRONG), write("calc/add.py", SHORT)])
        self.finished(self.run_cli("run", "--max-steps", "1"), "stopped")
        d = self.new_driver()
        step = d.next_step()
        self.assertEqual(step.kind, "gate")
        with mock.patch.object(d.store, "gate_failed", side_effect=Killed):  # the files are kept, nothing is recorded
            with self.assertRaises(Killed):
                d.run_gate(step)
        add = self.store()["add"]
        self.assertEqual((add["state"], add["restore"], add["gate_failures"]), ("gate", True, 0))
        self.assertEqual((self.state / "quarantine" / add["kept"] / "calc/add.py").read_text(), WRONG)
        d2 = self.new_driver()  # the restart
        d2.require_clean()
        again = d2.next_step()
        self.assertEqual(again.key, step.key)
        d2.run_gate(again)  # the same files are gated again
        add = self.store()["add"]
        self.assertEqual((add["state"], add["gate_failures"], add["tier"], add["restore"]), ("todo", 1, 1, False))
        self.assertEqual([g["ok"] for g in self.gate_log()], [False, False])
        self.assertTrue(self.clean_tree())
        self.finished(self.run_cli())
        self.trailers("add")

    def test_failed_repair_test_leaves_no_blocked_file_to_commit(self):
        d = self.after_the_repair_build()
        step = d.next_step()
        self.assertEqual((step.kind, step.ticket), ("gate", "repair-1"))
        seen: list[str] = []

        def boom(*_a, **_k):
            seen.append(self.tree("calc/mul.py"))  # the blocked files were put back for the test
            raise gates.GateError("boom")

        with mock.patch.object(gates, "_run_test", side_effect=boom):
            with self.assertRaises(driver.DriverError):
                d.run_gate(step)
        self.assertEqual((seen, gates.changed(self.repo)), ([MUL], ["tests/test_mul.py"]))  # only the repair's file is left
        self.finished(self.run_cli())
        self.assertEqual((self.files_of("repair-1"), self.files_of("mul")), (["tests/test_mul.py"], ["calc/mul.py"]))
        self.trailers("mul", "repair-1")

    def killed_script(self, kind: str, key: str, ticket: str) -> None:
        """state.json as a kill -9 leaves it: a free script was running, no session."""
        state = {**OLD_STATE, "status": "running", "pausable": True,
                 "script": {"key": key, "kind": kind, "ticket": ticket, "started": 0}}
        self.state.mkdir(exist_ok=True)
        (self.state / "state.json").write_text(json.dumps(state))

    def test_kill_during_verify_does_not_block_the_restart(self):
        self.use("add")
        self.plan([write("calc/add.py", SHORT)])
        self.killed_script("verify", "m1:verify:1", "m1")
        (self.repo / "dist").mkdir()
        (self.repo / "dist/app.js").write_text("built\n")  # what the verify's build left in the tree
        self.finished(self.run_cli())
        self.assertEqual((self.state / "quarantine/m1-verify-1-killed/dist/app.js").read_text(), "built\n")
        self.trailers("add")
        self.assertTrue(self.clean_tree())

    def test_kill_during_a_gate_keeps_the_built_files(self):
        self.use("add")
        self.plan([write("calc/add.py", SHORT)])
        self.finished(self.run_cli("run", "--max-steps", "1"), "stopped")  # add is built and stands at its gate
        self.killed_script("gate", "add:gate:1", "add")
        self.assertEqual(self.tree("calc/add.py"), SHORT)
        self.finished(self.run_cli())
        self.assertEqual((self.files_of("add"), self.runs()[-1]["outcome"]), (["calc/add.py"], "progressed"))
        self.assertFalse((self.state / "quarantine/add-gate-1-killed").exists())
        self.trailers("add")

    def test_stop_and_resume_in_wait(self):
        self.use("mul")
        self.plan([write("calc/mul.py", MUL), write("calc/mul.py", MUL), verdict(**OUTSIDE),
                   dict(write("tests/test_mul.py", FIXED), sleep_s=30), write("tests/test_mul.py", FIXED)])
        p = self.start()
        self.wait_for(lambda: self.running(4))
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual((self.st()["status"], self.runs()[-1]["outcome"]), ("stopped", "interrupted"))
        self.assertEqual((self.store()["mul"]["state"], self.store()["repair-1"]["state"]), ("wait", "build"))
        self.assertTrue(self.clean_tree())
        self.finished(self.run_cli())
        self.assertEqual((self.store()["mul"]["state"], self.files_of("mul")), ("done", ["calc/mul.py"]))
        self.trailers("mul", "repair-1")

    # ---- pause and kill
    def test_crash_then_pause_in_trim(self):
        self.use("add")
        self.plan([write("calc/add.py", LONG), {"partial": {"calc/add.py": "half\n"}, "sleep_s": 30},
                   dict(write("calc/add.py", SHORT), sleep_s=2)])
        p = self.start()
        self.wait_for(lambda: self.running(2, "calc/add.py", "half\n"))
        self.assertEqual(self.run_cli("pause").returncode, 0)
        self.kill9(p)
        self.assertEqual(self.run_cli().returncode, 0)  # the restart cleans up, then parks
        self.assertEqual((self.st()["status"], self.st()["step"], self.st()["script"]), ("paused", None, None))
        self.assertEqual(self.store()["add"]["state"], "trim")
        self.assertTrue(self.clean_tree())
        kept = self.state / "quarantine" / self.store()["add"]["kept"]
        self.assertEqual((kept / "calc/add.py").read_text(), LONG)
        self.assertEqual(len(self.calls("start")), 2)
        self.run_cli("resume")
        q = self.start()
        self.wait_for(lambda: len(self.calls("start")) == 3 and self.tree("calc/add.py") == LONG)  # the trim sees them
        self.assertEqual(q.wait(timeout=30), 0)
        self.assertEqual((self.st()["status"], self.tree("calc/add.py")), ("done", SHORT))
        self.assertEqual((self.store()["add"]["tier"], self.store()["add"]["gate_failures"]), (0, 0))
        self.trailers("add")

    def test_pause_cancelled_during_park_in_trim(self):
        self.use("add")
        self.plan([dict(write("calc/add.py", LONG), sleep_s=4), {"partial": {".claude/trim.json": "{}"}, "sleep_s": 30},
                   write("calc/add.py", SHORT)])
        wrapper = self.tmp / "wrapper.py"
        wrapper.write_text(WRAPPER.format(here=str(HERE)))
        argv = self.argv("run")
        argv[2] = str(wrapper)  # the dispatcher, but the pause is cancelled while park() has just run
        p = subprocess.Popen(argv, env=self.env(), stderr=subprocess.DEVNULL)
        self.procs.append(p)
        self.wait_for(lambda: self.calls("start") and self.st()["step"])
        self.assertEqual(self.run_cli("pause").returncode, 0)
        self.wait_for(lambda: self.running(2, "calc/add.py", LONG) and (self.repo / ".claude/trim.json").exists())
        self.assertFalse((self.state / "pause").exists())  # the loop went on and the trim has its files
        self.assertEqual(json.loads((self.state / "ignored-protected.json").read_text()), [])
        self.kill9(p)
        self.finished(self.run_cli())
        self.assertFalse((self.repo / ".claude/trim.json").exists())  # the trim's config is not the user's
        self.assertEqual(self.gate_log()[-1]["discarded"], [".claude/trim.json"])
        self.assertEqual((self.store()["add"]["tier"], self.store()["add"]["gate_failures"]), (0, 0))
        self.trailers("add")

    # ---- limits with no reset time
    def test_blind_limit_is_bounded(self):
        self.use("add")
        self.plan([], {"result": {"result": "limit", "is_error": True}, "exit": 1})
        self.finished(self.run_cli("run", "--blind-wait-s", "0"), "needs-user")
        self.assertEqual(len(self.calls("start")), 6)  # 3 waits, then 3 failed attempts
        self.assertEqual([r["outcome"] for r in self.runs()], ["rate-limited"] * 3 + ["failed"] * 3)
        self.assertEqual((self.st()["failures"], self.st()["limit_hits"]), ({"add:build:1": 3}, {"add:build:1": 3}))
        self.assertIn("step-failed", self.notify())
        self.run_cli("reset")
        self.assertEqual((self.st()["failures"], self.st()["limit_hits"]), ({}, {}))

    def test_limit_with_reset_time_is_never_a_failure(self):
        self.use("add")
        t0 = int(time.time())
        waits = [{"events": [limit_event("rejected", 1.0, t0 + 4 * (i + 1))], "sleep_s": 60} for i in range(4)]
        self.plan([*waits, write("calc/add.py", SHORT)])
        self.finished(self.run_cli("run", "--max-failures", "1", "--blind-wait-s", "0", timeout=120))
        self.assertEqual(len(self.calls("start")), 5)  # more waits than MAX_BLIND_LIMITS, none counted
        self.assertEqual((self.st()["failures"], self.st()["limit_hits"]), ({}, {}))
        self.trailers("add")


class RecoverySuite(suite_tests.SuiteCase):
    def red_after_add(self) -> driver.FactoryDriver:
        """add is built (a red test follows); its gate and commit ran in this process; the suite did not."""
        self.plan([write("calc/add.py", BROKEN), write("calc/add.py", ADD), write("calc/mul.py", MUL + "# built\n")])
        self.finished(self.go("--max-steps", "1"), "stopped")
        d = driver.FactoryDriver(self.repo, self.state, tickets=self.tickets, suite=SUITE)
        d.run_gate(d.next_step())
        return d

    def test_no_second_repair_after_a_kill(self):
        d = self.red_after_add()
        step = d.next_step()
        self.assertEqual(step.kind, "suite")
        with mock.patch.object(d.suite_state, "checked", side_effect=Killed):  # the repair exists, the check is not saved
            with self.assertRaises(Killed):
                d.run_suite(step)
        self.assertEqual(sorted(self.store()), ["add", "mul", "repair-1"])
        d2 = driver.FactoryDriver(self.repo, self.state, tickets=self.tickets, suite=SUITE)  # the restart
        again = d2.next_step()
        self.assertEqual(again.kind, "suite")
        d2.run_suite(again)
        self.assertEqual(sorted(self.store()), ["add", "mul", "repair-1"])
        self.assertEqual((self.checks()[-1]["repair"], self.checks()[-1]["new"], d2.alerts), ("", [], []))
        self.finished(self.go())
        self.assertEqual(sorted(self.commits()), ["add", "mul", "repair-1"])

    def test_suite_runs_after_a_kill_before_it(self):
        self.red_after_add()  # killed after the commit, before the suite
        self.finished(self.go())
        self.assertIn(("add", False, "repair-1"), self.summary())
        self.assertEqual(sorted(self.commits()), ["add", "mul", "repair-1"])

    def test_kill_during_the_suite_does_not_block_the_restart(self):
        mark, cmd = self.tmp / "mark", "python3 slow_suite.py"
        self.commit({"slow_suite.py": SLOW_SUITE.format(mark=str(mark))})
        self.use("add")
        self.plan([write("calc/add.py", ADD + "# built\n")])
        p = self.start("--suite", cmd)
        self.wait_for(lambda: (self.repo / "results.xml").exists() and (self.st().get("script") or {}).get("kind") == "suite")
        sha = self.st()["script"]["key"].split(":")[1]
        os.kill(p.pid, signal.SIGKILL)  # the dispatcher this test started
        p.wait()
        self.addCleanup(self.stop_suite, mark)  # the suite it started is left running, as the plan accepts
        r = self.run_cli("run", "--suite", cmd)
        self.finished(r)
        self.assertEqual((self.state / f"quarantine/suite-{sha}-killed/results.xml").read_text(), "<testsuite/>")
        self.assertEqual(self.commits(), ["add"])
        self.assertTrue(self.clean_tree())

    def test_files_moved_after_a_kill_are_told_and_a_second_kill_never_reuses_the_folder(self):
        """kill -9 during the suite; the user edits calc/mul.py; start. The edit leaves the tree, so the user is told
        how many files and where. A second kill and a second edit of the same file go to another folder."""
        mark, cmd = self.tmp / "mark", "python3 slow_suite.py"
        self.commit({"slow_suite.py": SLOW_SUITE.format(mark=str(mark))})
        self.use("add")
        self.plan([write("calc/add.py", ADD + "# built\n")])
        p = self.start("--suite", cmd)
        self.wait_for(lambda: (self.repo / "results.xml").exists() and (self.st().get("script") or {}).get("kind") == "suite")
        key = self.st()["script"]["key"]
        os.kill(p.pid, signal.SIGKILL)  # the dispatcher this test started
        p.wait()
        self.addCleanup(self.stop_suite, mark)
        (self.repo / "calc/mul.py").write_text("# edit one\n" + MUL)
        self.finished(self.run_cli("run", "--suite", cmd))
        name = key.replace(":", "-") + "-killed"
        self.assertEqual((self.state / "quarantine" / name / "calc/mul.py").read_text(), "# edit one\n" + MUL)
        told = [x for x in self.notify().splitlines() if "files-moved" in x]
        self.assertEqual(len(told), 1)
        self.assertIn("2 files", told[0])
        self.assertIn(f"quarantine/{name}", told[0])
        Recovery.killed_script(self, "suite", key, "")  # the second kill: state.json as it leaves it
        (self.repo / "calc/mul.py").write_text("# edit two\n" + MUL)
        self.finished(self.run_cli("run", "--suite", cmd))
        self.assertEqual((self.state / "quarantine" / name / "calc/mul.py").read_text(), "# edit one\n" + MUL)
        self.assertEqual((self.state / "quarantine" / f"{name}-2" / "calc/mul.py").read_text(), "# edit two\n" + MUL)
        told = [x for x in self.notify().splitlines() if "files-moved" in x]
        self.assertEqual(len(told), 2)
        self.assertIn("1 file ", told[1])
        self.assertIn(f"quarantine/{name}-2", told[1])
        self.assertTrue(self.clean_tree())

    def test_a_restart_after_a_kill_with_nothing_left_tells_nothing(self):
        self.use("add")
        self.plan([write("calc/add.py", SHORT)])
        Recovery.killed_script(self, "suite", "suite:abc1234", "")
        self.finished(self.run_cli())
        self.assertNotIn("files-moved", self.notify())
        self.assertFalse((self.state / "quarantine/suite-abc1234-killed").exists())

    @staticmethod
    def stop_suite(mark: Path) -> None:
        try:
            os.kill(int(mark.read_text()), signal.SIGKILL)
        except (OSError, ValueError):
            pass

    # ---- old state files
    def old_files(self, **extra) -> None:
        self.state.mkdir()
        judge = {**TICKETS["add"], **OLD_TICKET, "state": "judge", "round": 3, "tier": 2, "gate_failures": 2,
                 "last_failure": ["test: `python3 -m unittest tests.test_add` exited 1"]}
        (self.state / "tickets.json").write_text(json.dumps({"version": 1, "tickets": [judge, {**TICKETS["mul"], **OLD_TICKET}]}))
        (self.state / "state.json").write_text(json.dumps({**OLD_STATE, **extra}))
        self.tickets = None
        self.plan([sharpen("Write add as its test says."), write("calc/add.py", ADD + "# built\n"),
                   write("calc/mul.py", MUL + "# built\n")])
        self.finished(self.run_cli())
        self.assertEqual(sorted(self.commits()), ["add", "mul"])
        self.assertEqual([r["role"] for r in self.runs()], ["judge", "builder", "builder"])
        self.assertEqual((self.store()["add"]["trimmed"], self.store()["add"]["kept"]), (False, ""))
        self.assertEqual(self.st()["limit_hits"], {})

    def test_041_state_files_resume(self):
        self.old_files()
        self.assertEqual((self.st()["pausable"], self.st()["script"]), (True, None))

    def test_050_state_files_resume(self):
        self.old_files(pausable=True, script=None, limits={"claude": {"five_hour": 0.85, "seven_day": 0.7}})
        self.assertEqual((self.st()["pausable"], self.st()["script"]), (True, None))
        self.assertEqual(self.st()["limits"], {"claude": {"five_hour": 0.85, "seven_day": 0.7}})


if __name__ == "__main__":
    unittest.main()
