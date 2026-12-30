"""The git side of a work order: the commit of what its worker wrote, the recovery of one that was cut, and what the
history says about the files under review.

The writing itself is contractor_box.py's; here are the looks before it, the record around it and who is named.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import List, Sequence, Tuple

import contractor_box as box
import handoff
import order_sessions
import work_orders

# Only these fixed words, a count or an exit code reach a note, the logs or an unmarked prompt. What the contractor
# wrote, printed or named goes under work_orders.WORDS_HEADING.
UNLIKE = "file(s) on disk are not byte for byte what git has committed"
CHANGED = "the repository changed while the contractor worked, so nothing was written"


class Stuck(Exception):
    """An interrupted order cannot be undone without destroying somebody's edit."""


def authors(repo: Path, m: dict, order: work_orders.Order) -> List[str]:
    """Which contractors wrote the files under review: the trailers of this milestone's order commits. Not only those
    since the baseline, which a clarification replaces. Each file is also followed back through its renames; when git
    cannot say who wrote one, Vibe counts as its author."""
    log = ("log", "--no-show-signature", "--format=%B%x00")
    try:
        found = box.git_text(repo, *log, "HEAD", "--", *order.read)  # keeps what --follow leaves out at a merge
        followed = [box.git_text(repo, *log, "--follow", "HEAD", "--", path) for path in order.read]
    except handoff.HandoffError:
        return ["vibe"]
    if not all(followed):
        return ["vibe"]
    bodies = "\0".join([found, *followed]).split("\0")
    ours = re.compile(rf"\nFactory-(?:Order|Repair): {re.escape(m['id'])}/")  # a corrected test is written too
    names = [line.partition(": ")[2] for body in bodies if ours.search(body)
             for line in body.splitlines() if line.startswith("Factory-Contractor: ")]
    return sorted({"claude" if name.startswith("Claude Code") else "vibe" for name in names})


def between(repo: Path, base: str, paths: Sequence[str] = ()) -> str:
    """The diff from `base` to HEAD, of `paths` only when some are given."""
    # An index that does not exist: from a real one git may take a file on disk for the blob it believes it equals.
    env = {**os.environ, "GIT_INDEX_FILE": str(box.box_for(repo).root / "no-index")}
    return box.git_text(repo, "diff", "--no-ext-diff", "--no-textconv", base, "HEAD", "--", *paths, env=env)


def diff(repo: Path, m: dict, order: work_orders.Order) -> str:
    base = (m.get("baseline") or {}).get("head")
    return between(repo, base, order.read) if base else ""


def recover(ctx: order_sessions.Ctx, m: dict, item: dict, name: str = "Factory-Order") -> str:
    """The commit of this order under the trailer `name` when it was made, else its half-written files undone."""
    try:
        marker = order_sessions.marker(m, item["id"])
        return box.recover(ctx.repo, marker, m["orders"]["head"], item["applying"], name)
    except handoff.HandoffError as exc:  # `applying` stays recorded, so the next run looks again
        raise Stuck(f"order {item['id']}: an interrupted write was not undone, because a file was changed by someone "
                    f"else or git failed; compare the {len(item['applying'])} path(s) under `applying` in "
                    ".factory/record.json with git status") from exc


def commit(a: order_sessions.Attempt, changes: box.Changes, subject: str,
           trailer: str) -> Tuple[str, List[str], List[str], bool]:
    """Commit the proven files: (the commit or "", why they were not in our words, in detail, whether to ask nobody
    again). `trailer` is the first line under `subject`; the one that names the worker is added here."""
    ctx, item = a.ctx, a.item
    if handoff.git_head(ctx.repo) != a.head or box.dirty(ctx.repo) or box.taken(ctx.repo, changes):
        return "", [CHANGED], [], False  # looked at again: the proof can take minutes
    kept = box.unwritable(ctx.repo, changes)
    if kept:  # another attempt would find them the same
        return "", [f"{len(kept)} {UNLIKE}, so nothing was written"], kept, True
    item["applying"] = {path: hashlib.sha256(data).hexdigest() for path, (data, _) in changes.items()}
    order_sessions.save(ctx)
    trailers = [trailer, f"Factory-Contractor: {order_sessions.worker(ctx, item['by'], a.order.kind)[2]}"]
    try:
        return box.apply_and_commit(ctx.repo, changes, subject, trailers), [], [], False
    except (handoff.HandoffError, OSError) as exc:
        if isinstance(exc, box.WriteStopped):  # what was not written is not ours to undo, whatever is there
            for path in exc.unwritten:
                del item["applying"][path]
            order_sessions.save(ctx)
        made = recover(ctx, a.m, item, trailer.partition(":")[0])
        item["applying"] = {}
        if made:
            return made, [], [], False
        return "", ["the files could not be committed"], [str(exc)], False
