"""Tests for runner.py using only fake_claude.py as the child.

Run command:
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_runner.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import runner  # noqa: E402

FAKE = HERE / "fake_claude.py"


def _wait_for(predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _pid_dead(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


class RunnerTests(unittest.TestCase):
    def setUp(self):
        os.chmod(FAKE, 0o755)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.scenario = self.tmp / "scenario.json"
        self.log = self.tmp / "steps" / "001-a.jsonl"

    def scen(self, default=None, calls=None):
        self.scenario.write_text(json.dumps({"calls": calls or [], "default": default or {}}))

    def env(self):
        return dict(os.environ, FAKE_CLAUDE_SCENARIO=str(self.scenario))

    def calls(self):
        path = Path(str(self.scenario) + ".calls.jsonl")
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line]

    def run_fake(self, on_tick=lambda: None, timeout_s=20, tick_s=0.2, on_line=None, on_start=None):
        lines, starts = [], []
        outcome = runner.run_step(
            [str(FAKE), "-p", "x"], self.work, self.env(), self.log,
            on_start=on_start or (lambda pid, pgid: starts.append((pid, pgid))),
            on_line=on_line or lines.append, on_tick=on_tick,
            timeout_s=timeout_s, tick_s=tick_s, kill_grace_s=2.0)
        return outcome, lines, starts

    def test_lines_logged_in_order_and_exit_code_passes(self):
        self.scen({"events": [{"n": 1}, {"n": 2}], "exit": 3})
        order = []
        outcome, lines, starts = self.run_fake(
            on_start=lambda pid, pgid: order.append("start"),
            on_line=lambda ln: order.append("line"))
        self.assertEqual(outcome.exit_code, 3)
        self.assertIsNone(outcome.killed)
        self.assertEqual(order[0], "start")
        logged = self.log.read_text().splitlines()
        self.assertEqual([json.loads(x).get("n") for x in logged[:2]], [1, 2])
        self.assertEqual(json.loads(logged[2])["type"], "result")
        self.assertEqual(len(logged), 3)
        self.assertEqual(order.count("line"), 3)
        self.assertTrue(self.log.with_suffix(".stderr").exists())
        self.assertGreater(outcome.ended, outcome.started - 1)

    def test_on_line_receives_lines_in_order(self):
        self.scen({"events": [{"n": 1}, {"n": 2}, {"n": 3}]})
        outcome, lines, _ = self.run_fake()
        self.assertEqual([json.loads(x).get("n") for x in lines[:3]], [1, 2, 3])
        self.assertEqual(outcome.exit_code, 0)

    def test_timeout_kills_group(self):
        self.scen({"sleep_s": 30})
        t0 = time.monotonic()
        outcome, _, starts = self.run_fake(timeout_s=1)
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(outcome.killed, "timeout")
        self.assertIsNone(outcome.exit_code)
        pid, pgid = starts[0]
        self.assertTrue(_pid_dead(pid))
        self.assertFalse(runner.orphan_alive(pid, pgid, str(FAKE)))

    def test_on_tick_reason_stops_step(self):
        self.scen({"sleep_s": 30})
        ticks = []

        def tick():
            ticks.append(1)
            return "rate-limited" if len(ticks) >= 2 else None
        t0 = time.monotonic()
        outcome, _, starts = self.run_fake(on_tick=tick)
        self.assertLess(time.monotonic() - t0, 6)
        self.assertEqual(outcome.killed, "stopped")
        self.assertEqual(outcome.reason, "rate-limited")
        self.assertIsNone(outcome.exit_code)
        self.assertTrue(_pid_dead(starts[0][0]))

    def test_partial_files_exist_before_sleep_ends(self):
        self.scen({"partial": {"rounds/1/durations.md": "half"}, "sleep_s": 30})
        target = self.work / "rounds" / "1" / "durations.md"
        seen = []

        def tick():
            if target.exists():
                seen.append(target.read_text())
                return "enough"
            return None
        t0 = time.monotonic()
        outcome, _, _ = self.run_fake(on_tick=tick)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertEqual(seen[:1], ["half"])
        self.assertEqual(outcome.killed, "stopped")

    def test_kill_group_and_orphan_alive(self):
        self.scen({"sleep_s": 30})
        proc = subprocess.Popen([str(FAKE)], cwd=str(self.work), env=self.env(),
                                stdout=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertTrue(_wait_for(lambda: any(c["event"] == "start" for c in self.calls())))
        pid = proc.pid
        pgid = os.getpgid(pid)
        self.assertEqual(pgid, pid)
        self.assertTrue(runner.orphan_alive(pid, pgid, str(FAKE)))
        self.assertFalse(runner.orphan_alive(pid, pgid, "/no/such/other_binary"))
        runner.kill_group(pgid, grace_s=2.0)
        self.assertFalse(runner.orphan_alive(pid, pgid, str(FAKE)))
        self.assertTrue(_pid_dead(pid))
        runner.kill_group(pgid, grace_s=1.0)  # a dead group is ignored

    def test_overlapping_calls_record_overlap(self):
        self.scen({"sleep_s": 30})
        procs = []
        for _ in range(2):
            p = subprocess.Popen([str(FAKE)], cwd=str(self.work), env=self.env(),
                                 stdout=subprocess.DEVNULL, start_new_session=True)
            procs.append(p)
            self.addCleanup(lambda p=p: p.poll() is None and p.kill())
            want = len(procs)
            self.assertTrue(_wait_for(lambda: len(self.calls()) >= want))
        starts = [c for c in self.calls() if c["event"] == "start"]
        self.assertEqual([s["i"] for s in starts], [0, 1])
        self.assertFalse(starts[0]["overlap"])
        self.assertTrue(starts[1]["overlap"])
        for p in procs:
            runner.kill_group(p.pid, grace_s=2.0)

    def test_sequential_calls_do_not_overlap(self):
        self.scen({})
        self.run_fake()
        self.run_fake()
        starts = [c for c in self.calls() if c["event"] == "start"]
        self.assertEqual(len(starts), 2)
        self.assertFalse(any(s["overlap"] for s in starts))

    def test_child_stdin_is_devnull_not_parents(self):
        self.scen({})
        rd, wr = os.pipe()  # an open, empty pipe as the parent's stdin would hang a reader
        saved = os.dup(0)
        self.addCleanup(os.close, saved)
        os.dup2(rd, 0)
        try:
            outcome, _, _ = self.run_fake(timeout_s=10)
        finally:
            os.dup2(saved, 0)
            os.close(rd)
            os.close(wr)
        self.assertEqual(outcome.exit_code, 0)
        starts = [c for c in self.calls() if c["event"] == "start"]
        self.assertTrue(starts[0]["stdin_devnull"])

    def test_calls_then_default(self):
        self.scen(default={"exit": 0}, calls=[{"exit": 7}])
        first, _, _ = self.run_fake()
        second, _, _ = self.run_fake()
        self.assertEqual((first.exit_code, second.exit_code), (7, 0))


class FakeRolesTests(unittest.TestCase):
    def setUp(self):
        os.chmod(FAKE, 0o755)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.scenario = self.tmp / "s.json"

    def call(self, role=None):
        env = dict(os.environ, FAKE_CLAUDE_SCENARIO=str(self.scenario))
        env.pop("FACTORY_ROLE", None)
        if role:
            env["FACTORY_ROLE"] = role
        out = subprocess.run([str(FAKE), "-p", "x"], cwd=self.tmp, env=env, capture_output=True, text=True)
        return json.loads(out.stdout.splitlines()[-1])["result"]

    def starts(self):
        lines = Path(str(self.scenario) + ".calls.jsonl").read_text().splitlines()
        return [json.loads(x) for x in lines if '"start"' in x]

    def test_roles_interleave(self):
        act = lambda r: {"result": {"result": r}}
        self.scenario.write_text(json.dumps({"calls": [act("g0")], "default": act("g"), "roles": {
            "planner": {"calls": [act("p0"), act("p1")], "default": act("pd")},
            "builder": {"default": act("bd")}}}))
        got = [self.call("planner"), self.call("builder"), self.call("planner"),
               self.call("planner"), self.call("other"), self.call()]
        self.assertEqual(got, ["p0", "bd", "p1", "pd", "g", "g"])
        self.assertEqual([r["role"] for r in self.starts()],
                         ["planner", "builder", "planner", "planner", "other", ""])
        self.assertEqual([r["i"] for r in self.starts()], [0, 1, 2, 3, 4, 5])

    def test_no_roles_unchanged(self):
        self.scenario.write_text(json.dumps({"calls": [{"result": {"result": "a"}}],
                                             "default": {"result": {"result": "d"}}}))
        self.assertEqual([self.call("planner"), self.call("planner")], ["a", "d"])
        self.assertEqual(self.starts()[0]["role"], "planner")


if __name__ == "__main__":
    unittest.main()
