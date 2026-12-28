"""The files of a try that failed only its proof, end to end and in `restore` itself.

With fake_cli.py as Vibe, never the real one. The proofs are real `unittest` runs.
"""
from __future__ import annotations

import dataclasses
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import contractor
import factory_tool
import handoff
import kept_files
import order_sessions
import test_contractor as tc
from test_contractor import _build, _order, _Product
from test_proof_orders import (CODE, EMPTY, PROOF, STRONG, STUB, WRONG_CODE, _calc, _code, _Orders, _test_file,
                               _tests)
from test_proof_repair import FAULTY, TEST, _fix, _Repairs
from test_returned_orders import _answer, _Returned

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

box, work_orders = contractor.box, contractor.work_orders
OTHER_WRONG = WRONG_CODE.replace("0", "3")
NAME = 'NAME = "sign"\n'
PAIR = (STRONG.replace("import sign\n", "import sign\nfrom lib.name import NAME\n")
        + '        self.assertEqual(NAME, "sign")\n')
READ = {"read": ["lib/calc.py"]}
HEADING = "## Your earlier files are back"
TOLD = (f"{HEADING}\nYour last try broke no rule, but its proof did not end as it must. The files it wrote are in this "
        "folder again as you left them, and every other file is as committed. Read them, repair only what the problem "
        "below shows, and keep what was right. If you cannot delete a file you no longer need, change it so that it "
        "breaks nothing. If a second look above says to start over, do that instead. The files:"
        f"\n\n### {work_orders.WORDS_HEADING}\n\n")


def _records(repo: Path) -> list:
    return sorted(path.name for path in box.box_for(repo).root.glob("kept-*"))


class NextTry(_Orders):
    def test_it_repairs_the_files_of_the_last_one(self) -> None:
        order = _order(allow=("lib/calc.py", "lib/name.py"), proof=PROOF)
        first = {"lib/calc.py": WRONG_CODE, "lib/name.py": NAME}
        p = self.ready({"01-b": order}, {"files": first}, {"read": list(first), **_calc()},
                       **{"tests/test_calc.py": PAIR})
        self.assertEqual(self.built(p), [("done", "")])
        once, again = p.calls("vibe")
        self.assertEqual(again["seen"], first)
        self.assertEqual(p.git("show", "--name-only", "--format=", "HEAD").split(), ["lib/calc.py", "lib/name.py"])
        self.assertEqual((p.text("lib/calc.py"), p.text("lib/name.py")), (CODE, NAME))
        self.assertNotIn(HEADING, once["prompt"])
        section = f"{TOLD}    lib/calc.py\n    lib/name.py"
        self.assertIn(f"{section}\n\n## Problems with the earlier attempt", again["prompt"])
        self.assertEqual(_records(p.repo), [])
        self.assert_clean(p)

    def test_tests_that_did_not_fail_as_they_must_come_back_too(self) -> None:
        p = self.ready({"01-t": _tests()}, _test_file(EMPTY), {"read": [TEST], **_test_file(STRONG)})
        self.assertEqual(self.built(p), [("done", "")])
        again = p.calls("vibe")[1]
        self.assertEqual(again["seen"], {TEST: EMPTY})
        self.assertIn(f"{TOLD}    {TEST}\n", again["prompt"])
        self.assertEqual(_records(p.repo), [])

    def test_a_try_given_back_leaves_them_for_the_one_after(self) -> None:
        p = self.ready({"01-b": _code()}, _calc(WRONG_CODE), _calc(OTHER_WRONG), {**READ, **_calc()},
                       **{"tests/test_calc.py": STRONG})
        real, proofs = contractor.proof_run.prove, []

        def prove(*args: object) -> tuple:
            proofs.append(args)
            if len(proofs) == 2:
                signal.raise_signal(signal.SIGINT)
            return real(*args)

        with mock.patch.object(contractor.proof_run, "prove", prove):
            p.run("--max-steps", "1")
        self.assertEqual((p.items()[0]["status"], p.items()[0]["attempts"], len(_records(p.repo))), ("waiting", 1, 1))
        self.assertEqual(self.built(p), [("done", "")])
        self.assertEqual(p.calls("vibe")[2]["seen"], {"lib/calc.py": WRONG_CODE})

    def test_a_record_left_from_before_the_batch_is_not_used(self) -> None:
        p = self.ready({"01-b": _code()}, {**READ, **_calc()}, **{"tests/test_calc.py": STRONG})
        [order] = work_orders.read_orders(p.repo)[0]
        m = {"id": "m1", "round": 1, "orders": {"batch": 1}}
        ctx = SimpleNamespace(repo=p.repo)
        head = p.git("rev-parse", "HEAD").strip()
        old = order_sessions.Attempt(ctx, m, {"id": "01-b", "by": "vibe"}, order, box.box_for(p.repo), "", 0.0, head)
        kept_files.save(old, {"lib/calc.py": (WRONG_CODE.encode(), False)})
        self.assertEqual(_records(p.repo), ["kept-m1-r1-b1-01-b"])
        self.assertEqual(self.built(p), [("done", "")])
        self.assertEqual(p.calls("vibe")[0]["seen"], {"lib/calc.py": STUB})


