"""What a try of a work order is judged by: what it changed, the rules of the order it broke and the code rules.

contractor.py judges with it at the end of a try, and rule_fix.py looks with it before a second session.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

from typing import Dict, List, Tuple

import contractor_box as box
import handoff
import ratchets
import work_orders
from order_sessions import Attempt, Ctx

UNCHECKED = "what the contractor wrote could not be checked"
UNJUDGED = (handoff.HandoffError, ratchets.RulesError, OSError, ValueError)  # what keeps it from being judged


def code_rules(ctx: Ctx, m: dict, order: work_orders.Order, changes: box.Changes) -> Tuple[List[str], List[str]]:
    """(why in our words, the findings) of the code rules; an order that answers with text is not judged."""
    found = [] if order.kind in work_orders.READ_ONLY else ratchets.check_changes(ctx.repo, m, changes)
    return [f"{len(found)} code rule(s) were broken"] * bool(found), found


class Unread(list):
    """Why what the worker wrote could not be read at all: `judge` then looks at nothing else."""


def collect(a: Attempt, before: Dict[str, str]) -> Tuple[box.Changes, List[str]]:
    """(what the worker changed in its copy, the breaches that shows)."""
    try:
        return box.collect(a.here.copy, before)
    except UNJUDGED as exc:
        return {}, Unread([str(exc)])


def breaches(ctx: Ctx, m: dict, order: work_orders.Order, changes: box.Changes) -> List[str]:
    """The rules of the work order that `changes` break, and what git would not take from the contractor."""
    tracked = {p for p in box.git_text(ctx.repo, "ls-files", "-z").split("\0") if p}
    baseline = set((m.get("baseline") or {}).get("files") or {})
    problems = work_orders.check_changes(order, changes, baseline_tests=baseline, tracked=tracked)
    if order.kind not in work_orders.READ_ONLY:  # raises also for a path that goes through a linked folder
        problems += [f"ignored by git: {path}" for path in box.ignored(ctx.repo, sorted(changes))]
        problems += [f"a file git does not track is already there: {path}"
                     for path in box.taken(ctx.repo, changes)]
    return problems


def judge(a: Attempt, changes: box.Changes, problems: List[str], answer: str) -> Tuple[List[str], List[str]]:
    """(why the attempt fails in our words, the same in detail). The detail names what the contractor chose."""
    if isinstance(problems, Unread):
        return [UNCHECKED], list(problems)
    ctx, order = a.ctx, a.order
    try:
        problems += breaches(ctx, a.m, order, changes)
        broken, found = code_rules(ctx, a.m, order, changes)
    except UNJUDGED as exc:
        return [UNCHECKED], [str(exc)]
    reasons = [f"{len(problems)} rule(s) of the work order were broken"] if problems else []
    if order.kind in work_orders.READ_ONLY and not answer.strip():
        reasons.append(f"the {order.kind} returned no text")
    return reasons + broken, problems + found
