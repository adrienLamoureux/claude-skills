"""End-to-end tests for factory-kit 1.0.0 dispatcher.py using fake_cli.py (zero quota spent)."""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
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


class DispatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        FAKE_CLI.chmod(0o755)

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
                "usage": {"windows": [{"name": "five_hour", "remaining_fraction": 0.05, "reset_time": "2099-01-01T00:00:00Z"}]},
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
                    "--no-agy-sandbox",
                    "--scenarios-dir", str(sroot), "--claude", str(FAKE_CLI), "--agy", str(FAKE_CLI),
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads((repo / ".factory/state.json").read_text())["status"], "sleeping")

            # Pause and resume commands match Run Panel contract
            self.assertEqual(dispatcher.main(["pause", str(repo)]), 0)
            self.assertTrue((repo / ".factory/pause").is_file())
            self.assertEqual(dispatcher.main(["resume", str(repo)]), 0)
            self.assertFalse((repo / ".factory/pause").is_file())

    def test_check_gemini_quota_nested_agy_groups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scen_file = root / "scenario.json"
            # Low partner (3p) quota with healthy Gemini quota must NOT pause
            scen_file.write_text(json.dumps({
                "usage": {
                    "command": {
                        "name": "usage",
                        "data": {
                            "groups": [
                                {
                                    "name": "Gemini Models",
                                    "buckets": [
                                        {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "remaining_fraction": 0.60},
                                        {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "remaining_fraction": 0.80},
                                    ],
                                },
                                {
                                    "name": "Claude and GPT models",
                                    "buckets": [
                                        {"id": "3p-weekly", "name": "Weekly Limit Remaining", "remaining_fraction": 0.02},
                                        {"id": "3p-5h", "name": "Five Hour Limit Remaining", "remaining_fraction": 0.05},
                                    ],
                                },
                            ]
                        },
                    }
                }
            }), encoding="utf-8")
            with mock.patch.dict(os.environ, {"FAKE_CLI_SCENARIO": str(scen_file)}):
                ok, reason, usage = dispatcher.check_gemini_quota(str(FAKE_CLI), 0.15, os.environ)
            self.assertTrue(ok, reason)
            self.assertIn("gemini-weekly", usage["agy"]["windows"])
            self.assertNotIn("3p-weekly", usage["agy"]["windows"])

            # Low Gemini quota MUST pause and name the bucket id
            scen_file.write_text(json.dumps({
                "usage": {
                    "command": {
                        "name": "usage",
                        "data": {
                            "groups": [
                                {
                                    "name": "Gemini Models",
                                    "buckets": [
                                        {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "remaining_fraction": 0.60},
                                        {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "remaining_fraction": 0.05, "reset_time": "2099-01-01T00:00:00Z"},
                                    ],
                                },
                            ]
                        },
                    }
                }
            }), encoding="utf-8")
            with mock.patch.dict(os.environ, {"FAKE_CLI_SCENARIO": str(scen_file)}):
                ok, reason, _ = dispatcher.check_gemini_quota(str(FAKE_CLI), 0.15, os.environ)
            self.assertFalse(ok)
            self.assertIn("gemini-5h", reason)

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
            prompt = dispatcher._scenarios_prompt(Path(tmp), Path(tmp), {"id": "m1", "outcome": "Greet"})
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
        prompt = dispatcher._scenarios_prompt(Path("/r"), Path("/s"), {"id": "m1", "outcome": "Greet"})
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


if __name__ == "__main__":
    unittest.main()
