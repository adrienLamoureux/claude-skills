"""The standing go and the gap in the spec: no program but git is started.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_standing_go.py
"""
from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import autonomy
import deliver
import handoff
import staffing
import standing_go
import test_contractor as tc
from launchd_common import logs_dir
from test_autonomy import tool

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

SPEC = "# S\n- **R1**: greet\n"
GAP = SPEC + "- **R2**: wave\n"
LOCKED = "tests/test_old.py"
BOTH = "spec-gaps,locked-tests"


class _Handed(tc._Case):
    def handed(self, *, autonomy_on: bool = True) -> tc._Product:
        """m1 handed over to Engineering, with a locked test and a locked config."""
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", autonomy_on)
        p.put("docs/spec.md", SPEC)
        p.put(LOCKED, "ASSERTED = 1\n")
        p.put("CLAUDE.md", "# Rules\n")
        p.commit()
        (p.sroot / "m1").mkdir(parents=True, exist_ok=True)
        (p.sroot / "m1/s.py").write_text("pass\n", encoding="utf-8")
        manifest = {"version": 1, "scenarios": [{"id": "s", "title": "t", "run": "python3 s.py"}]}
        (p.sroot / "m1/scenarios.json").write_text(json.dumps(manifest), encoding="utf-8")
        code, said = tool("prepare", p.repo)
        self.assertEqual(code, 0, said)
        return p

    def give(self, p: tc._Product, covers: str, *extra: str) -> None:
        code, said = tool("standing-go", p.repo, "--word", "close gaps tonight", "--covers", covers, *extra)
        self.assertEqual(code, 0, said)

    def refused(self, p: tc._Product, *argv: str) -> str:
        record, head = p.text(".factory/record.json"), p.git("rev-parse", "HEAD")
        code, said = tool(argv[0], p.repo, *argv[1:])
        self.assertEqual(code, 2, said)
        self.assertEqual((p.text(".factory/record.json"), p.git("rev-parse", "HEAD")), (record, head))
        return said

    def did(self, p: tc._Product) -> list:
        return [e for e in autonomy.entries(p.repo) if e["kind"] == "did"]


class Command(_Handed):
    def test_every_refusal_keeps_no_go(self) -> None:
        p = self.handed()
        word = ("standing-go", "--word", "go")
        for argv, why in (((*word, "--covers", "push"), standing_go.NEVER),
                          ((*word, "--covers", "spec-gaps,limits"), standing_go.NEVER),
                          (word, standing_go.NEVER),
                          (("standing-go", "--word", "two\nlines", "--covers", BOTH), "--word needs one"),
                          (("standing-go", "--word", " ", "--covers", BOTH), "--word needs one"),
                          ((*word, "--covers", BOTH, "--hours", "73"), "--hours needs 1 to 72"),
                          ((*word, "--covers", BOTH, "--hours", "0"), "--hours needs 1 to 72")):
            with self.subTest(argv=argv):
                self.assertIn(why, self.refused(p, *argv))
        staffing.set_switch(p.repo, "autonomy", False)
        self.assertIn("autonomy on, which is off", self.refused(p, *word, "--covers", BOTH))
        self.assertIsNone(standing_go.read(p.repo, time.time()))
        self.assertEqual(autonomy.entries(p.repo), [])

    def test_it_is_given_shown_replaced_and_ended_with_a_line_each(self) -> None:
        p = self.handed()
        self.assertEqual(tool("standing-go", p.repo, "--show"), (0, "no standing go\n"))
        self.give(p, BOTH)
        first = standing_go.read(p.repo, time.time())
        self.assertAlmostEqual(first["until"] - first["t"], 24 * 3600, delta=5)
        self.give(p, "spec-gaps", "--hours", "2")
        go = standing_go.read(p.repo, time.time())
        self.assertEqual((go["covers"], go["word"]), (["spec-gaps"], "close gaps tonight"))
        self.assertIsNone(standing_go.read(p.repo, go["until"]))
        self.assertIn("standing go: spec-gaps until", tool("standing-go", p.repo, "--show")[1])
        self.assertEqual(tool("standing-go", p.repo, "--end"), (0, "the standing go is ended\n"))
        self.assertEqual(tool("standing-go", p.repo, "--end"), (0, "no standing go\n"))
        self.assertEqual([(e["kind"], e["covers"]) for e in autonomy.entries(p.repo)],
                         [("go", ["spec-gaps", "locked-tests"]), ("go", ["spec-gaps"]), ("go", [])])

    def test_a_file_that_cannot_be_read_is_no_go(self) -> None:
        p = self.handed()
        path = logs_dir(p.repo.resolve()) / standing_go.FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        good = {"version": 1, "t": 0.0, "until": 9e12, "covers": ["spec-gaps"], "word": "w"}
        for text in ("{", "[]", *(json.dumps({**good, **bad}) for bad in (
                {"version": 2}, {"until": "9e12"}, {"covers": "spec-gaps"}, {"covers": ["push"]}, {"word": 1}))):
            with self.subTest(text=text):
                path.write_text(text, encoding="utf-8")
                self.assertIsNone(standing_go.read(p.repo, time.time()))


