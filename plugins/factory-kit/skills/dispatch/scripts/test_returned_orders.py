"""Returned pieces end to end through dispatcher.py, with fake_cli.py as claude, agy and Vibe: never the real tools."""
from __future__ import annotations

import json
import os
import signal
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agy_jobs
import contractor
import returned_orders
from test_contractor import PROOF_FAILS, _build, _Case, _order, _Product, setUpModule, tearDownModule
from test_proof_repair import FAULTY, PROOF, STUB, TEST, WRONG_CODE, _fix

__all__ = ["setUpModule", "tearDownModule"]
REAL = returned_orders.decide_batch  # _Case replaces it, so that older tests see the batch alone
TWO = ("lib/util.py", "lib/more.py")
FAIL = {"text": "done"}  # changes nothing
HIDDEN = "HIDDEN-MARKER-7351"


def _answer(decision: str, advice: str = "", parts: tuple = ()) -> str:
    data = {"decision": decision, "reason": "because", "advice": advice, "parts": list(parts)}
    return f"I looked.\n```json\n{json.dumps(data)}\n```"


def _part(path: str) -> dict:
    return {"title": f"Part {path}", "goal": "Do it.", "allow": [path], "read": [], "proof": 'python3 -c "import lib"'}


SPLIT = _answer("split", parts=tuple(map(_part, TWO)))


class _Returned(_Case):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(returned_orders, "decide_batch", REAL)
        patch.start()
        self.addCleanup(patch.stop)

    def failed(self, answer: str, *after: dict, order: str = "", **scenario: object) -> _Product:
        """A product whose one order Vibe fails twice and Claude Code then answers about."""
        p = self.product()
        p.ordered({"01-a": order or _order(allow=TWO)})
        p.scenario({"vibe_calls": [FAIL, FAIL, *after], "decide": {"text": answer}, **scenario})
        return p

    def asked(self, p: _Product) -> list:
        return [c for c in p.calls("claude") if "You decide what happens" in c["prompt"]]


