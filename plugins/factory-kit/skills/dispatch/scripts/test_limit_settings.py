"""Claude Code's own time limit, the `limit-hit` notices and unknown setting names: never the real tools."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_reader
import order_sessions
import report
import returned_orders
import staffing
from test_contractor import _Case, _order, setUpModule, tearDownModule

__all__ = ["setUpModule", "tearDownModule"]


def _policy(given: dict) -> dict:
    return staffing._merge(staffing.SHAPE, given, "test")


def _ctx(policy: dict, answer: tuple = (True, "ok", {})) -> SimpleNamespace:
    ctx = SimpleNamespace(policy=policy, notices=[], limits=[], stop=lambda: False)
    ctx.notify = lambda kind, text: ctx.notices.append((kind, text))
    ctx.claude = lambda *a: ctx.limits.append(a[3]) or answer
    ctx.store = SimpleNamespace(current=lambda: {"orders": {"items": [{"id": "07-x", "status": "running"}]}})
    return ctx


class Settings(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_claude_code_has_its_own_time_limit_and_an_old_file_keeps_today_s(self) -> None:
        old = _policy({"contractor": {"time_limit_s": 100}})
        new = _policy({"contractor": {"time_limit_s": 100}, "claude_code": {"time_limit_s": 900}})
        self.assertEqual([staffing.claude_time_limit(p, "build") for p in (_policy({}), old, new)], [1200, 100, 900])
        self.assertEqual(staffing.order_time_limit(new["contractor"], "build"), 100)
        ctx = _ctx(new)
        order_sessions.claude_session(ctx, SimpleNamespace(copy=self.root), "p", "build", "claude", [])
        self.assertEqual((ctx.limits, ctx.notices), ([900 + order_sessions.SESSION_MARGIN_S], []))

    def test_a_timed_out_session_names_its_setting(self) -> None:
        ctx = _ctx(_policy({}), (False, "stopped after its time limit of 1320 s", {}))
        order_sessions.claude_session(ctx, SimpleNamespace(copy=self.root), "p", "build", "claude", [])
        self.assertEqual(ctx.notices, [("limit-hit", "07-x: stopped at its time limit; claude_code.time_limit_s is "
                                        "1200 in ~/.factory-kit/staffing.json")])

    def test_only_our_own_limits_give_a_notice(self) -> None:
        ctx = _ctx(_policy({}))
        for outcome in ("turn_limit", "token_limit", "deadline", None, "price_limit", "length", "refusal"):
            order_sessions.vibe_limit_hit(ctx, "18-a", "build", {"outcome": outcome}, {"result": "limit"})
        order_sessions.vibe_limit_hit(ctx, "18-a", "build", {"outcome": "finished"}, {"result": "worked"})
        said = [text.split("; ")[1].split(" in ~")[0] for _, text in ctx.notices]
        self.assertEqual(said, ["contractor.max_turns is 80", "contractor.max_tokens is 8000000",
                                "contractor.time_limit_s is 1200", "contractor.time_limit_s is 1200"])
        self.assertIn("cached re-reads", ctx.notices[1][1])

    def test_the_check_reader_gives_the_same_notice(self) -> None:
        ctx = _ctx(_policy({}))
        ctx.slug = "s"
        step = SimpleNamespace(ctx=ctx, m={"id": "m1"}, key=lambda s: "k", end=lambda *a: None, notice=str)
        proc = SimpleNamespace(returncode=1, stdout="", stderr="")
        with mock.patch.object(order_sessions, "read_export", return_value={"outcome": "token_limit"}), \
                mock.patch.object(check_reader.capacity, "log_vibe"), \
                mock.patch.object(check_reader.capacity, "vibe_worked"):
            check_reader._judge(step, SimpleNamespace(out=self.root), proc, 0.0)
        self.assertEqual([k for k, _ in ctx.notices], ["limit-hit"])
        self.assertIn("m1 check reading: stopped at token_limit; contractor.max_tokens", ctx.notices[0][1])

    def test_unknown_names_are_reported_and_nothing_is_refused(self) -> None:
        (self.root / "staffing.json").write_text(json.dumps(
            {"contractor": {"max_token": 5}, "products": {str(self.root): {"contracter": True}}}))
        policy = staffing.load_policy(self.root, self.root)
        self.assertEqual((policy["problem"], policy["unknown"]), ("", [
            "max_token is not a setting (max_tokens?)", "contracter is not a setting (contractor?)"]))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"FACTORY_KIT_HOME": str(self.root)}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(staffing.main(["show", str(self.root)]), 0)
        self.assertEqual(json.loads(out.getvalue())["unknown"], policy["unknown"])
        self.assertIn("max_token is not a setting", err.getvalue())
        notices = []
        order_sessions.offer(self.root, {"orders": None, "round": 1}, dict(policy, contractor_on=False),
                             lambda: "", lambda *a: notices.append(a))
        self.assertEqual(notices[0], ("unknown-setting", "max_token is not a setting (max_tokens?)"))

    def test_max_decisions_caps_a_batch(self) -> None:
        ctx = _ctx(_policy({"claude_code": {"max_decisions": 1}}))
        found = returned_orders._claude(ctx, {"orders": {"items": [{"decided_by": "claude"}]}})
        self.assertEqual(found, ("", "1 Claude Code sessions were already asked in this batch"))

    def test_a_kept_size_question_still_counts_after_a_script_decision(self) -> None:
        ctx = _ctx(_policy({"claude_code": {"max_decisions": 2}}))
        later = {"size": "kept", "decision": "agy", "decided_by": "script"}
        found = returned_orders._claude(ctx, {"orders": {"items": [later, dict(later)]}})
        self.assertEqual(found, ("", "2 Claude Code sessions were already asked in this batch"))

    def test_the_report_counts_limit_stops(self) -> None:
        (self.root / ".factory").mkdir()
        (self.root / ".factory" / "notify.log").write_text(
            "t factory s: limit-hit \u2014 a\nt factory s: order-done \u2014 b\nt factory s: limit-hit \u2014 c\n",
            encoding="utf-8")
        rep = report.build(self.root)
        self.assertEqual(rep["limit_stops"], 2)
        self.assertIn("limit stops: 2", report.render(rep))


class EndToEnd(_Case):
    def test_every_try_that_stops_at_our_limit_is_told_once(self) -> None:
        p = self.product()
        p.ordered({"01-a": _order()})
        p.scenario({"vibe": {"export": {"outcome": "turn_limit"}}})
        self.assertEqual(p.run("--max-steps", "1"), 0)
        hits = [line for line in p.text(".factory/notify.log").splitlines() if ": limit-hit " in line]
        self.assertEqual(len(hits), len(p.calls("vibe")))
        self.assertIn("01-a: stopped at turn_limit; contractor.max_turns is 80", hits[0])


if __name__ == "__main__":
    unittest.main()
