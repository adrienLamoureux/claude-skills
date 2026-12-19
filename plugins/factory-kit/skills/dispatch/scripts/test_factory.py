"""Milestone-mode tests, driven through the dispatcher CLI with the fake claude (no real model call).

The idea fixture is a two-milestone word counter. Each fake role gets its own script: the planner writes
the docs and replies with tickets, the scenario writer writes the hidden scenarios, the builder writes
files, the verifier replies with fix tickets.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_factory.py
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import driver as flow_driver  # noqa: E402
import fixture  # noqa: E402
import flow  # noqa: E402
import gates  # noqa: E402
from backends import ClaudeBackend  # noqa: E402

DISPATCHER = HERE / "dispatcher.py"
FAKE = HERE / "fake_claude.py"
SLUG = "tally"


def reply(tickets: list[dict]) -> str:
    return "Done.\n```json tickets\n" + json.dumps(tickets) + "\n```\n"


def plan_call(mid: str) -> dict:
    return {"write": fixture.idea_files(mid, "docs"), "result": {"result": reply(fixture.idea_tickets(mid))}}


def scenarios_call(mid: str) -> dict:
    return {"write": fixture.idea_files(mid, "scenarios")}


def build_call(mid: str, part: str = "good") -> dict:
    return {"write": fixture.idea_files(mid, part)}


def fix_call() -> dict:
    return {"result": {"result": reply(fixture.idea_tickets("m1", "fix"))}}


def flag(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def architecture(app: dict) -> str:
    """docs/architecture.md with the given factory-app block."""
    return ("# Architecture\n\nOne package.\n\n```json factory-app\n" + json.dumps(app) + "\n```\n\n"
            "## Needs approval\nNothing.\n")


def plan_with(mid: str, files: dict[str, str]) -> dict:
    """A planner call that writes the milestone's docs, then `files` on top of them."""
    return {"write": {**fixture.idea_files(mid, "docs"), **files},
            "result": {"result": reply(fixture.idea_tickets(mid))}}


def setUpModule():
    os.chmod(FAKE, 0o755)


class FactoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = fixture.make_idea_product(self.tmp / "repo")
        self.root = self.tmp / "repo.scenarios"  # where the dispatcher puts the hidden scenarios
        self.state = self.tmp / "state"
        self.scenario = self.tmp / "scenario.json"
        self.procs: list[subprocess.Popen] = []
        self.extra_env: dict[str, str] = {}
        self.default_state = False  # True: no --state-dir, so the state sits in <repo>/.factory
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
    def script(self, **roles: list[dict]):
        """Write the fake-claude scenario: each role gets its list of calls (an empty call past the end)."""
        self.scenario.write_text(json.dumps({"calls": [], "default": {},
                                             "roles": {r.replace("_", "-"): {"calls": c} for r, c in roles.items()}}))

    def argv(self, cmd="run", *extra: str) -> list[str]:
        base = [sys.executable, "-I", str(DISPATCHER), cmd, str(self.repo)]
        if not self.default_state:
            base += ["--state-dir", str(self.state)]
        if cmd != "run":
            return base + list(extra)
        return base + ["--slug", SLUG, "--claude", str(FAKE), "--heartbeat-s", "1", "--reset-slack-s", "0",
                       "--limit-grace-s", "1", "--step-timeout-s", "20", *extra]

    def env(self) -> dict:
        return {**os.environ, "FACTORY_CLAUDE": str(FAKE), "FAKE_CLAUDE_SCENARIO": str(self.scenario),
                **self.extra_env}

    def fresh(self, name: str) -> None:
        """Start over with a new product repo, state and fake-claude script (for one test's several cases)."""
        self.repo = fixture.make_idea_product(self.tmp / name)
        self.root = self.tmp / f"{name}.scenarios"
        self.state = self.tmp / f"{name}.state"
        self.scenario = self.tmp / f"{name}.scenario.json"

    def start(self, *extra: str) -> subprocess.Popen:
        p = subprocess.Popen(self.argv("run", *extra), env=self.env(), stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def run_cli(self, *extra: str, timeout=120) -> subprocess.CompletedProcess:
        return subprocess.run(self.argv("run", *extra), env=self.env(), capture_output=True, text=True,
                              timeout=timeout)

    def calls(self, event: str | None = None, role: str | None = None) -> list[dict]:
        path = Path(str(self.scenario) + ".calls.jsonl")
        recs = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
        return [r for r in recs if (event is None or r["event"] == event)
                and (role is None or r.get("role") == role)]

    def jsonl(self, name: str) -> list[dict]:
        path = self.state / name
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def st(self) -> dict:
        return json.loads((self.state / "state.json").read_text())

    def notify(self) -> str:
        path = self.state / "notify.log"
        return path.read_text() if path.exists() else ""

    def store(self) -> dict:
        return {t["id"]: t for t in json.loads((self.state / "tickets.json").read_text())["tickets"]}

    def milestones(self) -> dict:
        data = json.loads((self.state / "milestones.json").read_text())
        return {m["id"]: m for m in data["milestones"]}

    def trailers(self, name: str) -> list[str]:
        """The values of the `<name>: <value>` trailers in the product repo, newest first."""
        out = gates.git(self.repo, "log", "--format=%B")
        return [x.split(": ", 1)[1] for x in out.splitlines() if x.startswith(f"{name}: ")]

    def prompt(self, role: str, i: int = 0) -> str:
        return flag(self.calls("start", role)[i]["argv"], "-p")

    def wait_for(self, cond, secs=20.0):
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return
            time.sleep(0.1)
        self.fail("condition not met in time")

    def finished(self, p: subprocess.CompletedProcess, status="done"):
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.st()["status"], status, p.stderr)
        real = [r for r in self.jsonl("runs.jsonl") if r["outcome"] != "interrupted"]
        self.assertGreaterEqual(len(self.calls("start")), len(real))  # every session ran the fake
        self.assertEqual(ClaudeBackend().resolve_binary(str(FAKE)), str(FAKE))
        self.assertFalse(any(c["overlap"] for c in self.calls("start")))

    # ---- tests
    def test_plan_creates_tickets(self):
        self.script(planner=[plan_call("m1")])
        self.finished(self.run_cli("--max-steps", "1"), "stopped")
        self.assertEqual(list(self.store()), ["count-words"])
        self.assertEqual(self.store()["count-words"]["state"], "todo")
        self.assertEqual(self.trailers("Factory-Plan"), ["m1"])
        self.assertEqual(gates.git(self.repo, "log", "-1", "--format=%s").strip(), "m1: plan")
        shown = gates.git(self.repo, "show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(sorted(shown), ["docs/architecture.md", "docs/spec.md"])
        ms = self.milestones()
        self.assertEqual((ms["m1"]["state"], ms["m2"]["state"]), ("scenarios", "plan"))
        self.assertEqual([t["id"] for t in ms["m1"]["tickets"]], ["count-words"])
        self.assertEqual([c["role"] for c in self.calls("start")], ["planner"])
        self.assertIn("Milestone m1 (1 of 2): Counts the words of a file", self.prompt("planner"))

    def test_scenarios_outside_repo_and_denied(self):
        self.script(planner=[plan_call("m1")], scenario_writer=[scenarios_call("m1")], builder=[build_call("m1")])
        self.finished(self.run_cli("--max-steps", "3"), "stopped")
        self.assertEqual(sorted(p.name for p in (self.root / "m1").iterdir()), ["counts_words.py", "scenarios.json"])
        # only the builder's files wait for their gate; nothing of the scenarios reached the repo
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").split("\n")[:-1], ["?? tally/", "?? tests/"])
        self.assertFalse(list(self.repo.rglob("scenarios.json")) or list(self.repo.rglob("counts_words.py")))
        self.assertNotIn("counts_words.py", gates.git(self.repo, "ls-files"))
        deny = f"Read(/{self.root}/**)"  # the absolute-path form of a permission rule
        self.assertTrue(deny.startswith("Read(//"))
        for role in ("planner", "builder"):
            argv = self.calls("start", role)[0]["argv"]
            self.assertIn(deny, flag(argv, "--disallowedTools").split(","), role)
            self.assertNotIn(str(self.root), flag(argv, "-p"), role)
        builder = self.calls("start", "builder")[0]["argv"]
        self.assertNotIn(str(self.root), flag(builder, "--allowedTools"))
        self.assertNotIn("counts_words", flag(builder, "-p"))
        self.assertEqual(self.milestones()["m1"]["state"], "build")
        self.assertEqual(self.calls("start", "scenario-writer")[0]["argv"].count("--disallowedTools"), 0)

    def test_verify_pass_next_milestone(self):
        self.script(planner=[plan_call("m1"), plan_call("m2")],
                    scenario_writer=[scenarios_call("m1"), scenarios_call("m2")], builder=[build_call("m1")])
        self.finished(self.run_cli("--max-steps", "4"), "stopped")
        verify = self.jsonl("verify.jsonl")
        self.assertEqual([(v["key"], v["milestone"], v["ok"], v["passed"], v["failed"]) for v in verify],
                         [("m1:verify:1", "m1", True, 1, [])])
        ms = self.milestones()
        self.assertEqual((ms["m1"]["state"], ms["m2"]["state"]), ("done", "scenarios"))
        self.assertEqual(self.trailers("Factory-Plan"), ["m2", "m1"])
        self.assertEqual(self.trailers("Factory-Ticket"), ["count-words"])
        self.assertEqual(sorted(self.store()), ["count-lines", "count-words"])
        self.assertEqual([r["key"] for r in self.jsonl("runs.jsonl")],
                         ["m1:plan:1", "m1:scenarios:1", "count-words:build:1", "m2:plan:1"])
        self.assertFalse((self.root / "app.json").exists())

    def test_verify_fail_fix_then_pass(self):
        self.script(planner=[plan_call("m1"), plan_call("m2")], scenario_writer=[scenarios_call("m1")],
                    builder=[build_call("m1", "weak"), build_call("m1")], verifier=[fix_call()])
        self.finished(self.run_cli("--max-steps", "6"), "stopped")
        verify = self.jsonl("verify.jsonl")
        self.assertEqual([(v["key"], v["ok"], v["failed"]) for v in verify],
                         [("m1:verify:1", False, ["m1/counts-words"]), ("m1:verify:2", True, [])])
        self.assertEqual([r["key"] for r in self.jsonl("runs.jsonl")],
                         ["m1:plan:1", "m1:scenarios:1", "count-words:build:1", "m1:fix:1",
                          "split-on-any-whitespace:build:1", "m2:plan:1"])
        fix = self.prompt("verifier")
        self.assertIn("m1/counts-words", fix)
        self.assertIn("SCENARIO: expected 4, got '5'", fix)
        self.assertNotIn(str(self.root), fix)
        self.assertEqual(flag(self.calls("start", "verifier")[0]["argv"], "--tools"), "Read,Glob,Grep")
        self.assertEqual(sorted(self.store()), ["count-lines", "count-words", "split-on-any-whitespace"])
        self.assertEqual({t["state"] for t in self.store().values() if t["id"] != "count-lines"}, {"done"})
        m1 = self.milestones()["m1"]
        self.assertEqual((m1["state"], m1["verify_rounds"]), ("done", 1))
        self.assertEqual([t["id"] for t in m1["tickets"]], ["count-words", "split-on-any-whitespace"])
        self.assertEqual(self.trailers("Factory-Ticket"), ["split-on-any-whitespace", "count-words"])

    def test_verify_cap_needs_user(self):
        weak = build_call("m1", "weak")
        self.script(planner=[plan_call("m1")], scenario_writer=[scenarios_call("m1")],
                    builder=[weak, weak], verifier=[fix_call()])
        self.finished(self.run_cli("--max-verify-rounds", "2"), "needs-user")
        self.assertIn("m1 (verify failed 2 times)", self.notify())
        self.assertIn("needs-user", self.notify())
        m1 = self.milestones()["m1"]
        self.assertEqual((m1["state"], m1["note"], m1["verify_rounds"]), ("needs-user", "verify failed 2 times", 2))
        self.assertEqual([(v["key"], v["ok"]) for v in self.jsonl("verify.jsonl")],
                         [("m1:verify:1", False), ("m1:verify:2", False)])
        self.assertEqual(len(self.calls("start")), 5)  # nothing runs once the milestone needs the user
        self.assertEqual(self.run_cli("--max-verify-rounds", "2").returncode, 0)
        self.assertEqual(len(self.calls("start")), 5)

    def test_kill9_during_plan_no_duplicates(self):
        spec = self.repo / "docs" / "spec.md"
        self.script(planner=[{"partial": {"docs/spec.md": "half\n"}, "sleep_s": 30}, plan_call("m1")],
                    scenario_writer=[scenarios_call("m1")], builder=[build_call("m1")])
        p = self.start("--max-steps", "3")
        self.wait_for(lambda: self.calls("start") and spec.exists() and spec.read_text() == "half\n"
                      and (self.state / "state.json").exists() and self.st()["step"]
                      and self.st()["step"]["child_pid"])
        orphan = self.calls("start")[0]["pid"]
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        os.kill(orphan, 0)  # the fake child outlived its dispatcher
        self.finished(self.run_cli("--max-steps", "3"), "stopped")
        self.wait_for(lambda: subprocess.run(["ps", "-p", str(orphan)], capture_output=True).returncode != 0)
        self.assertEqual((self.state / "quarantine" / "001" / "docs" / "spec.md").read_text(), "half\n")
        self.assertEqual([(r["key"], r["outcome"]) for r in self.jsonl("runs.jsonl")],
                         [("m1:plan:1", "interrupted"), ("m1:plan:1", "progressed"),
                          ("m1:scenarios:1", "progressed"), ("count-words:build:1", "progressed")])
        self.assertEqual(self.trailers("Factory-Plan"), ["m1"])  # one plan commit
        self.assertEqual(list(self.store()), ["count-words"])  # one ticket
        self.assertEqual(len(self.milestones()["m1"]["tickets"]), 1)
        self.assertNotIn("half", spec.read_text())

    def test_restart_syncs_planned_tickets(self):
        outcomes = {"m1": "Counts the words of a file", "m2": "Counts lines with --lines"}
        items = [{"id": mid, "outcome": text, "state": "build" if mid == "m1" else "plan", "verify_rounds": 0,
                  "tickets": fixture.idea_tickets("m1") if mid == "m1" else [], "verify_failure": [],
                  "last_failure": [], "note": ""} for mid, text in outcomes.items()]
        self.state.mkdir()
        (self.state / "milestones.json").write_text(json.dumps({"version": 1, "milestones": items}))
        self.assertFalse((self.state / "tickets.json").exists())  # the store died before it was written
        self.script(builder=[build_call("m1")])
        self.finished(self.run_cli("--max-steps", "1"), "stopped")
        self.assertEqual(list(self.store()), ["count-words"])
        self.assertEqual(self.store()["count-words"]["state"], "gate")
        self.assertEqual([c["role"] for c in self.calls("start")], ["builder"])  # no planner: m1 was planned
        self.assertEqual(self.milestones()["m1"]["state"], "build")
        self.assertEqual(self.trailers("Factory-Plan"), [])

    def test_last_milestone_done(self):
        self.script(planner=[plan_call("m1"), plan_call("m2")],
                    scenario_writer=[scenarios_call("m1"), scenarios_call("m2")],
                    builder=[build_call("m1"), build_call("m2")])
        self.finished(self.run_cli())
        self.assertIn("2 milestones verified, 2 tickets done, 0 dropped", self.notify())
        self.assertEqual({m["state"] for m in self.milestones().values()}, {"done"})
        verify = self.jsonl("verify.jsonl")
        self.assertEqual([(v["milestone"], v["ok"], v["passed"]) for v in verify], [("m1", True, 1), ("m2", True, 2)])
        self.assertEqual(sorted(self.trailers("Factory-Ticket")), ["count-lines", "count-words"])
        self.assertEqual(sorted(self.store()), ["count-lines", "count-words"])
        self.assertEqual({t["state"] for t in self.store().values()}, {"done"})
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["m1", "m2", "sessions"])
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
        self.assertEqual([r["outcome"] for r in self.jsonl("runs.jsonl")], ["progressed"] * 6)

    # ---- hidden scenarios stay out of the repo, even in the logs
    def test_scenario_logs_stay_out_of_repo(self):
        marker1, marker2 = "SCENARIO-SECRET-7f3a1c", "SCENARIO-SECRET-9d2b8e"

        def stream(marker: str) -> list[dict]:
            return [{"type": "system", "subtype": "init", "cwd": str(self.root / "m1")},
                    {"type": "assistant", "message": {"content": [
                        {"type": "tool_use", "name": "Write",
                         "input": {"file_path": str(self.root / "m1" / "x.py"), "content": marker}}]}}]

        self.default_state = True
        self.state = self.repo / ".factory"
        # the first reply writes no manifest and is rejected; the retry succeeds
        self.script(planner=[plan_call("m1")],
                    scenario_writer=[{"events": stream(marker1)},
                                     {"events": stream(marker2), "write": fixture.idea_files("m1", "scenarios")}],
                    builder=[build_call("m1")])
        self.finished(self.run_cli("--max-steps", "4"), "stopped")
        self.assertEqual([r["key"] for r in self.jsonl("runs.jsonl")],
                         ["m1:plan:1", "m1:scenarios:1", "m1:scenarios:1", "count-words:build:1"])
        # nothing under the repo (the state dir, every log, milestones.json, git) names the marker or the path
        files = [f for f in self.repo.rglob("*") if f.is_file()]
        self.assertTrue(files)
        for f in files:
            data = f.read_bytes()
            for needle in (marker1, marker2, str(self.root)):
                self.assertNotIn(needle.encode(), data, f"{needle} in {f.relative_to(self.repo)}")
        # both attempts sit beside the scenarios, each with its stderr, and the retry wiped m1 but not them
        sessions = self.root / "sessions"
        logs = sorted(sessions.glob("*.jsonl"))
        self.assertEqual([p.name.split("-", 1)[1] for p in logs], ["m1-scenarios-1-a1.jsonl", "m1-scenarios-1-a2.jsonl"])
        self.assertIn(marker1, logs[0].read_text())
        self.assertIn(marker2, logs[1].read_text())
        for log in logs:
            self.assertTrue(log.with_suffix(".stderr").is_file())
        # every other role still logs in the state dir
        steps = sorted(p.name for p in (self.state / "steps").glob("*.jsonl"))
        self.assertEqual([n.split("-", 1)[1] for n in steps], ["m1-plan-1-a1.jsonl", "count-words-build-1-a1.jsonl"])
        step = self.st()
        self.assertNotIn("sessions", json.dumps(step))
        # the rejected first manifest left no scenarios path in milestones.json
        self.assertNotIn(str(self.root), (self.state / "milestones.json").read_text())

    # ---- plans that would deploy are rejected
    def test_plan_that_deploys_is_rejected(self):
        deploy = "npx cdk deploy --require-approval never"
        http = {"kind": "http", "start": "python3 -m http.server 8123", "url": "http://127.0.0.1:8123"}
        cases = {
            "build": (architecture({**http, "build": deploy}), {}, "app.build"),
            "start": (architecture({**http, "start": "npx cdk deploy --hotswap && python3 -m http.server 8123"}),
                      {}, "app.start"),
            "cli": (architecture({"kind": "cli", "cli": deploy}), {}, "app.cli"),
            "script": (architecture({"kind": "cli", "cli": "python3 -m tally"}),
                       {"package.json": json.dumps({"name": "tally", "scripts": {"postinstall": "cdk deploy"}})},
                       "package.json script postinstall"),
            "bootstrap": (architecture({**http, "build": "npm run build && npx aws-cdk --profile x bootstrap"}),
                          {}, "app.build"),
        }
        for name, (arch, extra, where) in cases.items():
            with self.subTest(name):
                self.fresh(f"deploy-{name}")
                self.script(planner=[plan_with("m1", {"docs/architecture.md": arch, **extra})])
                self.finished(self.run_cli("--max-steps", "1"), "stopped")
                m1 = self.milestones()["m1"]
                self.assertEqual(m1["state"], "plan")
                self.assertEqual(len(m1["last_failure"]), 1)
                self.assertIn(f"{where} must not deploy, bootstrap or destroy", m1["last_failure"][0])
                self.assertEqual(self.trailers("Factory-Plan"), [])  # no plan commit
                self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
                self.assertTrue((self.state / "quarantine" / "m1-plan-1-1" / "docs" / "architecture.md").is_file())
                self.assertEqual(self.store(), {})
                self.assertEqual([c["role"] for c in self.calls("start")], ["planner"])
                self.assertFalse(self.root.exists() and any(self.root.glob("app.json")))
                self.assertFalse((self.state / "verify.jsonl").exists())

    def test_plan_with_npx_auto_yes_is_rejected(self):
        http = {"kind": "http", "start": "python3 -m http.server 8123", "url": "http://127.0.0.1:8123"}
        pkg = lambda cmd: json.dumps({"name": "tally", "scripts": {"lint": cmd}})  # noqa: E731
        cases = {
            "start-yes": (architecture({**http, "start": "npx --yes serve -l 8123"}), {}, "app.start"),
            "start-y": (architecture({**http, "start": "npx -y serve -l 8123"}), {}, "app.start"),
            "build-yes": (architecture({**http, "build": "npm ci && npx --yes tsc"}), {}, "app.build"),
            "build-y": (architecture({**http, "build": "npx -y tsc"}), {}, "app.build"),
            "script-yes": (architecture(http), {"package.json": pkg("npx --yes eslint .")},
                           "package.json script lint"),
            "script-y": (architecture(http), {"package.json": pkg("npx -y eslint .")},
                         "package.json script lint"),
        }
        for name, (arch, extra, where) in cases.items():
            with self.subTest(name):
                self.fresh(f"npx-{name}")
                self.script(planner=[plan_with("m1", {"docs/architecture.md": arch, **extra})])
                self.finished(self.run_cli("--max-steps", "1"), "stopped")
                m1 = self.milestones()["m1"]
                self.assertEqual(m1["state"], "plan")
                self.assertEqual(len(m1["last_failure"]), 1)
                self.assertIn(f"{where} must not auto-confirm npx downloads", m1["last_failure"][0])
                self.assertNotIn(str(self.root), m1["last_failure"][0])
                self.assertEqual(self.trailers("Factory-Plan"), [])
                self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
                self.assertEqual(self.store(), {})

    def test_plan_with_plain_npx_passes(self):
        arch = architecture({"kind": "http", "start": "npx vite preview --port 8123", "url": "http://127.0.0.1:8123",
                             "build": "npx vite build"})
        pkg = json.dumps({"name": "tally", "scripts": {"dev": "npx vite", "build": "vite build"}})
        self.script(planner=[plan_with("m1", {"docs/architecture.md": arch, "package.json": pkg})])
        self.finished(self.run_cli("--max-steps", "1"), "stopped")
        self.assertEqual(self.trailers("Factory-Plan"), ["m1"])
        self.assertEqual(self.milestones()["m1"]["state"], "scenarios")

    def test_plan_with_cdk_synth_passes(self):
        arch = architecture({"kind": "http", "start": "python3 -m http.server 8123", "url": "http://127.0.0.1:8123",
                             "build": "npx cdk synth && echo deploy"})
        pkg = json.dumps({"name": "tally", "scripts": {"synth": "cdk synth", "build": "tsc"}})
        self.script(planner=[plan_with("m1", {"docs/architecture.md": arch, "package.json": pkg})])
        self.finished(self.run_cli("--max-steps", "1"), "stopped")
        self.assertEqual(self.trailers("Factory-Plan"), ["m1"])
        self.assertEqual(self.milestones()["m1"]["state"], "scenarios")

    # ---- more deploy tools are rejected
    def test_plan_that_deploys_with_any_tool_is_rejected(self):
        http = {"kind": "http", "start": "python3 -m http.server 8123", "url": "http://127.0.0.1:8123"}
        commands = ["sam deploy --guided", "terraform apply -auto-approve", "vercel --prod", "firebase deploy",
                    "npm publish", "aws cloudformation deploy --template-file t.yml --stack-name s"]

        def plan(where: str, cmd: str) -> tuple[str, dict, str]:
            if where == "cli":
                return architecture({"kind": "cli", "cli": cmd}), {}, "app.cli"
            if where == "script":
                pkg = json.dumps({"name": "tally", "scripts": {"release": cmd}})
                return architecture(http), {"package.json": pkg}, "package.json script release"
            return architecture({**http, where: cmd}), {}, f"app.{where}"

        for n, cmd in enumerate(commands):
            for where in ("build", "start", "cli", "script"):
                with self.subTest(cmd=cmd, where=where):
                    self.fresh(f"tool-{n}-{where}")
                    arch, extra, label = plan(where, cmd)
                    self.script(planner=[plan_with("m1", {"docs/architecture.md": arch, **extra})])
                    self.finished(self.run_cli("--max-steps", "1"), "stopped")
                    m1 = self.milestones()["m1"]
                    self.assertEqual(m1["state"], "plan")
                    self.assertEqual(len(m1["last_failure"]), 1)
                    self.assertIn(f"{label} must not deploy, bootstrap or destroy", m1["last_failure"][0])
                    self.assertNotIn(str(self.root), json.dumps(m1["last_failure"]))
                    self.assertNotIn(str(self.root), self.notify())
                    self.assertEqual(self.trailers("Factory-Plan"), [])
                    self.assertEqual(self.store(), {})

    def test_plan_with_cdk_synth_and_vercel_build_passes(self):
        http = {"kind": "http", "start": "python3 -m http.server 8123", "url": "http://127.0.0.1:8123",
                "build": "vercel build"}
        pkg = json.dumps({"name": "tally", "scripts": {"synth": "cdk synth", "build": "vercel build"}})
        cases = {"http": (architecture(http), {"package.json": pkg}),
                 "cli": (architecture({"kind": "cli", "cli": "cdk synth"}), {})}
        for name, (arch, extra) in cases.items():
            with self.subTest(name):
                self.fresh(f"safe-{name}")
                self.script(planner=[plan_with("m1", {"docs/architecture.md": arch, **extra})])
                self.finished(self.run_cli("--max-steps", "1"), "stopped")
                self.assertEqual(self.milestones()["m1"]["last_failure"], [])
                self.assertEqual(self.trailers("Factory-Plan"), ["m1"])
                self.assertEqual(self.milestones()["m1"]["state"], "scenarios")

    # ---- agent-config files never reach a commit, whatever the ticket owns
    PROTECTED = {"src/CLAUDE.md": "# rules for the agent\n", "src/.claude/settings.json": "{}\n"}

    def tickets_repo(self, owns: list[str], test: str | None = None, name: str = "tk") -> list[str]:
        """A textkit repo with a committed CLAUDE.md and a one-ticket `--tickets` file; returns the extra args."""
        self.repo = fixture.make_product(self.tmp / name)
        self.state = self.tmp / f"{name}.state"
        self.scenario = self.tmp / f"{name}.scenario.json"
        (self.repo / "CLAUDE.md").write_text("# project rules\n")
        gates.git(self.repo, "add", "CLAUDE.md")
        subprocess.run(["git", *fixture.GIT_ID, "commit", "-q", "--no-verify", "-m", "add CLAUDE.md"],
                       cwd=self.repo, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # the test passes only if the protected files are already gone when it runs
        test = test or ("python3 -c \"import os, sys; sys.exit(1 if os.path.exists('src/CLAUDE.md') "
                        "or os.path.exists('src/.claude') else 0)\"")
        tickets = self.tmp / f"{name}.tickets.json"
        tickets.write_text(json.dumps({"version": 1, "tickets": [
            {"id": "src-a", "title": "Write src/a.js", "body": "Write src/a.js.", "owns": owns,
             "test": test, "max_lines": 40}]}))
        return ["--tickets", str(tickets)]

    def test_tickets_mode_discards_protected_files_under_owned_glob(self):
        extra = self.tickets_repo(["src/**"])
        head_claude = (self.repo / "CLAUDE.md").read_text()
        self.script(builder=[{"write": {"src/a.js": "export const a = 1;\n", **self.PROTECTED}}])
        self.finished(self.run_cli(*extra))
        self.assertEqual(self.store()["src-a"]["state"], "done")
        shown = gates.git(self.repo, "show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(shown, ["src/a.js"])
        self.assertEqual(self.trailers("Factory-Ticket"), ["src-a"])
        tracked = gates.git(self.repo, "ls-files").split()
        self.assertEqual([p for p in tracked if p.startswith("src/")], ["src/a.js"])
        for path in self.PROTECTED:
            self.assertFalse((self.repo / path).exists(), path)
        self.assertFalse((self.repo / "src" / ".claude").exists())
        self.assertEqual((self.repo / "CLAUDE.md").read_text(), head_claude)
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
        gate = self.jsonl("gates.jsonl")
        self.assertEqual([g["ok"] for g in gate], [True])
        self.assertEqual(gate[0]["discarded"], sorted(self.PROTECTED))
        self.assertTrue(gate[0]["lines"][0].startswith("protected paths discarded: "))
        self.assertEqual(gate[0]["changed"], ["src/a.js"])  # the gate saw only the owned file

    def test_tickets_mode_restores_a_tracked_claude_md(self):
        extra = self.tickets_repo(["src/**"])
        head_claude = (self.repo / "CLAUDE.md").read_text()
        self.script(builder=[{"write": {"src/a.js": "export const a = 1;\n",
                                        "CLAUDE.md": "# the agent rewrote the rules\n"}}])
        self.finished(self.run_cli(*extra))
        self.assertEqual(self.store()["src-a"]["state"], "done")  # CLAUDE.md is not owned, yet the gate passes
        self.assertEqual((self.repo / "CLAUDE.md").read_text(), head_claude)
        self.assertEqual(gates.git(self.repo, "show", "--name-only", "--format=", "HEAD").split(), ["src/a.js"])
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
        gate = self.jsonl("gates.jsonl")
        self.assertEqual([(g["ok"], g["discarded"]) for g in gate], [(True, ["CLAUDE.md"])])

    def test_milestone_fix_ticket_discards_protected_files(self):
        fix = fixture.idea_tickets("m1", "fix")
        fix[0]["owns"] = ["tally/**", "tests/**"]  # broad globs that would take agent-config files along
        protected = {"tally/CLAUDE.md": "# rules\n", "tally/.claude/settings.json": "{}\n",
                     "CLAUDE.md": "# the agent rewrote the rules\n"}
        fixed = {"write": {**fixture.idea_files("m1", "good"), **protected}}
        self.script(planner=[plan_call("m1"), plan_call("m2")], scenario_writer=[scenarios_call("m1")],
                    builder=[build_call("m1", "weak"), fixed], verifier=[{"result": {"result": reply(fix)}}])
        self.assertFalse((self.repo / "CLAUDE.md").exists())
        self.finished(self.run_cli("--max-steps", "6"), "stopped")
        self.assertEqual([v["ok"] for v in self.jsonl("verify.jsonl")], [False, True])
        self.assertEqual(self.store()["split-on-any-whitespace"]["state"], "done")
        sha = gates.git(self.repo, "log", "-1", "--format=%H", "--grep=Factory-Ticket: split-on-any-whitespace").strip()
        shown = gates.git(self.repo, "show", "--name-only", "--format=", sha).split()
        self.assertTrue(shown and all("claude" not in p.lower() for p in shown), shown)
        gate = {g["ticket"]: g for g in self.jsonl("gates.jsonl")}
        self.assertNotIn("discarded", gate["count-words"])
        self.assertEqual(gate["split-on-any-whitespace"]["discarded"],
                         sorted(["tally/CLAUDE.md", "tally/.claude/settings.json", "CLAUDE.md"]))
        self.assertTrue(gate["split-on-any-whitespace"]["ok"])
        for path in protected:
            self.assertFalse((self.repo / path).exists(), path)
        self.assertNotIn("CLAUDE.md", gates.git(self.repo, "ls-files"))
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")

    def head_files(self) -> list[str]:
        return gates.git(self.repo, "show", "--name-only", "--format=", "HEAD").split()

    def test_tickets_mode_keeps_a_literally_owned_protected_file(self):
        extra = self.tickets_repo(["CLAUDE.md", "src/**"], test="python3 -c \"import sys; sys.exit(0)\"")
        self.script(builder=[{"write": {"src/a.js": "export const a = 1;\n", "CLAUDE.md": "# edited rules\n",
                                        "src/CLAUDE.md": "# nested\n"}}])
        self.finished(self.run_cli(*extra))
        self.assertEqual(self.store()["src-a"]["state"], "done")
        self.assertEqual(sorted(self.head_files()), ["CLAUDE.md", "src/a.js"])
        self.assertEqual((self.repo / "CLAUDE.md").read_text(), "# edited rules\n")  # named, so kept
        self.assertFalse((self.repo / "src" / "CLAUDE.md").exists())  # only the glob covered this one
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
        gate = self.jsonl("gates.jsonl")
        self.assertEqual([(g["ok"], g.get("discarded")) for g in gate], [(True, ["src/CLAUDE.md"])])

    def test_gate_with_only_a_protected_change_fails_without_a_commit(self):
        extra = self.tickets_repo(["src/**"], test="python3 -c \"import sys; sys.exit(0)\"")
        before = gates.git(self.repo, "rev-parse", "HEAD").strip()
        self.script(builder=[{"write": {"CLAUDE.md": "# the agent rewrote the rules\n"}}, {}])
        self.finished(self.run_cli(*extra, "--max-steps", "2"), "stopped")
        self.assertNotEqual(self.store()["src-a"]["state"], "done")
        self.assertEqual(gates.git(self.repo, "rev-parse", "HEAD").strip(), before)
        self.assertEqual(self.trailers("Factory-Ticket"), [])
        self.assertEqual((self.repo / "CLAUDE.md").read_text(), "# project rules\n")
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
        gate = self.jsonl("gates.jsonl")
        self.assertEqual([g["ok"] for g in gate], [False])
        self.assertIn("protected paths discarded: CLAUDE.md", gate[0]["lines"])
        self.assertIn(flow_driver.NOTHING_LEFT, gate[0]["lines"])
        self.assertEqual(gate[0]["discarded"], ["CLAUDE.md"])

    def test_gate_with_a_build_that_changed_nothing_keeps_the_empty_commit(self):
        extra = self.tickets_repo(["src/**"], test="python3 -c \"import sys; sys.exit(0)\"")
        self.script(builder=[{}])
        self.finished(self.run_cli(*extra))
        self.assertEqual(self.store()["src-a"]["state"], "done")
        self.assertEqual(self.trailers("Factory-Ticket"), ["src-a"])
        self.assertEqual(self.head_files(), [])
        self.assertNotIn("discarded", self.jsonl("gates.jsonl")[0])

    def test_files_the_test_wrote_never_reach_the_commit(self):
        writer = ("python3 -c \"import os; os.makedirs('src/.claude', exist_ok=True); "
                  "open('src/CLAUDE.md', 'w').write('# x\\n'); "
                  "open('src/.claude/settings.json', 'w').write('{}\\n')\"")
        extra = self.tickets_repo(["src/**"], test=writer)
        self.script(builder=[{"write": {"src/a.js": "export const a = 1;\n"}}])
        self.finished(self.run_cli(*extra))
        self.assertEqual(self.store()["src-a"]["state"], "done")
        self.assertEqual(self.head_files(), ["src/a.js"])
        self.assertEqual(self.trailers("Factory-Ticket"), ["src-a"])
        self.assertFalse((self.repo / "src" / "CLAUDE.md").exists())
        self.assertFalse((self.repo / "src" / ".claude").exists())
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
        gate = self.jsonl("gates.jsonl")
        self.assertEqual([(g["ok"], g["discarded"]) for g in gate],
                         [(True, ["src/.claude/settings.json", "src/CLAUDE.md"])])

    # ---- git-ignored agent-config files: the user's own survive, new ones go
    def ignored_repo(self, test: str) -> list[str]:
        extra = self.tickets_repo(["src/**"], test=test)
        exclude = self.repo / ".git" / "info" / "exclude"  # repo-local, so the user's global git config plays no part
        exclude.parent.mkdir(exist_ok=True)
        with exclude.open("a") as f:
            f.write("**/.claude/settings.local.json\n")
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.local.json").write_text('{"mine": true}\n')
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")  # ignored, so the tree is clean
        return extra

    def check_ignored_survives(self):
        self.assertEqual((self.repo / ".claude" / "settings.local.json").read_text(), '{"mine": true}\n')
        self.assertFalse((self.repo / "src" / ".claude").exists())
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")

    def test_ignored_agent_config_only_new_files_are_deleted(self):
        extra = self.ignored_repo("python3 -c \"import sys; sys.exit(0)\"")
        self.script(builder=[{"write": {"src/a.js": "export const a = 1;\n",
                                        "src/.claude/settings.local.json": "{}\n"}}])
        self.finished(self.run_cli(*extra))
        self.assertEqual(self.store()["src-a"]["state"], "done")
        self.assertEqual(self.head_files(), ["src/a.js"])
        self.check_ignored_survives()
        gate = self.jsonl("gates.jsonl")
        self.assertEqual([(g["ok"], g["discarded"]) for g in gate], [(True, ["src/.claude/settings.local.json"])])

    def test_ignored_agent_config_is_deleted_after_a_failing_gate(self):
        writer = ("python3 -c \"import os, sys; os.makedirs('src/.claude', exist_ok=True); "
                  "open('src/.claude/settings.local.json', 'w').write('{}\\n'); sys.exit(1)\"")
        extra = self.ignored_repo(writer)
        before = gates.git(self.repo, "rev-parse", "HEAD").strip()
        self.script(builder=[{"write": {"src/a.js": "export const a = 1;\n"}}, {}])
        self.finished(self.run_cli(*extra, "--max-steps", "2"), "stopped")
        self.assertNotEqual(self.store()["src-a"]["state"], "done")
        self.assertEqual(gates.git(self.repo, "rev-parse", "HEAD").strip(), before)
        self.check_ignored_survives()
        gate = self.jsonl("gates.jsonl")
        self.assertEqual([g["ok"] for g in gate], [False])
        self.assertEqual(gate[0]["discarded"], ["src/.claude/settings.local.json"])

    def protected_list(self) -> list[str]:
        return json.loads((self.state / "ignored-protected.json").read_text())

    def test_ignored_snapshot_survives_a_restart_between_build_and_gate(self):
        extra = self.ignored_repo("python3 -c \"import sys; sys.exit(0)\"")
        new = self.repo / "src" / ".claude" / "settings.local.json"
        self.script(builder=[{"write": {"src/a.js": "export const a = 1;\n",
                                        "src/.claude/settings.local.json": "{}\n"}}])
        self.finished(self.run_cli(*extra, "--max-steps", "1"), "stopped")
        self.assertEqual(self.store()["src-a"]["state"], "gate")
        self.assertEqual(self.protected_list(), [".claude/settings.local.json"])  # only the user's own file
        self.assertTrue(new.exists())  # the gate has not run yet
        self.finished(self.run_cli(*extra))
        self.assertEqual(self.store()["src-a"]["state"], "done")
        self.assertEqual(self.head_files(), ["src/a.js"])
        self.assertFalse(new.exists())
        self.check_ignored_survives()
        self.assertEqual(self.protected_list(), [".claude/settings.local.json"])
        gate = self.jsonl("gates.jsonl")
        self.assertEqual([(g["ok"], g["discarded"]) for g in gate], [(True, ["src/.claude/settings.local.json"])])

    def test_ignored_snapshot_is_retaken_when_no_ticket_is_in_flight(self):
        extra = self.ignored_repo("python3 -c \"import sys; sys.exit(0)\"")
        self.script(builder=[{"write": {"src/a.js": "export const a = 1;\n"}}])
        self.finished(self.run_cli(*extra))
        self.assertEqual(self.store()["src-a"]["state"], "done")
        self.assertEqual(self.protected_list(), [".claude/settings.local.json"])
        # a second ticket joins the stored list by hand, so the next run has work and nothing in flight
        path = self.state / "tickets.json"
        data = json.loads(path.read_text())
        data["tickets"].append({**data["tickets"][0], "id": "src-b", "title": "Write src/b.js",
                                "body": "Write src/b.js.", "state": "todo"})
        path.write_text(json.dumps(data))
        mine = self.repo / "src" / ".claude" / "settings.local.json"  # the user adds one between runs
        mine.parent.mkdir()
        mine.write_text('{"later": true}\n')
        self.script(builder=[{"write": {"src/a.js": "export const a = 1;\n"}},  # the call log keeps counting
                             {"write": {"src/b.js": "export const b = 1;\n"}}])
        self.finished(self.run_cli(*extra))
        self.assertEqual(self.store()["src-b"]["state"], "done")
        self.assertEqual(self.protected_list(), [".claude/settings.local.json", "src/.claude/settings.local.json"])
        self.assertEqual(mine.read_text(), '{"later": true}\n')  # the later gate left it alone
        self.assertEqual(self.head_files(), ["src/b.js"])

    # ---- a rejected reply is quarantined, recorded and shown to the retry
    def test_rejected_plan_is_quarantined_and_retried(self):
        no_block = {"write": fixture.idea_files("m1", "docs"), "result": {"result": "Done, but no ticket list."}}
        self.script(planner=[no_block, plan_call("m1")])
        self.finished(self.run_cli("--max-steps", "1"), "stopped")
        m1 = self.milestones()["m1"]
        self.assertEqual(m1["state"], "plan")
        self.assertEqual(m1["last_failure"], [flow.NO_BLOCK])
        self.assertEqual(self.st()["failures"], {"m1:plan:1": 1})
        self.assertEqual(self.trailers("Factory-Plan"), [])
        self.assertEqual(self.store(), {})
        qdir = self.state / "quarantine" / "m1-plan-1-1"
        self.assertEqual(sorted(p.relative_to(qdir).as_posix() for p in qdir.rglob("*") if p.is_file()),
                         ["docs/architecture.md", "docs/spec.md"])
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
        self.assertNotIn("Your last reply was rejected", self.prompt("planner", 0))
        # the retry sees why
        self.finished(self.run_cli("--max-steps", "1"), "stopped")
        retry = self.prompt("planner", 1)
        self.assertIn("Your last reply was rejected:", retry)
        self.assertIn(f"- {flow.NO_BLOCK}", retry)
        m1 = self.milestones()["m1"]
        self.assertEqual((m1["state"], m1["last_failure"]), ("scenarios", []))
        self.assertEqual(self.trailers("Factory-Plan"), ["m1"])
        self.assertEqual(list(self.store()), ["count-words"])
        self.assertEqual([r["outcome"] for r in self.jsonl("runs.jsonl")], ["failed", "progressed"])

    def test_rejected_manifest_is_retried_without_the_path(self):
        self.script(planner=[plan_call("m1")], scenario_writer=[{}, scenarios_call("m1")])
        self.finished(self.run_cli("--max-steps", "2"), "stopped")
        m1 = self.milestones()["m1"]
        self.assertEqual(m1["state"], "scenarios")
        self.assertEqual(len(m1["last_failure"]), 1)
        self.assertNotIn(str(self.root), m1["last_failure"][0])
        self.finished(self.run_cli("--max-steps", "1"), "stopped")
        retry = self.prompt("scenario-writer", 1)
        self.assertIn("Your last reply was rejected:", retry)
        self.assertIn("scenarios.json is missing", retry)
        self.assertEqual(self.milestones()["m1"]["state"], "build")

    # ---- npx never downloads a package for a gate
    def test_gate_runs_with_npx_yes_off(self):
        probe = ("python3 -c \"import os, sys; sys.exit(0 if os.environ.get('npm_config_yes') == 'false' else 3)\"")
        tickets = [{**fixture.idea_tickets("m1")[0], "test": probe}]
        self.extra_env = {"npm_config_yes": "true"}  # what a user's shell might hold
        plan = {"write": fixture.idea_files("m1", "docs"), "result": {"result": reply(tickets)}}
        self.script(planner=[plan, plan_call("m2")], scenario_writer=[scenarios_call("m1")],
                    builder=[build_call("m1")])
        self.finished(self.run_cli("--max-steps", "4"), "stopped")
        self.assertEqual(self.store()["count-words"]["state"], "done")
        self.assertEqual(self.milestones()["m1"]["state"], "done")

    # ---- a pause lands before the verify, which is a step like any other
    def test_pause_holds_before_verify(self):
        slow = dict(build_call("m1"), sleep_s=4)
        self.script(planner=[plan_call("m1"), plan_call("m2")],
                    scenario_writer=[scenarios_call("m1"), scenarios_call("m2")], builder=[slow, build_call("m2")])
        p = self.start()
        self.wait_for(lambda: self.calls("start", "builder") and self.st()["step"])
        asked = subprocess.run(self.argv("pause"), env=self.env(), capture_output=True, text=True)
        self.assertEqual(asked.returncode, 0, asked.stderr)
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertEqual((self.st()["status"], self.st()["step"]), ("paused", None))
        self.assertEqual(self.store()["count-words"]["state"], "done")
        self.assertFalse((self.state / "verify.jsonl").exists())
        self.assertEqual(gates.git(self.repo, "status", "--porcelain").strip(), "")
        self.assertEqual(subprocess.run(self.argv("resume"), env=self.env(), capture_output=True, text=True).returncode, 0)
        self.finished(self.run_cli())
        self.assertEqual([(v["milestone"], v["ok"]) for v in self.jsonl("verify.jsonl")], [("m1", True), ("m2", True)])
        self.assertFalse((self.state / "pause").exists())


if __name__ == "__main__":
    unittest.main()
