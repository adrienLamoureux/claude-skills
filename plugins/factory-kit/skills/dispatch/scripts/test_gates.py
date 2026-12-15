"""Tests for gates.py. Every git call runs in a temp repo, never in this one.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_gates.py
"""
from __future__ import annotations

import shlex
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gates  # noqa: E402

A_PY = "VALUE = 1\n"
TEST_PY = ("import sys\nsys.path.insert(0, '.')\nfrom pkg import a\n"
           "assert a.VALUE == 1, 'VALUE is %r' % a.VALUE\n")
TEST_CMD = shlex.join([sys.executable, "tests/test_a.py"])


def make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    gates.git(repo, "init", "-q")
    (repo / "pkg").mkdir()
    (repo / "tests").mkdir()
    (repo / "pkg" / "a.py").write_text(A_PY)
    (repo / "tests" / "test_a.py").write_text(TEST_PY)
    (repo / ".gitignore").write_text("ignored.log\n__pycache__/\n")
    gates.git(repo, "add", "-A")
    gates.git(repo, *gates.GIT_ID, "commit", "-q", "-m", "init")
    return repo


class GateCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = make_repo(self.root)

    def gate(self, owns=("pkg/*.py",), test=TEST_CMD, max_lines=50, timeout_s=20):
        return gates.run_gate(self.repo, list(owns), test, max_lines, timeout_s)


class TestRunGate(GateCase):
    def test_pass(self):
        (self.repo / "pkg" / "a.py").write_text(A_PY + "# note\n")
        res = self.gate()
        self.assertTrue(res.ok)
        self.assertEqual(res.lines, [])
        self.assertEqual(res.changed, ["pkg/a.py"])
        self.assertEqual(res.size, 1)

    def test_path_outside_owns(self):
        (self.repo / "other.txt").write_text("x\n")
        (self.repo / "pkg" / "a.py").write_text(A_PY + "# note\n")
        res = self.gate(owns=["pkg/a.py", "pkg/b.py"])
        self.assertFalse(res.ok)
        self.assertEqual(res.lines, ["owned paths: other.txt is outside pkg/a.py, pkg/b.py"])

    def test_size_tracked(self):
        (self.repo / "pkg" / "a.py").write_text(A_PY + "# x\n" * 10)
        res = self.gate(max_lines=9)
        self.assertEqual(res.size, 10)
        self.assertEqual(res.lines, ["size: 10 changed lines > 9"])
        self.assertTrue(self.gate(max_lines=10).ok)

    def test_size_untracked(self):
        (self.repo / "pkg" / "b.py").write_text("a = 1\nb = 2\nc = 3")  # no final newline
        (self.repo / "pkg" / "a.py").write_text("VALUE = 1\n# x\n")  # +1
        res = self.gate(max_lines=3)
        self.assertEqual(res.size, 4)
        self.assertEqual(res.lines, ["size: 4 changed lines > 3"])

    def test_size_counts_deletions_and_binary(self):
        (self.repo / "pkg" / "a.py").write_text("")  # -1
        (self.repo / "pkg" / "blob.bin").write_bytes(b"\0\1\2\3")  # untracked binary = 1
        self.assertEqual(gates.size(self.repo), 2)

    def test_failing_test_reports_exit_and_tail(self):
        (self.repo / "pkg" / "a.py").write_text("VALUE = 2\n")
        res = self.gate()
        self.assertFalse(res.ok)
        self.assertEqual(res.lines[0], f"test: `{TEST_CMD}` exited 1")
        self.assertIn("AssertionError: VALUE is 2", res.lines[-1])
        self.assertLessEqual(len(res.lines), 31)

    def test_long_output_keeps_last_30_lines(self):
        test = shlex.join([sys.executable, "-c",
                           "import sys\nfor i in range(100): print('line', i)\nsys.exit(3)"])
        res = self.gate(owns=["*"], test=test)
        self.assertEqual(res.lines[0], f"test: `{test}` exited 3")
        self.assertEqual(len(res.lines), 31)
        self.assertEqual(res.lines[1], "line 70")
        self.assertEqual(res.lines[-1], "line 99")

    def test_timeout(self):
        test = shlex.join([sys.executable, "-c", "import time; time.sleep(5)"])
        res = self.gate(test=test, timeout_s=1)
        self.assertFalse(res.ok)
        self.assertEqual(res.lines, [f"test: `{test}` timed out after 1 s"])

    def test_all_checks_run_and_lines_are_capped(self):
        for i in range(45):
            (self.repo / f"x{i}.txt").write_text("x\n")
        res = self.gate(max_lines=5, test=shlex.join([sys.executable, "-c", "raise SystemExit(1)"]))
        self.assertEqual(len(res.lines), 40)
        self.assertTrue(res.lines[0].startswith("owned paths: "))
        res = self.gate(owns=["x*.txt"], max_lines=5,
                        test=shlex.join([sys.executable, "-c", "raise SystemExit(1)"]))
        self.assertEqual(res.lines[0], "size: 45 changed lines > 5")
        self.assertTrue(res.lines[1].startswith("test: "))

    def test_missing_test_command_fails_cleanly(self):
        res = self.gate(test="no-such-command-xyz --flag")
        self.assertFalse(res.ok)
        self.assertIn("could not start", res.lines[0])
        self.assertFalse(self.gate(test="").ok)


