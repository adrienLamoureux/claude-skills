"""`add-fix`: a milestone that only repairs the faults of an accepted one, and what its sessions are told.

It runs through spec, hidden checks, review and verify like any other. The faults are kept in
<repo>.logs/fixes/<mid>.md, which Engineering cannot open; the spec writer reads them. factory_tool.py adds the command
to its command line. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping

import autonomy
import screen_review
import staffing
from handoff import HandoffError, MilestoneStore, atomic_write_text, git_changed, new_milestone
from launchd_common import logs_dir
from quality_cmds import free_repo

ACTION = "add-fix"
KIND = "fix"
MAX_OUTCOME = 200  # characters


def _faults_file(repo: Path, mid: object) -> Path:
    return logs_dir(Path(repo).resolve()) / "fixes" / f"{mid}.md"


def _started(m: Mapping[str, object]) -> bool:
    return (m.get("state"), m.get("round")) != ("spec", 1) or bool(m.get("baseline") or m.get("history"))


def _endless(repo: Path, milestones: List[Dict[str, object]]) -> bool:
    """The repairs that wait and those last accepted are already as many as may follow each other."""
    run = sum(m["state"] != "accepted" and m.get("kind") == KIND for m in milestones)
    for m in reversed([m for m in milestones if m["state"] == "accepted"]):
        if m.get("kind") != KIND:
            break
        run += 1
    return run >= staffing.load_policy(repo)["unattended"]["fixes_in_a_row"]


def _against(repo: Path, store: MilestoneStore, word: str, critical: str) -> List[str]:
    """Every reason in the product's own state not to add a repair milestone."""
    accepted = [m for m in store.milestones if m["state"] == "accepted"]
    current = store.current()
    reasons = []
    if git_changed(repo):
        reasons.append("the repository has uncommitted changes")
    if not accepted:
        reasons.append("no milestone is accepted yet, so there is nothing to repair")
    if current is not None and _started(current):
        reasons.append(f"{current['id']} is started; finish it first")
    return reasons + ([] if word.strip() else _needs_word(repo, store.milestones, critical))


def _needs_word(repo: Path, milestones: List[Dict[str, object]], critical: str) -> List[str]:
    """What only the user can let through."""
    reasons = []
    if critical != "no":
        reasons.append("a critical matter needs the user: give --critical no, or ask and give --on-word")
    if _endless(repo, milestones):
        reasons.append("the latest milestones, accepted or waiting, are already repairs; ask the user, then give "
                       "--on-word")
    return reasons


def _outcome_line(outcome: str, reasons: List[str]) -> str:
    line = outcome.strip()
    if len(line.splitlines()) != 1 or len(line) > MAX_OUTCOME:
        reasons.append(f"--outcome needs one non-empty line of at most {MAX_OUTCOME} characters")
    return line


def _item(store: MilestoneStore, outcome: str) -> Dict[str, object]:
    numbers = [int(n) for m in store.milestones for n in re.findall(r"\d+", str(m["id"]))]
    item = new_milestone(f"m{max(numbers, default=0) + 1}", outcome, int(store.data["max_rounds"]))
    item.update(kind=KIND, fixes=store.done_ids()[-1])
    return item


def add(repo: Path, outcome: str, faults: str, word: str, critical: str) -> Dict[str, object]:
    """Put a repair milestone next in line; nothing is written when there is a reason not to."""
    repo = free_repo(str(repo))
    autonomy.permit(repo, ACTION, word)
    store = MilestoneStore(repo)
    reasons = _against(repo, store, word, critical)
    line = _outcome_line(outcome, reasons)
    text = ""
    try:
        text = screen_review.faults_text(faults, repo)
    except HandoffError as exc:
        reasons.append(str(exc))
    if reasons:
        raise HandoffError("\n".join(reasons))
    item = _item(store, line)
    kept = _faults_file(repo, item["id"])
    kept.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(kept, text)
    autonomy.did(repo, item, ACTION, word, fixes=item["fixes"], faults=str(kept))  # first: no step without a line
    place = next((i for i, m in enumerate(store.milestones) if m["state"] != "accepted"), len(store.milestones))
    store.milestones.insert(place, item)
    store.save()
    return item


def reads(repo: Path, m: Mapping[str, object]) -> List[Path]:
    """What the spec writer of `m` may read besides the usual."""
    return [_faults_file(repo, m["id"])] if m.get("kind") == KIND else []


def spec_note(repo: Path, m: Mapping[str, object]) -> str:
    """What the spec writer's prompt adds for a repair milestone; "" for any other."""
    if m.get("kind") != KIND:
        return ""
    kept = _faults_file(repo, m["id"])
    if not kept.is_file():
        raise HandoffError(f"the faults of {m['id']} are gone: {kept}")
    return (f" This milestone only repairs faults of milestone {m.get('fixes')}. Read the faults in {kept}: each fault "
            "gets at least one requirement, and nothing else is added. A requirement that changes what an earlier spec "
            "asked says so.")


def cmd_add_fix(a: argparse.Namespace) -> int:
    item = add(Path(a.repo), a.outcome, a.faults, a.on_word, a.critical)
    print(f"added {item['id']} (fixes {item['fixes']}): {item['outcome']}; start the run again to go on")
    return 0


def add_parsers(sub: Any) -> None:
    """`add-fix`, on the subparsers of factory_tool.py."""
    fix = sub.add_parser(ACTION)
    fix.add_argument("repo")
    fix.add_argument("--outcome", required=True, help="one line: what the repair milestone delivers")
    fix.add_argument("--faults", required=True, metavar="FILE", help="what is wrong, as it can be seen")
    fix.add_argument("--critical", choices=("no",), default="", help="no critical matter is among the faults")
    fix.add_argument("--on-word", default="", help="what the user said, to add it without the switch or a condition")
    fix.set_defaults(fn=cmd_add_fix)
