"""Tests for track.py: temp .factory fixtures, fake launchctl, patched HOME. No real launchd.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_track.py
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fake_launchctl as fake  # noqa: E402
import launchd_common as lc  # noqa: E402
import track  # noqa: E402

LABEL = "com.factory-kit.demo"
FAST = 0.05


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


class TrackCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state, self.log = fake.install_fake(self, self.root)
        self.repo = self.root / "proj"
        self.f = self.repo / ".factory"
        self.f.mkdir(parents=True)
        self.logs = self.root / "proj.logs"
        self.write_state(status="running", message="step 1", last_beat=time.time())
        self.put("milestones.json", {"milestones": [{"id": "m1", "state": "active", "tickets": []}]})

    def put(self, name: str, data) -> None:
        (self.f / name).write_text(json.dumps(data), encoding="utf-8")

    def write_state(self, **kw) -> None:
        cur = lc.read_state(self.repo)
        cur.update({"slug": "demo", **kw})
        self.put("state.json", cur)

    def append(self, name: str, text: str) -> None:
        with open(self.f / name, "a", encoding="utf-8") as fh:
            fh.write(text)

    def timeline(self) -> str:
        return (self.logs / "timeline.md").read_text(encoding="utf-8")

    def wait(self, label: str | None = None, stall_s: float = 900, limit: float = 5.0) -> tuple[int, str]:
        """track.wait in a thread so a bug that never returns fails the test instead of hanging."""
        box: dict = {}
        buf = io.StringIO()

        def run() -> None:
            box["rc"] = track.wait(self.repo, label, FAST, stall_s)

        with contextlib.redirect_stdout(buf):
            t = threading.Thread(target=run, daemon=True)
            t.start()
            t.join(limit)
        self.assertFalse(t.is_alive(), "wait did not return")
        return box["rc"], buf.getvalue()

    def start(self, label: str | None = None) -> None:
        rc, out = self.wait(label)
        self.assertEqual(rc, 0)
        self.assertIn("tracking started: running, 0 of 1 milestones done, step none", out)

    # ---- events
    def test_start_event_is_alone_and_logged(self) -> None:
        self.append("notify.log", "2026-12-18T10:00:00Z factory demo: needs-user — old\n")
        rc, out = self.wait()
        self.assertEqual((rc, out), (0, "tracking started: running, 0 of 1 milestones done, step none\n"))
        self.assertRegex(self.timeline(), r"^- \d{4}-\d\d-\d\d \d\d:\d\d:\d\dZ tracking started")
        cursor = json.loads((self.logs / "track.json").read_text(encoding="utf-8"))
        for key in ("status", "message", "step", "last_beat", "milestones", "notify", "verify",
                    "launchd", "stall_seen", "stall_told"):
            self.assertIn(key, cursor)
        self.assertEqual(cursor["notify"], 1)

    def test_alert_verify_and_new_milestone(self) -> None:
        self.start()
        self.append("notify.log", "2026-12-18T18:00:00Z factory demo: needs-user — m2 (verify failed 3 times)\n")
        self.append("verify.jsonl", json.dumps({"milestone": "m2", "ok": False, "passed": 3,
                                                 "failed": ["feed-shares", "login"]}) + "\n")
        self.append("verify.jsonl", json.dumps({"milestone": "m1", "ok": True, "passed": 5, "failed": []}) + "\n")
        self.put("milestones.json", {"milestones": [{"id": "m1", "state": "active"},
                                                    {"id": "m2", "state": "needs-user"}]})
        rc, out = self.wait()
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), [
            "alert: needs-user — m2 (verify failed 3 times)",
            "verify m2: fail, 3 passed, failed: feed-shares, login",
            "verify m1: pass, 5 passed, failed: none",
            "m2: none -> needs-user",
        ])
        self.assertIn("alert: needs-user", self.timeline())

    def test_done_digest_exact_numbers(self) -> None:
        self.put("milestones.json", {"milestones": [{"id": "m1", "state": "active",
                                                     "tickets": ["t1", "t2", {"id": "t3"}]}]})
        self.start()
        self.put("tickets.json", {"tickets": [
            {"id": "t1", "state": "done", "tier": 1, "judged": True},
            {"id": "t2", "state": "dropped", "tier": 0},
            {"id": "t3", "state": "done", "tier": 2},
            {"id": "other", "state": "done", "tier": 3, "judged": True},
        ]})
        for rec in ({"ticket": "t1", "cost_usd": 0.5}, {"ticket": "t2", "cost_usd": 0.25},
                    {"ticket": "m1", "cost_usd": 0.1}, {"ticket": "other", "cost_usd": 9},
                    {"ticket": "t3"}):
            self.append("runs.jsonl", json.dumps(rec) + "\n")
        self.put("milestones.json", {"milestones": [{"id": "m1", "state": "done",
                                                     "tickets": ["t1", "t2", {"id": "t3"}]}]})
        rc, out = self.wait()
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "m1: active -> done (3 tickets, 2 retried, 1 judged, 1 dropped; "
                                      "4 sessions, USD 0.85)")

    def test_odd_json_does_not_crash(self) -> None:
        self.put("milestones.json", {"milestones": [{"state": "x"}, "junk", {"id": "m1"}]})
        self.put("tickets.json", [{"state": "done"}, 5])
        self.append("runs.jsonl", "not json\n[1]\n")
        self.assertEqual(self.wait()[0], 0)
        self.assertEqual(track.milestone_digest(self.repo, "m1"), "0 tickets, 0 retried, 0 judged, "
                                                                  "0 dropped; 0 sessions, USD 0.00")

    def test_status_change(self) -> None:
        self.start()
        self.write_state(status="needs-user", message="needs-user: m1 stuck")
        rc, out = self.wait()
        self.assertEqual((rc, out), (0, "status: running -> needs-user: needs-user: m1 stuck\n"))

    def test_stall_needs_two_checks_and_is_told_once(self) -> None:
        self.start()
        self.write_state(last_beat=time.time() - 3600, step={"key": "s7"})
        rc, out = self.wait(stall_s=60)  # first stalled check is silent, the second one reports
        self.assertEqual(rc, 0)
        self.assertRegex(out, r"^stalled: no heartbeat for 6\d min \(Mac asleep, or the dispatcher died\), step s7\n$")
        cursor = json.loads((self.logs / "track.json").read_text(encoding="utf-8"))
        self.assertTrue(cursor["stall_told"])
        # told once: the same stall seen again says nothing
        new = track.snapshot(self.repo, None)
        self.assertEqual(track.events(self.repo, cursor, new, 60, time.time()), [])
        self.assertTrue(new["stall_told"])

    def test_stall_rule_on_events_directly(self) -> None:
        old = track.snapshot(self.repo, None)
        self.write_state(last_beat=time.time() - 3600)
        first = track.snapshot(self.repo, None)
        self.assertEqual(track.events(self.repo, old, first, 60, time.time()), [])
        self.assertTrue(first["stall_seen"])
        second = track.snapshot(self.repo, None)
        out = track.events(self.repo, first, second, 60, time.time())
        self.assertEqual(len(out), 1)
        self.assertIn("step none", out[0])
        # a fresh beat in between resets it
        self.write_state(last_beat=time.time())
        fresh = track.snapshot(self.repo, None)
        self.assertEqual(track.events(self.repo, second, fresh, 60, time.time()), [])
        self.assertFalse(fresh["stall_seen"])
        self.assertFalse(fresh["stall_told"])

    def test_no_stall_while_sleeping(self) -> None:
        self.write_state(status="sleeping", last_beat=time.time() - 7200)
        old = track.snapshot(self.repo, None)
        for _ in range(3):
            new = track.snapshot(self.repo, None)
            self.assertEqual(track.events(self.repo, old, new, 60, time.time()), [])
            self.assertFalse(new["stall_seen"])
            old = new

    # ---- launchd
    def test_launchd_events(self) -> None:
        plist = lc.plist_path(LABEL)
        plist.parent.mkdir(parents=True)
        plist.write_text("x", encoding="utf-8")
        fake.set_agent(self.state, LABEL, runs=1)
        self.start(LABEL)
        fake.set_agent(self.state, LABEL, runs=2, last_exit="1")
        self.assertEqual(self.wait(LABEL)[1], "launchd: started the job again (run 2, last exit 1)\n")
        plist.unlink()
        self.assertEqual(self.wait(LABEL)[1], "launchd: plist removed\n")
        fake.drop_agent(self.state, LABEL)
        self.assertEqual(self.wait(LABEL)[1], "launchd: agent unloaded\n")
        fake.set_agent(self.state, LABEL)
        self.assertEqual(self.wait(LABEL)[1], "launchd: agent loaded\n")

    def test_unloaded_and_plist_removed_together(self) -> None:
        plist = lc.plist_path(LABEL)
        plist.parent.mkdir(parents=True)
        plist.write_text("x", encoding="utf-8")
        fake.set_agent(self.state, LABEL)
        self.start(LABEL)
        plist.unlink()
        fake.drop_agent(self.state, LABEL)
        self.assertEqual(self.wait(LABEL)[1], "launchd: agent unloaded, plist removed\n")

    def test_label_defaults_to_state_slug(self) -> None:
        fake.set_agent(self.state, LABEL)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = track.main(["wait", str(self.repo), "--interval", str(FAST)])
        self.assertEqual(rc, 0)
        self.assertIn(["print", lc.service(LABEL)], fake.calls(self.log))
        with contextlib.redirect_stdout(out):
            track.main(["summary", str(self.repo)])
        self.assertIn(f"launchd {LABEL}: ", out.getvalue())

    def test_no_slug_means_no_launchd_calls(self) -> None:
        self.put("state.json", {"status": "running", "last_beat": time.time()})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(track.main(["wait", str(self.repo), "--interval", str(FAST)]), 0)
            self.assertEqual(track.main(["summary", str(self.repo)]), 0)
        self.assertEqual(fake.calls(self.log), [])

    def test_done_waits_while_agent_loaded_and_ends_when_gone(self) -> None:
        fake.set_agent(self.state, LABEL)
        self.write_state(status="done", message="done: all verified")
        self.assertFalse(track.run_ended({"status": "done", "launchd": {"loaded": True}}, LABEL))
        self.assertTrue(track.run_ended({"status": "done", "launchd": {"loaded": False}}, LABEL))
        self.assertTrue(track.run_ended({"status": "done", "launchd": {}}, None))
        self.assertFalse(track.run_ended({"status": "running", "launchd": {}}, None))
        self.assertEqual(self.wait(LABEL)[0], 0)  # start event
        box: dict = {}
        t = threading.Thread(target=lambda: box.update(rc=track.wait(self.repo, LABEL, FAST, 900)),
                             daemon=True)
        with contextlib.redirect_stdout(io.StringIO()):
            t.start()
            t.join(0.4)
            self.assertTrue(t.is_alive(), "wait must keep going while the agent is loaded")
            fake.drop_agent(self.state, LABEL)
            t.join(5)
        self.assertEqual(box.get("rc"), 0)  # reports "agent unloaded" first
        rc, out = self.wait(LABEL)
        self.assertEqual(rc, 3)
        self.assertEqual(out, "end: run done and no launchd agent left; nothing more to track\n")

    def test_done_without_label_ends_with_3(self) -> None:
        self.put("state.json", {"status": "done", "message": "m", "last_beat": 1})
        self.assertEqual(self.wait(None)[0], 0)
        self.assertEqual(self.wait(None)[0], 3)

    # ---- logs and files
    def test_shortened_notify_log_restarts_at_zero(self) -> None:
        self.append("notify.log", "a factory demo: step-failed — one\nb factory demo: step-failed — two\n"
                                  "c factory demo: step-failed — three\n")
        self.start()
        (self.f / "notify.log").write_text("d factory demo: auth-expired — fresh\n", encoding="utf-8")
        rc, out = self.wait()
        self.assertEqual((rc, out), (0, "alert: auth-expired — fresh\n"))

    def test_repo_bytes_unchanged_and_only_logs_written(self) -> None:
        self.append("notify.log", "x factory demo: needs-user — y\n")
        h = tree_hash(self.repo)
        self.start()
        self.assertEqual(tree_hash(self.repo), h)
        self.append("notify.log", "x factory demo: step-failed — z\n")
        h = tree_hash(self.repo)
        self.assertEqual(self.wait()[0], 0)
        self.assertEqual(tree_hash(self.repo), h)
        self.write_state(status="needs-user", message="m")
        h = tree_hash(self.repo)
        self.assertEqual(self.wait()[0], 0)
        self.assertEqual(tree_hash(self.repo), h)
        self.assertEqual(sorted(p.name for p in self.logs.iterdir()), ["timeline.md", "track.json"])

    def test_summary_output(self) -> None:
        self.put("milestones.json", {"milestones": [{"id": "m1", "state": "done"}, {"id": "m2", "state": "active"}]})
        self.put("tickets.json", {"tickets": [{"id": "a", "state": "done"}, {"id": "b", "state": "open"}]})
        self.append("runs.jsonl", json.dumps({"ticket": "a", "cost_usd": 1.234}) + "\n")
        self.write_state(usage={"claude": {"windows": {"5h": {"utilization": 0.5}}}})
        self.assertEqual(self.wait()[0], 0)
        before = tree_hash(self.repo)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(track.summary(self.repo, None), 0)
        lines = buf.getvalue().splitlines()
        self.assertEqual(lines[0], "status: running | step 1")
        self.assertEqual(lines[1], "milestones: m1 done, m2 active")
        self.assertEqual(lines[2], "tickets: 1 of 2 done | sessions 1 | USD 1.23")
        self.assertEqual(lines[3], "usage claude: 5h 0.5")
        self.assertEqual(lines[4], "recent:")
        self.assertIn("tracking started", lines[5])
        self.assertEqual(tree_hash(self.repo), before)

    def test_summary_shows_pools_and_digest_counts_backends(self) -> None:
        base = {"limits": {}, "blocked_until": 0, "why": "", "blind": 0, "off": "", "off_mark": "", "told": "",
                "usage": None}
        self.write_state(pools={"vibe-plan": {**base, "backend": "vibe"},
                                "chatgpt-plan": {**base, "backend": "codex", "blocked_until": time.time() + 7300,
                                                 "why": "limit"},
                                "old": {**base, "backend": "codex", "off": "not-verified"}},
                         step={"key": "a:build:1", "ticket": "a", "pool": "vibe-plan", "worker": "vibe"})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            track.summary(self.repo, None)
        lines = buf.getvalue().splitlines()
        self.assertIn("pools: vibe-plan ready, chatgpt-plan waiting 2 h, old off (not-verified)", lines)
        self.assertIn("working: a on vibe-plan (vibe)", lines)
        self.put("milestones.json", {"milestones": [{"id": "m1", "tickets": ["a"]}]})
        self.put("tickets.json", {"tickets": [{"id": "a", "state": "done"}]})
        for b in ("vibe", "codex", "vibe"):
            self.append("runs.jsonl", json.dumps({"ticket": "a", "backend": b}) + "\n")
        self.assertTrue(track.milestone_digest(self.repo, "m1").endswith("3 sessions, USD 0.00; codex 1, vibe 2"))
        self.assertNotIn(";", track.milestone_digest(self.repo, "m2").split("USD")[1])

    def suite_line(self, **kw) -> str:
        rec = {"t": 1, "key": "suite:abc1234", "sha": "abc1234", "after": "t1", "ok": False, "red": 2,
               "new": ["a", "b"], "repair": "repair-1", "told": []}
        rec.update(kw)
        return json.dumps(rec) + "\n"

    def test_suite_event_only_when_a_repair_was_added(self) -> None:
        self.start()
        self.append("suite.jsonl", self.suite_line(ok=True, red=0, new=[], repair=""))
        self.append("suite.jsonl", self.suite_line(after=""))
        self.append("suite.jsonl", self.suite_line(after="t1", repair=""))
        rc, out = self.wait()
        self.assertEqual((rc, out), (0, "suite: 2 tests red after start, repair-1 added\n"))
        # a shortened log is read again from its start
        (self.f / "suite.jsonl").write_text(self.suite_line(after="t2", repair="repair-2"), encoding="utf-8")
        self.assertEqual(self.wait()[1], "suite: 2 tests red after t2, repair-2 added\n")

    def test_old_cursor_without_suite_key(self) -> None:
        self.append("suite.jsonl", self.suite_line())
        old = track.snapshot(self.repo, None)
        del old["suite"]
        new = track.snapshot(self.repo, None)
        self.assertEqual(new["suite"], 1)
        self.assertEqual(track.events(self.repo, old, new, 900, time.time()), [])

    def test_summary_shows_suite(self) -> None:
        def lines() -> list[str]:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                track.summary(self.repo, None)
            return buf.getvalue().splitlines()
        self.put("tickets.json", {"tickets": [{"id": "a", "state": "done"}, {"id": "r", "state": "todo", "repairs": ["x"]},
                                              {"id": "s", "state": "todo", "repair_for": "a"}]})
        self.assertFalse(any(x.startswith("suite:") for x in lines()))
        self.assertEqual(lines()[2], "tickets: 1 of 3 done, 2 repairs | sessions 0 | USD 0.00")
        self.put("suite.json", {"version": 1, "cmd": "npm test", "sha": "x", "ok": True, "red": []})
        self.assertEqual(lines()[3], "suite: npm test, green")
        self.put("suite.json", {"version": 1, "cmd": "npm test", "sha": "x", "ok": False, "red": ["a", "b"]})
        self.assertEqual(lines()[3], "suite: npm test, 2 red")
        self.put("suite.json", {"version": 1, "cmd": "npm test", "sha": "x", "ok": False, "red": []})
        self.assertEqual(lines()[3], "suite: npm test, failing, no test named")

    def test_main_without_factory_exits_2(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(track.main(["wait", str(empty)]), 2)
            self.assertEqual(track.main(["summary", str(empty)]), 2)
        self.assertIn(f"track: no .factory in {empty}", err.getvalue())
        self.assertFalse((self.root / "empty.logs").exists())

    def test_paused_is_an_event_not_a_stall_and_not_an_end(self) -> None:
        self.start(LABEL)
        self.write_state(status="paused", message="paused: to go on: x", step=None, last_beat=time.time() - 7200)
        rc, out = self.wait(LABEL, stall_s=60)
        self.assertEqual((rc, out), (0, "status: running -> paused: paused: to go on: x\n"))
        old = track.snapshot(self.repo, LABEL)
        for _ in range(3):
            new = track.snapshot(self.repo, LABEL)
            self.assertEqual(track.events(self.repo, old, new, 60, time.time()), [])
            old = new
        self.assertFalse(track.run_ended(old, LABEL))

    def test_report_prints_both_forms_and_never_calls_launchctl(self) -> None:
        before, calls = tree_hash(self.root), self.log.read_text() if self.log.exists() else ""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(track.main(["report", str(self.repo), "--json", "--last", "2"]), 0)
            self.assertEqual(track.main(["report", str(self.repo)]), 0)
        first, text = out.getvalue().split("\n", 1)
        self.assertEqual(json.loads(first)["status"], "running")
        self.assertTrue(text.startswith("status: running"))
        self.assertEqual(tree_hash(self.root), before)
        self.assertFalse(self.logs.exists())
        self.assertEqual(self.log.read_text() if self.log.exists() else "", calls)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(track.main(["report", str(self.root / "none")]), 2)
        self.assertIn("track: no .factory in", err.getvalue())

    def test_source_never_signals(self) -> None:
        src = (HERE / "track.py").read_text(encoding="utf-8")
        for banned in ("os.kill", "send_signal", "killpg", "subprocess"):
            self.assertNotIn(banned, src)


if __name__ == "__main__":
    unittest.main(verbosity=1)
