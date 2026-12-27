#!/usr/bin/env python3
"""`plan_tool.py quality` and `campaign_tool.py quality` in a temporary repository (no model calls).

    python3 -I plugins/dev-kit/skills/plan/scripts/test_quality.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGINS = Path(__file__).resolve().parents[4]
PLAN_TOOL = PLUGINS / "dev-kit" / "skills" / "plan" / "scripts" / "plan_tool.py"
CAMPAIGN_TOOL = PLUGINS / "campaign-kit" / "skills" / "campaign" / "scripts" / "campaign_tool.py"
MANIFEST = {"slices": [{"id": "app", "owns": ["app/**"]}, {"id": "rules", "owns": [".quality.json"]}]}
BRIEF = "```json brief-manifest\n{}\n```\n"
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@localhost", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@localhost"}


def function(name: str, lines: int) -> str:
    return f"def {name}():\n" + "".join(f"    v{at} = {at % 9}\n" for at in range(lines - 1))


class QualityTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name).resolve()
        self.env = dict(os.environ, **GIT_ENV)
        self.run_dir = self.repo / ".dev-kit" / "t"
        self.write("app/old.py", function("old", 60))
        self.git("init", "-q")
        self.git("add", "app")
        self.git("commit", "-q", "-m", "base")
        self.write(".dev-kit/t/plan.md", f"```json plan-manifest\n{json.dumps(MANIFEST)}\n```\n")

    def write(self, path: str, text: str) -> None:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True)

    def tool(self, script: Path, *args: str) -> tuple:
        done = subprocess.run([sys.executable, "-I", str(script), *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.stderr, "")
        return done.returncode, json.loads(done.stdout)

    def plan(self, command: str) -> tuple:
        return self.tool(PLAN_TOOL, command, str(self.run_dir / "plan.md"), str(self.run_dir))

    def test_new_function_blocks_with_its_slice_and_old_one_passes(self) -> None:
        self.plan("baseline")
        code, result = self.plan("quality")
        self.assertEqual((code, result["ok"], result["blocking"]), (0, True, []))
        self.write("app/new.py", function("new", 60))
        self.write("loose.py", function("loose", 60))
        code, result = self.plan("quality")
        self.assertEqual(code, 1)
        found = [(row["slice"], row["key"]) for row in result["blocking"]]
        self.assertEqual(found, [("app", "function-length:app/new.py:new"),
                                 ("", "function-length:loose.py:loose")])

    def test_dirty_files_the_run_folder_and_a_planned_policy_are_left_out(self) -> None:
        self.write("app/dirty.py", function("dirty", 60))
        self.plan("baseline")
        self.write(".dev-kit/t/draft.py", function("draft", 60))
        self.write(".quality.json", '{"version": 1}\n')
        code, result = self.plan("quality")
        self.assertEqual((code, result["blocking"]), (0, []))

    def test_no_baseline_is_an_error(self) -> None:
        code, result = self.plan("quality")
        self.assertEqual((code, result["ok"]), (1, False))

    def test_campaign_judges_from_the_commit_of_its_approval(self) -> None:
        folder = self.repo / ".campaign-kit" / "c"
        self.write(".campaign-kit/c/brief.md", BRIEF)
        self.tool(CAMPAIGN_TOOL, "approve", str(folder), "brief")
        base = (folder / "base.txt").read_text().strip()
        self.write("app/new.py", function("new", 60))
        self.git("add", "app")
        self.git("commit", "-q", "-m", "over the limit")
        self.tool(CAMPAIGN_TOOL, "approve", str(folder), "brief")  # a second approval keeps the base
        code, result = self.tool(CAMPAIGN_TOOL, "quality", str(folder))
        self.assertEqual((code, result["base"]), (1, base))
        self.assertEqual([row["key"] for row in result["blocking"]], ["function-length:app/new.py:new"])
        (folder / "base.txt").unlink()  # without it HEAD, which holds the function already
        code, result = self.tool(CAMPAIGN_TOOL, "quality", str(folder))
        self.assertEqual((code, result["blocking"]), (0, []))


if __name__ == "__main__":
    unittest.main()
