"""One more session in a try whose only fault is the code rules, so that the worker mends its own work.

It works in the same copy, on the files of the first session, within what that one left of the try's time and tokens. It
is told what the script found, and nothing of it is trusted: the copy is judged and proven afterwards as after one
session. Whether it starts, and with what, is decided here; how a session goes is the caller's.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import dataclasses
import shutil
import time
from typing import Callable, List, Optional, Tuple

import order_judge
import proof_repair
import ratchets
import staffing
import work_orders
from order_sessions import Attempt

MIN_LEFT_S = 120  # less is not worth a second session
MIN_LEFT_TOKENS = 200_000
SECTION = (
    "## Mend what the script found\n"
    "The files you wrote are in this folder as you left them. A script found the faults below in them. "
    "Change only what these faults need."
)

First = Tuple[List[str], str, dict]  # (the limit the run broke, its answer, its figures)
Ended = Tuple[str, List[str], str, dict]  # the same, after how the step ends without judging it, or ""
Session = Callable[[Attempt, str], Ended]  # one session in the copy as it is, told this prompt


def _findings(a: Attempt, answer: str) -> List[str]:
    """What the code rules say of the copy when that is all that is wrong, else []. A session that broke a rule of the
    order gets no successor: it may have left settings in the copy that the next one would load."""
    if (a.order.kind in work_orders.READ_ONLY or work_orders.cannot_do(answer)
            or work_orders.said(answer, proof_repair.MARK)):
        return []
    try:
        changes, problems = order_judge.collect(a, a.before)
        if problems or order_judge.breaches(a.ctx, a.m, a.order, changes):
            return []
        return order_judge.code_rules(a.ctx, a.m, a.order, changes)[1]
    except order_judge.UNJUDGED:  # the judging says so
        return []


def _left(a: Attempt, figures: dict) -> Optional[Tuple[int, int]]:
    """(tokens, seconds) left of the try, or None when that is too little or cannot be told. Claude Code has no token
    limit."""
    policy, kind, backup = a.ctx.policy, a.order.kind, a.item["by"] == "claude"
    cfg = policy["contractor"]
    limit = staffing.claude_time_limit(policy, kind) if backup else staffing.order_time_limit(cfg, kind)
    seconds = int(limit - (time.time() - a.started))
    tokens = cfg["max_tokens"]
    if not backup:
        used = figures.get("tokens")
        tokens = 0 if used is None else tokens - sum(used.values())
    enough = seconds >= MIN_LEFT_S and (backup or tokens >= MIN_LEFT_TOKENS)
    return (tokens, seconds) if enough else None


def _forget_output(a: Attempt) -> bool:
    """Remove what the first session exported, which must never pass for the second's."""
    try:
        shutil.rmtree(a.here.out)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _prompt(a: Attempt, found: List[str]) -> str:
    findings = work_orders.quoted("\n".join(found))
    rules = ratchets.order_lines(a.ctx.repo, a.m)
    return work_orders.contractor_prompt(a.order, sorted(a.before), quality=rules,
                                         extra=(f"{SECTION}\n\n{findings}",))


def _summed(first: dict, second: dict) -> dict:
    """The figures of both sessions; what is unknown of one is unknown of the two."""
    one, two = first.get("tokens"), second.get("tokens")
    tokens = None if one is None or two is None else {key: one[key] + two[key] for key in one}
    costs = (first.get("cost_usd"), second.get("cost_usd"))
    return {"tokens": tokens, "cost_usd": None if None in costs else sum(costs)}


def again(a: Attempt, first: First, session: Session) -> Ended:
    """`first` as it is, or what stands after a second session: no limit broken, the first answer and both figures."""
    reasons, answer, figures = first
    kept: Ended = ("", reasons, answer, figures)
    found = [] if reasons else _findings(a, answer)
    left = _left(a, figures) if found else None
    if left is None or not _forget_output(a):
        return kept
    ctx = a.ctx
    a.ctx = dataclasses.replace(ctx, left=left)
    try:
        ended, broke, said, more = session(a, _prompt(a, found))
    finally:
        a.ctx = ctx
    if ended:
        return ended, broke, said, more
    return "", [], answer, {**_summed(figures, more), "rules_found": len(found)}
