"""`add-fix`: what it refuses, where the milestone goes, and a run that accepts it, with fake_cli.py.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_fix_milestone.py
"""
from __future__ import annotations

import fcntl
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import autonomy
import fix_milestone
import hand_over
import handoff
import staffing
import test_contractor as tc
import test_dispatcher as td
from test_autonomy import tool

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

FAULTS = "The greeting has no full stop.\n"
OUTCOME = "Mend the greeting"
OLD_KEYS = ("id", "outcome", "state", "round", "max_rounds", "requirements", "baseline", "last_verify", "history",
            "engineering_conversation_id")


def _accept(p: tc._Product, *mids: str) -> None:
    store = handoff.MilestoneStore(p.repo)
    for m in store.milestones:
        if m["id"] in mids:
            m["state"] = "accepted"
    store.save()


def _append(p: tc._Product, mid: str, **changes: object) -> None:
    store = handoff.MilestoneStore(p.repo)
    item = handoff.new_milestone(mid, "Wave", 3)
    item.update(changes)
    store.milestones.append(item)
    store.save()


def _faults(p: tc._Product, text: str = FAULTS) -> Path:
    path = p.root / "faults.md"
    path.write_text(text, encoding="utf-8")
    return path


def _add(p: tc._Product, *extra: str, outcome: str = OUTCOME, faults: str = FAULTS) -> tuple:
    return tool("add-fix", p.repo, "--outcome", outcome, "--faults", _faults(p, faults), *extra)


def _order(p: tc._Product) -> list:
    return [m["id"] for m in handoff.MilestoneStore(p.repo).milestones]


class _Fix(tc._Case):
    def ready(self, *, autonomy_on: bool = True) -> tc._Product:
        """A product whose only milestone is accepted."""
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", autonomy_on)
        _accept(p, "m1")
        return p

    def refused(self, p: tc._Product, said_part: str, *extra: str, **given: str) -> None:
        record = p.text(".factory/record.json")
        code, said = _add(p, *extra, **given)
        self.assertEqual(code, 2, said)
        self.assertIn(said_part, said)
        self.assertEqual(p.text(".factory/record.json"), record)
        self.assertFalse((p.root / "one.logs/fixes").exists())
        self.assertEqual(autonomy.entries(p.repo), [])


