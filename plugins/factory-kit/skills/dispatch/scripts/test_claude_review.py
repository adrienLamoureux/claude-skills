"""Claude Code's reviews, the runs end to end with fake_cli.py: no real tool is ever started.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_claude_review.py
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest
from pathlib import Path
from typing import List
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agy_jobs
import claude_review
import dispatcher
import factory_tool
import handoff
import staffing
import test_contractor as tc
import test_dispatcher as td

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

OPENING = "You review code that another worker wrote."
MARK = "HIDDEN-MARK"


def _answer(*findings: dict) -> dict:
    block = json.dumps({"findings": list(findings), "summary": "Looked."})
    return {"text": f"Done.\n```json\n{block}\n```"}


MUST = {"level": "must-fix", "file": "app.py", "line": 1, "problem": "R1 has\nno test.", "right_when": "a test fails"}
SMALL = dict(MUST, level="smaller", line=0, problem="A name.")
DELIVER = {"files": {".handoff/delivery.md": "# Delivery\n"}, "milestone_state": "delivered"}
BRANCHY = "def pick(x):\n" + "".join(f"    if x == {n}:\n        return {n}\n" for n in range(12)) + "    return -1\n"
NEEDS_FIX = "import os, sys\nsys.exit(0 if os.path.exists(os.path.join(os.environ['FACTORY_REPO'], 'fixed.py')) else 1)\n"
SINCE = "- covers: only the commits since the last final review of this round\n"
RULES_PAGE = "# Review by Claude Code: m1 round 1, final (code rules, by script)\n\n- commits: "


def _prompt(call: dict) -> str:
    return call["argv"][call["argv"].index("-p") + 1]


def _sessions(p: tc._Product) -> List[dict]:
    return [call for call in p.calls("claude") if _prompt(call).startswith(OPENING)]


def _records(p: tc._Product) -> List[tuple]:
    return [(r["kind"], r["round"], r["fix"]) for r in p.milestone().get("claude_reviews", [])]


def _seeing(prompt, p: tc._Product, found: list):
    """`prompt`, noting what the findings file holds when AGY is told."""
    def told(*args):
        found.append(p.text(".handoff/claude-review.md"))
        return prompt(*args)
    return told


class _Reviews(tc._Case):
    def reviewing(self, *, contractor: bool = True) -> tc._Product:
        p = self.product(on=contractor)
        staffing.set_switch(p.repo, "claude_reviews", True)
        return p

    def batch(self, review: dict) -> tc._Product:
        """One build order that is about to be run, closed and reviewed."""
        p = self.reviewing()
        p.ordered({"01-a": tc._order()})
        p.scenario({"vibe": tc._build(), "agy_calls": [DELIVER], "review": review})
        return p


class Batch(_Reviews):
    def test_a_batch_is_reviewed_once_and_the_check_is_told(self) -> None:
        p = self.batch(_answer(MUST, SMALL))
        self.assertEqual(p.run("--max-steps", "2"), 0)  # the close with its review, then AGY's check
        self.assertEqual(len(_sessions(p)), 1)
        check = _prompt(p.calls("agy")[0])
        self.assertIn(f"{agy_jobs.REVIEWED} and do the pieces", check)
        self.assertNotIn(agy_jobs.OWN_LOOK, check)
        page = p.text(".handoff/claude-review.md")
        self.assertTrue(page.startswith("# Review by Claude Code: m1 round 1, batch 1\n\n- commits: "))
        self.assertIn("- must fix: 1, smaller: 1\n", page)
        self.assertIn("## Must fix\n1. `app.py:1` R1 has no test. Right when: a test fails\n\n## Smaller\n1. ", page)
        self.assertEqual(_records(p), [("batch", 1, "")])
        self.assertNotIn("no test", p.text(".factory/record.json"))
        kept = sorted(f.name.rsplit("-", 2)[0] for f in (p.repo.parent / "one.logs/reviews").iterdir())
        self.assertEqual(kept, ["m1-batch", "m1-batch"])
        self.assertEqual([(r["key"], r["backend"], r["outcome"]) for r in p.runs("reviewer")],
                         [("m1:review:1", "claude", "progressed")])
        self.assertIn(": claude-review \u2014 m1: Claude Code reviewed ", p.text(".factory/notify.log"))
        p.run("--max-steps", "1")  # the delivery is of the same two commits: no second session
        self.assertEqual(len(_sessions(p)), 1)

    def test_under_the_reserve_the_run_waits_and_nobody_reviews(self) -> None:
        p = self.batch(_answer())
        low = {"claude_usage": "Current session: 2% used\nCurrent week (all models): 90% used\n"}
        p.scenario({**json.loads(p.scenario_file.read_text()), **low})
        self.assertEqual(p.run("--max-steps", "2"), 0)
        self.assertEqual((_sessions(p), _records(p), p.calls("agy")), ([], [], []))
        self.assertEqual((p.state()["status"], p.milestone()["state"]), ("sleeping", "orders-ready"))
        (Path(os.environ["FACTORY_KIT_HOME"]) / "capacity.json").unlink()
        p.scenario({"agy_calls": [DELIVER], "review": _answer()})
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual((len(_sessions(p)), _records(p)), (1, [("batch", 1, "")]))

    def test_a_failed_review_is_a_failed_step(self) -> None:
        p = self.batch({"text": "boom", "exit": 1})
        wrong = ({"text": "boom", "exit": 1}, {"text": "All fine."}, _answer({"level": "x"}))
        for count, review in enumerate(wrong, 1):
            p.scenario({"vibe": tc._build(), "review": review})
            p.run("--max-steps", "1")
            self.assertEqual(json.loads(p.text(".factory/failures.json"))["count"], count)
            self.assertEqual((_records(p), p.milestone()["state"]), ([], "orders-ready"))
        self.assertEqual(p.state()["status"], "needs-user")
        self.assertEqual([r["outcome"] for r in p.runs("reviewer")], ["failed"] * 3)
        self.assertEqual((len(_sessions(p)), p.calls("agy")), (3, []))
        self.assertFalse((p.repo.parent / "one.logs/reviews").exists())


class Final(_Reviews):
    def test_final_must_fix_goes_back_once_in_the_same_round(self) -> None:
        p = self.reviewing()
        scenario = td._delivery()
        offer, found = p.repo / ".handoff/contractor.md", []
        steps = [scenario["agy"], {**scenario["agy"], "probe_read": str(offer)}]
        p.scenario({**scenario, "agy_calls": steps, "review": _answer(MUST)})
        self.assertEqual(p.run("--max-steps", "4"), 0)  # spec, checks, AGY, the delivery with its review
        self.assertEqual((p.milestone()["state"], _records(p)), ("orders-done", [("final", 1, "asked")]))
        staffing.set_switch(p.repo, "claude_reviews", False)  # AGY still finds what it is to fix
        with mock.patch.object(agy_jobs, "JOBS", tuple(
                dataclasses.replace(job, prompt=_seeing(job.prompt, p, found)) for job in agy_jobs.JOBS)):
            self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertIn("## Must fix\n1. ", found[0])
        staffing.set_switch(p.repo, "claude_reviews", True)
        self.assertEqual(p.run(), 0)
        self.assertEqual((p.milestone()["state"], p.milestone()["round"]), ("accepted", 1))
        self.assertEqual((len(_sessions(p)), _records(p)), (1, [("final", 1, "done")]))
        first, again = p.calls("agy")
        self.assertIn(agy_jobs.OFFERED, _prompt(first))
        self.assertTrue(_prompt(again).startswith("Fix the findings of the final review of milestone m1 (round 1)"))
        self.assertNotIn(agy_jobs.OFFERED, _prompt(again))
        self.assertNotIn("--conversation", again["argv"])
        self.assertTrue(p.calls("agy-probe")[0]["probe_read_blocked"])  # no contractor.md for a fix
        self.assertEqual([r["job"] for r in p.runs("engineering")], ["design", "review-fixes"])
        self.assertIn(": AGY has answered the final review of ", p.text(".factory/notify.log"))

    def test_a_finished_review_is_never_repeated_after_a_stop(self) -> None:
        p = self.reviewing(contractor=False)
        p.scenario({**td._delivery(), "review": _answer(MUST)})
        real, failed = handoff.MilestoneStore.save, []

        def save(store: handoff.MilestoneStore) -> None:
            if not failed and (store.current() or {}).get("claude_reviews"):
                failed.append(True)
                raise OSError("the disk is full")
            real(store)

        with mock.patch.object(handoff.MilestoneStore, "save", save):
            p.run()
        self.assertEqual((failed, _records(p), p.milestone()["state"]), ([True], [], "delivered"))
        self.assertEqual(p.run(), 0)
        self.assertEqual((p.milestone()["state"], _records(p)), ("accepted", [("final", 1, "done")]))
        self.assertEqual((len(_sessions(p)), len(p.runs("reviewer")), len(p.calls("agy"))), (1, 1, 2))

    def test_a_reopened_round_gets_its_own_final_review(self) -> None:
        p = self.reviewing(contractor=False)
        p.scenario({**td._delivery(), "review": _answer(MUST)})
        self.assertEqual(p.run("--max-steps", "4"), 0)  # sent back, then stuck before AGY could answer
        store = handoff.MilestoneStore(p.repo)
        store.mark_state("needs-user")
        store.reopen()
        p.scenario({**td._delivery(), "review": _answer()})
        self.assertEqual(p.run(), 0)
        self.assertTrue(_prompt(p.calls("agy")[1]).startswith("Deliver milestone m1"))  # no fix of the old round
        self.assertEqual((p.milestone()["state"], len(_sessions(p))), ("accepted", 2))
        self.assertEqual(_records(p), [("final", 1, "asked"), ("final", 1, "")])
        self.assertIn('- "app.py"', _prompt(_sessions(p)[1]))  # a full review
        self.assertNotIn(SINCE, p.text(".handoff/claude-review.md"))

    def test_a_change_the_checks_do_not_see_does_not_skip_the_review(self) -> None:
        p = self.reviewing(contractor=False)
        p.scenario({**td._delivery(), "review": _answer()})
        self.assertEqual(p.run("--max-steps", "3"), 0)  # delivered, not judged yet
        p.put("stray.py", "x = 1\n")
        p.git("add", "stray.py")
        (p.repo / "stray.py").unlink()
        self.assertTrue(p.git("status", "--porcelain"))  # in the index only
        self.assertEqual(p.run(), 0)
        self.assertEqual((p.milestone()["state"], len(_sessions(p))), ("accepted", 1))

    def test_a_suite_that_removes_a_stray_file_does_not_skip_the_review(self) -> None:
        p = self.reviewing(contractor=False)
        scenario = td._delivery()
        suite = "import os, unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n" \
                "        if os.path.exists('test.db'):\n            os.remove('test.db')\n"
        scenario["agy"]["files"]["tests/test_app.py"] = suite
        p.scenario({**scenario, "review": _answer(MUST)})
        self.assertEqual(p.run("--max-steps", "3"), 0)  # delivered, not judged yet
        p.put("test.db", "stray\n")
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertFalse((p.repo / "test.db").exists())
        self.assertEqual((p.milestone()["state"], _records(p)), ("orders-done", [("final", 1, "asked")]))
        self.assertEqual(len(_sessions(p)), 1)

    def test_a_question_while_fixing_keeps_the_findings_named(self) -> None:
        p = self.reviewing(contractor=False)
        scenario = td._delivery()
        asks = {"files": {".handoff/questions.md": "- Q1: Which name?\n"}, "milestone_state": "needs-clarification"}
        p.scenario({**scenario, "agy_calls": [scenario["agy"], asks], "review": _answer(MUST),
                    "clarify": {"files": {".handoff/answers.md": "Ada.\n"}}})
        self.assertEqual(p.run(), 0)
        self.assertTrue(_prompt(p.calls("agy")[2]).startswith("Fix the findings of the final review of milestone m1"))
        self.assertEqual((p.milestone()["state"], _records(p)), ("accepted", [("final", 1, "done")]))

    def test_final_review_works_with_the_contractor_off(self) -> None:
        p = self.reviewing(contractor=False)
        p.scenario({**td._delivery(), "review": _answer()})
        with mock.patch.object(claude_review, "MAX_DIFF", 10):
            self.assertEqual(p.run(), 0)
        self.assertEqual((p.milestone()["state"], _records(p)), ("accepted", [("final", 1, "")]))
        self.assertEqual((len(_sessions(p)), len(p.calls("agy"))), (1, 1))
        self.assertIn('## Left out of factory-review.diff for its size: read them here\n- "', _prompt(_sessions(p)[0]))
        self.assertIn("## Must fix\nnone\n\n## Smaller\nnone\n", p.text(".handoff/claude-review.md"))

    def test_the_reviewer_sees_nothing_hidden_and_writes_nothing(self) -> None:
        p = self.reviewing(contractor=False)
        scenario = td._delivery()
        scenario["agy"]["files"].update({".handoff/verdict.md": MARK, "CLAUDE.md": MARK})
        scenario["scenarios"]["files"]["hidden.txt"] = MARK
        p.scenario({**scenario, "review": _answer()})
        check = p.repo.parent / "one.logs/checks/m1/answer.md"
        check.parent.mkdir(parents=True)
        check.write_text(MARK)
        real, seen = dispatcher._run_session, {}

        def looking(argv, cwd, *rest):
            if any(str(word).startswith(OPENING) for word in argv):
                seen.update({str(f.relative_to(cwd)): f.read_text() for f in Path(cwd).rglob("*") if f.is_file()})
            return real(argv, cwd, *rest)

        with mock.patch.object(dispatcher, "_run_session", looking):
            self.assertEqual(p.run("--max-steps", "4"), 0)  # the fourth is the delivery: its review comes first
        argv = _sessions(p)[0]["argv"]
        self.assertIn("print('hello')", seen[claude_review.DIFF_FILE])
        self.assertNotIn(MARK, "".join([*argv, *seen, *seen.values()]))
        self.assertNotIn("--allowedTools", argv)  # no rule that lets it write
        hidden = argv[argv.index("--disallowedTools") + 1:]
        self.assertIn(f"Read(/{os.path.realpath(p.sroot)}/**)", hidden)
        self.assertIn("--safe-mode", argv)
        self.assertEqual([argv[argv.index(o) + 1] for o in ("--model", "--effort")], ["sonnet", "high"])
        self.assertFalse((p.repo.parent / "one.logs/contractor/copy").exists())


class Rules(_Reviews):
    def sent_back(self) -> tc._Product:
        """A delivery that breaks the code rules, once AGY has marked it delivered."""
        p = self.reviewing(contractor=False)
        scenario = td._delivery()
        scenario["agy"]["files"]["app.py"] = BRANCHY
        p.scenario({**scenario, "review": _answer()})
        self.assertEqual(p.run("--max-steps", "4"), 0)
        self.assertEqual((p.milestone()["state"], p.milestone()["round"]), ("orders-done", 1))
        self.assertEqual((_records(p), _sessions(p)), ([("rules", 1, "asked")], []))
        return p

    def test_broken_rules_go_back_before_any_review_and_then_to_the_checks(self) -> None:
        p = self.sent_back()
        page = p.text(".handoff/claude-review.md")
        self.assertTrue(page.startswith(RULES_PAGE), page)
        self.assertIn("## Must fix\n1. ", page)
        self.assertIn("app.py", page)
        self.assertEqual(p.run("--max-steps", "2"), 0)  # AGY mends nothing: the checks judge the delivery
        self.assertTrue(_prompt(p.calls("agy")[1]).startswith("Fix the findings of the final review of milestone m1"))
        self.assertEqual((p.milestone()["state"], p.milestone()["round"]), ("rejected", 2))
        self.assertEqual((_records(p), _sessions(p)), ([("rules", 1, "done")], []))
        self.assertIn("answered the check of the code rules of ", p.text(".factory/notify.log"))

    def test_a_finding_allowed_without_a_commit_is_reviewed(self) -> None:
        p = self.sent_back()
        self.assertEqual(factory_tool.main(["allow", str(p.repo), "--present", "--reason", "fine here"]), 0)
        handoff.MilestoneStore(p.repo).mark_state("delivered")  # of the two commits the script looked at
        self.assertEqual(p.run(), 0)
        self.assertEqual((p.milestone()["state"], len(_sessions(p))), ("accepted", 1))
        self.assertEqual(_records(p), [("rules", 1, "done"), ("final", 1, "")])


class AfterAVerdict(_Reviews):
    def test_a_batch_review_of_the_new_commits_is_not_the_final_one(self) -> None:
        p = self.reviewing()
        store = handoff.MilestoneStore(p.repo)
        store.current()["max_rounds"] = 1
        store.save()
        delivery = td._delivery(NEEDS_FIX)
        order = tc._order(allow=("fixed.py",), proof='python3 -c "import fixed"')
        ordered = {"files": {".handoff/work-orders/01-fix.json": order}, "milestone_state": "orders-ready"}
        calls = [delivery["agy"], ordered, DELIVER, DELIVER]  # AGY commits nothing after its first delivery
        p.scenario({**delivery, "agy_calls": calls, "review": _answer()})
        p.run()
        self.assertEqual((p.milestone()["state"], len(_sessions(p))), ("needs-user", 1))
        self.assertEqual(factory_tool.main(["answer", str(p.repo), "--text", "go on"]), 0)
        p.scenario({**delivery, "agy_calls": calls, "vibe": tc._build("FIXED = 1\n", "fixed.py"),
                    "review": _answer(MUST)})
        self.assertEqual(p.run(), 0)
        self.assertEqual((p.milestone()["state"], len(_sessions(p))), ("accepted", 3))
        self.assertEqual(_records(p), [("final", 1, ""), ("batch", 1, ""), ("final", 1, "done")])
        self.assertTrue(_prompt(p.calls("agy")[3]).startswith("Fix the findings of the final review of milestone m1"))

    def test_a_review_in_the_same_round_covers_only_the_new_commits(self) -> None:
        for rewritten in (False, True):
            with self.subTest(rewritten=rewritten):
                p = self.reviewing(contractor=False)
                store = handoff.MilestoneStore(p.repo)
                store.current()["max_rounds"] = 1
                store.save()
                p.scenario({**td._delivery(NEEDS_FIX), "review": _answer()})
                p.run()
                self.assertEqual((p.milestone()["state"], len(_sessions(p))), ("needs-user", 1))
                if rewritten:  # the reviewed commit is no longer part of HEAD
                    handoff.git(p.repo, *factory_tool.GIT_ID, "commit", "-q", "--amend", "-m", "rewritten")
                p.put("fixed.py", "FIXED = 1\n")
                p.commit()
                self.assertEqual(factory_tool.main(["deliver", str(p.repo), "--on-word", "check it again"]), 0)
                self.assertEqual(p.run(), 0)
                self.assertEqual((p.milestone()["state"], len(_sessions(p))), ("accepted", 2))
                prompt = _prompt(_sessions(p)[1])
                self.assertIn('- "fixed.py"', prompt)
                self.assertEqual('- "app.py"' in prompt, rewritten)
                page = p.text(".handoff/claude-review.md")
                self.assertEqual(SINCE in page, not rewritten)


if __name__ == "__main__":
    unittest.main()
