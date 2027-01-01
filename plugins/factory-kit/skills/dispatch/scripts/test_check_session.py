#!/usr/bin/env python3
"""Tests of check_session with a made-up context and a fake session."""
from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_session
import contractor_box as box

OLD, NEW = b"assert 1 == 2\n", b"assert 2 == 2\n"


def manifest(sid: str, run: str = "python3 a.py") -> bytes:
    entry = {"id": sid, "title": "A", "run": run}
    return json.dumps({"version": 1, "scenarios": [entry]}).encode()


def contents(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, self.sroot = self.root / "repo", self.root / "repo.scenarios"
        self.repo.mkdir()
        self.folders = {mid: self.sroot / mid for mid in ("m2", "m1")}
        for folder in self.folders.values():
            (folder / "runs").mkdir(parents=True)
            (folder / "scenarios.json").write_bytes(manifest("one"))
            (folder / "a.py").write_bytes(OLD)
            (folder / "runs" / "one-1.log").write_bytes(b"log\n")
        self.was = self.state() / "check-twice-was"
        self.before = self.state() / "check-twice-before"
        self.stopping, self.running, self.told, self.asked = False, [], [], []
        self.ctx = types.SimpleNamespace(
            repo=self.repo, policy={"checks": {"model": "opus", "effort": "medium"}},
            running=lambda message, step: self.running.append((message, step)),
            tell=lambda line, notice: self.told.append((line, notice)),
            guard=lambda: None, stop=lambda: self.stopping)

    def state(self) -> Path:
        return box.checks_root(self.repo) / "m2"

    def job(self) -> check_session.Job:
        return check_session.Job("check-twice", "look", self.folders, [self.repo / "spec.md"], "testing the checks")

    def session(self, edits: dict, ok: bool = True, answer: str = "done", then=None):
        """A fake session that writes `edits` ({"<mid>/<file>": bytes}), then calls `then`."""
        def ask(prompt, cwd, write, read):
            self.asked.append((prompt, cwd, list(write), list(read)))
            for rel, data in edits.items():
                (self.sroot / rel).write_bytes(data)
            if then:
                then()
            return ok, answer, {"tokens": 7, "cost_usd": 0.5}
        return ask

    def run_job(self, ask) -> check_session.Result:
        return check_session.run(self.ctx, {"id": "m2", "round": 2}, self.job(), ask)

    def everything(self) -> dict:
        return contents(self.sroot)


class Kept(_Case):
    def test_a_correction_is_kept_and_the_old_files_stay(self) -> None:
        result = self.run_job(self.session({"m1/a.py": NEW}))
        self.assertEqual(result, check_session.Result(answer="done", changed=1))
        self.assertEqual((self.sroot / "m1" / "a.py").read_bytes(), NEW)
        self.assertEqual(contents(self.was / "m1"), {"a.py": OLD, "scenarios.json": manifest("one")})
        self.assertFalse(self.before.exists())
        self.assertEqual((self.state() / "check-twice-answer.md").read_text(), "done")
        folders = [self.folders["m2"], self.folders["m1"]]
        self.assertEqual(self.asked, [("look", folders[0], folders, [self.repo / "spec.md"])])

    def test_the_run_is_announced_and_told(self) -> None:
        self.run_job(self.session({}))
        message, step = self.running[0]
        self.assertEqual(message, "testing the checks")
        self.assertEqual((step["key"], step["kind"], step["role"]), ("m2:check-twice:2", "check-twice", "check-tester"))
        line, notice = self.told[0]
        self.assertIsNone(notice)
        expected = {"key": "m2:check-twice:2", "ticket": "m2", "role": "check-tester", "backend": "claude",
                    "model": "opus", "effort": "medium", "outcome": "progressed", "tokens": 7, "cost_usd": 0.5}
        self.assertEqual({name: line[name] for name in expected}, expected)
        self.assertLessEqual(line["start"], line["end"])

    def test_a_session_that_changes_nothing_leaves_no_copy(self) -> None:
        self.assertEqual(self.run_job(self.session({})).changed, 0)
        self.assertFalse(self.was.exists())
        self.assertFalse(self.before.exists())

    def test_a_session_that_ended_well_during_a_pause_is_kept(self) -> None:
        pause = lambda: setattr(self, "stopping", True)
        result = self.run_job(self.session({"m2/a.py": NEW}, then=pause))
        self.assertEqual((result.changed, result.stopped), (1, False))

    def test_a_second_look_keeps_the_originals_of_the_first(self) -> None:
        older = contents(self.folders["m2"])
        older.pop("runs/one-1.log")
        self.folders = {"m2": self.folders["m2"]}
        self.run_job(self.session({"m2/a.py": NEW}))
        self.folders["m1"] = self.sroot / "m1"
        result = self.run_job(self.session({"m2/a.py": b"assert 3 == 3\n", "m1/a.py": NEW}))
        self.assertEqual(result.changed, 2)
        self.assertEqual(contents(self.was / "m2"), older)
        self.assertEqual(contents(self.was / "m1"), {"a.py": OLD, "scenarios.json": manifest("one")})
        self.assertEqual(sorted(p.name for p in self.state().iterdir()), ["check-twice-answer.md", "check-twice-was"])

    def test_an_old_copy_is_replaced_before_the_session(self) -> None:
        (self.before / "m9").mkdir(parents=True)
        (self.before / "m9" / "a.py").write_bytes(b"old\n")
        self.run_job(self.session({"m2/a.py": NEW}))
        self.assertEqual(sorted(p.name for p in self.was.iterdir()), ["m1", "m2"])


class PutBack(_Case):
    def test_what_may_not_be_kept_is_put_back_byte_for_byte(self) -> None:
        cases = [
            ("the session failed", {"m2/a.py": NEW}, False),
            ("the checks no longer load", {"m2/scenarios.json": b"secret {"}, True),
            ("the set of scenarios changed", {"m2/scenarios.json": manifest("other")}, True),
            ("a script cannot be read", {"m2/a.py": b"secret = (\n"}, True),
            ("a scenario no longer runs a script", {"m2/scenarios.json": manifest("one", "true secret")}, True),
        ]
        start = self.everything()
        for problem, edits, ok in cases:
            with self.subTest(problem):
                result = self.run_job(self.session(edits, ok=ok, answer="secret"))
                self.assertEqual((result.problem, result.changed, result.stopped), (problem, 0, False))
                self.assertEqual(result.answer, "secret" if ok else "")
                self.assertEqual(self.everything(), start)
                self.assertEqual(self.told[-1][0]["outcome"], "failed")
                self.assertFalse(self.before.exists())
                self.assertFalse(self.was.exists())

    def test_one_broken_folder_puts_both_back(self) -> None:
        start = self.everything()
        result = self.run_job(self.session({"m2/a.py": NEW, "m1/a.py": b"assert (\n"}))
        self.assertEqual(result.problem, "a script cannot be read")
        self.assertEqual(self.everything(), start)

    def test_the_logs_of_runs_are_left_alone(self) -> None:
        result = self.run_job(self.session({"m2/a.py": NEW, "m2/runs/one-2.log": b"new\n"}, ok=False))
        self.assertEqual(result.problem, "the session failed")
        self.assertEqual(contents(self.sroot / "m2" / "runs"), {"one-1.log": b"log\n", "one-2.log": b"new\n"})

    def test_a_pause_before_the_session_starts_none(self) -> None:
        self.stopping = True
        self.assertEqual(self.run_job(self.session({})), check_session.Result(stopped=True))
        self.assertEqual((self.asked, self.told, self.running), ([], [], []))
        self.assertFalse(self.state().exists())

    def test_checks_that_cannot_be_copied_start_no_session(self) -> None:
        (self.folders["m1"] / "left-by-a-check").symlink_to("a.py")  # in the second folder: the first is copied already
        start = self.everything()
        result = self.run_job(self.session({"m2/a.py": NEW}))
        self.assertEqual(result, check_session.Result(problem="the checks could not be copied"))
        self.assertEqual((self.asked, self.told, self.running), ([], [], []))
        self.assertEqual(self.everything(), start)
        self.assertFalse(self.before.exists())

    def test_a_pause_that_cuts_the_session_is_no_problem(self) -> None:
        start = self.everything()
        pause = lambda: setattr(self, "stopping", True)
        result = self.run_job(self.session({"m2/a.py": NEW}, ok=False, then=pause))
        self.assertEqual(result, check_session.Result(stopped=True))
        self.assertEqual(self.everything(), start)
        self.assertEqual(self.told[-1][0]["outcome"], "failed")

    def test_an_exception_puts_the_checks_back_and_goes_up(self) -> None:
        start = self.everything()

        def broken() -> None:
            raise RuntimeError("secret")

        for name, ask, guard in (("ask", self.session({"m2/a.py": NEW}, then=broken), lambda: None),
                                 ("guard", self.session({"m1/a.py": NEW}), broken)):
            with self.subTest(name):
                self.ctx.guard = guard
                with self.assertRaises(RuntimeError):
                    self.run_job(ask)
                self.assertEqual(self.everything(), start)
                self.assertFalse(self.before.exists())
                self.assertEqual(self.told, [])


class Recover(_Case):
    def test_restores_the_checks_of_a_session_that_was_killed(self) -> None:
        start = self.everything()

        def killed() -> None:
            raise SystemExit(9)

        with mock.patch.object(check_session, "_undo"), self.assertRaises(SystemExit):
            self.run_job(self.session({"m2/a.py": b"assert (\n", "m1/a.py": NEW}, then=killed))
        self.assertNotEqual(self.everything(), start)
        check_session.recover(self.repo, "m2", self.sroot)
        self.assertEqual(self.everything(), start)
        self.assertEqual(list(self.state().iterdir()), [])

    def test_an_unfinished_copy_is_only_removed(self) -> None:
        part = self.state() / "check-trial-before.part"
        (part / "m2").mkdir(parents=True)
        (part / "m2" / "a.py").write_bytes(b"half")
        start = self.everything()
        check_session.recover(self.repo, "m2", self.sroot)
        self.assertFalse(part.exists())
        self.assertEqual(self.everything(), start)

    def test_nothing_there_nothing_done(self) -> None:
        start = self.everything()
        check_session.recover(self.repo, "m2", self.sroot)
        self.assertEqual(self.everything(), start)
        self.assertFalse(self.state().exists())


if __name__ == "__main__":
    unittest.main()
