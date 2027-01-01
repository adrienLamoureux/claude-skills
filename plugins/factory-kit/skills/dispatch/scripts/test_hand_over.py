"""The hand-over page and the readings per step, with fake_cli.py: no real tool is ever started.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_hand_over.py
"""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from typing import Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import autonomy
import factory_tool
import hand_over
import handoff
import readings
import staffing
import standing_go
import test_contractor as tc
import test_dispatcher as td
import track
from launchd_common import logs_dir

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

MARKER = "SECRET-MARKER"


def _track(*argv: object) -> Tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        return track.main([str(x) for x in argv]), out.getvalue()


def _set(p: tc._Product, **fields: object) -> None:
    store = handoff.MilestoneStore(p.repo)
    store.current().update(fields)
    store.save()


def _section(page: str, title: str) -> str:
    return page.split(f"## {title}\n\n")[1].split("\n\n## ")[0]


def _put(path: Path, *entries: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")


class Page(tc._Case):
    def check(self, p: tc._Product, who: str, command: str) -> str:
        page = hand_over.build(p.repo, 0)
        self.assertIn(who, _section(page, "Waits for"))
        self.assertIn(command, _section(page, "Next command"))
        return page

    def test_each_row_names_who_is_waited_for_and_the_command(self) -> None:
        p = self.product(on=False)
        repo = p.repo
        run = f"dispatcher.py run {repo} --slug"
        self.check(p, "start the next step", run)
        with open(repo / ".factory/lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.check(p, "the run at work", f"track.py wait {repo}")
        (repo / ".factory/failures.json").write_text('{"count": 3}', encoding="utf-8")
        self.check(p, "failed 3 times", f"dispatcher.py reset {repo}")
        (repo / ".factory/failures.json").unlink()
        head = handoff.git_head(repo)
        _set(p, state="delivered", screen_review={"state": "asked", "round": 1, "head": head})
        self.check(p, "screen review", f"factory_tool.py screen-review {repo} --pass SUMMARY")
        _set(p, state="rejected")
        self.check(p, "AGY Gemini, in the next step", run)
        staffing.set_switch(repo, "autonomy", True)
        self.check(p, "Claude Code: fix", f"factory_tool.py deliver {repo} --saved-data no")
        _set(p, state="needs-user")
        self.assertIn("extra check", self.check(p, "the user", f"dispatcher.py reset {repo}"))
        _set(p, state="ready-for-engineering")
        state, record = repo / ".factory/state.json", repo / ".factory/record.json"
        state.write_text('{"status": "needs-user"}', encoding="utf-8")
        os.utime(record, (0, 0))
        self.check(p, "the run stopped for them", run)
        os.utime(state, (0, 0))
        os.utime(record)  # `answer` or `deliver` has written the record since
        self.check(p, "start the next step", run)
        _set(p, state="needs-user")
        p.put(".handoff/answers.md", f"NEEDS-USER: {MARKER}\n")
        page = self.check(p, "a question waits", f"factory_tool.py answer {repo} --text TEXT")
        self.assertIn(".handoff/answers.md", _section(page, "Next command"))
        self.assertNotIn("extra check", page)
        self.assertNotIn(MARKER, page)
        _set(p, state="accepted")
        self.check(p, "every milestone is accepted", "    none")

    def test_a_review_to_fix_and_a_failed_check(self) -> None:
        p = self.product(on=False)
        review = {"kind": "final", "fix": "asked", "round": 1, "verdicts": 0, "orders": [], "must_fix": 2,
                  "smaller": 1}
        _set(p, state="orders-done", claude_reviews=[review])
        page = self.check(p, "AGY Gemini, in the next step", "--max-steps 1")
        self.assertIn("2 to fix, 1 smaller: .handoff/claude-review.md", _section(page, "Open findings"))
        _set(p, claude_reviews=[])
        self.check(p, "start the next step", "--max-steps 1")
        _put(p.repo / ".factory/runs.jsonl", {"key": "m1:engineer:1", "outcome": "failed", "end": 0})
        self.check(p, "its last step failed", "--max-steps 1")
        _set(p, state="delivered", claude_reviews=[review])
        self.check(p, "start the next step", "--max-steps 1")

    def test_deliver_is_offered_only_for_a_finished_delivery(self) -> None:
        p = self.product(on=False)
        p.ordered({})
        staffing.set_switch(p.repo, "autonomy", True)
        orders = {"closed": True, "round": 1, "batch": 1, "head": handoff.git_head(p.repo), "items": []}
        _set(p, state="orders-done", orders=orders)
        p.commit()
        _put(p.repo / ".factory/runs.jsonl", {"role": "contractor", "key": "m1:order:1", "end": 0},
             {"key": "m1:engineer:1", "outcome": "failed", "end": 0})
        p.put(".handoff/app.json", td._app_json())
        p.put(".handoff/delivery.md", "# Delivery of m1\n")
        self.check(p, "AGY Gemini: its last step failed", "--max-steps 1")  # no check report yet
        p.put(".handoff/check-report.md", "Nothing open.\n")
        self.check(p, "Claude Code: AGY's last step failed", f"factory_tool.py deliver {p.repo}")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(factory_tool.main(["deliver", str(p.repo)]), 0, said.getvalue())  # and it takes it

    def test_the_agy_limit_and_the_stored_start_command(self) -> None:
        p = self.product(on=False)
        _set(p, state="ready-for-engineering")
        window = {"gemini-weekly": {"remaining_fraction": 0.9, "reset_time": "r"}}
        after = {"gemini-weekly": {"remaining_fraction": 0.5, "reset_time": "r"}}
        _put(p.repo / ".factory/runs.jsonl", {"key": "m1:engineer:1", "quota_start": window, "quota_end": after})
        home = Path(staffing.factory_home())
        (home / staffing.STAFFING_FILE).write_text('{"version": 1, "less_agy": {"milestone_limit": 0.3}}', "utf-8")
        code, page = _track("hand-over", p.repo, "--start", "~/run.sh go --max-steps 5")
        self.assertEqual(code, 0, page)
        self.assertIn("used up its limit", _section(page, "Waits for"))
        self.assertIn("    ~/run.sh go --max-steps 1", _section(page, "Next command"))
        self.assertIn("at least 40.0 points", _section(page, "Allowances of this milestone"))
        self.assertEqual((logs_dir(p.repo) / "hand-over.md").read_text(encoding="utf-8"), page)
        self.assertEqual(_track("hand-over", p.repo, "--start", "a\nb")[0], 2)

    def test_the_stored_start_command_names_the_milestone_at_work(self) -> None:
        p = self.product(on=False)
        for stored, shown in (("run.sh --milestone m7 go", "run.sh --milestone m1 go"),
                              ("run.sh --milestone=m7", "run.sh --milestone=m1"),
                              ("run.sh --milestone-note m7", "run.sh --milestone-note m7")):
            with self.subTest(stored=stored):
                hand_over.keep_start(p.repo, stored)
                page = hand_over.build(p.repo, 0)
                self.assertIn(f"    {shown} --max-steps 1", _section(page, "Next command"))

    def test_the_standing_go_is_shown_without_the_users_word(self) -> None:
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", True)
        self.assertIn("- standing go: none", _section(hand_over.build(p.repo, 0), "Switches and limits"))
        standing_go.give(p.repo, MARKER, ["spec-gaps"], time.time() + 60)
        autonomy.did(p.repo, handoff.MilestoneStore(p.repo).current(), "spec-gap", go=1.0)
        page = hand_over.build(p.repo, 0)
        self.assertIn("- standing go: spec-gaps until 2", _section(page, "Switches and limits"))
        self.assertIn("on the standing go", _section(page, "Questions and what was done without asking"))
        self.assertNotIn(MARKER, page)

    def test_free_text_never_reaches_the_page(self) -> None:
        p = self.product(on=False)
        _set(p, state="delivered", last_verify={"ok": False, "round": 1, "app_error": MARKER, "tamper": [MARKER],
                                                "scenarios": {"ok": False, "failed_lines": [MARKER]}})
        state = {"status": "stopped", "message": MARKER, "slug": "one"}
        (p.repo / ".factory/state.json").write_text(json.dumps(state), encoding="utf-8")
        (p.repo / ".factory/notify.log").write_text(MARKER + "\n", encoding="utf-8")
        _put(p.repo / ".factory/runs.jsonl", {"key": "m1:order:1", "ticket": "m1", "backend": "vibe", "why": MARKER,
                                              "outcome": "failed", "start": 0, "end": 120, "tokens": {"input": 7}})
        autonomy.asked(p.repo, MARKER, "yes")
        autonomy.did(p.repo, handoff.MilestoneStore(p.repo).current(), "own-fix", saved_data=MARKER)
        page = hand_over.build(p.repo, 0)
        self.assertNotIn(MARKER, page)
        self.assertIn("1 tries, 1 unfinished, 2 min, 7 tokens", page)
        self.assertIn("1 questions, recommendation followed 1", page)
        self.assertIn("own-fix, round 1", page)
        self.assertIn("1 locked files", page)

    def test_an_old_record_and_missing_files_give_a_page(self) -> None:
        p = self.product(on=False)
        for name in ("state.json", "runs.jsonl"):
            (p.repo / ".factory" / name).unlink(missing_ok=True)
        code, page = _track("hand-over", p.repo)
        self.assertEqual(code, 0, page)
        self.assertIn("m1: spec, round 1 of 3", page)
        self.assertIn("none on record", page)
        self.assertIn("unknown (fewer than two readings)", page)


class LockedQuestion(tc._Case):
    """The run's own answer to a question takes a new baseline, so a changed locked test stops it first."""

    def asked(self, *, on: bool) -> tc._Product:
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", on)
        p.put("docs/spec.md", "# S\n- **R1**: greet\n")
        p.put("tests/test_old.py", "ASSERTED = 1\n")
        p.commit()
        _set(p, baseline=handoff.snapshot_baseline(p.repo), state="needs-clarification")
        p.put("tests/test_old.py", "ASSERTED = 2\n")
        p.commit()
        p.put(".handoff/questions.md", "- Q1: which name?\n")
        p.scenario({"clarify": {"files": {".handoff/answers.md": "Ada.\n"}}})
        return p

    def test_with_the_switch_on_the_run_waits_before_any_session(self) -> None:
        p = self.asked(on=True)
        baseline = p.milestone()["baseline"]
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual(p.state()["status"], "needs-user")
        self.assertIn("a locked test changed", p.state()["message"])
        self.assertEqual(p.runs("client-pm"), [])
        self.assertEqual((p.milestone()["state"], p.milestone()["baseline"]), ("needs-clarification", baseline))
        self.assertFalse((p.repo / ".factory/failures.json").exists())
        page = hand_over.build(p.repo, 0)
        self.assertIn("a locked test was changed", _section(page, "Waits for"))
        self.assertIn(f"factory_tool.py answer {p.repo} --text TEXT --on-word TEXT", _section(page, "Next command"))

    def test_a_go_that_covers_the_change_is_named_instead_of_the_users_word(self) -> None:
        p = self.asked(on=True)
        answer = f"factory_tool.py answer {p.repo} --text TEXT"
        standing_go.give(p.repo, MARKER, ["spec-gaps"], time.time() + 60)  # does not cover a locked test
        self.assertIn(f"{answer} --on-word TEXT", _section(hand_over.build(p.repo, 0), "Next command"))
        standing_go.give(p.repo, MARKER, ["locked-tests"], time.time() + 60)
        for state in ("needs-clarification", "scenarios"):
            with self.subTest(state=state):
                _set(p, state=state)
                page = hand_over.build(p.repo, 0)
                self.assertIn("Claude Code: the standing go covers", _section(page, "Waits for"))
                self.assertIn(f"{answer} --critical no", _section(page, "Next command"))
                self.assertNotIn("--on-word", page)
                self.assertNotIn(MARKER, page)
        _set(p, state="needs-user")
        p.put(".handoff/answers.md", f"NEEDS-USER: {MARKER}\n")
        page = hand_over.build(p.repo, 0)
        self.assertIn("the user: a question waits", _section(page, "Waits for"))
        self.assertIn(f"{answer} --critical no", _section(page, "Next command"))
        self.assertNotIn(MARKER, page)

    def test_the_checks_are_not_written_over_a_changed_locked_test(self) -> None:
        p = self.asked(on=True)
        _set(p, state="scenarios")
        p.scenario({"scenarios": td._delivery()["scenarios"]})
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual((p.state()["status"], p.runs("client-qa")), ("needs-user", []))
        self.assertFalse((p.repo / ".factory/failures.json").exists())
        command = f"factory_tool.py answer {p.repo} --text TEXT --on-word TEXT"
        self.assertIn(command, _section(hand_over.build(p.repo, 0), "Next command"))
        with contextlib.redirect_stdout(io.StringIO()):
            answer = ["answer", str(p.repo), "--text", "yes", "--on-word", "keep the new test"]
            self.assertEqual(factory_tool.main(answer), 0)
        self.assertEqual(p.milestone()["state"], "scenarios")
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual((p.milestone()["state"], len(p.runs("client-qa"))), ("ready-for-engineering", 1))

    def test_with_the_switch_off_the_run_answers_as_before(self) -> None:
        p = self.asked(on=False)
        baseline = p.milestone()["baseline"]
        self.assertEqual(p.run("--max-steps", "1"), 0)
        self.assertEqual(len(p.runs("client-pm")), 1)
        self.assertEqual(p.milestone()["state"], "ready-for-engineering")
        self.assertNotEqual(p.milestone()["baseline"], baseline)


class Readings(tc._Case):
    def test_a_run_leaves_one_reading_per_step(self) -> None:
        p = self.product(on=False)
        p.scenario(td._delivery())
        self.assertEqual(p.run(), 0)
        found = readings.rows(p.repo, "m1")
        self.assertEqual([r["key"] for r in found], ["m1:spec:1", "m1:scenarios:1", "m1:engineer:1"])
        self.assertTrue(all("gemini-weekly" in r["agy"] and "seven_day" in r["claude"] for r in found), found)
        self.assertIn("m1:engineer:1: AGY Gemini week", hand_over.build(p.repo, 0))

    def test_used_counts_rises_and_a_fall_as_a_reset(self) -> None:
        found = [{"claude": {"seven_day": share}} for share in (0.10, 0.15, 0.02, 0.05)]
        self.assertAlmostEqual(readings.used(found, "claude", "seven_day"), 0.10)
        self.assertIsNone(readings.used(found[:1], "claude", "seven_day"))


if __name__ == "__main__":
    unittest.main()
