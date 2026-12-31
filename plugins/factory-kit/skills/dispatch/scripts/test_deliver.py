"""`deliver`: a cut-off delivery end to end with fake_cli.py, and what it refuses: no real tool is ever started.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_deliver.py
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from typing import Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import autonomy
import deliver
import handoff
import staffing
import test_contractor as tc
import test_dispatcher as td
from test_autonomy import tool

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

NOTE = "# Delivery: m1 (round 1)\n\nCritical: no\n"
CHECK_REPORT = ".handoff/check-report.md"
BRANCHY = "def pick(x):\n" + "".join(f"    if x == {n}:\n        return {n}\n" for n in range(12)) + "    return -1\n"
UNIT_TEST = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n"


def _cut_off_scenario() -> dict:
    """AGY orders the app, joins it and writes its delivery, then fails before it marks anything."""
    order = tc._order(allow=("app.py",), proof='python3 -c "import app"')
    ordered = {"files": {".handoff/app.json": td._app_json(), "tests/test_app.py": UNIT_TEST,
                         "lib/__init__.py": "", "lib/util.py": "VALUE = 1\n", ".handoff/work-orders/01-greet.json": order},
               "commit": "m1: the parts that stay", "milestone_state": "orders-ready"}
    joined = {"files": {".handoff/delivery.md": NOTE, CHECK_REPORT: "# Check report\n", "README.md": "Joined.\n"},
              "commit": "m1: joined", "exit": 1}
    delivery = td._delivery()
    return {"spec": delivery["spec"], "scenarios": delivery["scenarios"], "agy_calls": [ordered, joined],
            "vibe": tc._build("print('hello')\n", "app.py")}


class CutOff(tc._Case):
    def refused(self, p: tc._Product, said: str, *extra: str) -> None:
        record = p.text(".factory/record.json")
        code, out = tool("deliver", p.repo, *extra)
        self.assertEqual(code, 2, out)
        self.assertIn(said, out)
        self.assertEqual(p.text(".factory/record.json"), record)

    def set_batch_head(self, p: tc._Product, head: str) -> str:
        store = handoff.MilestoneStore(p.repo)
        before, store.current()["orders"]["head"] = store.current()["orders"]["head"], head
        store.save()
        return before

    def test_a_cut_off_delivery_is_delivered_and_accepted_with_no_further_agy_call(self) -> None:
        p = self.product()
        p.scenario(_cut_off_scenario())
        p.run("--max-steps", "4")  # the spec, the checks, AGY's orders, the close; then AGY's check, which fails
        p.run("--max-steps", "1")
        self.assertEqual((p.milestone()["state"], len(p.calls("agy"))), ("orders-done", 2))
        self.refused(p, "autonomy is off")
        staffing.set_switch(p.repo, "autonomy", True)
        p.put("stray.py", "x = 1\n")
        self.refused(p, "uncommitted changes")
        (p.repo / "stray.py").unlink()
        written = (p.repo / CHECK_REPORT).stat().st_mtime
        os.utime(p.repo / CHECK_REPORT, (1, 1))
        self.refused(p, f"{CHECK_REPORT} is older than the last work order")
        os.utime(p.repo / CHECK_REPORT, (written, written))
        head = p.git("rev-parse", "HEAD").strip()
        p.put("branchy.py", BRANCHY)
        p.commit()
        self.refused(p, "complexity")
        p.git("reset", "-q", "--hard", head)
        opened = self.set_batch_head(p, head)
        self.refused(p, "no commit of Engineering's own")
        self.set_batch_head(p, opened)
        code, out = tool("deliver", p.repo)
        self.assertEqual((code, out), (0, "m1 round 1: delivered (finish-delivery); start the run again to have it "
                                          "checked\n"))
        self.assertEqual([(e["action"], e["head"]) for e in autonomy.entries(p.repo)], [("finish-delivery", head)])
        self.assertEqual(p.run(), 0)
        self.assertEqual((p.milestone()["state"], len(p.calls("agy"))), ("accepted", 2))


class _Judged(tc._Case):
    def judged(self, *, max_rounds: int = 1, check: str = "pass\n", **failed: object) -> tc._Product:
        """A delivery that was rejected on `failed` (by default the code rules), then fixed and committed. With one
        round it needs the user."""
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", True)
        files = td._delivery(check)["scenarios"]["files"]
        for name, text in files.items():
            (p.sroot / "m1").mkdir(parents=True, exist_ok=True)
            (p.sroot / "m1" / name).write_text(text, encoding="utf-8")
        p.put("docs/spec.md", "# S\n- **R1**: greet\n")
        p.put("docs/architecture.md", "# Architecture\nCritical: no\n")
        p.put("app.py", "print('hello')\n")
        p.put("tests/test_app.py", UNIT_TEST)
        p.commit()
        store = handoff.MilestoneStore(p.repo)
        store.current()["max_rounds"] = max_rounds
        store.prepare_handoff(["R1"], handoff.snapshot_baseline(p.repo))
        p.put(".handoff/app.json", td._app_json())
        p.put(".handoff/delivery.md", NOTE)
        self.reject(p, **failed)
        self.fix(p)
        return p

    def reject(self, p: tc._Product, **failed: object) -> None:
        store = handoff.MilestoneStore(p.repo)
        store.mark_state("delivered")
        summary = {"milestone": "m1", "round": store.current()["round"], "head": p.git("rev-parse", "HEAD").strip(),
                   "ok": False, "tamper": [], "package_issues": [], "app_error": "", "dirty": [],
                   "ratchets": {"ok": False}, "suite": {"ok": True}, "scenarios": {"ok": True}, **failed}
        store.record_verify(summary)
        store.reject("# Verdict\n")

    def fix(self, p: tc._Product) -> None:
        p.put("notes.md", p.text("notes.md") + "Fixed.\n")
        p.commit()

    def deliver(self, p: tc._Product, *extra: str) -> Tuple[int, str]:
        record = p.text(".factory/record.json")
        code, out = tool("deliver", p.repo, *(extra or ("--saved-data", "no")))
        if code:
            self.assertEqual(p.text(".factory/record.json"), record)
        return code, out


class ExtraCheck(_Judged):
    def test_an_extra_check_is_granted_once(self) -> None:
        p = self.judged(check="import sys\nsys.exit(1)\n")
        self.assertEqual(p.milestone()["state"], "needs-user")
        code, out = self.deliver(p)
        self.assertEqual(code, 0, out)
        self.assertIn("m1 round 1: delivered (extra-check)", out)
        self.assertEqual([(e["round"], e["head"]) for e in p.milestone()["extra_checks"]],
                         [(1, p.git("rev-parse", "HEAD").strip())])
        p.run()  # the hidden check fails: the round stays, and it is the user's turn again
        self.assertEqual((p.milestone()["state"], p.milestone()["round"]), ("needs-user", 1))
        self.reject(p)
        self.fix(p)
        code, out = self.deliver(p)
        self.assertEqual((code, out), (2, "factory_tool: m1 has had its extra check; ask the user, then give "
                                          "--on-word\n"))
        code, out = self.deliver(p, "--on-word", "check it once more")
        self.assertEqual((code, len(p.milestone()["extra_checks"])), (0, 2), out)
        self.assertEqual([(e["action"], e["on_word"], e.get("saved_data")) for e in autonomy.entries(p.repo)],
                         [("extra-check", "", "no"), ("extra-check", "check it once more", None)])

    def test_a_question_that_waits_for_the_user_stops_it(self) -> None:
        p = self.judged()
        self.assertEqual(tool("answer", p.repo, "--text", "go on")[0], 0)
        asks = {"files": {".handoff/questions.md": "- Q1: Which plan?\n"}, "milestone_state": "needs-clarification"}
        p.scenario({"agy_calls": [asks], "clarify": {"files": {".handoff/answers.md": "NEEDS-USER: pick a plan.\n"}}})
        p.run()
        self.assertEqual(p.milestone()["state"], "needs-user")
        code, out = self.deliver(p)
        self.assertEqual(code, 2, out)
        self.assertIn("a question waits for the user", out)
        self.assertEqual(tool("answer", p.repo, "--text", "the small one")[0], 0)  # the file is written anew
        self.assertFalse(deliver.question_waits(p.repo))

    def test_a_step_that_cannot_be_logged_is_not_taken(self) -> None:
        p = self.judged()
        (p.repo.parent / f"{p.repo.name}.logs" / autonomy.LOG_FILE).mkdir(parents=True)
        record = p.text(".factory/record.json")
        with self.assertRaises(OSError):
            self.deliver(p)
        self.assertEqual(p.text(".factory/record.json"), record)

    def test_only_a_failure_of_the_code_rules_alone_gets_one(self) -> None:
        others = ({"scenarios": {"ok": False}}, {"suite": {"ok": False}}, {"package_issues": ["x"]},
                  {"ratchets": {"ok": True}}, {"app_error": "no app"}, {"round": 0})
        p = self.judged()
        for failed in others:
            with self.subTest(failed=failed):
                store = handoff.MilestoneStore(p.repo)
                kept = dict(store.current()["last_verify"])
                store.record_verify({**kept, **failed})
                code, out = self.deliver(p)
                self.assertEqual(code, 2, out)
                self.assertIn("did not fail on the code rules alone", out)
                store.record_verify(kept)
        self.assertEqual(self.deliver(p)[0], 0)


class OwnFix(_Judged):
    def test_it_needs_the_answer_about_saved_data(self) -> None:
        p = self.judged(max_rounds=3)
        self.assertEqual(p.milestone()["state"], "rejected")
        self.assertIn("say what the fix does to saved data", self.deliver(p, "--on-word", " ")[1])
        for note, said in (("Critical: sign-in\n", ".handoff/delivery.md says Critical: sign-in"),
                           ("**Critical:** no\nCritical: yes, money\n", "says Critical: yes, money")):
            with self.subTest(note=note):
                p.put(".handoff/delivery.md", note)
                code, out = self.deliver(p)
                self.assertEqual(code, 2, out)
                self.assertIn(said, out)
        p.put(".handoff/delivery.md", "# Delivery\n")
        p.put("docs/architecture.md", "# Architecture\n")
        p.commit()
        self.assertIn("no Critical: line", self.deliver(p)[1])
        p.put(".handoff/delivery.md", "**Critical**: no.\n")
        code, out = self.deliver(p, "--saved-data-checked", "the helper read the commit: no migration")
        self.assertEqual(code, 0, out)
        self.assertEqual((p.milestone()["state"], p.milestone().get("extra_checks")), ("delivered", None))
        self.assertEqual([(e["action"], e["saved_data"]) for e in autonomy.entries(p.repo)],
                         [("own-fix", "the helper read the commit: no migration")])

    def test_it_needs_a_commit_after_the_judged_one(self) -> None:
        p = self.judged(max_rounds=3)
        p.git("reset", "-q", "--hard", p.milestone()["last_verify"]["head"])
        code, out = self.deliver(p)
        self.assertEqual(code, 2, out)
        self.assertIn("no commit since the judged one", out)

    def test_it_answers_the_final_review_it_fixes(self) -> None:
        p = self.judged(max_rounds=3)
        store = handoff.MilestoneStore(p.repo)
        m = store.current()
        m["claude_reviews"] = [{"kind": "final", "round": 2, "verdicts": 1, "orders": [], "fix": "asked",
                                "base": m["quality_base"], "head": p.git("rev-parse", "HEAD").strip()}]
        store.mark_state("orders-done")
        self.assertIn("no commit since the judged one", self.deliver(p)[1])
        self.fix(p)
        code, out = self.deliver(p)
        self.assertEqual(code, 0, out)
        self.assertIn("delivered (own-fix)", out)
        self.assertEqual([r["fix"] for r in p.milestone()["claude_reviews"]], ["done"])

    def test_another_state_is_refused(self) -> None:
        p = self.judged(max_rounds=3)
        handoff.MilestoneStore(p.repo).mark_state("delivered")
        code, out = self.deliver(p)
        self.assertEqual(code, 2, out)
        self.assertIn("cannot deliver in state 'delivered'", out)


if __name__ == "__main__":
    unittest.main()
