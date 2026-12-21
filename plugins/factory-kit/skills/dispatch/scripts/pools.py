"""Which pool serves a role now (frozen contract B4): the pool book kept in state.json under `pools`.

Pure logic over the state dict and two callbacks; no file, process or clock access of its own
(`now` is injected). The dispatcher saves the state after each call.

  check(pool) -> "" when the pool may start a session, else one WHY word (isolation.problem)
  mark(pool)  -> a string that changes when the user signs in again (backend.signin(pool)[0])
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from backends import ladder_for, load_pools, routes, split_model  # noqa: E402
from pacing import usage_from_json, usage_to_json, wait_until  # noqa: E402

# Why a pool is not used: the only words the tracker may show (B3).
WHY = ("no-binary", "no-sign-in", "pay-as-you-go", "not-verified", "probe-failed", "signed-out", "in-use",
       "limit", "unavailable", "repo-config")
IN_USE_S = 60  # a pool another run holds is asked again after this long
BLIND_STEPS = 2  # blind waits grow 1, 4, 16 times the base
BLIND_TOLD = 3  # the third blind hit in a row is told once
NO_MARK = "none"  # stored when a pool had no sign-in mark


def fresh() -> dict:
    return {"backend": "", "usage": None, "limits": {}, "blocked_until": 0, "why": "", "blind": 0,
            "off": "", "off_mark": "", "told": ""}


@dataclass
class Pick:
    pool: object  # backends.Pool, or None
    ladder: list | None  # "model@effort" entries for the role; None = the identity's own lists
    until: float | None  # no pool: the first moment one is back; None = all are off
    why: str  # no pool: who is out and why


class PoolBook:
    def __init__(self, config: dict, state: dict, check: Callable, mark: Callable,
                 now: Callable[[], float] = time.time) -> None:
        self.config, self.state, self.check, self.mark, self.now = config, state, check, mark, now
        self.pools = load_pools(config)
        self.entries = state.setdefault("pools", {})
        for name, pool in self.pools.items():
            e = self.entries.setdefault(name, fresh())
            for key, value in fresh().items():
                e.setdefault(key, value)
            e["backend"] = pool.backend
            if pool.backend == "claude":  # a Claude allowance resets with the run; 0.6.0 kept usage by backend
                e.update(blocked_until=0, why="", off="", off_mark="", told="")
                old = state.get("usage", {}).get("claude") if isinstance(state.get("usage"), dict) else None
                if e["usage"] is None and old:
                    e["usage"] = old

    # ---- choosing
    def limits_of(self, name: str) -> dict:
        run = self.state.get("limits")
        run = run.get(self.pools[name].backend) if isinstance(run, dict) else None
        return {**self.pools[name].limits, **(run if isinstance(run, dict) else {}), **self.entries[name]["limits"]}

    def _back(self, name: str) -> None:
        e = self.entries[name]
        e["off"], e["off_mark"] = "", ""
        if e["told"].startswith("off:"):
            e["told"] = ""

    def _off(self, name: str, why: str, mark: str) -> None:
        e = self.entries[name]
        e["off"], e["off_mark"], e["why"] = why, mark, why

    def pick(self, role: str, avoid_model: str = "") -> Pick:
        now, back, out = self.now(), [], []
        for name in routes(self.config, role):
            pool, e = self.pools[name], self.entries[name]
            if e["off"]:
                if pool.backend == "claude":
                    out.append(f"{name} {e['off']}")
                    continue
                if e["off_mark"] and (self.mark(pool) or NO_MARK) == e["off_mark"]:
                    out.append(f"{name} {e['off']}")
                    continue
                if e["off_mark"]:  # signed in again
                    self._back(name)
                # else an off from `check`: asked again below, every time
            if e["blocked_until"] > now:
                back.append(e["blocked_until"])
                out.append(f"{name} {e['why'] or 'limit'}")
                continue
            if pool.backend != "claude":
                why = self.check(pool)
                if why == "in-use":
                    self.block(name, now + IN_USE_S, "in-use")
                    back.append(now + IN_USE_S)
                    out.append(f"{name} in-use")
                    continue
                if why:
                    self._off(name, why, "")
                    out.append(f"{name} {why}")
                    continue
            if e["off"]:
                self._back(name)
            until = wait_until(usage_from_json(e["usage"]), self.limits_of(name), int(now))
            if until is not None:
                back.append(until)
                out.append(f"{name} limit")
                continue
            ladder = ladder_for(pool, role)
            if avoid_model and ladder:
                ladder = [x for x in ladder if split_model(x)[0] != avoid_model]
                if not ladder:
                    out.append(f"{name} same-model")
                    continue
            return Pick(pool, ladder, None, "")
        return Pick(None, None, min(back) if back else None, "; ".join(out))

    # ---- what happened
    def saw(self, name: str, usage) -> None:
        if usage is None:
            return
        data = usage if isinstance(usage, dict) else usage_to_json(usage)
        self.entries[name]["usage"] = data
        self.state.setdefault("usage", {})[self.pools[name].backend] = data

    def block(self, name: str, until: float, why: str) -> None:
        e = self.entries[name]
        e["blocked_until"], e["why"] = until, why

    def blind_wait(self, name: str, base_s: float) -> float:
        e = self.entries[name]
        wait = base_s * 4 ** min(e["blind"], BLIND_STEPS)
        e["blind"] += 1
        return wait

    def turn_off(self, name: str, why: str, mark: str) -> None:
        self._off(name, why, mark or NO_MARK)

    def progress(self, name: str) -> None:
        e = self.entries[name]
        e["blind"] = 0
        if e["told"] == "blind":
            e["told"] = ""

    def untold(self) -> list:
        """[(name, why)] for each pool newly off or blind for the third time, each told once."""
        out = []
        for name in self.pools:
            e = self.entries[name]
            if e["off"]:
                tag = f"off:{e['off']}:{e['off_mark']}"
                why = e["off"]
            elif e["blind"] >= BLIND_TOLD:
                tag, why = "blind", e["why"] if e["why"] in WHY else "limit"
            else:
                continue
            if e["told"] != tag:
                e["told"] = tag
                out.append((name, why))
        return out
