"""Tests for pools.py (contract B4): pure state logic, stand-in backends, no process, no model.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_pools.py
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import pools  # noqa: E402
from pacing import Usage, Window  # noqa: E402

NOW = 1_800_000_000.0
STAND_IN = types.SimpleNamespace(
    default_limits={"daily": 0.9}, efforts=("low", "medium", "high"), agent_files=(),
    default_models={"builder": ["m-small@low", "m-big@high"], "verifier": ["m-small@medium"],
                    "first-judge": ["m-judge@high"]})
CONFIG = {"version": 1,
          "routing": {"default": "claude-plan",
                      "roles": {"builder": ["vibe-plan", "chatgpt-plan"], "first-judge": ["chatgpt-plan", "vibe-plan"]}},
          "pools": {"claude-plan": {"backend": "claude"},
                    "chatgpt-plan": {"backend": "codex", "root": "/nowhere/chatgpt",
                                     "models": {"first-judge": ["gpt-x@high"]}},
                    "vibe-plan": {"backend": "vibe", "root": "/nowhere/vibe"},
                    "other-codex": {"backend": "codex", "root": "/nowhere/other"}}}


def usage(util: float, resets: float, status: str = "") -> Usage:
    return Usage("codex", {"daily": Window(util, int(resets), status)}, int(NOW))


class PoolCase(unittest.TestCase):
    def setUp(self) -> None:
        self.saved = {n: sys.modules.get(n) for n in ("backend_codex", "backend_vibe")}
        for name in ("codex", "vibe"):
            module = types.ModuleType(f"backend_{name}")
            module.BACKEND = STAND_IN
            sys.modules[f"backend_{name}"] = module
        self.addCleanup(self.restore)
        self.t = NOW
        self.why = {}  # pool name -> WHY answered by check
        self.marks = {}  # pool name -> sign-in mark
        self.checked = []

    def restore(self) -> None:
        for name, old in self.saved.items():
            sys.modules.pop(name, None) if old is None else sys.modules.__setitem__(name, old)

    def book(self, state: dict = None, config: dict = None) -> pools.PoolBook:
        self.state = {} if state is None else state
        return pools.PoolBook(config or CONFIG, self.state, self.check, lambda p: self.marks.get(p.name, "m1"),
                              lambda: self.t)

    def check(self, pool) -> str:
        self.checked.append(pool.name)
        return self.why.get(pool.name, "")

    def test_next_pool_when_first_is_blocked(self) -> None:
        b = self.book()
        self.assertEqual(b.pick("builder").pool.name, "vibe-plan")
        b.block("vibe-plan", self.t + 600, "limit")
        pick = b.pick("builder")
        self.assertEqual((pick.pool.name, pick.ladder), ("chatgpt-plan", ["m-small@low", "m-big@high"]))
        self.t += 601
        self.assertEqual(b.pick("builder").pool.name, "vibe-plan")
        self.assertEqual(b.pick("planner").pool.name, "claude-plan")
        self.assertNotIn("claude-plan", self.checked)  # check is never asked about a Claude pool

    def test_until_is_the_first_one_back(self) -> None:
        b = self.book()
        b.block("vibe-plan", self.t + 900, "limit")
        b.saw("chatgpt-plan", usage(0.95, self.t + 300))  # over the 0.9 limit
        pick = b.pick("builder")
        self.assertEqual((pick.pool, pick.until), (None, self.t + 300))
        self.assertEqual(self.state["usage"]["codex"]["windows"]["daily"]["resets_at"], int(self.t + 300))
        self.assertEqual(self.state["pools"]["chatgpt-plan"]["usage"]["backend"], "codex")
        b.saw("chatgpt-plan", usage(0.2, self.t + 300, "rejected"))
        self.assertEqual(b.pick("builder").until, self.t + 300)
        b.saw("chatgpt-plan", usage(0.2, self.t + 300))
        self.assertEqual(b.pick("builder").pool.name, "chatgpt-plan")
        self.why["chatgpt-plan"] = "in-use"
        pick = self.book(self.state).pick("builder")  # a new book, as after a restart
        self.assertEqual(pick.until, self.t + 60)  # another run holds it: asked again in 60 s
        self.assertEqual(self.state["pools"]["chatgpt-plan"]["why"], "in-use")

    def test_all_off_gives_no_until(self) -> None:
        self.why = {"vibe-plan": "not-verified", "chatgpt-plan": "no-sign-in"}
        b = self.book()
        pick = b.pick("builder")
        self.assertEqual((pick.pool, pick.until), (None, None))
        self.assertIn("vibe-plan not-verified", pick.why)
        self.assertEqual(sorted(b.untold()), [("chatgpt-plan", "no-sign-in"), ("vibe-plan", "not-verified")])
        self.assertEqual(b.untold(), [])  # each is told once
        self.why = {}  # the canary ran: a check that passes again brings the pool back
        self.assertEqual(b.pick("builder").pool.name, "vibe-plan")
        self.assertEqual(self.state["pools"]["vibe-plan"]["off"], "")
        b.turn_off("vibe-plan", "signed-out", "m1")
        self.assertEqual(b.untold(), [("vibe-plan", "signed-out")])

    def test_avoid_model_drops_the_same_model(self) -> None:
        b = self.book()
        self.assertEqual(b.pick("first-judge").pool.name, "chatgpt-plan")
        pick = b.pick("first-judge", avoid_model="gpt-x")
        self.assertEqual((pick.pool.name, pick.ladder), ("vibe-plan", ["m-judge@high"]))
        self.assertEqual(b.pick("first-judge", avoid_model="m-judge").pool.name, "chatgpt-plan")
        b.block("chatgpt-plan", self.t + 5, "limit")
        self.assertIsNone(b.pick("first-judge", avoid_model="m-judge").pool)
        self.assertEqual(self.book(config={**CONFIG, "routing": {"default": "claude-plan", "roles": {}}})
                         .pick("first-judge").pool, None)  # not listed: no first judge

    def test_off_until_signin_changes(self) -> None:
        b = self.book()
        b.turn_off("vibe-plan", "signed-out", "m1")
        b.turn_off("claude-plan", "signed-out", "m1")
        self.assertEqual(b.pick("builder").pool.name, "chatgpt-plan")
        self.assertEqual(sorted(b.untold()), [("claude-plan", "signed-out"), ("vibe-plan", "signed-out")])
        self.marks["vibe-plan"] = "m2"  # the user signed in again
        self.assertEqual(b.pick("builder").pool.name, "vibe-plan")
        self.assertEqual(self.state["pools"]["vibe-plan"]["off"], "")
        self.marks["vibe-plan"] = ""
        b.turn_off("vibe-plan", "signed-out", "")  # a pool with no mark at all stays off, too
        self.assertEqual(b.pick("builder").pool.name, "chatgpt-plan")
        # a restart keeps a worker's block and off, and clears a Claude pool's
        b.block("chatgpt-plan", self.t + 99, "limit")
        b.block("claude-plan", self.t + 99, "limit")
        again = self.book(self.state)
        self.assertEqual(self.state["pools"]["vibe-plan"]["off"], "signed-out")
        self.assertEqual(self.state["pools"]["chatgpt-plan"]["blocked_until"], self.t + 99)
        self.assertEqual((self.state["pools"]["claude-plan"]["blocked_until"], self.state["pools"]["claude-plan"]["off"]),
                         (0, ""))
        self.assertEqual(again.pick("planner").pool.name, "claude-plan")

    def test_blind_wait_grows_and_resets(self) -> None:
        b = self.book()
        self.assertEqual([b.blind_wait("vibe-plan", 10) for _ in range(4)], [10, 40, 160, 160])
        self.assertEqual(b.untold(), [("vibe-plan", "limit")])  # blind for the third time
        self.assertEqual(b.untold(), [])
        b.progress("vibe-plan")
        self.assertEqual((self.state["pools"]["vibe-plan"]["blind"], b.blind_wait("vibe-plan", 10)), (0, 10))

    def test_060_state_gets_claude_usage(self) -> None:
        old = {"usage": {"claude": {"backend": "claude", "seen_at": 1,
                                    "windows": {"five_hour": {"utilization": 0.99, "resets_at": int(NOW) + 500,
                                                              "status": "rejected"}}}},
               "limits": {"claude": {"five_hour": 0.85}}}
        b = self.book(old)
        entry = self.state["pools"]["claude-plan"]
        self.assertEqual(entry["usage"], old["usage"]["claude"])
        self.assertEqual(set(entry), {"backend", "usage", "limits", "blocked_until", "why", "blind", "off",
                                      "off_mark", "told"})
        self.assertEqual(b.pick("planner").until, int(NOW) + 500)  # the old window still sleeps the pool
        self.assertEqual(self.book({}, {"version": 1, "routing": {"default": "claude"}}).pick("judge").pool.name,
                         "claude-plan")  # no `pools` key: the implicit pool

    def test_two_pools_on_one_backend_keep_their_windows(self) -> None:
        b = self.book()
        b.saw("chatgpt-plan", usage(0.95, self.t + 300))
        b.saw("other-codex", usage(0.10, self.t + 900))
        self.assertEqual(self.state["pools"]["chatgpt-plan"]["usage"]["windows"]["daily"]["utilization"], 0.95)
        self.assertEqual(self.state["pools"]["other-codex"]["usage"]["windows"]["daily"]["utilization"], 0.10)
        cfg = {**CONFIG, "routing": {"default": "claude-plan", "roles": {"builder": ["chatgpt-plan", "other-codex"]}}}
        self.assertEqual(self.book(self.state, cfg).pick("builder").pool.name, "other-codex")


if __name__ == "__main__":
    unittest.main(verbosity=1)
