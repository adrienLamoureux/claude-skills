"""Count, per round of a milestone, the batches of work orders that ask for work (contract C4).

m["work_batches"] = {"1": 2, "2": 1}: round -> batches with at least one order that is not `design`. It only counts:
nothing is ever held back for it.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

from typing import Callable, List, Optional, Sequence

NOTICE = "third-batch"  # the notify.log kind
NOTICE_AT = 3
TOLD = "{mid} round {round}: a third batch of work orders was handed over; the reason should be in .handoff/check-report.md"


def add(m: dict, before: Optional[dict]) -> int:
    """Count the batch now in m["orders"]; `before` is m["orders"] as it was. The round's count, or 0 for a batch of
    `design` orders only."""
    this = str(m["round"])
    counts = m.get("work_batches") or {}
    if not before or before.get("round") != m["round"]:  # also after reopen(), which drops the batch
        counts = {k: v for k, v in counts.items() if int(k) < m["round"]}
        begin = 0
    else:
        begin = counts.get(this, before["batch"])  # a record from 1.7.0 has no count
    work = any(item["kind"] != "design" for item in m["orders"]["items"])
    counts[this] = begin + work
    m["work_batches"] = counts
    return counts[this] if work else 0


def tell(m: dict, count: int, notify: Callable[[str, str], None]) -> None:
    """One notice, when `count` (from `add`) is the third batch of the round."""
    if count == NOTICE_AT:
        notify(NOTICE, TOLD.format(mid=m["id"], round=m["round"]))


def rows(milestones: Sequence[dict]) -> List[dict]:
    """One row per milestone and round with a count above zero; what is malformed is left out."""
    out = []
    for m in milestones:
        counts = m.get("work_batches") if isinstance(m, dict) else None
        if not isinstance(counts, dict) or not isinstance(m.get("id"), str):
            continue
        found = [(int(k), n) for k, n in counts.items() if k.isdecimal() and type(n) is int and n > 0]
        out += [{"milestone": m["id"], "round": rnd, "batches": n} for rnd, n in sorted(found)]
    return out
