"""AGY's jobs in one table: which state starts a session, whether it goes on with the milestone's conversation, and
what it is told. The first row of JOBS that fits wins, so a new job is one row there.

The check and join of a batch of work orders starts a new conversation, so that the long one of the design is not paid
for again. Its report for the Client is copied to <repo>.logs/agy-checks/, which Engineering cannot reach.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional, Tuple

import less_agy
import work_orders
from handoff import (
    ANSWERS_FILE,
    BRIEF_FILE,
    CHARTER_PATH,
    HANDOFF_DIR,
    MAP_PATH,
    QUESTIONS_FILE,
    RESEARCH_BRIEF_FILE,
    RESEARCH_FILE,
    SPEC_PATH,
    VERDICT_FILE,
    atomic_write_text,
    handoff_dir,
    read_own,
)
from launchd_common import logs_dir

CHECK_FILE, MAX_CHECK = "check-report.md", 20_000  # in .handoff/; characters kept
UTF8_MAX_BYTES = 4  # of one character: enough bytes are read to keep MAX_CHECK characters
COMMAND_LIMITS = (
    " Give every command you run its own time limit, background commands included, and never wait on one "
    "without a limit: a silent hang uses up this whole step."
)
BLOCKED = (
    f" If blocked by ambiguous or contradictory requirements, write concrete options to "
    f"{HANDOFF_DIR}/{QUESTIONS_FILE} and mark needs-clarification instead of guessing."
)
OFFERED = (" A contractor is offered: it builds first, so order every piece you can describe with a proof, and it can "
           f"check your design before you build: see {HANDOFF_DIR}/{work_orders.CONTRACTOR_FILE}.")
OWN_LOOK = "Check every change and finding yourself before you rely on it"  # of a batch that nobody reviewed
REVIEWED = (f"An independent review of these commits is in {HANDOFF_DIR}/{less_agy.REVIEW_FILE}: check its findings, "
            "fix the real ones, launch no batch auditor for these commits; a security audit that is due stays yours. "
            "Read a change yourself only where a finding or your own work needs it")


@dataclass(frozen=True)
class Told:
    """What a prompt may mention."""

    has_answers: bool = False
    offered: bool = False
    reviewed: bool = False  # .handoff/ holds a review of the commits of this batch
    fresh: bool = False  # the answer to a design check starts a new conversation


@dataclass(frozen=True)
class Job:
    name: str  # `job` in runs.jsonl
    states: Tuple[str, ...]  # milestone states that start it
    fresh: bool  # True: never passes --conversation
    prompt: Callable[[Path, Mapping[str, object], Told], str]
    when: Callable[[Mapping[str, object]], bool] = lambda m: True


def _research_prompt(repo: Path, m: Mapping[str, object], told: Told) -> str:
    return (
        f"Research milestone {m['id']} in {repo}. "
        f"Read {HANDOFF_DIR}/{RESEARCH_BRIEF_FILE}, {CHARTER_PATH}, and {MAP_PATH} (if present). "
        "Do NOT edit product code or contract docs. You own all research methods and sources. "
        f"Write verified findings to {HANDOFF_DIR}/{RESEARCH_FILE} and mark research-done, "
        f"or write concrete options to {HANDOFF_DIR}/{QUESTIONS_FILE} and mark needs-clarification if blocked."
        f"{COMMAND_LIMITS}"
    )


def _engineering_prompt(repo: Path, m: Mapping[str, object], told: Told) -> str:
    ans = f" Also read {HANDOFF_DIR}/{ANSWERS_FILE}." if told.has_answers else ""
    contractor_note = OFFERED if told.offered else ""
    if m["state"] == "rejected":
        return (
            f"Remediate milestone {m['id']} (round {m['round']}) in {repo}. "
            f"Read {HANDOFF_DIR}/{BRIEF_FILE} and {HANDOFF_DIR}/{VERDICT_FILE}.{ans} "
            "You own all engineering decisions. Fix root causes cleanly, keep protected files untouched, "
            f"commit your changes, and mark delivered.{BLOCKED}{contractor_note}{COMMAND_LIMITS}"
        )
    return (
        f"Deliver milestone {m['id']} in {repo}. "
        f"Read {HANDOFF_DIR}/{BRIEF_FILE}, {CHARTER_PATH}, and {SPEC_PATH}.{ans} "
        f"Work on branch factory/{m['id']}. You own all engineering decisions. "
        f"Write {HANDOFF_DIR}/app.json and {HANDOFF_DIR}/delivery.md, commit cleanly, and mark delivered."
        f"{BLOCKED}{contractor_note}{COMMAND_LIMITS}"
    )


def _orders_done_prompt(repo: Path, m: Mapping[str, object], told: Told) -> str:
    ans = f" Also read {HANDOFF_DIR}/{ANSWERS_FILE}." if told.has_answers else ""
    verdict = f" {HANDOFF_DIR}/{VERDICT_FILE}," if int(m["round"]) > 1 else ""
    more = ", more work orders included" if told.offered else ""
    new = (f" You start fresh, so everything you need is in files: also read docs/architecture.md and "
           f"{HANDOFF_DIR}/{work_orders.DESIGN_FILE} (if present).") if told.fresh else ""
    return (
        f"Go on with milestone {m['id']} (round {m['round']}) in {repo}: your work orders are back. "
        f"Read {HANDOFF_DIR}/{work_orders.ORDERS_DIR}/{work_orders.RESULTS_FILE}, {HANDOFF_DIR}/{BRIEF_FILE},{verdict} "
        f"{CHARTER_PATH}, and {SPEC_PATH}.{ans}{new} "
        f"Work on branch factory/{m['id']}. You own all engineering decisions. "
        "Check every change and finding yourself before you rely on it, do what came back undone; if the batch held "
        f"only a design check, weigh the answer and go on with the milestone{more}, and do not "
        "deliver yet; deliver only when every requirement of the milestone is built. "
        f"Then write {HANDOFF_DIR}/app.json and {HANDOFF_DIR}/delivery.md, commit cleanly, and mark delivered."
        f"{BLOCKED}{OFFERED if told.offered else ''}{COMMAND_LIMITS}"
    )


def _check_prompt(repo: Path, m: Mapping[str, object], told: Told) -> str:
    ans = f" Also read {HANDOFF_DIR}/{ANSWERS_FILE}." if told.has_answers else ""
    verdict = f" {HANDOFF_DIR}/{VERDICT_FILE}," if int(m["round"]) > 1 else ""
    more = ", more work orders included," if told.offered else ""
    orders = f"{HANDOFF_DIR}/{work_orders.ORDERS_DIR}"
    return (
        f"Check and join milestone {m['id']} (round {m['round']}) in {repo}: its work orders are back. "
        "You start fresh, so everything you need is in files. "
        f"Read {orders}/{work_orders.RESULTS_FILE}, {orders}/decisions.md (if present), {HANDOFF_DIR}/{BRIEF_FILE},"
        f"{verdict} docs/architecture.md (if present), {CHARTER_PATH}, and {SPEC_PATH}.{ans} "
        f"Work on branch factory/{m['id']} and do not design again. You own all engineering decisions. "
        f"{REVIEWED if told.reviewed else OWN_LOOK} and do the pieces that came back to you. "
        f"If pieces are still to be built, go on with them{more} and do not deliver yet; deliver only when every "
        "requirement of the milestone is built. "
        f"Then write {HANDOFF_DIR}/app.json and {HANDOFF_DIR}/delivery.md, commit cleanly, and mark delivered. "
        f"Whatever state you end in, first write {HANDOFF_DIR}/{CHECK_FILE} for the Client, at most 40 lines: what you "
        "checked and in which commits, what you changed, what is still open, who reviewed what."
        f"{BLOCKED}{OFFERED if told.offered else ''}{COMMAND_LIMITS}"
    )


def _review_fixes_prompt(repo: Path, m: Mapping[str, object], told: Told) -> str:
    ans = f" Also read {HANDOFF_DIR}/{ANSWERS_FILE}." if told.has_answers else ""
    return (
        f"Fix the findings of the final review of milestone {m['id']} (round {m['round']}) in {repo}. "
        "You start fresh, so everything you need is in files. "
        f"Read {HANDOFF_DIR}/{less_agy.REVIEW_FILE}, {HANDOFF_DIR}/{BRIEF_FILE}, docs/architecture.md (if present), "
        f"and {SPEC_PATH}.{ans} "
        f"Work on branch factory/{m['id']} and do not design again. You own all engineering decisions. "
        "Check each finding in the code and fix every real must-fix one yourself, with a test. "
        f"Then commit cleanly, update {HANDOFF_DIR}/delivery.md, and mark delivered."
        f"{BLOCKED}{COMMAND_LIMITS}"
    )


def _only_design(m: Mapping[str, object]) -> bool:
    items = (m.get("orders") or {}).get("items") or []
    return bool(items) and all(item.get("kind") == "design" for item in items)


JOBS: Tuple[Job, ...] = (
    Job("research", ("research",), False, _research_prompt),
    # before design: after a question AGY asked while fixing, ready-for-engineering still owes the findings
    Job("review-fixes", ("orders-done", "ready-for-engineering"), True, _review_fixes_prompt, less_agy.to_fix),
    Job("design", ("ready-for-engineering", "ready-for-shop"), False, _engineering_prompt),
    Job("design-answer", ("orders-done",), False, _orders_done_prompt, _only_design),
    Job("check", ("orders-done",), True, _check_prompt),
    Job("remediate", ("rejected",), False, _engineering_prompt),
)


def job_for(m: Mapping[str, object]) -> Optional[Job]:
    return next((job for job in JOBS if m["state"] in job.states and job.when(m)), None)


def conversation(job: Job, m: Mapping[str, object], fresh_design: bool = False) -> str:
    """The conversation the session goes on with, or "" for a new one."""
    new = job.fresh or (fresh_design and job.name == "design-answer")
    return "" if new else str(m.get("engineering_conversation_id") or "")


def before(repo: Path, job: Job) -> None:
    """A check starts with no report: one that is there afterwards is its own."""
    if job.name == "check":
        with suppress(OSError):  # none there, or not a file: then nothing is read from it either
            (handoff_dir(repo) / CHECK_FILE).unlink()


def after(repo: Path, m: Mapping[str, object], job: Job) -> Optional[Tuple[str, str]]:
    """Keep a copy of a check's report and return the notice about it: no word of AGY goes into the notice."""
    if job.name != "check":
        return None
    raw = read_own(handoff_dir(repo) / CHECK_FILE, limit=MAX_CHECK * UTF8_MAX_BYTES)
    text = (raw or b"").decode("utf-8", errors="replace")[:MAX_CHECK]
    if not text.strip():
        return "agy-check", f"{m['id']}: the check left no report"
    batch = (m.get("orders") or {}).get("batch", 0)
    atomic_write_text(logs_dir(Path(repo).resolve()) / "agy-checks" / f"{m['id']}-r{m['round']}-b{batch}.md", text)
    return "agy-check", f"{m['id']}: the check is in {HANDOFF_DIR}/{CHECK_FILE}"
