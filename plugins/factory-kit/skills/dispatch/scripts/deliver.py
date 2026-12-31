"""`deliver`: mark the milestone delivered by command, so that the next run has it checked.

Three cases, told apart by the record: an Engineering step that was cut off after it had finished its delivery, a fix
made outside Engineering, and one more check after the last round was rejected. It needs the autonomy switch or the
user's word, and writes nothing while there is one reason not to. factory_tool.py adds the command to its command line.
Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path
from typing import Any, List, Mapping, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import autonomy
import less_agy
import ratchets
import readings
from agy_jobs import CHECK_FILE
from handoff import (ANSWERS_FILE, APP_FILE, DELIVERY_FILE, HandoffError, MilestoneStore, check_tamper, git_changed,
                     git_head, handoff_dir, read_own, run_git, validate_app)
from quality_cmds import free_repo

MAX_EXTRA_CHECKS = 1  # for each milestone, without the user's word
KIT_COMMITS = ("--invert-grep", "--grep=^Factory-Order:", "--grep=^Factory-Repair:")  # leaves only other commits
CRITICAL_DOCS = ("docs/architecture.md", ".handoff/delivery.md")
CRITICAL_RE = re.compile(r"^[^\w\n]*critical[^\w\n]*:(.*)$", re.I | re.M)
MARKS = " \t\r*_`."  # what may surround the "no" of a Critical: line
ASK_USER = "NEEDS-USER:"  # how the run's own answer to Engineering's question starts when only the user can give it


# ---- Which of the three cases ----------------------------------------------------------------------


def _rejected_this_round(m: Mapping[str, Any]) -> bool:
    history = m.get("history") or [{}]
    return (history[-1].get("verdict"), history[-1].get("round")) == ("REJECTED", m.get("round"))


def _route(m: Mapping[str, Any]) -> str:
    state = m.get("state")
    if state == "orders-done":
        return "own-fix" if less_agy.to_fix(m) else "finish-delivery"
    if state == "rejected":
        return "own-fix"
    if state == "needs-user" and _rejected_this_round(m):
        return "extra-check"
    raise HandoffError(f"cannot deliver in state {state!r} (expected 'orders-done', 'rejected', or 'needs-user' after "
                       "a rejection of this round)")


# ---- What has to hold ------------------------------------------------------------------------------


def question_waits(repo: Path) -> bool:
    """Whether a question of Engineering's waits for the user; `answer` writes the file anew."""
    answers = read_own(handoff_dir(repo) / ANSWERS_FILE) or b""
    return answers.decode("utf-8", "replace").lstrip().startswith(ASK_USER)


def _broken(repo: Path, m: Mapping[str, Any]) -> List[str]:
    """What holds for every case: a committed tree, locked files as they were, an app and the code rules."""
    reasons = ["the repository has uncommitted changes"] if git_changed(repo) else []
    baseline = m.get("baseline")
    reasons += check_tamper(repo, baseline if isinstance(baseline, dict) else {})
    try:
        validate_app(handoff_dir(repo) / APP_FILE)
    except HandoffError as exc:
        reasons.append(str(exc))
    exceptions = m.get("quality_exceptions", ())
    return reasons + ratchets.check_ratchets(repo, ratchets.quality_base(m), exceptions).violations


def _commits_after(repo: Path, head: str, *only: str) -> int:
    """How many commits HEAD has that `head` has not; 0 when git cannot say."""
    counted = run_git(repo, "rev-list", "--count", *only, f"{head}..HEAD", "--")
    return int(counted.stdout) if head and counted.returncode == 0 else 0


def _last_order_end(repo: Path, m: Mapping[str, Any]) -> Optional[float]:
    """When the round's last work order attempt ended, as runs.jsonl has it."""
    wanted = ("contractor", f"{m['id']}:order:{m['round']}")
    ends = [run["end"] for run in readings.lines(repo / ".factory" / "runs.jsonl")
            if (run.get("role"), run.get("key")) == wanted and readings.is_number(run.get("end"))]
    return max(ends, default=None)


def _stale(repo: Path, m: Mapping[str, Any]) -> List[str]:
    """The delivery note and the check report have to be of this milestone, written after its last work order."""
    end = _last_order_end(repo, m)
    if end is None:
        return ["runs.jsonl has no contractor line of this round, so the delivery cannot be dated"]
    reasons = []
    for name in (DELIVERY_FILE, CHECK_FILE):
        path = handoff_dir(repo) / name
        text = read_own(path)
        if text is None:
            reasons.append(f"missing .handoff/{name}")
            continue
        if path.stat().st_mtime <= end:
            reasons.append(f".handoff/{name} is older than the last work order of this round")
        if name == DELIVERY_FILE and not re.search(rf"\b{m['id']}\b", text.decode("utf-8", "replace")):
            reasons.append(f".handoff/{name} does not name {m['id']}")
    return reasons


def _unfinished(repo: Path, m: Mapping[str, Any]) -> List[str]:
    """Why a cut-off delivery does not count as finished."""
    orders = m.get("orders") or {}
    if not (orders.get("closed") and orders.get("round") == m["round"]):
        return ["no batch of work orders of this round is closed"]
    reasons = _stale(repo, m)
    if not _commits_after(repo, orders.get("head", ""), *KIT_COMMITS):
        reasons.append("no commit of Engineering's own since the last batch of work orders was opened")
    return reasons


