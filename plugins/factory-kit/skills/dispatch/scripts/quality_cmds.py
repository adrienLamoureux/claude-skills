"""The Client's two commands about the code rules: excuse one finding, or set a product's `.quality.json`.

Both refuse while a dispatcher holds the repo: its record check would stop it. factory_tool.py adds them to its command
line. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import fcntl
import sys
import time
from pathlib import Path
from typing import Any, List, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import code_rules
import ratchets
from handoff import HandoffError, MilestoneStore, atomic_write_text, git, git_head, git_toplevel

GIT_ID = ("-c", "user.name=factory-kit", "-c", "user.email=factory-kit@local")


def dispatcher_holds(dest: Path) -> bool:
    """True while a dispatcher has `dest`'s lock. A folder already moved or removed cannot be seen from here; the
    dispatcher notices that itself."""
    try:
        with open(dest / ".factory" / "lock", "r", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


def print_ratchets(ratchet: Mapping[str, Any]) -> None:
    """The ratchet part of a verify summary; warnings are shown and fail nothing."""
    if not ratchet["ok"]:
        print("ratchets:")
        for line in ratchet["violations"]:
            print(f"  - {line}")
    if ratchet["warnings"]:
        print("warnings:")
        for line in ratchet["warnings"]:
            print(f"  - {line}")


def _free_repo(path: str) -> Path:
    """The product repo, when no dispatcher holds it."""
    repo = Path(path).resolve()
    if git_toplevel(repo) != repo:
        raise HandoffError(f"{repo} is not a git repository toplevel")
    if dispatcher_holds(repo):
        raise HandoffError(f"a running dispatcher holds {repo}; pause it and wait for it to stop first")
    return repo


def _blocking_value(repo: Path, m: Mapping[str, Any], key: str, allowed: Sequence[Mapping[str, object]]) -> int:
    """The value of `key`, which has to block now; a changed policy is never allowed."""
    try:
        report = code_rules.check_repo(repo, ratchets.quality_base(m), allowed)
    except code_rules.RulesError as exc:
        raise HandoffError(str(exc)) from exc
    found: List[code_rules.Finding] = [finding for finding in report.blocking if finding.key == key]
    if not found:
        raise HandoffError(f"{key} does not block now; `verify` lists the findings that do")
    if found[0].rule == "policy":
        raise HandoffError(f"a change of {code_rules.POLICY_FILE} is never allowed")
    return max(finding.value for finding in found)


def cmd_allow(a: argparse.Namespace) -> int:
    """Excuse one blocking finding of the current milestone, up to its present value."""
    repo = _free_repo(a.repo)
    reason = a.reason.strip()
    if not reason:
        raise HandoffError("allow needs a reason")
    store = MilestoneStore(repo)
    m = store.current()
    if m is None:
        raise HandoffError("all milestones are already accepted")
    allowed = list(m.get("quality_exceptions") or [])
    value = _blocking_value(repo, m, a.key, allowed)
    entry = {"key": a.key, "value": value, "reason": reason, "round": m["round"], "t": time.time()}
    m["quality_exceptions"] = [old for old in allowed if old.get("key") != a.key] + [entry]
    store.save()
    print(f"allowed {a.key} at {value} for {m['id']}")
    return 0


def _read_policy(source: Path) -> str:
    """The text of a `.quality.json` that the checker accepts."""
    try:
        text = source.read_text(encoding="utf-8")
        code_rules.load_policy(text)
    except (OSError, UnicodeDecodeError, code_rules.RulesError) as exc:
        raise HandoffError(f"{source}: {exc}") from exc
    return text


def cmd_set_quality(a: argparse.Namespace) -> int:
    """Commit a product's `.quality.json`, between milestones only: a milestone is judged by the one it started with."""
    repo = _free_repo(a.repo)
    m = MilestoneStore(repo).current()
    if m is not None and ratchets.quality_base(m):
        raise HandoffError(f"{m['id']} has started and keeps the rules it started with; set them after it is accepted")
    atomic_write_text(repo / code_rules.POLICY_FILE, _read_policy(Path(a.file).expanduser()))
    git(repo, "add", "--", code_rules.POLICY_FILE)
    git(repo, *GIT_ID, "commit", "-q", "-m", "chore: set the code rules", "--", code_rules.POLICY_FILE)
    print(f"committed {code_rules.POLICY_FILE} ({git_head(repo)[:7]})")
    return 0


def add_parsers(sub: Any) -> None:
    """`allow` and `set-quality`, on the subparsers of factory_tool.py."""
    al = sub.add_parser("allow")
    al.add_argument("repo")
    al.add_argument("key")
    al.add_argument("--reason", required=True)
    al.set_defaults(fn=cmd_allow)

    sq = sub.add_parser("set-quality")
    sq.add_argument("repo")
    sq.add_argument("file")
    sq.set_defaults(fn=cmd_set_quality)