class Refusals(_Fix):
    def test_a_run_that_holds_the_repo(self) -> None:
        p = self.ready()
        with open(p.repo / ".factory/lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.refused(p, "dispatcher holds", "--critical", "no")

    def test_the_switch_off_without_the_users_word(self) -> None:
        p = self.ready(autonomy_on=False)
        self.refused(p, "autonomy is off", "--critical", "no")
        self.assertEqual(_add(p, "--on-word", "repair it")[0], 0)

    def test_the_state_of_the_product(self) -> None:
        p = self.ready()
        self.refused(p, "a critical matter needs the user")
        p.put("loose.txt", "x")
        self.refused(p, "uncommitted changes", "--critical", "no")
        (p.repo / "loose.txt").unlink()
        fresh = self.product(on=False)
        staffing.set_switch(fresh.repo, "autonomy", True)
        self.refused(fresh, "no milestone is accepted", "--critical", "no")

    def test_a_started_milestone_is_finished_first(self) -> None:
        for changes in ({"state": "research"}, {"round": 2}, {"baseline": {"head": "x"}}, {"history": [{}]}):
            with self.subTest(changes=changes):
                p = self.ready()
                _append(p, "m2", **changes)
                self.refused(p, "finish it first", "--critical", "no")

    def test_the_outcome_and_the_faults(self) -> None:
        p = self.ready()
        for outcome in ("  ", "two\nlines", "x" * (fix_milestone.MAX_OUTCOME + 1)):
            with self.subTest(outcome=outcome[:10]):
                self.refused(p, "--outcome needs", "--critical", "no", outcome=outcome)
        for faults, why in (("", "empty"), ("see one.scenarios/m1", "hidden checks")):
            with self.subTest(why=why):
                self.refused(p, why, "--critical", "no", faults=faults)

    def test_repairs_do_not_follow_each_other_without_the_user(self) -> None:
        p = self.ready()
        self.assertEqual(_add(p, "--critical", "no")[0], 0)
        _accept(p, "m2")
        record = p.text(".factory/record.json")
        code, said = _add(p, "--critical", "no")
        self.assertEqual(code, 2, said)
        self.assertIn("already repairs", said)
        self.assertEqual(p.text(".factory/record.json"), record)
        self.assertEqual(_add(p, "--on-word", "once more")[0], 0)
        self.assertEqual(_order(p), ["m1", "m2", "m3"])

    def test_a_waiting_repair_counts_too(self) -> None:
        p = self.ready()
        self.assertEqual(_add(p, "--critical", "no")[0], 0)
        record = p.text(".factory/record.json")
        code, said = _add(p, "--critical", "no")
        self.assertEqual(code, 2, said)
        self.assertIn("already repairs", said)
        self.assertEqual(p.text(".factory/record.json"), record)
        self.assertEqual(_add(p, "--on-word", "one more")[0], 0)
        self.assertEqual(_order(p), ["m1", "m3", "m2"])


class Added(_Fix):
    def test_it_goes_last_when_all_are_accepted(self) -> None:
        p = self.ready()
        code, said = _add(p, "--critical", "no")
        self.assertEqual((code, said), (0, f"added m2 (fixes m1): {OUTCOME}; start the run again to go on\n"))
        m = handoff.MilestoneStore(p.repo).current()
        self.assertEqual((m["id"], m["kind"], m["fixes"], m["state"], m["round"]), ("m2", "fix", "m1", "spec", 1))
        kept = fix_milestone.reads(p.repo, m)[0]
        self.assertEqual(kept.read_text(encoding="utf-8"), FAULTS)
        self.assertIn(str(kept), fix_milestone.spec_note(p.repo, m))
        self.assertEqual([(e["action"], e["fixes"], e["faults"]) for e in autonomy.entries(p.repo, "m2")],
                         [("add-fix", "m1", str(kept))])
        self.assertEqual(json.loads(tool("status", p.repo, "--json")[1])["current"]["id"], "m2")
        page = hand_over.build(p.repo, 0)
        self.assertNotIn("every milestone is accepted", page)
        self.assertIn("dispatcher.py", page)
        kept.unlink()
        with self.assertRaises(handoff.HandoffError):
            fix_milestone.spec_note(p.repo, m)

    def test_it_goes_before_a_milestone_that_has_not_started(self) -> None:
        p = self.ready()
        _append(p, "m2")
        self.assertEqual(_add(p, "--critical", "no")[0], 0)
        self.assertEqual(_order(p), ["m1", "m3", "m2"])
        self.assertEqual(handoff.MilestoneStore(p.repo).current()["id"], "m3")


class Run(_Fix):
    def test_a_repair_milestone_is_accepted_like_any_other(self) -> None:
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", True)
        first = td._delivery()
        p.scenario(first)
        self.assertEqual(p.run("--max-steps", "7"), 0)
        self.assertEqual(handoff.MilestoneStore(p.repo).done_ids(), ["m1"])
        self.assertEqual(_add(p, "--critical", "no")[0], 0)
        second = td._delivery()
        second["spec"]["files"]["docs/spec.md"] = "# S\n- **R1**: greet with a full stop\n"
        second["agy"]["files"]["app.py"] = "print('hello.')\n"
        p.scenario(second)
        self.assertEqual(p.run("--max-steps", "7"), 0)
        store = handoff.MilestoneStore(p.repo)
        self.assertEqual(store.done_ids(), ["m1", "m2"])
        self.assertTrue((p.sroot / "m2/scenarios.json").is_file())
        passed = store.milestones[1]["last_verify"]["scenarios"]["passed"]
        self.assertEqual(sorted(x.split("/")[0] for x in passed), ["m1", "m2"])
        kept = str(fix_milestone.reads(p.repo, store.milestones[1])[0])
        with_faults = [c for c in p.calls("claude") if f"Read(/{kept})" in c["argv"]]
        self.assertEqual(len(with_faults), 1)

    def test_a_record_of_1_10_0_still_loads_and_runs(self) -> None:
        p = self.product(on=False)
        record = p.repo / ".factory/record.json"
        data = json.loads(record.read_text(encoding="utf-8"))
        data["milestones"] = [{key: m[key] for key in OLD_KEYS} for m in data["milestones"]]
        record.write_text(json.dumps(data), encoding="utf-8")
        m = handoff.MilestoneStore(p.repo).current()
        self.assertEqual((fix_milestone.spec_note(p.repo, m), fix_milestone.reads(p.repo, m)), ("", []))
        p.scenario(td._delivery())
        self.assertEqual(p.run("--max-steps", "7"), 0)
        self.assertEqual(handoff.MilestoneStore(p.repo).done_ids(), ["m1"])


if __name__ == "__main__":
    unittest.main()
