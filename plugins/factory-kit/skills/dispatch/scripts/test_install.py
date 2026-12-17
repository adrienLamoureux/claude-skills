"""Tests for install.py with a fake npm (no network).

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_install.py
"""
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

import gates  # noqa: E402
import install  # noqa: E402

FAKE_NPM = """#!{python}
import json, os, sys, time
log = os.environ["FAKE_NPM_LOG"]
with open(log, "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
mode = os.environ.get("FAKE_NPM_MODE", "ok")
if mode == "fail":
    print("line one")
    sys.stderr.write("boom\\n")
    sys.exit(3)
if mode == "hang":
    time.sleep(30)
if sys.argv[1] == "ci":
    os.makedirs("node_modules", exist_ok=True)
else:
    with open("package-lock.json", "w") as fh:
        fh.write('{"lock": 1}\\n')
"""


def make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    gates.git(repo, "init", "-q")
    (repo / ".gitignore").write_text("node_modules/\n")
    gates.git(repo, "add", "-A")
    gates.git(repo, *gates.GIT_ID, "commit", "-q", "-m", "init")
    return repo


class InstallCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = make_repo(self.root)
        self.log = self.root / "npm.log"
        npm = self.root / "fake-npm"
        npm.write_text(FAKE_NPM.replace("{python}", sys.executable))
        npm.chmod(0o755)
        env = {"FACTORY_NPM": str(npm), "FAKE_NPM_LOG": str(self.log)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("FAKE_NPM_MODE", None)

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    def commit(self, name: str, text: str) -> None:
        (self.repo / name).write_text(text)
        gates.git(self.repo, "add", "-A")
        gates.git(self.repo, *gates.GIT_ID, "commit", "-q", "-m", name)


class TestInstall(InstallCase):
    def test_no_lockfile_no_call(self):
        self.assertFalse(install.needs_install(self.repo))
        self.assertEqual(install.install(self.repo, 10), [])
        self.assertEqual(self.calls(), [])

    def test_ci_once_then_skipped(self):
        self.commit(install.LOCKFILE, '{"a": 1}\n')
        self.assertTrue(install.needs_install(self.repo))
        self.assertEqual(install.install(self.repo, 10), [])
        self.assertEqual(self.calls(), [["ci", "--ignore-scripts", "--no-audit", "--no-fund"]])
        self.assertTrue((self.repo / install.STAMP).is_file())
        self.assertFalse(install.needs_install(self.repo))
        self.assertEqual(install.install(self.repo, 10), [])
        self.assertEqual(len(self.calls()), 1)

    def test_lockfile_changed_runs_again(self):
        self.commit(install.LOCKFILE, '{"a": 1}\n')
        install.install(self.repo, 10)
        self.commit(install.LOCKFILE, '{"a": 2}\n')
        self.assertTrue(install.needs_install(self.repo))
        install.install(self.repo, 10)
        self.assertEqual(len(self.calls()), 2)

    def test_failure_reports_exit_code(self):
        self.commit(install.LOCKFILE, '{"a": 1}\n')
        os.environ["FAKE_NPM_MODE"] = "fail"
        lines = install.install(self.repo, 10)
        self.assertEqual(lines[0], "install: `npm ci` exited 3")
        self.assertIn("line one", lines)
        self.assertIn("boom", lines)
        self.assertFalse((self.repo / install.STAMP).exists())

    def test_timeout(self):
        self.commit(install.LOCKFILE, '{"a": 1}\n')
        os.environ["FAKE_NPM_MODE"] = "hang"
        lines = install.install(self.repo, 0.5)
        self.assertEqual(lines[0], "install: `npm ci` timed out after 0.5 s")

    def test_allow_scripts_opt_in(self):
        self.commit("package.json", "{}\n")
        self.commit(install.LOCKFILE, '{"a": 1}\n')
        self.assertEqual(install.install(self.repo, 10, allow_scripts=True), [])
        self.assertEqual(self.calls(), [["ci", "--no-audit", "--no-fund"]])

    def test_npm_missing(self):
        self.commit(install.LOCKFILE, '{"a": 1}\n')
        with mock.patch.dict(os.environ, {"FACTORY_NPM": ""}), \
                mock.patch("shutil.which", return_value=None):
            self.assertIsNone(install.npm_binary())
            self.assertEqual(install.install(self.repo, 10), ["install: npm not found"])


class TestLock(InstallCase):
    LOCK_ARGS = ["install", "--package-lock-only", "--ignore-scripts",
                 "--no-audit", "--no-fund"]

    def test_no_package_json(self):
        self.assertEqual(install.lock(self.repo, 10), [])
        self.assertEqual(self.calls(), [])

    def test_new_package_json_without_lock(self):
        self.commit("package.json", "{}\n")
        self.assertEqual(install.lock(self.repo, 10), [])
        self.assertEqual(self.calls(), [self.LOCK_ARGS])
        self.assertTrue((self.repo / install.LOCKFILE).is_file())

    def test_unchanged_package_json_skips(self):
        self.commit("package.json", "{}\n")
        self.commit(install.LOCKFILE, "{}\n")
        self.assertEqual(install.lock(self.repo, 10), [])
        self.assertEqual(self.calls(), [])

    def test_changed_package_json_runs(self):
        self.commit("package.json", "{}\n")
        self.commit(install.LOCKFILE, "{}\n")
        (self.repo / "package.json").write_text('{"a": 1}\n')
        self.assertEqual(install.lock(self.repo, 10), [])
        self.assertEqual(self.calls(), [self.LOCK_ARGS])

    def test_failure_label(self):
        self.commit("package.json", "{}\n")
        os.environ["FAKE_NPM_MODE"] = "fail"
        lines = install.lock(self.repo, 10)
        self.assertEqual(lines[0], "lock: `npm install` exited 3")


if __name__ == "__main__":
    unittest.main()
