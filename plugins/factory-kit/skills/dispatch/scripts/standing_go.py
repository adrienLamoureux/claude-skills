"""The standing go: one word of the user that holds for a set time, for an unattended run.

The file is <repo>.logs/standing-go.json, outside the repo and the record, so it can be given while a run is on. One at
a time. autonomy.py has the command and decides what a go lets through. Only the standard library is used; Python 3.9+."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import readings
from handoff import atomic_write_text
from launchd_common import logs_dir

FILE = "standing-go.json"
VERSION = 1
COVERS = ("spec-gaps", "locked-tests")
NEVER = "a standing go never covers a push, a higher limit or a critical matter"


def _path(repo: Path) -> Path:
    return logs_dir(Path(repo).resolve()) / FILE


def give(repo: Path, word: str, covers: Sequence[str], until: float) -> dict:
    """Keep a new go in place of any other. The caller has checked the word, the names and the time."""
    go = {"version": VERSION, "t": time.time(), "until": until, "covers": list(covers), "word": word}
    path = _path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(go) + "\n")
    return go


def _whole(go: object) -> bool:
    """Whether the file holds a go as `give` writes it."""
    if not isinstance(go, dict) or go.get("version") != VERSION or not isinstance(go.get("word"), str):
        return False
    covers = go.get("covers")
    if not (isinstance(covers, list) and all(name in COVERS for name in covers)):
        return False
    return readings.is_number(go.get("t")) and readings.is_number(go.get("until"))


def read(repo: Path, now: float) -> Optional[dict]:
    """The go that holds at `now`; None when there is none, it has ended or the file cannot be read."""
    try:
        go = json.loads(_path(repo).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return go if _whole(go) and now < go["until"] else None


def end(repo: Path) -> bool:
    """Take the go away; whether there was a file."""
    try:
        _path(repo).unlink()
    except FileNotFoundError:
        return False
    return True
