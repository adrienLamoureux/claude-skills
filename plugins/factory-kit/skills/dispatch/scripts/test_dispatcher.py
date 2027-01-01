"""End-to-end tests for factory-kit 1.0.0 dispatcher.py using fake_cli.py (zero quota spent)."""
from __future__ import annotations

import fcntl
import io
import json
import os
import shlex
import shutil
import subprocess
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agy_guard  # noqa: E402
import dispatcher  # noqa: E402
import factory_tool  # noqa: E402
import handoff  # noqa: E402
import report  # noqa: E402

FAKE_CLI = HERE / "fake_cli.py"

CHARTER_2M = """# Two Milestones

## Goal
Build a tiny CLI that greets and exits cleanly.

```json charter
{"version": 1, "slug": "two-ms", "stack": ["python"], "milestones": ["Greet by name", "Support --shout"]}
```
"""


def _app_json() -> str:
    return json.dumps({
        "kind": "cli",
        "cli": "python3 app.py",
        "suite": "python3 -m unittest discover -s tests",
    })


def _scenario_manifest(script_name: str, desc: str) -> str:
    return json.dumps({
        "version": 1,
        "scenarios": [{"id": script_name.replace(".py", ""), "run": f"python3 {script_name}", "title": desc}],
    })


def _write_charter(root: Path) -> Path:
    c = root / "charter.md"
    c.write_text(CHARTER_2M, encoding="utf-8")
    return c


_HOME = tempfile.TemporaryDirectory()  # the capacity memory and staffing rules of the tests, never the real ones
_ENV = mock.patch.dict(os.environ, {"FACTORY_KIT_HOME": _HOME.name, "HOME": _HOME.name, "FACTORY_VIBE": "/nonexistent/vibe"})
SIGN_IN = Path(_HOME.name) / ".vibe/factory-kit/oidc_tokens.json"  # that it exists is all that is looked at


