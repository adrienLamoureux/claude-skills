"""What an order's proof is used for besides passing: whether its tests are written yet, the run before the work, the
reading of a `test-first` proof and the breaks on purpose after the commit. When each happens is contractor.py's.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import json
import posixpath
import shlex
import subprocess
import sys
from pathlib import Path
from typing import AbstractSet, List, Sequence

import contractor_box as box
import handoff
import order_sessions
import proof_breaks
import proof_report
import proof_run
import work_orders
from order_sessions import Attempt, Ctx

CODE_KINDS = ("build", "fix")  # their proof is run before the work, and their new code is broken after it
FIRST_RUN_S, MAX_FAILING = 120, 12  # of the run before the work, and the failing tests it tells
BEFORE_WORK = "## The proof before your work\nAn error that is not a failed expectation can mean that the test itself is wrong."


def checked(order: work_orders.Order) -> str:
    """The runner whose output can be read, for the kinds that write code; "" otherwise."""
    return proof_report.runner(order.proof) if order.kind in CODE_KINDS else ""


def _promised(path: Path) -> List[str]:
    """What a `test-first` order file says it may write, refused or not: [] for another kind, or when that cannot be
    read safely."""
    raw = handoff.read_own(path, limit=work_orders.MAX_FILE_BYTES + 1)  # None for a link or what is no regular file
    try:
        data = json.loads((raw or b"").decode("utf-8"))
        allow = data["allow"] if data["kind"] == "test-first" else []
    except (ValueError, KeyError, TypeError, RecursionError):
        return []
    return [entry for entry in allow if isinstance(entry, str)] if isinstance(allow, list) else []


def _files(word: str) -> List[str]:
    """The files a word of a proof can be: itself, and for a dotted module each prefix of it."""
    parts = [] if "/" in word else word.split(".")
    return [word, *("/".join(parts[:length]) + ".py" for length in range(1, len(parts) + 1))]


def _test_in_git(word: str, folders: Sequence[str], tracked: AbstractSet[str]) -> bool:
    """Whether the word names a test that git has, by itself or below a folder that the proof names."""
    paths = (posixpath.normpath(posixpath.join(folder, word)) for folder in ("", *folders))
    return any(file in tracked and handoff.is_test_path(file) for path in paths for file in _files(path))


def _slashed(words: Sequence[str]) -> List[str]:
    """The words, and each one without a slash also as the path of a module."""
    return [*words, *(w.replace(".", "/") for w in words if "/" not in w)]


def _may_be_missing(words: List[str], tracked: AbstractSet[str]) -> List[str]:
    """The words of a proof that can name a file still to write. Once one names a test that git has, only a word that
    is itself the name of another test can."""
    old = {w for w in words if _test_in_git(w, words, tracked)}
    if not old:
        return words
    return [w for w in words if w not in old and any(map(handoff.is_test_path, _files(w)))]


def names_allowed(proof: str, allow: Sequence[str], tracked: AbstractSet[str] = frozenset()) -> bool:
    """Whether the proof names a file that these `allow` entries cover and git may not have, also as a module or below
    a folder it names."""
    words = [w.split("::")[0] for w in shlex.split(proof)]
    files = _may_be_missing(words, tracked)
    if proof_report.named(shlex.join(files), allow):
        return True
    folders, files = _slashed(words), _slashed(files)
    joined = [posixpath.join(folder, w) for folder in folders for w in files]  # as with `vitest run --root web`
    return any(work_orders.allowed(w, allow) for w in [*files, *joined])


def unwritten(ctx: Ctx, m: dict, order: work_orders.Order) -> bool:
    """Whether a `build` or `fix` proof names a file that a `test-first` order of this batch has still to write."""
    if order.kind not in CODE_KINDS:
        return False
    folder = handoff.handoff_dir(ctx.repo) / work_orders.ORDERS_DIR  # no link: `order` was just read there
    done = {f"{i['id']}.json" for i in m["orders"]["items"] if i["status"] == "done"}
    # The files, not read_orders(): it drops a refused order, whose tests are not written either.
    allow = [entry for path in folder.glob("*.json") if path.name not in done for entry in _promised(path)]
    tracked = set(box.git_text(ctx.repo, "ls-files", "-z").split("\0"))
    return names_allowed(order.proof, allow, tracked)


def first_run(a: Attempt) -> List[str]:
    """Run the proof before the first attempt: what the prompt says of the tests that fail. An error of ours skips it."""
    if a.item["attempts"] != 1 or not checked(a.order):
        return []
    try:
        found = proof_run.report(a.here, a.ctx.repo, a.ctx.sroot, {}, a.order.proof, FIRST_RUN_S)
    except (handoff.HandoffError, OSError, ValueError, subprocess.SubprocessError):
        return []
    if a.ctx.stop():  # it may have ended the run, which then says nothing
        return []
    a.item["before"] = "passed" if found.ok else "failed"
    order_sessions.save(a.ctx)
    failing = "\n".join(f"{f.test}: {f.error}" for f in found.failures[:MAX_FAILING])
    return [f"{BEFORE_WORK}\n\n{work_orders.quoted(failing)}"] if failing else []


def unfit_tests(ctx: Ctx, here: box.Box, changes: box.Changes, proof: str) -> List[str]:
    """Why the new tests of a `test-first` order do not fail as tests of missing code must; [] when they do."""
    return proof_report.unfit(proof_run.report(here, ctx.repo, ctx.sroot, changes, proof))


def break_code(a: Attempt, changes: box.Changes) -> str:
    """After the commit, break the new code on purpose: the places where the proof still passes, "" for none. Nothing
    in here may change that the order is done."""
    if not checked(a.order):
        return ""
    ctx = a.ctx

    def unnoticed(broken: proof_breaks.Break) -> bool:
        change = {broken.path: (broken.text.encode(), changes[broken.path][1])}
        return proof_run.report(a.here, ctx.repo, ctx.sroot, change, a.order.proof, proof_breaks.BREAK_TIMEOUT_S).ok

    try:
        found = []
        for path, (data, _) in sorted(changes.items()):
            old = box.git_text(ctx.repo, "show", f"{a.head}:{path}") if path in a.before else ""
            found += proof_breaks.places(path, old, data.decode("utf-8", "replace"))
        tried, missed = proof_breaks.look(unnoticed, ctx.stop, proof_breaks.spread(found))
    except Exception as exc:  # the commit is made: whatever fails here, the order stays done
        print(f"factory: the new code was not broken on purpose ({type(exc).__name__})", file=sys.stderr)
        return ""
    if tried:
        a.item["breaks"] = [tried, len(missed)]
    return "\n".join(f"{b.path}:{b.line}: {b.was} " + (f"became {b.now}" if b.now else "removed") for b in missed)
