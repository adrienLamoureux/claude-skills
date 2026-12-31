"""One more session in a try whose only fault is the code rules: when it starts, what it is given, what is kept of it.

The harness is test_contractor.py's, with fake_cli.py as Vibe and Claude Code: never the real tools.
"""
from __future__ import annotations

import dataclasses
import sys
import time
import unittest
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parent))

import contractor_box as box
import handoff
import order_sessions
import rule_fix
import staffing
import work_orders
from test_contractor import (PLAN_REFUSAL, _build, _Case, _order, _Product, _refuse_vibe, _room, setUpModule,
                             tearDownModule)

LONG = "def big():\n" + "    pass\n" * 59
FINDING = "function-length:lib/util.py:big (line 1): 60, limit 50, was 0"
BROKEN = "1 code rule(s) were broken"
TOKENS = {"input": 20, "cache_write": 0, "cache_read": 10, "output": 5}  # of one session of the fake
BOTH = {key: 2 * value for key, value in TOKENS.items()}


def _used(tokens: int) -> dict:
    return {"outcome": "finished", "usage": {"input_tokens": tokens, "cached_input_tokens": 0, "output_tokens": 0}}


class SecondSession(_Case):
    def built(self, *calls: dict) -> _Product:
        """One build order, the sessions of Vibe in turn, and one step."""
        p = self.product()
        p.ordered({"01-a": _order()})
        p.scenario({"vibe_calls": list(calls)})
        self.assertEqual(p.run("--max-steps", "1"), 0)
        return p

    def test_a_long_function_is_mended_in_the_same_try(self) -> None:
        p = self.built({**_build(LONG), "text": "FIRST"}, {**_build(), "text": "SECOND"})
        item = p.items()[0]
        self.assertEqual((item["status"], item["attempts"], item["note"]), ("done", 1, ""))
        self.assertEqual([(r["outcome"], r["rules_found"], r["tokens"]) for r in p.runs()], [("progressed", 1, BOTH)])
        self.assertEqual(p.text("lib/util.py"), "VALUE = 2\n")
        first, second = p.calls("vibe")
        heading = f"### {work_orders.WORDS_HEADING}"
        self.assertNotIn(heading, first["prompt"])
        self.assertIn(rule_fix.SECTION, second["prompt"])
        self.assertIn(f"{heading}\n\n    {FINDING}\n\n", second["prompt"])
        self.assertEqual(second["prompt"].count("function-length"), 1)
        given = second["argv"]
        self.assertEqual(int(given[given.index("--max-tokens") + 1]), 8_000_000 - sum(TOKENS.values()))
        limit = int(given[given.index("--time-limit") + 1])
        self.assertTrue(rule_fix.MIN_LEFT_S <= limit < 1200, limit)
        self.assert_clean(p)

    def test_no_second_session_when_more_is_wrong_or_too_little_is_left(self) -> None:
        long = _build(LONG)
        cases = {
            "hooks in the copy": {"files": {**long["files"], ".vibe/hooks.toml": "x = 1\n"}},
            "tokens used up": {**long, "export": _used(8_000_000 - rule_fix.MIN_LEFT_TOKENS + 1)},
            "tokens unknown": {**long, "export": {"outcome": "finished"}},
            "a limit broken": {**long, "export": {"outcome": "turn_limit"}, "exit": 3},
            "the order called impossible": {**long, "text": "CANNOT DO: no"},
            "a test called wrong": {**long, "text": "TEST WRONG: no"},
        }
        for why, step in cases.items():
            with self.subTest(why=why):
                p = self.built(step, step)
                calls = 1 if why == "the order called impossible" else 2  # one per try
                self.assertEqual(len(p.calls("vibe")), calls)
                self.assertEqual([("rules_found" in r) for r in p.runs()], [False] * calls)

    def test_a_second_session_at_a_limit_hides_no_finding_and_says_nothing_of_its_own(self) -> None:
        cut = {**_build(LONG), "text": "SECOND", "export": {**_used(30), "outcome": "turn_limit"}, "exit": 3}
        p = self.product()
        p.ordered({"01-a": _order()})
        p.scenario({"vibe_calls": [{**_build(LONG), "text": "FIRST"}, cut] * 2})
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual([(r["why"], r["rules_found"]) for r in p.runs()], [(BROKEN, 1)] * 2)
        results = p.text(".handoff/work-orders/results.md")
        self.assertIn("FIRST", results)
        self.assertNotIn("SECOND", results)

    def test_a_second_session_that_ends_the_step_is_passed_on(self) -> None:
        p = self.built(_build(LONG), {"export": PLAN_REFUSAL, "exit": 2})
        self.assertEqual((len(p.calls("vibe")), p.items()[0]["attempts"], p.runs()), (2, 0, []))
        self.assert_clean(p)


