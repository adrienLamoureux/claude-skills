"""Unit tests for handoff.py."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import handoff  # noqa: E402

SAMPLE_CHARTER = """# Demo App

## Goal
Count words in files.

```json charter
{"version": 1, "slug": "demo-app", "stack": ["python"], "milestones": ["Count words from CLI", "Count lines from CLI"]}
```
"""


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@local"], cwd=str(path), check=True, capture_output=True)


def _commit_all(path: Path, msg: str = "init") -> None:
    subprocess.run(["git", "add", "-A"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=str(path), check=True, capture_output=True)


class HandoffTests(unittest.TestCase):
    def test_parse_charter_and_stack_validation(self) -> None:
        ch = handoff.parse_charter_text(SAMPLE_CHARTER)
        self.assertEqual(ch.slug, "demo-app")
        self.assertEqual(ch.milestones[0], ("m1", "Count words from CLI"))
        bad = SAMPLE_CHARTER.replace('["python"]', '["react"]')
        with self.assertRaises(handoff.HandoffError):
            handoff.parse_charter_text(bad)

    def test_extract_requirements(self) -> None:
        spec = "# Spec\n\n## R1: Word count\n- **R2**: Empty input\n- R3: Missing file\n- R1 duplicate\n"
        self.assertEqual(handoff.extract_requirements(spec), ["R1", "R2", "R3"])

    def test_tamper_detects_spec_test_and_agent_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            _init_repo(repo)
            (repo / "docs").mkdir(parents=True)
            (repo / "docs/charter.md").write_text(SAMPLE_CHARTER, encoding="utf-8")
            (repo / "docs/spec.md").write_text("# Spec\n- **R1**: works\n", encoding="utf-8")
            (repo / "tests").mkdir()
            (repo / "tests/test_app.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
            _commit_all(repo)

            base = handoff.snapshot_baseline(repo)
            self.assertEqual(handoff.check_tamper(repo, base), [])

            (repo / "docs/spec.md").write_text("# Spec tampered\n", encoding="utf-8")
            (repo / "tests/test_app.py").unlink()
            (repo / ".claude").mkdir()
            (repo / ".claude/settings.json").write_text("{}", encoding="utf-8")
            found = handoff.check_tamper(repo, base)
            self.assertTrue(any("docs/spec.md" in x for x in found))
            self.assertTrue(any("tests/test_app.py" in x for x in found))
            self.assertTrue(any(".claude/settings.json" in x for x in found))

    def test_validate_app_blocks_deploy_and_auto_yes(self) -> None:
        ok = handoff.validate_app_data(
            {"kind": "http", "build": "npm run build", "start": "npm start", "url": "http://127.0.0.1:4173", "suite": "npm test"}
        )
        self.assertEqual(ok.kind, "http")
        for bad in (
            {"kind": "cli", "cli": "cdk deploy"},
            {"kind": "cli", "cli": "python3 app.py", "suite": "npx -y pytest"},
            {"kind": "http", "start": "npm start", "url": "https://example.com:443"},
            {"kind": "cli", "cli": "aws s3 ls"},
        ):
            with self.assertRaises(handoff.HandoffError):
                handoff.validate_app_data(bad)

    def test_milestone_store_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            _init_repo(repo)
            (repo / "docs").mkdir(parents=True)
            (repo / "docs/charter.md").write_text(SAMPLE_CHARTER, encoding="utf-8")
            _commit_all(repo)
            store = handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER), max_rounds=2)
            self.assertEqual(store.current()["id"], "m1")
            store.prepare_handoff(["R1"], {"head": "abc", "files": {}, "protected": {}})
            self.assertTrue((handoff.handoff_dir(repo) / "brief.md").is_file())
            store.reject("# Verdict\nfailed")
            self.assertEqual(store.current()["state"], "rejected")
            self.assertEqual(store.current()["round"], 2)
            store.reject("# Verdict\nfailed again")
            self.assertEqual(store.current()["state"], "needs-user")
            store.reopen()
            store.accept("looks good")
            self.assertEqual(store.current()["id"], "m2")
            self.assertEqual(store.done_ids(), ["m1"])

    def test_hostile_handoff_symlinks_and_pipes_rejected(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / "victim.txt"
            victim.write_text("KEEP\n", encoding="utf-8")
            hd = root / ".handoff"
            hd.mkdir()
            # Planted symlink at app.json must be refused
            app_link = hd / "app.json"
            os.symlink(victim, app_link)
            with self.assertRaises(handoff.HandoffError):
                handoff.validate_app(app_link)
            app_link.unlink()
            # Planted FIFO pipe at app.json must be refused without blocking
            os.mkfifo(app_link)
            with self.assertRaises(handoff.HandoffError):
                handoff.validate_app(app_link)
            app_link.unlink()
            # Planted predictable .tmp symlink must not be followed by atomic_write_json
            os.symlink(victim, hd / "milestone.json.tmp")
            handoff.atomic_write_json(hd / "milestone.json", {"version": 1})
            self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP\n")

    def test_migrate_from_factory_kit_preserves_done_milestones(self) -> None:
        import client_tool

        charter = """# Whisk Next

