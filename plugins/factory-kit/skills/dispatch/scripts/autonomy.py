"""What Claude Code asked the user, and what it did on its own: the switch's permit, the log, the guard on locked tests,
and the standing go.

The log is <repo>.logs/autonomy.jsonl, one JSON object per line, only appended to and never part of the record, so
`asked` works while a run is on. factory_tool.py adds the `asked` and `standing-go` commands to its command line. Only the
standard library is used; Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import readings
import staffing
import standing_go
from handoff import (SPEC_PATH, HandoffError, MilestoneStore, check_tamper, git_head, git_toplevel,
                     snapshot_baseline)
from launchd_common import logs_dir

LOG_FILE = "autonomy.jsonl"
# The actions of a "did" line.
ACTIONS = ("finish-delivery", "own-fix", "extra-check", "locked-tests", "screen-pass", "spec-gap", "add-fix")
MAX_TEXT = 300  # characters
ANSWERED_SPEC = f"modified contract doc: {SPEC_PATH}"  # the check_tamper line a clarification is expected to cause
RUN_STATES = ("scenarios", "needs-clarification")  # where the run takes a new baseline by itself
CHANGED_TEST = "modified pre-existing test: "  # how a check_tamper line of a locked test starts
SECONDS_PER_HOUR = 3600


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


def _covered_by(line: str) -> str:
    """The name a standing go needs to let this check_tamper line through; "" when no go can."""
    if line == ANSWERED_SPEC:
        return "spec-gaps"
    return "locked-tests" if line.startswith(CHANGED_TEST) else ""


def _let_through(repo: Path, found: Sequence[str], word: str, critical: str) -> bool:
    """By the user's word, or by a standing go that covers every line of a change said not to be critical."""
    if _given(word):
        return True
    go = standing_go.read(repo, time.time()) if critical == "no" else None
    return bool(go) and all(_covered_by(line) in go["covers"] for line in found)


def check_locked(repo: Path, m: Mapping[str, object], word: str, *, critical: str = "",
                 spec_closed: bool = False) -> List[str]:
    """Before a new baseline is taken (`answer`, `prepare`, the run's own answer to a question): with the switch on, a
    changed locked file would become the rule, so it needs the user's word, or with `critical` "no" a standing go that
    covers every line. With `spec_closed` a changed spec is such a line too. The lines let through, for the log."""
    baseline = m.get("baseline")
    if not (isinstance(baseline, dict) and baseline.get("head")) or not staffing.load_policy(repo)["autonomy_on"]:
        return []
    expected = None if spec_closed else ANSWERED_SPEC
    found = [line for line in check_tamper(repo, baseline) if line != expected]
    if found and not _let_through(repo, found, word, critical):
        listed = "".join(f"\n  - {line}" for line in found)
        raise HandoffError("cannot take a new baseline: it would make these changes to locked files the rule; ask the "
                           "user, then give --on-word with what the user said to `factory_tool.py answer` or `prepare`, "
                           "whichever you ran; under a standing go that covers all of them, --critical no "
                           f"instead{listed}")
    return found


def did_locked(repo: Path, m: Mapping[str, object], word: str, changed: List[str]) -> None:
    """Log the locked files the user's word or the standing go let through; nothing when there were none."""
    if not changed:
        return
    go: Optional[dict] = None if word.strip() else standing_go.read(repo, time.time())
    action = "spec-gap" if ANSWERED_SPEC in changed else "locked-tests"
    did(repo, m, action, word, changed=changed, **({"go": go["t"]} if go else {}))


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
        way = ("; to close a gap in the spec, change it and run factory_tool.py prepare"
               if m.get("state") == "ready-for-engineering" else "")
        raise HandoffError(f"cannot answer clarification in state {m.get('state')!r}{way}")


def release(store: MilestoneStore, m: Mapping[str, object], text: str, word: str, critical: str = "") -> int:
    """`answer` where the run stopped before it wrote the hidden checks: on the user's word the new baseline is taken
    and the milestone stays in `scenarios`."""
    locked = check_locked(store.repo, m, word, critical=critical)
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


