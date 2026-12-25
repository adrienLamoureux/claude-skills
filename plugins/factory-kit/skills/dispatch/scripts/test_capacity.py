"""Tests for capacity.py. Fake tools only, and a temporary FACTORY_KIT_HOME.

Run: python3 -I -B plugins/factory-kit/skills/dispatch/scripts/test_capacity.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import capacity  # noqa: E402

DUBLIN = ZoneInfo("Europe/Dublin")
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=DUBLIN).timestamp()
LATER = "2099-01-01T00:00:00Z"
SAMPLE = ("You are currently using your subscription to power your Claude Code usage\n\n"
          "Current session: 18% used · resets Dec 24 at 3:40pm (Europe/Dublin)\n"
          "Current week (all models): 12% used · resets Dec 29 at 7pm (Europe/Dublin)\n\nWhat's contributing?")
PLAN_REFUSAL = "turn/start failed: [forbidden] Mistral 5 Flash (Preview) requires a plan upgrade"


def _win(wid: str, left: float, reset: str = LATER) -> dict:
    return {"id": wid, "name": "Limit Remaining", "remaining_fraction": left, "reset_time": reset}


GROUPS = {"command": {"name": "usage", "data": {"groups": [
    {"name": "Gemini Models", "buckets": [_win("gemini-weekly", 0.6), _win("gemini-5h", 0.8)]},
    {"name": "Claude and GPT models", "buckets": [_win("3p-weekly", 0.02), _win("3p-5h", 0.05)]}]}}}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        patch = mock.patch.dict(os.environ, {"FACTORY_KIT_HOME": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)

    def tool(self, name: str, answer: object, code: int = 0, sleep: int = 0) -> str:
        path = self.root / name
        (self.root / f"{name}.json").write_text(json.dumps(answer), encoding="utf-8")
        path.write_text(f"#!{sys.executable}\nimport sys, time\ntime.sleep({sleep})\n"
                        f"print(open({str(path) + '.json'!r}).read())\nsys.exit({code})\n", encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    def memory(self) -> dict:
        return json.loads((self.home / "capacity.json").read_text(encoding="utf-8"))


class Readings(Case):
    def test_agy_forms(self) -> None:
        nested = capacity.agy_windows(self.tool("agy", GROUPS), os.environ)
        self.assertEqual(nested["gemini-weekly"], {"remaining_fraction": 0.6, "reset_time": LATER})
        gemini, partner = capacity.split_agy(nested, NOW)
        self.assertEqual((gemini["windows"]["weekly"]["id"], gemini["windows"]["five_hour"]["remaining"]),
                         ("gemini-weekly", 0.8))
        self.assertEqual(partner["windows"]["weekly"]["remaining"], 0.02)
        for form in ({"windows": [_win("five_hour", 0.85)]}, [_win("five_hour", 0.85)],
                     {"windows": {"a": _win("five_hour", 0.85)}}, _win("five_hour", 0.85)):
            gemini, partner = capacity.split_agy(capacity.agy_windows(self.tool("agy", form), os.environ), NOW)
            self.assertEqual((list(gemini["windows"]), partner), (["five_hour"], None))

    def test_pool_and_window_told_only_by_names(self) -> None:
        bucket = {"name": "Weekly Limit Remaining", "remaining_fraction": 0.5}
        groups = {"groups": [{"name": "Claude and GPT models", "buckets": [dict(bucket, id="w", remaining_fraction=0.1)]},
                             {"name": "Gemini Models", "buckets": [dict(bucket, id="w")]}]}
        gemini, partner = capacity.split_agy(capacity.agy_windows(self.tool("agy", groups), os.environ), NOW)
        self.assertEqual((gemini["windows"]["weekly"]["remaining"], partner["windows"]["weekly"]["remaining"]),
                         (0.5, 0.1))

    def test_the_real_usage_answer(self) -> None:
        claude = self.tool("claude", {"is_error": False, "result": SAMPLE})
        windows = capacity.claude_reading(claude, os.environ, NOW)["windows"]
        self.assertEqual(windows["five_hour"], {"id": "five_hour", "remaining": 0.82, "resets_at":
                         datetime(2026, 12, 24, 15, 40, tzinfo=DUBLIN).timestamp()})
        self.assertEqual(windows["weekly"], {"id": "seven_day", "remaining": 0.88, "resets_at":
                         datetime(2026, 12, 29, 19, 0, tzinfo=DUBLIN).timestamp()})

    def test_reset_texts(self) -> None:
        for text, expected in (("Jan 2 at 12am (Europe/Dublin)", datetime(2027, 1, 2, tzinfo=DUBLIN).timestamp()),
                               ("11am (Europe/Dublin)", datetime(2026, 12, 25, 11, tzinfo=DUBLIN).timestamp()),
                               ("tomorrow", None), ("Dec 29 at 7pm (Mars/Base)", None), ("", None)):
            self.assertEqual(capacity._reset_epoch(text, NOW), expected, text)

    def test_a_failing_or_hanging_tool_gives_none(self) -> None:
        with mock.patch.object(capacity, "AGY_TIMEOUT_S", 0.3), mock.patch.object(capacity, "CLAUDE_TIMEOUT_S", 0.3):
            for code, sleep in ((1, 0), (0, 30)):
                agy = self.tool("agy", GROUPS, code, sleep)
                claude = self.tool("claude", {"result": SAMPLE}, code, sleep)
                self.assertIsNone(capacity.agy_windows(agy, os.environ))
                self.assertIsNone(capacity.claude_reading(claude, os.environ, NOW))
        cap = capacity.gather(str(self.root / "none"), "", os.environ, NOW)
        self.assertEqual(cap, dict.fromkeys(("agy", "agy_claude", "claude", "agy_raw", "vibe")))

    def test_reuse_and_the_last_reading(self) -> None:
        reset = "2026-12-24T12:25:00Z"  # 25 minutes after NOW
        agy = self.tool("agy", {"windows": [_win("gemini-weekly", 0.6), _win("gemini-5h", 0.8, reset),
                                            _win("3p-weekly", 0.5)]})
        claude = self.tool("claude", {"result": SAMPLE})
        first = capacity.gather(agy, claude, os.environ, NOW)
        self.assertEqual(first["agy_raw"]["windows"]["gemini-weekly"]["remaining_fraction"], 0.6)
        self.tool("agy", {}, 1)
        self.tool("claude", {}, 1)
        for age, kept in ((119, True), (1799, False), (1801, False), (-60, False)):
            cap = capacity.gather(agy, claude, os.environ, NOW + age)
            self.assertEqual(cap["claude"] is not None, kept or age == 1799, age)
            self.assertEqual(cap["agy"] is not None, kept, age)  # its 5-hour window reset at age 1500
            self.assertEqual(cap["agy_claude"] is not None, age >= 0 and age <= 1800, age)
        self.tool("agy", {"windows": [_win("gemini-weekly", 0.4)]})
        for age, max_age, left in ((60, 120, 0.6), (60, 0, 0.4)):
            cap = capacity.gather(agy, "", os.environ, NOW + age, max_age_s=max_age)
            self.assertEqual(cap["agy"]["windows"]["weekly"]["remaining"], left)

    def test_state_figures(self) -> None:
        cap = capacity.gather(self.tool("agy", GROUPS), self.tool("claude", {"result": SAMPLE}), os.environ, NOW)
        reserves = {"agy": {"weekly": 0.2, "five_hour": 0.15}, "claude": {"weekly": 0.25, "five_hour": 0.2}}
        usage, limits = capacity.state_figures(cap, reserves)
        self.assertEqual(sorted(usage), ["agy", "agy-claude", "claude"])
        self.assertEqual(usage["agy"]["windows"]["gemini-weekly"]["utilization"], 0.4)
        self.assertEqual(sorted(usage["agy-claude"]["windows"]), ["3p-5h", "3p-weekly"])
        self.assertEqual(limits, {"agy": {"gemini-weekly": 0.8, "gemini-5h": 0.85},
                                  "claude": {"seven_day": 0.75, "five_hour": 0.8}})


class NeverRaises(Case):
    def test_an_integer_too_large_for_a_figure(self) -> None:
        huge = int("9" * 400)
        agy = self.tool("agy", {"windows": [_win("gemini-weekly", huge), dict(_win("gemini-5h", 0.5), reset_time=huge),
                                            _win("3p-weekly", 0.4)]})
        cap = capacity.gather(agy, "", os.environ, NOW)
        self.assertEqual(cap["agy"]["windows"], {"five_hour": {"id": "gemini-5h", "remaining": 0.5, "resets_at": None}})
        (self.home / "capacity.json").write_text(json.dumps(
            {"version": 1, "claude": {"t": huge, "windows": {}}}), encoding="utf-8")
        self.assertEqual(capacity.gather("", "", {}, NOW)["vibe"]["kind"], "unreadable")

    def test_show_with_times_no_calendar_holds(self) -> None:
        self.home.mkdir()
        for reset in (1e17, 1e20, -1e20, 1e30):
            window = {"id": "seven_day", "remaining": 0.5, "resets_at": reset}
            vibe = {"until": abs(reset), "kind": "rate", "reason": "r", "t": NOW, "strikes": 1}
            (self.home / "capacity.json").write_text(json.dumps(
                {"version": 1, "claude": {"t": NOW, "windows": {"weekly": window}}, "vibe": vibe}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(capacity.main(["show"]), 0)
            self.assertIn("weekly 50% left", out.getvalue())
            self.assertIn("asked again: unknown", out.getvalue())

    def test_what_a_killed_writer_left_is_removed(self) -> None:
        self.home.mkdir()
        left, other = self.home / ".capacity.json-ab12_cd3.tmp", self.home / ".staffing.json-ab12_cd3.tmp"
        left.write_text("half", encoding="utf-8")
        other.write_text("not ours", encoding="utf-8")
        capacity.gather("", "", {}, NOW)
        self.assertEqual((left.exists(), other.exists()), (False, True))


class Vibe(Case):
    def test_every_row(self) -> None:
        rows = [("finished", None, "", "worked", "")]
        rows += [(o, None, "", "limit", "") for o in capacity.LIMIT_OUTCOMES]
        rows += [("terminated", None, "", "stopped", "")]
        for outcome, code, message, kind in (
                ("infrastructure_failure", None, "HTTP 402 code 2300", "money"),
                ("aborted", "usage_limit", "Overage is off", "money"),
                (None, "rate_limit", "Pay-As-You-Go spending cap", "money"),
                ("infrastructure_failure", None, PLAN_REFUSAL, "plan"),
                ("infrastructure_failure", None, "needs a Higher Plan", "plan"),
                ("infrastructure_failure", "rate_limit", "slow down", "rate"),
                ("infrastructure_failure", None, "429 Too Many Requests", "rate"),
                ("infrastructure_failure", "usage_limit", "429", "limit"),
                ("infrastructure_failure", None, "monthly allowance reached", "limit"),
                ("config_error", "invalid_api_key", "bad", "signin"),
                ("infrastructure_failure", None, "401: please sign in", "signin"),
                ("config_error", "sign_in_expired", "renew it", "signin"),
                ("usage_error", None, "no such flag", "setup"), ("config_error", None, "x", "setup"),
                ("aborted", None, "request 14290 failed", "unknown"), (None, None, "", "unknown")):
            rows.append((outcome, code, message, "unavailable", kind))
        for outcome, code, message, result, kind in rows:
            export = {"outcome": outcome, "error": {"code": code, "message": message}}
            got = capacity.classify_vibe(export, 2)
            self.assertEqual((got["result"], got["kind"]), (result, kind), (outcome, code, message))
            self.assertTrue(got["reason"])
        self.assertEqual(capacity.classify_vibe(None, 124)["result"], "limit")
        self.assertEqual(capacity.classify_vibe(None, 1)["kind"], "unknown")

    def test_retry_times_and_strikes(self) -> None:
        for kind, delay in (("plan", 86400), ("rate", 900), ("limit", 21600), ("signin", 21600),
                            ("setup", 86400), ("missing", 300), ("guard", 21600)):
            self.assertEqual(capacity.vibe_refused(kind, "r", NOW)["until"], NOW + delay, kind)
        delays = [capacity.vibe_refused("unknown", "r", NOW)["until"] - NOW for _ in range(6)]
        self.assertEqual(delays, [1800, 3600, 7200, 14400, 21600, 21600])
        capacity.vibe_worked()
        self.assertEqual(capacity.vibe_refused("unknown", "r", NOW)["until"], NOW + 1800)
        self.assertEqual(capacity.gather("", "", {}, NOW)["vibe"],
                         {"until": NOW + 1800, "kind": "unknown", "reason": "r"})
        self.assertIsNone(capacity.gather("", "", {}, NOW + 1800)["vibe"])

    def test_a_lost_sign_in_holds_until_a_newer_one_is_saved(self) -> None:
        tokens = self.home / "user/.vibe/factory-kit/oidc_tokens.json"
        with mock.patch.dict(os.environ, {"HOME": str(self.home / "user")}):
            for kind, saved_at, held in (("signin", None, True), ("signin", NOW - 1, True), ("signin", NOW + 1, False),
                                         ("plan", NOW + 1, True)):
                capacity.vibe_refused(kind, "r", NOW)
                if saved_at is not None:
                    tokens.parent.mkdir(parents=True, exist_ok=True)
                    tokens.touch()
                    os.utime(tokens, (saved_at, saved_at))
                self.assertEqual(capacity.gather("", "", {}, NOW + 2)["vibe"] is not None, held, (kind, saved_at))

    def test_what_agy_says_about_its_sign_in(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        tool = self.home / "agy"
        for said, code, expected in (("Signed in as x@example.com", 0, "in"), ("Error: not signed in; run it", 1, "out"),
                                     ("Error: could not verify saved credentials: dial", 1, "offline"),
                                     ("flag provided but not defined: -status", 2, "")):
            tool.write_text(f"#!/bin/sh\n[ \"$*\" = 'login --status' ] && echo '{said}' >&2\nexit {code}\n", encoding="utf-8")
            tool.chmod(0o755)
            self.assertEqual(capacity.agy_signin(str(tool), os.environ), expected, said)
        self.assertEqual((capacity.agy_signin("", {}), capacity.agy_signin("/nonexistent/agy", {})), ("", ""))
        tool.write_text("#!/bin/sh\nexec sleep 30\n", encoding="utf-8")
        self.assertEqual(capacity.agy_signin(str(tool), os.environ, lambda: True), "")
        with mock.patch.object(capacity, "SIGNIN_TIMEOUT_S", 0.3):
            self.assertEqual(capacity.agy_signin(str(tool), os.environ), "offline")

    def test_money_ends_only_with_vibe_clear(self) -> None:
        capacity.vibe_refused("money", "paid", NOW)
        capacity.vibe_refused("rate", "r", NOW)
        capacity.vibe_worked()
        code = f"import sys; sys.path.insert(0, {str(HERE)!r}); import capacity; " \
               "print(capacity.gather('', '', {}, 9e9)['vibe']['kind'])"
        after = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, check=True)
        self.assertEqual(after.stdout.strip(), "money")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            capacity.main(["show"])
            capacity.main(["vibe-clear"])
            capacity.main(["vibe-clear"])
        self.assertIn("until capacity.py vibe-clear", out.getvalue())
        self.assertIn("Nothing to clear", out.getvalue())
        self.assertIsNone(self.memory()["vibe"])

    def test_a_file_that_is_not_valid_holds_vibe_back(self) -> None:
        self.home.mkdir()
        for bad in ("{nope", '{"version": 2}', '{"version": 1, "claude": {"t": 1, "windows": {"weekly": {}}}}'):
            (self.home / "capacity.json").write_text(bad, encoding="utf-8")
            vibe = capacity.gather("", "", {}, NOW)["vibe"]
            self.assertEqual((vibe["kind"], vibe["until"]), ("unreadable", None), bad)
            self.assertEqual((self.home / "capacity.json.bad").read_text(encoding="utf-8"), bad)
            self.assertEqual(self.memory()["vibe"]["kind"], "unreadable")

    def test_two_processes_lose_nothing(self) -> None:
        code = f"import sys; sys.path.insert(0, {str(HERE)!r}); import capacity\n" \
               "for _ in range(25):\n    capacity.vibe_refused(sys.argv[1], 'r', 1.0)\n" \
               "    capacity._keep(sys.argv[2], {'t': 1.0, 'windows': {}}, 1.0)\n"
        procs = [subprocess.Popen([sys.executable, "-I", "-B", "-c", code, "unknown", key])
                 for key in ("claude", "agy_raw")]
        self.assertEqual([p.wait(timeout=60) for p in procs], [0, 0])
        memory = self.memory()
        self.assertEqual(memory["vibe"]["strikes"], 50)
        self.assertIsNotNone(memory["claude"])
        self.assertIsNotNone(memory["agy_raw"])

    def test_figures_and_ledger(self) -> None:
        usage = {"input_tokens": 100, "cached_input_tokens": 30, "output_tokens": 7, "total_tokens": 107}
        self.assertEqual(capacity.vibe_figures({"usage": usage, "cost_usd": 0.5}),
                         {"tokens": {"input": 70, "cache_write": 0, "cache_read": 30, "output": 7}, "cost_usd": 0.5})
        self.assertEqual(capacity.vibe_figures(None), {"tokens": None, "cost_usd": None})
        capacity.log_vibe({"order": "01-a", "message": "x" * 600})
        capacity.log_vibe({"order": "02-b", "message": ""})
        lines = (self.home / "vibe-ledger.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([len(json.loads(line)["message"]) for line in lines], [500, 0])


if __name__ == "__main__":
    unittest.main()
