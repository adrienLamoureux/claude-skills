"""carry_over_trial.py on a made-up product in the shape 1.2.1 leaves in the middle of a milestone.

The harness is test_contractor.py's; the trial itself brings fake_cli.py as claude, agy and Vibe.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import io
import json
import sys
import unittest
from pathlib import Path
from typing import List, Tuple
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import carry_over_trial
import handoff
import returned_orders
import test_contractor as tc
from test_contractor import _Case, _order, _Product

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule
REAL = returned_orders.decide_batch  # _Case replaces it

FILES = ("tests/test_a.py", "tests/test_b.py", "tests/test_c.py")
ORDERS = {"18-test": _order("test", allow=FILES, proof="python3 -c pass"),
          "19-review": _order("review", read=("docs/spec.md",))}
NOTE = "## Note from the Client\n\nReviews 19 and 20 are AGY's.\nOne audit per batch.\n"


def _item(p: _Product, oid: str, kind: str, status: str) -> dict:
    """A returned item and its order file, filed away as a closed batch leaves it."""
    filed = p.repo / ".handoff/work-orders/done/r1-b3" / f"{oid}.json"
    filed.parent.mkdir(parents=True, exist_ok=True)
    filed.write_text(ORDERS[oid], encoding="utf-8")
    return {"id": oid, "kind": kind, "title": oid, "sha256": hashlib.sha256(filed.read_bytes()).hexdigest(),
            "status": status, "attempts": 2, "by": "vibe", "commit": "",
            "note": "Vibe stopped at a limit (token_limit) before it finished.", "applying": {}}


def _leave_as_before(p: _Product) -> None:
    """A closed third batch with returned orders, a conversation, no `quality_base`, a long function and notes written
    into brief.md by hand. The hidden checks and their logs cannot be opened."""
    p.ordered({})
    p.put("app.py", "def big():\n" + "    pass\n" * 59)
    p.commit()
    store = handoff.MilestoneStore(p.repo)
    m = store.current()
    del m["quality_base"]
    m["engineering_conversation_id"] = "conv-of-the-design"
    m["orders"] = {"round": 1, "batch": 3, "head": p.git("rev-parse", "HEAD").strip(), "closed": True,
                   "items": [_item(p, "18-test", "test", "returned"), _item(p, "19-review", "review", "returned")]}
    store.mark_state("orders-done")
    p.put(".factory/runs.jsonl", "".join(json.dumps({"role": role}) + "\n" for role in ("engineering", "contractor")))
    p.put(".handoff/brief.md", p.text(".handoff/brief.md") + "\n" + NOTE)


class CarryOver(_Case):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(returned_orders, "decide_batch", REAL)
        patch.start()
        self.addCleanup(patch.stop)

    def old_product(self) -> _Product:
        p = self.product()
        _leave_as_before(p)
        logs = p.root / "one.logs"
        for rel in ("contractor/words-m1-r1-b3-18-test", "contractor/advice-x", "checks/reading"):
            (logs / rel).parent.mkdir(parents=True, exist_ok=True)
            (logs / rel).write_text("said\n", encoding="utf-8")
        p.sroot.mkdir(exist_ok=True)
        for sealed in (p.sroot, logs / "checks"):
            sealed.chmod(0)
            self.addCleanup(sealed.chmod, 0o700)
        return p

    def trial(self, p: _Product) -> Tuple[int, List[str]]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = carry_over_trial.main([str(p.repo), "--work", str(p.root / "work")])
        return code, out.getvalue().splitlines()

    def test_it_passes_when_the_note_file_holds_the_hand_added_lines(self) -> None:
        p = self.old_product()
        p.put(".factory/note-m1.md", NOTE)
        record = p.text(".factory/record.json")
        code, lines = self.trial(p)
        self.assertEqual((code, [line.split()[0] for line in lines]), (0, ["ok"] * 10), lines)
        self.assertEqual(lines[1:4], ["ok reopen-batch: reopened batch 3 of m1: 18-test, 19-review",
                                      "ok split: 18-test into 20-test-1, 21-test-2, 22-test-3",
                                      "ok Vibe's parts: 3 of 3 done, batch closed again"])
        self.assertIn("allowed 1 findings for m1", lines[4])
        self.assertEqual(lines[7], "ok brief: all 3 hand-added lines are kept")
        self.assertEqual(p.text(".factory/record.json"), record)
        copied = p.root / "work" / "one.logs"
        self.assertTrue((copied / "contractor/words-m1-r1-b3-18-test").is_file())
        self.assertFalse((copied / "contractor/advice-x").exists())
        self.assertFalse((copied / "checks").exists())

    def test_without_the_note_file_the_brief_line_fails(self) -> None:
        code, lines = self.trial(self.old_product())
        failed = [line for line in lines if not line.startswith("ok ")]
        self.assertEqual((code, len(lines), len(failed)), (1, 10, 1), lines)
        self.assertEqual(failed[0], "FAIL brief: 3 of 3 hand-added lines are not in the new one; put them in "
                                    ".factory/note-m1.md")

    def test_it_refuses_while_a_dispatcher_holds_the_repo(self) -> None:
        p = self.product()
        with open(p.repo / ".factory" / "lock", "w", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            code, lines = self.trial(p)
        self.assertEqual(code, 1)
        self.assertIn("a running dispatcher holds", lines[0])
        self.assertFalse((p.root / "work").exists())


if __name__ == "__main__":
    unittest.main()