class Corrections(_Repairs):
    def test_a_refused_correction_of_a_test_is_not_kept_but_the_code_is(self) -> None:
        p = self.faulty(_fix(), {"read": [TEST, "lib/calc.py"]}, approver="REFUSED: no")
        self.assertEqual(self.built(p), [("returned", "the proof failed")])
        again = p.calls("vibe")[1]
        self.assertEqual(again["seen"], {TEST: FAULTY, "lib/calc.py": CODE})
        self.assertIn(f"{TOLD}    lib/calc.py\n\n## Problems", again["prompt"])
        self.assertEqual(_records(p.repo), [])


class AfterADecision(_Returned, _Orders):
    """Two tries, then Claude Code asks for a third."""

    def decided(self, *calls: dict) -> _Product:
        p = self.ready({"01-b": _code()}, **{"tests/test_calc.py": STRONG})
        p.scenario({"vibe_calls": list(calls), "decide": {"text": _answer("retry", "Mind the stub.")}})
        self.assertEqual(p.run("--max-steps", "2"), 0)
        self.assertEqual([(i["status"], i["decision"]) for i in p.items()], [("done", "retry")])
        self.assertEqual(_records(p.repo), [])
        return p

    def test_it_gets_the_files_of_the_second_try(self) -> None:
        p = self.decided(_calc(WRONG_CODE), _calc(OTHER_WRONG), {**READ, **_calc()})
        third = p.calls("vibe")[2]
        self.assertEqual(third["seen"], {"lib/calc.py": OTHER_WRONG})
        self.assertIn("Mind the stub.\n\n" + HEADING, third["prompt"])

    def test_it_starts_clean_after_any_other_end(self) -> None:
        ends = {"a broken rule": _build(path="lib/other.py"), "cannot do": {"text": "CANNOT DO: no"},
                "a limit": {"export": {"outcome": "turn_limit"}, "exit": 3}, "a proof not run": _calc(OTHER_WRONG)}
        real = contractor.proof_run.prove

        def prove(*args: object) -> tuple:
            if args[3].get("lib/calc.py", (b"",))[0] == OTHER_WRONG.encode():
                raise handoff.HandoffError("no lock")
            return real(*args)

        for name, second in ends.items():
            with self.subTest(second=name), mock.patch.object(contractor.proof_run, "prove", prove):
                Path(os.environ["FACTORY_KIT_HOME"], "capacity.json").unlink(missing_ok=True)  # it keeps the usage
                _, again, third = self.decided(_calc(WRONG_CODE), second, {**READ, **_calc()}).calls("vibe")
                self.assertIn(HEADING, again["prompt"])
                self.assertNotIn(HEADING, third["prompt"])
                self.assertEqual(third["seen"], {"lib/calc.py": STUB})


HEAD_FILES = {"lib/a.py": "old a\n", "lib/z/deep.py": "deep\n"}
KEPT = {"lib/a.py": (b"new a\n", False), "lib/b.py": (b"new b\n", True)}


