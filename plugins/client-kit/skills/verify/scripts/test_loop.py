"""End-to-end tests for shop_loop.py using fake_cli.py (zero model calls)."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import client_tool  # noqa: E402
import handoff  # noqa: E402
import shop_loop  # noqa: E402

FAKE = HERE / "fake_cli.py"
CHARTER = """# Tally

```json charter
{"version": 1, "slug": "tally", "stack": ["python"], "milestones": ["Double an integer"]}
```
"""

SPEC_MD = """# Spec m1
- **R1**: CLI accepts one integer and prints double its value.
"""

SCENARIO_PY = """import os, shlex, subprocess, sys
cmd = shlex.split(os.environ["FACTORY_APP_CLI"]) + ["4"]
out = subprocess.check_output(cmd, cwd=os.environ["FACTORY_REPO"], text=True).strip()
if out != "8":
    print("SCENARIO: expected 8, got " + out)
    sys.exit(1)
"""

SCENARIOS_JSON = json.dumps(
    {"version": 1, "scenarios": [{"id": "double-four", "title": "4 doubles to 8", "run": "python3 check.py"}]}
)

APP_JSON = json.dumps(
    {"kind": "cli", "cli": "python3 app.py", "suite": "python3 -m unittest discover -s tests"}
)


def _make_exec(path: Path) -> str:
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class ShopLoopTests(unittest.TestCase):
    def _setup_product(self, tmp: Path):
        charter = tmp / "charter.md"
        charter.write_text(CHARTER, encoding="utf-8")
        repo = tmp / "tally"
        sroot = tmp / "tally.scenarios"
        rc = client_tool.main(["init", str(charter), str(repo), "--scenarios-dir", str(sroot)])
        self.assertEqual(rc, 0)
        return repo, sroot

    def _run_with_scenario(self, tmp: Path, scenario: dict, args: list):
        scen_file = tmp / "scenario.json"
        scen_file.write_text(json.dumps(scenario), encoding="utf-8")
        log_file = tmp / "calls.jsonl"
        counter = tmp / "count.txt"
        old = {k: os.environ.get(k) for k in ("FAKE_CLI_SCENARIO", "FAKE_CLI_LOG", "FAKE_CLI_COUNTER", "GEMINI_API_KEY")}
        os.environ["FAKE_CLI_SCENARIO"] = str(scen_file)
        os.environ["FAKE_CLI_LOG"] = str(log_file)
        os.environ["FAKE_CLI_COUNTER"] = str(counter)
        os.environ["GEMINI_API_KEY"] = "should-be-stripped"
        try:
            rc = shop_loop.main(args)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        calls = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines()] if log_file.exists() else []
        return rc, calls

    def test_headless_pass_and_secret_stripping(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"files": {"docs/spec.md": SPEC_MD}},
                "scenarios": {"files": {"check.py": SCENARIO_PY, "scenarios.json": SCENARIOS_JSON}},
                "agy": {
                    "files": {
                        "app.py": "import sys\nprint(int(sys.argv[1]) * 2)\n",
                        "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(2*4, 8)\n",
                        ".handoff/app.json": APP_JSON,
                        ".handoff/delivery.md": "# Delivery\nR1 done.\n",
                    },
                    "commit": "feat: double int",
                    "conversation_id": "conv-abc",
                },
            }
            rc, calls = self._run_with_scenario(
                tmp, scenario, [str(repo), "--mode", "headless", "--claude", str(FAKE), "--agy", str(FAKE), "--scenarios-dir", str(sroot)]
            )
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertIsNone(store.current())
            self.assertTrue((repo / "docs/map.md").is_file())
            self.assertTrue((handoff.handoff_dir(repo) / "quality.csv").is_file())
            agy_calls = [c for c in calls if c["tool"] == "agy"]
            self.assertEqual(len(agy_calls), 1)
            self.assertFalse(agy_calls[0]["env_has_gemini_key"])

    def test_headless_reject_then_remediate(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"files": {"docs/spec.md": SPEC_MD}},
                "scenarios": {"files": {"check.py": SCENARIO_PY, "scenarios.json": SCENARIOS_JSON}},
                "agy_calls": [
                    {
                        "files": {
                            "app.py": "import sys\nprint(int(sys.argv[1]) + 1)\n",
                            "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n",
                            ".handoff/app.json": APP_JSON,
                        },
                        "commit": "feat: buggy attempt",
                        "conversation_id": "conv-1",
                    },
                    {
                        "files": {"app.py": "import sys\nprint(int(sys.argv[1]) * 2)\n"},
                        "commit": "fix: double instead of add",
                        "conversation_id": "conv-1",
                    },
                ],
            }
            rc, calls = self._run_with_scenario(
                tmp, scenario, [str(repo), "--mode", "headless", "--claude", str(FAKE), "--agy", str(FAKE), "--scenarios-dir", str(sroot)]
            )
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertIsNone(store.current())
            self.assertEqual(len(store.milestones[0]["history"]), 2)
            agy_calls = [c for c in calls if c["tool"] == "agy"]
            self.assertEqual(len(agy_calls), 2)
            self.assertIn("--conversation", agy_calls[1]["argv"])

    def test_tamper_rejected(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"files": {"docs/spec.md": SPEC_MD}},
                "scenarios": {"files": {"check.py": SCENARIO_PY, "scenarios.json": SCENARIOS_JSON}},
                "agy_calls": [
                    {
                        "files": {
                            "docs/spec.md": "# Tampered spec\n",
                            "app.py": "import sys\nprint(int(sys.argv[1]) * 2)\n",
                            "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n",
                            ".handoff/app.json": APP_JSON,
                        },
                        "commit": "cheat: edit spec",
                    }
                ],
            }
            # max-steps stops cleanly after rejection round advances
            rc, _ = self._run_with_scenario(
                tmp,
                scenario,
                [str(repo), "--mode", "headless", "--claude", str(FAKE), "--agy", str(FAKE), "--scenarios-dir", str(sroot), "--max-steps", "4"],
            )
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertIsNotNone(store.current())
            self.assertEqual(store.current()["state"], "rejected")
            verdict = (handoff.handoff_dir(repo) / "verdict.md").read_text(encoding="utf-8")
            self.assertIn("Tamper violations", verdict)

    def test_interactive_waits_for_shop(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"files": {"docs/spec.md": SPEC_MD}},
                "scenarios": {"files": {"check.py": SCENARIO_PY, "scenarios.json": SCENARIOS_JSON}},
            }
            rc, calls = self._run_with_scenario(
                tmp, scenario, [str(repo), "--mode", "interactive", "--claude", str(FAKE), "--scenarios-dir", str(sroot)]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(handoff.MilestoneStore(repo).current()["state"], "ready-for-shop")
            self.assertFalse(any(c["tool"] == "agy" for c in calls))

    def test_low_agy_quota_pauses(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"files": {"docs/spec.md": SPEC_MD}},
                "scenarios": {"files": {"check.py": SCENARIO_PY, "scenarios.json": SCENARIOS_JSON}},
                "usage": {"windows": [{"name": "five_hour", "remaining_fraction": 0.05, "reset_time": "2099-01-01T01:00:00Z"}]},
            }
            rc, calls = self._run_with_scenario(
                tmp, scenario, [str(repo), "--mode", "headless", "--claude", str(FAKE), "--agy", str(FAKE), "--scenarios-dir", str(sroot)]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(handoff.MilestoneStore(repo).current()["state"], "ready-for-shop")
            self.assertFalse(any(c["tool"] == "agy" for c in calls))

    def test_claude_limit_spills_over_to_agy_partner(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"exit": 1, "stderr": "usage limit reached (429)"},
                "partner_spec": {"files": {"docs/spec.md": SPEC_MD}},
                "scenarios": {"files": {"check.py": SCENARIO_PY, "scenarios.json": SCENARIOS_JSON}},
                "usage": {
                    "windows": [
                        {"name": "gemini_five_hour", "remaining_fraction": 0.85},
                        {"name": "claude_weekly", "provider": "anthropic", "remaining_fraction": 0.60},
                    ]
                },
                "agy": {
                    "files": {
                        "app.py": "import sys\nprint(int(sys.argv[1]) * 2)\n",
                        "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(2*4, 8)\n",
                        ".handoff/app.json": APP_JSON,
                    },
                    "commit": "feat: double int",
                },
            }
            rc, calls = self._run_with_scenario(
                tmp,
                scenario,
                [
                    str(repo), "--mode", "headless",
                    "--claude", str(FAKE), "--agy", str(FAKE),
                    "--partner-model", "claude-opus-5.5",
                    "--scenarios-dir", str(sroot),
                ],
            )
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertIsNone(store.current())
            self.assertEqual(store.milestones[0]["last_client_pool"], "claude")
            self.assertTrue(any(c["tool"] == "agy" and c["model"] == "claude-opus-5.5" for c in calls))

    def test_partner_pool_low_does_not_block_gemini_shop(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"files": {"docs/spec.md": SPEC_MD}},
                "scenarios": {"files": {"check.py": SCENARIO_PY, "scenarios.json": SCENARIOS_JSON}},
                "usage": {
                    "windows": [
                        {"name": "gemini_five_hour", "remaining_fraction": 0.85},
                        {"name": "claude_weekly", "provider": "anthropic", "remaining_fraction": 0.02},
                    ]
                },
                "agy": {
                    "files": {
                        "app.py": "import sys\nprint(int(sys.argv[1]) * 2)\n",
                        "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(2*4, 8)\n",
                        ".handoff/app.json": APP_JSON,
                    },
                    "commit": "feat: double int",
                },
            }
            rc, calls = self._run_with_scenario(
                tmp, scenario, [str(repo), "--mode", "headless", "--claude", str(FAKE), "--agy", str(FAKE), "--scenarios-dir", str(sroot)]
            )
            self.assertEqual(rc, 0)
            self.assertIsNone(handoff.MilestoneStore(repo).current())
            self.assertTrue(any(c["tool"] == "agy" for c in calls))

    def test_partner_model_rotation_fails_cleanly(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"exit": 1, "stderr": "rate limit reached (429)"},
                "unknown_models": ["retired-partner-model"],
                "usage": {"windows": [{"name": "claude_weekly", "provider": "anthropic", "remaining_fraction": 0.8}]},
            }
            rc, calls = self._run_with_scenario(
                tmp,
                scenario,
                [
                    str(repo), "--mode", "headless",
                    "--claude", str(FAKE), "--agy", str(FAKE),
                    "--partner-model", "retired-partner-model",
                    "--scenarios-dir", str(sroot),
                ],
            )
            self.assertEqual(rc, 1)
            self.assertEqual(handoff.MilestoneStore(repo).current()["state"], "spec")
            self.assertTrue(any(c["tool"] == "agy" and c["model"] == "retired-partner-model" for c in calls))

    def test_proposition_b_architect_and_agy_claude_design_review(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"files": {"docs/spec.md": SPEC_MD + "\narchitect_needed: true\n"}},
                "scenarios": {"files": {"check.py": SCENARIO_PY, "scenarios.json": SCENARIOS_JSON}},
                "architect": {"files": {"docs/architecture.md": "# Architecture\nSimple CLI module.\n"}},
                "design_review": {"text": "APPROVED: clean minimal design."},
                "usage": {
                    "windows": [
                        {"name": "gemini_five_hour", "remaining_fraction": 0.90},
                        {"name": "claude_weekly", "provider": "anthropic", "remaining_fraction": 0.70},
                    ]
                },
                "agy": {
                    "files": {
                        "app.py": "import sys\nprint(int(sys.argv[1]) * 2)\n",
                        "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(2*4, 8)\n",
                        ".handoff/app.json": APP_JSON,
                    },
                    "commit": "feat: double int",
                },
            }
            rc, calls = self._run_with_scenario(
                tmp,
                scenario,
                [
                    str(repo), "--mode", "headless",
                    "--claude", str(FAKE), "--agy", str(FAKE),
                    "--architect-model", "gemini-4-carbon",
                    "--review-model", "claude-opus-5.5",
                    "--scenarios-dir", str(sroot),
                ],
            )
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertIsNone(store.current())
            self.assertTrue((repo / "docs/architecture.md").is_file())
            self.assertTrue((handoff.handoff_dir(repo) / "design-review.md").is_file())
            self.assertEqual(store.milestones[0]["last_design_review_pool"], "agy-claude")
            self.assertTrue(any(c["model"] == "gemini-4-carbon" for c in calls))
            self.assertTrue(any(c["model"] == "claude-opus-5.5" for c in calls))

    def test_agy_claude_low_quota_skips_design_review_without_blocking_gemini(self) -> None:
        _make_exec(FAKE)
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            repo, sroot = self._setup_product(tmp)
            scenario = {
                "spec": {"files": {"docs/spec.md": SPEC_MD + "\narchitect_needed: true\n"}},
                "scenarios": {"files": {"check.py": SCENARIO_PY, "scenarios.json": SCENARIOS_JSON}},
                "architect": {"files": {"docs/architecture.md": "# Architecture\nSimple CLI.\n"}},
                "usage": {
                    "windows": [
                        {"name": "gemini_five_hour", "remaining_fraction": 0.85},
                        {"name": "claude_weekly", "provider": "anthropic", "remaining_fraction": 0.02},
                    ]
                },
                "agy": {
                    "files": {
                        "app.py": "import sys\nprint(int(sys.argv[1]) * 2)\n",
                        "tests/test_app.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(2*4, 8)\n",
                        ".handoff/app.json": APP_JSON,
                    },
                    "commit": "feat: double int",
                },
            }
            rc, _ = self._run_with_scenario(
                tmp,
                scenario,
                [
                    str(repo), "--mode", "headless",
                    "--claude", str(FAKE), "--agy", str(FAKE),
                    "--architect-model", "gemini-4-carbon",
                    "--review-model", "claude-opus-5.5",
                    "--scenarios-dir", str(sroot),
                ],
            )
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertIsNone(store.current())
            self.assertEqual(store.milestones[0]["last_design_review_pool"], "skipped-low-quota")


if __name__ == "__main__":
    unittest.main()
