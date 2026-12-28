"""The files of a try that failed only its proof, given back to the next try of the same order.

One record per order, beside its `words` file: outside every folder a run may write, so what it holds is what the script
collected and judged. Any other end of a try deletes it, and so does a batch that opens or closes. Files come back all
or none, and every check and the proof then run on them as in a first try.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import List, Optional, Tuple

import contractor_box as box
import handoff
import order_sessions
import work_orders
from order_sessions import Attempt, Ctx

KIND = "kept"
RECORD_VERSION = 1
SECTION = (
    "## Your earlier files are back\n"
    "Your last try broke no rule, but its proof did not end as it must. The files it wrote are in this folder again "
    "as you left them, and every other file is as committed. Read them, repair only what the problem below shows, and "
    "keep what was right. If you cannot delete a file you no longer need, change it so that it breaks nothing. If a "
    "second look above says to start over, do that instead. The files:\n\n"
)


def _record(ctx: Ctx, m: dict, oid: str) -> Path:
    return order_sessions.side_file(ctx, m, oid, KIND)


def forget(ctx: Ctx, m: dict, oid: str) -> None:
    _record(ctx, m, oid).unlink(missing_ok=True)


def forget_all(repo: Path) -> None:
    """Every record of the contractor's folder, also of an order that is no longer in the batch."""
    for path in box.box_for(repo).root.glob(f"{KIND}-*"):
        path.unlink(missing_ok=True)


def save(a: Attempt, changes: box.Changes) -> None:
    """Keep what this try wrote under `allow`. When there is nothing, or it cannot be written, nothing is kept: that
    never changes how the try ends."""
    files = {path: {"data": base64.b64encode(data).decode("ascii"), "executable": executable}
             for path, (data, executable) in changes.items() if work_orders.allowed(path, a.order.allow)}
    if files:
        kept = {"version": RECORD_VERSION, "order": a.order.sha256, "by": a.item["by"], "head": a.head, "files": files}
        try:
            handoff.atomic_write_json(_record(a.ctx, a.m, a.item["id"]), kept)
            return
        except (handoff.HandoffError, OSError) as exc:
            print(f"factory: {exc}", file=sys.stderr)
    forget(a.ctx, a.m, a.item["id"])


def _read(a: Attempt) -> Optional[Tuple[str, box.Changes]]:
    """(the HEAD it stood on, the files) of a whole record of this order and this worker, else None."""
    try:
        kept = json.loads(handoff.read_own(_record(a.ctx, a.m, a.item["id"])) or b"")
        if (kept["version"], kept["by"], kept["order"]) != (RECORD_VERSION, a.item["by"], a.order.sha256):
            return None
        head = kept["head"]
        files = {path: (base64.b64decode(f["data"], validate=True), f["executable"])
                 for path, f in kept["files"].items()}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    typed = isinstance(head, str) and all(isinstance(executable, bool) for _, executable in files.values())
    return (head, files) if typed and files else None


def _still_fits(a: Attempt, head: str, files: box.Changes) -> bool:
    """Whether the order still allows every path, and HEAD has not changed one since the try that wrote them. No path
    may differ from a committed one only in case: a disk that ignores case would open that other file."""
    if not all(work_orders.allowed(path, a.order.allow) for path in files):
        return False
    names = {handoff.fold(p): p for p in a.before}
    if any(names.get(handoff.fold(p), p) != p for p in files):
        return False
    try:
        return not box.git_text(a.ctx.repo, "diff-tree", "-r", "--name-only", "-z", "--no-renames", head, "HEAD", "--",
                                *sorted(files))
    except (handoff.HandoffError, ValueError):  # a commit that git does not know, or that cannot be asked for
        return False


def restore(a: Attempt) -> List[str]:
    """Put the kept files into the fresh copy: the prompt section that says so, or [] with the copy as committed.
    `a.before` keeps the hashes of HEAD, so they count as changes of this try."""
    kept = _read(a)
    if kept is None or not _still_fits(a, *kept):
        return []
    files = kept[1]
    try:
        box.write_files(a.here.copy, files)
    except (handoff.HandoffError, OSError):  # half of them would be worse than none
        a.before = box.fresh_copy(a.ctx.repo, a.here.copy)
        return []
    return [SECTION + work_orders.quoted("\n".join(sorted(files)))]
