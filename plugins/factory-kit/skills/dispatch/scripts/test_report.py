"""Tests for report.py (contract C4): temp .factory fixtures, no launchd, no model.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_report.py
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import report  # noqa: E402

NOW = 1797673900.0
TOK = {"input": 1200, "cache_write": 8000, "cache_read": 90000, "output": 2100}
TOP = {"version", "repo", "slug", "generated_at", "status", "message", "beat_age_s", "step", "pause", "tickets",
       "milestones", "totals", "by_role", "by_model", "by_pool", "pools", "windows", "operations"}
GROUP = {"name", "sessions", "unknown_tokens", "unknown_cost", "cost_usd", "tokens"}
STEP = {"key", "kind", "ticket", "role", "model", "effort", "attempt", "pool", "worker", "age_s"}
POOL = {"name", "backend", "state", "why", "back_in_s"}
WINDOW = {"backend", "pool", "name", "utilization", "limit", "limit_source", "resets_in_s", "seen_age_s"}
OP = {"kind", "key", "ticket", "role", "model", "effort", "pool", "worker", "t", "at", "duration_s", "cost_usd", "tokens",
      "outcome", "detail"}


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def run_line(seq: int, key: str = "a:build:1", **kw) -> dict:
    line = {"seq": seq, "key": key, "ticket": "a", "role": "builder", "backend": "claude", "model": "haiku",
            "effort": "medium", "attempt": 1, "start": NOW - 100 - seq, "end": NOW - 40 - seq, "cost_usd": 0.04,
            "outcome": "progressed", "tokens": TOK}
    line.update(kw)
    return line


class ReportCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "demo run"
        self.f = self.repo / ".factory"
        self.f.mkdir(parents=True)
        self.state(status="running", message="a:build:1 on claude (attempt 1)", last_beat=NOW - 4, pausable=True)

    def state(self, **kw) -> None:
        path = self.f / "state.json"
        cur = json.loads(path.read_text()) if path.exists() else {"slug": "demo"}
        cur.update(kw)
        path.write_text(json.dumps(cur))

    def put(self, name: str, data) -> None:
        (self.f / name).write_text(data if isinstance(data, str) else json.dumps(data))

    def runs(self, *lines: dict) -> None:
        self.put("runs.jsonl", "".join(json.dumps(x) + "\n" for x in lines))

    def build(self, last: int = 10) -> dict:
        return report.build(self.repo, last, NOW)

    def test_key_set_and_figures(self) -> None:
        self.runs(run_line(1), run_line(2, "b:build:1", tokens=None, cost_usd=None, role="judge"))
        self.state(step={"key": "b:build:1", "kind": "build", "ticket": "b", "role": "builder", "model": "haiku",
                         "effort": "medium", "attempt": 1, "started": NOW - 240},
                   usage={"claude": {"windows": {"five_hour": {"utilization": 0.62, "resets_at": NOW + 4800}},
                                     "seen_at": NOW - 12}}, limits={"claude": {"five_hour": 0.85}})
        self.put("gates.jsonl", json.dumps({"t": NOW - 30, "key": "a:gate:1", "ticket": "a", "ok": True}) + "\n")
        self.put("tickets.json", {"tickets": [{"id": "a", "state": "done"}, {"id": "b", "state": "build"},
                                              {"id": "c", "state": "todo"}]})
        self.put("milestones.json", {"milestones": [{"id": "m1", "state": "build", "tickets": ["a", "b", "c"]}]})
        rep = self.build()
        self.assertEqual(set(rep), TOP)
        self.assertEqual(set(rep["step"]), STEP)
        self.assertEqual(set(rep["totals"]), GROUP)
        self.assertEqual(set(rep["windows"][0]), WINDOW)
        self.assertTrue(all(set(o) == OP for o in rep["operations"]))
        self.assertEqual(rep["step"]["age_s"], 240.0)
        self.assertEqual(rep["tickets"], {"total": 3, "done": 1, "dropped": 0, "needs_user": 0, "open": 2})
        self.assertEqual(rep["milestones"], [{"id": "m1", "state": "build", "tickets_done": 1, "tickets_total": 3}])
        self.assertEqual(rep["totals"], {"name": "total", "sessions": 2, "unknown_tokens": 1, "unknown_cost": 1,
                                         "cost_usd": 0.04, "tokens": TOK})
        self.assertEqual([g["name"] for g in rep["by_role"]], ["builder", "judge"])
        w = rep["windows"][0]
        self.assertEqual((w["limit"], w["limit_source"], w["resets_in_s"], w["seen_age_s"]), (0.85, "run", 4800.0, 12.0))
        self.assertEqual([o["kind"] for o in rep["operations"]], ["gate", "session", "session"])
        self.assertIn("status: running", report.render(rep))
        for head in ("step:", "pause:", "milestones:", "tickets:", "usage claude five_hour:", "by role:",
                     "by model:", "last operations:"):
            self.assertIn(head, [x[:len(head)] for x in report.render(rep).splitlines()])
        self.assertEqual(len(self.build(1)["operations"]), 1)

    def test_empty_run_is_all_null(self) -> None:
        empty = self.root / "empty"
        (empty / ".factory").mkdir(parents=True)
        rep = report.build(empty, 10, NOW)
        self.assertEqual((rep["status"], rep["step"], rep["totals"]["tokens"], rep["operations"]), ("absent", None, None, []))

    def test_unknown_is_not_zero_and_old_lines_fall_back_to_the_log(self) -> None:
        old = run_line(1)
        del old["tokens"]
        no_result = run_line(2, "b:build:1")
        del no_result["tokens"]
        self.runs(old, no_result, run_line(3, "c:build:1", tokens=None))
        steps = self.f / "steps"
        steps.mkdir()
        usage = {"input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": 9}
        (steps / "001-a-build-1-a1.jsonl").write_text(
            json.dumps({"type": "result", "usage": {"input_tokens": 1}}) + "\n" +
            json.dumps({"type": "result", "usage": usage}) + "\n", encoding="utf-8")
        (steps / "002-b-build-1-a1.jsonl").write_text('{"type": "assistant"}\n{"type": "res', encoding="utf-8")
        (self.root / "outside.jsonl").write_text(json.dumps({"type": "result", "usage": usage}))
        (steps / "003-c-build-1-a1.jsonl").symlink_to(self.root / "outside.jsonl")
        t = self.build()["totals"]
        self.assertEqual(t["tokens"], {"input": 5, "cache_write": 0, "cache_read": 9, "output": 7})
        self.assertEqual((t["sessions"], t["unknown_tokens"]), (3, 2))

    def test_limits_from_state_and_config_without_writing(self) -> None:
        use = {"claude": {"windows": {"five_hour": {"utilization": 0.5, "resets_at": NOW - 60}}, "seen_at": 0}}
        self.state(usage=use)
        w = self.build()["windows"][0]
        self.assertEqual((w["limit"], w["limit_source"], w["resets_in_s"], w["seen_age_s"]), (0.85, "config", -60.0, None))
        self.assertIn("(from config.json)", report.render(self.build()))
        self.assertIn("reset since the last reading", report.render(self.build()))
        self.put("config.json", {"backends": {"claude": {"limits": {"five_hour": 0.3}}}})
        self.assertEqual(self.build()["windows"][0]["limit"], 0.3)
        self.state(limits={"claude": {"five_hour": 0.5}})
        self.assertEqual(self.build()["windows"][0]["limit_source"], "run")
        (self.f / "config.json").unlink()
        self.build()
        self.assertFalse((self.f / "config.json").exists())

    def test_pending_and_script_step(self) -> None:
        self.assertEqual(self.build()["pause"], {"supported": True, "requested": False, "pending": False})
        (self.f / "pause").write_text("{}")
        self.assertEqual(self.build()["pause"], {"supported": True, "requested": True, "pending": True})
        self.state(status="paused")
        self.assertEqual(self.build()["pause"], {"supported": True, "requested": True, "pending": False})
        self.state(status="running", script={"key": "a:gate:1", "kind": "gate", "ticket": "a", "started": NOW - 5})
        self.assertEqual(self.build()["step"], {"key": "a:gate:1", "kind": "gate", "ticket": "a", "role": None,
                                                "model": None, "effort": "", "attempt": 0, "pool": None, "worker": None,
                                                "age_s": 5.0})
        self.state(pausable=None)
        self.assertFalse(self.build()["pause"]["supported"])

    def test_hidden_text_never_appears_and_nothing_is_written(self) -> None:
        secret = "SECRET-scenario-id"
        scen = Path(f"{self.repo}.scenarios")
        (scen / "sessions").mkdir(parents=True)
        (scen / "sessions" / "001.jsonl").write_text(secret)
        self.runs(run_line(1, "a:build:1", outcome=f"x\x1b[31m{scen}/sessions/001.jsonl"))
        self.put("gates.jsonl", json.dumps({"t": NOW - 1, "key": "a:gate:1", "ok": False, "lines": [secret]}) + "\n")
        self.put("verify.jsonl", json.dumps({"t": NOW - 2, "key": "m1:verify:1", "milestone": "m1", "ok": False,
                                             "passed": 11, "failed": [secret, "other"]}) + "\n")
        self.put("milestones.json", {"milestones": [{"id": "m1", "state": "build", "verify_failure": [secret],
                                                     "last_failure": [secret], "tickets": []}]})
        before = tree_hash(self.root)
        rep = self.build()
        text = json.dumps(rep) + report.render(rep)
        self.assertEqual(tree_hash(self.root), before)
        self.assertFalse((self.root / "demo run.logs").exists())
        self.assertNotIn(secret, text)
        self.assertNotIn("other", text)
        self.assertNotIn("\x1b", json.dumps(rep, ensure_ascii=False))
        self.assertNotIn("scenarios/", text.replace("<scenarios>", ""))
        ops = {o["kind"]: o for o in rep["operations"]}
        self.assertEqual((ops["verify"]["outcome"], ops["verify"]["detail"]), ("fail", "11 passed, 2 failed"))
        self.assertEqual(ops["gate"]["outcome"], "fail")
        self.assertTrue(ops["session"]["outcome"].startswith("x [31m<scenarios>/sessions"))
        self.assertEqual(len(report._clean("x" * 300, "zz")), 200)

    def test_suite_operation_holds_counts_only(self) -> None:
        secret = "SECRET-test-id"
        self.put("suite.jsonl", json.dumps({"t": NOW - 3, "key": "suite:abc1234", "sha": "abc1234ffff", "after": "a",
                                            "ok": False, "red": 2, "new": [secret, "x"], "repair": "repair-1",
                                            "told": ["y"], "reason": secret}) + "\n" + "junk\n")
        rep = self.build()
        op = [o for o in rep["operations"] if o["kind"] == "suite"][0]
        self.assertEqual(set(op), OP)
        self.assertEqual((op["key"], op["ticket"], op["outcome"], op["detail"]),
                         ("suite:abc1234", "a", "fail", "2 red, 2 new, 1 told"))
        self.assertNotIn(secret, json.dumps(rep) + report.render(rep))
        self.assertEqual(set(rep), TOP)

    def test_suite_script_step(self) -> None:
        self.state(script={"key": "suite:abc1234", "kind": "suite", "ticket": "", "started": NOW - 7})
        self.assertEqual(self.build()["step"], {"key": "suite:abc1234", "kind": "suite", "ticket": None, "role": None,
                                                "model": None, "effort": "", "attempt": 0, "pool": None, "worker": None,
                                                "age_s": 7.0})

    def pool_state(self) -> None:
        win = lambda u, at: {"windows": {"five_hour": {"utilization": u, "resets_at": NOW + at}}, "seen_at": NOW}  # noqa: E731
        base = {"limits": {}, "blocked_until": 0, "why": "", "blind": 0, "off": "", "off_mark": "", "told": ""}
        sick = "Error 429: quota exceeded for sk-SECRET-KEY"
        self.state(pools={
            "vibe-plan": {**base, "backend": "vibe", "usage": None},
            "chatgpt-plan": {**base, "backend": "codex", "usage": win(0.95, 7200), "why": sick},
            "other-codex": {**base, "backend": "codex", "usage": win(0.1, 7200), "blocked_until": NOW + 90, "why": sick},
            "old": {**base, "backend": "codex", "usage": None, "off": sick, "why": sick}},
            step={"key": "a:build:1", "kind": "build", "ticket": "a", "role": "builder", "model": "m", "effort": "high",
                  "attempt": 1, "started": NOW - 5, "pool": "vibe-plan", "worker": "vibe"})
        self.runs(run_line(1, pool="vibe-plan", worker="vibe"), run_line(2, "b:build:1"))

    def test_two_pools_on_one_backend_keep_their_windows(self) -> None:
        self.pool_state()
        rep = self.build()
        rows = {(w["pool"], w["backend"]): w for w in rep["windows"]}
        self.assertEqual(set(rows), {("chatgpt-plan", "codex"), ("other-codex", "codex")})
        self.assertEqual((rows["chatgpt-plan", "codex"]["utilization"], rows["other-codex", "codex"]["utilization"]),
                         (0.95, 0.1))
        self.assertEqual(rows["chatgpt-plan", "codex"]["limit"], 0.9)
        self.assertTrue(all(set(w) == WINDOW for w in rep["windows"]))
        self.assertEqual((rep["step"]["pool"], rep["step"]["worker"]), ("vibe-plan", "vibe"))
        self.assertEqual([g["name"] for g in rep["by_pool"]], ["unknown", "vibe-plan"])
        ops = {o["key"]: o for o in rep["operations"]}
        self.assertEqual((ops["a:build:1"]["pool"], ops["b:build:1"]["pool"]), ("vibe-plan", None))
        self.assertIn("usage chatgpt-plan five_hour:", report.render(rep))

    def test_report_has_no_cli_text(self) -> None:
        self.pool_state()
        rep = self.build()
        self.assertTrue(all(set(p) == POOL for p in rep["pools"]))
        self.assertEqual([(p["name"], p["state"], p["why"]) for p in rep["pools"]],
                         [("vibe-plan", "ready", ""), ("chatgpt-plan", "waiting", ""),
                          ("other-codex", "waiting", ""), ("old", "off", "")])
        self.assertEqual([p["back_in_s"] for p in rep["pools"]], [None, 7200.0, 90.0, None])
        text = json.dumps(rep) + report.render(rep)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("quota", text)
        self.state(pools={"p": {"backend": "vibe", "off": "not-verified"}})
        self.assertEqual(self.build()["pools"], [{"name": "p", "backend": "vibe", "state": "off",
                                                  "why": "not-verified", "back_in_s": None}])
        self.assertIn("pool p (vibe): off (not-verified)", report.render(self.build()))


if __name__ == "__main__":
    unittest.main(verbosity=1)