RUN_LIMIT_S = 60  # a test that is still going is one that holds: fail it, never hang the suite
# A week is the longest window. Whole days, so two calls of one test give the same time.
_RESET = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime((time.time() // 86400 + 6) * 86400))


def _too_long(signum: int, frame: object) -> None:
    raise AssertionError(f"the test still ran after {RUN_LIMIT_S} s: is the run holding?")


def setUpModule() -> None:
    _ENV.start()
    SIGN_IN.parent.mkdir(parents=True)
    SIGN_IN.touch()
    os.environ.pop("FACTORY_KEEP_AWAKE", None)  # no real caffeinate; _ENV.stop() puts it back


def tearDownModule() -> None:  # not addModuleCleanup: Python 3.9 runs those only when this function exists
    _ENV.stop()
    _HOME.cleanup()


def _forget_capacity() -> None:
    """A reading is reused for 120 s; a test that changes one, or lets "time pass" in a hold, drops it."""
    (Path(os.environ["FACTORY_KIT_HOME"]) / "capacity.json").unlink(missing_ok=True)


def _agy_usage(weekly: float = 0.90, five: float = 0.85, reset: object = _RESET) -> dict:
    return {"windows": [{"name": name, "remaining_fraction": left, "reset_time": reset}
                        for name, left in (("five_hour", five), ("gemini-weekly", weekly))]}


def _claude_usage(week_used: int) -> str:
    return f"Current session: 2% used\nCurrent week (all models): {week_used}% used\n"


def _delivery(check: str = "pass\n") -> dict:
    """A scenario in which one milestone is delivered and accepted, unless the hidden `check` fails it."""
    return {
        "spec": {"files": {"docs/spec.md": "# S\n- **R1**: greet\n"}},
        "scenarios": {"files": {"scenarios.json": _scenario_manifest("s1.py", "greet"), "s1.py": check}},
        "agy": {"files": {
            "app.py": "print('hello')\n",
            "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
            ".handoff/app.json": _app_json(), ".handoff/delivery.md": "# Delivery\n",
        }, "commit": "m1"},
    }


def _state(repo: Path) -> dict:
    return json.loads((repo / ".factory/state.json").read_text(encoding="utf-8"))


def _holding(repo: Path, *actions):
    """`hold.wait` on a clock that only its own sleeps move. Each hold runs the next action during its first sleep
    (one hold too many is an error, never an endless test) and records (asked, waited, ended, last_beat)."""
    real, todo, waits = dispatcher.hold.wait, list(actions), []

    def fake(seconds, *, beat, stop):
        clock, action = [0.0], todo.pop(0)

        def sleep(s):
            if not clock[0]:
                action()
            clock[0] += s

        done = real(seconds, beat=beat, stop=stop, sleep=sleep, wall=lambda: clock[0], mono=lambda: clock[0])
        waits.append((seconds, clock[0], done, _state(repo)["last_beat"]))
        _forget_capacity()
        return done

    return mock.patch.object(dispatcher.hold, "wait", fake), waits


class DispatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        FAKE_CLI.chmod(0o755)
        _forget_capacity()
        previous = signal.signal(signal.SIGALRM, _too_long)
        signal.setitimer(signal.ITIMER_REAL, RUN_LIMIT_S, 5)  # repeats, so a later subtest cannot hang either
        self.addCleanup(signal.signal, signal.SIGALRM, previous)
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)  # cleanups run last first

    def test_autonomous_two_milestone_loop_with_reject_and_remediate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "two-ms"
            sroot = root / "two-ms.scenarios"
            log = root / "cli.jsonl"
            scen_file = root / "scenario.json"
            charter = _write_charter(root)
            self.assertEqual(factory_tool.main(["init", str(charter), str(repo), "--scenarios-dir", str(sroot)]), 0)

            scenario = {
                "spec_calls": [
                    {"files": {"docs/spec.md": "# M1 Spec\n- **R1**: Print hello <name>\n"}},
                    {"files": {"docs/spec.md": "# M2 Spec\n- **R1**: Support --shout\n"}},
                ],
                "scenarios_calls": [
                    {
                        "files": {
                            "scenarios.json": _scenario_manifest("s1.py", "greet"),
                            "s1.py": (
                                "import os, subprocess, sys\n"
                                "out = subprocess.check_output([*os.environ['FACTORY_APP_CLI'].split(), 'Ada'], cwd=os.environ['FACTORY_REPO'], text=True)\n"
                                "if 'hello Ada' not in out:\n"
                                "    print('SCENARIO: expected hello Ada')\n"
                                "    sys.exit(1)\n"
                            ),
                        }
                    },
                    {
                        "files": {
                            "scenarios.json": _scenario_manifest("s2.py", "shout"),
                            "s2.py": (
                                "import os, subprocess, sys\n"
                                "out = subprocess.check_output([*os.environ['FACTORY_APP_CLI'].split(), '--shout', 'Ada'], cwd=os.environ['FACTORY_REPO'], text=True)\n"
                                "if 'HELLO ADA' not in out:\n"
                                "    print('SCENARIO: expected HELLO ADA')\n"
                                "    sys.exit(1)\n"
                            ),
                        }
                    },
                ],
                "agy_calls": [
                    {
                        # Round 1 of M1: intentionally wrong output -> rejected!
                        "files": {
                            "app.py": "import sys\nprint('hi ' + sys.argv[1])\n",
                            "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n",
                            ".handoff/app.json": _app_json(),
                            ".handoff/delivery.md": "# Delivery M1 r1\n",
                        },
                        "commit": "m1: initial implementation",
                        "conversation_id": "eng-m1",
                    },
                    {
                        # Round 2 of M1: fixed -> accepted!
                        "files": {
                            "app.py": "import sys\nprint('hello ' + sys.argv[1])\n",
                            ".handoff/delivery.md": "# Delivery M1 r2\n",
                        },
                        "commit": "m1: fix greeting",
                        "conversation_id": "eng-m1",
                    },
                    {
                        # Round 1 of M2: passes -> accepted!
                        "files": {
                            "app.py": (
                                "import sys\n"
                                "args = sys.argv[1:]\n"
                                "shout = '--shout' in args\n"
                                "name = [a for a in args if a != '--shout'][0]\n"
                                "msg = f'hello {name}'\n"
                                "print(msg.upper() if shout else msg)\n"
                            ),
                            ".handoff/delivery.md": "# Delivery M2\n",
                        },
                        "commit": "m2: add --shout",
                        "conversation_id": "eng-m2",
                    },
                ],
            }
            scen_file.write_text(json.dumps(scenario), encoding="utf-8")

            env = {
                "FAKE_CLI_SCENARIO": str(scen_file),
                "FAKE_CLI_LOG": str(log),
                "GEMINI_API_KEY": "should-be-stripped",
            }
            with mock.patch.dict(os.environ, env):
                rc = dispatcher.main([
                    "run", str(repo), "--slug", "two-ms", "--mode", "headless",
                    "--no-agy-sandbox",
                    "--scenarios-dir", str(sroot),
                    "--claude", str(FAKE_CLI), "--agy", str(FAKE_CLI),
                ])
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertEqual(store.done_ids(), ["m1", "m2"])
            state = json.loads((repo / ".factory" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "done")

            # Verify opaque agy invocation & secret stripping
            entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            agy_entries = [e for e in entries if e["tool"] == "agy"]
            self.assertEqual(len(agy_entries), 3)
            for e in agy_entries:
                self.assertFalse(e["env_has_gemini_key"])
                self.assertNotIn("Carbon", e["prompt"])
                self.assertNotIn("AGY-Claude", e["prompt"])

            # Verify Run Panel report.py compatibility
            rep = report.build(repo)
            self.assertEqual(rep["status"], "done")
            self.assertEqual(len(rep["milestones"]), 2)
            self.assertTrue(all(m["state"] == "done" for m in rep["milestones"]))

    def test_interactive_mode_pause_resume_and_low_quota(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "two-ms"
            sroot = root / "two-ms.scenarios"
            scen_file = root / "scenario.json"
            charter = _write_charter(root)
            self.assertEqual(factory_tool.main(["init", str(charter), str(repo), "--scenarios-dir", str(sroot)]), 0)
            scenario = {
                "spec": {"files": {"docs/spec.md": "# M1 Spec\n- **R1**: Greet\n"}},
                "scenarios": {"files": {"scenarios.json": _scenario_manifest("s1.py", "ok"), "s1.py": "pass\n"}},
                "usage": _agy_usage(five=0.05),
            }
            scen_file.write_text(json.dumps(scenario), encoding="utf-8")

            with mock.patch.dict(os.environ, {"FAKE_CLI_SCENARIO": str(scen_file)}):
                rc = dispatcher.main([
                    "run", str(repo), "--slug", "two-ms", "--mode", "interactive",
                    "--scenarios-dir", str(sroot), "--claude", str(FAKE_CLI), "--agy", str(FAKE_CLI),
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(handoff.MilestoneStore(repo).current()["state"], "ready-for-engineering")

            # Low Gemini quota pauses headless run
            with mock.patch.dict(os.environ, {"FAKE_CLI_SCENARIO": str(scen_file)}):
                rc = dispatcher.main([
                    "run", str(repo), "--slug", "two-ms", "--mode", "headless",
                    "--no-agy-sandbox", "--hold", "exit",
                    "--scenarios-dir", str(sroot), "--claude", str(FAKE_CLI), "--agy", str(FAKE_CLI),
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads((repo / ".factory/state.json").read_text())["status"], "sleeping")

            # Pause and resume commands match Run Panel contract
            self.assertEqual(dispatcher.main(["pause", str(repo)]), 0)
            self.assertTrue((repo / ".factory/pause").is_file())
            self.assertEqual(dispatcher.main(["resume", str(repo)]), 0)
            self.assertFalse((repo / ".factory/pause").is_file())

    def test_research_and_clarification_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "res-ms"
            sroot = root / "res-ms.scenarios"
            log = root / "cli.jsonl"
            scen_file = root / "scenario.json"
            charter = root / "charter.md"
            charter.write_text(
                '# Research Test\n\n```json charter\n{"version": 1, "slug": "res-ms", "stack": ["python"], "milestones": ["Greet from API"]}\n```\n',
                encoding="utf-8",
            )
            self.assertEqual(factory_tool.main(["init", str(charter), str(repo), "--scenarios-dir", str(sroot)]), 0)
            self.assertEqual(factory_tool.main(["request-research", str(repo), "--question", "Check API mock strategy"]), 0)
            self.assertEqual(handoff.MilestoneStore(repo).current()["state"], "research")

            scenario = {
                "spec": {"files": {"docs/spec.md": "# M1 Spec\n- **R1**: Print hello Ada\n"}},
                "scenarios": {
                    "files": {
                        "scenarios.json": _scenario_manifest("s1.py", "greet"),
                        "s1.py": (
                            "import os, subprocess, sys\n"
                            "out = subprocess.check_output([*os.environ['FACTORY_APP_CLI'].split()], cwd=os.environ['FACTORY_REPO'], text=True)\n"
                            "if 'hello Ada' not in out:\n"
                            "    print('SCENARIO: expected hello Ada')\n"
                            "    sys.exit(1)\n"
                        ),
                    }
                },
                "clarify": {"files": {".handoff/answers.md": "Use name 'Ada' by default.\n"}},
                "agy_calls": [
                    {
                        # 1. Research spike
                        "files": {".handoff/research.md": "# Research\nLocal mock works cleanly.\n"},
                        "milestone_state": "research-done",
                    },
                    {
                        # 2. Engineering asks clarification instead of guessing
                        "files": {".handoff/questions.md": "# Questions\n- Q1: Default name?\n"},
                        "milestone_state": "needs-clarification",
                    },
                    {
                        # 3. Engineering delivers after clarification (round still 1!)
                        "files": {
                            "app.py": "print('hello Ada')\n",
                            "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n",
                            ".handoff/app.json": _app_json(),
                            ".handoff/delivery.md": "# Delivery\n",
                        },
                        "commit": "m1: greet Ada",
                        "milestone_state": "delivered",
                    },
                ],
            }
            scen_file.write_text(json.dumps(scenario), encoding="utf-8")
            with mock.patch.dict(os.environ, {"FAKE_CLI_SCENARIO": str(scen_file), "FAKE_CLI_LOG": str(log)}):
                rc = dispatcher.main([
                    "run", str(repo), "--slug", "res-ms", "--mode", "headless",
                    "--no-agy-sandbox",
                    "--scenarios-dir", str(sroot), "--claude", str(FAKE_CLI), "--agy", str(FAKE_CLI),
                ])
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertEqual(store.done_ids(), ["m1"])
            # Clarification must NOT have burned a rejection round
            self.assertEqual(store.milestones[0]["round"], 1)
            entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            for e in entries:
                if e["tool"] == "agy":
                    for forbidden in ("Carbon", "Neon", "Helium", "AGY-Claude", "crafter-auditor"):
                        self.assertNotIn(forbidden, e["prompt"])

    def test_clarification_escalates_needs_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "esc-ms"
            sroot = root / "esc-ms.scenarios"
            scen_file = root / "scenario.json"
            charter = root / "charter.md"
            charter.write_text(
                '# Escalate Test\n\n```json charter\n{"version": 1, "slug": "esc-ms", "stack": ["python"], "milestones": ["Connect paid API"]}\n```\n',
                encoding="utf-8",
            )
            self.assertEqual(factory_tool.main(["init", str(charter), str(repo), "--scenarios-dir", str(sroot)]), 0)
            store = handoff.MilestoneStore(repo)
            store.mark_state("needs-clarification")
            (handoff.handoff_dir(repo) / handoff.QUESTIONS_FILE).write_text("Need paid API key?\n", encoding="utf-8")
            scen_file.write_text(json.dumps({
                "clarify": {"files": {".handoff/answers.md": "NEEDS-USER: Approve paid API subscription and provide key.\n"}},
            }), encoding="utf-8")
            with mock.patch.dict(os.environ, {"FAKE_CLI_SCENARIO": str(scen_file)}):
                rc = dispatcher.main([
                    "run", str(repo), "--slug", "esc-ms", "--mode", "headless",
                    "--scenarios-dir", str(sroot), "--claude", str(FAKE_CLI), "--agy", str(FAKE_CLI),
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(handoff.MilestoneStore(repo).current()["state"], "needs-user")
            self.assertEqual(json.loads((repo / ".factory/state.json").read_text())["status"], "needs-user")

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_agy_sandbox_gate_and_turbo_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            repo = root / "sb-ms"
            sroot = root / "sb-ms.scenarios"
            log = root / "cli.jsonl"
            scen_file = root / "scenario.json"
            fake_agy = root / "fake_agy.py"
            shutil.copy2(FAKE_CLI, fake_agy)
            fake_agy.chmod(0o755)
            charter = root / "charter.md"
            charter.write_text(
                '# Sandbox Test\n\n```json charter\n{"version": 1, "slug": "sb-ms", "stack": ["python"], "milestones": ["Greet"]}\n```\n',
                encoding="utf-8",
            )
            self.assertEqual(factory_tool.main(["init", str(charter), str(repo), "--scenarios-dir", str(sroot)]), 0)
            sroot.mkdir(parents=True, exist_ok=True)
            secret_file = sroot / "hidden.txt"
            secret_file.write_text("TOP_SECRET\n", encoding="utf-8")

            scenario = {
                "spec": {"files": {"docs/spec.md": "# M1 Spec\n- **R1**: Print hello\n"}},
                "scenarios": {"files": {"scenarios.json": _scenario_manifest("s1.py", "ok"), "s1.py": "pass\n"}},
                "agy_calls": [{
                    "probe_read": str(secret_file),
                    "files": {
                        "app.py": "print('hello')\n",
                        "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n",
                        ".handoff/app.json": _app_json(),
                        ".handoff/delivery.md": "# Delivery\n",
                    },
                    "commit": "m1: greet",
                }],
            }
            scen_file.write_text(json.dumps(scenario), encoding="utf-8")
            env = {"FAKE_CLI_SCENARIO": str(scen_file), "FAKE_CLI_LOG": str(log)}

            # 1. Without canary verification, dispatcher must fail closed before invoking agy.
            with mock.patch.dict(os.environ, env):
                rc1 = dispatcher.main([
                    "run", str(repo), "--slug", "sb-ms", "--mode", "headless",
                    "--scenarios-dir", str(sroot), "--claude", str(FAKE_CLI), "--agy", str(fake_agy),
                ])
            self.assertEqual(rc1, 0)
            self.assertEqual(json.loads((repo / ".factory/state.json").read_text())["status"], "needs-user")
            if log.exists():
                self.assertFalse(any(json.loads(l)["tool"] == "agy" for l in log.read_text().splitlines()))

            # 2. Record canary pass -> dispatcher runs agy inside real Seatbelt with Turbo flags.
            iso = agy_guard.plan(repo, state_dir=repo / ".factory", scenarios_dir=sroot)
            fp = agy_guard.fingerprint(iso, str(fake_agy))
            agy_guard.record_verified(repo / ".factory", fp, agy_bin=str(fake_agy), agy_version="fake-agy 1.0.0", model="fake")
            with mock.patch.dict(os.environ, env):
                rc2 = dispatcher.main([
                    "run", str(repo), "--slug", "sb-ms", "--mode", "headless",
                    "--scenarios-dir", str(sroot), "--claude", str(FAKE_CLI), "--agy", str(fake_agy),
                ])
            self.assertEqual(rc2, 0)
            self.assertEqual(handoff.MilestoneStore(repo).done_ids(), ["m1"])
            entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            agy_entry = next(e for e in entries if e["tool"] == "agy")
            self.assertIn("--dangerously-skip-permissions", agy_entry["argv"])
            self.assertIn("--mode", agy_entry["argv"])
            self.assertIn("auto", agy_entry["argv"])
            probe_entry = next(e for e in entries if e["tool"] == "agy-probe")
            self.assertTrue(probe_entry["probe_read_blocked"])

    def _one_milestone(self, root: Path, scenario: dict) -> tuple:
        repo, log, scen_file = root / "one", root / "cli.jsonl", root / "scenario.json"
        charter = root / "charter.md"
        charter.write_text(CHARTER_2M.replace("two-ms", "one").replace(', "Support --shout"', ""), encoding="utf-8")
        self.assertEqual(factory_tool.main(["init", str(charter), str(repo)]), 0)
        scen_file.write_text(json.dumps(scenario), encoding="utf-8")
        env = {"FAKE_CLI_SCENARIO": str(scen_file), "FAKE_CLI_LOG": str(log)}

        def run(*extra: str) -> int:
            with mock.patch.dict(os.environ, env):
                return dispatcher.main(["run", str(repo), "--claude", str(FAKE_CLI), "--agy", str(FAKE_CLI), "--no-agy-sandbox", *extra])

        def calls() -> list:
            return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

        return repo, run, calls

    def test_a_step_that_keeps_failing_stops_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), {"spec": {"exit": 1, "stderr": "boom"}})
            state = lambda: json.loads((repo / ".factory/state.json").read_text())  # noqa: E731
            self.assertEqual([run(), run()], [1, 1])  # launchd starts it again
            self.assertEqual((state()["status"], state()["failures"]), ("stopped", 2))
            self.assertEqual(run(), 0)  # third failure: exit 0, so launchd leaves it stopped
            self.assertEqual((state()["status"], state()["failures"]), ("needs-user", 3))
            self.assertIn("reset", state()["message"])
            self.assertEqual(run(), 0)  # a login or a manual start pays for nothing
            self.assertEqual(len(calls()), 3)
            self.assertEqual(dispatcher.main(["reset", str(repo)]), 0)
            self.assertEqual(run(), 1)
            self.assertEqual(state()["failures"], 1)

    def test_client_sessions_may_write_only_their_own_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            files = {"docs/spec.md": "# S\n- **R1**: greet\n", "docs/charter.md": "changed", "app.py": "x"}
            repo, run, calls = self._one_milestone(root, {"spec": {"files": files}, "scenarios": {"exit": 1}})
            charter = (repo / "docs/charter.md").read_text()
            self.assertEqual(run(), 1)
            self.assertTrue((repo / "docs/spec.md").is_file())
            self.assertFalse((repo / "app.py").exists())
            self.assertEqual((repo / "docs/charter.md").read_text(), charter)
            spec, scen = (c["argv"] for c in calls())
            for argv in (spec, scen):
                self.assertEqual(argv[argv.index("--tools") + 1], "Read,Glob,Grep,Write,Edit")
                self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
                self.assertIn("--strict-mcp-config", argv)
            self.assertEqual(spec[spec.index("--allowedTools") + 1:], [f"Edit(/{repo}/docs/spec.md)"])
            self.assertEqual(
                scen[scen.index("--allowedTools") + 1:],
                [f"Edit(/{root}/one.scenarios/m1/**)", f"Read(/{repo}/docs/charter.md)", f"Read(/{repo}/docs/spec.md)"],
            )

    def test_scenarios_prompt_shows_a_format_that_loads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prompt = dispatcher.client_prompts.scenarios(Path(tmp), Path(tmp), {"id": "m1", "outcome": "Greet"})
            sample = prompt[prompt.index('{"version"'):prompt.index("}]}") + 3]
            (Path(tmp) / "scenarios.json").write_text(sample, encoding="utf-8")
            (Path(tmp) / "check_greets.py").write_text("", encoding="utf-8")
            self.assertEqual([s.id for s in dispatcher.load_manifest(Path(tmp))], ["greets-by-name"])

    @staticmethod
    def _runs(repo: Path, role: str) -> list:
        lines = (repo / ".factory/runs.jsonl").read_text().splitlines()
        return [r for r in map(json.loads, lines) if r["role"] == role]

    @staticmethod
    def _manifest(n: int) -> str:
        return json.dumps({"version": 1, "scenarios": [{"id": f"s{i}", "title": "t", "run": "python3 s.py"} for i in range(n)]})

    def test_scenarios_prompt_states_the_limit(self) -> None:
        prompt = dispatcher.client_prompts.scenarios(Path("/r"), Path("/s"), {"id": "m1", "outcome": "Greet"})
        self.assertIn(f"at most {dispatcher.MAX_SCENARIOS} scenarios", prompt)

    def test_an_invalid_manifest_is_retried_once_with_the_error(self) -> None:
        for second, ok in ((1, True), (18, False)):
            with self.subTest(second=second), tempfile.TemporaryDirectory() as tmp:
                repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), {
                    "spec": {"files": {"docs/spec.md": "# S\n- **R1**: greet\n"}},
                    "scenarios_calls": [
                        {"files": {"scenarios.json": self._manifest(13), "s.py": ""}},
                        {"files": {"scenarios.json": self._manifest(second), "s.py": ""}},
                    ],
                })
                self.assertEqual(run("--mode", "interactive"), 0 if ok else 1)
                prompts = [c["argv"][c["argv"].index("-p") + 1] for c in calls()][1:]
                self.assertEqual(len(prompts), 2)
                self.assertIn('"scenarios" must hold 1..12 items', prompts[1])
                self.assertEqual([r["outcome"] for r in self._runs(repo, "client-qa")],
                                 ["failed", "progressed" if ok else "failed"])
                state = json.loads((repo / ".factory/state.json").read_text())
                self.assertEqual(state["failures"], 0 if ok else 1)

    def test_client_tokens_and_cost_are_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            usage = {"input_tokens": 5, "output_tokens": 7, "cache_creation_input_tokens": 11, "cache_read_input_tokens": 13}
            model = {"inputTokens": 1, "outputTokens": 2, "cacheCreationInputTokens": 3, "cacheReadInputTokens": 4}
            repo, run, _ = self._one_milestone(Path(os.path.realpath(tmp)), {
                "spec": {"files": {"docs/spec.md": "# S\n- **R1**: greet\n"},
                         "extra": {"usage": usage, "modelUsage": {"a": model, "b": model}, "total_cost_usd": 0.25}},
                "scenarios": {"exit": 1, "extra": {"usage": usage, "total_cost_usd": 0.5}},
            })
            self.assertEqual(run(), 1)
            spec, qa = self._runs(repo, "client-pm")[0], self._runs(repo, "client-qa")[0]
            self.assertEqual((spec["tokens"], spec["cost_usd"]),
                             ({"input": 2, "cache_write": 6, "cache_read": 8, "output": 4}, 0.25))
            self.assertEqual((qa["tokens"], qa["cost_usd"]),
                             ({"input": 5, "cache_write": 11, "cache_read": 13, "output": 7}, 0.5))
            total = report.build(repo)["totals"]
            self.assertEqual((total["cost_usd"], total["unknown_tokens"]), (0.75, 0))

    def test_engineering_records_the_step_difference_and_quota(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            delivery = {"files": {".handoff/app.json": _app_json(), "app.py": "pass\n"}, "commit": "m1",
                        "conversation_id": "c1"}
            repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), {
                "spec": {"files": {"docs/spec.md": "# S\n- **R1**: greet\n"}},
                "scenarios": {"files": {"scenarios.json": _scenario_manifest("s1.py", "greet"), "s1.py": "import sys\nsys.exit(1)\n"}},
                "agy_calls": [{**delivery, "extra": {"usage": {"total_tokens": n}}} for n in (1000, 1500, 1800)],
            })
            self.assertEqual(run(), 0)
            runs = self._runs(repo, "engineering")
            self.assertEqual([r["tokens"] for r in runs], [1000, 500, 300])
            self.assertEqual([r["tokens_total"] for r in runs], [1000, 1500, 1800])
            self.assertIn("no cache reads or helper agents", runs[0]["tokens_scope"])
            for edge in ("quota_start", "quota_end"):
                self.assertEqual(runs[0][edge]["five_hour"]["remaining_fraction"], 0.85)
            prompts = [c["argv"][c["argv"].index("-p") + 1] for c in calls() if c["tool"] == "agy"]
            self.assertEqual(len(prompts), 3)
            for prompt in prompts:
                self.assertIn("its own time limit", prompt)

    def test_a_resumed_conversation_without_an_earlier_total_has_unknown_step_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            figures = dispatcher._agy_figures(Path(tmp), "c1", "c1", 900, {}, None)
            self.assertEqual((figures["tokens"], figures["tokens_total"], figures["quota_start"]), (None, 900, None))

    def test_a_replaced_repo_stops_the_run_without_writing_into_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, run, _ = self._one_milestone(Path(os.path.realpath(tmp)), {
                "spec": {"files": {"docs/spec.md": "# S\n- **R1**: greet\n"}},
                "scenarios": {"files": {"scenarios.json": _scenario_manifest("s1.py", "greet"), "s1.py": ""}},
                "agy": {"replace_repo": True},
            })
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(run(), 0)
            self.assertIn("replaced or removed", err.getvalue())
            old = Path(f"{repo}.old")
            for name in (".factory/record.json", ".factory/state.json", ".factory/notify.log", ".handoff/milestone.json"):
                if (old / name).exists():
                    self.assertEqual((repo / name).read_bytes(), (old / name).read_bytes(), name)
            self.assertFalse((repo / ".factory/runs.jsonl").is_file() and '"engineering"' in (repo / ".factory/runs.jsonl").read_text())

    def test_init_refuses_a_folder_a_dispatcher_holds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            charter, dest = _write_charter(root), root / "held"
            lock = dispatcher._acquire_lock(dest / ".factory")
            try:
                with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                    self.assertEqual(factory_tool.main(["init", str(charter), str(dest)]), 2)
                self.assertIn("running dispatcher", err.getvalue())
            finally:
                lock.close()

    def test_a_hanging_session_is_stopped_with_its_children(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "child"
            done = dispatcher._run_session(["/bin/sh", "-c", f"sleep 60 & echo $! > {pid_file}; wait"], Path(tmp), os.environ, 1)
            self.assertEqual(done.returncode, 124)
            self.assertIn("time limit", done.stderr)
            child = int(pid_file.read_text())
            for _ in range(40):
                try:
                    os.kill(child, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                self.fail("the child is still running")

    def test_engineering_cannot_accept_its_own_milestone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), {
                "spec": {"files": {"docs/spec.md": "# S\n- **R1**: greet\n"}},
                "scenarios": {"files": {"scenarios.json": _scenario_manifest("s1.py", "greet"), "s1.py": "import sys\nsys.exit(1)\n"}},
                "agy": {"files": {".handoff/app.json": _app_json(), "app.py": "pass\n"}, "milestone_state": "accepted", "commit": "m1"},
            })
            self.assertEqual(run(), 0)
            store = handoff.MilestoneStore(repo)
            self.assertEqual((store.done_ids(), store.current()["state"], store.current()["round"]), ([], "needs-user", 3))
            self.assertEqual(len((repo / ".factory/verify.jsonl").read_text().splitlines()), 3)
            self.assertIn("record-restored", (repo / ".factory/notify.log").read_text())
            self.assertEqual(json.loads((repo / ".factory/state.json").read_text())["status"], "needs-user")

    def test_only_agy_gemini_s_windows_gate_engineering(self) -> None:
        for five, status in ((0.80, "done"), (0.05, "sleeping")):
            groups = [{"name": name, "buckets": [{"id": f"{pool}-weekly", "remaining_fraction": week},
                                                 {"id": f"{pool}-5h", "remaining_fraction": short}]}
                      for name, pool, week, short in (("Gemini Models", "gemini", 0.60, five),
                                                      ("Claude and GPT models", "3p", 0.02, 0.05))]
            with self.subTest(five=five), tempfile.TemporaryDirectory() as tmp:
                _forget_capacity()
                usage = {"command": {"name": "usage", "data": {"groups": groups}}}
                repo, run, _ = self._one_milestone(Path(os.path.realpath(tmp)), dict(_delivery(), usage=usage))
                self.assertEqual(run("--hold", "exit"), 0)
                self.assertEqual(_state(repo)["status"], status)
                self.assertIn("agy-claude", _state(repo)["usage"])
                if status == "sleeping":
                    self.assertIn("5% of its 5-hour limit left", _state(repo)["message"])

    def test_a_run_holds_on_low_agy_gemini_and_finishes_by_itself(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            low = _agy_usage(weekly=0.10)
            repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), dict(_delivery(), usage_calls=[low, low]))
            seen: list = []
            patch, waits = _holding(repo, lambda: seen.append(_state(repo)), lambda: None)
            with patch, mock.patch.object(dispatcher.hold, "Awake") as awake:
                self.assertEqual(run("--max-steps", "5"), 0)  # five steps: the two holds are not among them
            self.assertEqual(handoff.MilestoneStore(repo).done_ids(), ["m1"])
            self.assertEqual([c[0] for c in awake.return_value.method_calls], ["start", "stop"] * 3)  # off in a hold
            self.assertEqual([w[:3] for w in waits], [(1800, 1800, True)] * 2)
            self.assertEqual((seen[0]["status"], seen[0]["step"], seen[0]["failures"]), ("sleeping", None, 0))
            self.assertEqual(seen[0]["message"], "paused: AGY Gemini has 10% of its week left (reserve 20%) "
                                                 f"(reset: {_RESET})")
            self.assertEqual((seen[0]["staffing"]["who"], seen[0]["staffing"]["contractor"]["on"]), ("hold", False))
            notify = (repo / ".factory/notify.log").read_text()
            self.assertEqual((notify.count(" hold \u2014 "), notify.count(" resumed \u2014 ")), (1, 1))
            self.assertEqual(len([c for c in calls() if c["tool"] == "agy"]), 1)
            state = _state(repo)
            self.assertEqual(state["status"], "done")
            self.assertEqual(state["limits"], {"agy": {"gemini-weekly": 0.8, "five_hour": 0.85},
                                               "claude": {"five_hour": 0.8, "seven_day": 0.75}})
            self.assertEqual(sorted(state["usage"]), ["agy", "claude"])
            self.assertEqual(state["staffing"]["who"], "agy")  # the last gate: verify has none

    def test_nothing_starts_while_agy_is_signed_out_or_offline(self) -> None:
        for first, words in (("out", "AGY is signed out. In a terminal, run: agy login"), ("offline", "AGY cannot be reached.")):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as tmp:
                _forget_capacity()
                repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), dict(_delivery(), signin_calls=[first] * 3))
                seen = []
                look = lambda: seen.append((_state(repo), calls()))  # noqa: E731
                holding, waits = _holding(repo, look, look, look)
                with holding:
                    self.assertEqual(run("--hold", "wait"), 0)
                self.assertEqual([w[0] for w in waits], [30] * 3)
                self.assertEqual([(s["status"], s["signin"], s["failures"], done) for s, done in seen],
                                 [("sleeping", ["agy"] if first == "out" else [], 0, [])] * 3)
                self.assertIn(words, seen[0][0]["message"])
                notify = (repo / ".factory/notify.log").read_text()
                self.assertEqual((notify.count("paused: AGY"), notify.count(" resumed \u2014 ")), (1, 1))
                self.assertNotIn("secret@example.com", notify)
                self.assertEqual((_state(repo)["status"], "signin" in _state(repo)), ("done", False))

    def test_a_session_that_failed_for_the_sign_in_is_done_again_and_not_counted(self) -> None:
        for gone, counted in ((["out", "out"], False), (["offline"], False), (["in"], True), (["odd words"], True)):
            with self.subTest(gone=gone), tempfile.TemporaryDirectory() as tmp:
                _forget_capacity()
                base = _delivery()
                scenario = dict(base, agy_calls=[{"exit": 1, "stderr": "authentication failed or timed out"}],
                                signin_calls=["in", *gone])
                repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), scenario)
                holding, waits = _holding(repo, *[lambda: None] * len(gone))
                with holding:
                    self.assertEqual(run("--hold", "wait"), 1 if counted else 0)
                self.assertEqual((_state(repo)["status"], (repo / ".factory/failures.json").exists()),
                                 ("stopped", True) if counted else ("done", False))
                self.assertEqual(len(waits), 0 if counted else len(gone))
                self.assertEqual("step-failed" in (repo / ".factory/notify.log").read_text(), counted)
                self.assertEqual(len([c for c in calls() if c["tool"] == "agy"]), 1 if counted else 2)

    def test_a_limit_nobody_can_read_because_agy_is_signed_out_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scenario = dict(_delivery(), usage_exit=1, signin_calls=["in", "out"])
            repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), scenario)
            self.assertEqual(run("--hold", "exit"), 0)
            self.assertEqual((_state(repo)["status"], _state(repo)["signin"]), ("sleeping", ["agy"]))
            self.assertEqual([c["tool"] for c in calls()], ["claude", "claude"])

    def test_vibe_is_waited_for_at_the_start_and_not_for_ever(self) -> None:
        self.addCleanup(SIGN_IN.touch)
        real_time = time.time
        for back in (True, False):
            with self.subTest(back=back), tempfile.TemporaryDirectory() as tmp:
                _forget_capacity()
                repo, run, _ = self._one_milestone(Path(os.path.realpath(tmp)), _delivery())
                dispatcher.staffing.set_contractor(repo, True)
                SIGN_IN.unlink()
                passed, seen = [0.0], []

                def act() -> None:
                    seen.append(_state(repo))
                    if back:
                        SIGN_IN.touch()
                    else:
                        passed[0] += 400

                holding, waits = _holding(repo, *[act] * (1 if back else 2))
                with holding, mock.patch.object(time, "time", lambda: real_time() + passed[0]):
                    self.assertEqual(run("--hold", "wait", "--vibe", str(FAKE_CLI)), 0)
                self.assertEqual((seen[0]["status"], seen[0]["signin"]), ("sleeping", ["vibe"]))
                self.assertIn("vibe --setup", seen[0]["message"])
                notify = (repo / ".factory/notify.log").read_text()
                self.assertIn("Signed in." if back else "Going on without Vibe.", notify)
                self.assertEqual((_state(repo)["status"], len(waits)), ("done", 1 if back else 2))
                if not back:
                    SIGN_IN.touch()

    def test_a_page_opens_once_when_vibe_is_signed_out_and_the_switch_is_on(self) -> None:
        self.addCleanup(SIGN_IN.touch)
        for auto, contractor_on, opened in ((True, True, 1), (False, True, 0), (True, False, 0)):
            with self.subTest(auto=auto, on=contractor_on), tempfile.TemporaryDirectory() as tmp:
                _forget_capacity()
                root, started = Path(os.path.realpath(tmp)), []
                (root / "vibe").symlink_to(FAKE_CLI)
                (root / "vibe-acp").symlink_to(FAKE_CLI)
                repo, run, _ = self._one_milestone(root, _delivery())
                dispatcher.staffing.set_contractor(repo, contractor_on)
                kit = Path(os.environ["FACTORY_KIT_HOME"])
                (kit / "vibe-signin.json").unlink(missing_ok=True)
                staffing_file = kit / "staffing.json"
                staffing_file.write_text(json.dumps(dict(json.loads(staffing_file.read_text()), vibe_auto_sign_in=auto)))
                SIGN_IN.unlink(missing_ok=True)
                holding, _ = _holding(repo, SIGN_IN.touch)
                real = subprocess.Popen
                spy = lambda argv, *a, **kw: (  # noqa: E731
                    started.append(argv) if "vibe_signin.py" in str(argv) else real(argv, *a, **kw))
                with holding, mock.patch.object(dispatcher.vibe_signin.subprocess, "Popen", spy):
                    self.assertEqual(run("--hold", "wait", "--vibe", str(root / "vibe")), 0)
                self.assertEqual([argv[-1] for argv in started], [str(root / "vibe-acp")] * opened)
                self.assertEqual((repo / ".factory/notify.log").read_text().count("page is opening"), opened)
                self.assertEqual(_state(repo)["status"], "done")
                staffing_file.unlink()

    def test_capacity_that_is_low_or_unreadable_starts_no_session(self) -> None:
        for extra, tools, message in (
            ({"claude_usage": _claude_usage(80)}, [], "paused: Claude Code has 20% of its week left (reserve 25%); "
                                                      "checked again every 5 minutes"),
            ({"usage_exit": 1}, ["claude", "claude"], "paused: What AGY Gemini has left cannot be read, so the "
                                                      "factory waits; checked again every 5 minutes"),
        ):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as tmp:
                _forget_capacity()
                repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), dict(_delivery(), **extra))
                self.assertEqual(run("--hold", "exit"), 0)
                self.assertEqual([c["tool"] for c in calls()], tools)
                self.assertEqual((_state(repo)["status"], _state(repo)["message"]), ("sleeping", message))

    def test_a_new_milestone_needs_a_margin_and_min_quota_sets_the_reserves(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            repo, run, calls = self._one_milestone(root, {})
            sessions = lambda: len([c for c in calls() if c["tool"] == "agy"])  # noqa: E731

            def go(weekly: float, *extra: str, **more: object) -> int:
                scenario = dict(_delivery("import sys\nsys.exit(1)\n"), usage=_agy_usage(weekly), **more)
                (root / "scenario.json").write_text(json.dumps(scenario), encoding="utf-8")
                _forget_capacity()
                self.assertEqual(run("--hold", "exit", *extra), 0)
                return sessions()

            self.assertEqual(go(0.30), 0)
            self.assertIn("needs 31%", _state(repo)["message"])
            self.assertEqual(go(0.32, "--max-steps", "2"), 1)  # delivered, then rejected: round 2
            self.assertEqual(go(0.25, "--max-steps", "1"), 2)  # no longer new: only the reserve counts
            self.assertEqual(go(0.25, "--max-steps", "2", "--min-quota", "0.3"), 2)
            self.assertIn("(reserve 30%)", _state(repo)["message"])
            self.assertEqual(go(0.25, "--max-steps", "2", "--min-quota", "0", usage_exit=1), 3)  # gate off

    def test_quota_end_is_never_a_remembered_reading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scenario = Path(tmp) / "scenario.json"
            with mock.patch.dict(os.environ, {"FAKE_CLI_SCENARIO": str(scenario)}):
                scenario.write_text("{}", encoding="utf-8")
                self.assertIn("gemini-weekly", dispatcher._quota_after(str(FAKE_CLI)))
                scenario.write_text('{"usage_exit": 1}', encoding="utf-8")
                self.assertIsNone(dispatcher._quota_after(str(FAKE_CLI)))

    def test_a_hold_keeps_the_failure_count_and_the_heartbeat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            repo, run, _ = self._one_milestone(root, {"spec": {"exit": 1}})
            self.assertEqual(run(), 1)
            (root / "scenario.json").write_text(json.dumps({"claude_usage": _claude_usage(80)}), encoding="utf-8")
            _forget_capacity()

            def stale() -> None:
                (repo / ".factory/state.json").write_text(json.dumps(dict(_state(repo), last_beat=0)))

            patch, waits = _holding(repo, stale, lambda: dispatcher.request_pause(repo / ".factory"))
            with patch:
                self.assertEqual(run(), 0)
            self.assertGreater(waits[0][3], 0)
            self.assertEqual(json.loads((repo / ".factory/failures.json").read_text())["count"], 1)
            self.assertEqual((repo / ".factory/notify.log").read_text().count(" hold \u2014 "), 1)

    def test_pause_and_sigterm_end_a_hold(self) -> None:
        for how, status, message in (
            (lambda repo: dispatcher.main(["pause", str(repo)]), "paused", "paused \u2014 to go on"),
            (lambda repo: os.kill(os.getpid(), signal.SIGTERM), "stopped", "stopped by signal"),
        ):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                _forget_capacity()
                repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), {"claude_usage": _claude_usage(80)})
                patch, waits = _holding(repo, lambda: how(repo))
                with patch:
                    self.assertEqual(run(), 0)
                asked, waited, done, _ = waits[0]
                self.assertEqual((asked, done, calls()), (300, False, []))
                self.assertLessEqual(waited, 5)
                self.assertEqual(_state(repo)["status"], status)
                self.assertIn(message, _state(repo)["message"])

    def test_a_pause_during_the_readings_starts_no_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), _delivery())
            read = dispatcher._read_capacities

            def paused(*args, **kwargs):
                dispatcher.request_pause(repo / ".factory")
                return read(*args, **kwargs)

            with mock.patch.object(dispatcher, "_read_capacities", paused):
                self.assertEqual(run(), 0)
            self.assertEqual((calls(), _state(repo)["status"]), ([], "paused"))

    def _stops_while_reading(self, how, status: str, *, in_a_hold: bool) -> None:
        """Both tools hang, each with a child of its own; `how` is asked once one of them is running."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            repo, _, calls = self._one_milestone(root, {"claude_usage": _claude_usage(80)})
            tool, hang, pids = root / "tool.sh", root / "hang", root / "pids"
            tool.write_text(f"""#!/bin/sh
