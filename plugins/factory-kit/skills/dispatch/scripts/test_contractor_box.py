"""Zero-token tests for contractor_box.py: temporary repositories and stand-in programs, never the real vibe."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import contractor_box as cb, proof_run  # noqa: E402
from handoff import HandoffError, git  # noqa: E402


def _put(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _sums(**files: str) -> dict:
    """`applying` as vibe-orders records it: {path: sha256 of the bytes to be written}."""
    return {rel: hashlib.sha256(text.encode("utf-8")).hexdigest() for rel, text in files.items()}


class _Repo(unittest.TestCase):
    tmp_root = None

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="factory-box-", dir=self.tmp_root)
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        self.repo = self.root / "prod"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "user.email", "t@example.invalid")
        self.box = cb.box_for(self.repo)

    def commit(self, **files: str) -> None:
        for rel, text in files.items():
            _put(self.repo / rel, text)
        git(self.repo, "add", "-A", "-f")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "start")


class CopyTests(_Repo):
    def test_copy_holds_tracked_regular_files_only(self) -> None:
        _put(self.repo / "run.sh").chmod(0o755)
        os.symlink("src/a.py", self.repo / "link")
        self.commit(**{"src/a.py": "a\n", "lib/b.py": "b\n", "CLAUDE.md": "c\n", ".claude/s.json": "{}", "web/.Vibe/x": "x\n"})
        (self.repo / "lib").rename(self.root / "outside")
        os.symlink(self.root / "outside", self.repo / "lib")
        _put(self.repo / "untracked.txt")
        _put(self.box.copy / "stale.txt")
        before = cb.fresh_copy(self.repo, self.box.copy)
        self.assertEqual(sorted(before), ["lib/b.py", "run.sh", "src/a.py"])  # as committed, whatever the disk has
        self.assertEqual(sorted(p.name for p in self.box.copy.rglob("*") if not p.is_dir()), ["a.py", "b.py", "run.sh"])
        self.assertFalse((self.box.copy / "lib").is_symlink())
        self.assertTrue(os.access(self.box.copy / "run.sh", os.X_OK))
        self.assertEqual(cb.unwritable(self.repo, ["lib/b.py", "src/a.py"]), ["lib/b.py"])  # reached through a link

    def test_collect_takes_new_and_changed_files(self) -> None:
        self.commit(**{"a.py": "a\n", "big.txt": "b" * (cb.MAX_FILE_BYTES + 5)})
        before = cb.fresh_copy(self.repo, self.box.copy)
        self.assertEqual(cb.collect(self.box.copy, before), ({}, []))
        _put(self.box.copy / "a.py", "changed\n")
        _put(self.box.copy / "new/n.sh", "n\n").chmod(0o755)
        self.assertEqual(cb.collect(self.box.copy, before), ({"a.py": (b"changed\n", False), "new/n.sh": (b"n\n", True)}, []))

    def test_collect_reports_every_breach_of_rule_one(self) -> None:
        self.commit(**{"gone.py": "g\n", "big.txt": "small\n"})
        before = cb.fresh_copy(self.repo, self.box.copy)
        copy = self.box.copy
        (copy / "gone.py").unlink()
        _put(copy / "big.txt", "b" * (cb.MAX_FILE_BYTES + 1))
        _put(copy / "nul.bin", "a\0b")
        _put(copy / "sub/.GIT/config")
        _put(copy / "bad\nname")
        os.symlink("/etc/hosts", copy / "link")
        os.symlink("/etc", copy / "dirlink")
        os.mkfifo(copy / "pipe")
        os.link(_put(self.root / "secret"), copy / "hard")
        changes, problems = cb.collect(copy, before)
        self.assertEqual(changes, {})
        self.assertEqual(sorted(problems), sorted([
            "gone.py: deleted", "big.txt: over 256 KB", "nul.bin: holds a NUL byte", "sub/.GIT: a nested .git",
            "'bad\\nname': a name with a control character or bytes that are not UTF-8",
            "link: a link", "dirlink: a link", "pipe: a pipe, socket or device", "hard: a hard link",
        ]))
        self.assertTrue(cb._bad_name("caf\udce9"))

    def test_collect_reports_a_file_replaced_by_a_folder(self) -> None:
        self.commit(**{"a.py": "a\n"})
        before = cb.fresh_copy(self.repo, self.box.copy)
        (self.box.copy / "a.py").unlink()
        _put(self.box.copy / "a.py/x")
        self.assertEqual(cb.collect(self.box.copy, before), ({}, ["a.py: a file was replaced by a folder"]))

    def test_collect_limits_count_and_size(self) -> None:
        for i in range(cb.MAX_CHANGED_FILES + 1):
            _put(self.box.copy / f"f{i:02}")
        changes, problems = cb.collect(self.box.copy, {})
        self.assertEqual((len(changes), problems), (40, ["41 files changed, over the limit of 40"]))
        cb._remove(self.box.copy)
        for i in range(5):
            _put(self.box.copy / f"f{i}", "x" * 250_000)
        self.assertEqual(cb.collect(self.box.copy, {})[1], ["the changed files are over 1024 KB together"])

    def test_ignored_names_what_git_ignores(self) -> None:
        self.commit(**{".gitignore": "*.log\nout/\n", "kept.log": "tracked\n"})
        self.assertEqual(cb.ignored(self.repo, ["a.log", "kept.log", "out/x", "a.py"]), ["a.log", "out/x"])
        self.assertEqual(cb.ignored(self.repo, []), [])

    def test_clean_removes_the_three_folders(self) -> None:
        self.assertEqual(self.box.root, self.root / "prod.logs" / "contractor")
        for folder in (self.box.copy, self.box.out, self.box.proof):
            _put(folder / "locked/f")
            (folder / "locked").chmod(0o500)
        _put(self.box.prompt)
        cb.clean(self.box)
        self.assertEqual(os.listdir(self.box.root), ["prompt.md"])


class CommitTests(_Repo):
    def test_apply_commits_only_those_paths_as_the_contractor(self) -> None:
        self.commit(**{"a.py": "a\n"})
        changes = {"a.py": (b"new\n", False), "bin/[x]": (b"#!\n", True)}
        sha = cb.apply_and_commit(self.repo, changes, "Parse\nit", ["Factory-Order: m1/r1/b1/01-x"])
        shown = git(self.repo, "log", "-1", "--format=%H|%an <%ae>|%cn|%B", "--name-only").stdout
        self.assertTrue(shown.startswith(f"{sha}|factory-kit contractor <contractor@factory-kit.local>|factory-kit contractor|Parse it\n\n"))
        self.assertIn("\nFactory-Order: m1/r1/b1/01-x\n", shown)
        self.assertEqual(shown.split()[-2:], ["a.py", "bin/[x]"])
        self.assertTrue(os.access(self.repo / "bin/[x]", os.X_OK))

    def test_apply_refuses_links_and_uncommitted_work(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        os.symlink(outside, self.repo / "lib")
        self.commit(**{"a.py": "a\n"})
        for rel in ("lib/b.py", "lib", "../up", "/abs", ".git/config", "CLAUDE.md"):
            with self.assertRaises(HandoffError, msg=rel):
                cb.apply_and_commit(self.repo, {"ok.py": (b"o", False), rel: (b"x", False)}, "s", [])
        _put(self.repo / "a.py", "my work\n")
        with self.assertRaises(HandoffError):
            cb.apply_and_commit(self.repo, {"a.py": (b"x", False)}, "s", [])
        self.assertEqual((os.listdir(outside), (self.repo / "ok.py").exists()), ([], False))
        self.assertEqual((self.repo / "a.py").read_text(), "my work\n")

    def test_recover_finds_the_commit_by_its_exact_marker(self) -> None:
        self.commit(**{"a.py": "a\n"})
        since = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        sha = cb.apply_and_commit(self.repo, {"a.py": (b"b\n", False)}, "s", ["Factory-Order: m1/r1/b1/01-xy"])
        self.assertEqual(cb.recover(self.repo, "m1/r1/b1/01-xy", since, _sums(**{"a.py": "b\n"})), sha)
        self.assertEqual(cb.recover(self.repo, "m1/r1/b1/01-x", since, {}), "")
        self.assertEqual(cb.recover(self.repo, "m1/r1/b1/01-xy", sha, {}), "")

    def test_recover_undoes_a_half_written_apply_and_nothing_else(self) -> None:
        self.commit(**{"a.py": "a\n", "other.py": "o\n"})
        for rel in ("a.py", "new/n.py", "other.py", "user.txt", ".a.py-notes.tmp", ".a.py-20261224.tmp"):
            _put(self.repo / rel, "half\n")
        git(self.repo, "add", "a.py", "new/n.py")
        _put(self.repo / f"new/{cb.TEMP_PREFIX}ab_d1234.tmp")
        _put(self.repo / f"{cb.TEMP_PREFIX}zzzz9999.tmp")
        applying = _sums(**{"a.py": "half\n", "new/n.py": "half\n", "never.py": "half\n"})
        self.assertEqual(cb.recover(self.repo, "m1/r1/b1/01-x", "", applying), "")
        status = git(self.repo, "status", "--porcelain", "--untracked-files=all").stdout
        self.assertEqual(sorted(status.splitlines()),
                         [" M other.py", "?? .a.py-20261224.tmp", "?? .a.py-notes.tmp", "?? user.txt"])
        self.assertEqual((self.repo / "a.py").read_text(), "a\n")


class RecoverEditTests(_Repo):
    def _refused(self, applying: dict, *named: str) -> None:
        """recover raises, names exactly these files, and leaves the files and the index as they were."""
        def state() -> tuple:
            files = {p.relative_to(self.repo).as_posix(): os.readlink(p) if p.is_symlink() else p.read_bytes()
                     for p in self.repo.rglob("*") if ".git" not in p.parts and (p.is_symlink() or p.is_file())}
            return files, git(self.repo, "ls-files", "-s").stdout

        was = state()
        with self.assertRaises(HandoffError) as caught:
            cb.recover(self.repo, "m1/r1/b1/01-x", "", applying)
        self.assertEqual(str(caught.exception).split(": ", 1)[1], ", ".join(named))
        self.assertEqual(state(), was)

    def test_the_users_work_survives_a_refused_apply(self) -> None:
        self.commit(**{"a.py": "a\n"})
        _put(self.repo / "a.py", "my edit\n")
        _put(self.repo / "new.py", "my file\n")
        with self.assertRaises(HandoffError):
            cb.apply_and_commit(self.repo, {"a.py": (b"theirs\n", False), "new.py": (b"theirs\n", False)}, "s", [])
        self._refused(_sums(**{"a.py": "theirs\n", "new.py": "theirs\n"}), "a.py", "new.py")

    def test_one_edit_among_ours_changes_nothing(self) -> None:
        self.commit(**{"a.py": "a\n", "b.py": "b\n"})
        _put(self.repo / "a.py", "ours\n")
        _put(self.repo / "new.py", "ours\n")
        git(self.repo, "add", "new.py")
        _put(self.repo / ".a.py-zzzz9999.tmp")
        applying = _sums(**{"a.py": "ours\n", "b.py": "ours\n", "new.py": "ours\n"})
        _put(self.repo / "b.py", "my edit\n")
        self._refused(applying, "b.py")
        (self.repo / "b.py").unlink()
        self._refused(applying, "b.py")
        os.symlink("a.py", self.repo / "b.py")  # the content behind the link is ours, the link is not
        self._refused(applying, "b.py")

    def test_an_edit_that_is_only_staged_changes_nothing(self) -> None:
        self.commit(**{"a.py": "a\n"})
        for on_disk in ("a\n", "ours\n"):
            _put(self.repo / "a.py", "my staged edit\n")
            git(self.repo, "add", "a.py")
            _put(self.repo / "a.py", on_disk)
            self._refused(_sums(**{"a.py": "ours\n"}), "a.py")

    def test_our_bytes_are_undone_when_git_converts_line_endings(self) -> None:
        self.commit(**{".gitattributes": "*.py text\n", "a.py": "a\n"})
        (self.repo / "a.py").write_bytes(b"ours\r\n")
        git(self.repo, "add", "a.py")
        self.assertEqual(cb.recover(self.repo, "m1/r1/b1/01-x", "", _sums(**{"a.py": "ours\r\n"})), "")
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, "")


MINE = "my secret\n"
NFC, NFD = "r\u00e9glages.json", "re\u0301glages.json"
LOOK_ALIKES = (  # (a file of the user's that git ignores, a name the contractor hands back for it)
    ("lib/secrets.json", "lib/\u017fecrets.json"),  # long s
    ("lib/secrets.json", "lib/Secrets.json"),
    ("lib/config.json", "lib/con\ufb01g.json"),  # the fi ligature
    (f"lib/{NFC}", f"lib/{NFD}"),
    ("lib/secrets.json", "Lib/secrets.json"),
)


class SomebodyElsesFileTests(_Repo):
    """No name the contractor chooses may overwrite or delete what git could not give back."""

    def setUp(self) -> None:
        super().setUp()
        git(self.repo, "config", "core.ignorecase", "false")  # git then takes a name as written
        self.commit(**{"lib/a.py": "a\n"})

    def ignore(self, rel: str, text: str = MINE) -> Path:
        _put(self.repo / ".git/info/exclude", rel + "\n")
        return _put(self.repo / rel, text)

    def folded(self, theirs: str) -> None:
        if not os.path.lexists(self.repo / theirs):
            self.skipTest(f"this filesystem keeps {theirs!r} apart from the user's name")

    def applied(self, changes: dict) -> None:
        """Apply, and undo as vibe-orders does when the apply fails."""
        applying = {rel: hashlib.sha256(data).hexdigest() for rel, (data, _) in changes.items()}
        with self.assertRaises(cb.WriteStopped) as caught:
            cb.apply_and_commit(self.repo, changes, "s", [])
        for rel in caught.exception.unwritten:
            del applying[rel]
        self.assertEqual(cb.recover(self.repo, "m1/r1/b1/01-x", "", applying), "")

    def test_no_look_alike_of_an_ignored_file_is_written(self) -> None:
        for mine, theirs in LOOK_ALIKES:
            with self.subTest(theirs=theirs):
                path = self.ignore(mine)
                self.folded(theirs)
                self.assertEqual(cb.taken(self.repo, [theirs]), [theirs])
                for data in (b"theirs\n", MINE.encode()):
                    self.applied({theirs: (data, False), "lib/new.py": (b"n\n", False)})
                    self.assertEqual(path.read_text(), MINE)
                    self.assertIn(path.name, os.listdir(path.parent))
                self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all").stdout, "")
                path.unlink()

    def test_no_look_alike_of_a_tracked_file_is_written(self) -> None:
        self.commit(**{"src/AGENTS.md": "rules\n", "src/settings.py": "s\n"})
        for theirs in ("src/agent\u017f.md", "src/\u017fettings.py"):
            with self.subTest(theirs=theirs):
                self.folded(theirs)
                self.assertEqual(cb.taken(self.repo, [theirs]), [theirs])
                self.applied({theirs: (b"theirs\n", False)})
                self.assertEqual(git(self.repo, "status", "--porcelain").stdout, "")
                self.assertEqual((self.repo / "src/AGENTS.md").read_text(), "rules\n")
                self.assertEqual((self.repo / "src/settings.py").read_text(), "s\n")

    def test_what_is_nobodys_is_not_taken(self) -> None:
        self.ignore("private/key")
        free = ["lib/a.py", "lib/new.py", "new/deeper/n.py", "private/new.py", "private/key/under-a-file"]
        self.assertEqual(cb.taken(self.repo, free), [])
        self.assertEqual(cb.taken(self.repo, ["private/key", "private"]), ["private", "private/key"])

    def test_recover_never_deletes_an_ignored_file_even_with_the_same_bytes(self) -> None:
        """As after a crash before the write: `applying` names a path where the user has a file."""
        for mine, named in (("lib/secrets.json", "lib/secrets.json"), *LOOK_ALIKES[:2]):
            with self.subTest(named=named):
                path = self.ignore(mine)
                self.folded(named)
                with self.assertRaisesRegex(HandoffError, "changed by someone else"):
                    cb.recover(self.repo, "m1/r1/b1/01-x", "", _sums(**{named: MINE}))
                self.assertEqual(path.read_text(), MINE)

    def test_recover_never_deletes_a_file_under_another_spelling(self) -> None:
        path = _put(self.repo / "lib/notes.txt", MINE)  # not ignored: made after the crash
        self.folded("lib/Notes.txt")
        with self.assertRaises(HandoffError):
            cb.recover(self.repo, "m1/r1/b1/01-x", "", _sums(**{"lib/Notes.txt": MINE}))
        self.assertEqual(path.read_text(), MINE)


class NotAsCommittedTests(_Repo):
    """`git status` can call a file clean that does not hold what is committed. Nothing is read from such a file, and it
    is not written over."""

    STORED = "A = 1\n"
    MINE = "A = 1\nKEY = my local secret\n"

    def setUp(self) -> None:
        super().setUp()
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "xdg"), "GIT_CONFIG_GLOBAL": os.devnull})
        env.start()
        self.addCleanup(env.stop)

    def keep(self, rel: str, data: str) -> None:
        """The user's own content, staged long enough ago that git trusts the file's times and does not read it again."""
        path = _put(self.repo / rel, data)
        past = time.time() - 60
        os.utime(path, (past, past))
        git(self.repo, "add", "-u")

    def hidden_by_a_filter(self, attributes: str) -> str:
        """A secret a clean filter keeps out of git; then the attribute is taken away and `git status` stays clean."""
        rel = f"{Path(attributes).parent.name}-conf/settings.py"
        git(self.repo, "config", "filter.strip.clean", "sed '/^KEY =/d'")
        git(self.repo, "config", "filter.strip.smudge", "sed 's/^A = 1$/A = smudged/'")
        _put(self.repo / attributes, f"{rel} filter=strip\n")
        self.commit(**{rel: self.STORED, "plain.py": "p\n"})
        self.keep(rel, self.MINE)
        (self.repo / attributes).unlink()
        if attributes == ".gitattributes":
            git(self.repo, "commit", "-q", "-am", "no more filter")
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, "")
        return rel

    def nothing_of_mine(self, rel: str) -> None:
        cb.fresh_copy(self.repo, self.box.copy)
        self.assertEqual((self.box.copy / rel).read_text(), self.STORED)  # never smudged either
        for path in self.box.copy.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"KEY", path.read_bytes(), path)
        check = f"print(open({rel!r}).read()); raise SystemExit(1)"
        with mock.patch.object(cb, "proof_lock", return_value=[]):
            ok, lines = proof_run.prove(self.box, self.repo, self.root / "prod.scenarios", {},
                                 f"{shlex.quote(sys.executable)} -c {shlex.quote(check)}")
        self.assertFalse(ok)
        self.assertNotIn("KEY", "\n".join(lines))
        self.assertEqual(cb.unwritable(self.repo, [rel, "plain.py", "new.py"]), [rel])
        with self.assertRaisesRegex(cb.WriteStopped, "byte for byte"):
            cb.apply_and_commit(self.repo, {rel: (b"theirs\n", False), "plain.py": (b"new\n", False)}, "s", [])
        self.assertEqual(((self.repo / rel).read_text(), (self.repo / "plain.py").read_text()), (self.MINE, "p\n"))

    def test_a_filter_removed_by_a_later_commit_hides_nothing(self) -> None:
        self.nothing_of_mine(self.hidden_by_a_filter(".gitattributes"))

    def test_a_filter_removed_from_info_attributes_hides_nothing(self) -> None:
        self.nothing_of_mine(self.hidden_by_a_filter(".git/info/attributes"))

    def test_marked_files_line_endings_and_ident(self) -> None:
        self.commit(**{".gitattributes": "crlf.py text eol=crlf\nid.py ident\n", "same.py": "s\n", "edit.py": "e\n",
                       "skip.py": "k\n", "gone.py": "g\n", "crlf.py": "c\n", "id.py": "$Id$\n", "run.sh": "r\n"})
        git(self.repo, "update-index", "--assume-unchanged", "same.py", "edit.py", "gone.py")
        git(self.repo, "update-index", "--skip-worktree", "skip.py")
        _put(self.repo / "edit.py", "local\n")
        _put(self.repo / "skip.py", "local\n")
        (self.repo / "gone.py").unlink()
        self.keep("crlf.py", "c\r\n")
        self.keep("id.py", "$Id: typed by hand $\n")
        (self.repo / "run.sh").chmod(0o755)
        git(self.repo, "config", "core.filemode", "false")
        before = cb.fresh_copy(self.repo, self.box.copy)
        self.assertEqual({rel: (self.box.copy / rel).read_bytes() for rel in before if rel != ".gitattributes"},
                         {"same.py": b"s\n", "edit.py": b"e\n", "skip.py": b"k\n", "gone.py": b"g\n",
                          "crlf.py": b"c\n", "id.py": b"$Id$\n", "run.sh": b"r\n"})
        self.assertFalse(os.access(self.box.copy / "run.sh", os.X_OK))  # the mode is HEAD's
        self.assertEqual(cb.unwritable(self.repo, before), ["crlf.py", "edit.py", "gone.py", "id.py", "skip.py"])
        self.assertEqual(cb.unwritable(self.repo, ["lib/**", "new.py"]), [])

    def test_links_and_submodules_are_neither_copied_nor_written_into(self) -> None:
        self.commit(**{"a.py": "a\n"})
        os.symlink("a.py", self.repo / "link")
        head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.repo, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
        (self.repo / "sub").mkdir()
        git(self.repo, "add", "link")
        git(self.repo, "commit", "-q", "-m", "link and submodule")
        self.assertEqual(sorted(cb.fresh_copy(self.repo, self.box.copy)), ["a.py"])
        self.assertEqual(cb.unwritable(self.repo, ["a.py", "a.py/x", "link", "sub", "sub/x.py"]),
                         ["a.py/x", "link", "sub", "sub/x.py"])

    def test_a_repository_that_names_objects_by_sha256(self) -> None:
        cb._remove(self.repo / ".git")
        git(self.repo, "init", "-q", "--object-format=sha256")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "user.email", "t@example.invalid")
        self.commit(**{"a.py": "a\n"})
        self.assertEqual(sorted(cb.fresh_copy(self.repo, self.box.copy)), ["a.py"])
        self.assertEqual(cb.unwritable(self.repo, ["a.py"]), [])

    def test_recover_never_replaces_a_file_that_is_neither_ours_nor_committed(self) -> None:
        """The index holds our bytes and a filter makes the file look committed to git: it still is the user's."""
        git(self.repo, "config", "filter.strip.clean", "sed '/^KEY =/d'")
        self.commit(**{".gitattributes": "a.py filter=strip\n", "a.py": self.STORED})
        _put(self.repo / "a.py", "ours\n")
        git(self.repo, "add", "a.py")
        _put(self.repo / "a.py", self.MINE)
        with self.assertRaisesRegex(HandoffError, "changed by someone else"):
            cb.recover(self.repo, "m1/r1/b1/01-x", "", _sums(**{"a.py": "ours\n"}))
        self.assertEqual((self.repo / "a.py").read_text(), self.MINE)

    def test_recover_puts_back_the_committed_bytes_not_a_converted_file(self) -> None:
        self.commit(**{"a.py": "a\n"})
        _put(self.repo / ".git/info/attributes", "a.py text eol=crlf\n")
        _put(self.repo / "a.py", "ours\n")
        self.assertEqual(cb.recover(self.repo, "m1/r1/b1/01-x", "", _sums(**{"a.py": "ours\n"})), "")
        self.assertEqual((self.repo / "a.py").read_bytes(), b"a\n")
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, "")


