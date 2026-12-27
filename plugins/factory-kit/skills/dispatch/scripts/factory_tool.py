#!/usr/bin/env python3
"""factory-kit CLI: manage the Client (PM/BA/QA/Judge) side of the .handoff/ contract.

Subcommands:
  check-charter    <draft.md>
  init             <charter.md> <dest> [--scenarios-dir DIR] [--max-rounds N]
  migrate          <repo> [--scenarios-dir DIR] [--max-rounds N]
  request-research <repo> (--brief-file FILE | --question TEXT)
  prepare          <repo> [--scenarios-dir DIR]
  answer           <repo> (--answers-file FILE | --text TEXT) [--scenarios-dir DIR]
  verify           <repo> [--scenarios-dir DIR] [--json]
  accept           <repo> [--note TEXT]
  reject           <repo> (--verdict-file FILE | --reason TEXT)
  status           <repo> [--json]
  map              <repo>

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from handoff import (  # noqa: E402
    APP_FILE,
    BRIEF_FILE,
    CHARTER_PATH,
    DEFAULT_MAX_ROUNDS,
    MAP_PATH,
    QUALITY_CSV,
    RESEARCH_BRIEF_FILE,
    SPEC_PATH,
    HandoffError,
    MilestoneStore,
    atomic_write_text,
    check_tamper,
    extract_requirements,
    git,
    git_changed,
    git_head,
    git_toplevel,
    handoff_dir,
    migrate_from_factory,
    parse_charter_text,
    snapshot_baseline,
    validate_app,
    validate_package_scripts,
)
import agy_guard  # noqa: E402
import work_orders  # noqa: E402
from ratchets import append_quality_csv, check_ratchets, generate_map  # noqa: E402
from verify_run import failure_lines, load_manifest, run_suite, run_verify, scenarios_root  # noqa: E402

GIT_ID = ("-c", "user.name=factory-kit", "-c", "user.email=factory-kit@local")


def _check_product_repo(repo: Path) -> Path:
    repo = Path(repo).resolve()
    top = git_toplevel(repo)
    if top != repo:
        raise HandoffError(f"{repo} is not a git repository toplevel")
    return repo


def cmd_check_charter(a: argparse.Namespace) -> int:
    src = Path(a.charter).expanduser().resolve()
    if not src.is_file():
        raise HandoffError(f"charter file not found: {src}")
    parse_charter_text(src.read_text(encoding="utf-8"))
    print("charter ok")
    return 0


def _dispatcher_holds(dest: Path) -> bool:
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


def cmd_init(a: argparse.Namespace) -> int:
    charter_src = Path(a.charter).expanduser().resolve()
    if not charter_src.is_file():
        raise HandoffError(f"charter file not found: {charter_src}")
    charter_text = charter_src.read_text(encoding="utf-8")
    charter = parse_charter_text(charter_text)
    dest = Path(a.dest).expanduser().resolve()
    if _dispatcher_holds(dest):
        raise HandoffError(f"a running dispatcher holds {dest}; pause it and wait for it to stop first")
    if dest.exists() and any(dest.iterdir()):
        raise HandoffError(f"destination is not empty: {dest}")
    if git_toplevel(dest.parent if not dest.exists() else dest) is not None:
        raise HandoffError(f"destination lies inside an existing git repo: {dest}")
    sroot = scenarios_root(dest, a.scenarios_dir)
    dest.mkdir(parents=True, exist_ok=True)
    atomic_write_text(dest / CHARTER_PATH, charter_text)
    atomic_write_text(dest / ".gitignore", ".handoff/\n.factory/\nnode_modules/\n__pycache__/\n*.pyc\n")
    git(dest, "init", "-b", "main")
    git(dest, "add", "-A")
    git(dest, *GIT_ID, "commit", "-q", "-m", "chore: initialize product charter")
    MilestoneStore.init(dest, charter, max_rounds=a.max_rounds)
    sroot.mkdir(parents=True, exist_ok=True)
    print(f"repo: {dest}")
    print(f"scenarios: {sroot}")
    print(f"run: python3 -I {HERE / 'dispatcher.py'} run {dest} --slug {charter.slug}")
    return 0


def cmd_migrate(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    sroot = scenarios_root(repo, a.scenarios_dir)
    store, preserved = migrate_from_factory(repo, max_rounds=a.max_rounds)
    sroot.mkdir(parents=True, exist_ok=True)
    nxt = store.current()
    tail = "all milestones accepted" if nxt is None else f"{nxt['id']} ({nxt['outcome']})"
    print(f"migrated {store.slug}: {preserved} accepted milestone(s) preserved, next: {tail}")
    print(f"scenarios: {sroot}")
    return 0


def cmd_request_research(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = _open_store(repo)
    m = store.current()
    if m is None:
        raise HandoffError("all milestones are already accepted")
    if m.get("state") not in ("spec", "research"):
        raise HandoffError(f"cannot request research in state {m.get('state')!r} (expected 'spec' or 'research')")
    text = Path(a.brief_file).read_text(encoding="utf-8") if a.brief_file else str(a.question or "")
    if not text.strip():
        raise HandoffError("research brief must not be empty")
    baseline = snapshot_baseline(repo)
    updated = store.request_research(text, baseline=baseline)
    print(f"research requested for {updated['id']} ({updated['state']})")
    print(f"brief: {handoff_dir(repo) / RESEARCH_BRIEF_FILE}")
    return 0


def cmd_answer(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = _open_store(repo)
    m = store.current()
    if m is None:
        raise HandoffError("no active milestone")
    if m.get("state") not in ("needs-clarification", "needs-user"):
        raise HandoffError(f"cannot answer clarification in state {m.get('state')!r}")
    text = Path(a.answers_file).read_text(encoding="utf-8") if a.answers_file else str(a.text or "")
    if not text.strip():
        raise HandoffError("answers must not be empty")
    mid = str(m["id"])
    changed = [p for p in git_changed(repo) if p.startswith("docs/")]
    if changed:
        git(repo, "add", *changed)
        git(repo, *GIT_ID, "commit", "-q", "-m", f"{mid}: client spec clarification", "-m", f"Factory-Spec-Clarification: {mid}")
    spec_file = repo / SPEC_PATH
    reqs: Optional[List[str]] = None
    if spec_file.is_file():
        reqs = extract_requirements(spec_file.read_text(encoding="utf-8"))
        if not reqs:
            raise HandoffError(f"{SPEC_PATH} must define numbered requirements (e.g. R1, R2, ...)")
        sroot = scenarios_root(repo, a.scenarios_dir)
        if (sroot / mid).exists():
            load_manifest(sroot / mid)
        next_state = "ready-for-engineering"
    else:
        next_state = "research"
    baseline = snapshot_baseline(repo)
    updated = store.record_answers(text, requirements=reqs, baseline=baseline, next_state=next_state)
    print(f"answered {mid}: moved to {updated['state']} (round {updated['round']} preserved)")
    if updated["state"] == "ready-for-engineering":
        print(f"brief: {handoff_dir(repo) / BRIEF_FILE} (written again; a note that must stay in it goes in "
              f".factory/note-{mid}.md)")
    return 0


def cmd_prepare(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = _open_store(repo)
    m = store.current()
    if m is None:
        raise HandoffError("all milestones are already accepted")
    spec_file = repo / SPEC_PATH
    if not spec_file.is_file():
        raise HandoffError(f"missing {SPEC_PATH}")
    spec_text = spec_file.read_text(encoding="utf-8")
    reqs = extract_requirements(spec_text)
    if not reqs:
        raise HandoffError(f"{SPEC_PATH} must define numbered requirements (e.g. R1, R2, ...)")
    sroot = scenarios_root(repo, a.scenarios_dir)
    mid = str(m["id"])
    load_manifest(sroot / mid)
    changed = [p for p in git_changed(repo) if p.startswith("docs/")]
    if changed:
        git(repo, "add", *changed)
        git(repo, *GIT_ID, "commit", "-q", "-m", f"{mid}: client spec", "-m", f"Factory-Spec: {mid}")
    baseline = snapshot_baseline(repo)
    updated = store.prepare_handoff(reqs, baseline)
    print(f"prepared {mid} ({updated['state']}): {len(reqs)} requirement(s), baseline {str(baseline['head'])[:7]}")
    print(f"brief: {handoff_dir(repo) / BRIEF_FILE}")
    return 0


def _open_store(repo: Path) -> MilestoneStore:
    store = MilestoneStore(repo)
    if store.ignored:
        print(f"factory: ignored changes to {store.path} beyond the state Engineering may ask for", file=sys.stderr)
    return store


def run_verify_checks(repo: Path, store: MilestoneStore, sroot: Path, lock: Sequence[str] = ()) -> Dict[str, object]:
    """`lock` prefixes every command Engineering wrote (build, tests, app); see agy_guard.product_lock()."""
    m = store.current()
    if m is None:
        raise HandoffError("no active milestone")
    mid = str(m["id"])
    rnd = int(m["round"])
    baseline = m.get("baseline") if isinstance(m.get("baseline"), dict) else {}
    base_head = str(baseline.get("head") or "")

    tamper = check_tamper(repo, baseline)
    pkg_issues = validate_package_scripts(repo)
    app_error = ""
    app = None
    try:
        app = validate_app(handoff_dir(repo) / APP_FILE)
    except HandoffError as exc:
        app_error = str(exc)

    ratchet = check_ratchets(repo, base_head)
    suite_ok, suite_lines = (True, [])
    if app is not None and app.suite:
        suite_ok, suite_lines = run_suite(repo, app.suite, lock=lock)

    scenario_ok = False
    scenario_passed: List[str] = []
    scenario_failed: List[str] = []
    if app is not None:
        mids = store.done_ids() + [mid]
        v_res = run_verify(repo, sroot, mids, app, rnd, lock=lock)
        scenario_ok = v_res.ok
        scenario_passed = v_res.passed
        scenario_failed = failure_lines(v_res)
    else:
        scenario_failed = [f"skipped: {app_error}"]

    ok = (not tamper) and (not pkg_issues) and (not app_error) and ratchet.ok and suite_ok and scenario_ok
    summary: Dict[str, object] = {
        "t": time.time(),
        "milestone": mid,
        "round": rnd,
        "head": git_head(repo),
        "dirty": git_changed(repo),
        "ok": ok,
        "tamper": tamper,
        "package_issues": pkg_issues,
        "app_error": app_error,
        "ratchets": {"ok": ratchet.ok, "violations": ratchet.violations, "metrics": ratchet.metrics},
        "suite": {"ok": suite_ok, "lines": suite_lines},
        "scenarios": {"ok": scenario_ok, "passed": scenario_passed, "failed_lines": scenario_failed},
    }
    store.record_verify(summary)
    return summary


def _print_verify_text(summary: Dict[str, object]) -> None:
    status = "PASS" if summary["ok"] else "FAIL"
    print(f"verify {summary['milestone']} round {summary['round']}: {status}")
    if summary["tamper"]:
        print("tamper:")
        for line in summary["tamper"]:  # type: ignore[union-attr]
            print(f"  - {line}")
    if summary["package_issues"]:
        print("package.json:")
        for line in summary["package_issues"]:  # type: ignore[union-attr]
            print(f"  - {line}")
    if summary["app_error"]:
        print(f"app.json: {summary['app_error']}")
    rat = summary["ratchets"]  # type: ignore[assignment]
    if not rat["ok"]:  # type: ignore[index]
        print("ratchets:")
        for line in rat["violations"]:  # type: ignore[index]
            print(f"  - {line}")
    suite = summary["suite"]  # type: ignore[assignment]
    if not suite["ok"]:  # type: ignore[index]
        print("suite:")
        for line in suite["lines"]:  # type: ignore[index]
            print(f"  - {line}")
    sc = summary["scenarios"]  # type: ignore[assignment]
    print(f"scenarios: {len(sc['passed'])} passed")  # type: ignore[index]
    if sc["failed_lines"]:  # type: ignore[index]
        for line in sc["failed_lines"]:  # type: ignore[index]
            print(f"  {line}")


def cmd_verify(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = _open_store(repo)
    sroot = scenarios_root(repo, a.scenarios_dir)
    lock = [] if a.no_sandbox else agy_guard.product_lock(repo, scenarios_dir=sroot)
    summary = run_verify_checks(repo, store, sroot, lock)
    if a.json:
        print(json.dumps(summary, indent=2))
    else:
        _print_verify_text(summary)
    return 0 if summary["ok"] else 1


def cmd_accept(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = _open_store(repo)
    m = store.current()
    if m is None:
        raise HandoffError("no active milestone")
    last = m.get("last_verify")
    if not isinstance(last, dict) or not last.get("ok"):
        raise HandoffError("cannot accept: run verify and ensure it passes first")
    if last.get("head") != git_head(repo) or git_changed(repo):
        raise HandoffError("cannot accept: repository changed since the last passing verify")
    mid = str(m["id"])
    atomic_write_text(repo / MAP_PATH, generate_map(repo))
    rat = last.get("ratchets", {}) if isinstance(last.get("ratchets"), dict) else {}
    append_quality_csv(
        handoff_dir(repo) / QUALITY_CSV,
        mid,
        int(m["round"]),
        rat.get("metrics", {}) if isinstance(rat.get("metrics"), dict) else {},
    )
    git(repo, "add", MAP_PATH)
    git(repo, *GIT_ID, "commit", "-q", "--allow-empty", "-m", f"{mid}: accept milestone", "-m", f"Factory-Accepted: {mid}")
    store.accept(a.note or "")
    work_orders.archive(repo, mid)
    nxt = store.current()
    if nxt is None:
        print(f"accepted {mid}; all milestones complete")
    else:
        print(f"accepted {mid}; next milestone: {nxt['id']} ({nxt['outcome']})")
    return 0


def cmd_reject(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = _open_store(repo)
    if a.verdict_file:
        text = Path(a.verdict_file).read_text(encoding="utf-8")
    else:
        m = store.current()
        if m is None:
            raise HandoffError("no active milestone")
        lines = [
            f"# Client Verdict — {m['id']} (round {m['round']})",
            "",
            "**Status:** REJECTED",
            "",
            a.reason or "Verification failed. See .handoff/last-verify.json.",
        ]
        last = m.get("last_verify")
        if isinstance(last, dict):
            if last.get("tamper"):
                lines += ["", "## Tamper violations"] + [f"- {x}" for x in last["tamper"]]
            rat = last.get("ratchets", {})
            if isinstance(rat, dict) and rat.get("violations"):
                lines += ["", "## Quality ratchet violations"] + [f"- {x}" for x in rat["violations"]]
            sc = last.get("scenarios", {})
            if isinstance(sc, dict) and sc.get("failed_lines"):
                lines += ["", "## Failed acceptance checks"] + [f"{x}" for x in sc["failed_lines"]]
        text = "\n".join(lines)
    m = store.reject(text)
    if m["state"] == "needs-user":
        print(f"rejected {m['id']}: reached max rounds ({m['max_rounds']}); state is needs-user")
    else:
        print(f"rejected {m['id']}: moved to round {m['round']} ({m['state']})")
    return 0


def cmd_status(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = _open_store(repo)
    m = store.current()
    payload = {
        "slug": store.slug,
        "accepted": store.done_ids(),
        "total": len(store.milestones),
        "current": None if m is None else {
            "id": m["id"],
            "outcome": m["outcome"],
            "state": m["state"],
            "round": m["round"],
            "max_rounds": m["max_rounds"],
            "requirements": m.get("requirements", []),
        },
    }
    if a.json:
        print(json.dumps(payload, indent=2))
        return 0
    if m is None:
        print(f"{store.slug}: all {len(store.milestones)} milestones accepted")
        return 0
    print(f"{store.slug}: {m['id']} ({m['state']}, round {m['round']}/{m['max_rounds']}) — {m['outcome']}")
    print(f"accepted: {len(store.done_ids())}/{len(store.milestones)}")
    if m.get("requirements"):
        print(f"requirements: {', '.join(m['requirements'])}")  # type: ignore[arg-type]
    return 0


def cmd_map(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    text = generate_map(repo)
    atomic_write_text(repo / MAP_PATH, text)
    print(f"wrote {repo / MAP_PATH}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="factory_tool.py", description="factory-kit Client contract CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    cc = sub.add_parser("check-charter")
    cc.add_argument("charter")
    cc.set_defaults(fn=cmd_check_charter)

    i = sub.add_parser("init")
    i.add_argument("charter")
    i.add_argument("dest")
    i.add_argument("--scenarios-dir")
    i.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS)
    i.set_defaults(fn=cmd_init)

    mig = sub.add_parser("migrate")
    mig.add_argument("repo")
    mig.add_argument("--scenarios-dir")
    mig.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS)
    mig.set_defaults(fn=cmd_migrate)

    rr = sub.add_parser("request-research")
    rr.add_argument("repo")
    rg = rr.add_mutually_exclusive_group(required=True)
    rg.add_argument("--brief-file")
    rg.add_argument("--question")
    rr.set_defaults(fn=cmd_request_research)

    pr = sub.add_parser("prepare")
    pr.add_argument("repo")
    pr.add_argument("--scenarios-dir")
    pr.set_defaults(fn=cmd_prepare)

    an = sub.add_parser("answer")
    an.add_argument("repo")
    ag = an.add_mutually_exclusive_group(required=True)
    ag.add_argument("--answers-file")
    ag.add_argument("--text")
    an.add_argument("--scenarios-dir")
    an.set_defaults(fn=cmd_answer)

    v = sub.add_parser("verify")
    v.add_argument("repo")
    v.add_argument("--scenarios-dir")
    v.add_argument("--json", action="store_true")
    v.add_argument("--no-sandbox", action="store_true", help="run the product's build, tests and app without the macOS lock")
    v.set_defaults(fn=cmd_verify)

    ac = sub.add_parser("accept")
    ac.add_argument("repo")
    ac.add_argument("--note")
    ac.set_defaults(fn=cmd_accept)

    rj = sub.add_parser("reject")
    rj.add_argument("repo")
    g = rj.add_mutually_exclusive_group(required=True)
    g.add_argument("--verdict-file")
    g.add_argument("--reason")
    rj.set_defaults(fn=cmd_reject)

    st = sub.add_parser("status")
    st.add_argument("repo")
    st.add_argument("--json", action="store_true")
    st.set_defaults(fn=cmd_status)

    mp = sub.add_parser("map")
    mp.add_argument("repo")
    mp.set_defaults(fn=cmd_map)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return int(a.fn(a))
    except HandoffError as exc:
        print(f"factory_tool: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