```json charter
{"version": 1, "slug": "whisk-next", "stack": ["python"], "milestones": ["M1", "M2", "M3"]}
```
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "whisk-next"
            sroot = root / "whisk-next.scenarios"
            _init_repo(repo)
            (repo / "docs").mkdir()
            (repo / "docs/charter.md").write_text(charter, encoding="utf-8")
            (repo / ".factory").mkdir()
            legacy = {
                "version": 1,
                "milestones": [
                    {"id": "m1", "outcome": "M1", "state": "done"},
                    {"id": "m2", "outcome": "M2", "state": "done"},
                    {"id": "m3", "outcome": "M3", "state": "plan"},
                ],
            }
            legacy_file = repo / ".factory/milestones.json"
            legacy_text = json.dumps(legacy, indent=2) + "\n"
            legacy_file.write_text(legacy_text, encoding="utf-8")
            _commit_all(repo)

            rc = client_tool.main(["migrate", str(repo), "--scenarios-dir", str(sroot)])
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertEqual(store.done_ids(), ["m1", "m2"])
            self.assertEqual(store.current()["id"], "m3")
            self.assertEqual(store.current()["state"], "spec")
            self.assertEqual(legacy_file.read_text(encoding="utf-8"), legacy_text)

    def test_deterministic_architect_triggers(self) -> None:
        self.assertTrue(handoff.extract_architect_needed("# Spec\n- **architect_needed**: true\n- **R1**: ok\n"))
        self.assertFalse(handoff.extract_architect_needed("# Spec\n- **architect_needed**: false\n- **R1**: ok\n"))
        self.assertTrue(handoff.should_run_architect({"id": "m1", "round": 1, "architect_needed": False}, 0))
        self.assertFalse(handoff.should_run_architect({"id": "m2", "round": 1, "architect_needed": False}, 1))
        self.assertTrue(handoff.should_run_architect({"id": "m2", "round": 1, "architect_needed": True}, 1))
        self.assertTrue(handoff.should_run_architect({"id": "m2", "round": 2, "architect_needed": False}, 1))
        self.assertTrue(handoff.should_run_architect({"id": "m4", "round": 1, "architect_needed": False}, 3))

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            _init_repo(repo)
            (repo / "docs").mkdir()
            (repo / "docs/charter.md").write_text(SAMPLE_CHARTER, encoding="utf-8")
            _commit_all(repo)
            store = handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER))
            store.prepare_handoff(["R1"], {"head": "a", "files": {}, "protected": {}}, enable_architect=True)
            self.assertEqual(store.current()["state"], "architect")
            store.mark_architecture_ready()
            self.assertEqual(store.current()["state"], "design-review")
            store.mark_design_reviewed({"head": "b", "files": {}, "protected": {}}, "APPROVED")
            self.assertEqual(store.current()["state"], "ready-for-shop")
            self.assertTrue((handoff.handoff_dir(repo) / handoff.DESIGN_REVIEW_FILE).is_file())


if __name__ == "__main__":
    unittest.main()