class _Home(_Repo):
    """A fake HOME, so that a lock that does not hold can touch nothing of the user's."""

    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "home"
        self.secrets = [_put(self.home / p) for p in (".vibe/config.toml", ".ssh/id", "Library/Keychains/login")]
        self.secrets.append(_put(self.home / ".vibe/factory-kit/oidc_tokens.json"))
        self.scenarios = self.root / "prod.scenarios"
        self.secrets.append(_put(self.scenarios / "m1/check.py"))
        self.commit(**{"a.py": "a\n"})
        self.secrets.append(self.repo / "a.py")
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)


class LockTests(_Home):
    def test_no_sandbox_program_no_run(self) -> None:
        with mock.patch.dict(os.environ, {"FACTORY_SANDBOX_EXEC": "/nowhere"}):
            with self.assertRaises(HandoffError):
                cb.vibe_guard(self.box, self.repo, self.scenarios, write=True)
            with self.assertRaises(HandoffError):
                cb.proof_lock(self.box, self.repo, self.scenarios)

    def test_a_lock_that_does_not_hold_is_refused(self) -> None:
        stand_in = _put(self.root / "open-sandbox", '#!/bin/sh\nshift 2\nexec "$@"\n')
        stand_in.chmod(0o755)
        for box, write, sealed in ((self.box, True, False), (cb.reading_box(self.repo), False, True)):
            with self.subTest(sealed=sealed), mock.patch.dict(os.environ, {"FACTORY_SANDBOX_EXEC": str(stand_in)}), \
                    self.assertRaisesRegex(HandoffError, "does not hold"):
                cb.vibe_guard(box, self.repo, self.scenarios, write=write, sealed=sealed)
        self.assertEqual(self.secrets[0].read_text(), "x\n")

    def test_the_folder_of_a_reading_is_removed_whole_or_it_fails(self) -> None:
        box = cb.reading_box(self.repo)
        self.assertEqual((box.root, box.copy, box.out, box.prompt), tuple(
            self.root / "prod.logs/checks" / p for p in ("reading", "reading/copy", "reading/out", "reading/prompt.md")))
        cb.wipe_reading(self.repo)  # nothing is there yet
        _put(box.copy / "checks/s.py").parent.chmod(0o500)
        kept = _put(cb.checks_root(self.repo) / "m1/doubts.md")
        cb.wipe_reading(self.repo)
        self.assertEqual((box.root.exists(), kept.exists()), (False, True))
        _put(box.out / "session/x")
        for remove in (mock.Mock(side_effect=PermissionError("held")), mock.Mock()):  # it says so, or says nothing
            with mock.patch.object(cb.shutil, "rmtree", remove), self.assertRaisesRegex(HandoffError, "cannot remove"):
                cb.wipe_reading(self.repo)

    def test_prove_uses_a_new_export_with_the_installed_packages(self) -> None:
        self.commit(**{".gitignore": "node_modules/\n.venv/\n", "web/w.js": "w\n"})
        for rel in ("node_modules/p/i.js", "web/node_modules/q.js", ".venv/v", "venv/not-ignored"):
            _put(self.repo / rel)
        _put(self.box.copy / "vibe-only.txt")
        check = (
            "import os; assert all(map(os.path.isfile, ['a.py', 'n.py', 'node_modules/p/i.js', 'web/node_modules/q.js', '.venv/v']));"
            "assert not os.path.exists('venv') and not os.path.exists('vibe-only.txt'); assert open('a.py').read() == 'new'"
        )
        with mock.patch.object(cb, "proof_lock", return_value=[]):
            changes = {"a.py": (b"new", False), "n.py": (b"n", False)}
            cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote(check)}"
            self.assertEqual(proof_run.prove(self.box, self.repo, self.scenarios, changes, cmd), (True, []))
            self.assertFalse(proof_run.prove(self.box, self.repo, self.scenarios, {}, cmd)[0])
        self.assertEqual((self.repo / "a.py").read_text(), "a\n")


@unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
class SeatbeltTests(_Home):
    tmp_root = "/private/tmp"  # hidden by the contractor's lock, and not writable through /private/var/folders

    SPY = (
        "import json, os, sys\n"
        "def can(path, mode):\n"
        "    try: open(path, mode).close(); return True\n"
        "    except OSError: return False\n"
        "spec = json.loads(sys.argv[1])\n"
        "print(json.dumps([[p for p in spec['read'] if can(p, 'rb')], [p for p in spec['write'] if can(p, 'ab')]]))\n"
    )

    def test_a_stand_in_under_the_contractor_lock(self) -> None:
        cb.fresh_copy(self.repo, self.box.copy)
        os.symlink(self.repo / "a.py", self.box.copy / "out-link")
        inside = [str(self.box.copy / "a.py"), str(self.box.out / "o")]
        own = self.home / ".vibe/factory-kit"
        tokens = str(self.secrets[3])  # Vibe must be able to save a renewed sign-in, there and only there
        refused = [str(d / n) for d in (own, own.parent) for n in ("config.toml", ".env", "hooks", "hooks.toml")]
        refused += [str(own.parent / "oidc_tokens.json"), str(self.secrets[2]), str(self.home / "Library/Keychains/new")]
        refused += [str(self.repo / "b"), str(self.root / "elsewhere")]
        spec = {"read": [*(s for s in map(str, self.secrets) if s != tokens), str(self.box.copy / "out-link"), tokens, inside[0]],
                "write": [*refused, tokens, *inside]}
        for write, expected in ((True, [tokens, *inside]), (False, [tokens, inside[1]])):
            guard = cb.vibe_guard(self.box, self.repo, self.scenarios, write=write)
            done = subprocess.run([*guard, sys.executable, "-I", "-c", self.SPY, json.dumps(spec)], cwd=str(self.box.copy),
                                  capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(done.stdout), [[tokens, inside[0]], expected])

    def spy(self, guard: list, cwd: Path, read: list, write: list) -> list:
        """[what the stand-in could read, what it could write] of these paths, run in `cwd`."""
        spec = json.dumps({"read": read, "write": write})
        done = subprocess.run([*guard, sys.executable, "-I", "-c", self.SPY, spec], cwd=str(cwd), capture_output=True,
                              text=True, check=True)
        return json.loads(done.stdout)

    def test_a_work_order_cannot_read_what_a_reading_keeps(self) -> None:
        checks = cb.checks_root(self.repo)
        cb.vibe_guard(self.box, self.repo, self.scenarios, write=True)
        self.assertFalse(checks.exists())  # the folder the probe made to list is gone again
        kept = [str(_put(checks / p)) for p in
                ("reading/copy/checks/s.py", "reading/out/session/x", "m1/doubts.md", "m1/before/s.py")]
        # HIDDEN_ROOTS hides this product anyway; for one that lives outside them only the lock's last rule does.
        for roots in (cb.HIDDEN_ROOTS, (str(self.home),)):
            for write in (True, False):
                with self.subTest(roots=roots, write=write), mock.patch.object(cb, "HIDDEN_ROOTS", roots):
                    guard = cb.vibe_guard(self.box, self.repo, self.scenarios, write=write)
                    self.assertEqual(self.spy(guard, self.box.copy, kept, kept), [[], []])

    def test_a_stand_in_under_the_sealed_lock(self) -> None:
        box = cb.reading_box(self.repo)
        script = str(_put(box.copy / "checks/s.py"))
        own, tokens, output = self.home / ".vibe/factory-kit", str(self.secrets[3]), str(box.out / "o")
        of_vibe = [str(_put(own / p)) for p in ("logs/session/x", "logs/vibe.log", "vibehistory")]
        temp = tempfile.TemporaryDirectory()  # in the system's temp folder
        self.addCleanup(temp.cleanup)
        unkept = [*of_vibe, os.path.join(os.path.realpath(temp.name), "x")]
        guard = cb.vibe_guard(box, self.repo, self.scenarios, write=False, sealed=True)
        self.assertEqual(self.spy(guard, box.copy, [script, tokens], [*unkept, script, output, tokens]),
                         [[script, tokens], [output, tokens]])
        guard = cb.vibe_guard(self.box, self.repo, self.scenarios, write=False)
        self.assertEqual(self.spy(guard, self.box.copy, [], of_vibe), [[], of_vibe])  # a work order's Vibe keeps its logs

    def test_the_probe_refuses_the_other_lock_s_profile(self) -> None:
        real = cb._vibe_profile
        cases = ((self.box, False, ["reading is possible", "prod.logs/checks"]),
                 (cb.reading_box(self.repo), True, ["vibe/factory-kit/logs/", "vibehistory", tempfile.gettempdir()]))
        for box, sealed, said in cases:
            def other(box, repo, scenarios, write, sealed):
                return real(box, repo, scenarios, write, not sealed)

            with self.subTest(sealed=sealed), mock.patch.object(cb, "_vibe_profile", other), \
                    mock.patch.object(cb, "HIDDEN_ROOTS", (str(self.home),)), \
                    self.assertRaisesRegex(HandoffError, "does not hold") as raised:
                cb.vibe_guard(box, self.repo, self.scenarios, write=False, sealed=sealed)
            for text in said:
                self.assertIn(text, str(raised.exception))

    def test_a_proof_cannot_reach_what_a_reading_keeps(self) -> None:
        checks = cb.checks_root(self.repo)  # this product is outside the home folder, where only a rule by name hides it
        kept = [str(_put(checks / p)) for p in ("m1/doubts.md", "reading/copy/checks/s.py")]
        own = str(_put(self.box.proof / "own"))
        guard = cb.proof_lock(self.box, self.repo, self.scenarios)
        self.assertEqual(self.spy(guard, self.box.proof, [own, *kept], [own, *kept]), [[own], [own]])

    def test_a_proof_cannot_read_secrets(self) -> None:
        paths = [str(p) for p in (*self.secrets, self.box.copy / "c")]
        _put(self.box.copy / "c")
        check = (
            "import sys\n"
            f"for p in {paths!r}:\n"
            "    try: open(p).close(); print('LEAK', p); sys.exit(1)\n"
            "    except PermissionError: pass\n"
        )
        cmd = f"{shlex.quote(sys.executable)} check.py"
        result = proof_run.prove(self.box, self.repo, self.scenarios, {"check.py": (check.encode("utf-8"), False)}, cmd)
        self.assertEqual(result, (True, []))


if __name__ == "__main__":
    unittest.main()
