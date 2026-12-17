"""The textkit fixture (a small product repo, its tickets and a reference solution) and the idea
fixture (a charter and the files each fake role writes, for the milestone tests).

Used by the dispatcher tests and the manual e2e. Standard library only.
Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_fixture.py
and python3 -I plugins/factory-kit/skills/dispatch/scripts/test_factory.py
"""
from __future__ import annotations

import json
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


# ---- the idea fixture: a charter for a word counter, and per milestone what each fake role writes
IDEA = HERE.parent / "fixtures" / "idea"
IDEA_PARTS = ("docs", "scenarios", "good", "weak")


def make_idea_product(dest: Path) -> Path:
    """Create the product repo from the idea charter (one commit); dest must be new or empty."""
    import init_product
    init_product.init_product(IDEA / "charter.md", Path(dest))
    return Path(dest).resolve()


def idea_files(mid: str, part: str) -> dict[str, str]:
    """Relative path -> content of one part of a milestone: docs (keys start `docs/`), scenarios, good or weak."""
    if part not in IDEA_PARTS or not (IDEA / mid / part).is_dir():
        raise ValueError(f"unknown idea part: {mid}/{part}")
    base = IDEA / mid / part
    prefix = "docs/" if part == "docs" else ""
    return {prefix + p.relative_to(base).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted(base.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def idea_tickets(mid: str, name: str = "tickets") -> list[dict]:
    """The ticket list a planner (name `tickets`) or a verifier (name `fix`) replies with."""
    path = IDEA / mid / f"{name}.json"
    if not path.is_file():
        raise ValueError(f"unknown idea tickets: {mid}/{name}")
    return json.loads(path.read_text(encoding="utf-8"))