class Restore(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))

    def attempt(self, name: str) -> order_sessions.Attempt:
        """A try on a small repository of its own, its copy as committed."""
        repo = self.root / name
        repo.mkdir()
        handoff.git(repo, "init", "-q")
        for rel, text in HEAD_FILES.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text, encoding="utf-8")
        self.commit(repo)
        order = work_orders.Order("01-a", "sha", "build", "t", "g", ("lib/**",), (), "true")
        shared = box.box_for(repo)
        here = dataclasses.replace(shared, copy=shared.copy / "own")
        a = order_sessions.Attempt(SimpleNamespace(repo=repo), {"id": "m1", "round": 1, "orders": {"batch": 1}},
                                   {"id": "01-a", "by": "vibe"}, order, here, "", 0.0, handoff.git_head(repo))
        a.before = box.fresh_copy(repo, here.copy)
        return a

    def commit(self, repo: Path) -> None:
        handoff.git(repo, "add", "-A")
        handoff.git(repo, *factory_tool.GIT_ID, "commit", "-q", "-m", "engineering")

    def files(self, a: order_sessions.Attempt) -> dict:
        return {p.relative_to(a.here.copy).as_posix(): p.read_text(encoding="utf-8")
                for p in a.here.copy.rglob("*") if p.is_file()}

    def committed(self, a: order_sessions.Attempt) -> dict:
        names = box.git_text(a.ctx.repo, "ls-files", "-z").split("\0")
        return {n: box.git_text(a.ctx.repo, "show", f"HEAD:{n}") for n in names if n}

    def record(self, a: order_sessions.Attempt) -> Path:
        return order_sessions.side_file(a.ctx, a.m, a.item["id"], kept_files.KIND)

    def test_a_record_that_fits_gives_its_files_and_their_modes(self) -> None:
        a = self.attempt("fits")
        kept_files.save(a, KEPT)
        before = dict(a.before)
        self.assertEqual(kept_files.restore(a), [f"{TOLD}    lib/a.py\n    lib/b.py"])
        self.assertEqual(self.files(a), {**HEAD_FILES, "lib/a.py": "new a\n", "lib/b.py": "new b\n"})
        self.assertTrue((a.here.copy / "lib/b.py").stat().st_mode & 0o100)
        self.assertEqual(a.before, before)

    def test_otherwise_the_copy_is_as_committed(self) -> None:
        def replace(a: order_sessions.Attempt, **changed: object) -> None:
            a.order = dataclasses.replace(a.order, **changed)

        def moved(a: order_sessions.Attempt) -> None:
            (a.ctx.repo / "lib/a.py").write_text("newer a\n", encoding="utf-8")
            self.commit(a.ctx.repo)
            a.before = box.fresh_copy(a.ctx.repo, a.here.copy)

        def rewrite(a: order_sessions.Attempt, old: str, new: str) -> None:
            text = self.record(a).read_text(encoding="utf-8")
            self.assertIn(old, text)
            self.record(a).write_text(text.replace(old, new), encoding="utf-8")

        half = {**KEPT, "lib/z": (b"over a folder\n", False)}  # lib/a.py is written first, then this fails
        rows = {
            "other worker": lambda a: a.item.update(by="claude"),
            "other order text": lambda a: replace(a, sha256="other"),
            "path outside allow": lambda a: replace(a, allow=("lib/a.py",)),
            "a path that differs only in case": lambda a: kept_files.save(a, {**KEPT, "lib/A.py": (b"x\n", False)}),
            "path changed in HEAD": moved,
            "unknown HEAD": lambda a: rewrite(a, a.head, "0" * 40),
            "a NUL byte in HEAD": lambda a: rewrite(a, a.head, "\\u0000"),
            "broken JSON": lambda a: self.record(a).write_text("{", encoding="utf-8"),
            "other version": lambda a: rewrite(a, '"version": 1', '"version": 2'),
            "wrong type": lambda a: rewrite(a, '"executable": true', '"executable": "yes"'),
            "damaged data": lambda a: rewrite(a, '"data": "', '"data": "*'),
            "no file": lambda a: self.record(a).unlink(),
            "a write that fails half-way": lambda a: kept_files.save(a, half),
        }
        for name, spoil in rows.items():
            with self.subTest(name):
                a = self.attempt(name.replace(" ", "-"))
                kept_files.save(a, KEPT)
                spoil(a)
                self.assertEqual(kept_files.restore(a), [])
                self.assertEqual(self.files(a), self.committed(a))

    def test_when_nothing_can_be_kept_the_older_record_goes(self) -> None:
        a = self.attempt("save")
        for changes, broken in (({"other.py": (b"x\n", False)}, None), (KEPT, OSError("full"))):
            with self.subTest(broken=broken):
                kept_files.save(a, KEPT)
                self.assertTrue(self.record(a).exists())
                with mock.patch.object(handoff, "atomic_write_json", side_effect=broken):
                    kept_files.save(a, changes)
                self.assertFalse(self.record(a).exists())


if __name__ == "__main__":
    unittest.main()
