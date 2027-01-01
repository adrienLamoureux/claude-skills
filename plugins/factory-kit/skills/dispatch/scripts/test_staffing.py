"""Tests for staffing.py: one table per group of rows, a temporary factory home, no program is started.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_staffing.py
"""
from __future__ import annotations

import collections
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import staffing as st  # noqa: E402

W, F, V = 9000.0, 5000.0, 7000.0  # weekly reset, 5-hour reset, Vibe's retry time
OFF = {"weekly": 0, "five_hour": 0}


def reading(week=0.9, five=0.9, wr=W, fr=F):
    given = {"weekly": (week, wr), "five_hour": (five, fr)}
    return {"t": 0, "windows": {k: {"id": k, "remaining": left, "resets_at": at}
                                for k, (left, at) in given.items() if left is not None}}


def policy(on=True, backup=False, agy=None, claude=None):
    out = st._merge(st.SHAPE, {}, "test")
    out["reserves"].update({k: v for k, v in (("agy", agy), ("claude", claude)) if v})
    off = {f"{name}_on": False for name in (*st.LESS_AGY, *st.OWN_STEPS)}
    return dict(out, **off, contractor_on=on, check_reader_on=False, screen_review_on=True, claude_backup=backup,
                problem="")


def refused(until=V):
    return {"until": until, "kind": "plan", "reason": "Vibe needs a higher plan."}


