"""An oversized order split before the first try, sensitive work kept from Vibe, and `reopen-batch`: end to end with
fake_cli.py as claude, agy and Vibe, never the real tools.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capacity
import factory_tool
import returned_orders
from test_carry_over import _leave_as_before
from test_contractor import _build, _order, _Product, setUpModule, tearDownModule
from test_returned_orders import _answer, _part, _Returned

__all__ = ["setUpModule", "tearDownModule"]
FILES = ("tests/test_a.py", "tests/test_b.py", "tests/test_c.py")
BIG = _order("test", allow=FILES, proof="python3 -c pass")
SPLIT = _answer("split", parts=tuple(map(_part, FILES)))
LOW = "Current week (all models): 80% used\n"


class Size(_Returned):
    def big(self, answer: str, **scenario: object) -> _Product:
        p = self.product()
        p.ordered({"01-t": BIG})
        p.scenario({"decide": {"text": answer}, "vibe": _build("# a test\n", FILES[0]), **scenario})
        return p

    def test_three_test_files_are_split_before_any_vibe_call(self) -> None:
        p = self.big(SPLIT)
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual(p.calls("vibe"), [])
        self.assertEqual([(i["id"], i["status"], i.get("size")) for i in p.items()],
                         [("01-t", "split", None), ("02-t-1", "waiting", None), ("03-t-2", "waiting", None),
                          ("04-t-3", "waiting", None)])
        self.assertIn("Choose one of: retry, split.", " ".join(self.asked(p)[0]["argv"]))
        self.assertIn("- why it was asked about: it allows 3 files", p.text(".handoff/work-orders/decisions.md"))
        self.assertEqual(p.runs("coordinator")[0]["why"], "split")

    def test_under_the_reserve_and_in_any_doubt_vibe_gets_it_as_it_is(self) -> None:
        for answer, scenario, sessions in ((SPLIT, {"claude_usage": LOW}, 0), (_answer("retry"), {}, 1),
                                           (_answer("agy"), {}, 1)):
            Path(os.environ["FACTORY_KIT_HOME"], "capacity.json").unlink(missing_ok=True)  # it keeps the usage
            p = self.big(answer, **scenario)
            self.assertEqual(p.run("--max-steps", "2"), 0)
            self.assertEqual((p.items()[0].get("size"), len(self.asked(p))), ("kept" if sessions else None, sessions))
            self.assertIn("tests/test_a.py", p.calls("vibe")[0]["prompt"])

    def test_without_vibe_no_session_is_asked_and_agy_gets_it_whole(self) -> None:
        p = self.big(SPLIT)
        capacity.vibe_refused("rate", capacity.REASONS["rate"], time.time())
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual((self.asked(p), p.calls("vibe")), ([], []))
        self.assertEqual([(i["id"], i["status"], i.get("size")) for i in p.items()], [("01-t", "returned", None)])

    def test_a_refused_split_leaves_vibe_the_order_as_it_is(self) -> None:
        bad = {**_part(FILES[2]), "proof": "cd tests && python3 -c pass"}
        p = self.big(_answer("split", parts=(*map(_part, FILES[:2]), bad)))
        self.assertEqual(p.run("--max-steps", "2"), 0)
        self.assertEqual([(i["id"], i["status"], i["size"]) for i in p.items()], [("01-t", "done", "kept")])
        self.assertIn("tests/test_a.py", p.calls("vibe")[0]["prompt"])
        self.assertEqual(list((p.repo / ".handoff/work-orders").rglob("0[2-4]-*.json")), [])

    def test_sensitive_work_never_reaches_vibe(self) -> None:
        p = self.product()
        p.ordered({"01-a": _order(allow=("web/login.py",))})
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual((p.calls("vibe"), p.items()[0]["status"], p.items()[0]["decision"]), ([], "returned", "agy"))
        self.assertIn('it names "login"', p.items()[0]["note"])

    def test_a_pause_asks_again_and_a_crash_keeps_the_order(self) -> None:
        p = self.big(SPLIT)
        with mock.patch.object(returned_orders, "_session",
                               lambda *a: signal.raise_signal(signal.SIGINT) or (False, "", {}, ())):
            p.run("--max-steps", "1")
        self.assertNotIn("size", p.items()[0])
        with mock.patch.object(returned_orders, "_record", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):  # the split is made, the record is not saved
            p.run("--max-steps", "1")
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual([(i["id"], i["size"]) for i in p.items()], [("01-t", "kept")])
        self.assertEqual(len(p.calls("vibe")), 1)
        self.assertEqual(list((p.repo / ".handoff/work-orders").rglob("0[2-4]-*.json")), [])


class Reopen(_Returned):
    def reopen(self, p: _Product) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            factory_tool.main(["reopen-batch", str(p.repo)])
        return out.getvalue()

    def old(self) -> _Product:
        p = self.product()
        _leave_as_before(p)
        return p

    def test_it_reopens_once(self) -> None:
        p = self.old()
        self.assertIn("reopened batch 3 of m1: 18-test, 19-review", self.reopen(p))
        self.assertEqual((p.milestone()["state"], p.milestone()["orders"]["closed"]), ("orders-ready", False))
        self.assertTrue((p.repo / ".handoff/work-orders/18-test.json").is_file())
        self.assertIn("only a milestone in `orders-done`", self.reopen(p))

    def test_it_refuses_after_an_agy_step_and_a_changed_file(self) -> None:
        p = self.old()
        runs = p.text(".factory/runs.jsonl")
        p.put(".factory/runs.jsonl", runs + json.dumps({"role": "engineering"}) + "\n")
        self.assertIn("Engineering has worked since", self.reopen(p))
        p.put(".factory/runs.jsonl", runs)
        p.put(".handoff/work-orders/done/r1-b3/19-review.json", "{}")
        self.assertIn("is not the order of the batch", self.reopen(p))
        self.assertFalse((p.repo / ".handoff/work-orders/18-test.json").exists())


if __name__ == "__main__":
    unittest.main()