def _covers(text: str) -> List[str]:
    names = [name.strip() for name in text.split(",") if name.strip()]
    if not names or any(name not in standing_go.COVERS for name in names):
        raise HandoffError(f"--covers takes {', '.join(standing_go.COVERS)}; {standing_go.NEVER}")
    return [name for name in standing_go.COVERS if name in names]


def _hours(repo: Path, given: Optional[int]) -> int:
    policy = staffing.load_policy(repo)
    if not policy["autonomy_on"]:
        raise HandoffError("a standing go counts only with autonomy on, which is off for this product")
    hours = policy["unattended"]["go_hours"] if given is None else given
    longest = policy["unattended"]["go_max_hours"]
    if not 0 < hours <= longest:
        raise HandoffError(f"--hours needs 1 to {longest}")
    return hours


def _log_go(repo: Path, word: str, covers: Sequence[str], until: float) -> None:
    store = MilestoneStore(repo)
    m = store.current() or store.milestones[-1]
    _append(repo, {"t": time.time(), "milestone": m["id"], "round": m["round"], "kind": "go", "word": word,
                   "covers": list(covers), "until": until})


def _said(go: Mapping[str, Any]) -> str:
    until = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(go["until"]))
    return f"standing go: {','.join(go['covers'])} until {until}"


def _end_go(repo: Path) -> None:
    now = time.time()
    go = standing_go.read(repo, now)
    if go:
        _log_go(repo, go["word"], (), now)  # before the file goes: no step without its line
    standing_go.end(repo)
    print("the standing go is ended" if go else "no standing go")


def _give_go(repo: Path, a: argparse.Namespace) -> None:
    word = _one_line("--word", a.word)
    covers = _covers(a.covers)
    until = time.time() + _hours(repo, a.hours) * SECONDS_PER_HOUR
    _log_go(repo, word, covers, until)  # before the file: a go never counts without its line
    go = standing_go.give(repo, word, covers, until)
    print(f"{_said(go)}; {standing_go.NEVER}")


def cmd_standing_go(a: argparse.Namespace) -> int:
    repo = Path(a.repo).resolve()
    if git_toplevel(repo) != repo:
        raise HandoffError(f"{repo} is not a git repository toplevel")
    if a.show:
        go = standing_go.read(repo, time.time())
        print(_said(go) if go else "no standing go")
    elif a.end:
        _end_go(repo)
    else:
        _give_go(repo, a)
    return 0


def add_word(parser: argparse.ArgumentParser) -> None:
    """`--on-word` and `--critical`, for `prepare` and `answer`."""
    parser.add_argument("--on-word", default="", help="what the user said, to change locked files with autonomy on")
    parser.add_argument("--critical", choices=("no",), default="",
                        help="no critical matter is in the change, so a standing go may cover it")


def _add_go_parser(sub: Any) -> None:
    go = sub.add_parser("standing-go")
    go.add_argument("repo")
    what = go.add_mutually_exclusive_group(required=True)
    what.add_argument("--word", help="what the user said")
    what.add_argument("--show", action="store_true")
    what.add_argument("--end", action="store_true")
    go.add_argument("--covers", default="", help=f"of {', '.join(standing_go.COVERS)}, with commas")
    go.add_argument("--hours", type=int)
    go.set_defaults(fn=cmd_standing_go)


def add_parsers(sub: Any) -> None:
    """`asked` and `standing-go`, on the subparsers of factory_tool.py."""
    _add_go_parser(sub)
    note = sub.add_parser("asked")
    note.add_argument("repo")
    what = note.add_mutually_exclusive_group(required=True)
    what.add_argument("--question")
    what.add_argument("--count", action="store_true")
    note.add_argument("--recommended", default="")
    note.add_argument("--picked")
    note.set_defaults(fn=cmd_asked)
