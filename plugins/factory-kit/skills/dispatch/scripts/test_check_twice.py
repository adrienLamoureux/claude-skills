"""The second look at a hidden check that failed twice, end to end through dispatcher.py, with fake_cli.py as claude
and AGY.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_check_twice.py
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from typing import List
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_session
import check_twice
import contractor
import dispatcher
import staffing
import test_check_reader as tcr
import test_contractor as tc
import test_dispatcher as td
from test_autonomy import tool

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

ASKED = "You find out who is wrong when a hidden check failed twice."
BAD = "print('SCENARIO: 6 boats expected  # EXAM-MARK')\nraise SystemExit(1)\n"
STILL_BAD = "raise SystemExit(1)  # EXAM-MARK\n"
CORRECTS = {"files": {"s1.py": "pass\n"}, "text": "s1.py was wrong  # ANSWER-MARK\nFAULT m1/s1: check"}
# The steps of a run up to the delivery of round 2: spec, checks, AGY, verify (rejected), AGY.
TO_ROUND_2 = "5"
PRODUCT = "- m1/s1: a separate checker compared the check with the spec, and the product is wrong."
UNCLEAR = "- m1/s1: the spec is unclear here, so ask in .handoff/questions.md before changing anything."


class Repeated(unittest.TestCase):
    @staticmethod
    def line(head: str, *ids: str, ok: bool = False, mid: str = "m2") -> dict:
        failed = [text for cid in ids for text in (f"- {cid}: a title", "  SCENARIO: - m9/no: not a header")]
        return {"milestone": mid, "ok": ok, "failed": failed, **({"head": head} if head else {})}

    def test_what_fails_twice(self) -> None:
        a, b = self.line("a", "m2/one"), self.line("b", "m2/one")
        cases = {
            "two commits": ([a, b], ["m2/one"]),
            "one verify": ([a], []),
            "the same commit twice": ([a, a], []),
            "a second run of a commit is skipped": ([a, b, b], ["m2/one"]),
            "no commit counts as another": ([self.line("", "m2/one"), self.line("", "m2/one")], ["m2/one"]),
            "a pass in between": ([a, self.line("b", ok=True), self.line("c", "m2/one")], []),
            "a pass at the end": ([a, b, self.line("c", ok=True)], []),
            "only the latest earlier one": ([a, self.line("b", "m2/two"), self.line("c", "m2/one")], []),
            "an earlier milestone's check": ([self.line("a", "m1/old"), self.line("b", "m1/old")], ["m1/old"]),
            "two different ids": ([self.line("a", "m2/one"), self.line("b", "m2/two")], []),
            "no app and no manifest": ([self.line("a", "app", "m2"), self.line("b", "app", "m2")], []),
            "another milestone's lines": ([self.line("a", "m2/one", mid="m1"), b], []),
        }
        for name, (lines, ids) in cases.items():
            with self.subTest(name):
                self.assertEqual(check_twice.repeated(lines, "m2"), ids)


class _Twice(tcr._Reader):
    def ready(self, *, autonomy_on: bool = True, check: str = BAD, twice: dict = CORRECTS) -> tc._Product:
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", autonomy_on)
        self.tools(p, check=check, twice=twice)
        return p

    def tools(self, p: tc._Product, *, check: str = BAD, twice: dict = CORRECTS, **more: object) -> None:
        p.scenario({**td._delivery(check), "twice": twice, **more})

    def sessions(self, p: tc._Product) -> list:
        return [c for c in p.calls("claude") if any(a.startswith(ASKED) for a in c["argv"])]

    def asked(self, p: tc._Product) -> str:
        return next(a for a in self.sessions(p)[-1]["argv"] if a.startswith(ASKED))

    def said(self, p: tc._Product, mid: str = "m1") -> List[str]:
        mark = f" check-twice \u2014 {mid}: "
        return [line.split(mark)[1] for line in p.text(".factory/notify.log").splitlines() if mark in line]

    def state_dir(self, p: tc._Product, mid: str = "m1") -> Path:
        return contractor.box.checks_root(p.repo) / mid

    def ledger(self, p: tc._Product, mid: str = "m1") -> dict:
        path = self.state_dir(p, mid) / "twice.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def where(self, p: tc._Product) -> tuple:
        m = p.milestone()
        return m["state"], m["round"], len(m["history"])


class Twice(_Twice):
    def test_a_faulty_check_is_corrected_and_no_round_is_spent(self) -> None:
        for rounds in (3, 2):  # 2: the failure is in the last round, which would end in needs-user
            with self.subTest(max_rounds=rounds):
                p = self.ready()
                for path in (p.repo / ".factory/record.json", p.repo / ".handoff/milestone.json"):
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data["milestones"][0]["max_rounds"] = rounds
                    path.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(p.run(), 0)
                self.assertEqual((p.milestone()["state"], p.milestone()["round"]), ("accepted", 2))
                self.assertEqual((len(p.calls("agy")), len(self.sessions(p))), (2, 1))
                self.assertEqual(self.ledger(p), {"m1/s1": {"round": 2, "fault": "check"}})
                self.assertEqual(self.said(p), [
                    "1 check file(s) corrected after m1/s1 failed twice; verifying again, no round spent"])
                self.assertEqual((self.state_dir(p) / "check-twice-was/m1/s1.py").read_text(encoding="utf-8"), BAD)

    def test_the_session_is_told_where_to_look_and_may_write_only_the_checks(self) -> None:
        p = self.ready()
        self.assertEqual(p.run(), 0)
        folder = (p.sroot / "m1").resolve()
        self.assertIn(f"- m1/s1: scenario s1 of {folder}/scenarios.json; its log is {folder}/runs/s1-2.log\n",
                      self.asked(p))
        argv = self.sessions(p)[0]["argv"]
        rules = argv[argv.index("--allowedTools") + 1:]
        self.assertEqual(rules, [f"Edit(/{folder}/**)", f"Read(/{folder}/**)", f"Read(/{p.repo / 'docs/spec.md'})"])
        self.assertEqual([(r["key"], r["outcome"]) for r in p.runs("check-tester")
                          if "twice" in r["key"]], [("m1:check-twice:2", "progressed")])
        heads = [json.loads(line)["head"] for line in p.text(".factory/verify.jsonl").splitlines()]
        self.assertEqual((len(heads), len(set(heads)), heads[1]), (3, 2, heads[2]))
        for name in (".factory/notify.log", ".factory/state.json", ".factory/runs.jsonl"):
            self.assertNotIn("MARK", p.text(name))

    def test_who_is_wrong_reaches_the_verdict(self) -> None:
        cases = (("FAULT m1/s1: product", "product", PRODUCT), ("- `FAULT m1/s1: spec`", "spec", UNCLEAR),
                 ("FAULT m1/s1: nobody", "unknown", None), ("FAULT m1/other: product", "unknown", None))
        for text, fault, line in cases:
            with self.subTest(text):
                p = self.ready(twice={"text": text})
                self.assertEqual(p.run("--max-steps", "6"), 0)
                self.assertEqual(self.where(p), ("rejected", 3, 2))
                self.assertEqual(self.ledger(p)["m1/s1"]["fault"], fault)
                verdict = p.text(".handoff/verdict.md")
                self.assertEqual(verdict.split("## Checked twice\n")[1:], [f"{line}\n"] if line else [])
                self.assertEqual(self.said(p), ["m1/s1 failed twice; no check was corrected"])

    def test_a_check_not_corrected_keeps_its_line_in_every_later_verdict(self) -> None:
        manifest = json.dumps({"version": 1, "scenarios": [
            {"id": sid, "title": sid, "run": f"python3 {sid}.py"} for sid in ("faulty", "right")]})
        delivery = td._delivery()
        delivery["scenarios"]["files"] = {"scenarios.json": manifest, "faulty.py": BAD, "right.py": BAD}
        for fault, line in (("product", PRODUCT), ("spec", UNCLEAR)):
            with self.subTest(fault):
                twice = {"files": {"faulty.py": "pass\n"},
                         "text": f"FAULT m1/faulty: check\nFAULT m1/right: {fault}"}
                wanted = [line.replace("m1/s1", "m1/right") + "\n"]
                p = self.ready()
                p.scenario({**delivery, "twice": twice})
                self.assertEqual(p.run("--max-steps", "7"), 0)  # verified again at once, then rejected
                self.assertEqual(self.where(p), ("rejected", 3, 2))
                self.assertEqual(p.text(".handoff/verdict.md").split("## Checked twice\n")[1:], wanted)
                self.assertEqual(p.run(), 0)  # round 3: no second look, the line stays
                self.assertEqual((self.where(p)[0], len(self.sessions(p))), ("needs-user", 1))
                self.assertEqual(p.text(".handoff/verdict.md").split("## Checked twice\n")[1:], wanted)

    def test_a_check_is_looked_at_once(self) -> None:
        p = self.ready(twice={"files": {"s1.py": STILL_BAD}, "text": "FAULT m1/s1: check"})
        self.assertEqual(p.run(), 0)
        self.assertEqual(self.where(p), ("needs-user", 3, 3))
        self.assertEqual((len(self.sessions(p)), len(p.calls("agy"))), (1, 3))
        self.assertNotIn("## Checked twice", p.text(".handoff/verdict.md"))

    def test_a_session_that_fails_holds_nothing_up_and_is_not_repeated(self) -> None:
        p = self.ready(twice={"files": {"s1.py": "pass\n"}, "text": "FAULT m1/s1: check", "exit": 1})
        self.assertEqual(p.run(), 0)
        self.assertEqual(self.where(p), ("needs-user", 3, 3))
        self.assertEqual((len(self.sessions(p)), self.ledger(p)["m1/s1"]["fault"]), (1, "unknown"))
        self.assertEqual((p.sroot / "m1/s1.py").read_text(encoding="utf-8"), BAD)
        self.assertEqual(self.said(p), [
            "m1/s1 failed twice and could not be looked at (the session failed); going on without it"])

    def test_with_the_switch_off_there_is_no_session(self) -> None:
        p = self.ready(autonomy_on=False)
        self.assertEqual(p.run(), 0)
        self.assertEqual(self.where(p), ("needs-user", 3, 3))
        self.assertEqual((self.sessions(p), self.said(p), self.ledger(p)), ([], [], {}))


class Cuts(_Twice):
    def to_round_2(self, **given: dict) -> tc._Product:
        p = self.ready(**given)
        self.assertEqual(p.run("--max-steps", TO_ROUND_2), 0)
        self.assertEqual(self.where(p), ("delivered", 2, 1))
        return p

    def read_anew(self) -> None:
        (Path(os.environ["FACTORY_KIT_HOME"]) / "capacity.json").unlink(missing_ok=True)

    def test_a_hold_spends_no_round(self) -> None:
        p = self.to_round_2()
        self.tools(p, claude_usage="Current session: 2% used\nCurrent week (all models): 80% used\n")
        self.read_anew()
        self.assertEqual(p.run(), 0)
        self.assertEqual((p.state()["status"], self.where(p)), ("sleeping", ("delivered", 2, 1)))
        self.assertEqual((self.sessions(p), self.ledger(p)), ([], {}))
        self.tools(p)
        self.read_anew()
        self.assertEqual(p.run(), 0)
        self.assertEqual(self.where(p)[:2], ("accepted", 2))

    def test_a_session_cut_by_a_pause_is_asked_again(self) -> None:
        p = self.to_round_2()
        pids, go = p.root / "pid", p.root / "go"
        self.tools(p, twice={**CORRECTS, "exit": 1, "wait": [str(pids), str(go)]})

        def pause(product: tc._Product) -> None:
            dispatcher.main(["pause", str(product.repo)])
            go.touch()

        self.asked_during(p, pids, pause)
        self.assertEqual((p.state()["status"], self.where(p), self.ledger(p)), ("paused", ("delivered", 2, 1), {}))
        self.tools(p)
        (p.repo / ".factory/pause").unlink(missing_ok=True)
        self.assertEqual(p.run(), 0)
        self.assertEqual(self.where(p)[:2], ("accepted", 2))

    def test_a_killed_session_is_undone_before_the_next_verify(self) -> None:
        p = self.to_round_2(twice={"files": {"s1.py": "pass  # half\n"}})
        with mock.patch.object(check_session, "_undo"):  # a kill: nothing of the dispatcher's own runs any more
            self.dies(p, check_session, "_judge")
        self.assertEqual((p.sroot / "m1/s1.py").read_text(encoding="utf-8"), "pass  # half\n")
        self.tools(p, twice={"text": "FAULT m1/s1: product"})
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual((p.sroot / "m1/s1.py").read_text(encoding="utf-8"), BAD)
        self.assertEqual(self.where(p), ("rejected", 3, 2))
        self.assertFalse((self.state_dir(p) / "check-twice-before").exists())


class AnEarlierMilestone(_Twice):
    def test_its_own_spec_goes_with_its_check(self) -> None:
        greets = ("import os, pathlib\n"
                  "assert 'hello' in pathlib.Path(os.environ['FACTORY_REPO'], 'app.py').read_text()\n")
        p = self.ready(check=greets)
        self.assertEqual(p.run(), 0)
        faults = p.root / "faults.md"
        faults.write_text("No full stop.\n", encoding="utf-8")
        self.assertEqual(tool("add-fix", p.repo, "--outcome", "Mend it", "--faults", faults, "--critical", "no")[0], 0)
        breaks = td._delivery()
        breaks["agy"]["files"]["app.py"] = "print('bye')\n"
        breaks["spec"] = {"files": {"docs/spec.md": "# S2\n- **R1**: greet again\n"}}
        p.scenario({**breaks, "twice": {"text": "FAULT m1/s1: product"}})
        self.assertEqual(p.run("--max-steps", "6"), 0)
        old = self.state_dir(p, "m2") / "specs/m1.md"
        self.assertEqual(old.read_text(encoding="utf-8"), "# S\n- **R1**: greet\n")
        self.assertIn(f"; the spec of m1 is {old}\n", self.asked(p))
        self.assertIn(f"Read(/{old})", self.sessions(p)[0]["argv"])
        self.assertIn(f"Edit(/{(p.sroot / 'm1').resolve()}/**)", self.sessions(p)[0]["argv"])
        self.assertIn(f"## Checked twice\n{PRODUCT}", p.text(".handoff/verdict.md"))
        self.assertEqual(self.ledger(p, "m2"), {"m1/s1": {"round": 2, "fault": "product"}})


if __name__ == "__main__":
    unittest.main()