class Decisions(_Returned):
    def test_a_split_is_done_by_vibe_in_the_same_batch(self) -> None:
        p = self.failed(SPLIT, _build(), _build("X = 1\n", "lib/more.py"))
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual(len(p.calls("vibe")), 2)  # none yet for the parts
        self.assertEqual([(i["id"], i["status"], i.get("of")) for i in p.items()],
                         [("01-a", "split", None), ("02-a-1", "waiting", "01-a"), ("03-a-2", "waiting", "01-a")])
        self.assertIn("decided by: Claude Code (sonnet, medium)\n- decision: split into 02-a-1, 03-a-2",
                      p.text(".handoff/work-orders/decisions.md"))
        line = p.runs("coordinator")[0]
        self.assertEqual((line["key"], line["order"], line["why"], line["batch"]), ("m1:decision:1", "01-a", "split", 1))
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual([i["status"] for i in p.items()], ["split", "done", "done"])
        self.assertEqual(p.milestone()["orders"]["batch"], 1)
        self.assertIn("status: split (replaced by its parts)", p.text(".handoff/work-orders/results.md"))
        self.assert_clean(p)

    def test_a_retry_is_one_more_try_with_the_advice_and_then_agy(self) -> None:
        p = self.failed(_answer("retry", "Mind the stub."), FAIL)
        self.assertEqual(p.run("--max-steps", "2"), 0)
        self.assertIn("## A second look at this order\nMind the stub.", p.calls("vibe")[2]["prompt"])
        self.assertEqual([(i["status"], i["attempts"], i["decision"]) for i in p.items()], [("returned", 2, "retry")])
        self.assertEqual((len(p.calls("vibe")), len(self.asked(p))), (3, 1))

    def test_a_corrected_test_is_approved_by_a_session_that_knows_nothing_of_the_first(self) -> None:
        p = self.product()
        p.ordered({"01-b": _order(allow=("lib/calc.py",), proof=PROOF)}, **{"lib/calc.py": STUB})
        p.put(TEST, FAULTY)  # written after the milestone started
        p.commit()
        wrong = _build(WRONG_CODE, "lib/calc.py")
        p.scenario({"vibe_calls": [wrong, wrong, _fix()], "claude": {"text": "APPROVED"},
                    "decide": {"text": _answer("test", "The stand-in cannot be built.")}})
        self.assertEqual(p.run("--max-steps", "2"), 0)
        item = p.items()[0]
        self.assertEqual((item["status"], item["decision"], item["repair"]), ("done", "test", "corrected"))
        self.assertIn("Choose one of: retry, test, agy.", " ".join(self.asked(p)[0]["argv"]))
        [approval] = [c for c in p.calls("claude") if c not in self.asked(p)]
        self.assertNotIn("cannot be built", " ".join(approval["argv"]))

    def test_a_part_that_fails_goes_to_agy_without_a_question(self) -> None:
        p = self.failed(SPLIT)
        p.scenario({"vibe": FAIL, "decide": {"text": SPLIT}})
        self.assertEqual(p.run("--max-steps", "2"), 0)
        self.assertEqual([(i.get("decision"), i.get("decided_by")) for i in p.items()],
                         [("split", "claude"), ("agy", "script"), ("agy", "script")])
        self.assertEqual(len(self.asked(p)), 1)

    def test_what_is_in_doubt_goes_to_agy(self) -> None:
        for answer, scenario, sessions in (("no block", {}, 1), (SPLIT.replace("lib/more", "lib/other"), {}, 1),
                                           (SPLIT, {"claude_usage": "Current week (all models): 80% used\n"}, 0)):
            Path(os.environ["FACTORY_KIT_HOME"], "capacity.json").unlink(missing_ok=True)  # it keeps the usage
            p = self.failed(answer, **scenario)
            self.assertEqual(p.run("--max-steps", "1"), 0)
            self.assertEqual([(i["status"], i["decision"]) for i in p.items()], [("returned", "agy")])
            self.assertEqual(len(self.asked(p)), sessions)
            self.assertEqual(p.milestone()["state"], "orders-done")

    def test_the_session_sees_nothing_hidden_and_writes_nothing(self) -> None:
        p = self.failed(_answer("agy"))
        for rel in ("verdict.md", "last-verify.json", "verify.jsonl", "check-report.md"):
            p.put(f".handoff/{rel}", HIDDEN)
        for folder in (p.sroot, p.repo.parent / "one.logs/checks"):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "s.py").write_text(HIDDEN, encoding="utf-8")
        self.assertEqual(p.run("--max-steps", "1"), 0)
        call = self.asked(p)[0]
        argv = " ".join(call["argv"])
        self.assertNotIn(HIDDEN, argv)
        self.assertNotIn("Edit(//", argv.split("--disallowedTools")[0])
        for root in (p.repo, p.sroot, p.repo.parent / "one.logs/checks"):
            self.assertIn(f"Read(/{root}/**)", call["argv"])
        self.assertEqual(Path(call["cwd"]).parent, contractor.box.box_for(p.repo).copy)

    def test_a_pause_asks_again_and_a_crash_does_not(self) -> None:
        p = self.failed(SPLIT)
        with mock.patch.object(returned_orders, "_session", lambda *a: signal.raise_signal(signal.SIGINT) or (False, "", {}, ())):
            p.run("--max-steps", "1")
        self.assertNotIn("decision", p.items()[0])
        with mock.patch.object(returned_orders, "_settle", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            p.run("--max-steps", "1")
        p.write_orders({"09-half": _order()})  # as a split cut before the record was saved leaves it
        p.run("--max-steps", "1")
        self.assertEqual([(i["id"], i["decision"]) for i in p.items()], [("01-a", "agy")])
        self.assertFalse((p.repo / ".handoff/work-orders/done/r1-b1/09-half.json").exists())

    def test_an_order_waits_again_when_its_tests_do(self) -> None:
        test_first = _order("test-first", allow=("tests/test_a.py",), proof="python3 -m unittest tests.test_a")
        p = self.product()
        p.ordered({"01-t": test_first, "02-b": _order(proof="python3 -m unittest tests.test_a")})
        p.scenario({"vibe": FAIL, "decide": {"text": _answer("retry")}})
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual([i["status"] for i in p.items()], ["waiting", "waiting"])
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual([i["decision"] for i in p.items()], ["retry", "agy"])

    def test_a_design_order_refused_for_a_dirty_tree_is_still_one(self) -> None:
        p = self.product()
        p.ordered({"01-d": _order("design", read=("docs/spec.md",))})
        p.put("lib/util.py", PROOF_FAILS)  # uncommitted
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual([(i["status"], i["kind"]) for i in p.items()], [("refused", "design")])
        self.assertEqual(agy_jobs.job_for({**p.milestone(), "state": "orders-done"}).name, "design-answer")


if __name__ == "__main__":
    unittest.main()
