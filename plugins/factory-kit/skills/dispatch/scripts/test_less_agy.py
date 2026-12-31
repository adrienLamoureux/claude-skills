"""The brief's section, the stop after a step and the points limit, the runs end to end with fake_cli.py: no real tool
is ever started.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_less_agy.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from typing import List, Tuple
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import dispatcher
import handoff
import less_agy
import pause
import staffing
import test_contractor as tc
import test_dispatcher as td

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

BRIEF = "# Brief\n\n## Contract\n2. Engineering owns review.\n\n## Note from the Client\n\nKeep it small.\n"
NAMES = ("Reviews: Claude Code", "Failed orders: Claude Code", "Screen tests: the contractor",
         "New conversation after the design check")


def _named(brief: str) -> List[str]:
    return [name for name in NAMES if f"- **{name}.**" in brief]


def _week(left: float) -> dict:
    reset = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime((time.time() // 86400 + 6) * 86400))
    return {"windows": [{"name": name, "remaining_fraction": share, "reset_time": reset}
                        for name, share in (("five_hour", 0.85), ("gemini-weekly", left))]}


def _command(*argv: str) -> Tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        return dispatcher.main(list(argv)), out.getvalue()


class Brief(tc._Case):
    def test_the_brief_names_only_what_is_on(self) -> None:
        p = self.product(on=False)
        brief, findings = p.repo / ".handoff/brief.md", p.repo / ".handoff" / less_agy.REVIEW_FILE
        p.put(".handoff/brief.md", BRIEF)

        def told(*on: str, m: dict = {}) -> str:
            for name in staffing.LESS_AGY:
                staffing.set_switch(p.repo, name, name in on)
            less_agy.tell(p.repo, staffing.load_policy(p.repo), m)
            return brief.read_text(encoding="utf-8")

        self.assertEqual(told(), BRIEF)
        self.assertEqual(_named(told(*staffing.LESS_AGY)), [NAMES[0], NAMES[3]])  # the other two need the contractor
        staffing.set_contractor(p.repo, True)
        for switch, name in zip(staffing.LESS_AGY, NAMES):
            with self.subTest(switch=switch):
                self.assertEqual(_named(told(switch)), [name])
        whole = told(*staffing.LESS_AGY)
        self.assertEqual(_named(whole), list(NAMES))
        self.assertTrue(whole.startswith(f"{BRIEF}\n{less_agy.HEADING}\n\n{less_agy.LEAD}\n- **"))
        self.assertEqual(told(*staffing.LESS_AGY), whole)  # once, however often it is asked
        p.put(".handoff/claude-review.md", "findings\n")
        told("claude_reviews", m={"claude_reviews": [{}]})
        self.assertTrue(findings.exists())
        self.assertEqual(told(), BRIEF)
        self.assertFalse(findings.exists())
        brief.unlink()
        less_agy.tell(p.repo, staffing.load_policy(p.repo), {})
        self.assertFalse(brief.exists())

    def test_agy_finds_the_section_in_the_brief_of_its_step(self) -> None:
        p = self.product(on=False)
        staffing.set_switch(p.repo, "fresh_after_design", True)
        p.scenario(td._delivery())
        self.assertEqual(p.run(), 0)
        self.assertEqual(_named(p.text(".handoff/brief.md")), [NAMES[3]])


class Owed(unittest.TestCase):
    def test_an_answer_is_owed_only_to_a_final_review_of_this_round_and_batch(self) -> None:
        asked = {"kind": "final", "fix": "asked", "round": 1, "verdicts": 0, "orders": []}
        m = {"round": 1, "history": [], "claude_reviews": [asked]}
        self.assertTrue(less_agy.to_fix(m))
        self.assertTrue(less_agy.to_fix(dict(m, claude_reviews=[dict(asked, kind="rules")])))  # found by script
        batched =dict(m, orders={"round": 1, "batch": 1}, claude_reviews=[dict(asked, orders=[1, 1])])
        self.assertTrue(less_agy.to_fix(batched))
        for other in ({"round": 2}, {"history": [{}]}, {"orders": {"round": 1, "batch": 1}}, {"claude_reviews": []},
                      {"claude_reviews": [dict(asked, fix="done")]}, {"claude_reviews": [dict(asked, kind="batch")]},
                      {"claude_reviews": [asked, dict(asked, fix="")]}):
            with self.subTest(other=other):
                self.assertFalse(less_agy.to_fix(dict(m, **other)))


class Stop(tc._Case):
    def test_a_stop_request_lets_the_running_order_finish(self) -> None:
        p = self.product()
        p.ordered({"01-a": tc._order(), "02-b": tc._order(allow=("app.py",), proof='python3 -c "import app"')})
        p.scenario({"vibe_calls": [tc._build(), tc._build("print('hello')\n", "app.py")]})
        real, asked = dispatcher._run_session, []

        def while_vibe_works(argv, *rest):
            if "--prompt-file" in argv and not asked:
                asked.append(_command("stop-after-step", str(p.repo)))
            return real(argv, *rest)

        with mock.patch.object(dispatcher, "_run_session", while_vibe_works):
            self.assertEqual(p.run(), 0)
        self.assertEqual(asked, [(0, "stop asked: m1:order:1 and its running work order finishes first, then the run "
                                     "stops\n")])
        self.assertEqual([i["status"] for i in p.items()], ["done", "waiting"])
        self.assertEqual((p.state()["status"], p.state()["message"]), ("stopped", pause.STOPPED))
        self.assertIn(f": stopped \u2014 {pause.STOPPED}", p.text(".factory/notify.log"))
        self.assertFalse(pause.stop_requested(p.repo / ".factory"))
        self.assertFalse((p.repo / ".factory/failures.json").exists())
        self.assertEqual(_command("stop-after-step", str(p.repo))[0], 2)  # no run is at work: nothing is written
        self.assertFalse(pause.stop_requested(p.repo / ".factory"))
        self.assertEqual(p.run("--max-steps", "1"), 0)  # the next start goes on where it stopped
        self.assertEqual([i["status"] for i in p.items()], ["done", "done"])


    def test_a_request_left_by_a_run_that_ended_by_itself_ends_no_later_one(self) -> None:
        p = self.product()
        p.ordered({"01-a": tc._order()})
        p.scenario({"vibe": tc._build()})
        self.assertEqual(p.run("--max-steps", "0"), 0)
        pause.request_stop(p.repo / ".factory")  # asked while that run was at work, and never taken up
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual([i["status"] for i in p.items()], ["done"])
        self.assertFalse(pause.stop_requested(p.repo / ".factory"))


class Limit(tc._Case):
    def test_the_points_limit_ends_the_run_before_an_agy_step(self) -> None:
        p = self.product(on=False)
        home = Path(os.environ["FACTORY_KIT_HOME"])
        (home / staffing.STAFFING_FILE).write_text(json.dumps({"less_agy": {"milestone_limit": 0.30}}))
        p.scenario({**td._delivery("import sys\nsys.exit(1)\n"),
                    "usage_calls": [_week(0.90)], "usage": _week(0.55)})
        self.assertEqual(p.run(), 0)
        said = ("m1 has used at least 35 points of AGY Gemini's week; the limit is 30 (less_agy.milestone_limit). "
                "Raise or remove it, then start the run again")
        self.assertEqual((p.milestone()["state"], p.milestone()["round"]), ("rejected", 2))
        self.assertEqual((p.state()["status"], p.state()["message"]), ("stopped", said))
        self.assertIn(f": agy-limit \u2014 {said}", p.text(".factory/notify.log"))
        self.assertEqual(p.run(), 0)
        self.assertEqual(len(p.calls("agy")), 1)  # the step of round 1 only: none once the limit is reached
        self.assertFalse((p.repo / ".factory/failures.json").exists())

    def test_the_count_is_a_lower_bound(self) -> None:
        def run(start, end, reset="r1", mid="m1") -> dict:
            readings = [{"gemini-weekly": {"remaining_fraction": left, "reset_time": at}} if left is not None else None
                        for left, at in ((start, "r1"), (end, reset))]
            return {"key": f"{mid}:engineer:1", "quota_start": readings[0], "quota_end": readings[1]}

        runs = [run(0.50, 0.40), run(0.40, 0.45), run(0.10, 0.90, "r2"), run(0.90, None), run(0.9, 0.1, mid="m2")]
        self.assertAlmostEqual(staffing.milestone_used(runs, "m1"), 0.20)  # 10, 0, 10 across the reset, unknown
        moved = [run(0.45, 0.40, "r1, a second later")]  # the same week
        self.assertAlmostEqual(staffing.milestone_used(moved, "m1"), 0.05)


if __name__ == "__main__":
    unittest.main()
