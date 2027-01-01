"""A product with screens waits until Claude Code has looked at one delivery and noted the result.

The record is `screen_review` of the current milestone in .factory/record.json, where Engineering cannot write. It counts
for one round and one delivered commit. factory_tool.py adds the `screen-review` command to its command line; the
dispatcher and `accept` ask here before they accept. The script opens no browser. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import autonomy
import staffing
from handoff import HandoffError, MilestoneStore, atomic_write_text, git_changed, git_head, read_own
from launchd_common import logs_dir
from quality_cmds import free_repo

UI_STACKS = ("react", "web")
NOTICE = "screen-review"  # the notify.log kind
MAX_SUMMARY = 200  # characters
MAX_FAULTS_BYTES = 16384


def _needed(store: MilestoneStore) -> bool:
    """True for a product with screens whose switch is on."""
    stack = store.data.get("stack") or []
    return any(name in UI_STACKS for name in stack) and staffing.load_policy(store.repo)["screen_review_on"]


def _record(store: MilestoneStore) -> Optional[Dict[str, object]]:
    """The review record of this round and this delivery, or None."""
    m = store.current() or {}
    record, last = m.get("screen_review"), m.get("last_verify")
    if not (isinstance(record, dict) and isinstance(last, dict)):
        return None
    return record if (record.get("round"), record.get("head")) == (m.get("round"), last.get("head")) else None


def _write(store: MilestoneStore, state: str, summary: str) -> None:
    m = store.current()
    m["screen_review"] = {"round": m["round"], "head": m["last_verify"]["head"], "state": state,
                          "summary": summary, "t": time.time()}
    store.save()


def missing(store: MilestoneStore) -> bool:
    """True while the delivery needs a review that has not passed."""
    return _needed(store) and (_record(store) or {}).get("state") != "passed"


def ask(store: MilestoneStore, notify: Callable[[str, str], None]) -> str:
    """"" when no review is missing; else why the run waits, told once for each round and delivered commit."""
    if not missing(store):
        return ""
    m = store.current()
    message = (f"{m['id']} round {m['round']} passed the script checks and waits for a screen review of "
               f"{str(m['last_verify']['head'])[:7]} by Claude Code (verify skill, step 3)")
    if _record(store) is None:
        notify(NOTICE, message)
        _write(store, "asked", "")
    return message


def require_passed(store: MilestoneStore) -> None:
    if missing(store):
        raise HandoffError("cannot accept: this delivery needs a screen review first (factory_tool.py screen-review)")


def rejected_line(m: Mapping[str, object]) -> str:
    """What a rejection did to the milestone, as `reject` and `screen-review --faults` print it."""
    if m["state"] == "needs-user":
        return f"rejected {m['id']}: reached max rounds ({m['max_rounds']}); state is needs-user"
    return f"rejected {m['id']}: moved to round {m['round']} ({m['state']})"


def _reviewable(store: MilestoneStore) -> Dict[str, object]:
    """The milestone a review can be recorded for: delivered, verified as it now is, and in need of one."""
    m = store.current()
    if m is None:
        raise HandoffError("no active milestone")
    if m.get("state") != "delivered":
        raise HandoffError(f"cannot review the screens in state {m.get('state')!r} (expected 'delivered')")
    if git_changed(store.repo):
        raise HandoffError("the repository has uncommitted changes; the review is of one commit")
    last = m.get("last_verify")
    if not isinstance(last, dict) or not last.get("ok"):
        raise HandoffError("run verify and ensure it passes first")
    if (last.get("round"), last.get("head")) != (m.get("round"), git_head(store.repo)):
        raise HandoffError("the last passing verify is of another commit or round; run verify again")
    if not _needed(store):
        raise HandoffError("this product needs no screen review (no react or web stack, or the switch is off)")
    return m


def _summary(text: str) -> str:
    line = text.strip()
    if len(line.splitlines()) != 1 or len(line) > MAX_SUMMARY:
        raise HandoffError(f"--pass needs one non-empty line of at most {MAX_SUMMARY} characters")
    return line


def faults_text(path: str, repo: Path) -> str:
    """The faults file, refused when it could not be shown to Engineering."""
    raw = read_own(Path(path).expanduser(), limit=MAX_FAULTS_BYTES + 1)
    if raw is None:
        raise HandoffError(f"cannot read the faults file {path}")
    if len(raw) > MAX_FAULTS_BYTES:
        raise HandoffError(f"the faults file is larger than {MAX_FAULTS_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HandoffError(f"the faults file is not UTF-8 text: {exc}") from exc
    if not text.strip():
        raise HandoffError("the faults file is empty")
    if f"{repo.name}.scenarios" in text:
        raise HandoffError("the faults name the hidden checks; describe only what can be seen")
    return text


def _keep(repo: Path, m: Mapping[str, object], text: str) -> Path:
    """Save the smaller faults of a passed review beside the other reviews."""
    head = str(m["last_verify"]["head"])
    path = logs_dir(repo) / "reviews" / f"{m['id']}-screen-r{m['round']}-{head[:8]}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, text)
    return path


def _passed(store: MilestoneStore, a: argparse.Namespace) -> None:
    """Record a pass; with `--smaller` its faults are kept and the pass is logged."""
    m = store.current()
    summary = _summary(a.summary)
    kept = None if a.smaller is None else _keep(store.repo, m, faults_text(a.smaller, store.repo))
    _write(store, "passed", summary)
    if kept:
        autonomy.did(store.repo, m, "screen-pass", smaller=str(kept))
    print(f"screen review of {m['id']} round {m['round']} ({str(m['last_verify']['head'])[:7]}) recorded: passed")


def cmd_screen_review(a: argparse.Namespace) -> int:
    """Record the review of the delivered commit: passed, or rejected with only the faults it found."""
    repo = free_repo(a.repo)
    store = MilestoneStore(repo)
    m = _reviewable(store)
    if a.faults is not None and a.smaller is not None:
        raise HandoffError("--smaller goes with --pass only; with --faults, write every fault in that file")
    if a.faults is None:
        _passed(store, a)
    else:
        verdict = [f"# Client Verdict — {m['id']} (round {m['round']})", "", "**Status:** REJECTED", "",
                   "## Screen review", faults_text(a.faults, repo)]
        print(rejected_line(store.reject("\n".join(verdict))))
    print("start the run again to go on")
    return 0


def add_parsers(sub: Any) -> None:
    """`screen-review`, on the subparsers of factory_tool.py."""
    review = sub.add_parser("screen-review")
    review.add_argument("repo")
    result = review.add_mutually_exclusive_group(required=True)
    result.add_argument("--pass", dest="summary", metavar="SUMMARY")
    result.add_argument("--faults", metavar="FILE")
    review.add_argument("--smaller", metavar="FILE", help="with --pass: faults that do not block, kept and logged")
    review.set_defaults(fn=cmd_screen_review)
