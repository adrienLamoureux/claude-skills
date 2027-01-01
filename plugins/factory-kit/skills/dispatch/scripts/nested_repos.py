#!/usr/bin/env python3
"""Refuse a repository inside the product's repository, before git runs outside the lock.

A locked run cannot create a nested `.git`, but it can make one in a temp folder and rename the folder in: the lock
looks at the name that is moved, not at what is inside. Plain `git status` then runs the programs that repository's
settings name. Every nested `.git` is moved to `<repo>.logs/set-aside/`, which no lock can read or write.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from handoff import HandoffError  # noqa: E402

SET_ASIDE = "set-aside"


class NestedRepo(HandoffError):
    """The product's repository held another one: the user has to look."""


def _unreadable(error: OSError) -> None:
    if not isinstance(error, (FileNotFoundError, NotADirectoryError)):  # those two went while we looked
        raise HandoffError(f"cannot look for repositories inside the product: {error}") from error


def find(repo: Path) -> List[Path]:
    """Every `.git` below the repository's own, in any case of letters, folder, file or link. Links are not followed."""
    root = os.path.realpath(str(repo))
    found: List[Path] = []
    for folder, folders, files in os.walk(root, onerror=_unreadable):
        here = [name for name in (*folders, *files) if name.lower() == ".git"]
        if folder != root:
            found.extend(Path(folder, name) for name in here)
        folders[:] = [name for name in folders if name not in here]
    return sorted(found)


def refuse(repo: Path) -> None:
    """Move every nested `.git` out of the repository, then raise NestedRepo."""
    found = find(repo)
    if not found:
        return
    root = Path(os.path.realpath(str(repo)))
    aside = root.parent / f"{root.name}.logs" / SET_ASIDE
    moved: List[str] = []
    try:
        aside.mkdir(parents=True, exist_ok=True)
        for path in found:
            kept = Path(tempfile.mkdtemp(dir=str(aside))) / "git"
            shutil.move(str(path), str(kept))
            moved.append(f"{path.relative_to(root).as_posix()} -> {kept}")
    except OSError as error:
        raise NestedRepo(f"a repository inside {root} could not be moved out, run no git there: {error}") from error
    raise NestedRepo(f"repositories inside {root} were set aside, their programs must not run: {'; '.join(moved)}. "
                     "Look at them and at `git ls-files -s` before you go on.")


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or not os.path.isdir(args[0]):
        print("usage: nested_repos.py <repo>", file=sys.stderr)
        return 2
    try:
        refuse(Path(args[0]))
    except HandoffError as error:
        print(f"factory: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
