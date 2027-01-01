"""One session of Claude Code on hidden checks, kept only when the checks still load and still parse.

Every folder the session may write is copied first; when that fails, no session starts. A result that is not kept, an
exception and `recover` after a kill put the copies back. All of it is in <repo>.logs/checks/<mid>/, which neither
Engineering nor a work order can open: <kind>-before/ while it runs, <kind>-was/ (the way back) afterwards when
something changed, and <kind>-answer.md. A later session of the same kind never replaces a folder that <kind>-was/
holds. A `-before` folder is always whole: it appears and goes by a rename. No retry and no progress file: the caller
decides.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import shlex
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence, Set, Tuple

import check_files
import contractor_box as box
import handoff
import order_sessions
from verify_run import SCRIPT_SUFFIXES, load_manifest

Ask = Callable[[str, Path, Sequence[Path], Sequence[Path]], Tuple[bool, str, dict]]  # (prompt, cwd, write, read)
ROLE = "check-tester"
BEFORE, WAS, ANSWER, PART = "-before", "-was", "-answer.md", ".part"
# With the two of check_files.accepted, the only words of `problem`: none of a check, an answer or an exception.
SESSION_FAILED = "the session failed"
UNPARSED = "a script cannot be read"
UNSCRIPTED = "a scenario no longer runs a script"
UNCOPIED = "the checks could not be copied"


@dataclass(frozen=True)
class Job:
    kind: str                      # "check-trial" | "check-twice"
    prompt: str
    folders: Mapping[str, Path]    # {milestone id: folder of its checks}: the only places it may write; cwd is the first
    read: Sequence[Path]
    message: str                   # for state.json, without text of a check


@dataclass(frozen=True)
class Result:
    answer: str = ""               # "" when no session ended well
    changed: int = 0               # check files that differ now; 0 when nothing was kept
    problem: str = ""              # why it failed or was not kept, in this module's fixed words
    stopped: bool = False          # a pause or a signal cut it; the checks are as they were


# ---- The copies -----------------------------------------------------------------------------------


def _drop(before: Path) -> None:
    """Remove a copy, and what an unfinished one left. Renamed first: what is half removed is never copied back."""
    part = before.with_name(before.name + PART)
    box.remove(part)
    if before.is_dir():
        before.rename(part)
        box.remove(part)


def _back_up(folders: Mapping[str, Path], before: Path) -> None:
    _drop(before)
    part = before.with_name(before.name + PART)
    for mid, folder in folders.items():
        check_files.copy(folder, part / mid)
    part.rename(before)


def _put_back(folders: Mapping[str, Path], before: Path) -> None:
    for mid, folder in folders.items():
        check_files.copy(before / mid, folder)


def _undo(folders: Mapping[str, Path], before: Path) -> None:
    """After an exception: the checks as they were. Nothing when the copy is gone, and so no longer needed."""
    if before.is_dir():
        _put_back(folders, before)
        _drop(before)


def recover(repo: Path, mid: str, sroot: Path) -> None:
    """Put back the checks of a session of milestone `mid` that was killed."""
    state = box.checks_root(repo) / mid
    for part in list(state.glob("*" + BEFORE + PART)):
        box.remove(part)
    for before in sorted(state.glob("*" + BEFORE)):
        _put_back({kept.name: sroot / kept.name for kept in before.iterdir()}, before)
        _drop(before)


# ---- The session ----------------------------------------------------------------------------------


def _scripted(folder: Path) -> Set[str]:
    """The ids of the scenarios whose run command names a script."""
    return {s.id for s in load_manifest(folder) if any(word.endswith(SCRIPT_SUFFIXES) for word in shlex.split(s.run))}


def _refusal(folders: Mapping[str, Path], before: Path) -> str:
    """Why what the session left may not be kept, or ""."""
    for mid, folder in folders.items():
        _, why = check_files.accepted(folder, before / mid)
        if why:
            return why
        if _scripted(before / mid) - _scripted(folder):
            return UNSCRIPTED
        if check_files.unparsed(folder):
            return UNPARSED
    return ""


def _changed(folders: Mapping[str, Path], before: Path) -> int:
    total = 0
    for mid, folder in folders.items():
        old, new = check_files.hashes(before / mid), check_files.hashes(folder)
        total += sum(old.get(name) != new.get(name) for name in {*old, *new})
    return total


def _judge(ctx: order_sessions.Ctx, job: Job, before: Path, ok: bool, answer: str) -> Result:
    """Keep what the session left, or put every folder back."""
    why = _refusal(job.folders, before) if ok else SESSION_FAILED
    answer = answer.encode("utf-8", "replace").decode("utf-8") if ok else ""
    if not why:
        return Result(answer=answer, changed=_changed(job.folders, before))
    _put_back(job.folders, before)
    if not ok and ctx.stop():
        return Result(stopped=True)
    return Result(answer=answer, problem=why)


def _keep_originals(before: Path, was: Path) -> None:
    """`before` goes into `was`. A folder `was` already has stays as it is: it is the older one."""
    if not was.is_dir():
        before.rename(was)
        return
    part = was.with_name(was.name + PART)
    box.remove(part)
    for kept in sorted(before.iterdir()):
        if not (was / kept.name).is_dir():
            check_files.copy(kept, part)  # copied, not moved: `before` stays whole for `recover`
            part.rename(was / kept.name)
    _drop(before)


def _settle(state: Path, kind: str, before: Path, result: Result) -> None:
    """Write the answer; the copy goes to `-was` only when something changed."""
    handoff.atomic_write_text(state / (kind + ANSWER), result.answer)
    if result.changed:
        _keep_originals(before, state / (kind + WAS))
    else:
        _drop(before)


def run(ctx: order_sessions.Ctx, m: Mapping[str, object], job: Job, ask: Ask) -> Result:
    """One session on the checks in `job.folders`. Whatever happens, they load and parse afterwards as before."""
    if ctx.stop():
        return Result(stopped=True)
    state = box.checks_root(ctx.repo) / str(m["id"])
    before = state / (job.kind + BEFORE)
    try:
        _back_up(job.folders, before)
    except (handoff.HandoffError, OSError):  # a check can leave a link in its folder: no copy, so no session
        return Result(problem=UNCOPIED)
    cfg = ctx.policy["checks"]
    step = {"key": f"{m['id']}:{job.kind}:{m['round']}", "ticket": m["id"], "role": ROLE, "model": cfg["model"],
            "effort": cfg["effort"], "attempt": 1}
    started = time.time()
    try:
        ctx.running(job.message, {**step, "kind": job.kind, "started": started})
        folders = list(job.folders.values())
        ok, answer, figures = ask(job.prompt, folders[0], folders, job.read)
        ctx.guard()
        result = _judge(ctx, job, before, ok, answer)
        _settle(state, job.kind, before, result)
    except BaseException:  # a signal too: only a kill leaves the checks to `recover`
        _undo(job.folders, before)
        raise
    outcome = "failed" if result.problem or result.stopped else "progressed"
    ctx.tell({**step, "backend": "claude", "start": started, "end": time.time(), "outcome": outcome, **figures}, None)
    return result
