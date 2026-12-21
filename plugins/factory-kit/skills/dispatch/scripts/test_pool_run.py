"""Tests for the dispatcher with worker pools (dispatcher.py, driver.py, gates.py, store.py), run through the CLI
with the fake claude, fake codex and fake vibe (no real model call, no real home folder). `PoolCase` is the base the
first-judge tests import.

Each pool's binary is a one-line launcher of fake_codex.py or fake_vibe.py (fake_vibe also stands in for sandbox-exec).
A pool is proven by a real doctor.canary run against the fake (the fake answers pool_probe in a lock's full shape).
launchctl and osascript are fakes too (FACTORY_PROBE_LAUNCHCTL / FACTORY_PROBE_OSASCRIPT), and the home is made up.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_pool_run.py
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

import doctor  # noqa: E402
import gates  # noqa: E402
import isolation  # noqa: E402
import test_ladder  # noqa: E402
from backends import load_config, load_pools, lock_pool  # noqa: E402
from test_ladder import LONG, MUL, SHORT, TEST, TICKETS, write  # noqa: E402

WRONG = "def add(a, b):\n    return a - b\n"
TICKETS = {**TICKETS, "mul6": {"id": "mul6", "title": "Write mul6", "body": "Implement mul in calc/mul.py.",
                               "owns": ["calc/mul.py"], "test": "python3 -m unittest tests.test_mul6", "max_lines": 40}}
CANARY_CMD = "python3 -I .factory-canary/pool_probe.py --spec @.factory-canary/spec.json --out .factory-canary/result.json"
PATCH = '''import os, signal, sys
sys.path.insert(0, {here!r})
import dispatcher, pools, store
from backends import ladder_for
mode, flag = os.environ["POOL_TEST_PATCH"], os.environ["POOL_TEST_FLAG"]


def once():  # True the first time only, across restarts
    if os.path.exists(flag):
        return False
    open(flag, "w").close()
    return True


def die():
    os.kill(os.getpid(), signal.SIGKILL)


if mode == "lock":  # the pool lock is held, no session yet
    real = dispatcher.lock_pool

    def lock_pool(pool):
        fh = real(pool)
        if once():
            die()
        return fh
    dispatcher.lock_pool = lock_pool
elif mode == "label":  # the ticket's label is written, no session yet
    real = store.Store.assign

    def assign(self, *a):
        real(self, *a)
        if once():
            die()
    store.Store.assign = assign
elif mode == "block":  # a limit is applied in memory, not saved
    real = pools.PoolBook.block

    def block(self, name, until, why):
        real(self, name, until, why)
        if why == "limit" and once():
            die()
    pools.PoolBook.block = block
elif mode == "pick":  # one pick that ignores the proof: the session itself must refuse
    real = pools.PoolBook.pick

    def pick(self, role, avoid_model=""):
        if once():
            pool = self.pools[os.environ["POOL_TEST_POOL"]]
            return pools.Pick(pool, ladder_for(pool, role), None, "")
        return real(self, role, avoid_model)
    pools.PoolBook.pick = pick
sys.exit(dispatcher.main())
'''
LIMIT = {"turn": "failed", "error": "usage limit reached", "exit": 1}
SIGNED_OUT = {"turn": "failed", "error": "401 unauthorized: please log in", "exit": 1}


class PoolCase(test_ladder.LadderCase):
    """The calc product, the fake claude, a made-up home, and two worker pools (chatgpt-plan, vibe-plan)."""

    def setUp(self):
        super().setUp()
        (self.repo / "tests/test_mul6.py").write_text(TEST.format("mul", 6))
        gates.git(self.repo, "add", "-A")
        gates.git(self.repo, *gates.GIT_ID, "commit", "-q", "--no-verify", "-m", "mul6 test")
        self.home = self.tmp / "home"
        (self.home / "Projects/other").mkdir(parents=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        sh = '#!/bin/sh\nexec "%s" -I "%s" "$@"\n'
        self.codex_bin = self.script("codex", sh % (sys.executable, HERE / "fake_codex.py"))
        self.vibe_bin = self.script("vibe", sh % (sys.executable, HERE / "fake_vibe.py"))
        self.sandbox_bin = self.script("sandbox-exec", sh % (sys.executable, HERE / "fake_vibe.py"))  # acts as sandbox-exec on -f
        self.fake_job = self.script("launchctl", "#!/bin/sh\nexit 1\n")  # a job can never be submitted; remove is a no-op
        self.fake_osa = self.script("osascript", "#!/bin/sh\nexit 1\n")
        self.cscen, self.vscen = self.tmp / "codex.json", self.tmp / "vibe.json"
        self.extra: dict = {}
        patcher = mock.patch.dict(os.environ, self.fixed_env())  # doctor and isolation in this process see the same world
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.reap_workers)
        self.state.mkdir(parents=True)
        for name in ("chatgpt-plan", "vibe-plan"):
            (self.tmp / "pools" / name / "home").mkdir(parents=True)
        (self.tmp / "pools/chatgpt-plan/home/auth.json").write_text(json.dumps({"auth_mode": "chatgpt"}))
        (self.tmp / "pools/vibe-plan/home/.env").write_text("MISTRAL_API_KEY=made-up\n")
        self.codex([])
        self.vibe([])

    def script(self, name: str, body: str) -> Path:
        path = self.bin / name
        path.write_text(body)
        path.chmod(0o755)
        return path

    def reap_workers(self):
        for scen in (self.cscen, self.vscen):
            for rec in self.starts(scen):
                try:
                    os.kill(rec["pid"], signal.SIGKILL)
                except OSError:
                    pass

    def fixed_env(self) -> dict:
        return {"HOME": str(self.home), "FAKE_CODEX_SCENARIO": str(self.cscen), "FAKE_VIBE_SCENARIO": str(self.vscen),
                "FACTORY_SANDBOX_EXEC": str(self.sandbox_bin), "FACTORY_PROBE_LAUNCHCTL": str(self.fake_job),
                "FACTORY_PROBE_OSASCRIPT": str(self.fake_osa)}

    def env(self) -> dict:
        return {**super().env(), **self.fixed_env(), **self.extra}

    # ---- config, proof, scenarios
    def config(self, builder, *, network: bool = True, pools=("chatgpt-plan", "vibe-plan")) -> None:
        cfg = {"chatgpt-plan": {"backend": "codex", "network": network, "binary": str(self.codex_bin)},
               "vibe-plan": {"backend": "vibe", "binary": str(self.vibe_bin)}}
        for name in cfg:
            cfg[name]["root"] = str(self.tmp / "pools" / name)
        (self.state / "config.json").write_text(json.dumps({
            "version": 1, "routing": {"default": "claude-plan", "roles": {"builder": list(builder)}},
            "pools": {n: cfg[n] for n in pools}}))

    def pool(self, name: str):
        return load_pools(load_config(self.state / "config.json"))[name]

    def prove(self, name: str) -> None:
        """A real doctor.canary run against the fake, which answers the probe and reports each planted file as blocked."""
        pool = self.pool(name)
        scen = self.cscen if pool.backend == "codex" else self.vscen
        if pool.backend == "codex":
            self.codex([{"canary": {"run": [CANARY_CMD.split()], "report": True}}])
        else:
            self.vibe([{"canary": [CANARY_CMD], "report": True}])
        self.assertEqual(doctor.canary(self.repo, self.state, None, pool), "")
        for suffix in ("", ".count", ".calls.jsonl"):  # the canary was a session of the fake: forget it
            Path(str(scen) + suffix).unlink(missing_ok=True)
        (self.codex if pool.backend == "codex" else self.vibe)([])

    def codex(self, calls, default=None):
        self.cscen.write_text(json.dumps({"calls": calls, "default": default or {}}))

    def vibe(self, calls, default=None):
        self.vscen.write_text(json.dumps({"calls": calls, "default": default or {}}))

    def starts(self, scen: Path) -> list[dict]:
        path = Path(str(scen) + ".calls.jsonl")
        recs = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
        return [r for r in recs if r["event"] == "start"]

    def use(self, *ids: str) -> None:
        self.tickets = self.tmp / "ladder.json"
        self.tickets.write_text(json.dumps({"version": 1, "tickets": [TICKETS[i] for i in ids]}))

    # ---- checks
    def ok(self, p: subprocess.CompletedProcess, status: str = "done") -> None:
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.st()["status"], status, p.stderr)

    def pool_off_lines(self) -> list[str]:
        return [x for x in self.notify().splitlines() if " pool-off " in x]

    def message(self) -> str:
        return gates.git(self.repo, "log", "--format=%B")

    def patched(self, mode: str, pool: str = "") -> subprocess.Popen:
        argv = [sys.executable, "-I", "-c", PATCH.format(here=str(HERE)), *self.argv("run")[3:]]
        env = {**self.env(), "POOL_TEST_PATCH": mode, "POOL_TEST_FLAG": str(self.tmp / "armed"), "POOL_TEST_POOL": pool}
        p = subprocess.Popen(argv, env=env, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def killed_at(self, mode: str) -> None:
        p = self.patched(mode)
        self.assertEqual(p.wait(timeout=30), -signal.SIGKILL)


for _name in dir(test_ladder.LadderCase):
    if _name.startswith("test"):
        setattr(PoolCase, _name, None)  # the inherited tests run in their own files


class PoolRun(PoolCase):
    def test_builds_on_codex_and_on_vibe(self):
        self.use("add", "mul6")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        self.prove("vibe-plan")  # a canary needs a clean tree: both pools are proven before the first build
        self.codex([write("calc/add.py", SHORT)])
        self.ok(self.run_cli("run", "--max-steps", "1"), "stopped")
        add = self.store()["add"]
        self.assertEqual((add["state"], add["pool"], add["worker"], add["model"]),
                         ("gate", "chatgpt-plan", "codex/add", "gpt-6.2-sol"))
        call = self.starts(self.cscen)[0]
        self.assertEqual((call["argv"][call["argv"].index("-m") + 1], "--json" in call["argv"]), ("gpt-6.2-sol", True))
        self.assertEqual((call["env"]["CODEX_HOME"], call["env"]["ANTHROPIC_API_KEY"]), (str(self.pool("chatgpt-plan").home), None))
        self.config(["vibe-plan"])  # the next run goes on another worker
        self.vibe([write("calc/mul.py", MUL)])
        self.ok(self.run_cli())
        call = self.starts(self.vscen)[0]
        self.assertEqual((call["vibe_home"], "--auto-approve" in call["argv"]), (str(self.pool("vibe-plan").home), True))
        self.assertEqual([(r["backend"], r["pool"], r["worker"], r["outcome"]) for r in self.runs()],
                         [("codex", "chatgpt-plan", "codex/add", "progressed"), ("vibe", "vibe-plan", "vibe/mul6", "progressed")])
        text = self.message()
        self.assertIn("Factory-Ticket: add\nFactory-Worker: codex/add", text)
        self.assertIn("Factory-Ticket: mul6\nFactory-Worker: vibe/mul6", text)
        self.assertEqual(sorted(gates.done_ids(self.repo)), ["add", "mul6"])
        self.assertEqual(self.starts(self.cscen)[0]["overlap"], False)
        self.assertTrue(self.clean_tree())

    def test_limit_falls_back_without_sleeping(self):
        self.use("add")
        self.config(["chatgpt-plan", "vibe-plan"])
        self.prove("chatgpt-plan")
        self.prove("vibe-plan")
        reset = int(time.time()) + 600
        window = {"primary": {"used_percent": 100, "window_minutes": 300, "resets_at": reset}, "rate_limit_reached_type": "primary"}
        self.codex([dict(LIMIT, rate_limits=window)])
        self.vibe([write("calc/add.py", SHORT)])
        t0 = time.time()
        self.ok(self.run_cli())
        self.assertLess(time.time() - t0, 30)
        self.assertEqual([(r["pool"], r["outcome"]) for r in self.runs()],
                         [("chatgpt-plan", "rate-limited"), ("vibe-plan", "progressed")])
        pools = self.st()["pools"]
        self.assertEqual((pools["chatgpt-plan"]["blocked_until"], pools["chatgpt-plan"]["why"]), (reset, "limit"))
        self.assertEqual([v for v in self.st()["sleep_until"].values() if v], [])
        self.assertLess(self.starts(self.vscen)[0]["t"] - self.starts(self.cscen)[0]["t"], 15)
        self.assertEqual(self.store()["add"]["pool"], "vibe-plan")
        self.assertIn("Factory-Worker: vibe/add", self.message())

    def test_wrong_limit_match_is_bounded(self):
        self.use("add")
        self.config(["chatgpt-plan", "vibe-plan"])
        self.prove("chatgpt-plan")
        self.prove("vibe-plan")
        self.codex([], {"turn": "failed", "error": "429 too many requests", "exit": 1})
        self.vibe([], {"exit": 1, "stderr": "429 rate limit"})
        self.ok(self.run_cli("run", "--blind-wait-s", "0"), "needs-user")
        self.assertEqual(len(self.starts(self.cscen)) + len(self.starts(self.vscen)), 6)
        self.assertEqual([r["outcome"] for r in self.runs()], ["rate-limited"] * 3 + ["failed"] * 3)
        st = self.st()
        self.assertEqual((st["failures"], st["limit_hits"]), ({"add:build:1": 3}, {"add:build:1": 3}))
        self.assertIn("step-failed", self.notify())
        self.assertEqual(len(self.pool_off_lines()), 1)  # the third blind hit is told once

    def test_unavailable_is_bounded_too(self):
        self.use("add")
        self.config(["vibe-plan"])
        self.prove("vibe-plan")
        self.vibe([], {"exit": 2})  # no text the pool could match: it could not reach its model
        self.ok(self.run_cli("run", "--blind-wait-s", "0"), "needs-user")
        self.assertEqual(len(self.starts(self.vscen)), 6)
        self.assertEqual([r["outcome"] for r in self.runs()], ["unavailable"] * 6)
        self.assertIn("step-failed", self.notify())

    def test_signed_out_pool_is_told_once(self):
        self.use("add", "mul6")
        self.config(["chatgpt-plan", "vibe-plan"])
        self.prove("chatgpt-plan")
        self.prove("vibe-plan")
        self.codex([], SIGNED_OUT)
        self.vibe([write("calc/add.py", SHORT), write("calc/mul.py", MUL)])
        self.ok(self.run_cli())
        self.assertEqual(len(self.starts(self.cscen)), 1)  # off until its sign-in file changes
        self.assertEqual([(r["pool"], r["outcome"]) for r in self.runs()],
                         [("chatgpt-plan", "auth-expired"), ("vibe-plan", "progressed"), ("vibe-plan", "progressed")])
        lines = self.pool_off_lines()
        self.assertEqual(len(lines), 1)
        self.assertIn("chatgpt-plan: signed-out; ", lines[0])
        self.assertIn(f"CODEX_HOME={self.pool('chatgpt-plan').home}", lines[0])
        self.assertEqual((self.st()["failures"], self.st()["pools"]["chatgpt-plan"]["off"]), ({}, "signed-out"))
        log = [json.loads(x) for x in (self.state / "pool-errors.jsonl").read_text().splitlines()]
        self.assertEqual([(x["pool"], x["class"]) for x in log], [("chatgpt-plan", "auth")])
        self.assertEqual(sorted(log[0]), ["class", "pool", "seq", "t", "text"])

    def test_unverified_pool_never_starts_a_session(self):
        self.use("add")
        self.config(["chatgpt-plan"])  # nothing is proven: the first try is refused
        self.ok(self.run_cli(), "needs-user")
        self.assertEqual(len(self.starts(self.cscen)), 0)
        self.assertIsNone(self.st()["step"])
        self.assertIn("chatgpt-plan: not-verified; run: python3 -I", self.notify())
        self.config(["chatgpt-plan", "vibe-plan"])  # a proven second pool serves; the first is still refused
        self.prove("vibe-plan")
        self.vibe([write("calc/add.py", SHORT)])
        self.ok(self.run_cli())
        self.assertEqual((len(self.starts(self.cscen)), len(self.starts(self.vscen))), (0, 1))
        self.assertEqual(len(self.pool_off_lines()), 2)  # told once for the first run, once for the second

    def stop_then_change(self, first: str, state: str) -> None:
        """Build once (a bad or a too big file), stop, change a lock setting, start again: no retry, no trim."""
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        self.codex([write("calc/add.py", first)])
        self.ok(self.run_cli("run", "--max-steps", "1"), "stopped")
        self.config(["chatgpt-plan"], network=False)  # other lock settings: the proof no longer fits
        self.ok(self.run_cli(), "needs-user")
        self.assertEqual(len(self.starts(self.cscen)), 1)
        self.assertEqual(self.store()["add"]["state"], state)
        self.assertIn("chatgpt-plan: not-verified", self.notify())

    def test_unverified_after_a_config_change_blocks_the_retry(self):
        self.stop_then_change(WRONG, "build")

    def test_unverified_after_a_config_change_blocks_the_trim(self):
        self.stop_then_change(LONG, "trim")

    def test_a_pick_that_ignores_the_proof_is_refused_at_the_session(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        p = self.patched("pick", "chatgpt-plan")
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(len(self.starts(self.cscen)), 0)
        self.assertEqual((self.st()["status"], self.st()["pools"]["chatgpt-plan"]["off"]), ("needs-user", "not-verified"))

    def test_all_pools_off_asks_the_user(self):
        self.use("add")
        self.config(["chatgpt-plan", "vibe-plan"])
        (self.tmp / "pools/chatgpt-plan/home/auth.json").unlink()
        p = self.run_cli()
        self.ok(p, "needs-user")
        self.assertEqual((len(self.starts(self.cscen)), len(self.starts(self.vscen))), (0, 0))
        text = self.notify()
        self.assertIn("pool-off", text)
        self.assertIn("chatgpt-plan: no-sign-in; ", text)
        self.assertIn("login", text)
        self.assertIn("vibe-plan: not-verified; run: python3 -I", text)
        self.assertIn("doctor.py canary", text)
        self.assertEqual(len(self.runs()), 0)

    def test_pause_stops_before_a_fallback_attempt(self):
        self.use("add")
        self.config(["chatgpt-plan", "vibe-plan"])
        self.prove("chatgpt-plan")
        self.prove("vibe-plan")
        reset = int(time.time()) + 600
        window = {"primary": {"used_percent": 100, "window_minutes": 300, "resets_at": reset}, "rate_limit_reached_type": "primary"}
        self.codex([dict(LIMIT, rate_limits=window, sleep_s=3)])
        self.vibe([write("calc/add.py", SHORT)])
        p = self.start()
        self.wait_for(lambda: self.starts(self.cscen) and self.st()["step"])
        self.assertEqual(self.run_cli("pause").returncode, 0)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(self.st()["status"], "paused")
        self.assertEqual((len(self.starts(self.vscen)), self.st()["pools"]["chatgpt-plan"]["blocked_until"]), (0, reset))
        self.assertEqual(self.store()["add"]["state"], "todo")
        self.run_cli("resume")
        self.ok(self.run_cli())  # the block was saved: the codex pool is not asked again
        self.assertEqual((len(self.starts(self.cscen)), len(self.starts(self.vscen))), (1, 1))

    def worker_running(self, scen: Path) -> bool:
        step = self.st().get("step") if (self.state / "state.json").exists() else None
        return bool(self.starts(scen) and step and step["child_pid"])

    def test_kill_during_a_worker_session(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        self.codex([{"sleep_s": 30}, write("calc/add.py", SHORT)])
        p = self.start()
        self.wait_for(lambda: self.worker_running(self.cscen))
        orphan = self.starts(self.cscen)[0]["pid"]
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        os.kill(orphan, 0)  # the worker outlived its dispatcher ...
        lock = lock_pool(self.pool("chatgpt-plan"))
        self.assertIsNotNone(lock)  # ... but the pool's lock ended with the dispatcher
        lock.close()
        self.ok(self.run_cli())
        self.wait_for(lambda: subprocess.run(["ps", "-p", str(orphan)], capture_output=True).returncode != 0)
        self.assertEqual([r["outcome"] for r in self.runs()], ["interrupted", "progressed"])
        self.assertEqual((self.st()["failures"], [c["overlap"] for c in self.starts(self.cscen)]), ({}, [False, False]))
        self.assertEqual(self.store()["add"]["worker"], "codex/add")

    def test_kill_then_unverified_starts_nothing(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        self.codex([{"sleep_s": 30}, write("calc/add.py", SHORT)])
        p = self.start()
        self.wait_for(lambda: self.worker_running(self.cscen))
        orphan = self.starts(self.cscen)[0]["pid"]
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        (self.pool("chatgpt-plan").root / "verified.json").unlink()  # the proof is gone while it is down
        self.ok(self.run_cli(), "needs-user")
        self.wait_for(lambda: subprocess.run(["ps", "-p", str(orphan)], capture_output=True).returncode != 0)
        self.assertEqual(len(self.starts(self.cscen)), 1)  # the orphan was killed; nothing new started
        self.assertEqual([r["outcome"] for r in self.runs()], ["interrupted"])

    def test_kill_with_the_pool_lock_held_starts_no_session(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        self.codex([write("calc/add.py", SHORT)])
        self.killed_at("lock")
        self.assertEqual((len(self.starts(self.cscen)), self.runs()), (0, []))
        lock = lock_pool(self.pool("chatgpt-plan"))
        self.assertIsNotNone(lock)
        lock.close()
        self.ok(self.run_cli())
        self.assertEqual(len(self.starts(self.cscen)), 1)

    def test_kill_after_the_label_before_the_session_writes_the_label_again(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        self.codex([write("calc/add.py", SHORT)])
        self.killed_at("label")
        self.assertEqual(len(self.starts(self.cscen)), 0)
        self.assertEqual(self.store()["add"]["worker"], "codex/add")  # written, but no session ran
        self.config(["vibe-plan"])
        self.prove("vibe-plan")
        self.vibe([write("calc/add.py", SHORT)])
        self.ok(self.run_cli())
        self.assertEqual([r["outcome"] for r in self.runs()], ["interrupted", "progressed"])
        self.assertEqual((self.store()["add"]["pool"], self.store()["add"]["worker"]), ("vibe-plan", "vibe/add"))
        self.assertIn("Factory-Worker: vibe/add", self.message())
        self.assertNotIn("codex/add", self.message())

    def test_kill_between_the_block_and_the_save(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        self.codex([dict(LIMIT, rate_limits={"primary": {"used_percent": 100, "window_minutes": 300,
                                                         "resets_at": int(time.time()) + 3}, "rate_limit_reached_type": "primary"}),
                    write("calc/add.py", SHORT)])
        self.killed_at("block")
        self.assertEqual(self.st()["pools"]["chatgpt-plan"]["blocked_until"], 0)  # the block was not saved
        self.assertTrue(self.st()["step"])
        self.ok(self.run_cli())
        self.assertEqual([r["outcome"] for r in self.runs()], ["interrupted", "progressed"])
        self.assertEqual(self.st()["failures"], {})

    def test_060_state_and_config_resume(self):
        self.use("add")
        reset = int(time.time()) + 4
        window = {"utilization": 0.95, "resets_at": reset, "status": "allowed"}
        old = {"version": 1, "pid": 4242, "slug": "textkit", "status": "stopped", "step": None, "last_beat": 0,
               "sleep_until": {}, "usage": {"claude": {"backend": "claude", "windows": {"five_hour": window}, "seen_at": 1}},
               "failures": {}, "completed": [], "message": "stopped by signal"}
        (self.state / "state.json").write_text(json.dumps(old))
        (self.state / "config.json").write_text(json.dumps({
            "version": 1, "routing": {"default": "claude", "roles": {}},
            "backends": {"claude": {"limits": {"five_hour": 0.85, "seven_day": 0.7}, "limit_wait_ms": 60000}}}))
        self.plan([write("calc/add.py", SHORT)])
        self.finished(self.run_cli())
        self.assertGreaterEqual(self.calls("start")[0]["t"], reset)  # usage.claude was taken as the claude pool's
        st = self.st()
        self.assertNotIn("pools", st)
        self.assertEqual(st["usage"]["claude"]["windows"]["five_hour"]["resets_at"], reset)

    def test_claude_only_run_has_the_060_calls(self):
        self.use("add")
        self.plan([write("calc/add.py", SHORT)])
        self.finished(self.run_cli())
        argv, env = self.calls("start")[0]["argv"], self.calls("start")[0]["env"]
        flags = [x for x in argv if x.startswith("--")]
        system = next(x for x in flags if "system-prompt" in x)
        self.assertEqual(flags, ["--model", "--effort", "--output-format", "--verbose", "--safe-mode", "--strict-mcp-config",
                                 "--no-session-persistence", "--disable-slash-commands", "--setting-sources",
                                 "--permission-mode", system, "--tools", "--allowedTools", "--disallowedTools",
                                 "--max-budget-usd"])
        self.assertEqual((env["CLAUDE_CODE_RETRY_WATCHDOG"], argv[argv.index("--model") + 1]), ("1", "haiku"))
        st = self.st()
        self.assertEqual(sorted(st), sorted(["version", "pid", "slug", "status", "step", "last_beat", "sleep_until", "usage",
                                             "failures", "completed", "message", "limit_hits", "pausable", "limits", "script"]))
        self.assertEqual(st["message"], "done: 1 tickets done, 0 dropped")
        add = self.store()["add"]
        self.assertEqual((add["pool"], add["worker"], add["model"]), ("", "", ""))
        self.assertNotIn("Factory-Worker", self.message())
        self.assertIn("textkit: done — 1 tickets done, 0 dropped", self.notify())
        self.assertEqual(self.pool_off_lines(), [])
        self.assertEqual(sorted(self.runs()[0]), sorted(["seq", "key", "ticket", "role", "backend", "pool", "worker", "model",
                                                         "effort", "attempt", "start", "end", "exit", "killed", "clean",
                                                         "cost_usd", "tokens", "quarantined", "outcome"]))
        self.assertEqual((self.runs()[0]["backend"], self.runs()[0]["worker"]), ("claude", ""))

    def test_a_new_binary_version_blocks_the_next_session(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        self.codex([write("calc/add.py", WRONG)])
        self.ok(self.run_cli("run", "--max-steps", "1"), "stopped")
        self.extra["FAKE_CODEX_VERSION"] = "codex-cli 9.9.9"  # the tool was updated while the run was stopped
        self.ok(self.run_cli(), "needs-user")
        self.assertEqual(len(self.starts(self.cscen)), 1)
        self.assertIn("chatgpt-plan: not-verified", self.notify())

    def test_the_proof_lost_between_two_steps_blocks_the_second(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        record = str(self.pool("chatgpt-plan").root / "verified.json")
        self.codex([{"write": {"calc/add.py": WRONG, record: "{}"}},write("calc/add.py", SHORT)])
        self.ok(self.run_cli(), "needs-user")  # the first build breaks the record; its retry must not start
        self.assertEqual(len(self.starts(self.cscen)), 1)
        self.assertEqual(self.store()["add"]["state"], "build")  # next_step already took it; no session ran
        self.assertIn("chatgpt-plan: not-verified", self.notify())

    def test_a_lock_that_leaks_is_refused(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        self.cscen.write_text(json.dumps({"calls": [write("calc/add.py", SHORT)], "leave_open": [os.path.realpath(self.state)]}))
        self.ok(self.run_cli(), "needs-user")
        self.assertEqual(len(self.starts(self.cscen)), 0)
        self.assertEqual(self.st()["pools"]["chatgpt-plan"]["off"], "probe-failed")

    def test_a_pool_another_process_holds_is_left_alone(self):
        self.use("add")
        self.config(["chatgpt-plan", "vibe-plan"])
        self.prove("chatgpt-plan")
        self.prove("vibe-plan")
        self.vibe([write("calc/add.py", SHORT)])
        held = lock_pool(self.pool("chatgpt-plan"))
        self.assertIsNotNone(held)
        try:
            self.ok(self.run_cli())
            self.assertEqual((len(self.starts(self.cscen)), len(self.starts(self.vscen))), (0, 1))
            self.assertEqual(self.st()["pools"]["chatgpt-plan"]["why"], "in-use")
            self.assertEqual(self.pool_off_lines(), [])  # waiting for a lock is not an off pool
        finally:
            held.close()

    def test_a_held_pool_alone_waits_and_a_pause_ends_the_wait(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        held = lock_pool(self.pool("chatgpt-plan"))
        try:
            p = self.start()
            self.wait_for(lambda: (self.state / "state.json").exists() and self.st()["status"] == "sleeping")
            self.assertEqual(self.run_cli("pause").returncode, 0)
            self.assertEqual(p.wait(timeout=30), 0)
            self.assertEqual((len(self.starts(self.cscen)), self.runs()), (0, []))
        finally:
            held.close()

    def test_every_pool_failing_ends_within_the_bounds(self):
        self.use("add")
        self.config(["chatgpt-plan", "vibe-plan"])
        self.prove("chatgpt-plan")
        self.prove("vibe-plan")
        self.codex([], LIMIT)  # no reset time
        self.vibe([], {"exit": 2})
        t0 = time.time()
        self.ok(self.run_cli("run", "--blind-wait-s", "0.3"), "needs-user")
        self.assertEqual(len(self.starts(self.cscen)) + len(self.starts(self.vscen)), 6)
        self.assertLess(time.time() - t0, 60)
        self.assertIn("step-failed", self.notify())
        self.assertEqual(self.store()["add"]["state"], "build")

    def test_reset_clears_pool_state_and_the_proof_is_still_asked_for(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.ok(self.run_cli(), "needs-user")  # not proven: refused
        st = self.st()
        st["pools"]["chatgpt-plan"].update(blocked_until=time.time() + 900, blind=2, why="limit", told="off:x",
                                           usage={"backend": "codex", "windows": {}, "seen_at": 1}, limits={"five_hour": 0.5})
        (self.state / "state.json").write_text(json.dumps(st))
        self.assertEqual(self.run_cli("reset").returncode, 0)
        entry = self.st()["pools"]["chatgpt-plan"]
        self.assertEqual((entry["blocked_until"], entry["blind"], entry["why"], entry["off"], entry["off_mark"], entry["told"]),
                         (0, 0, "", "", "", ""))
        self.assertEqual((entry["usage"]["seen_at"], entry["limits"]), (1, {"five_hour": 0.5}))  # kept
        self.ok(self.run_cli(), "needs-user")  # the check ran again: still not proven, no session
        self.assertEqual(len(self.starts(self.cscen)), 0)
        self.assertIn("chatgpt-plan: not-verified", self.notify())

    def test_reset_without_pools_adds_none(self):
        self.use("add")
        self.assertEqual(self.run_cli("reset").returncode, 0)
        self.assertNotIn("pools", self.st())

    def test_a_repo_codex_config_is_named_and_the_pool_comes_back_by_itself(self):
        self.use("add")
        self.config(["chatgpt-plan"])
        self.prove("chatgpt-plan")
        own = self.repo / ".codex" / "config.toml"
        own.parent.mkdir()
        own.write_text('sandbox_mode = "danger-full-access"\n')
        gates.git(self.repo, "add", "-A")
        gates.git(self.repo, *gates.GIT_ID, "commit", "-q", "--no-verify", "-m", "own codex config")
        self.ok(self.run_cli(), "needs-user")
        self.assertEqual(len(self.starts(self.cscen)), 0)
        entry = self.st()["pools"]["chatgpt-plan"]
        self.assertEqual(entry["off"], "repo-config")
        line = [x for x in self.notify().splitlines() if "repo-config" in x][0]
        self.assertIn("remove that file", line)
        self.assertNotIn("canary", line)
        gates.git(self.repo, "rm", "-q", "-r", ".codex")
        gates.git(self.repo, *gates.GIT_ID, "commit", "-q", "--no-verify", "-m", "drop it")  # back with the old proof, nothing else to run
        self.assertEqual(self.pool_check("chatgpt-plan"), "")

    def test_doctor_check_agrees_with_the_dispatcher(self):
        self.config(["chatgpt-plan"])
        argv = [sys.executable, "-I", str(HERE / "doctor.py"), "check", str(self.repo), "--pool", "chatgpt-plan",
                "--config", str(self.state / "config.json"), "--state-dir", str(self.state)]
        before = subprocess.run(argv, env=self.env(), capture_output=True, text=True, timeout=120)
        self.assertEqual(before.returncode, 1, before.stdout)
        self.prove("chatgpt-plan")
        after = subprocess.run(argv, env=self.env(), capture_output=True, text=True, timeout=120)
        self.assertEqual(after.returncode, 0, after.stdout)
        self.assertEqual(self.pool_check("chatgpt-plan"), "")

    def pool_check(self, name: str) -> str:
        return isolation.checker(self.repo, self.state, None)(self.pool(name))


if __name__ == "__main__":
    unittest.main()
