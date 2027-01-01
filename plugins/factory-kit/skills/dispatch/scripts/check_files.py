"""A milestone's hidden checks as files: list, hash, copy, and whether a corrected set may be kept.

The top folder `runs/` holds logs and is no part of the checks. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import ast
import os
import shutil
import warnings
from pathlib import Path
from typing import Dict, List, Tuple

import contractor_box as box
import handoff
from verify_run import load_manifest

RUNS = "runs"  # the top folder of a milestone's checks that is no part of them


def _raise(error: OSError) -> None:
    raise error


def files(folder: Path) -> List[str]:
    """Every file of the checks in `folder`. A link, or what is no plain file, is a HandoffError."""
    found: List[str] = []
    for root, dirs, names in os.walk(folder, onerror=_raise):
        if Path(root) == folder and RUNS in dirs:
            dirs.remove(RUNS)
        for path in (Path(root) / name for name in [*dirs, *names]):
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise handoff.HandoffError(f"not a plain file or folder: {path}")
        found += [(Path(root) / name).relative_to(folder).as_posix() for name in names]
    return sorted(found)


def _open(path: Path) -> None:
    """The owner can read and write `path` again, and enter it when it is a folder."""
    os.chmod(path, path.stat().st_mode | (0o700 if path.is_dir() else 0o600))


def drop_links(folder: Path) -> None:
    """Undo what a check left among the checks of `folder` that makes them unreadable: each link, socket or pipe is
    removed (`files` refuses them all), each file or folder closed to its owner is opened. A link is never followed, and
    nothing is done when `folder` itself is one."""
    if folder.is_symlink():
        return
    _open(folder)
    for root, dirs, names in os.walk(folder, onerror=_raise):
        if Path(root) == folder and RUNS in dirs:
            dirs.remove(RUNS)
        for name in [*dirs, *names]:
            path = Path(root) / name
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                path.unlink()
                if name in dirs:  # os.walk would go into it next
                    dirs.remove(name)
            else:
                _open(path)  # before os.walk enters it


def hashes(folder: Path) -> Dict[str, str]:
    return {rel: handoff.sha256_file(folder / rel) for rel in files(folder)}


def copy(src: Path, dest: Path) -> None:
    """The checks of `src`, bytes and modes, in the place of those of `dest`, whose runs/ stays. Also the restore."""
    names = files(src)  # nothing is removed unless the source can be read
    dest.mkdir(parents=True, exist_ok=True)
    for path in list(dest.iterdir()):
        if path.name != RUNS:
            box.remove(path)
    for rel in names:
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src / rel, dest / rel)


def accepted(mdir: Path, before: Path) -> Tuple[Dict[str, str], str]:
    """(the hashes of the corrected checks, ""), or why the correction may not be kept."""
    try:
        ids = {s.id for s in load_manifest(mdir)}
        checks = hashes(mdir)
    except (handoff.HandoffError, OSError, ValueError):
        return {}, "the checks no longer load"
    if ids != {s.id for s in load_manifest(before)}:
        return {}, "the set of scenarios changed"
    return checks, ""


def unparsed(folder: Path) -> List[str]:
    """"<file>: line <n>" for each Python file of the checks that cannot be parsed."""
    found: List[str] = []
    for rel in files(folder):
        if not rel.endswith(".py"):
            continue
        try:
            with warnings.catch_warnings():  # a warning would print a line of the check
                warnings.simplefilter("ignore")
                ast.parse((folder / rel).read_bytes())
        except (SyntaxError, ValueError, RecursionError) as exc:
            found.append(f"{rel}: line {getattr(exc, 'lineno', None) or 1}")
    return found
