"""The Client's two commands about the code rules: excuse findings, or set a product's `.quality.json`.

Both refuse while a dispatcher holds the repo: its record check would stop it. factory_tool.py adds them to its command
line. `verify`'s printed summary is here too. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import fcntl
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import carry_over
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


def _print_listed(title: str, lines: Sequence[str]) -> None:
    print(f"{title}:")
    for line in lines:
        print(f"  - {line}")


def print_verify(summary: Mapping[str, Any]) -> None:
    """A whole verify summary, as `verify` prints it."""
    status = "PASS" if summary["ok"] else "FAIL"
    print(f"verify {summary['milestone']} round {summary['round']}: {status}")
    if summary["tamper"]:
        _print_listed("tamper", summary["tamper"])
    if summary["package_issues"]:
        _print_listed("package.json", summary["package_issues"])
    if summary["app_error"]:
        print(f"app.json: {summary['app_error']}")
    print_ratchets(summary["ratchets"])
    suite = summary["suite"]
    if not suite["ok"]:
        _print_listed("suite", suite["lines"])
    sc = summary["scenarios"]
    print(f"scenarios: {len(sc['passed'])} passed")
    if sc["failed_lines"]:
        for line in sc["failed_lines"]:
            print(f"  {line}")


def free_repo(path: str) -> Path:
    """The product repo, when no dispatcher holds it."""
    repo = Path(path).resolve()
    if git_toplevel(repo) != repo:
        raise HandoffError(f"{repo} is not a git repository toplevel")
    if dispatcher_holds(repo):
        raise HandoffError(f"a running dispatcher holds {repo}; pause it and wait for it to stop first")
    return repo


def _refuse_never_excused(found: Sequence[code_rules.Finding], key: str) -> None:
    """A changed policy is never allowed; without a key neither is a secret."""
    if any(finding.rule == "policy" for finding in found):
        raise HandoffError(f"a change of {code_rules.POLICY_FILE} is never allowed")
    secrets = [] if key else sorted({finding.key for finding in found if finding.rule == "secret"})
    if secrets:
        raise HandoffError(f"--present never excuses a secret; allow each by its own key: {', '.join(secrets)}")


def _to_excuse(repo: Path, m: Mapping[str, Any], key: str,
               allowed: Sequence[Mapping[str, object]]) -> Dict[str, int]:
    """The value of each key to excuse: `key`, or without one every key. It has to block now; a changed policy is never
    allowed."""
    try:
        report = code_rules.check_repo(repo, ratchets.quality_base(m), allowed)
    except code_rules.RulesError as exc:
        raise HandoffError(str(exc)) from exc
    found: List[code_rules.Finding] = [finding for finding in report.blocking if not key or finding.key == key]
    if not found:
        raise HandoffError(f"{key} does not block now; `verify` lists the findings that do" if key
                           else "nothing blocks now")
    _refuse_never_excused(found, key)
    values: Dict[str, int] = {}
    for finding in found:
        values[finding.key] = max(finding.value, values.get(finding.key, finding.value))
    return values


def cmd_allow(a: argparse.Namespace) -> int:
    """Excuse one blocking finding of the current milestone, or with --present all of them, up to the present values."""
    repo = free_repo(a.repo)
    reason = a.reason.strip()
    if not reason:
        raise HandoffError("allow needs a reason")
    if bool(a.key) == a.present:
        raise HandoffError("allow takes either a key or --present")
    store = MilestoneStore(repo)
    m = store.current()
    if m is None:
        raise HandoffError("all milestones are already accepted")
    allowed = list(m.get("quality_exceptions") or [])
    values = _to_excuse(repo, m, a.key or "", allowed)
    entries = [{"key": key, "value": value, "reason": reason, "round": m["round"], "t": time.time()}
               for key, value in values.items()]
    m["quality_exceptions"] = [old for old in allowed if old.get("key") not in values] + entries
    store.save()
    print(f"allowed {len(values)} findings for {m['id']}" if a.present
          else f"allowed {a.key} at {values[a.key]} for {m['id']}")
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
    repo = free_repo(a.repo)
    m = MilestoneStore(repo).current()
    if m is not None and ratchets.quality_base(m):
        raise HandoffError(f"{m['id']} has started and keeps the rules it started with; set them after it is accepted")
    atomic_write_text(repo / code_rules.POLICY_FILE, _read_policy(Path(a.file).expanduser()))
    git(repo, "add", "--", code_rules.POLICY_FILE)
    git(repo, *GIT_ID, "commit", "-q", "-m", "chore: set the code rules", "--", code_rules.POLICY_FILE)
    print(f"committed {code_rules.POLICY_FILE} ({git_head(repo)[:7]})")
    return 0


def cmd_reopen_batch(a: argparse.Namespace) -> int:
    """Take up a closed batch whose returned orders nobody has decided about."""
    print(carry_over.reopen_batch(free_repo(a.repo)))
    return 0


def add_parsers(sub: Any) -> None:
    """`allow`, `set-quality` and `reopen-batch`, on the subparsers of factory_tool.py."""
    al = sub.add_parser("allow")
    al.add_argument("repo")
    al.add_argument("key", nargs="?")
    al.add_argument("--present", action="store_true")
    al.add_argument("--reason", required=True)
    al.set_defaults(fn=cmd_allow)

    sq = sub.add_parser("set-quality")
    sq.add_argument("repo")
    sq.add_argument("file")
    sq.set_defaults(fn=cmd_set_quality)

    ro = sub.add_parser("reopen-batch")
    ro.add_argument("repo")
    ro.set_defaults(fn=cmd_reopen_batch)
