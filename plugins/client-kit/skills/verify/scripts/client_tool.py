#!/usr/bin/env python3
"""client-kit CLI: manage the Client (Claude PM/BA/QA) side of the .handoff/ contract.

Subcommands:
  init      <charter.md> <dest> [--scenarios-dir DIR] [--max-rounds N]
  migrate   <repo> [--scenarios-dir DIR] [--max-rounds N]
  prepare   <repo> [--scenarios-dir DIR] [--architect | --no-architect]
  arch-done <repo>
  design-ok <repo> [--note TEXT]
  verify    <repo> [--scenarios-dir DIR] [--json]
  accept    <repo> [--note TEXT]
  reject    <repo> (--verdict-file FILE | --reason TEXT)
  status    <repo> [--json]
  map       <repo>

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from handoff import (  # noqa: E402
    APP_FILE,
    BRIEF_FILE,
    CHARTER_PATH,
    DEFAULT_MAX_ROUNDS,
    HANDOFF_DIR,
    LAST_VERIFY_FILE,
    MAP_PATH,
    QUALITY_CSV,
    SPEC_PATH,
    VERDICT_FILE,
    HandoffError,
    MilestoneStore,
    atomic_write_text,
    check_tamper,
    extract_architect_needed,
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
from ratchets import append_quality_csv, check_ratchets, generate_map  # noqa: E402
from verify_run import failure_lines, load_manifest, run_suite, run_verify, scenarios_root  # noqa: E402

GIT_ID = ("-c", "user.name=client-kit", "-c", "user.email=client-kit@local")


def _check_product_repo(repo: Path) -> Path:
    repo = Path(repo).resolve()
    top = git_toplevel(repo)
    if top != repo:
        raise HandoffError(f"{repo} is not a git repository toplevel")
    return repo


def cmd_init(a: argparse.Namespace) -> int:
    charter_src = Path(a.charter).expanduser().resolve()
    if not charter_src.is_file():
        raise HandoffError(f"charter file not found: {charter_src}")
    charter_text = charter_src.read_text(encoding="utf-8")
    charter = parse_charter_text(charter_text)
    dest = Path(a.dest).expanduser().resolve()
    if dest.exists() and any(dest.iterdir()):
        raise HandoffError(f"destination is not empty: {dest}")
    if git_toplevel(dest.parent if not dest.exists() else dest) is not None:
        raise HandoffError(f"destination lies inside an existing git repo: {dest}")
    sroot = scenarios_root(dest, a.scenarios_dir)
    dest.mkdir(parents=True, exist_ok=True)
    atomic_write_text(dest / CHARTER_PATH, charter_text)
    atomic_write_text(dest / ".gitignore", ".handoff/\nnode_modules/\n__pycache__/\n*.pyc\n")
    git(dest, "init", "-b", "main")
    git(dest, "add", "-A")
    git(dest, *GIT_ID, "commit", "-q", "-m", "chore: initialize product charter")
    MilestoneStore.init(dest, charter, max_rounds=a.max_rounds)
    sroot.mkdir(parents=True, exist_ok=True)
    print(f"repo: {dest}")
    print(f"scenarios: {sroot}")
    print(f"milestone: m1 ({charter.milestones[0][1]})")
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


def cmd_prepare(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = MilestoneStore(repo)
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
    spec_arch = extract_architect_needed(spec_text)
    enable_arch = (a.architect or spec_arch) and not a.no_architect
    sroot = scenarios_root(repo, a.scenarios_dir)
    mid = str(m["id"])
    load_manifest(sroot / mid)
    # Commit docs/spec.md (and any updated docs) before snapshotting baseline.
    changed = [p for p in git_changed(repo) if p.startswith("docs/")]
    if changed:
        git(repo, "add", *changed)
        git(repo, *GIT_ID, "commit", "-q", "-m", f"{mid}: client spec", "-m", f"Client-Spec: {mid}")
    baseline = snapshot_baseline(repo)
    updated = store.prepare_handoff(
        reqs, baseline, architect_needed=(a.architect or spec_arch), enable_architect=enable_arch
    )
    print(f"prepared {mid} ({updated['state']}): {len(reqs)} requirement(s), baseline {str(baseline['head'])[:7]}")
    print(f"brief: {handoff_dir(repo) / BRIEF_FILE}")
    return 0


def cmd_arch_done(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = MilestoneStore(repo)
    m = store.current()
    if m is None:
        raise HandoffError("no active milestone")
    mid = str(m["id"])
    arch_changed = [p for p in git_changed(repo) if p.startswith(("docs/architecture.md", "docs/decisions/"))]
    if arch_changed:
        git(repo, "add", *arch_changed)
        git(repo, *GIT_ID, "commit", "-q", "-m", f"{mid}: architecture design", "-m", f"Shop-Architect: {mid}")
    store.mark_architecture_ready()
    print(f"{mid}: architecture recorded (state: design-review)")
    print("next: run AGY-Claude Design Review, then `client_tool.py design-ok`")
    return 0


def cmd_design_ok(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = MilestoneStore(repo)
    m = store.current()
    if m is None:
        raise HandoffError("no active milestone")
    mid = str(m["id"])
    baseline = snapshot_baseline(repo)
    note = f"# Design Review — {mid}\n\n**Reviewer:** `AGY-Claude`\n**Status:** APPROVED\n\n{a.note}\n" if a.note else ""
    store.mark_design_reviewed(baseline, note)
    print(f"{mid}: design reviewed (state: ready-for-shop)")
    print("next: open in Antigravity (AGY-Gemini Orchestrator) and run /craft")
    return 0


def run_verify_checks(repo: Path, store: MilestoneStore, sroot: Path) -> Dict[str, object]:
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
        suite_ok, suite_lines = run_suite(repo, app.suite)

    scenario_ok = False
    scenario_passed: List[str] = []
    scenario_failed: List[str] = []
    if app is not None:
        mids = store.done_ids() + [mid]
        v_res = run_verify(repo, sroot, mids, app, rnd)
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
    store = MilestoneStore(repo)
    sroot = scenarios_root(repo, a.scenarios_dir)
    summary = run_verify_checks(repo, store, sroot)
    if a.json:
        print(json.dumps(summary, indent=2))
    else:
        _print_verify_text(summary)
    return 0 if summary["ok"] else 1


def cmd_accept(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = MilestoneStore(repo)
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
    git(repo, *GIT_ID, "commit", "-q", "--allow-empty", "-m", f"{mid}: accept milestone", "-m", f"Client-Accepted: {mid}")
    store.accept(a.note or "")
    nxt = store.current()
    if nxt is None:
        print(f"accepted {mid}; all milestones complete")
    else:
        print(f"accepted {mid}; next milestone: {nxt['id']} ({nxt['outcome']})")
    return 0


def cmd_reject(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    store = MilestoneStore(repo)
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
    store = MilestoneStore(repo)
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
            "architect_needed": bool(m.get("architect_needed")),
            "arch_health_due": bool(m.get("arch_health_due")),
        },
        "handoff_dir": HANDOFF_DIR,
    }
    if a.json:
        print(json.dumps(payload, indent=2))
    elif m is None:
        print(f"{store.slug}: done ({len(store.done_ids())}/{len(store.milestones)} milestones accepted)")
    else:
        actor = {
            "spec": "Claude Code (PM/BA)",
            "scenarios": "Claude Code (QA)",
            "architect": "AGY-Gemini (Carbon High Architect)",
            "design-review": "AGY-Claude (Design Review)",
            "ready-for-shop": "AGY-Gemini (Orchestrator: Neon+Helium)",
            "rejected": "AGY-Gemini (Orchestrator /remediate)",
            "delivered": "Claude Code (verify + Final Judge)",
        }.get(str(m["state"]), "user")
        print(f"{store.slug}: {m['id']} ({m['state']}, round {m['round']}/{m['max_rounds']}) — {m['outcome']}")
        print(f"next actor: {actor}")
    return 0


def cmd_map(a: argparse.Namespace) -> int:
    repo = _check_product_repo(Path(a.repo))
    text = generate_map(repo)
    atomic_write_text(repo / MAP_PATH, text)
    print(f"wrote {MAP_PATH} ({len(text.splitlines())} lines)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="client_tool.py", description="Client (Claude PM/BA/QA) .handoff/ CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_init = sub.add_parser("init")
    s_init.add_argument("charter")
    s_init.add_argument("dest")
    s_init.add_argument("--scenarios-dir")
    s_init.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS)

    s_mig = sub.add_parser("migrate")
    s_mig.add_argument("repo")
    s_mig.add_argument("--scenarios-dir")
    s_mig.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS)

    s_prep = sub.add_parser("prepare")
    s_prep.add_argument("repo")
    s_prep.add_argument("--scenarios-dir")
    arch_grp = s_prep.add_mutually_exclusive_group()
    arch_grp.add_argument("--architect", action="store_true")
    arch_grp.add_argument("--no-architect", action="store_true")

    s_arch = sub.add_parser("arch-done")
    s_arch.add_argument("repo")

    s_dok = sub.add_parser("design-ok")
    s_dok.add_argument("repo")
    s_dok.add_argument("--note")

    s_ver = sub.add_parser("verify")
    s_ver.add_argument("repo")
    s_ver.add_argument("--scenarios-dir")
    s_ver.add_argument("--json", action="store_true")

    s_acc = sub.add_parser("accept")
    s_acc.add_argument("repo")
    s_acc.add_argument("--note")

    s_rej = sub.add_parser("reject")
    s_rej.add_argument("repo")
    grp = s_rej.add_mutually_exclusive_group(required=True)
    grp.add_argument("--verdict-file")
    grp.add_argument("--reason")

    s_st = sub.add_parser("status")
    s_st.add_argument("repo")
    s_st.add_argument("--json", action="store_true")

    s_map = sub.add_parser("map")
    s_map.add_argument("repo")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return {
            "init": cmd_init,
            "migrate": cmd_migrate,
            "prepare": cmd_prepare,
            "arch-done": cmd_arch_done,
            "design-ok": cmd_design_ok,
            "verify": cmd_verify,
            "accept": cmd_accept,
            "reject": cmd_reject,
            "status": cmd_status,
            "map": cmd_map,
        }[a.cmd](a)
    except HandoffError as exc:
        print(f"client-kit: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
