"""npm lock and install pre-step, run by the dispatcher itself (no agent runs it).

`lock` refreshes package-lock.json after the planner changed package.json (scripts
are not run). `install` runs `npm ci` once per lockfile hash and stamps it.
Both return [] when done or not needed, else report lines.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gates  # noqa: E402

LOCKFILE = "package-lock.json"
STAMP = "node_modules/.factory-lock.sha256"
TAIL_LINES = 20


def npm_binary() -> str | None:
    return os.environ.get("FACTORY_NPM") or shutil.which("npm")


def _digest(repo: Path) -> str:
    return hashlib.sha256((repo / LOCKFILE).read_bytes()).hexdigest()


def needs_install(repo: Path) -> bool:
    repo = Path(repo)
    if not (repo / LOCKFILE).is_file():
        return False
    if not (repo / "node_modules").is_dir():
        return True
    try:
        return (repo / STAMP).read_text().strip() != _digest(repo)
    except OSError:
        return True


def _run(repo: Path, label: str, args: list[str], timeout_s: float) -> list[str]:
    npm = npm_binary()
    if not npm:
        return [f"{label}: npm not found"]
    cmd = [npm, *args]
    shown = "npm " + args[0]
    try:
        proc = subprocess.run(cmd, cwd=repo, capture_output=True, text=True,
                              timeout=timeout_s, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        err = exc.stderr or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        tail = (out + err).splitlines()[-TAIL_LINES:]
        return [f"{label}: `{shown}` timed out after {timeout_s:g} s", *tail]
    except OSError as exc:
        return [f"{label}: npm not found ({exc})"]
    if proc.returncode == 0:
        return []
    tail = (proc.stdout + proc.stderr).splitlines()[-TAIL_LINES:]
    return [f"{label}: `{shown}` exited {proc.returncode}", *tail]


def install(repo: Path, timeout_s: float, *, allow_scripts: bool = False) -> list[str]:
    repo = Path(repo)
    if not needs_install(repo):
        return []
    args = ["ci", "--no-audit", "--no-fund"]
    if not allow_scripts:
        args.insert(1, "--ignore-scripts")
    lines = _run(repo, "install", args, timeout_s)
    if lines:
        return lines
    stamp = repo / STAMP
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(_digest(repo) + "\n")
    return []


def lock(repo: Path, timeout_s: float) -> list[str]:
    repo = Path(repo)
    if not (repo / "package.json").is_file():
        return []
    if (repo / LOCKFILE).is_file() and "package.json" not in gates.changed(repo):
        return []
    return _run(repo, "lock", ["install", "--package-lock-only", "--ignore-scripts",
                               "--no-audit", "--no-fund"], timeout_s)