def _no_fix(repo: Path, m: Mapping[str, Any]) -> List[str]:
    """A fix or another check is of new commits: the judged ones would only be judged again."""
    last = m.get("last_verify")
    if less_agy.to_fix(m):
        judged = m["claude_reviews"][-1]["head"]
    else:
        judged = str(last.get("head") or "") if isinstance(last, dict) else ""
    if _commits_after(repo, judged):
        return []
    return [f"no commit since the judged one ({judged[:7]})" if judged else "no judged commit is on record"]


def _unsure_of_data(repo: Path, saved: str) -> List[str]:
    """Without the user's word: the fix is said not to touch saved data, and Engineering calls nothing critical."""
    reasons = [] if saved else [
        "say what the fix does to saved data (--saved-data no, or --saved-data-checked with what a fresh helper "
        "found), or ask the user and give --on-word"]
    found = [(name, value.strip(MARKS)) for name in CRITICAL_DOCS
             for value in CRITICAL_RE.findall((read_own(repo / name) or b"").decode("utf-8", "replace"))]
    if not found:
        reasons.append(f"no Critical: line in {' or '.join(CRITICAL_DOCS)}; ask the user, then give --on-word")
    return reasons + [f"{name} says Critical: {value}; ask the user, then give --on-word"
                      for name, value in found if value.lower() != "no"]


def _code_rules_only(m: Mapping[str, Any]) -> bool:
    """Whether the last verify of this round failed on the code rules and on nothing else."""
    last = m.get("last_verify")
    if not isinstance(last, dict) or (last.get("milestone"), last.get("round")) != (m["id"], m["round"]):
        return False
    faults = any(last.get(key) for key in ("tamper", "package_issues", "app_error", "dirty"))
    passed = all((last.get(key) or {}).get("ok") for key in ("suite", "scenarios"))
    return passed and not faults and (last.get("ratchets") or {}).get("ok") is False


def _no_extra_check(repo: Path, m: Mapping[str, Any]) -> List[str]:
    reasons = [f"a question waits for the user (.handoff/{ANSWERS_FILE}); ask them, then use `answer`"
               ] if question_waits(repo) else []
    if len(m.get("extra_checks") or []) >= MAX_EXTRA_CHECKS:
        reasons.append(f"{m['id']} has had its extra check; ask the user, then give --on-word")
    if not _code_rules_only(m):
        reasons.append("the last verify of this round did not fail on the code rules alone; ask the user, then give "
                       "--on-word")
    return reasons


def against(repo: Path, m: Mapping[str, Any], action: str, saved: str, word: str) -> List[str]:
    """Every reason not to deliver, of this case and of all; empty when there is none. Nothing is written. The switch is
    the caller's to check."""
    reasons = _broken(repo, m)
    if action == "finish-delivery":
        return reasons + _unfinished(repo, m)
    reasons += _no_fix(repo, m)
    if not word.strip():
        reasons += _unsure_of_data(repo, saved)
        reasons += _no_extra_check(repo, m) if action == "extra-check" else []
    return reasons


# ---- The command -----------------------------------------------------------------------------------


def _saved_data(a: argparse.Namespace) -> str:
    """"no", what the fresh helper said, or "" when neither was given."""
    if a.saved_data_checked is None:
        return a.saved_data or ""
    text = a.saved_data_checked.strip()
    if len(text.splitlines()) != 1 or len(text) > autonomy.MAX_TEXT:
        raise HandoffError(f"--saved-data-checked needs one non-empty line of at most {autonomy.MAX_TEXT} characters")
    return text


def _record(repo: Path, m: dict, action: str) -> None:
    """What the delivery settles, written with the new state: the findings owed, and an extra check given."""
    if less_agy.to_fix(m):
        m["claude_reviews"][-1]["fix"] = "done"
    if action == "extra-check":
        given = {"round": m["round"], "head": git_head(repo), "t": time.time()}
        m["extra_checks"] = [*(m.get("extra_checks") or []), given]


def cmd_deliver(a: argparse.Namespace) -> int:
    repo = free_repo(a.repo)
    autonomy.permit(repo, "deliver", a.on_word)
    saved = _saved_data(a)
    store = MilestoneStore(repo)
    m = store.current()
    if m is None:
        raise HandoffError("all milestones are already accepted")
    action = _route(m)
    reasons = against(repo, m, action, saved, a.on_word)
    if reasons:
        raise HandoffError("\n".join(reasons))
    _record(repo, m, action)
    autonomy.did(repo, m, action, a.on_word, **({"saved_data": saved} if saved else {}))  # first: no step without a line
    store.mark_state("delivered")
    print(f"{m['id']} round {m['round']}: delivered ({action}); start the run again to have it checked")
    return 0


def add_parsers(sub: Any) -> None:
    """`deliver`, on the subparsers of factory_tool.py."""
    out = sub.add_parser("deliver")
    out.add_argument("repo")
    data = out.add_mutually_exclusive_group()
    data.add_argument("--saved-data", choices=("no",), help="the fix changes no saved data")
    data.add_argument("--saved-data-checked", metavar="TEXT", help="what a fresh helper found about saved data")
    out.add_argument("--on-word", default="", help="what the user said, to deliver without the switch or a condition")
    out.set_defaults(fn=cmd_deliver)