class Gap(_Handed):
    def test_a_gap_passes_only_under_a_go_that_holds(self) -> None:
        p = self.handed()
        p.put("docs/spec.md", GAP)
        self.assertIn("factory_tool.py prepare", self.refused(p, "answer", "--text", "wave too"))
        self.assertIn("modified contract doc: docs/spec.md", self.refused(p, "prepare"))
        self.refused(p, "prepare", "--critical", "no")  # no go yet
        self.give(p, "spec-gaps")
        self.refused(p, "prepare")  # nobody said the change is not critical
        code, said = tool("prepare", p.repo, "--critical", "no")
        self.assertEqual(code, 0, said)
        go = standing_go.read(p.repo, time.time())
        self.assertEqual([(e["action"], e["on_word"], e["go"]) for e in self.did(p)], [("spec-gap", "", go["t"])])
        self.assertEqual(p.milestone()["requirements"], ["R1", "R2"])
        p.put("docs/spec.md", SPEC)
        tool("standing-go", p.repo, "--end")
        self.refused(p, "prepare", "--critical", "no")
        standing_go.give(p.repo, "w", standing_go.COVERS, time.time() - 1)
        self.refused(p, "prepare", "--critical", "no")

    def test_the_users_word_closes_a_gap_without_a_go(self) -> None:
        p = self.handed()
        p.put("docs/spec.md", GAP)
        code, said = tool("prepare", p.repo, "--on-word", "wave too")
        self.assertEqual(code, 0, said)
        self.assertEqual([(e["action"], e["on_word"], e.get("go")) for e in self.did(p)],
                         [("spec-gap", "wave too", None)])

    def test_with_the_switch_off_a_gap_is_prepared_as_before(self) -> None:
        p = self.handed(autonomy_on=False)
        p.put("docs/spec.md", GAP)
        code, said = tool("prepare", p.repo)
        self.assertEqual(code, 0, said)
        self.assertEqual(autonomy.entries(p.repo), [])

    def never(self, p: tc._Product, covers: str, changed: Sequence[str]) -> None:
        self.give(p, covers)
        said = self.refused(p, "prepare", "--critical", "no")
        for line in changed:
            self.assertIn(line, said)

    def test_a_locked_test_needs_its_own_name(self) -> None:
        p = self.handed()
        p.put(LOCKED, "ASSERTED = 2\n")
        self.never(p, "spec-gaps", [f"modified pre-existing test: {LOCKED}"])
        self.give(p, "locked-tests")
        code, said = tool("prepare", p.repo, "--critical", "no")
        self.assertEqual(code, 0, said)
        self.assertEqual([e["action"] for e in self.did(p)], ["locked-tests"])

    def test_the_charter_a_deleted_file_and_a_config_are_never_covered(self) -> None:
        for name, text, line in (("docs/charter.md", "changed\n", "modified contract doc: docs/charter.md"),
                                 (LOCKED, None, f"deleted or replaced protected/baseline file: {LOCKED}"),
                                 ("docs/spec.md", None, "deleted or replaced protected/baseline file: docs/spec.md"),
                                 ("CLAUDE.md", "# Other\n", "modified protected agent config: CLAUDE.md")):
            with self.subTest(name=name, text=text):
                p = self.handed()
                m = p.milestone()
                if text is None:
                    (p.repo / name).unlink()
                else:
                    p.put(name, text)
                self.give(p, BOTH)
                with self.assertRaises(handoff.HandoffError) as refusal:
                    autonomy.check_locked(p.repo, m, "", critical="no", spec_closed=True)
                self.assertIn(line, str(refusal.exception))

    def test_the_run_never_uses_the_go(self) -> None:
        p = self.handed()
        p.put(LOCKED, "ASSERTED = 2\n")
        self.give(p, BOTH)
        self.assertIn("a locked test changed", autonomy.run_waits(p.repo, {**p.milestone(), "state": "scenarios"}))

    def test_answer_passes_critical_on(self) -> None:
        p = self.handed()
        store = handoff.MilestoneStore(p.repo)
        store.mark_state("needs-user")
        p.put(LOCKED, "ASSERTED = 2\n")
        self.give(p, "locked-tests")
        self.refused(p, "answer", "--text", "go on")
        code, said = tool("answer", p.repo, "--text", "go on", "--critical", "no")
        self.assertEqual(code, 0, said)
        self.assertEqual([e["action"] for e in self.did(p)], ["locked-tests"])

    def test_a_go_changes_nothing_about_what_deliver_refuses(self) -> None:
        p = self.handed()
        p.put("docs/architecture.md", "# A\nCritical: yes, money\n")
        p.commit()
        self.give(p, BOTH)
        m = {**p.milestone(), "extra_checks": [{"round": 1}]}
        said = "\n".join(deliver.against(p.repo, m, "extra-check", "no", ""))
        self.assertIn("docs/architecture.md says Critical: yes, money", said)
        self.assertIn("m1 has had its extra check", said)


if __name__ == "__main__":
    unittest.main()
