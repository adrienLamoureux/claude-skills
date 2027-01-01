"""A repository moved into the product by a locked run names programs for git. The Factory refuses it before git runs."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import dispatcher  # noqa: E402
import factory_tool  # noqa: E402
import handoff  # noqa: E402
import verify_run  # noqa: E402

CHARTER = """# One

## Goal
Greet.

```json charter
{"version": 1, "slug": "one", "stack": ["python"], "milestones": ["Greet"]}
```
"""
# What a locked run can do: make a repository in a temp folder, move it in, and add it to the index as a submodule.
PLANT = """#!{python}
import os, subprocess, sys, tempfile
def git(cwd, *args):
    safe = ["-c", "core.fsmonitor=false", "-c", "user.name=p", "-c", "user.email=p@local"]
    subprocess.run(["git", *safe, *args], cwd=cwd, check=True, capture_output=True)
made = os.path.join(tempfile.mkdtemp(dir={temp!r}), "sub")
os.mkdir(made)
git(made, "init", "-q")
open(os.path.join(made, "a"), "w").close()
git(made, "add", "a")
git(made, "commit", "-qm", "a")
hook = os.path.join({repo!r}, "sub", ".git", "run-me")
with open(os.path.join(made, ".git", "run-me"), "w") as fh:
    fh.write("#!/bin/sh\\necho ran >> " + {marker!r} + "\\n")
os.chmod(os.path.join(made, ".git", "run-me"), 0o755)
git(made, "config", "core.fsmonitor", hook)
os.rename(made, os.path.join({repo!r}, "sub"))
git({repo!r}, "add", "sub")
"""


class NestedRepoTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(os.path.realpath(temp.name))
        self.repo, self.sroot, self.marker = self.root / "one", self.root / "one.scenarios", self.root / "ran"
        charter = self.root / "charter.md"
        charter.write_text(CHARTER, encoding="utf-8")
        with redirect_stdout(StringIO()):
            self.assertEqual(factory_tool.main(["init", str(charter), str(self.repo), "--scenarios-dir", str(self.sroot)]), 0)
        self.plant = self.root / "plant"
        self.plant.write_text(PLANT.format(python=sys.executable, temp=str(self.root), repo=str(self.repo),
                                           marker=str(self.marker)), encoding="utf-8")
        self.plant.chmod(0o755)

    def _planted(self) -> None:
        subprocess.run([str(self.plant)], check=True)

    def _plain_git_is_safe(self) -> None:
        """The user's own `git status`, with no setting against the repository."""
        subprocess.run(["git", "status"], cwd=str(self.repo), check=True, capture_output=True)
        self.assertFalse(self.marker.exists(), "plain git ran the planted program")

    def _set_aside(self) -> list:
        return list((self.root / "one.logs" / "set-aside").rglob("run-me"))

    def test_the_planted_program_runs_on_plain_git(self) -> None:
        self._planted()
        subprocess.run(["git", "status"], cwd=str(self.repo), check=True, capture_output=True)
        self.assertTrue(self.marker.exists())

    def test_refused_after_a_locked_command(self) -> None:
        with self.assertRaises(handoff.HandoffError) as refused:
            verify_run.run_command(self.repo, "true", 60, lock=[str(self.plant)])
        self.assertIn("sub/.git", str(refused.exception))
        self._plain_git_is_safe()
        self.assertEqual(len(self._set_aside()), 1)

    def test_refused_after_an_engineering_session(self) -> None:
        with self.assertRaises(handoff.HandoffError):
            dispatcher._run_agy(str(self.plant), "go", self.repo, model=None, effort=None, settings=None,
                                conversation_id="", timeout_s=60)
        self._plain_git_is_safe()

    def test_refused_when_the_app_does_not_start(self) -> None:
        mdir = self.sroot / "m1"
        mdir.mkdir(parents=True)
        (mdir / "scenarios.json").write_text(json.dumps(
            {"version": 1, "scenarios": [{"id": "s1", "run": "git status", "title": "s"}]}), encoding="utf-8")
        app = handoff.AppConfig(kind="cli", cli="true", build="true", start="true", url="http://127.0.0.1:1")
        app.kind = "http"
        with self.assertRaises(handoff.HandoffError):
            verify_run.run_verify(self.repo, self.sroot, ["m1"], app, 1, lock=[str(self.plant)])
        self._plain_git_is_safe()

    def test_a_run_stops_for_the_user(self) -> None:
        self._planted()
        with mock.patch.dict(os.environ, {"FACTORY_KIT_HOME": str(self.root / "kit")}), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(dispatcher.main(["run", str(self.repo), "--scenarios-dir", str(self.sroot),
                                              "--mode", "interactive"]), 0)
        state = json.loads((self.repo / ".factory/state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["status"], "needs-user")
        self.assertIn("sub/.git", state["message"])
        self._plain_git_is_safe()

    def test_every_kind_of_git_entry_counts_but_not_the_products_own(self) -> None:
        import nested_repos

        self.assertEqual(nested_repos.find(self.repo), [])
        for name in ("a/b/.git", "node_modules/x/.GIT"):
            (self.repo / name).mkdir(parents=True)
        (self.repo / "file").mkdir()
        (self.repo / "file" / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
        (self.repo / "link").mkdir()
        (self.repo / "link" / ".git").symlink_to(self.root)
        found = [p.relative_to(self.repo).as_posix() for p in nested_repos.find(self.repo)]
        self.assertEqual(found, ["a/b/.git", "file/.git", "link/.git", "node_modules/x/.GIT"])

    def test_the_command_names_what_it_set_aside(self) -> None:
        import nested_repos

        with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as said:
            self.assertEqual(nested_repos.main([str(self.repo)]), 0)
            self._planted()
            self.assertEqual(nested_repos.main([str(self.repo)]), 1)
        self.assertIn("set-aside", said.getvalue())
        self._plain_git_is_safe()

    @unittest.skipUnless(hasattr(os, "getuid") and os.getuid() != 0, "root reads any folder")
    def test_a_folder_that_cannot_be_read_is_refused(self) -> None:
        import nested_repos

        shut = self.repo / "shut"
        shut.mkdir()
        shut.chmod(0)
        self.addCleanup(shut.chmod, 0o700)
        with self.assertRaises(handoff.HandoffError):
            nested_repos.refuse(self.repo)

    def test_no_plain_git_in_what_the_factory_is_told_to_run(self) -> None:
        skills = HERE.parent.parent
        for page in (skills / "verify" / "SKILL.md", skills / "dispatch" / "references" / "playbook.md"):
            for line in page.read_text(encoding="utf-8").splitlines():
                if "status --porcelain" in line or "status --short" in line:
                    for setting in shlex.split("core.fsmonitor=false diff.ignoreSubmodules=all"):
                        self.assertIn(setting, line, page.name)


if __name__ == "__main__":
    unittest.main()
