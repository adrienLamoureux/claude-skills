"""Take up a closed batch in the middle of a milestone: `factory_tool.py reopen-batch <repo>`.

For a batch that an earlier kit closed: its returned orders go back into the folder, and the batch is decided about
and closed again. No batch is used up. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Sequence

import contractor_box as box
import handoff
import work_orders


def _require(ok: object, why: str) -> None:
    if not ok:
        raise handoff.HandoffError(why)


def file_back(repo: Path, record: dict, items: Sequence[dict]) -> None:
    """Move the order files of `items` back from the batch's done/ folder; none when one is not as recorded."""
    folder = work_orders.orders_folder(repo)
    done = folder / "done" / f"r{record['round']}-b{record['batch']}"
    for item in items:
        name = f"{item['id']}.json"
        raw = None if done.is_symlink() or done.parent.is_symlink() else handoff.read_own(done / name)
        _require(raw is not None and hashlib.sha256(raw).hexdigest() == item["sha256"],
                 f"{name} in done/{done.name} is not the order of the batch")
        _require(not os.path.lexists(folder / name), f"{name} is already in the orders folder")
    for item in items:
        os.replace(done / f"{item['id']}.json", folder / f"{item['id']}.json")


def _engineering_since(repo: Path) -> bool:
    """Whether runs.jsonl has an `engineering` line after its last `contractor` line."""
    since = False
    for line in (handoff.read_own(repo / ".factory" / "runs.jsonl") or b"").decode("utf-8", "replace").splitlines():
        try:
            role = json.loads(line).get("role")
        except (ValueError, AttributeError):
            continue
        since = role == "engineering" or (since and role != "contractor")
    return since


def reopen_batch(repo: Path) -> str:
    """Put the closed batch back to `orders-ready`, or HandoffError. No dispatcher may hold `repo`."""
    store = handoff.MilestoneStore(repo)
    m = store.current()
    _require(m and m["state"] == "orders-done", "only a milestone in `orders-done` has a batch to take up")
    record = m.get("orders") or {}
    _require(record.get("closed") and record.get("round") == m["round"], "no batch of this round is closed")
    todo = [i for i in record["items"] if i["status"] == "returned" and not i.get("decision")]
    _require(todo, "no returned order is left to decide about")
    _require(not box.dirty(repo), work_orders.NOT_CLEAN)
    _require(not _engineering_since(repo), "Engineering has worked since the batch closed, so it keeps what came back")
    file_back(repo, record, todo)
    record["closed"] = False
    store.mark_state("orders-ready")
    return f"reopened batch {record['batch']} of {m['id']}: {', '.join(i['id'] for i in todo)}"
