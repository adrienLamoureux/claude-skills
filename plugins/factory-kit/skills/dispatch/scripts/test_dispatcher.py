"""End-to-end tests for factory-kit 1.0.0 dispatcher.py using fake_cli.py (zero quota spent)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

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
                    "--scenarios-dir", str(sroot), "--claude", str(FAKE_CLI), "--agy", str(FAKE_CLI),
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads((repo / ".factory/state.json").read_text())["status"], "sleeping")

            # Pause and resume commands match Run Panel contract
            self.assertEqual(dispatcher.main(["pause", str(repo)]), 0)
            self.assertTrue((repo / ".factory/pause").is_file())
            self.assertEqual(dispatcher.main(["resume", str(repo)]), 0)
            self.assertFalse((repo / ".factory/pause").is_file())


if __name__ == "__main__":
    unittest.main()
