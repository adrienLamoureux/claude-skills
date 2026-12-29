"""batch_count.py: work batches counted per round, through contractor.py and report.py.

The harness is test_contractor.py's.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import batch_count
import handoff
import report
import test_contractor as tc
from test_contractor import _build, _Case, _order, _Product

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

WORK = {"01-a": _order()}
DESIGN = {"01-check-design": _order("design", read=("docs/spec.md",))}


def _batches(p: _Product, *batches: dict) -> None:
    """Hand over these batches one after the other in the same round, each run to its close."""
    calls = [{"text": "APPROVED"} if b is DESIGN else _build(f"VALUE = {n}\n") for n, b in enumerate(batches, 2)]
    p.scenario({"vibe_calls": calls})
    for n, orders in enumerate(batches):
        if n:
            p.write_orders(orders)
            handoff.MilestoneStore(p.repo).mark_state("orders-ready")
        else:
            p.ordered(orders)
        assert p.run("--max-steps", "1") == 0


def _opened(kinds: tuple, rnd: int = 1, **m: object) -> dict:
    return {"round": rnd, "orders": {"items": [{"kind": k} for k in kinds]}, **m}


class BatchCount(_Case):
    def test_a_third_work_batch_is_told_once_and_still_runs(self) -> None:
        p = self.product()
        _batches(p, WORK, WORK, WORK)
        told = [line for line in p.text(".factory/notify.log").splitlines() if " third-batch " in line]
        self.assertEqual(len(told), 1)
        self.assertTrue(told[0].endswith("m1 round 1: a third batch of work orders was handed over; "
                                         "the reason should be in .handoff/check-report.md"), told[0])
        self.assertEqual([i["status"] for i in p.items()], ["done"])
        self.assertEqual(p.milestone()["work_batches"], {"1": 3})

    def test_a_design_batch_does_not_count(self) -> None:
        p = self.product()
        _batches(p, DESIGN, WORK, WORK)
        self.assertEqual(p.milestone()["orders"]["batch"], 3)
        self.assertEqual(p.milestone()["work_batches"], {"1": 2})
        self.assertNotIn("third-batch", p.text(".factory/notify.log"))

    def test_a_new_or_restarted_round_counts_from_the_start(self) -> None:
        m = _opened(("build",), 2, work_batches={"1": 3})
        self.assertEqual(batch_count.add(m, {"round": 1, "batch": 3}), 1)
        self.assertEqual(m["work_batches"], {"1": 3, "2": 1})
        restarted = _opened(("build",), 1, work_batches={"1": 3, "2": 1})  # reopen() dropped `orders`
        self.assertEqual(batch_count.add(restarted, None), 1)
        self.assertEqual(restarted["work_batches"], {"1": 1})
        designed = _opened(("design",))
        self.assertEqual(batch_count.add(designed, None), 0)
        self.assertEqual(designed["work_batches"], {"1": 0})
        refused = _opened(("design", ""), work_batches={"1": 0})  # a refused order with no kind is work
        self.assertEqual(batch_count.add(refused, {"round": 1, "batch": 1}), 1)

    def test_a_record_without_counts_starts_at_the_last_batch(self) -> None:
        m = _opened(("build",))
        self.assertEqual(batch_count.add(m, {"round": 1, "batch": 2}), 3)

    def test_the_report_shows_batches_per_round(self) -> None:
        p = self.product()
        self.assertNotIn("work_batches", report.build(p.repo))
        self.assertNotIn("work order batches", report.render(report.build(p.repo)))
        p.put(".factory/record.json", '{"milestones": [{"id": "m3", "work_batches": [1]}, '
                                      '{"id": "m4", "work_batches": {"2": 1, "1": 2, "3": 0, "x": 1}}, 7]}')
        rep = report.build(p.repo)
        self.assertEqual(rep["work_batches"], [{"milestone": "m4", "round": 1, "batches": 2},
                                               {"milestone": "m4", "round": 2, "batches": 1}])
        self.assertIn("work order batches: m4 round 1: 2, m4 round 2: 1", report.render(rep).splitlines())


if __name__ == "__main__":
    unittest.main()
