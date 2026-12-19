"""Tests for dispatcher.py, driven through its CLI with the fake claude (no real model call).

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_dispatcher.py
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import dispatcher  # noqa: E402
import driver  # noqa: E402
import fixture  # noqa: E402
import gates  # noqa: E402
from backends import ClaudeBackend  # noqa: E402
from driver import UsageError, check_repo  # noqa: E402

REPO_ROOT = HERE.parents[4]
DISPATCHER = HERE / "dispatcher.py"
FAKE = HERE / "fake_claude.py"
SLUG = "textkit"
OWN = {"slugify": ("textkit/slug.py", "slug"), "durations": ("textkit/durations.py", "durations"),
       "cells": ("textkit/cells.py", "cells")}


def good(tid: str) -> dict:
    """A build session that writes the reference solution of one ticket."""
    path, name = OWN[tid]
    return {"write": {path: fixture.reference(name)}}


def full_calls() -> list[dict]:
    return [good(tid) for tid in OWN]


def sharpen(body: str) -> dict:
    block = json.dumps({"action": "sharpen", "body": body, "reason": "clearer"})
    return {"result": {"result": f"Verdict.\n```json verdict\n{block}\n```\n"}}


def limit_event(status: str, util: float, resets_at: int) -> dict:
    win = {"utilization": util, "resetsAt": resets_at, "status": status}
    return {"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": resets_at, "rateLimitType": "five_hour",
        "unifiedWindows": {"five_hour": win}}}


def flag(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def setUpModule():
    os.chmod(FAKE, 0o755)


class DispatcherTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = fixture.make_product(self.tmp / "repo")
        self.tickets: Path | None = fixture.tickets_file()
        self.state = self.tmp / "state"
        self.scenario = self.tmp / "scenario.json"
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self.reap)

    def reap(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
        for rec in self.calls("start"):
            try:
                os.kill(rec["pid"], signal.SIGKILL)
            except OSError:
                pass

    # ---- helpers
    def plan(self, calls: list[dict], default: dict | None = None):
        self.scenario.write_text(json.dumps({"calls": calls, "default": default or {}}))

    def argv(self, cmd="run", *extra: str) -> list[str]:
        base = [sys.executable, "-I", str(DISPATCHER), cmd, str(self.repo), "--state-dir", str(self.state)]
        if cmd != "run":
            return base + list(extra)
        tickets = ["--tickets", str(self.tickets)] if self.tickets else []
        return base + ["--slug", SLUG, "--claude", str(FAKE), "--heartbeat-s", "1", "--reset-slack-s", "0",
                       "--limit-grace-s", "1", "--step-timeout-s", "20", *tickets, *extra]

    def env(self) -> dict:
        return {**os.environ, "FACTORY_CLAUDE": str(FAKE), "FAKE_CLAUDE_SCENARIO": str(self.scenario)}

    def start(self, *extra: str) -> subprocess.Popen:
        p = subprocess.Popen(self.argv("run", *extra), env=self.env(), stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def run_cli(self, cmd="run", *extra: str, timeout=60) -> subprocess.CompletedProcess:
        return subprocess.run(self.argv(cmd, *extra), env=self.env(), capture_output=True, text=True,
                              timeout=timeout)

    def calls(self, event: str | None = None) -> list[dict]:
        path = Path(str(self.scenario) + ".calls.jsonl")
        recs = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
        return [r for r in recs if event is None or r["event"] == event]

    def runs(self) -> list[dict]:
        path = self.state / "runs.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def st(self) -> dict:
        return json.loads((self.state / "state.json").read_text())

    def notify(self) -> str:
        path = self.state / "notify.log"
        return path.read_text() if path.exists() else ""

    def wait_for(self, cond, secs=20.0):
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return
            time.sleep(0.1)
        self.fail("condition not met in time")

    def assert_fake_only(self):
        """Every recorded session ran the fake: it logged a start for each non-interrupted run."""
        real = [r for r in self.runs() if r["outcome"] != "interrupted"]
        self.assertGreaterEqual(len(self.calls("start")), len(real))
        self.assertEqual(ClaudeBackend().resolve_binary(str(FAKE)), str(FAKE))

    def finished(self, p: subprocess.CompletedProcess, status="done"):
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.st()["status"], status)
        self.assert_fake_only()
        self.assertFalse(any(c["overlap"] for c in self.calls("start")))

    def store(self) -> dict:
        return {t["id"]: t for t in json.loads((self.state / "tickets.json").read_text())["tickets"]}

    def gate_log(self) -> list[dict]:
        path = self.state / "gates.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def commits(self) -> list[str]:
        """The ticket ids of the Factory-Ticket trailers in the product repo, newest first."""
        out = gates.git(self.repo, "log", "--format=%B")
        return [x.split(": ", 1)[1] for x in out.splitlines() if x.startswith("Factory-Ticket: ")]

    def models(self) -> list[str]:
        return [flag(c["argv"], "--model") for c in self.calls("start")]

    def prompt(self, i: int) -> str:
        return flag(self.calls("start")[i]["argv"], "-p")

    # ---- tests
    def test_full_run(self):
        self.plan(full_calls())
        p = self.run_cli()
        self.finished(p)
        starts = self.calls("start")
        self.assertEqual(len(starts), 3)
        self.assertEqual(self.models(), ["haiku"] * 3)
        argv = starts[0]["argv"]
        for want in ("--safe-mode", "--system-prompt", "--tools", "--strict-mcp-config", "--max-budget-usd"):
            self.assertIn(want, argv)
        self.assertIn("Edit(textkit/slug.py)", flag(argv, "--allowedTools").split(","))
        self.assertTrue(self.prompt(0).startswith("Working directory:"))
        self.assertEqual(starts[0]["env"]["CLAUDE_CODE_RETRY_WATCHDOG"], "1")
        self.assertEqual([r["outcome"] for r in self.runs()], ["progressed"] * 3)
        self.assertEqual([r["ticket"] for r in self.runs()], list(OWN))
        self.assertEqual(self.st()["completed"], ["slugify:build:1", "durations:build:1", "cells:build:1"])
        self.assertEqual(sorted(self.commits()), sorted(OWN))  # one Factory-Ticket commit per ticket
        self.assertEqual([g["ok"] for g in self.gate_log()], [True] * 3)
        self.assertIn("3 tickets done, 0 dropped", self.notify())

    def test_failed_gate_retries_with_stronger_model(self):
        self.plan([{}] + full_calls())
        self.finished(self.run_cli())
        self.assertEqual(self.models()[:2], ["haiku", "sonnet"])
        self.assertIn("failed the gate", self.prompt(1))
        self.assertIn("test: `python3 -m unittest spec.test_slug", self.prompt(1))
        self.assertNotIn("failed the gate", self.prompt(0))
        self.assertEqual([g["ok"] for g in self.gate_log()], [False, True, True, True])
        self.assertTrue(self.gate_log()[0]["lines"][0].startswith("test:"))

    def test_two_failures_go_to_judge(self):
        self.plan([{}, {}, sharpen("Write slugify as the docstring says; start from the docstring.")]
                  + full_calls())
        self.finished(self.run_cli())
        self.assertEqual(self.models()[:4], ["haiku", "sonnet", "opus", "sonnet"])
        judge = self.calls("start")[2]["argv"]
        self.assertEqual(flag(judge, "--tools"), "Read,Glob,Grep")
        self.assertIn("Gate failures: 2", self.prompt(2))
        self.assertIn("start from the docstring", self.prompt(3))
        self.assertEqual([r["role"] for r in self.runs()][:4], ["builder", "builder", "judge", "builder"])
        self.assertEqual(self.store()["slugify"]["state"], "done")

    def test_workers_do_not_inherit_the_callers_effort(self):
        self.plan([{}, {}, sharpen("Write slugify as the docstring says; start from the docstring.")]
                  + full_calls())
        with mock.patch.dict(os.environ, {"CLAUDE_EFFORT": "xhigh", "CLAUDE_CODE_EFFORT_LEVEL": "max"}):
            self.finished(self.run_cli())
        want = ["medium", "medium", "high", "medium"]  # haiku, sonnet, opus judge, sonnet
        starts = self.calls("start")
        self.assertEqual([flag(c["argv"], "--effort") for c in starts][:4], want)
        self.assertEqual([r["effort"] for r in self.runs()][:4], want)
        for c in starts:
            self.assertEqual((c["env"]["CLAUDE_EFFORT"], c["env"]["CLAUDE_CODE_EFFORT_LEVEL"]), (None, None))

    def test_judged_ticket_failing_needs_user(self):
        one = json.loads(fixture.tickets_file().read_text())
        one["tickets"] = one["tickets"][:1]
        self.tickets = self.tmp / "one.json"
        self.tickets.write_text(json.dumps(one))
        self.plan([{}, {}, sharpen("Try again, reading the docstring first.")], {})
        self.finished(self.run_cli(), "needs-user")
        self.assertEqual(len(self.calls("start")), 4)
        self.assertIn("slugify", self.notify())
        self.assertIn("needs-user", self.notify())
        self.assertEqual(self.store()["slugify"]["state"], "needs-user")

    def test_usage_limit_pause(self):
        resets = int(time.time()) + 5
        calls = full_calls()
        calls[0]["events"] = [limit_event("allowed", 0.9, resets)]
        self.plan(calls)
        self.finished(self.run_cli())
        starts = self.calls("start")
        self.assertEqual(len(starts), 3)
        self.assertGreaterEqual(starts[1]["t"], resets)
        self.assertLess(starts[0]["t"], resets)

    def test_step_that_waits_is_stopped(self):
        resets = int(time.time()) + 6
        waiting = {"events": [limit_event("rejected", 1.0, resets)], "sleep_s": 60}
        self.plan([waiting] + full_calls())
        self.finished(self.run_cli())
        starts = self.calls("start")
        first = self.runs()[0]
        self.assertEqual(first["outcome"], "rate-limited")
        self.assertLess(first["end"] - first["start"], 6)
        self.assertEqual(self.st()["failures"], {})
        self.assertGreaterEqual(starts[1]["t"], resets)
        self.assertEqual(len(starts), 4)

    def test_kill9_restart_no_duplicate(self):
        slug = self.repo / "textkit" / "slug.py"
        self.plan([{"partial": {"textkit/slug.py": "half\n"}, "sleep_s": 30}] + full_calls())
        p = self.start()
        self.wait_for(lambda: self.calls("start") and slug.exists() and slug.read_text() == "half\n"
                      and (self.state / "state.json").exists() and self.st()["step"]
                      and self.st()["step"]["child_pid"])
        orphan = self.calls("start")[0]["pid"]
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        os.kill(orphan, 0)  # the fake child outlived its dispatcher
        self.finished(self.run_cli())
        self.wait_for(lambda: subprocess.run(["ps", "-p", str(orphan)], capture_output=True).returncode != 0)
        self.assertEqual((self.state / "quarantine" / "001" / "textkit" / "slug.py").read_text(), "half\n")
        outcomes = [(r["key"], r["outcome"]) for r in self.runs()]
        self.assertEqual(outcomes[:2], [("slugify:build:1", "interrupted"), ("slugify:build:1", "progressed")])
        progressed = [r["key"] for r in self.runs() if r["outcome"] == "progressed"]
        self.assertEqual(sorted(progressed), sorted(set(progressed)))
        self.assertEqual(len(progressed), 3)
        self.assertEqual(sorted(self.commits()), sorted(OWN))
        seqs = [r["seq"] for r in self.runs()]
        self.assertEqual(len(seqs), len(set(seqs)))
        self.assertEqual(len(list((self.state / "steps").glob("*.jsonl"))), len(seqs))  # one log per run

    def test_unclean_build_quarantined(self):
        broken = {"write": {"textkit/slug.py": "half\n"}, "exit": 1}
        self.plan([broken] + full_calls())
        self.finished(self.run_cli())
        first = self.runs()[0]
        self.assertEqual((first["outcome"], first["clean"]), ("failed", False))
        self.assertEqual(first["quarantined"], ["textkit/slug.py"])
        self.assertTrue((self.state / "quarantine" / "001" / "textkit" / "slug.py").is_file())
        self.assertEqual(self.runs()[1]["key"], "slugify:build:1")
        self.assertEqual(self.st()["failures"], {"slugify:build:1": 1})

    def test_lock_single_dispatcher(self):
        self.plan([], {"sleep_s": 30})
        first = self.start()
        self.wait_for(lambda: self.calls("start"))
        second = self.run_cli()
        self.assertEqual(second.returncode, 75)
        self.assertIn("factory: another dispatcher holds", second.stderr)
        first.send_signal(signal.SIGTERM)
        self.assertEqual(first.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "stopped")
        self.assertEqual([r["outcome"] for r in self.runs()], ["interrupted"])
        self.assertIsNone(self.st()["step"])

    def test_three_failures_notify(self):
        self.plan([], {"exit": 1})
        self.finished(self.run_cli(), "needs-user")
        self.assertEqual(len(self.calls("start")), 3)
        self.assertEqual([(r["key"], r["outcome"]) for r in self.runs()], [("slugify:build:1", "failed")] * 3)
        self.assertIn("step-failed", self.notify())
        self.assertEqual(self.run_cli().returncode, 0)
        self.assertEqual(len(self.calls("start")), 3)
        self.assertEqual(self.run_cli("reset").returncode, 0)
        self.assertEqual((self.st()["failures"], self.st()["status"]), ({}, "stopped"))
        self.assertEqual(json.loads(self.run_cli("status").stdout)["slug"], SLUG)

    def test_auth_expired_notify(self):
        text = "Failed to authenticate: this login reached its time limit"
        expired = {"events": [{"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}],
                   "result": {"is_error": True, "total_cost_usd": 0, "result": text, "terminal_reason": "api_error"},
                   "exit": 1}
        self.plan([expired])
        self.finished(self.run_cli(), "needs-user")
        self.assertEqual(len(self.calls("start")), 1)
        self.assertEqual(self.runs()[0]["outcome"], "auth-expired")
        self.assertEqual(self.st()["failures"], {})
        self.assertIn("auth-expired", self.notify())

    def test_clean_step_mentioning_auth_phrase_progresses(self):
        text = "the docs say an invalid API key gives this error"
        calls = full_calls()
        calls[0]["events"] = [{"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}]
        self.plan(calls)
        self.finished(self.run_cli())
        self.assertEqual([r["outcome"] for r in self.runs()], ["progressed"] * 3)
        self.assertNotIn("auth-expired", self.notify())

    def test_codex_route_not_implemented(self):
        self.state.mkdir()
        (self.state / "config.json").write_text(json.dumps({"routing": {"roles": {"builder": "codex"}}}))
        self.plan([])
        p = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("backend-error", self.notify())
        self.assertIn("not implemented in phase 1", self.notify())
        self.assertEqual(self.calls("start"), [])
        self.assert_fake_only()

    def test_heartbeat(self):
        slow = dict(full_calls()[0], sleep_s=5)
        self.plan([slow] + full_calls()[1:])
        p = self.start()
        beats: set[float] = set()

        def sample() -> bool:
            if (self.state / "state.json").exists():
                s = self.st()
                if s["step"] and s["status"] == "running":
                    beats.add(s["last_beat"])
            return len(beats) >= 3

        self.wait_for(sample, 20)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assert_fake_only()

    def test_refuses_dirty_repo(self):
        (self.repo / "stray.txt").write_text("not mine\n")
        self.plan(full_calls())
        p = self.run_cli()
        self.assertEqual(p.returncode, 2)
        self.assertIn("factory:", p.stderr)
        self.assertEqual(self.calls("start"), [])
        self.assertTrue((self.repo / "stray.txt").exists())  # nothing was reset

    def test_usage_errors_exit_2(self):
        self.tickets = None  # no store and no --tickets
        self.plan([])
        p = self.run_cli()
        self.assertEqual(p.returncode, 2)
        self.assertIn("factory: no tickets", p.stderr)
        plain = self.tmp / "plain"
        plain.mkdir()
        with self.assertRaises(UsageError):
            check_repo(plain)
        with self.assertRaises(UsageError):
            check_repo(self.repo / "textkit")  # inside a repo, not its toplevel
        home = gates.toplevel(HERE)
        if home is not None:
            with self.assertRaises(UsageError):
                check_repo(home)  # in-process only: the dispatcher is never run on this repo
        self.assertEqual(self.calls("start"), [])

    def test_check_repo_allows_repo_nested_under_home(self):
        home = self.tmp / "outer"  # stands in for the repository that holds factory-kit
        home.mkdir()
        gates.git(home, "init", "-q")
        inner = fixture.make_product(home / "inner")
        with mock.patch.object(driver, "HERE", home):  # check_repo finds its home from driver.HERE
            self.assertEqual(check_repo(inner), inner.resolve())
            with self.assertRaises(UsageError):
                check_repo(home)

    def test_file_written_by_test_outside_owns_not_committed(self):
        one = json.loads(fixture.tickets_file().read_text())
        one["tickets"] = one["tickets"][:1]
        one["tickets"][0]["test"] = ("python3 -c \"open('report.txt', 'w').write('x'); import unittest; "
                                     "unittest.main(module=None, argv=['t', 'spec.test_slug', 'tests.test_basic'])\"")
        self.tickets = self.tmp / "one.json"
        self.tickets.write_text(json.dumps(one))
        self.plan([good("slugify")])
        self.finished(self.run_cli())
        self.assertEqual(self.store()["slugify"]["state"], "done")
        self.assertEqual([g["ok"] for g in self.gate_log()], [True])
        self.assertEqual(self.commits(), ["slugify"])
        shown = gates.git(self.repo, "show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(shown, ["textkit/slug.py"])
        self.assertFalse((self.repo / "report.txt").exists())

    # ---- pause: the run stops between steps, never inside one
    def clean_tree(self) -> bool:
        return gates.git(self.repo, "status", "--porcelain").strip() == ""

    def paused_notes(self) -> int:
        return sum(" paused \u2014 " in line for line in self.notify().splitlines())

    def test_pause_finishes_the_session_and_its_gate(self):
        self.plan([dict(good("slugify"), sleep_s=4), good("durations"), good("cells")])
        p = self.start()
        self.wait_for(lambda: self.calls("start") and self.st()["step"])
        asked = self.run_cli("pause")
        self.assertEqual(asked.returncode, 0, asked.stderr)
        self.assertEqual(asked.stdout.strip(), "pause asked: slugify:build:1 finishes first, then the run stops")
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual((self.st()["status"], self.st()["step"]), ("paused", None))
        self.assertTrue(self.st()["message"].startswith("paused: to go on: "))
        self.assertIn("dispatcher.py resume ", self.st()["message"])
        self.assertIn(f"--state-dir {self.state}", self.st()["message"])
        self.assertEqual(self.commits(), ["slugify"])
        self.assertTrue(self.clean_tree())
        self.assertTrue((self.state / "pause").exists())
        self.assertEqual(self.paused_notes(), 1)
        again = self.run_cli()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(len(self.calls("start")), 1)
        self.assertEqual((self.st()["status"], self.paused_notes()), ("paused", 1))
        self.assertEqual(self.run_cli("resume").stdout.strip(), "pause cleared")
        self.assertEqual(self.run_cli("resume").stdout.strip(), "no pause was asked")
        self.finished(self.run_cli())
        self.assertEqual(len(self.commits()), 3)
        self.assertTrue(self.clean_tree())

    def test_pause_after_a_failed_gate_leaves_a_clean_tree(self):
        wrong = {"write": {"textkit/slug.py": "def slugify(text):\n    return text\n"}, "sleep_s": 4}
        self.plan([wrong] + full_calls())
        p = self.start()
        self.wait_for(lambda: self.calls("start") and self.st()["step"])
        self.assertEqual(self.run_cli("pause").returncode, 0)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "paused")
        self.assertEqual([g["ok"] for g in self.gate_log()], [False])
        self.assertEqual(self.commits(), [])
        self.assertTrue(self.clean_tree())
        self.assertEqual(self.store()["slugify"]["state"], "todo")
        self.run_cli("resume")
        self.finished(self.run_cli())
        self.assertEqual(sorted(self.commits()), sorted(OWN))

    def test_pause_while_sleeping_stops_within_seconds(self):
        calls = full_calls()
        calls[0]["events"] = [limit_event("allowed", 0.9, int(time.time()) + 60)]
        self.plan(calls)
        p = self.start()
        self.wait_for(lambda: (self.state / "state.json").exists() and self.st()["status"] == "sleeping")
        self.assertEqual(self.store()["durations"]["state"], "build")
        (self.repo / "stray.txt").write_text("left behind\n")
        asked = self.run_cli("pause")
        self.assertEqual(asked.stdout.strip(), "pause asked: the run is waiting and stops within seconds")
        self.assertEqual(p.wait(timeout=5), 0)
        self.assertEqual(self.st()["status"], "paused")
        self.assertEqual(self.store()["durations"]["state"], "todo")
        self.assertTrue(self.clean_tree())
        moved = list((self.state / "quarantine").glob("pause-*/stray.txt"))
        self.assertEqual([m.read_text() for m in moved], ["left behind\n"])
        self.assertIn("1 stray file(s) moved to", self.st()["message"])
        self.assertEqual(len(self.calls("start")), 1)

    def test_sigterm_with_a_pause_asked_is_stopped_then_stays_paused(self):
        self.plan([{"sleep_s": 30}] + full_calls())
        p = self.start()
        self.wait_for(lambda: self.calls("start") and self.st()["step"] and self.st()["step"]["child_pid"])
        self.assertEqual(self.run_cli("pause").returncode, 0)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "stopped")
        self.assertTrue((self.state / "pause").exists())
        self.assertEqual([r["outcome"] for r in self.runs()], ["interrupted"])
        again = self.run_cli()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual((self.st()["status"], self.paused_notes()), ("paused", 1))
        self.assertEqual(self.st()["step"], None)
        self.assertEqual(self.store()["slugify"]["state"], "todo")  # parked, not left in build
        self.assertTrue(self.clean_tree())
        self.assertEqual(len(self.calls("start")), 1)
        self.assertTrue((self.state / "pause").exists())

    def test_resume_hint_names_the_command_that_reads_that_state_dir(self):
        repo = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: shutil.rmtree(repo, ignore_errors=True))
        default = dispatcher.resume_hint(repo, "s", repo / ".factory")
        self.assertIn("launchd.py resume", default)
        other = dispatcher.resume_hint(repo, "s", repo / "elsewhere")
        self.assertIn(f"dispatcher.py resume {repo} --state-dir {repo / 'elsewhere'}", other)
        self.assertNotIn("launchd.py", other)

    def test_a_pause_cancelled_while_parking_goes_on(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        (d / "pause").write_text('{"t": 1}')
        calls = []
        me = mock.Mock(dir=d, seq=1, repo=d, slug="s")
        me.driver.park.side_effect = lambda dest: (d / "pause").unlink() or calls.append(dest) or []
        self.assertIsNone(dispatcher.Dispatcher.pause(me))
        self.assertEqual(len(calls), 1)
        me.finish.assert_not_called()
        (d / "pause").write_text('{"t": 1}')  # still asked after parking: the run finishes paused
        me.driver.park.side_effect = None
        me.driver.park.return_value = []
        dispatcher.Dispatcher.pause(me)
        self.assertEqual(me.finish.call_args.args[:2], ("paused", "paused"))

    def test_crash_then_pause_cleans_up_first(self):
        slug = self.repo / "textkit" / "slug.py"
        self.plan([{"partial": {"textkit/slug.py": "half\n"}, "sleep_s": 30}] + full_calls())
        p = self.start()
        self.wait_for(lambda: self.calls("start") and slug.exists() and (self.state / "state.json").exists()
                      and self.st()["step"] and self.st()["step"]["child_pid"])
        orphan = self.calls("start")[0]["pid"]
        self.assertEqual(self.run_cli("pause").returncode, 0)
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        again = self.run_cli()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.wait_for(lambda: subprocess.run(["ps", "-p", str(orphan)], capture_output=True).returncode != 0)
        self.assertEqual([r["outcome"] for r in self.runs()], ["interrupted"])
        self.assertEqual((self.st()["status"], self.st()["step"]), ("paused", None))
        self.assertTrue(self.clean_tree())
        self.assertEqual(self.store()["slugify"]["state"], "todo")
        self.assertEqual(len(self.calls("start")), 1)

    def test_pause_refuses_an_old_dispatcher_and_a_missing_run(self):
        missing = self.run_cli("pause")
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(missing.stderr.strip(), f"factory: no run at {self.state}")
        self.assertFalse(self.state.exists())
        self.state.mkdir()
        for status in ("running", "sleeping"):
            (self.state / "state.json").write_text(json.dumps({"status": status, "step": None}))
            old = self.run_cli("pause")
            self.assertEqual(old.returncode, 2, status)
            self.assertIn("older than 0.5.0 and cannot pause; reinstall its agent first", old.stderr)
            self.assertFalse((self.state / "pause").exists())
        (self.state / "state.json").write_text(json.dumps({"status": "done", "step": None, "pausable": True}))
        done = self.run_cli("pause")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "nothing to pause: the run is done"))
        self.assertFalse((self.state / "pause").exists())
        (self.state / "state.json").write_text(json.dumps({"status": "running", "step": None, "pausable": True}))
        self.assertEqual(self.run_cli("pause").stdout.strip(),
                         "pause asked: the run stops before its next session or verify")
        self.assertTrue((self.state / "pause").exists())

    def test_reset_keeps_a_pause_and_done_clears_it(self):
        self.plan(full_calls())
        self.finished(self.run_cli("run", "--max-steps", "1"), "stopped")
        self.assertEqual(self.run_cli("pause").stdout.strip(),
                         "pause asked: no step is running; the run will not start until resume")
        self.assertEqual(self.run_cli("reset").returncode, 0)
        self.assertTrue((self.state / "pause").exists())
        self.assertEqual(self.st()["status"], "stopped")
        self.assertEqual(self.run_cli().returncode, 0)
        self.assertEqual(self.st()["status"], "paused")
        self.assertEqual(len(self.calls("start")), 1)
        self.run_cli("resume")
        self.plan([good("slugify"), good("durations"), dict(good("cells"), sleep_s=4)])  # the first call was used
        p = self.start()
        self.wait_for(lambda: len(self.calls("start")) == 3 and self.st()["step"])
        self.assertEqual(self.run_cli("pause").returncode, 0)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "done")
        self.assertFalse((self.state / "pause").exists())

    def test_tokens_and_limits_are_recorded(self):
        usage = {"input_tokens": 5, "output_tokens": 7, "cache_creation_input_tokens": 3,
                 "cache_read_input_tokens": 11}
        calls = full_calls()
        calls[0]["result"] = {"usage": usage}
        self.plan(calls)
        self.finished(self.run_cli("run", "--five-hour-max", "0.5"))
        tokens = [r["tokens"] for r in self.runs()]
        self.assertEqual(tokens, [{"input": 5, "cache_write": 3, "cache_read": 11, "output": 7}, None, None])
        self.assertTrue(all("tokens" in r for r in self.runs()))
        st = self.st()
        self.assertEqual(st["limits"], {"claude": {"five_hour": 0.5, "seven_day": 0.7}})
        self.assertIs(st["pausable"], True)
        self.assertIsNone(st["script"])


if __name__ == "__main__":
    unittest.main()
