"""What AGY leaves to others in a milestone: the brief's section that says so, the limit on its week, and whether it
owes an answer to a final review or to the code rules checked before one.

The section is always the last one of .handoff/brief.md and names only what is switched on; with nothing on, the brief
is as the Client wrote it. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import List, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import handoff
import staffing

REVIEW_FILE = "claude-review.md"  # in .handoff/
POINTS = 100  # of a share of the week: 0.30 is 30 points
HEADING = "## Who does what in this milestone"
LEAD = "This goes before what the contract above says about reviews and building."
# (the switch, only while the contractor is on too, the line of the section)
BULLETS = (
    ("claude_reviews_on", False,
     "- **Reviews: Claude Code.** It reviews each batch of contractor commits, and the milestone after you mark it "
     f"delivered (after a rejection in the same round, only the new commits). Findings: `.handoff/{REVIEW_FILE}`. "
     "Launch no auditor of your own for a batch audit or a pre-delivery side review."),
    ("claude_orders_on", True,
     "- **Failed orders: Claude Code.** It builds an order the contractor failed when that order says "
     '`"critical": false`. Every other failed order is yours.'),
    ("screen_tests_on", True,
     "- **Screen tests: the contractor.** Order component tests for screens as `test` or `test-first` once their "
     "interfaces are committed. Your team builds the screens."),
    ("fresh_after_design_on", False,
     "- **New conversation after the design check.** What you need later must be in committed or `.handoff/` files "
     "before you end your turn."),
)


def _section(policy: dict) -> str:
    """The section for what is switched on, or "" when nothing is."""
    lines = [line for switch, contractor, line in BULLETS
             if policy[switch] and (policy["contractor_on"] or not contractor)]
    return "\n".join([HEADING, "", LEAD, *lines]) + "\n" if lines else ""


def _with_section(brief: str, section: str) -> str:
    """`brief` with `section` as its last part, in place of the one it had."""
    lines: List[str] = brief.split("\n")
    if HEADING in lines:
        last = len(lines) - 1 - lines[::-1].index(HEADING)  # a note of the Client may quote the heading higher up
        brief = "\n".join(lines[:last]).rstrip("\n") + "\n"
    if not section:
        return brief
    before = brief.rstrip("\n")
    return f"{before}\n\n{section}"


def tell(repo: Path, policy: dict, m: dict) -> None:
    """Before an AGY engineering step: bring the brief's last section up to date, and remove a findings file that no
    review of this milestone wrote or, with reviews off, that AGY owes no answer to."""
    folder = handoff.handoff_dir(repo)
    if folder.is_symlink():
        raise handoff.HandoffError(f"refusing to write through symlink directory: {folder}")
    if not (to_fix(m) or policy["claude_reviews_on"] and m.get("claude_reviews")):
        (folder / REVIEW_FILE).unlink(missing_ok=True)
    path = folder / handoff.BRIEF_FILE
    raw = handoff.read_own(path)
    if raw is None:
        return
    brief = raw.decode("utf-8", "replace")
    told = _with_section(brief, _section(policy))
    if told != brief:
        handoff.atomic_write_text(path, told)


def over_limit(runs: List[dict], mid: str, policy: dict) -> str:
    """"" while the milestone may take another AGY step, else why the run stops."""
    limit = policy["less_agy"]["milestone_limit"]
    if limit is None:
        return ""
    used = staffing.milestone_used(runs, mid)
    if used < limit - staffing.EPS:
        return ""
    return (f"{mid} has used at least {math.floor(used * POINTS + staffing.EPS)} points of AGY Gemini's week; the limit "
            f"is {round(limit * POINTS, 1):g} (less_agy.milestone_limit). Raise or remove it, then start the run again")


def to_fix(m: Mapping[str, object]) -> bool:
    """AGY owes an answer to a final review (record: contract C4): the last record is `final`, or `rules` (the code
    rules checked by script before a review), with fix "asked", of this round (its number and the verdicts before it, so
    not that of before a reopen), and no batch of work orders was opened since."""
    reviews = m.get("claude_reviews")
    if not (isinstance(reviews, list) and reviews and isinstance(reviews[-1], dict)):
        return False
    orders = m.get("orders")
    batch = [orders.get("round"), orders.get("batch")] if isinstance(orders, dict) else []
    owed = {"fix": "asked", "round": m.get("round"), "verdicts": len(m.get("history") or []), "orders": batch}
    return reviews[-1].get("kind") in ("final", "rules") and all(reviews[-1].get(k) == v for k, v in owed.items())