# (row, step, reading, policy, new milestone's expected cost or None, who, until)
STEPS = [
    ("A1", "claude", None, policy(claude=OFF), None, "claude", None),
    ("A1", "agy", reading(0.01, 0.01), policy(agy=OFF), 0.6, "agy", None),
    ("A2", "claude", None, policy(), None, "hold", None),
    ("A2", "agy", reading(five=None), policy(), None, "hold", None),
    ("A2", "agy", reading(week=None), policy(agy={"weekly": 0, "five_hour": 0.1}), None, "hold", None),
    ("A3", "claude", reading(week=0.24), policy(), None, "hold", W),
    ("A3", "agy", reading(five=0.14), policy(), 0.11, "hold", F),
    ("A3", "agy", reading(0.1, 0.1), policy(), None, "hold", W),
    ("A3", "agy", reading(0.1, 0.1, wr=None), policy(), None, "hold", None),
    ("A3", "claude", reading(week=0.1, wr=-5.0), policy(), None, "hold", -5.0),
    ("A4", "agy", reading(week=0.30), policy(), 0.11, "hold", W),
    ("A4", "agy", reading(week=0.79), policy(), 0.99, "hold", W),
    ("A5", "agy", reading(week=0.80), policy(), 0.99, "agy", None),
    ("A5", "agy", reading(week=0.31), policy(), 0.11, "agy", None),
    ("A5", "agy", reading(week=0.21), policy(), None, "agy", None),
    ("A5", "claude", reading(0.25, 0.20), policy(), None, "claude", None),
    ("A5", "claude", reading(five=1 - 80 / 100), policy(), None, "claude", None),
]
ROOM = {"agy": reading(0.30), "claude": reading(0.60)}
# (row, what differs from "Vibe ready, all else full", policy, kind, attempts, authors, who, until)
ORDERS = [
    ("O1", {}, policy(on=False), "build", 0, [], "return", None),
    ("O1", {"vibe": refused()}, policy(on=False, backup=True), "review", 2, [], "return", None),
    ("O2", {}, policy(), "build", 2, [], "return", None),
    ("O2", {"vibe": refused()}, policy(backup=True), "fix", 3, [], "return", None),
    ("O3", {}, policy(), "review", 0, ["vibe"], "return", None),
    ("O3", {"vibe": refused(), **ROOM}, policy(backup=True), "review", 1, ["claude", "vibe"], "return", None),
    ("O4", {}, policy(), "build", 1, ["vibe"], "vibe", None),
    ("O4", {"agy": reading(0.01)}, policy(), "review", 0, [], "vibe", None),
    ("O5", {"vibe": refused(), "agy": None}, policy(), "build", 0, [], "hold", V),
    ("O5", {"vibe": refused(None), "agy": reading(five=None)}, policy(backup=True), "test", 0, [], "hold", None),
    ("O6", {"vibe": refused(), "agy": reading(0.1)}, policy(), "build", 0, [], "hold", V),
    ("O6", {"vibe": refused(), "agy": reading(five=0.1)}, policy(backup=True), "build", 0, [], "hold", F),
    ("O6", {"vibe": refused(None), "agy": reading(0.1)}, policy(), "build", 0, [], "hold", W),
    ("O6", {"vibe": refused(None), "agy": reading(0.1, wr=None)}, policy(), "build", 0, [], "hold", None),
    ("O7", {"vibe": refused(), **ROOM}, policy(backup=True), "build", 0, [], "claude", None),
    ("O7", {"vibe": refused(), "agy": reading(0.34), "claude": reading(0.51, 0.20)}, policy(backup=True),
     "review", 1, [], "claude", None),
    ("O8", {"vibe": refused(), **ROOM}, policy(), "build", 0, [], "return", None),
    ("O8", {"vibe": refused(), **ROOM, "agy": reading(0.35)}, policy(backup=True), "build", 0, [], "return", None),
    ("O8", {"vibe": refused(), **ROOM, "claude": reading(0.50)}, policy(backup=True), "build", 0, [], "return", None),
    ("O8", {"vibe": refused(), **ROOM, "claude": reading(0.60, 0.19)}, policy(backup=True), "build", 0, [],
     "return", None),
    ("O8", {"vibe": refused(), **ROOM, "claude": None}, policy(backup=True), "build", 0, [], "return", None),
    ("O8", {"vibe": refused(), **ROOM}, policy(backup=True), "fix", 1, ["claude"], "return", None),
    ("O8", {"vibe": refused(), "agy": None}, policy(backup=True, agy=OFF), "build", 0, [], "return", None),
    # a weekly reserve of Claude Code over the 50% of O7 counts instead of it
    ("O7", {"vibe": refused(), **ROOM, "claude": reading(0.65)},
     policy(backup=True, claude={"weekly": 0.60, "five_hour": 0.20}), "build", 0, [], "claude", None),
    ("O8", {"vibe": refused(), **ROOM, "claude": reading(0.55)},
     policy(backup=True, claude={"weekly": 0.60, "five_hour": 0.20}), "build", 0, [], "return", None),
    ("O3", {}, policy(), "design", 0, ["vibe"], "return", None),
    ("O4", {"agy": reading(0.01)}, policy(), "design", 1, [], "vibe", None),
    # a design check never goes to Claude Code, and never waits
    ("O9", {"vibe": refused(), **ROOM}, policy(backup=True), "design", 0, [], "return", None),
    ("O9", {"vibe": refused(None), "agy": reading(0.1)}, policy(), "design", 1, [], "return", None),
]


