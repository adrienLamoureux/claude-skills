"""The textkit fixture: a small product repo, its tickets and a reference solution.

Used by the dispatcher tests and the manual e2e. Standard library only.
Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_fixture.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

FIXTURE = HERE.parent / "fixtures" / "textkit"
GIT_ID = ["-c", "user.name=factory-kit", "-c", "user.email=factory-kit@localhost.invalid",
          "-c", "commit.gpgsign=false"]
NAMES = ("slug", "durations", "cells")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *GIT_ID, *args], cwd=repo, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def make_product(dest: Path) -> Path:
    """Copy the product into dest (which must not exist) as a git repo with one commit."""
    dest = Path(dest)
    if dest.exists():
        raise FileExistsError(str(dest))
    shutil.copytree(FIXTURE / "product", dest, ignore=shutil.ignore_patterns("__pycache__"))
    (dest / ".gitignore").write_text("__pycache__/\n.factory/\n")
    _git(dest, "init", "-q")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "--no-verify", "-m", "textkit product")
    return dest


def tickets_file() -> Path:
    return FIXTURE / "tickets.json"


def reference(name: str) -> str:
    if name not in NAMES:
        raise ValueError(f"unknown reference: {name}")
    return (FIXTURE / "reference" / "textkit" / f"{name}.py").read_text()
