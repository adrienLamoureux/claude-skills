"""The log of questions, the permit and the guard on locked tests: no program but git is started.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_autonomy.py
"""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import sys
import unittest
from pathlib import Path
from typing import Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import autonomy
import factory_tool
import handoff
import staffing
import test_contractor as tc

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

SPEC = "# S\n- **R1**: greet\n"
LOCKED = "tests/test_old.py"
ASK = ("--question", "Go on?", "--recommended", "yes")


def tool(*argv: object) -> Tuple[int, str]:
    """(exit code, all it printed) of one factory_tool.py command."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        return factory_tool.main([str(x) for x in argv]), out.getvalue()


class Log(tc._Case):
    def test_questions_are_counted_while_a_run_is_on(self) -> None:
        p = self.product(on=False)
        record = p.text(".factory/record.json")
        with open(p.repo / ".factory/lock", "a", encoding="utf-8") as lock:  # a dispatcher runs
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(tool("asked", p.repo, *ASK)[0], 0)
            self.assertEqual(tool("asked", p.repo, *ASK, "--picked", "no")[0], 0)
        self.assertEqual(tool("asked", p.repo, "--count"),
                         (0, "m1: 2 questions, recommendation followed 1\n"))
        self.assertEqual([(e["picked"], e["followed"]) for e in autonomy.entries(p.repo)],
                         [("yes", True), ("no", False)])
        self.assertEqual(p.text(".factory/record.json"), record)

    def test_a_text_is_one_short_line(self) -> None:
        p = self.product(on=False)
        for text in ("", "two\nlines", "x" * (autonomy.MAX_TEXT + 1)):
            with self.subTest(text=text[:20]):
                self.assertEqual(tool("asked", p.repo, "--question", text, "--recommended", "yes")[0], 2)
        self.assertEqual(tool("asked", p.repo, "--question", "Go on?")[0], 2)  # no recommended answer
        self.assertEqual(autonomy.entries(p.repo), [])

    def test_a_bad_line_is_skipped(self) -> None:
        p = self.product(on=False)
        log = p.repo.parent / f"{p.repo.name}.logs/{autonomy.LOG_FILE}"
        self.assertEqual(autonomy.entries(p.repo), [])
        log.parent.mkdir(exist_ok=True)
        log.write_bytes(b'{"milestone": "m1"}\n{"cut\n[1]\n\xff\n{"milestone": "m2"}\n')
        self.assertEqual(autonomy.entries(p.repo, "m2"), [{"milestone": "m2"}])
        self.assertEqual(len(autonomy.entries(p.repo)), 2)

    def test_permit_needs_the_switch_or_the_users_word(self) -> None:
        p = self.product(on=False)
        for word in ("", "  "):
            with self.assertRaises(handoff.HandoffError):
                autonomy.permit(p.repo, "extra-check", word)
        autonomy.permit(p.repo, "extra-check", "yes, check again")
        staffing.set_switch(p.repo, "autonomy", True)
        autonomy.permit(p.repo, "extra-check", "")


class LockedTests(tc._Case):
    def asking(self, *, autonomy_on: bool) -> tc._Product:
        """A milestone that needs the user, whose locked test was then changed and committed."""
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", autonomy_on)
        p.put("docs/spec.md", SPEC)
        p.put(LOCKED, "ASSERTED = 1\n")
        p.commit()
        store = handoff.MilestoneStore(p.repo)
        store.current()["baseline"] = handoff.snapshot_baseline(p.repo)
        store.mark_state("needs-user")
        p.put("docs/spec.md", SPEC + "- **R2**: wave\n")  # a clarification changes the spec: that is expected
        p.put(LOCKED, "ASSERTED = 2\n")
        p.commit()
        return p

    def test_a_changed_locked_test_needs_the_users_word(self) -> None:
        p = self.asking(autonomy_on=True)
        record, head = p.text(".factory/record.json"), p.git("rev-parse", "HEAD")
        code, said = tool("answer", p.repo, "--text", "go on")
        self.assertEqual(code, 2, said)
        self.assertIn(f"modified pre-existing test: {LOCKED}", said)
        self.assertNotIn("docs/spec.md", said)
        self.assertEqual((p.text(".factory/record.json"), p.git("rev-parse", "HEAD")), (record, head))
        code, said = tool("answer", p.repo, "--text", "go on", "--on-word", "change that test")
        self.assertEqual(code, 0, said)
        self.assertEqual([(e["action"], e["on_word"], e["changed"]) for e in autonomy.entries(p.repo)],
                         [("locked-tests", "change that test", [f"modified pre-existing test: {LOCKED}"])])

    def test_prepare_needs_it_too(self) -> None:
        p = self.asking(autonomy_on=True)
        record, head = p.text(".factory/record.json"), p.git("rev-parse", "HEAD")
        code, said = tool("prepare", p.repo)
        self.assertEqual(code, 2, said)
        self.assertIn(f"modified pre-existing test: {LOCKED}", said)
        self.assertIn("--on-word with what the user said to `factory_tool.py answer` or `prepare`", said)
        self.assertEqual((p.text(".factory/record.json"), p.git("rev-parse", "HEAD")), (record, head))
        (p.sroot / "m1").mkdir(parents=True, exist_ok=True)
        (p.sroot / "m1/s.py").write_text("pass\n", encoding="utf-8")
        manifest = {"version": 1, "scenarios": [{"id": "s", "title": "t", "run": "python3 s.py"}]}
        (p.sroot / "m1/scenarios.json").write_text(json.dumps(manifest), encoding="utf-8")
        code, said = tool("prepare", p.repo, "--on-word", "change that test")
        self.assertEqual(code, 0, said)
        self.assertEqual([e["action"] for e in autonomy.entries(p.repo)], ["locked-tests"])

    def test_the_switch_off_answers_as_before(self) -> None:
        p = self.asking(autonomy_on=False)
        code, said = tool("answer", p.repo, "--text", "go on")
        self.assertEqual(code, 0, said)
        self.assertEqual(autonomy.entries(p.repo), [])


if __name__ == "__main__":
    unittest.main()