class ClaudeCode(_Case):
    def stand_in(self, *calls: dict) -> _Product:
        p = self.product()
        p.ordered({"01-a": _order()})
        _refuse_vibe()
        p.env["FAKE_CLI_CLAUDE_COUNTER"] = str(p.root / "claude.count")  # not in the copy
        p.scenario({**_room(), "claude_calls": list(calls)})
        self.assertEqual(p.run("--max-steps", "1"), 0)
        return p

    def test_it_mends_its_own_work_too(self) -> None:
        p = self.stand_in(_build(LONG), _build())
        self.assertEqual([(i["status"], i["by"], i["attempts"]) for i in p.items()], [("done", "claude", 1)])
        self.assertEqual([(r["backend"], r["rules_found"]) for r in p.runs()], [("claude", 1)])

    def test_a_failed_second_session_leaves_the_findings_to_the_judging(self) -> None:
        p = self.stand_in(_build(LONG), {"exit": 1, "stderr": "SECOND"})
        self.assertEqual((p.runs()[0]["why"], p.runs()[0]["rules_found"]), (BROKEN, 1))
        self.assertNotIn("SECOND", p.text(".handoff/work-orders/results.md"))


class Again(_Case):
    """`rule_fix.again` on its own, for a Claude Code item."""

    def attempt(self, seconds_ago: int) -> tuple:
        """(the attempt, the time limits its sessions are given, the session to run)."""
        p = self.product()
        p.ordered({"01-a": _order()})
        limits: List[int] = []
        names = [f.name for f in dataclasses.fields(order_sessions.Ctx) if f.default is dataclasses.MISSING]
        ctx = dataclasses.replace(
            order_sessions.Ctx(**dict.fromkeys(names)), repo=p.repo, policy=staffing.load_policy(p.repo),
            stop=lambda: False, claude=lambda *a: limits.append(a[3]) or (True, "SECOND", {}))
        here = box.box_for(p.repo)
        order = work_orders.read_orders(p.repo)[0][0]
        a = order_sessions.Attempt(ctx, p.milestone(), {"by": "claude"}, order, here, "claude",
                                   time.time() - seconds_ago)
        a.before = box.fresh_copy(p.repo, here.copy)
        (here.copy / "lib/util.py").write_text(LONG, encoding="utf-8")

        def session(a: order_sessions.Attempt, prompt: str) -> tuple:
            ok, said, figures = order_sessions.claude_session(a.ctx, a.here, prompt, a.order.kind, a.program, [])
            return "", [], said, figures

        return a, limits, session

    def test_the_second_session_gets_the_time_that_is_left(self) -> None:
        a, limits, session = self.attempt(500)
        ctx = a.ctx
        first = ([], "FIRST", {"tokens": TOKENS, "cost_usd": 1.0})
        ended, reasons, answer, figures = rule_fix.again(a, first, session)
        self.assertEqual((ended, reasons, answer), ("", [], "FIRST"))
        self.assertEqual(figures, {"tokens": None, "cost_usd": None, "rules_found": 1})
        self.assertTrue(690 < limits[0] - order_sessions.SESSION_MARGIN_S <= 700, limits)
        self.assertIs(a.ctx, ctx)

    def test_a_timeout_of_the_shorter_session_names_the_setting(self) -> None:
        a, _, session = self.attempt(900)
        notices: List[str] = []
        a.ctx = dataclasses.replace(a.ctx, notify=lambda kind, text: notices.append(text),
                                    store=handoff.MilestoneStore(a.ctx.repo),
                                    claude=lambda *_: (False, f"{order_sessions.TIMED_OUT} 420 s", {}))
        rule_fix.again(a, ([], "FIRST", {"tokens": None, "cost_usd": None}), session)
        self.assertIn("claude_code.time_limit_s is 1200", notices[0])

    def test_too_little_time_or_an_export_that_stays_starts_nothing(self) -> None:
        first = ([], "FIRST", {"tokens": None, "cost_usd": None})
        late, limits, session = self.attempt(1200 - rule_fix.MIN_LEFT_S + 1)
        self.assertEqual(rule_fix.again(late, first, session), ("", *first))
        stuck, more, session = self.attempt(0)
        stuck.here.out.parent.mkdir(parents=True, exist_ok=True)
        stuck.here.out.write_text("not a folder", encoding="utf-8")
        self.assertEqual(rule_fix.again(stuck, first, session), ("", *first))
        self.assertEqual(limits + more, [])
        stuck.here.out.unlink()


if __name__ == "__main__":
    unittest.main()