class RuleTest(unittest.TestCase):
    def check(self, got, who, until):
        self.assertEqual((got["who"], got["until"]), (who, until), got["reason"])
        self.assertRegex(got["reason"], r"^[A-Z].*\.$")
        self.assertNotRegex(got["reason"], r"Claude(?! Code)")

    def test_claude_code_is_the_backup_unless_switched_off(self):
        default = dict(st._merge(st.SHAPE, {}, "test"), contractor_on=True, problem="")
        order = {"kind": "build", "attempts": 0, "authors": []}
        for rules, claude, who in ((default, 0.60, "claude"), (default, 0.50, "return"),
                                   (dict(default, claude_backup=False), 0.60, "return")):
            with self.subTest(claude=claude, on=rules["claude_backup"]):
                cap = {"agy": reading(0.30), "claude": reading(claude), "vibe": refused()}
                self.check(st.staff_order(cap, rules, 0, order), who, None)

    def test_every_row_has_two_cases(self):
        seen = collections.Counter(case[0] for case in STEPS + ORDERS)
        rows = [f"A{n}" for n in range(1, 6)] + [f"O{n}" for n in range(1, 10)]
        self.assertEqual([r for r in rows if seen[r] < 2], [])

    def test_steps(self):
        for row, worker, left, rules, expected, who, until in STEPS:
            with self.subTest(row=row, worker=worker, left=left):
                cap = {worker: left}
                if worker == "claude":
                    got = st.staff_client(cap, rules, 0)
                else:
                    got = st.staff_engineer(cap, rules, 0, new_milestone=expected is not None, expected=expected or 0.5)
                self.check(got, who, until)

    def test_orders(self):
        for row, differs, rules, kind, attempts, authors, who, until in ORDERS:
            with self.subTest(row=row, differs=differs, kind=kind):
                cap = {"agy": reading(), "claude": reading(), "vibe": None, **differs}
                order = {"kind": kind, "attempts": attempts, "authors": authors}
                self.check(st.staff_order(cap, rules, 0, order), who, until)

    def test_a_design_check_without_vibe_comes_back_and_says_why(self):
        got = st.staff_order({"agy": None, "claude": None, "vibe": refused()}, policy(backup=True), 0,
                             {"kind": "design", "attempts": 0, "authors": []})
        self.assertEqual(got["reason"], "Vibe is not available and a design check is never handed to Claude Code, "
                                        "so Engineering does it.")

    def test_the_approval_of_a_corrected_test_is_claude_codes_or_nobodys(self):
        """It takes the reserves of a Claude Code step and never holds; neither Vibe nor AGY Gemini is looked at."""
        asked = {"kind": st.APPROVAL, "attempts": 0, "authors": []}
        for claude, rules, who in ((reading(0.25, 0.20), policy(), "claude"), (None, policy(claude=OFF), "claude"),
                                   (reading(week=0.24), policy(), "return"), (reading(five=0.19), policy(), "return"),
                                   (None, policy(), "return"), (reading(), policy(on=False), "return")):
            with self.subTest(claude=claude, who=who):
                cap = {"agy": None, "claude": claude, "vibe": None}
                got = st.staff_order(cap, rules, 0, asked)
                self.assertEqual(got["who"], who, got["reason"])
                self.assertNotRegex(got["reason"], r"Claude(?! Code)")

    def test_only_a_design_order_on_flash_takes_the_design_effort(self):
        for model, kind, effort in (("mistral-5-flash", "design", "max"), ("mistral-5-flash", "review", "high"),
                                    ("mistral-5-flash", "build", "high"), ("mistral-5-nano", "design", "high"),
                                    ("mistral-5-flash-2", "design", "high")):
            with self.subTest(model=model, kind=kind):
                cfg = {"model": model, "thinking": "high", "design_thinking": "max"}
                self.assertEqual(st.order_thinking(cfg, kind), effort)

    def test_reason_gives_percentages(self):
        got = st.staff_engineer({"agy": reading(week=0.20)}, policy(), 0, new_milestone=True, expected=0.11)
        self.assertEqual(got["reason"], "AGY Gemini has 20% of its week left; starting a new milestone needs 31%.")

    def test_expected_cost(self):
        def run(mid, start, end, reset="r1"):
            return {"key": f"{mid}:engineer:1", "quota_start": {"gemini-weekly": {"remaining_fraction": start,
                    "reset_time": "r1"}}, "quota_end": {"gemini-weekly": {"remaining_fraction": end,
                    "reset_time": reset}}}
        runs = [run("m1", 0.9, 0.1), run("m2", 0.9, 0.8), run("m2", 0.8, 0.7), run("m3", 0.7, 0.6),
                run("m4", 0.6, 0.3), run("m5", 0.3, 0.2), run("m5", 0.2, 0.9, "r2"), {"key": "m6:spec:1"}]
        mids = ["m1", "m2", "m3", "m4", "m5", "m6"]
        self.assertAlmostEqual(st.expected_cost(runs, mids, policy()), 0.2)  # m2, m3, m4 of the last five
        self.assertEqual(st.expected_cost(runs, mids[:2], policy()), 0.11)
        self.assertEqual(st.expected_cost(runs, mids[2:], policy()), 0.11)  # m5 crossed a reset, m6 has no reading
        for points, cost in ((0.3, 0.3), (0, 0.02), (1, 0.60)):
            self.assertEqual(st.expected_cost(runs, mids, dict(policy(), milestone_points=points)), cost)


class FileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.repo = Path(tmp.name) / "home", Path(tmp.name) / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        self.file = self.home / "staffing.json"
        env = mock.patch.dict(os.environ, {"FACTORY_KIT_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return st.main(list(argv)), out.getvalue()

    def test_missing_keys_take_defaults_and_links_are_followed(self):
        got = st.load_policy(self.repo)
        self.assertEqual(got, policy(on=False, backup=True))
        self.assertEqual((got["milestone_points"], got["claude_backup"], got["contractor"]), (None, True, {
            "model": "mistral-5-flash", "thinking": "high", "design_thinking": "max", "max_turns": 80,
            "max_tokens": 8000000, "time_limit_s": None}))
        link = self.home / "link"
        link.symlink_to(self.repo)
        self.file.write_text(json.dumps({"reserves": {"agy": {"weekly": 0.5}}, "products": {
            str(link): {"contractor": True}}}))
        got = st.load_policy(self.repo, self.home)
        self.assertEqual(got["reserves"]["agy"], {"weekly": 0.5, "five_hour": 0.15})
        self.assertEqual((got["contractor_on"], got["problem"]), (True, ""))

    def test_the_check_tester_and_unattended_settings(self):
        got = st.load_policy(self.repo)
        self.assertEqual((got["checks"], got["unattended"]), (
            {"model": "opus", "effort": "medium"}, {"fixes_in_a_row": 1, "go_hours": 24, "go_max_hours": 72}))
        for given in ({"checks": {"model": " "}}, {"checks": {"effort": "huge"}}, {"checks": []},
                      {"unattended": {"fixes_in_a_row": 0}}, {"unattended": {"go_hours": 1.5}},
                      {"unattended": {"go_max_hours": True}}):
            with self.subTest(given=given):
                self.file.write_text(json.dumps(given))
                self.assertIn("is not valid", st.load_policy(self.repo)["problem"])

    def test_effort_follows_the_model_unless_the_file_names_one(self):
        for given, effort in (({}, "high"), ({"model": "mistral-5-flash"}, "high"), ({"model": "mistral-5-nano"}, "low"),
                              ({"model": "mistral-5-nano", "thinking": "high"}, "high")):
            with self.subTest(given=given):
                self.file.write_text(json.dumps({"contractor": given}))
                got = st.load_policy(self.repo)
                self.assertEqual((got["contractor"]["thinking"], got["problem"]), (effort, ""))

    def test_a_time_limit_is_null_or_a_whole_number_of_seconds(self):
        for given, valid in ((None, True), (900, True), (0, False), (True, False), ("1800", False)):
            with self.subTest(given=given):
                self.file.write_text(json.dumps({"contractor": {"time_limit_s": given}}))
                got = st.load_policy(self.repo)
                self.assertEqual((got["problem"] == "", got["contractor"]["time_limit_s"]),
                                 (valid, given if valid else None))
        kinds = ("build", "test", "fix", "review", "design")
        for named, limits in ((None, [1200, 1800, 1200, 1200, 1200]), (900, [900] * 5)):
            self.assertEqual([st.order_time_limit({"time_limit_s": named}, kind) for kind in kinds], limits)

    def test_a_file_that_is_not_valid_turns_the_contractor_and_the_check_reader_off(self):
        on = {"products": {str(self.repo): {"contractor": True, "check_reader": True}}}
        bad = ["{", "[]", {"version": 2}, {"reserves": {"agy": {"weekly": 1.5}}}, {"milestone_points": True},
               {"claude_backup": "yes"}, {"contractor": {"max_turns": 0}}, {"contractor": {"design_thinking": " "}}, {"reserves": []},
               {"products": {"bridge": {}}}, {"products": {str(self.repo): {"contractor": True, "check_reader": 1}}},
               {"products": {str(self.repo): {"contractor": "yes", "check_reader": True}}},
               {"products": {str(self.repo): {"contractor": True, "screen_review": "no"}}}]
        for given in bad:
            with self.subTest(given=given):
                text = given if isinstance(given, str) else json.dumps({**on, **given})
                self.file.write_text(text)
                got = st.load_policy(self.repo)
                problem = got.pop("problem")
                self.assertIn("is not valid", problem)
                self.assertIn("and the contractor and the check reader are off.", problem)
                self.assertEqual({**got, "problem": ""}, policy(on=False, backup=True))
                for command in ("contractor", "check-reader"):
                    self.assertEqual(self.run_main(command, "on", str(self.repo))[0], 1)
                self.assertEqual(self.file.read_text(), text)

    def test_switch_keeps_the_users_keys_and_writes_no_defaults(self):
        self.file.write_text(json.dumps({"note": "mine", "claude_backup": True}))
        code, said = self.run_main("contractor", "on", str(self.repo))
        self.assertEqual(code, 0)
        self.assertIn("Mistral", said)
        self.assertIn("Pay-as-you-go must be off at console.mistral.ai", said)
        self.assertIn("with your Mistral plan and not with an API key", said)
        self.assertIn("VIBE_HOME=~/.vibe/factory-kit VIBE_TOKEN_STORE=file vibe --setup", said)
        real = os.path.realpath(self.repo)
        self.assertEqual(json.loads(self.file.read_text()), {
            "version": 1, "note": "mine", "claude_backup": True, "products": {real: {"contractor": True}}})
        self.assertIn('"contractor_on": true', self.run_main("show", str(self.repo))[1])
        self.assertEqual(self.run_main("contractor", "off", str(self.repo))[0], 0)
        self.assertFalse(st.load_policy(self.repo)["contractor_on"])
        self.assertEqual(self.run_main("contractor", "on", str(self.repo / "typo"))[0], 1)

    def test_each_switch_leaves_the_other_as_it_was(self):
        real = os.path.realpath(self.repo)

        def now():
            got = st.load_policy(self.repo)
            return got["contractor_on"], got["check_reader_on"]

        code, said = self.run_main("check-reader", "on", str(self.repo))
        self.assertEqual(code, 0)
        self.assertEqual(said.splitlines()[:2], [
            f"Check reader on for {real}.",
            "Vibe will be given docs/spec.md and the hidden checks of each milestone, so they go to Mistral."])
        self.assertEqual(json.loads(self.file.read_text())["products"], {real: {"check_reader": True}})
        self.assertEqual(now(), (False, True))
        other = self.run_main("contractor", "on", str(self.repo))[1]
        self.assertEqual(said.splitlines()[2:], other.splitlines()[2:])  # pay-as-you-go and the sign-in, the same
        self.assertEqual(now(), (True, True))
        for command, left in (("contractor", (False, True)), ("check-reader", (False, False))):
            code, said = self.run_main(command, "off", str(self.repo))
            self.assertEqual((code, len(said.splitlines()), now()), (0, 1, left))
        st.set_contractor(self.repo, True)
        st.set_switch(self.repo, "check_reader", False)
        self.assertEqual(now(), (True, False))
        self.assertEqual(self.run_main("check-reader", "on", str(self.repo / "typo"))[0], 1)

    def test_screen_review_is_on_until_switched_off_and_leaves_the_other_switches(self):
        real = os.path.realpath(self.repo)
        self.file.write_text(json.dumps({"version": 1, "products": {real: {"contractor": True}}}))

        def now():
            got = st.load_policy(self.repo)
            return got["contractor_on"], got["check_reader_on"], got["screen_review_on"]

        self.assertEqual(now(), (True, False, True))  # a file from before the switch
        for switch, on in (("off", False), ("on", True)):
            code, said = self.run_main("screen-review", switch, str(self.repo))
            self.assertEqual((code, said, now()), (0, f"Screen review {switch} for {real}.\n", (True, False, on)))
        self.assertNotIn("unknown", st.load_policy(self.repo))

    def on(self):
        got = st.load_policy(self.repo)
        return [name for name in st.LESS_AGY if got[f"{name}_on"]]

    def test_an_old_file_and_an_invalid_file_leave_all_four_off(self):
        real, every = os.path.realpath(self.repo), dict.fromkeys(st.LESS_AGY, True)
        old = {"version": 1, "products": {real: {"contractor": True}}}
        for given in (old, {"products": {real: every}, "less_agy": {"review_effort": "max "}},
                      {"products": {real: every}, "less_agy": {"milestone_limit": 30}},
                      {"products": {real: {**every, "claude_orders": "yes"}}}):
            with self.subTest(given=given):
                self.file.write_text(json.dumps(given))
                self.assertEqual(self.on(), [])
        self.file.write_text(json.dumps(old))
        got = st.load_policy(self.repo)
        self.assertEqual((got["problem"], got["less_agy"]), ("", {
            "review_model": "sonnet", "review_effort": "high", "review_time_limit_s": 1800, "milestone_limit": None}))
        step = {"kind": st.CLAUDE_STEP, "attempts": 0, "authors": []}  # needs no contractor, and holds
        for left, who in ((reading(), "claude"), (reading(week=0.1), "hold")):
            self.assertEqual(st.staff_order({"claude": left}, policy(on=False), 0, step)["who"], who)

    def test_less_agy_turns_all_four_on_and_off_and_leaves_the_others(self):
        real = os.path.realpath(self.repo)
        others = {"contractor": True, "screen_review": False}
        self.file.write_text(json.dumps({"version": 1, "products": {real: others}}))
        for switch, on in (("on", True), ("off", False)):
            code, said = self.run_main("less-agy", switch, str(self.repo))
            self.assertEqual((code, said), (0, f"Less agy {switch} for {real}.\n"))
            self.assertEqual(self.on(), list(st.LESS_AGY) if on else [])
            self.assertEqual(json.loads(self.file.read_text())["products"][real],
                             {**others, **dict.fromkeys(st.LESS_AGY, on)})
        code, said = self.run_main("claude-reviews", "on", str(self.repo))
        self.assertEqual((code, said, self.on()), (0, f"Claude reviews on for {real}.\n", ["claude_reviews"]))
        self.assertNotIn("unknown", st.load_policy(self.repo))

    def test_autonomy_is_off_unless_said_and_less_agy_does_not_touch_it(self):
        real = os.path.realpath(self.repo)
        for entry in ({"contractor": True}, {"autonomy": "yes"}):  # an old file, then an invalid one
            self.file.write_text(json.dumps({"version": 1, "products": {real: entry}}))
            self.assertFalse(st.load_policy(self.repo)["autonomy_on"])
        self.file.unlink()
        self.assertEqual(self.run_main("less-agy", "on", str(self.repo))[0], 0)
        self.assertFalse(st.load_policy(self.repo)["autonomy_on"])
        self.assertEqual(self.run_main("autonomy", "on", str(self.repo)), (0, f"Autonomy on for {real}.\n"))
        self.assertEqual(self.run_main("less-agy", "off", str(self.repo))[0], 0)
        got = st.load_policy(self.repo)
        self.assertTrue(got["autonomy_on"])
        self.assertNotIn("unknown", got)


if __name__ == "__main__":
    unittest.main()
