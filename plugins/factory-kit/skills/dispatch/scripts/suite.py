"""Whole-suite check: run every test of the product repo and remember what was red.

No model is called. The suite command runs in its own process group (a timeout kills
the whole group). A red run is run once more, and only ids red both times count, so a
flaky test is not a failure. Test ids are read from the output text of unittest,
pytest, vitest, jest and node; an unknown runner gives one anonymous id.

Run command (self-check is in the test file):
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_suite.py
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import verify  # noqa: E402

MAX_TRIES = 2  # repair tickets one test id can ever cause
NO_REPAIR = ("suite: timed out", "suite: could not start")  # told, never repaired
TAIL_LINES = 30
LINE_MAX = 500  # characters kept of any one output line or test id: they go into a ticket and its prompt
STATE_FILE = "suite.json"
LOG_FILE = "suite.jsonl"
VERSION = 1

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_PATTERNS = tuple(re.compile(p) for p in (
    r"^(?:FAIL|ERROR): (\S+ \([\w.]+\))",                                              # unittest
    r"^\s*FAILED (\S+::\S+)",                                                          # pytest
    r"^\s*ERROR (\S+\.py(?:::\S+)?)",                                                  # pytest
    r"^\s*FAIL\s+(?:\|[^|]+\|\s+)?(\S+\.[cm]?[jt]sx?(?: > .+?)?)(?:\s+[\[(].*)?\s*$",  # vitest, jest
    r"^\s*not ok \d+ - (.+?)\s*$",                                                     # node tap
    r"^\s*✖ (?!failing tests:)(.+?)(?: \([\d.]+m?s\))?\s*$",                           # node spec
))


@dataclass
class SuiteResult:
    ok: bool
    failing: list[str]
    lines: list[str]  # last 30 lines of output


def failing_ids(output: str) -> list[str]:
    """Test ids named as failed in `output`: unique, in order, no cap."""
    seen: dict[str, None] = {}
    for line in _ANSI.sub("", output).splitlines():
        for pattern in _PATTERNS:
            found = pattern.match(line)
            if found:
                seen.setdefault(found.group(1).strip()[:LINE_MAX], None)
                break
    return list(seen)


def _tail(output: str) -> list[str]:
    return [ln.rstrip()[:LINE_MAX] for ln in _ANSI.sub("", output).splitlines()][-TAIL_LINES:]


def _once(repo: Path, cmd: str, timeout_s: float) -> tuple[str, int, str]:
    """(problem, exit code, output): problem is a NO_REPAIR id or ""."""
    env = dict(os.environ, CI="true", PYTHONDONTWRITEBYTECODE="1")
    try:
        argv = shlex.split(cmd)
        if not argv:
            raise ValueError("empty")
        proc = verify._run_group(argv, timeout_s, cwd=str(repo), env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except subprocess.TimeoutExpired as exc:
        return NO_REPAIR[0], -1, verify._text(exc.stdout)
    except (OSError, ValueError):
        return NO_REPAIR[1], -1, ""
    return "", proc.returncode, verify._text(proc.stdout)


def _ids(code: int, output: str) -> list[str]:
    return failing_ids(output) or [f"suite: exited {code}"]


def run(repo: Path, cmd: str, timeout_s: float) -> SuiteResult:
    """Run the suite. A red run is run once more; only ids red twice count."""
    repo = Path(repo)
    problem, code, out = _once(repo, cmd, timeout_s)
    if problem:
        return SuiteResult(False, [problem], _tail(out))
    if code == 0:
        return SuiteResult(True, [], _tail(out))
    first = _ids(code, out)
    problem, code, out = _once(repo, cmd, timeout_s)
    if problem:
        return SuiteResult(False, [problem], _tail(out))
    if code == 0:
        return SuiteResult(True, [], _tail(out))
    again = set(_ids(code, out))
    common = [i for i in first if i in again]
    if not common:
        return SuiteResult(True, [], _tail(out))
    return SuiteResult(False, common, _tail(out))


def _inside(repo: Path, rel: str) -> str:
    """`rel` as a repo-relative path when it is an existing file inside the repo, else ""."""
    if not rel or rel.startswith("-"):
        return ""
    try:
        path = (repo / rel).resolve()
        if path.is_file():
            return path.relative_to(repo).as_posix()
    except (OSError, ValueError):
        pass
    return ""


def files_of(repo: Path, ids: list[str]) -> list[str]:
    """Existing repo files the ids name: a word that is a file, or a dotted name's `.py` file."""
    repo = Path(repo).resolve()
    out: dict[str, None] = {}
    for tid in ids:
        if tid.startswith("suite:"):
            continue
        for word in tid.replace("(", " ").replace(")", " ").split():
            word = word.split("::")[0]
            found = _inside(repo, word)
            if not found and "/" not in word and "." in word:
                parts = word.split(".")
                if all(parts):
                    for n in range(len(parts), 0, -1):
                        found = _inside(repo, "/".join(parts[:n]) + ".py")
                        if found:
                            break
            if found:
                out.setdefault(found, None)
    return list(out)


def _names_a_test(ok: bool, red: list[str]) -> bool:
    return ok or any(not i.startswith("suite: ") for i in red)


class SuiteState:
    """`<state>/suite.json`: the last checked command and HEAD, which ids were red, and `seen`: the suite was
    green once or named a test (until then an exit with no test named only means the product has no tests yet)."""

    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / STATE_FILE
        self.cmd = ""
        self.sha = ""
        self.ok = True
        self.red: list[str] = []
        self.seen = False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return
        red = data.get("red")
        if (not isinstance(data.get("cmd"), str) or not isinstance(data.get("sha"), str)
                or not isinstance(red, list) or not all(isinstance(r, str) for r in red)):
            return
        self.cmd, self.sha, self.ok, self.red = data["cmd"], data["sha"], data.get("ok") is not False, list(red)
        # a file of an earlier build has no flag: read it from what it holds
        self.seen = data["seen"] if isinstance(data.get("seen"), bool) else _names_a_test(self.ok, self.red)

    def due(self, cmd: str, sha: str) -> bool:
        return bool(cmd) and bool(sha) and (cmd != self.cmd or sha != self.sha)

    def split(self, failing: list[str], open_ids: set[str] | frozenset[str],
              tries: dict[str, int]) -> tuple[list[str], list[str]]:
        """(repair, tell): new ids a repair ticket may take, and new ids only to report."""
        repair: list[str] = []
        tell: list[str] = []
        for tid in failing:
            if tid in self.red or tid in open_ids:
                continue
            if tid in NO_REPAIR or tries.get(tid, 0) >= MAX_TRIES:
                tell.append(tid)
            else:
                repair.append(tid)
        return repair, tell

    def checked(self, cmd: str, sha: str, ok: bool, red: list[str]) -> None:
        self.cmd, self.sha, self.ok, self.red = cmd, sha, bool(ok), list(red)
        self.seen = self.seen or _names_a_test(self.ok, self.red)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"version": VERSION, "cmd": cmd, "sha": sha, "ok": self.ok,
                                   "red": self.red, "seen": self.seen}, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


def log(state_dir: Path, rec: dict) -> None:
    """Append one line to `<state>/suite.jsonl`."""
    path = Path(state_dir) / LOG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
