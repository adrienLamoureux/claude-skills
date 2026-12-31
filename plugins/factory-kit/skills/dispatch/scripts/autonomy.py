"""What Claude Code asked the user, and what it did on its own: the switch's permit, the log, the guard on locked tests.

The log is <repo>.logs/autonomy.jsonl, one JSON object per line, only appended to and never part of the record, so
`asked` works while a run is on. factory_tool.py adds the `asked` command to its command line. Standard library only,
Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import readings
import staffing
from handoff import (SPEC_PATH, HandoffError, MilestoneStore, check_tamper, git_head, git_toplevel,
                     snapshot_baseline)
from launchd_common import logs_dir

LOG_FILE = "autonomy.jsonl"
ACTIONS = ("finish-delivery", "own-fix", "extra-check", "locked-tests", "screen-pass")  # of a "did" line
MAX_TEXT = 300  # characters
ANSWERED_SPEC = f"modified contract doc: {SPEC_PATH}"  # the check_tamper line a clarification is expected to cause
RUN_STATES = ("scenarios", "needs-clarification")  # where the run takes a new baseline by itself


def _one_line(flag: str, text: str) -> str:
    line = text.strip()
    if len(line.splitlines()) != 1 or len(line) > MAX_TEXT:
        raise HandoffError(f"{flag} needs one non-empty line of at most {MAX_TEXT} characters")
    return line


def _given(word: str) -> str:
    """What the user said, or "" when nothing was given."""
    return _one_line("--on-word", word) if word.strip() else ""


def _log(repo: Path) -> Path:
    return logs_dir(Path(repo).resolve()) / LOG_FILE


def _append(repo: Path, record: Mapping[str, object]) -> None:
    path = _log(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def permit(repo: Path, action: str, word: str) -> None:
    """HandoffError unless the product's switch is on or the user said so (`word`)."""
    if _given(word) or staffing.load_policy(repo)["autonomy_on"]:
        return
    raise HandoffError(f"{action} needs the user: autonomy is off for this product, so ask and give --on-word "
                       "with what the user said")


def did(repo: Path, m: Mapping[str, object], action: str, word: str = "", **facts: object) -> None:
    """Log a step taken on milestone `m`, at the present HEAD."""
    _append(repo, {"t": time.time(), "milestone": m["id"], "round": m["round"], "kind": "did", "action": action,
                   "head": git_head(repo), "on_word": word.strip(), **facts})


def entries(repo: Path, mid: str = "") -> List[dict]:
    """The log's lines, of one milestone or with "" of all; a line that cannot be read is skipped."""
    return [entry for entry in readings.lines(_log(repo)) if not mid or entry.get("milestone") == mid]


def asked(repo: Path, question: str, recommended: str, picked: str = "") -> Dict[str, object]:
    """Log one question put to the user; without `picked` the recommended answer was taken. The record is only read."""
    store = MilestoneStore(repo)
    m = store.current() or store.milestones[-1]  # a question after the last acceptance belongs to the last milestone
    question = _one_line("--question", question)
    recommended = _one_line("--recommended", recommended)
    picked = _one_line("--picked", picked) if picked else recommended
    entry = {"t": time.time(), "milestone": m["id"], "round": m["round"], "kind": "asked", "question": question,
             "recommended": recommended, "picked": picked, "followed": picked == recommended}
    _append(repo, entry)
    return entry


def check_locked(repo: Path, m: Mapping[str, object], word: str) -> List[str]:
    """Before a new baseline is taken (`answer`, `prepare`, the run's own answer to a question): with the switch on, a
    changed locked file would become the rule, so it needs the user's word. The lines that word let through, for the
    log."""
    baseline = m.get("baseline")
    if not (isinstance(baseline, dict) and baseline.get("head")) or not staffing.load_policy(repo)["autonomy_on"]:
        return []
    found = [line for line in check_tamper(repo, baseline) if line != ANSWERED_SPEC]
    if found and not _given(word):
        listed = "".join(f"\n  - {line}" for line in found)
        raise HandoffError("cannot take a new baseline: it would make these changes to locked files the rule; ask the "
                           "user, then give --on-word with what the user said to `factory_tool.py answer` or `prepare`, "
                           f"whichever you ran{listed}")
    return found


def did_locked(repo: Path, m: Mapping[str, object], word: str, changed: List[str]) -> None:
    """Log the locked files the user's word let through; nothing when there were none."""
    if changed:
        did(repo, m, "locked-tests", word, changed=changed)


def run_waits(repo: Path, m: Mapping[str, object]) -> str:
    """Why the run may not start the step of `m`, which takes a new baseline: "" when it may."""
    if m.get("state") not in RUN_STATES:
        return ""
    try:
        check_locked(repo, m, "")
    except HandoffError:
        return (f"{m['id']}: a locked test changed; ask the user, then: factory_tool.py answer {repo} --text TEXT "
                "--on-word TEXT")
    return ""


def answerable(m: Mapping[str, object]) -> None:
    """HandoffError unless `answer` has something to do in the state of `m`."""
    if m.get("state") not in ("needs-clarification", "needs-user", "scenarios"):
        raise HandoffError(f"cannot answer clarification in state {m.get('state')!r}")


def release(store: MilestoneStore, m: Mapping[str, object], text: str, word: str) -> int:
    """`answer` where the run stopped before it wrote the hidden checks: on the user's word the new baseline is taken
    and the milestone stays in `scenarios`."""
    locked = check_locked(store.repo, m, word)
    if not locked:
        raise HandoffError(f"cannot answer clarification in state {m['state']!r}")
    did_locked(store.repo, m, word, locked)  # before the state: a step is never taken without its line
    store.record_answers(text, baseline=snapshot_baseline(store.repo), next_state="scenarios")
    print(f"answered {m['id']}: the new baseline is taken; start the run again to go on")
    return 0


def _counts(repo: Path) -> List[str]:
    """One line for each milestone that was asked about."""
    followed: Dict[str, List[bool]] = {}
    for entry in entries(repo):
        if entry.get("kind") == "asked":
            followed.setdefault(str(entry.get("milestone")), []).append(entry.get("followed") is True)
    return [f"{mid}: {len(taken)} questions, recommendation followed {sum(taken)}" for mid, taken in followed.items()]


def cmd_asked(a: argparse.Namespace) -> int:
    repo = Path(a.repo).resolve()
    if git_toplevel(repo) != repo:
        raise HandoffError(f"{repo} is not a git repository toplevel")
    if a.count:
        for line in _counts(repo):
            print(line)
        return 0
    entry = asked(repo, a.question, a.recommended, a.picked or "")
    print(f"noted a question for {entry['milestone']}")
    return 0


def add_parsers(sub: Any) -> None:
    """`asked`, on the subparsers of factory_tool.py."""
    note = sub.add_parser("asked")
    note.add_argument("repo")
    what = note.add_mutually_exclusive_group(required=True)
    what.add_argument("--question")
    what.add_argument("--count", action="store_true")
    note.add_argument("--recommended", default="")
    note.add_argument("--picked")
    note.set_defaults(fn=cmd_asked)
