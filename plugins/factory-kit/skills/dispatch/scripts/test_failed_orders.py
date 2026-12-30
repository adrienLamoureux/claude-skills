"""Orders that Vibe failed, handed to Claude Code, and the design answer in a new conversation.

End to end through dispatcher.py, with fake_cli.py as claude, agy and Vibe: never the real tools.
"""
from __future__ import annotations

import dataclasses
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import order_rules
import order_sessions
import staffing
import test_agy_jobs as ta
import test_contractor as tc
import test_returned_orders as tr
import work_orders

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

PROOF = 'python3 -c "import lib.util as u; assert u.VALUE == 2"'
BUILT = {"files": {"lib/util.py": "VALUE = 2\n"}, "text": "Done."}
UNSET = object()


def _marked(critical: object = False) -> str:
    """An order with this `critical`, or without the key."""
    data = json.loads(tc._order(proof=PROOF))
    return json.dumps(data if critical is UNSET else {**data, "critical": critical})


class FailedOrders(tr._Returned):
    switched = True

    def product(self, *, on: bool = True) -> tc._Product:
        p = super().product(on=on)
        staffing.set_switch(p.repo, "claude_orders", self.switched)
        return p

    def builds(self, p: tc._Product) -> list:
        return [c for c in p.calls("claude") if c not in self.asked(p)]

    def ended(self, p: tc._Product) -> list:
        return [(i["status"], i.get("decision"), i.get("builder")) for i in p.items()]

    def test_an_order_vibe_failed_is_built_by_claude_code(self) -> None:
        for answer, steps in (("claude", "2"), ("retry", "3")):  # the session says so, or its retry failed too
            with self.subTest(answer):
                p = self.failed(tr._answer(answer, "Mind the stub."), tr.FAIL, order=_marked(), claude=BUILT)
                self.assertEqual(p.run("--max-steps", steps), 0)
                self.assertEqual(self.ended(p), [("done", "claude", "claude")])
                self.assertIn("Choose one of: retry, claude, agy.", ta._prompt(self.asked(p)[0]))
                self.assertIn('## Also offered: "claude"', ta._prompt(self.asked(p)[0]))
                [build] = self.builds(p)
                self.assertIn("## A second look at this order\nMind the stub.", ta._prompt(build))
                self.assertEqual(p.text("lib/util.py"), "VALUE = 2\n")  # and PROOF passed on it
                self.assertIn("Factory-Contractor: Claude Code (sonnet)", p.git("log", "--format=%B"))
                self.assertIn("decision: Claude Code builds it", p.text(".handoff/work-orders/decisions.md"))
                self.assertEqual((p.milestone()["state"], p.calls("agy")), ("orders-done", []))
                self.assert_clean(p)

    def test_critical_unclear_or_sensitive_orders_stay_with_agy(self) -> None:
        for critical in (True, UNSET, "no", None):
            with self.subTest(critical=critical):
                p = self.failed(tr._answer("claude"), order=_marked(critical), claude=BUILT)
                self.assertEqual(p.run("--max-steps", "1"), 0)
                self.assertEqual((self.ended(p), self.builds(p)), ([("returned", "agy", None)], []))
                self.assertIn("Choose one of: retry, agy.", ta._prompt(self.asked(p)[0]))
                self.assertIn('does not say `"critical": false`', p.text(".handoff/work-orders/decisions.md"))
        word = work_orders.Order("01-a", "", "build", "Store the password", "Do it.", ("a.py",), (), "p", critical=False)
        plain, tried = dataclasses.replace(word, title="A build"), {"by": "vibe", "attempts": 2}
        self.assertEqual("", order_rules.not_for_claude(tried, plain, ""))
        for item, order, level in ((tried, word, ""), (tried, plain, "sensitive"), (tried, None, ""),
                                   ({"attempts": 0}, plain, ""), ({**tried, "by": "claude"}, plain, "")):
            self.assertTrue(order_rules.not_for_claude(item, order, level), (item, level))
        p = self.failed(tr._answer("claude"), order=_marked().replace("A build", "Store the password"), claude=BUILT)
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual((self.ended(p), p.calls("claude")), ([("returned", "agy", None)], []))

    def test_the_backup_for_an_absent_vibe_takes_no_critical_order(self) -> None:
        for critical, ended, sessions in ((True, "returned", 0), (UNSET, "returned", 0), (False, "done", 1)):
            with self.subTest(critical=critical):
                p = self.product()
                p.ordered({"01-a": _marked(critical)})
                tc._refuse_vibe()
                p.scenario({**tc._room(), "claude": BUILT})  # AGY under 35% of its week and above its reserve
                self.assertEqual(p.run("--max-steps", "1"), 0)
                self.assertEqual(([i["status"] for i in p.items()], len(p.calls("claude"))), ([ended], sessions))

    def test_claude_code_failing_too_gives_the_order_to_agy(self) -> None:
        wrong = {"files": {"lib/util.py": "VALUE = 3\n"}, "text": "Done."}
        p = self.failed(tr._answer("claude"), order=_marked(), claude=wrong)
        self.assertEqual(p.run("--max-steps", "2"), 0)
        self.assertEqual([(i["status"], i["by"], i["attempts"]) for i in p.items()], [("returned", "claude", 2)])
        self.assertEqual((len(self.builds(p)), len(self.asked(p)), p.milestone()["state"]), (2, 1, "orders-done"))
        self.assertIn("(yours to do)", p.text(".handoff/work-orders/results.md"))
        self.assert_clean(p)

    def test_with_the_switch_off_nothing_changes(self) -> None:
        self.switched = False
        p = self.failed(tr._answer("retry"), tr.FAIL, order=_marked(), claude=BUILT)
        self.assertEqual(p.run("--max-steps", "2"), 0)
        self.assertEqual((self.ended(p), self.builds(p)), ([("returned", "retry", None)], []))
        self.assertIn("Choose one of: retry, agy.", ta._prompt(self.asked(p)[0]))
        self.assertNotIn("Also offered", ta._prompt(self.asked(p)[0]))
        for on in (False, True):  # what AGY is offered
            staffing.set_switch(p.repo, "claude_orders", on)
            order_sessions.offer(p.repo, {}, staffing.load_policy(p.repo), lambda: str(tc.FAKE_CLI), lambda *a: None)
            offer = p.text(".handoff/contractor.md")
            self.assertEqual(order_sessions.CRITICAL_WORK + "Batches left" in offer, on)
            self.assertEqual("Critical work" in offer, on)

    def test_the_design_answer_starts_fresh_only_when_switched_on(self) -> None:
        for on in (True, False):
            with self.subTest(on=on):
                p = self.product()
                staffing.set_switch(p.repo, "fresh_after_design", on)
                p.ordered({"01-d": tc._order("design", read=("docs/spec.md",))})
                ta._talked(p)
                p.scenario({"agy_calls": [ta.DELIVER], "vibe": {"text": "APPROVED"}})
                self.assertEqual(p.run("--max-steps", "2"), 0)
                [call] = p.calls("agy")
                self.assertEqual(ta._resumed(call), None if on else ta.OLD)
                self.assertEqual(".handoff/design-review.md (if present)" in ta._prompt(call), on)


if __name__ == "__main__":
    unittest.main()
