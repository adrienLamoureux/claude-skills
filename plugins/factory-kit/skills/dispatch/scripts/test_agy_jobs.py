"""AGY's jobs: which conversation a session goes on with, what it is told, and the check's report.

The harness is test_contractor.py's, with fake_cli.py as agy and Vibe: never the real tools.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Optional, Tuple
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agy_jobs
import handoff
import test_contractor as tc
from test_contractor import _build, _Case, _order, _Product

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

OLD = "conv-of-the-design"
REPORT = ".handoff/check-report.md"
DELIVER = {"files": {".handoff/delivery.md": "# Delivery\n"}, "milestone_state": "delivered",
           "conversation_id": "conv-new"}


def _prompt(call: dict) -> str:
    return call["argv"][call["argv"].index("-p") + 1]


def _resumed(call: dict) -> Optional[str]:
    argv = call["argv"]
    return argv[argv.index("--conversation") + 1] if "--conversation" in argv else None


def _talked(p: _Product, state: Optional[str] = None) -> None:
    """The record holds the conversation of an earlier session, and, when given, this state."""
    store = handoff.MilestoneStore(p.repo)
    store.current()["engineering_conversation_id"] = OLD
    store.save()
    if state:
        store.mark_state(state)


class _Jobs(_Case):
    def batch(self, orders: dict, step: dict = DELIVER, vibe: Optional[dict] = None) -> _Product:
        """A product whose batch is run and closed and then goes to one AGY session, which does `step`."""
        p = self.product()
        p.ordered(orders)
        _talked(p)
        p.scenario({"agy_calls": [step], "vibe": vibe or _build()})
        return p

    def session(self, p: _Product, steps: str = "2") -> Tuple[dict, dict]:
        """Run; the one AGY call and its runs.jsonl line."""
        self.assertEqual(p.run("--max-steps", steps), 0)
        (call,), (line,) = p.calls("agy"), p.runs("engineering")
        return call, line


class Conversations(_Jobs):
    def test_the_check_of_a_batch_starts_a_new_conversation(self) -> None:
        p = self.batch({"01-a": _order()})
        call, line = self.session(p)
        self.assertIsNone(_resumed(call))
        self.assertTrue(_prompt(call).startswith("Check and join milestone m1 (round 1)"))
        self.assertEqual((line["job"], line["conversation_id"], line["key"]), ("check", "conv-new", "m1:engineer:1"))
        self.assertEqual(p.milestone()["engineering_conversation_id"], "conv-new")
        self.assertEqual(p.milestone()["state"], "delivered")

    def test_a_design_check_alone_goes_on_with_the_conversation(self) -> None:
        p = self.batch({"01-d": _order("design", read=("docs/spec.md",))}, vibe={"text": "APPROVED"})
        call, line = self.session(p)
        self.assertEqual((_resumed(call), line["job"]), (OLD, "design-answer"))
        self.assertTrue(_prompt(call).startswith("Go on with milestone m1 (round 1)"))
        self.assertNotIn("agy-check", p.text(".factory/notify.log"))

    def test_a_rejection_and_an_answered_question_go_on_with_the_conversation(self) -> None:
        for state, job, start in (("rejected", "remediate", "Remediate milestone m1"),
                                  ("ready-for-engineering", "design", "Deliver milestone m1")):
            with self.subTest(job):
                p = self.product()
                p.ordered({})
                p.put(".handoff/answers.md", "Yes.\n")
                _talked(p, state)
                p.scenario({"agy_calls": [DELIVER]})
                call, line = self.session(p, "1")
                self.assertEqual((_resumed(call), line["job"]), (OLD, job))
                self.assertTrue(_prompt(call).startswith(start))
                self.assertIn("Also read .handoff/answers.md.", _prompt(call))

    def test_research_goes_on_with_the_conversation(self) -> None:
        p = self.product()
        _talked(p, "research")
        p.scenario({"agy_calls": [{"files": {".handoff/research.md": "# R\n"}, "milestone_state": "research-done"}]})
        call, line = self.session(p, "1")
        self.assertEqual((_resumed(call), line["job"]), (OLD, "research"))
        self.assertTrue(_prompt(call).startswith("Research milestone m1"))


class Table(_Jobs):
    def test_an_extra_first_row_is_used_for_its_state_with_no_other_change(self) -> None:
        extra = agy_jobs.Job("extra", ("orders-done",), True, lambda repo, m, told: "An extra job")
        p = self.batch({"01-a": _order()})
        with mock.patch.object(agy_jobs, "JOBS", (extra, *agy_jobs.JOBS)):
            call, line = self.session(p)
        self.assertEqual((_prompt(call), _resumed(call), line["job"]), ("An extra job", None, "extra"))

    def test_engineering_may_ask_for_a_change_from_every_state_that_starts_a_job(self) -> None:
        for job in agy_jobs.JOBS:
            self.assertLessEqual(set(job.states), set(handoff.ENGINEERING_MAY_ASK), job.name)

    def test_only_a_batch_of_design_orders_alone_keeps_the_conversation(self) -> None:
        cases = ((["design"], "design-answer"), (["design", "design"], "design-answer"),
                 (["design", "build"], "check"), (["design", ""], "check"), ([], "check"))
        for kinds, job in cases:
            with self.subTest(kinds=kinds):
                m = {"state": "orders-done", "orders": {"items": [{"kind": kind} for kind in kinds]}}
                self.assertEqual(agy_jobs.job_for(m).name, job)

    def test_the_check_is_told_exactly_this(self) -> None:
        job = agy_jobs.job_for({"state": "orders-done"})
        start = ("Check and join milestone m5 (round 1) in /repo: its work orders are back. You start fresh, so "
                 "everything you need is in files. Read .handoff/work-orders/results.md, "
                 ".handoff/work-orders/decisions.md (if present), .handoff/brief.md,")
        middle = " docs/architecture.md (if present), docs/charter.md, and docs/spec.md."
        work = (" Work on branch factory/m5 and do not design again. You own all engineering decisions. Check every "
                "change and finding yourself before you rely on it and do the pieces that came back to you. If pieces "
                "are still to be built, go on with them")
        end = (" and do not deliver yet; deliver only when every requirement of the milestone is built. Then write "
               ".handoff/app.json and .handoff/delivery.md, commit cleanly, and mark delivered. Whatever state you end "
               "in, first write .handoff/check-report.md for the Client, at most 40 lines: what you checked and in "
               "which commits, what you changed, what is still open, who reviewed what.")
        self.assertEqual(job.prompt(Path("/repo"), {"id": "m5", "round": 1}, agy_jobs.Told()),
                         start + middle + work + end + agy_jobs.BLOCKED + agy_jobs.COMMAND_LIMITS)
        self.assertEqual(
            job.prompt(Path("/repo"), {"id": "m5", "round": 2}, agy_jobs.Told(has_answers=True, offered=True)),
            start.replace("(round 1)", "(round 2)") + " .handoff/verdict.md," + middle
            + " Also read .handoff/answers.md." + work + ", more work orders included," + end
            + agy_jobs.BLOCKED + agy_jobs.OFFERED + agy_jobs.COMMAND_LIMITS)


class Report(_Jobs):
    def copies(self, p: _Product) -> dict:
        folder = p.repo.parent / "one.logs" / "agy-checks"
        return {f.name: f.read_text(encoding="utf-8") for f in folder.iterdir()} if folder.exists() else {}

    def test_it_is_copied_out_of_reach_and_told_without_a_word_of_it(self) -> None:
        said = "REPORT-MARK é\n" + "x" * agy_jobs.MAX_CHECK
        step = {**DELIVER, "files": {**DELIVER["files"], REPORT: said}}
        p = self.batch({"01-a": _order()}, step)
        self.session(p)
        self.assertEqual(self.copies(p), {"m1-r1-b1.md": said[:agy_jobs.MAX_CHECK]})
        notices = p.text(".factory/notify.log")
        self.assertIn("agy-check \u2014 m1: the check is in .handoff/check-report.md\n", notices)
        self.assertNotIn("REPORT-MARK", notices)
        self.assert_clean(p)

    def test_an_old_one_is_gone_before_the_session_and_a_missing_one_fails_nothing(self) -> None:
        p = self.batch({"01-a": _order()})
        report = p.repo / REPORT
        report.write_text("OLD\n", encoding="utf-8")
        p.scenario({"agy_calls": [{**DELIVER, "probe_read": str(report)}], "vibe": _build()})
        self.session(p)
        self.assertTrue(p.calls("agy-probe")[0]["probe_read_blocked"])  # it was not there to be read
        self.assertIn("agy-check \u2014 m1: the check left no report\n", p.text(".factory/notify.log"))
        self.assertEqual(self.copies(p), {})
        self.assertEqual((p.milestone()["state"], p.state()["failures"]), ("delivered", 0))
        self.assertFalse((p.repo / ".factory/failures.json").exists())


if __name__ == "__main__":
    unittest.main()
