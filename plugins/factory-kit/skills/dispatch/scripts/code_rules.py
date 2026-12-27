"""Judge a change by the code rules: only new or worsened code breaks one. Also the command line.

Old and new code are dicts of path -> text, taken from git or the disk. The rules are in code_compare.py, the
limits, levels and .quality.json in code_policy.py, the readers in code_facts.py. Needs only these checker files.
Standard library, Python 3.9+.

    code_rules.py check <repo> [--base REV] [--head REV] [--all] [--json | --counts]
    code_rules.py limits
    code_rules.py --sha
Exit: 0 nothing blocks, 1 something blocks, 2 bad use, bad revision or bad policy."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, Mapping, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from code_compare import CHECKS, Change, Finding, Tree
from code_facts import CODE_SUFFIXES, is_test_path
from code_policy import (COPIED_LINES, LIMITS, POLICY_FILE, RULES, WARNS_IN_TESTS, Policy, RulesError, load_policy,
                         prompt_lines)

__all__ = ("COPIED_LINES", "LIMITS", "POLICY_FILE", "RULES", "WARNS_IN_TESTS", "Finding", "Policy", "Report",
           "RulesError", "Tree", "check", "check_repo", "checker_sha", "is_checked", "load_policy", "prompt_lines",
           "tree_at", "tree_on_disk")

_CHECKER_FILES = ("code_compare.py", "code_facts.py", "code_facts_js.py", "code_model.py", "code_policy.py",
                  "code_rules.py")
_SKIP_DIRS = frozenset((".git", ".handoff", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next"))
_COLUMNS = ("python", "typescript", "tests")
# A repo can name programs for git to run; these settings win over the repo's own (handoff.py has the same).
_GIT = ("git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
        "-c", "diff.ignoreSubmodules=all")


@dataclass(frozen=True)
class Report:
    blocking: Tuple[Finding, ...]
    warnings: Tuple[Finding, ...]
    allowed: Tuple[Finding, ...]
    metrics: Dict[str, int]                  # the columns of quality.csv after "round"

    @property
    def ok(self) -> bool:
        return not self.blocking


def is_checked(path: str) -> bool:
    if path == POLICY_FILE:
        return True
    *folders, name = path.split("/")
    return name.endswith(CODE_SUFFIXES) and ".min." not in name and _SKIP_DIRS.isdisjoint(folders)


def _git(repo: Path, *args: str, stdin: Optional[bytes] = None) -> bytes:
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    try:
        done = subprocess.run([*_GIT, *args], cwd=str(repo), input=stdin, env=env, capture_output=True, check=False)
    except OSError as error:
        raise RulesError(f"git cannot run in {repo}: {error}") from error
    if done.returncode:
        raise RulesError(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n")


def _blobs(output: bytes) -> Iterator[bytes]:
    """The contents in the output of `cat-file --batch`, in the order asked."""
    at = 0
    while at < len(output):
        end = output.index(b"\n", at)
        header = output[at:end].split()
        if len(header) != 3:
            raise RulesError(f"git cat-file: {output[at:end].decode(errors='replace')}")
        size = int(header[2])
        yield output[end + 1:end + 1 + size]
        at = end + size + 2


def tree_at(repo: Path, rev: str) -> Tree:
    if rev.startswith("-"):
        raise RulesError(f"not a revision: {rev}")
    wanted: Dict[str, bytes] = {}
    for entry in filter(None, _git(repo, "ls-tree", "-r", "-z", rev).split(b"\0")):
        meta, _, name = entry.partition(b"\t")
        mode, kind, sha = meta.split()
        path = os.fsdecode(name)
        if kind == b"blob" and mode != b"120000" and is_checked(path):  # 120000 is a link
            wanted[path] = sha
    output = _git(repo, "cat-file", "--batch", stdin=b"".join(sha + b"\n" for sha in wanted.values()))
    return dict(zip(wanted, map(_decode, _blobs(output))))


def tree_on_disk(repo: Path) -> Tree:
    root = Path(repo).resolve()
    listed = _git(root, "ls-files", "-z", "-co", "--exclude-standard").split(b"\0")
    tree: Tree = {}
    for path in sorted(set(map(os.fsdecode, filter(None, listed)))):
        full = root / path
        if is_checked(path) and full.is_file() and full.resolve() == full:  # neither a link nor behind one
            try:
                tree[path] = _decode(full.read_bytes())
            except OSError as error:
                raise RulesError(f"cannot read {path}: {error}") from error
    return tree


def _covers(exception: Mapping[str, object], finding: Finding) -> bool:
    """An exception holds for its key while the value is no higher; a changed policy is never allowed."""
    value = exception.get("value")
    return (finding.level == "block" and finding.rule != "policy" and exception.get("key") == finding.key
            and isinstance(value, (int, float)) and finding.value <= value)


def _size_metrics(change: Change) -> Dict[str, int]:
    old, new = change.old, change.new
    changed = [path for path in set(old) | set(new) if path != POLICY_FILE and old.get(path) != new.get(path)]
    scores = [f.complexity for path in changed if path in new for f in change.read(path, new[path]).functions]
    return {
        "changed_code_files": len(changed),
        "total_code_lines": sum(len(text.splitlines()) for path, text in new.items() if path != POLICY_FILE),
        "max_complexity": max(scores, default=0),
        "functions_over_10": sum(score > LIMITS["complexity"] for score in scores),
    }


def _finding_metrics(blocking: Sequence[Finding], warnings: Sequence[Finding],
                     allowed: Sequence[Finding]) -> Dict[str, int]:
    uses: Counter = Counter()
    for finding in warnings:
        uses[finding.rule] += finding.new_uses
    return {
        "duplicates": sum(finding.rule == "copied-block" for finding in [*blocking, *warnings, *allowed]),
        "violations": len(blocking), "warnings": len(warnings), "exceptions": len(allowed),
        "magic_numbers": uses["magic-number"], "env_reads": uses["env-read"],
        "outside_urls": uses["outside-url"], "same_constants": uses["same-constant"],
    }


def _order(finding: Finding) -> Tuple[str, int, str, str]:
    return finding.path, finding.line, finding.rule, finding.subject


def _findings(change: Change) -> Iterator[Finding]:
    return (finding for rule in CHECKS for finding in rule(change))


def check(old: Tree, new: Tree, policy: Policy, allowed: Sequence[Mapping[str, object]] = ()) -> Report:
    change = Change(old, new, policy)
    found = sorted(_findings(change), key=_order)
    excused = tuple(f for f in found if any(_covers(exception, f) for exception in allowed))
    blocking = tuple(f for f in found if f.level == "block" and f not in excused)
    warnings = tuple(f for f in found if f.level == "warn")
    metrics = {**_size_metrics(change), **_finding_metrics(blocking, warnings, excused)}
    return Report(blocking, warnings, excused, metrics)


def check_repo(repo: Path, base: str, allowed: Sequence[Mapping[str, object]] = ()) -> Report:
    old = tree_at(repo, base or "HEAD")
    return check(old, tree_on_disk(repo), load_policy(old.get(POLICY_FILE)), allowed)


def checker_sha() -> str:
    folder = Path(__file__).resolve().parent
    return hashlib.sha256(b"\0".join((folder / name).read_bytes() for name in _CHECKER_FILES)).hexdigest()


def _judge(args: argparse.Namespace) -> Report:
    repo = Path(args.repo)
    new = tree_at(repo, args.head) if args.head else tree_on_disk(repo)
    old = tree_at(repo, args.base)
    policy = load_policy(old.get(POLICY_FILE))
    if args.all:  # present code as if it were new; the policy file itself is no change
        old = {path: text for path, text in new.items() if path == POLICY_FILE}
    return check(old, new, policy)


def _count_lines(report: Report) -> Iterator[str]:
    totals: Counter = Counter()
    for finding in report.blocking + report.warnings:
        language = "python" if finding.path.endswith(".py") else "typescript"
        totals[finding.rule, "tests" if is_test_path(finding.path) else language] += finding.new_uses
    for rule, level in RULES.items():
        yield "\t".join([rule, level, *(str(totals[rule, column]) for column in _COLUMNS)])


def _output(report: Report, args: argparse.Namespace) -> Iterator[str]:
    if args.counts:
        yield from _count_lines(report)
    elif args.json:
        findings = {name: [f.as_dict() for f in getattr(report, name)] for name in ("blocking", "warnings")}
        yield json.dumps({"ok": report.ok, **findings, "metrics": report.metrics, "sha": checker_sha()})
    else:
        yield from (f"BLOCK {finding.text()}" for finding in report.blocking)
        yield from (f"WARN {finding.text()}" for finding in report.warnings)
        yield f"{len(report.blocking)} blocking, {len(report.warnings)} warnings"


def _limit_lines() -> Iterator[str]:
    yield from (f"{name}\t{number}" for name, number in {**LIMITS, "copied_lines": COPIED_LINES}.items())
    for level in ("block", "warn"):
        yield f"{level}s\t" + ", ".join(rule for rule, given in RULES.items() if given == level)
    yield "warns_in_tests\t" + ", ".join(sorted(WARNS_IN_TESTS))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="code_rules.py", description="Judge new and changed code.")
    parser.add_argument("--sha", action="store_true", help="print the checksum of the checker files")
    commands = parser.add_subparsers(dest="command")
    judge = commands.add_parser("check", help="judge a change in a git repository")
    judge.add_argument("repo")
    judge.add_argument("--base", default="HEAD", help="the old code and its policy (default HEAD)")
    judge.add_argument("--head", default="", help="the new code; the files on disk when left out")
    judge.add_argument("--all", action="store_true", help="judge the present code as if it were new")
    form = judge.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true")
    form.add_argument("--counts", action="store_true")
    commands.add_parser("limits", help="print the limits and the rules")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.sha or args.command == "limits":
        print("\n".join([checker_sha()] if args.sha else _limit_lines()))
        return 0
    if args.command != "check":
        parser.error("a command is required")
    try:
        report = _judge(args)
    except RulesError as error:
        print(f"code_rules: {error}", file=sys.stderr)
        return 2
    print("\n".join(_output(report, args)))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
