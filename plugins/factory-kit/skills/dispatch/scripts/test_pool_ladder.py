"""Tests for the first judge (a worker pool) and the senior judge (Claude), run through the CLI with the fake claude,
fake codex and fake vibe (no real model call, no real home folder). The pools are proven by a real doctor.canary run,
as in test_pool_run.py (`PoolCase`).

The ladder with a first judge: build, retry at a higher effort, first judge on another model, one build, senior judge,
one build, needs-user. No step runs twice in it; a first judge that fails, says nonsense, is skipped or is killed
changes none of that.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_pool_ladder.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gates  # noqa: E402
import identities  # noqa: E402
import isolation  # noqa: E402
import report  # noqa: E402
import store  # noqa: E402
import track  # noqa: E402
from backends import get_backend, ladder_for  # noqa: E402
from test_dispatcher import sharpen  # noqa: E402
from test_ladder import MUL, SHORT, verdict, write  # noqa: E402
from test_pool_run import LIMIT, TICKETS, WRONG, PoolCase  # noqa: E402

MARKER = "WORKER-SAYS-NO-MARKER-7f3a"
STUCK = {"id": "add", "title": "Write add", "body": "Implement add in calc/add.py.", "owns": ["calc/add.py"],
         "test": "python3 -m unittest tests.test_add", "max_lines": 8, "state": "judge", "round": 3, "tier": 2,
         "gate_failures": 2, "last_failure": ["test: failed"]}
PATCH = '''import os, sys
sys.path.insert(0, {here!r})
import dispatcher, pools
from backends import ladder_for
real, flag = pools.PoolBook.pick, os.environ["POOL_TEST_FLAG"]


def pick(self, role, avoid_model=""):  # the first pick for a first judge ignores the proof: the session must refuse it
    if role == "first-judge" and not os.path.exists(flag):
        open(flag, "w").close()
        pool = self.pools["chatgpt-plan"]
        return pools.Pick(pool, ladder_for(pool, role), None, "")
    return real(self, role, avoid_model)


pools.PoolBook.pick = pick
sys.exit(dispatcher.main())
'''


def fj(**v) -> dict:
    """A codex call whose answer is a bare JSON verdict (what the schema gives); the parser fences it."""
    return {"message": v}


SHARP = fj(action="sharpen", body="Return the sum a + b.", reason="clearer")


class PoolLadder(PoolCase):
    def jconfig(self, builder, first=(), pools=("chatgpt-plan", "vibe-plan")) -> None:
        cfg = {"chatgpt-plan": {"backend": "codex", "binary": str(self.codex_bin)},
               "vibe-plan": {"backend": "vibe", "binary": str(self.vibe_bin)}}
        for name in cfg:
            cfg[name]["root"] = str(self.tmp / "pools" / name)
        roles = {"builder": list(builder)}
        if first:
            roles["first-judge"] = list(first)
        (self.state / "config.json").write_text(json.dumps({
            "version": 1, "routing": {"default": "claude-plan", "roles": roles}, "pools": {n: cfg[n] for n in pools}}))

    def ready(self, *names: str) -> None:
        for name in names:
            self.prove(name)

    def worker_running(self, scen: Path) -> bool:
        step = self.st().get("step") if (self.state / "state.json").exists() else None
        return bool(self.starts(scen) and step and step["child_pid"])

    def keys(self) -> list[str]:
        return [r["key"] for r in self.runs()]

    def shape(self) -> list[tuple]:
        return [(r["role"], r["backend"]) for r in self.runs()]

    def claude_blocked(self, secs: float) -> int:
        """The Claude pool is over its limit until `secs` from now: the senior judge has to wait."""
        reset = int(time.time() + secs)
        window = {"utilization": 0.99, "resets_at": reset, "status": "allowed"}
        (self.state / "state.json").write_text(json.dumps({
            "version": 1, "usage": {"claude": {"backend": "claude", "windows": {"five_hour": window}, "seen_at": 1}}}))
        return reset

    def stuck_state(self, *tickets: dict) -> None:
        """tickets.json as a run left it: the tickets exist already, so the dispatcher does not seed them."""
        (self.state / "tickets.json").write_text(json.dumps({"version": 1, "tickets": list(tickets)}))

    def no_leak(self, marker: str) -> None:
        """Text of a worker is in the senior's prompt and nowhere the user or the tracker reads."""
        for name in ("notify.log", "runs.jsonl", "state.json", "gates.jsonl", "pool-errors.jsonl"):
            path = self.state / name
            self.assertNotIn(marker, path.read_text() if path.exists() else "", name)
        for t in self.store().values():
            self.assertNotIn(marker, t["note"])
        self.assertNotIn(marker, self.message())
        shown = self.tmp / "shown"
        shutil.rmtree(shown, ignore_errors=True)
        shutil.copytree(self.state, shown / ".factory", ignore=shutil.ignore_patterns("steps", "quarantine"))
        rep = report.build(shown)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            track.summary(shown, None)
        for text in (json.dumps(rep), report.render(rep), out.getvalue()):
            self.assertNotIn(marker, text)

    # ---- the ladder
    def test_ladder_order(self):
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("chatgpt-plan", "vibe-plan")
        self.vibe([], write("calc/add.py", WRONG))
        self.codex([SHARP])
        self.plan([sharpen("The senior says: add returns a + b.")])
        self.ok(self.run_cli(), "needs-user")
        self.assertEqual(self.shape(), [("builder", "vibe"), ("builder", "vibe"), ("first-judge", "codex"),
                                        ("builder", "vibe"), ("judge", "claude"), ("builder", "vibe")])
        self.assertEqual(self.keys(), ["add:build:1", "add:build:2", "add:first-judge:2", "add:build:3",
                                       "add:judge:3", "add:build:4"])
        self.assertEqual(len(set(self.keys())), 6, "no step ran twice")
        self.assertEqual([r["effort"] for r in self.runs()], ["high", "max", "high", "max", "high", "max"])
        self.assertEqual([r["model"] for r in self.runs()][2:5], ["gpt-6.2-sol", "mistral-5-0-flash", "opus"])
        self.assertEqual((len(self.starts(self.vscen)), len(self.starts(self.cscen)), len(self.calls("start"))), (4, 1, 1))
        add = self.store()["add"]
        self.assertEqual((add["state"], add["first_judged"], add["judged"], add["advice"]), ("needs-user", True, True, ""))
        self.assertIn("Gate failures: 2", self.starts(self.cscen)[0]["argv"][-1])
        self.assertNotIn("An earlier judge said", self.prompt(0))
        self.assertIn("--output-schema", self.starts(self.cscen)[0]["argv"])
        self.assertEqual(self.notify().count("needs-user"), 1)
        self.assertEqual(self.commits(), [])

    def test_no_first_judge_listed_is_the_060_ladder(self):
        self.use("add")
        self.jconfig(["vibe-plan"])  # pools, but no first judge: the senior judge takes the second failure
        self.ready("vibe-plan")
        self.vibe([], write("calc/add.py", WRONG))
        self.plan([sharpen("The senior says: add returns a + b.")])
        self.ok(self.run_cli(), "needs-user")
        self.assertEqual(self.shape(), [("builder", "vibe"), ("builder", "vibe"), ("judge", "claude"), ("builder", "vibe")])
        self.assertEqual(self.keys(), ["add:build:1", "add:build:2", "add:judge:2", "add:build:3"])
        add = self.store()["add"]
        self.assertEqual((add["first_judged"], add["judged"], add["advice"]), (False, True, ""))
        self.assertEqual(len(self.starts(self.cscen)), 0)

    def test_claude_only_ladder_is_unchanged(self):
        self.use("add")
        self.plan([{}, {}, sharpen("Return a + b.")], {})
        self.ok(self.run_cli(), "needs-user")
        self.assertEqual(self.models(), ["haiku", "sonnet", "opus", "sonnet"])
        self.assertEqual(self.keys(), ["add:build:1", "add:build:2", "add:judge:2", "add:build:3"])
        add = self.store()["add"]
        self.assertEqual((add["first_judged"], add["judged"], add["advice"], add["pool"]), (False, True, "", ""))
        self.assertNotIn("An earlier judge said", self.prompt(2))
        self.assertIsNone(self.st().get("pools"))

    def test_first_judge_is_read_only_on_both_backends(self):
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        first = identities.load_identity("first-judge")
        self.assertEqual((first.tools, "Edit" in first.tools, first.models), (["Read", "Glob", "Grep"], False, {}))
        ticket = {**json.loads(json.dumps(store.DEFAULTS)), **TICKETS["add"]}
        for name, backend, ro, rw in (("chatgpt-plan", "codex", ":read-only", ":workspace"),
                                      ("vibe-plan", "vibe", "profile.ro.sb", "profile.sb")):
            pool, impl = self.pool(name), get_backend(backend)
            iso = isolation.plan(self.repo, self.state, None, pool)
            binary = impl.resolve_binary(pool.binary)
            for role, kind, want in (("first-judge", "first-judge", ro), ("builder", "build", rw)):
                ident = identities.load_identity(role)
                req = identities.request(ident, ticket, kind, backend, self.repo, ladder=ladder_for(pool, role))
                launch = impl.launch(binary, pool, iso, req, os.environ, self.tmp / "x.jsonl")
                text = (pool.home / "config.toml").read_text() if backend == "codex" else " ".join(launch.cmd)
                self.assertIn(want, text, (name, role))
                self.assertEqual(("Edit" in req.tools), role == "builder")
                if role == "builder":  # the other profile is not the one in use
                    self.assertNotIn(ro, text, (name, role))
                elif backend == "codex":
                    self.assertNotIn(rw, text, (name, role))

    # ---- the first judge's opinion
    def test_first_judge_drop_goes_to_senior(self):
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("chatgpt-plan", "vibe-plan")
        self.vibe([], write("calc/add.py", WRONG))
        self.codex([fj(action="drop", reason=f"{MARKER} the spec is wrong")])
        self.plan([verdict(action="drop", reason="the senior agrees")])
        self.ok(self.run_cli("run", "--max-steps", "3"), "stopped")
        add = self.store()["add"]  # the first judge never drops: the senior has the ticket now
        self.assertEqual((add["state"], add["note"], add["first_judged"], add["judged"]), ("judge", "", True, False))
        self.assertEqual(add["advice"], f"{MARKER} the spec is wrong")
        self.assertEqual(len(self.calls("start")), 0)
        self.ok(self.run_cli())
        add = self.store()["add"]
        self.assertEqual((add["state"], add["note"], add["advice"]), ("dropped", "the senior agrees", ""))
        self.assertEqual(self.shape()[2:], [("first-judge", "codex"), ("judge", "claude")])
        senior = self.prompt(0)
        self.assertIn(f"An earlier judge said: {MARKER} the spec is wrong", senior)
        self.assertIn("another model's opinion", senior)
        self.assertNotIn(MARKER, self.starts(self.cscen)[0]["argv"][-1])
        self.no_leak(MARKER)

    def test_advice_survives_a_rejected_senior_verdict(self):
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("chatgpt-plan", "vibe-plan")
        self.vibe([], write("calc/add.py", WRONG))
        self.codex([fj(action="drop", reason=f"{MARKER} give up")])
        self.plan([{"result": {"result": "no block here"}}, verdict(action="drop", reason="the senior agrees")])
        self.ok(self.run_cli())
        self.assertEqual([r["outcome"] for r in self.runs()][2:], ["progressed", "failed", "progressed"])
        for i in (0, 1):
            self.assertIn(f"An earlier judge said: {MARKER} give up", self.prompt(i))
        self.assertIn("verdict rejected: no verdict block", self.prompt(1))
        self.no_leak(MARKER)

    def test_split_children_go_to_the_senior_next(self):
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("chatgpt-plan", "vibe-plan")
        kids = [{"id": "add-a", "title": "Part a", "body": "Implement add.", "owns": ["calc/add.py"]},
                {"id": "add-b", "title": "Part b", "body": "Implement add.", "owns": ["calc/add.py"]}]
        self.vibe([write("calc/add.py", WRONG), write("calc/add.py", WRONG), write("calc/add.py", WRONG),
                   write("calc/add.py", SHORT), write("calc/add.py", SHORT)])
        self.codex([fj(action="split", tickets=kids, reason="two parts")])
        self.plan([sharpen("The senior says: return a + b.")])
        self.ok(self.run_cli())
        self.assertEqual(self.keys()[2:5], ["add:first-judge:2", "add-a:build:1", "add-a:judge:1"])
        self.assertEqual(len(self.starts(self.cscen)), 1, "a child is not given a first judge again")
        self.assertEqual([r["role"] for r in self.runs()][2:], ["first-judge", "builder", "judge", "builder", "builder"])
        tickets = self.store()
        self.assertEqual([tickets[i]["state"] for i in ("add", "add-a", "add-b")], ["done"] * 3)
        self.assertEqual((tickets["add"]["judged"], tickets["add"]["first_judged"]), (False, True))
        self.assertEqual((tickets["add-a"]["judged"], tickets["add-a"]["first_judged"]), (True, True))

    def test_same_model_skips_to_senior(self):
        self.use("add")
        self.jconfig(["chatgpt-plan"], ["chatgpt-plan"])  # the same pool and model built it: no other opinion
        self.ready("chatgpt-plan")
        self.codex([write("calc/add.py", WRONG), write("calc/add.py", WRONG), write("calc/add.py", SHORT)])
        self.plan([sharpen("The senior says: add returns a + b.")])
        self.ok(self.run_cli())
        self.assertEqual(self.shape(), [("builder", "codex"), ("builder", "codex"), ("judge", "claude"), ("builder", "codex")])
        self.assertEqual(len(self.starts(self.cscen)), 3)
        self.assertEqual(self.pool_off_lines(), [])
        self.assertEqual((self.store()["add"]["first_judged"], self.store()["add"]["advice"]), (True, ""))

    def bad_first_judge(self, first: dict, default=None, *extra: str) -> list:
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("chatgpt-plan", "vibe-plan")
        self.vibe([write("calc/add.py", WRONG), write("calc/add.py", WRONG), write("calc/add.py", SHORT)])
        self.codex([first, first], default or first)
        self.plan([sharpen("The senior says: add returns a + b.")])
        t0 = time.time()
        self.ok(self.run_cli("run", *extra))
        self.assertLess(time.time() - t0, 60, "the first judge never sleeps")
        self.assertEqual([v for v in self.st()["sleep_until"].values() if v], [])
        self.assertEqual([r for r in self.shape() if r[0] == "judge"], [("judge", "claude")])
        add = self.store()["add"]
        self.assertEqual((add["state"], add["first_judged"], add["note"], add["advice"]), ("done", True, "", ""))
        self.assertNotIn("verdict rejected", self.prompt(0))  # what a worker said never reaches the senior this way
        return [r["role"] for r in self.runs()]

    def test_bad_first_judge_skips_to_senior(self):
        roles = self.bad_first_judge({"message": "I think it is fine."})  # no verdict block, twice
        self.assertEqual(roles, ["builder", "builder", "first-judge", "first-judge", "judge", "builder"])
        self.assertEqual([r["outcome"] for r in self.runs()][2:4], ["failed", "failed"])
        self.assertEqual(self.st()["failures"], {"add:first-judge:2": 2})

    def test_nonsense_verdict_skips_to_senior(self):
        roles = self.bad_first_judge(fj(action="explode"))
        self.assertEqual(roles, ["builder", "builder", "first-judge", "first-judge", "judge", "builder"])

    def test_failing_first_judge_skips_to_senior(self):
        roles = self.bad_first_judge({"turn": "failed", "error": "boom", "exit": 1})  # could not reach its model
        self.assertEqual(roles.count("first-judge"), 1)  # the pool rests: no second pool, so no second try
        self.assertEqual([r["outcome"] for r in self.runs()][2], "unavailable")
        self.assertEqual(roles[-2:], ["judge", "builder"])

    def test_failing_first_judge_is_asked_twice_at_most(self):
        roles = self.bad_first_judge({"turn": "failed", "error": "boom", "exit": 1}, None, "--blind-wait-s", "0")
        self.assertEqual(roles.count("first-judge"), 2)
        self.assertEqual(roles[-2:], ["judge", "builder"])

    def test_limited_first_judge_never_sleeps(self):
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("chatgpt-plan", "vibe-plan")
        reset = int(time.time()) + 600
        window = {"primary": {"used_percent": 100, "window_minutes": 300, "resets_at": reset}, "rate_limit_reached_type": "primary"}
        self.vibe([write("calc/add.py", WRONG), write("calc/add.py", WRONG), write("calc/add.py", SHORT)])
        self.codex([dict(LIMIT, rate_limits=window)])
        self.plan([sharpen("The senior says: add returns a + b.")])
        t0 = time.time()
        self.ok(self.run_cli())
        self.assertLess(time.time() - t0, 60)
        self.assertEqual([(r["role"], r["outcome"]) for r in self.runs()][2:5],
                         [("first-judge", "rate-limited"), ("judge", "progressed"), ("builder", "progressed")])
        self.assertEqual((self.st()["pools"]["chatgpt-plan"]["blocked_until"], len(self.starts(self.cscen))), (reset, 1))

    def test_unproven_first_judge_pool_never_starts_a_session(self):
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("vibe-plan")  # chatgpt-plan is not proven
        self.vibe([write("calc/add.py", WRONG), write("calc/add.py", WRONG), write("calc/add.py", SHORT)])
        self.codex([SHARP])
        self.plan([sharpen("The senior says: add returns a + b.")])
        self.ok(self.run_cli())
        self.assertEqual(len(self.starts(self.cscen)), 0)
        self.assertEqual(self.shape(), [("builder", "vibe"), ("builder", "vibe"), ("judge", "claude"), ("builder", "vibe")])
        self.assertEqual(len(self.pool_off_lines()), 1)
        self.assertIn("chatgpt-plan: not-verified", self.notify())

    def test_a_pick_that_ignores_the_proof_is_refused_for_the_first_judge(self):
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("vibe-plan")
        self.vibe([write("calc/add.py", WRONG), write("calc/add.py", WRONG), write("calc/add.py", SHORT)])
        self.codex([SHARP])
        self.plan([sharpen("The senior says: add returns a + b.")])
        argv = [sys.executable, "-I", "-c", PATCH.format(here=str(HERE)), *self.argv("run")[3:]]
        p = subprocess.Popen(argv, env={**self.env(), "POOL_TEST_FLAG": str(self.tmp / "armed")}, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertEqual((self.st()["status"], len(self.starts(self.cscen))), ("done", 0))
        self.assertEqual(self.st()["pools"]["chatgpt-plan"]["off"], "not-verified")
        self.assertEqual([r[0] for r in self.shape()], ["builder", "builder", "judge", "builder"])

    # ---- the senior judge waits
    def waiting(self, secs: float) -> int:
        """add fails twice with no first judge and the Claude pool is over its limit: the judge has to wait."""
        self.use("add", "mul6")
        self.jconfig(["vibe-plan"])
        self.ready("vibe-plan")
        reset = self.claude_blocked(secs)
        self.vibe([write("calc/add.py", WRONG), write("calc/add.py", WRONG), write("calc/mul.py", MUL),
                   write("calc/add.py", SHORT)])
        self.plan([sharpen("The senior says: add returns a + b.")])
        return reset

    def check_waited(self, reset: int) -> None:
        self.assertEqual([(r["role"], r["ticket"]) for r in self.runs()],
                         [("builder", "add"), ("builder", "add"), ("builder", "mul6"), ("judge", "add"), ("builder", "add")])
        self.assertLess(self.starts(self.vscen)[2]["t"], reset)  # mul6 was built while the judge waited
        self.assertGreaterEqual(self.calls("start")[0]["t"], reset)
        self.assertEqual(sorted(gates.done_ids(self.repo)), ["add", "mul6"])
        self.assertEqual(self.keys()[:3], ["add:build:1", "add:build:2", "mul6:build:1"])

    def test_waiting_judge_does_not_block_builds(self):
        reset = self.waiting(12)
        self.ok(self.run_cli())
        self.check_waited(reset)
        self.assertEqual(len(self.calls("start")), 1)
        self.assertTrue(self.clean_tree())

    def test_kill_while_a_judge_waits(self):
        reset = self.waiting(14)
        p = self.start()
        self.wait_for(lambda: (self.state / "tickets.json").exists() and self.store()["mul6"]["state"] == "done"
                      and self.st()["status"] == "sleeping")
        self.assertLess(time.time(), reset)
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        self.assertEqual((self.store()["add"]["state"], len(self.calls("start"))), ("judge", 0))
        self.ok(self.run_cli())  # the wait starts again from the saved state: no repeated build, one judge
        self.check_waited(reset)
        self.assertEqual(len(self.starts(self.vscen)), 4)
        self.assertEqual(self.st()["failures"], {})

    def stuck_run(self, repair: bool, judges: int = 1, secs: float = 6):
        """`judges` tickets wait in `judge` (the first one a repair when `repair`), mul6 is open, Claude is limited."""
        self.jconfig(["vibe-plan"])
        self.ready("vibe-plan")
        waiting = [{**STUCK, "id": f"w{n}", "repair_for": "gone" if repair and n == 0 else ""} for n in range(judges)]
        self.stuck_state(*waiting, {**TICKETS["mul6"]})
        reset = self.claude_blocked(secs)
        self.vibe([write("calc/mul.py", MUL)])
        self.plan([], verdict(action="drop", reason="not needed"))
        self.ok(self.run_cli())
        self.assertEqual({t["state"] for t in self.store().values()}, {"done", "dropped"})
        return reset, [(r["role"], r["ticket"]) for r in self.runs()]

    def test_repair_is_never_passed_over(self):
        reset, order = self.stuck_run(repair=True)
        self.assertEqual(order, [("judge", "w0"), ("builder", "mul6")])
        self.assertGreaterEqual(self.calls("start")[0]["t"], reset)

    def test_a_ticket_that_is_not_a_repair_is_passed_over(self):
        reset, order = self.stuck_run(repair=False)
        self.assertEqual(order, [("builder", "mul6"), ("judge", "w0")])
        self.assertLess(self.starts(self.vscen)[0]["t"], reset)

    def test_two_waiting_judges_still_pass(self):
        _, order = self.stuck_run(repair=False, judges=2)
        self.assertEqual(order, [("builder", "mul6"), ("judge", "w0"), ("judge", "w1")])

    def test_more_than_two_waiting_judges_stop_the_passing(self):
        _, order = self.stuck_run(repair=False, judges=3)
        self.assertEqual(order, [("judge", "w0"), ("judge", "w1"), ("judge", "w2"), ("builder", "mul6")])
        self.assertEqual(store.MAX_PASSED, 2)

    # ---- stop, pause, config
    def test_kill_during_first_judge(self):
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("chatgpt-plan", "vibe-plan")
        self.vibe([write("calc/add.py", WRONG), write("calc/add.py", WRONG), write("calc/add.py", SHORT)])
        self.codex([{"sleep_s": 30}, SHARP])
        p = self.start()
        self.wait_for(lambda: self.worker_running(self.cscen))
        orphan = self.starts(self.cscen)[0]["pid"]
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        self.assertEqual(self.store()["add"]["state"], "first-judge")
        self.ok(self.run_cli())
        self.wait_for(lambda: subprocess.run(["ps", "-p", str(orphan)], capture_output=True).returncode != 0)
        self.assertEqual([(r["role"], r["outcome"]) for r in self.runs()],
                         [("builder", "progressed"), ("builder", "progressed"), ("first-judge", "interrupted"),
                          ("first-judge", "progressed"), ("builder", "progressed")])
        self.assertEqual((len(self.starts(self.cscen)), len(self.calls("start")), self.st()["failures"]), (2, 0, {}))
        self.assertEqual(self.keys()[2], self.keys()[3])  # the same step, once more, after the kill
        self.assertEqual(self.store()["add"]["state"], "done")

    def park_at_first_judge(self) -> None:
        """A pause asked during the retry: its gate fails, and the run stops with the ticket waiting for its first judge."""
        self.use("add")
        self.jconfig(["vibe-plan"], ["chatgpt-plan"])
        self.ready("chatgpt-plan", "vibe-plan")
        self.vibe([write("calc/add.py", WRONG), dict(write("calc/add.py", WRONG), sleep_s=3), write("calc/add.py", SHORT)])
        self.codex([SHARP])
        p = self.start()
        self.wait_for(lambda: len(self.starts(self.vscen)) == 2 and self.st()["step"])
        self.assertEqual(self.run_cli("pause").returncode, 0)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "paused")
        self.assertEqual((self.store()["add"]["state"], len(self.starts(self.cscen))), ("first-judge", 0))
        self.assertTrue(self.clean_tree())
        self.run_cli("resume")

    def test_pause_before_first_judge(self):
        self.park_at_first_judge()
        self.ok(self.run_cli())
        self.assertEqual(self.shape(), [("builder", "vibe"), ("builder", "vibe"), ("first-judge", "codex"), ("builder", "vibe")])
        self.assertEqual(len(self.starts(self.cscen)), 1)

    def test_config_back_to_claude_only(self):
        self.park_at_first_judge()
        (self.state / "config.json").unlink()  # the user went back to Claude only while it was stopped
        self.plan([sharpen("The senior says: add returns a + b."), write("calc/add.py", SHORT)])
        self.ok(self.run_cli())
        self.assertEqual(len(self.starts(self.cscen)), 0)  # no first judge: the senior takes the ticket
        self.assertEqual([r["role"] for r in self.runs()], ["builder", "builder", "judge", "builder"])
        self.assertEqual(self.models(), ["opus", "sonnet"])
        add = self.store()["add"]
        self.assertEqual((add["state"], add["first_judged"], add["advice"]), ("done", True, ""))
        self.assertEqual(self.pool_off_lines(), [])

if __name__ == "__main__":
    unittest.main()