class TestDiscardOutside(GateCase):
    def test_test_leftovers_are_discarded_and_not_committed(self):
        (self.repo / "pkg" / "a.py").write_text(A_PY + "# note\n")
        script = ("import pathlib; pathlib.Path('report.txt').write_text('r\\n');"
                  "pathlib.Path('out').mkdir(); pathlib.Path('out/x.txt').write_text('x\\n')")
        res = self.gate(test=shlex.join([sys.executable, "-c", script]))
        self.assertTrue(res.ok)
        self.assertEqual(res.changed, ["pkg/a.py"])  # the gate judged the tree before the test
        self.assertEqual(gates.changed(self.repo), ["out/x.txt", "pkg/a.py", "report.txt"])
        (self.repo / "ignored.log").write_text("keep\n")
        self.assertEqual(gates.discard_outside(self.repo, ["pkg/*.py"]),
                         ["out/x.txt", "report.txt"])
        self.assertFalse((self.repo / "report.txt").exists())
        self.assertFalse((self.repo / "out").exists())
        self.assertEqual((self.repo / "ignored.log").read_text(), "keep\n")
        gates.commit(self.repo, "t1", "Do it")
        files = gates.git(self.repo, "show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(files, ["pkg/a.py"])

    def test_tracked_file_outside_owns_is_restored(self):
        script = ("import pathlib; pathlib.Path('tests/test_a.py').write_text('# changed\\n');"
                  "pathlib.Path('pkg/a.py').write_text('VALUE = 1\\n# ok\\n')")
        res = self.gate(test=shlex.join([sys.executable, "-c", script]))
        self.assertTrue(res.ok)
        self.assertEqual(gates.discard_outside(self.repo, ["pkg/*.py"]), ["tests/test_a.py"])
        self.assertEqual((self.repo / "tests" / "test_a.py").read_text(), TEST_PY)
        self.assertEqual((self.repo / "pkg" / "a.py").read_text(), A_PY + "# ok\n")
        self.assertEqual(gates.changed(self.repo), ["pkg/a.py"])

    def test_nested_git_repo_outside_owns_is_removed(self):
        (self.repo / "pkg" / "a.py").write_text(A_PY + "# note\n")
        script = ("import subprocess; subprocess.run(['git', 'init', '-q', 'sub'], check=True)")
        res = self.gate(test=shlex.join([sys.executable, "-c", script]))
        self.assertTrue(res.ok)
        self.assertTrue((self.repo / "sub" / ".git").is_dir())
        self.assertEqual(gates.discard_outside(self.repo, ["pkg/*.py"]), ["sub/"])
        self.assertFalse((self.repo / "sub").exists())
        gates.commit(self.repo, "t2", "Do it")
        files = gates.git(self.repo, "show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(files, ["pkg/a.py"])

    def test_clean_tree_discards_nothing(self):
        self.assertEqual(gates.discard_outside(self.repo, ["pkg/*.py"]), [])


class TestChanged(GateCase):
    def test_rename_source_is_skipped(self):
        gates.git(self.repo, "mv", "pkg/a.py", "pkg/b.py")
        self.assertEqual(gates.changed(self.repo), ["pkg/b.py"])

    def test_clean_modified_untracked_deleted_ignored(self):
        self.assertEqual(gates.changed(self.repo), [])
        (self.repo / "pkg" / "a.py").write_text("VALUE = 5\n")
        (self.repo / "tests" / "test_a.py").unlink()
        (self.repo / "new dir").mkdir()
        (self.repo / "new dir" / "n.py").write_text("n = 1\n")
        (self.repo / "ignored.log").write_text("noise\n")
        self.assertEqual(gates.changed(self.repo),
                         ["new dir/n.py", "pkg/a.py", "tests/test_a.py"])


class TestCommit(GateCase):
    def test_commit_trailer_and_done_ids(self):
        self.assertEqual(gates.done_ids(self.repo), {})
        (self.repo / "pkg" / "a.py").write_text(A_PY + "# one\n")
        sha = gates.commit(self.repo, "one", "Do: the first thing")
        self.assertEqual(sha, gates.git(self.repo, "rev-parse", "HEAD").strip())
        body = gates.git(self.repo, "log", "-1", "--format=%B")
        self.assertIn("one: Do: the first thing", body)
        self.assertIn("Factory-Ticket: one", body)
        self.assertEqual(gates.git(self.repo, "log", "-1", "--format=%an <%ae>").strip(),
                         "factory-kit <factory-kit@localhost.invalid>")
        self.assertEqual(gates.changed(self.repo), [])
        (self.repo / "pkg" / "b.py").write_text("b = 1\n")
        sha2 = gates.commit(self.repo, "two", "Second")
        self.assertEqual(gates.done_ids(self.repo), {"one": sha, "two": sha2})

    def test_commit_with_no_change_is_empty_commit(self):
        sha = gates.commit(self.repo, "empty", "Nothing to do")
        self.assertEqual(gates.done_ids(self.repo), {"empty": sha})
        self.assertEqual(gates.git(self.repo, "show", "--stat", "--format=", "HEAD").strip(), "")

    def test_trailer_must_be_in_the_last_paragraph(self):
        gates.git(self.repo, *gates.GIT_ID, "commit", "-q", "--allow-empty",
                  "-m", "Factory-Ticket: fake", "-m", "body text")
        self.assertEqual(gates.done_ids(self.repo), {})

    def test_done_ids_on_repo_without_commits(self):
        empty = self.root / "empty"
        empty.mkdir()
        gates.git(empty, "init", "-q")
        self.assertEqual(gates.done_ids(empty), {})


class TestQuarantine(GateCase):
    def prepare(self) -> list[str]:
        (self.repo / "pkg" / "a.py").write_text("VALUE = 9\n")
        (self.repo / "pkg" / "new.py").write_text("new = 1\n")
        (self.repo / "tests" / "test_a.py").unlink()
        (self.repo / "ignored.log").write_text("keep me\n")
        return gates.changed(self.repo)

    def check_restored(self) -> None:
        self.assertEqual(gates.changed(self.repo), [])
        self.assertEqual((self.repo / "pkg" / "a.py").read_text(), A_PY)
        self.assertEqual((self.repo / "tests" / "test_a.py").read_text(), TEST_PY)
        self.assertFalse((self.repo / "pkg" / "new.py").exists())
        self.assertEqual((self.repo / "ignored.log").read_text(), "keep me\n")

    def test_quarantine_outside_repo(self):
        before = self.prepare()
        dest = self.root / "quarantine" / "001"
        got = gates.quarantine(self.repo, dest)
        self.assertEqual(got, before)
        self.assertEqual(before, ["pkg/a.py", "pkg/new.py", "tests/test_a.py"])
        self.assertEqual((dest / "pkg" / "a.py").read_text(), "VALUE = 9\n")
        self.assertEqual((dest / "pkg" / "new.py").read_text(), "new = 1\n")
        self.assertFalse((dest / "tests" / "test_a.py").exists())
        self.assertFalse((dest / "ignored.log").exists())
        self.check_restored()

    def test_quarantine_inside_repo_survives_clean(self):
        self.prepare()
        dest = self.repo / ".factory" / "quarantine" / "t-r1-gate"
        gates.quarantine(self.repo, dest)
        self.assertEqual((dest / "pkg" / "new.py").read_text(), "new = 1\n")
        self.assertEqual((dest / "pkg" / "a.py").read_text(), "VALUE = 9\n")
        self.assertFalse((self.repo / "pkg" / "new.py").exists())

    def test_quarantine_clean_tree_is_a_noop(self):
        self.assertEqual(gates.quarantine(self.repo, self.root / "q"), [])
        self.check_restored_clean()

    def check_restored_clean(self) -> None:
        self.assertEqual(gates.changed(self.repo), [])


class TestToplevel(GateCase):
    def test_toplevel(self):
        self.assertEqual(gates.toplevel(self.repo), self.repo)
        self.assertEqual(gates.toplevel(self.repo / "pkg"), self.repo)

    def test_not_a_repo(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(gates.toplevel(plain))
        self.assertIsNone(gates.toplevel(self.root / "missing"))

    def test_git_error(self):
        with self.assertRaises(gates.GateError):
            gates.git(self.repo, "no-such-subcommand")
        plain = self.root / "plain2"
        plain.mkdir()
        with self.assertRaises(gates.GateError):
            gates.changed(plain)


if __name__ == "__main__":
    unittest.main()
