"""carry_over_trial.py on a made-up product in the shape 1.2.1 leaves in the middle of a milestone.

The harness is test_contractor.py's; the trial itself brings fake_cli.py as claude, agy and Vibe.
"""
from __future__ import annotations

import contextlib
import fcntl
import io
import sys
import unittest
from pathlib import Path
from typing import List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import carry_over_trial
import handoff
import test_contractor as tc
from test_contractor import _Case, _Product

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

NOTE = "## Note from the Client\n\nReviews 19 and 20 are AGY's.\nOne audit per batch.\n"


def _item(oid: str, kind: str, status: str) -> dict:
    return {"id": oid, "kind": kind, "title": oid, "sha256": "", "status": status, "attempts": 0, "by": "",
            "commit": "", "note": "", "applying": {}}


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
                   "items": [_item("18-test", "test", "returned"), _item("19-review", "review", "returned")]}
    store.mark_state("orders-done")
    p.put(".handoff/brief.md", p.text(".handoff/brief.md") + "\n" + NOTE)


class CarryOver(_Case):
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
        self.assertEqual((code, [line.split()[0] for line in lines]), (0, ["ok"] * 7), lines)
        self.assertIn("allowed 1 findings for m1", lines[1])
        self.assertEqual(lines[4], "ok brief: all 3 hand-added lines are kept")
        self.assertEqual(p.text(".factory/record.json"), record)
        copied = p.root / "work" / "one.logs"
        self.assertEqual([f.name for f in (copied / "contractor").glob("*-*")], ["words-m1-r1-b3-18-test"])
        self.assertFalse((copied / "checks").exists())

    def test_without_the_note_file_the_brief_line_fails(self) -> None:
        code, lines = self.trial(self.old_product())
        failed = [line for line in lines if not line.startswith("ok ")]
        self.assertEqual((code, len(lines), len(failed)), (1, 7, 1), lines)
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
