"""The screen review before acceptance, end to end with fake_cli.py: no real tool is ever started.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_screen_review.py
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
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import autonomy
import factory_tool
import handoff
import screen_review
import staffing
import test_contractor as tc
import test_dispatcher as td

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

WEB_CHARTER = tc.CHARTER.replace('["python"]', '["node", "web"]')
OTHER_HEAD = "0" * 40
FAULTS = "The greeting is cut off in a narrow window.\n"


def _tool(*argv: object) -> Tuple[int, str]:
    """(exit code, all it printed) of one factory_tool.py command."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        return factory_tool.main([str(x) for x in argv]), out.getvalue()


class ScreenReview(tc._Case):
    def screens(self, check: str = "pass\n") -> tc._Product:
        """A web product whose delivery passes its script checks, unless the hidden `check` fails it."""
        with mock.patch.object(tc, "CHARTER", WEB_CHARTER):
            p = self.product(on=False)
        p.scenario(td._delivery(check))
        return p

    def waiting(self) -> tc._Product:
        p = self.screens()
        self.assertEqual(p.run(), 0)
        self.assertEqual(p.milestone()["state"], "delivered")
        return p

    def notices(self, p: tc._Product) -> list:
        return [x for x in p.text(".factory/notify.log").splitlines() if f": {screen_review.NOTICE} " in x]

    def done(self, p: tc._Product) -> list:
        return handoff.MilestoneStore(p.repo).done_ids()

    def test_a_run_waits_once_and_goes_on_after_a_pass(self) -> None:
        p = self.waiting()
        self.assertEqual(p.run(), 0)
        head = p.milestone()["last_verify"]["head"]
        message = (f"m1 round 1 passed the script checks and waits for a screen review of {head[:7]} "
                   "by Claude Code (verify skill, step 3)")
        self.assertEqual((p.state()["status"], p.state()["message"]), ("stopped", message))
        self.assertLessEqual(len(message), screen_review.MAX_SUMMARY)
        self.assertFalse((p.repo / ".factory/failures.json").exists())
        self.assertEqual(len(self.notices(p)), 1)
        self.assertIn(message, self.notices(p)[0])
        self.assertEqual((p.milestone()["state"], p.milestone()["screen_review"]["state"]), ("delivered", "asked"))
        before = len(p.text(".factory/verify.jsonl").splitlines())
        code, said = _tool("screen-review", p.repo, "--pass", "looks right in light and dark")
        self.assertEqual((code, said.splitlines()), (0, [
            f"screen review of m1 round 1 ({head[:7]}) recorded: passed", "start the run again to go on"]))
        self.assertEqual(p.run(), 0)
        self.assertEqual(len(p.text(".factory/verify.jsonl").splitlines()), before + 1)
        self.assertEqual(self.done(p), ["m1"])
        self.assertEqual(len(self.notices(p)), 1)

    def test_a_failing_delivery_is_rejected_without_a_review(self) -> None:
        p = self.screens("import sys\nsys.exit(1)\n")
        p.run()
        self.assertIn("REJECTED", p.text(".handoff/verdict.md"))
        self.assertEqual(self.notices(p), [])
        self.assertNotIn("screen_review", p.milestone())

    def test_a_forged_or_stale_review_does_not_count(self) -> None:
        p = self.waiting()
        head = p.milestone()["last_verify"]["head"]
        passed = {"round": 1, "head": head, "state": "passed", "summary": "ok", "t": 0.0}
        shared = json.loads(p.text(".handoff/milestone.json"))
        shared["milestones"][0]["screen_review"] = passed
        p.put(".handoff/milestone.json", json.dumps(shared))
        self.assertTrue(screen_review.missing(handoff.MilestoneStore(p.repo)))
        for record, missing in ((dict(passed, head=OTHER_HEAD), True), (dict(passed, round=2), True), (passed, False)):
            with self.subTest(record=record):
                store = handoff.MilestoneStore(p.repo)
                store.current()["screen_review"] = record
                store.save()
                self.assertEqual(screen_review.missing(handoff.MilestoneStore(p.repo)), missing)

    def test_faults_reject_with_only_the_faults(self) -> None:
        p = self.waiting()
        faults = p.root / "faults.md"
        faults.write_text(FAULTS, encoding="utf-8")
        code, said = _tool("screen-review", p.repo, "--faults", faults)
        self.assertEqual((code, said.splitlines()), (0, [
            "rejected m1: moved to round 2 (rejected)", "start the run again to go on"]))
        self.assertEqual(p.text(".handoff/verdict.md"),
                         f"# Client Verdict — m1 (round 1)\n\n**Status:** REJECTED\n\n## Screen review\n{FAULTS}")
        self.assertEqual((p.milestone()["round"], p.milestone()["state"]), (2, "rejected"))

    def refused(self, p: tc._Product, *argv: object) -> None:
        """Exit 2, and neither the record nor the verdict changes."""
        def kept() -> tuple:
            return p.text(".factory/record.json"), p.text(".handoff/verdict.md")

        before = kept()
        code, said = _tool("screen-review", p.repo, *(argv or ("--pass", "fine")))
        self.assertEqual((code, kept()), (2, before), said)

    def test_refusals_write_nothing(self) -> None:
        p = self.waiting()
        for summary in ("", "  ", "two\nlines", "x" * (screen_review.MAX_SUMMARY + 1)):
            with self.subTest(summary=summary):
                self.refused(p, "--pass", summary)
        faults = p.root / "faults.md"
        self.refused(p, "--faults", faults)  # no such file
        for raw in (b"", b"\n", b"\xff", b"x" * (screen_review.MAX_FAULTS_BYTES + 1), b"see one.scenarios/m1"):
            with self.subTest(raw=raw[:20]):
                faults.write_bytes(raw)
                self.refused(p, "--faults", faults)
        with open(p.repo / ".factory/lock", "a", encoding="utf-8") as lock:  # a dispatcher runs
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.refused(p)
        p.put("left.txt", "behind\n")
        self.refused(p)  # a dirty tree
        p.commit()
        self.refused(p)  # a commit that verify did not see
        store = handoff.MilestoneStore(p.repo)
        store.mark_state("ready-for-engineering")
        self.refused(p)  # not delivered

    def test_a_pass_keeps_the_smaller_faults_and_logs_it(self) -> None:
        p = self.waiting()
        head = p.milestone()["last_verify"]["head"]
        smaller = p.root / "smaller.md"
        smaller.write_text(FAULTS, encoding="utf-8")
        self.refused(p, "--faults", smaller, "--smaller", smaller)
        self.refused(p, "--pass", "fine", "--smaller", p.root / "none.md")
        self.assertEqual(autonomy.entries(p.repo), [])
        self.assertEqual(_tool("screen-review", p.repo, "--pass", "fine", "--smaller", smaller)[0], 0)
        kept = p.repo.parent / f"{p.repo.name}.logs/reviews/m1-screen-r1-{head[:8]}.md"
        self.assertEqual(kept.read_text(encoding="utf-8"), FAULTS)
        self.assertEqual([(e["action"], e["smaller"], e["head"]) for e in autonomy.entries(p.repo, "m1")],
                         [("screen-pass", str(kept), head)])

    def test_accept_needs_the_review_too(self) -> None:
        p = self.waiting()
        code, said = _tool("accept", p.repo)
        self.assertEqual(code, 2)
        self.assertIn("needs a screen review first", said)
        self.assertEqual(self.done(p), [])
        self.assertEqual(_tool("screen-review", p.repo, "--pass", "fine")[0], 0)
        self.assertEqual(_tool("accept", p.repo)[0], 0)
        self.assertEqual(self.done(p), ["m1"])

    def test_the_switch_off_accepts_at_once(self) -> None:
        p = self.screens()
        staffing.set_switch(p.repo, "screen_review", False)
        self.assertEqual(p.run(), 0)
        self.assertEqual((self.done(p), self.notices(p)), (["m1"], []))


if __name__ == "__main__":
    unittest.main()