if [ -e {shlex.quote(str(hang))} ]; then sleep 60 & echo "$$ $!" >> {shlex.quote(str(pids))}; wait; fi
exec {shlex.quote(sys.executable)} {shlex.quote(str(FAKE_CLI))} "$@"
""", encoding="utf-8")
            tool.chmod(0o755)
            asked, done = [], threading.Event()

            def ask() -> None:
                while not (pids.exists() and pids.read_text().endswith("\n")):
                    if done.wait(0.05):
                        return
                asked.append(time.monotonic())
                how(repo)

            def held(seconds, *, beat, stop):  # the hold ends at once, and the next reading hangs
                hang.touch()
                _forget_capacity()
                return True

            if not in_a_hold:
                hang.touch()
            asker = threading.Thread(target=ask)
            asker.start()
            try:
                env = {"FAKE_CLI_SCENARIO": str(root / "scenario.json"), "FAKE_CLI_LOG": str(root / "cli.jsonl")}
                with mock.patch.dict(os.environ, env), mock.patch.object(dispatcher.hold, "wait", held):
                    rc = dispatcher.main(["run", str(repo), "--claude", str(tool), "--agy", str(tool),
                                          "--no-agy-sandbox"])
                took = time.monotonic() - asked[0]
            finally:
                done.set()
                asker.join()
            self.assertEqual((rc, _state(repo)["status"], calls()), (0, status, []))
            self.assertLess(took, 5)
            for pid in map(int, pids.read_text().split()):
                for _ in range(40):
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.05)
                else:
                    self.fail(f"process {pid} is still running")
            home = Path(os.environ["FACTORY_KIT_HOME"])
            self.assertEqual(list(home.glob(".capacity*")), [])
            with open(home / "capacity.lock", "a", encoding="utf-8") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises when something still holds it

    @staticmethod
    def _pause(repo: Path) -> None:
        dispatcher.request_pause(repo / ".factory")

    @staticmethod
    def _terminate(repo: Path) -> None:
        os.kill(os.getpid(), signal.SIGTERM)

    def test_pause_ends_a_hanging_reading_at_a_first_gate(self) -> None:
        self._stops_while_reading(self._pause, "paused", in_a_hold=False)

    def test_sigterm_ends_a_hanging_reading_at_a_first_gate(self) -> None:
        self._stops_while_reading(self._terminate, "stopped", in_a_hold=False)

    def test_pause_ends_a_hanging_reading_inside_a_hold(self) -> None:
        self._stops_while_reading(self._pause, "paused", in_a_hold=True)

    def test_sigterm_ends_a_hanging_reading_inside_a_hold(self) -> None:
        self._stops_while_reading(self._terminate, "stopped", in_a_hold=True)

    def test_an_absurd_reset_time_is_unknown_and_no_failure(self) -> None:
        for reset in (1e17, 1e20, float("nan"), float("inf"), -5):
            with self.subTest(reset=reset), tempfile.TemporaryDirectory() as tmp:
                _forget_capacity()
                usage = _agy_usage(weekly=0.10, reset=reset)
                repo, run, _ = self._one_milestone(Path(os.path.realpath(tmp)), dict(_delivery(), usage=usage))
                self.assertEqual(run("--hold", "exit"), 0)
                state = _state(repo)
                self.assertEqual((state["status"], state["failures"], state["staffing"]["until"]), ("sleeping", 0, None))
                self.assertTrue(state["message"].endswith("; checked again every 5 minutes"), state["message"])
                self.assertEqual({w["resets_at"] for w in state["usage"]["agy"]["windows"].values()}, {None})
                self.assertFalse((repo / ".factory/failures.json").exists())

    def test_a_reading_that_crashes_holds_and_leaves_no_tool_behind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            repo, run, calls = self._one_milestone(root, _delivery())
            pid_file = root / "tool.pid"
            crash = ("import subprocess, sys\n"
                     "tool = subprocess.Popen(['sleep', '60'], stdout=subprocess.DEVNULL)\n"
                     f"open({str(pid_file)!r}, 'w').write(str(tool.pid))\n"
                     "sys.exit(3)\n")
            with mock.patch.object(dispatcher, "READ_CAPACITIES", crash), \
                    mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(run("--hold", "exit"), 0)
            self.assertIn("the capacities could not be read (exit 3)", err.getvalue())
            self.assertEqual((_state(repo)["status"], _state(repo)["failures"], calls()), ("sleeping", 0, []))
            self.assertIn("cannot be read, so the factory waits", _state(repo)["message"])
            self.assertFalse((repo / ".factory/failures.json").exists())
            for _ in range(40):
                try:
                    os.kill(int(pid_file.read_text()), 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                self.fail("the tool is still running")

    def test_with_the_contractor_off_the_prompts_are_those_of_1_0_2(self) -> None:
        blocked = (" If blocked by ambiguous or contradictory requirements, write concrete options to "
                   ".handoff/questions.md and mark needs-clarification instead of guessing.")
        limits = (" Give every command you run its own time limit, background commands included, and never wait on "
                  "one without a limit: a silent hang uses up this whole step.")
        with tempfile.TemporaryDirectory() as tmp:
            scenario = _delivery("import sys\nsys.exit(1)\n")
            scenario["agy"]["milestone_state"] = "orders-ready"  # with no order file, this is a delivery
            repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), scenario)
            resolve = dispatcher._resolve_bin

            def never_vibe(explicit, env_key, name):
                self.assertNotEqual(name, "vibe", "Vibe was looked up with the contractor off")
                return resolve(explicit, env_key, name)

            with mock.patch.object(dispatcher, "_resolve_bin", never_vibe):
                self.assertEqual(run("--max-steps", "5", "--vibe", str(FAKE_CLI)), 0)  # delivered, then rejected
            first, second = [c["argv"][c["argv"].index("-p") + 1] for c in calls() if c["tool"] == "agy"]
            self.assertEqual(first, f"Deliver milestone m1 in {repo}. Read .handoff/brief.md, docs/charter.md, and "
                             "docs/spec.md. Work on branch factory/m1. You own all engineering decisions. Write "
                             ".handoff/app.json and .handoff/delivery.md, commit cleanly, and mark delivered."
                             f"{blocked}{limits}")
            self.assertEqual(second, f"Remediate milestone m1 (round 2) in {repo}. Read .handoff/brief.md and "
                             ".handoff/verdict.md. You own all engineering decisions. Fix root causes cleanly, keep "
                             f"protected files untouched, commit your changes, and mark delivered.{blocked}{limits}")
            self.assertFalse((repo / ".handoff/contractor.md").exists())
            self.assertNotIn("orders", handoff.MilestoneStore(repo).current())

    def test_a_record_changed_during_a_hold_ends_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, run, calls = self._one_milestone(Path(os.path.realpath(tmp)), {"claude_usage": _claude_usage(80)})
            record = repo / ".factory/record.json"
            patch, _ = _holding(repo, lambda: record.write_text(record.read_text() + "\n"))
            with patch, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(run(), 0)
            self.assertIn("changed or replaced", err.getvalue())
            self.assertEqual(calls(), [])


if __name__ == "__main__":
    unittest.main()
