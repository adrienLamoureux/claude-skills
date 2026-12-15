"""Script gates and product-repo git (frozen contract C8).

A gate is three free checks run after a build step: every changed path is
owned, the change is small enough, and the ticket's test command passes. A
passing gate is committed in the product repo with a trailer, so the ticket
state can be rebuilt from git. Standard library only; every git call runs with
`cwd` set to the repo it was given.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_gates.py
"""
from __future__ import annotations

import fnmatch
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TRAILER = "Factory-Ticket"
GIT_ID = ["-c", "user.name=factory-kit", "-c", "user.email=factory-kit@localhost.invalid",
          "-c", "commit.gpgsign=false"]
MAX_LINES = 40  # lines kept in GateResult.lines
TEST_TAIL = 30  # test output lines kept after the exit line
_GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX")


class GateError(Exception):
    """git is missing, the path is not a repo, or a git command failed."""


@dataclass
class GateResult:
    ok: bool
    lines: list[str]
    changed: list[str]
    size: int


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}


def _run(repo: Path, args: tuple[str, ...]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd=repo, env=_env(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, errors="surrogateescape")
    except FileNotFoundError as exc:
        raise GateError(f"git could not run in {repo}: {exc}") from exc
    except NotADirectoryError as exc:
        raise GateError(f"not a directory: {repo}") from exc


def git(repo: Path, *args: str) -> str:
    """Return stdout of `git <args>` run in repo; GateError on a nonzero exit."""
    proc = _run(Path(repo), args)
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip().splitlines()
        raise GateError(f"git {' '.join(args[:3])} failed ({proc.returncode}): "
                        f"{msg[-1] if msg else ''}")
    return proc.stdout


def toplevel(path: Path) -> Path | None:
    """The git toplevel that holds path, or None when path is not in a repo."""
    path = Path(path)
    if not path.is_dir():
        return None
    proc = _run(path, ("rev-parse", "--show-toplevel"))
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return Path(proc.stdout.strip()).resolve()


def _status(repo: Path) -> list[tuple[str, str]]:
    """(XY, path) per entry of `status --porcelain=v1 -z`; a rename source is skipped."""
    out = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    fields = out.split("\0")
    entries: list[tuple[str, str]] = []
    i = 0
    while i < len(fields):
        field = fields[i]
        i += 1
        if len(field) < 4:
            continue
        xy, path = field[:2], field[3:]
        if "R" in xy or "C" in xy:
            i += 1  # the source path field
        entries.append((xy, path))
    return entries


def changed(repo: Path) -> list[str]:
    """Changed paths (tracked edits and untracked files, not ignored ones), sorted."""
    return sorted({path for _, path in _status(Path(repo))})


def _file_lines(path: Path) -> int:
    try:
        data = path.read_bytes()
    except OSError:
        return 0
    if b"\0" in data:
        return 1
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def size(repo: Path) -> int:
    """Added plus deleted lines against HEAD, plus the line counts of untracked files."""
    repo = Path(repo)
    total = 0
    for line in git(repo, "diff", "--numstat", "HEAD").splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        if parts[0] == "-" or parts[1] == "-":
            total += 1  # binary
        else:
            total += int(parts[0]) + int(parts[1])
    for xy, path in _status(repo):
        if xy == "??":
            total += _file_lines(repo / path)
    return total


def run_gate(repo: Path, owns: list[str], test: str, max_lines: int,
             timeout_s: float) -> GateResult:
    """Run the three checks (owned paths, size, test). ok only if all pass."""
    repo = Path(repo)
    paths = changed(repo)
    n = size(repo)
    lines: list[str] = []
    for path in paths:
        if not any(fnmatch.fnmatchcase(path, glob) for glob in owns):
            lines.append(f"owned paths: {path} is outside {', '.join(owns)}")
    if n > max_lines:
        lines.append(f"size: {n} changed lines > {max_lines}")
    lines.extend(_run_test(repo, test, timeout_s))
    lines = lines[:MAX_LINES]
    return GateResult(ok=not lines, lines=lines, changed=paths, size=n)


def discard_outside(repo: Path, owns: list[str]) -> list[str]:
    """Restore tracked paths outside owns to HEAD and delete untracked ones; return them, sorted.

    Run after a passing gate so files the test wrote never reach the commit. Ignored files stay.
    """
    repo = Path(repo)
    tracked = [p for p in git(repo, "diff", "--name-only", "--no-renames", "-z", "HEAD").split("\0")
               if p]
    untracked = [p for p in git(repo, "ls-files", "--others", "--exclude-standard", "-z")
                 .split("\0") if p]
    discarded: set[str] = set()
    for path in tracked:
        if any(fnmatch.fnmatchcase(path, glob) for glob in owns):
            continue
        if _run(repo, ("cat-file", "-e", f"HEAD:{path}")).returncode == 0:
            git(repo, "checkout", "-q", "HEAD", "--", path)
        else:  # staged as new: not in HEAD
            git(repo, "rm", "-q", "-f", "--cached", "--", path)
            _unlink(repo, path)
        discarded.add(path)
    for path in untracked:
        if not any(fnmatch.fnmatchcase(path, glob) for glob in owns):
            _unlink(repo, path)
            discarded.add(path)
    return sorted(discarded)


def _unlink(repo: Path, rel: str) -> None:
    """Delete repo/rel, then any parent directory left empty (never the repo itself)."""
    target = repo / rel
    try:
        if target.is_dir() and not target.is_symlink():  # e.g. an untracked nested git repo
            shutil.rmtree(target)
        else:
            target.unlink()
    except FileNotFoundError:
        pass
    parent = target.parent
    while parent != repo and repo in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _run_test(repo: Path, test: str, timeout_s: float) -> list[str]:
    try:
        argv = shlex.split(test)
    except ValueError as exc:
        return [f"test: `{test}` is not a valid command: {exc}"]
    if not argv:
        return ["test: no test command"]
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run(argv, cwd=repo, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace",
                              timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return [f"test: `{test}` timed out after {timeout_s:g} s"]
    except OSError as exc:
        return [f"test: `{test}` could not start: {exc}"]
    if proc.returncode == 0:
        return []
    tail = (proc.stdout or "").splitlines()[-TEST_TAIL:]
    return [f"test: `{test}` exited {proc.returncode}", *tail]


def commit(repo: Path, tid: str, title: str) -> str:
    """Commit everything with the ticket trailer (an empty commit is allowed); return the sha."""
    repo = Path(repo)
    git(repo, "add", "-A")
    git(repo, *GIT_ID, "commit", "-q", "--allow-empty", "--no-verify",
        "-m", f"{tid}: {title}", "-m", f"{TRAILER}: {tid}")
    return git(repo, "rev-parse", "HEAD").strip()


def done_ids(repo: Path) -> dict[str, str]:
    """Ticket id -> sha of its newest commit carrying the trailer."""
    repo = Path(repo)
    if _run(repo, ("rev-parse", "--verify", "-q", "HEAD")).returncode != 0:
        return {}
    out = git(repo, "log", "--format=%x01%H%x02%B")
    pattern = re.compile(rf"^{TRAILER}: (\S+)\s*$")
    found: dict[str, str] = {}
    for record in out.split("\x01"):
        if "\x02" not in record:
            continue
        sha, message = record.split("\x02", 1)
        last_block = message.strip().split("\n\n")[-1]
        for line in last_block.splitlines():
            m = pattern.match(line)
            if m:
                found.setdefault(m.group(1), sha.strip())
    return found


def quarantine(repo: Path, dest: Path) -> list[str]:
    """Keep a copy of the changed files in dest, then reset the tree to HEAD."""
    repo, dest = Path(repo), Path(dest)
    paths = changed(repo)
    for rel in paths:
        src = repo / rel
        if src.is_file() or src.is_symlink():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target, follow_symlinks=False)
    git(repo, "reset", "-q", "--hard", "HEAD")
    clean = ["clean", "-fdq"]
    try:  # a dest inside the repo must survive the clean
        clean += ["-e", "/" + dest.resolve().relative_to(repo.resolve()).as_posix()]
    except ValueError:
        pass
    git(repo, *clean)
    return paths
