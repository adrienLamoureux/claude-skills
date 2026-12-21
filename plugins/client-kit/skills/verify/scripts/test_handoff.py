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


if __name__ == "__main__":
    unittest.main()
