#!/usr/bin/env python3
"""Thin deterministic outer loop for Proposition B:

  Claude Code  (Anthropic CLI / Claude Pro)              -> Client: PM / BA / Independent QA / Final Judge
  AGY-Gemini   (Google Antigravity native Gemini bucket) -> Engineering Lead & Crafters:
                                                            Carbon High Architect (deterministic triggers)
                                                            Neon High + Helium Medium Orchestrator Crafters
  AGY-Claude   (Google Antigravity Partner bucket)       -> Engineering Staff Reviewer:
                                                            Design Review, side review, arch health check
                                                            (plus optional Client overflow on 429)

Modes:
  interactive (default): runs Client spec + scenarios + prepare, then stops with exit 0 and
                         prints the prompt for running /craft in Antigravity Orchestrator.
                         Re-run after delivery to verify and accept/reject.
  headless:              runs the same loop end-to-end by calling `agy -p --no-server`
                         (optionally wrapped via --worker-wrapper for OS user / container isolation)
                         with separate native/partner `agy usage --json` quota checks.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from client_tool import GIT_ID, run_verify_checks  # noqa: E402
from handoff import (  # noqa: E402
    ARCH_PATH,
    BRIEF_FILE,
    CHARTER_PATH,
    HANDOFF_DIR,
    MAP_PATH,
    SPEC_PATH,
    VERDICT_FILE,
    HandoffError,
    MilestoneStore,
    atomic_write_text,
    extract_architect_needed,
    extract_requirements,
    git,
    git_changed,
    git_toplevel,
    handoff_dir,
    snapshot_baseline,
)
from ratchets import append_quality_csv, generate_map  # noqa: E402
from verify_run import load_manifest, scenarios_root  # noqa: E402

SECRET_PREFIXES = ("ANTHROPIC_", "CLAUDE", "OPENAI_", "CODEX_", "MISTRAL_", "VIBE_", "AWS_")
SECRET_EXACT = {"GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL", "AGY_ADC_AUTH"}
SECRET_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET")
DEFAULT_MIN_QUOTA = 0.15
PARTNER_MARKERS = ("partner", "third", "claude", "anthropic", "gpt", "openai")
RATE_LIMIT_RE = re.compile(r"rate limit|usage limit|limit reached|too many requests|\b429\b|quota", re.I)
UNKNOWN_MODEL_RE = re.compile(r"unknown model|model not found|unsupported model|invalid model", re.I)


def worker_env(base: Mapping[str, str]) -> Dict[str, str]:
    """Strip credentials, PAYG API keys, and unrelated tool settings before calling a worker."""
    out: Dict[str, str] = {}
    for key, val in base.items():
        if key in SECRET_EXACT:
            continue
        if any(key.startswith(p) for p in SECRET_PREFIXES):
            continue
        if any(key.endswith(s) for s in SECRET_SUFFIXES):
            continue
        out[key] = val
    out["PYTHONDONTWRITEBYTECODE"] = "1"
    out["npm_config_yes"] = "false"
    return out


def acquire_lock(d: Path):
    d.mkdir(parents=True, exist_ok=True)
    fh = open(d / "lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def _resolve_bin(explicit: Optional[str], env_key: str, name: str) -> str:
    cand = explicit or os.environ.get(env_key) or shutil.which(name)
    if not cand or not (os.path.isfile(cand) and os.access(cand, os.X_OK)):
        raise HandoffError(f"executable not found for {name}: {cand or name}")
    return cand


def _is_rate_limit(text: str) -> bool:
    return bool(RATE_LIMIT_RE.search(text or ""))


def _is_unknown_model(text: str) -> bool:
    return bool(UNKNOWN_MODEL_RE.search(text or ""))


def _extract_windows(data: object) -> List[dict]:
    if isinstance(data, list):
        raw = data
    elif isinstance(data, dict):
        if "remaining_fraction" in data:
            raw = [data]
        else:
            cand = data.get("windows") or data.get("buckets") or []
            raw = list(cand.values()) if isinstance(cand, dict) else cand
    else:
        return []
    return [w for w in raw if isinstance(w, dict)]


def _is_partner_window(win: dict) -> bool:
    fields = [str(win[k]).lower() for k in ("name", "window", "pool", "provider", "model") if isinstance(win.get(k), str)]
    hay = " ".join(fields)
    return any(marker in hay for marker in PARTNER_MARKERS)


def check_agy_quota(
    agy_bin: str,
    min_remaining: float,
    base_env: Mapping[str, str],
    pool: str = "gemini",
) -> Tuple[bool, str]:
    """Check remaining quota for `gemini`, `partner`, or `all` buckets.

    Exhausting `partner` never blocks `gemini`, and vice versa. Generic windows with no
    pool qualifier apply to `gemini` (and `all`).
    """
    proc = subprocess.run(
        [agy_bin, "usage", "--json"],
        capture_output=True,
        text=True,
        env=worker_env(base_env),
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        return True, f"usage check exited {proc.returncode}; proceeding"
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return True, "usage JSON unreadable; proceeding"
    for win in _extract_windows(data):
        win_pool = "partner" if _is_partner_window(win) else "gemini"
        if pool != "all" and win_pool != pool:
            continue
        rem = win.get("remaining_fraction")
        if isinstance(rem, (int, float)) and not isinstance(rem, bool) and rem < min_remaining:
            reset = win.get("reset_time") or "unknown reset"
            name = win.get("name") or win.get("window") or "quota"
            return False, f"low agy {win_pool} quota on {name}: {rem:.2f} < {min_remaining:.2f} (reset: {reset})"
    return True, f"{pool} quota ok"


def _run_claude(claude_bin: str, prompt: str, model: str, effort: str, cwd: Path, timeout_s: int) -> Tuple[bool, str]:
    argv = [
        claude_bin, "-p", prompt,
        "--model", model,
        "--effort", effort,
        "--output-format", "json",
        "--permission-mode", "dontAsk",
    ]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", npm_config_yes="false")
    env.pop("CLAUDE_EFFORT", None)
    env.pop("CLAUDE_CODE_EFFORT_LEVEL", None)
    proc = subprocess.run(
        argv,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[:2000]
    try:
        data = json.loads(proc.stdout)
        return True, str(data.get("result") or data.get("text") or proc.stdout)
    except ValueError:
        return True, proc.stdout


def _run_agy(
    agy_bin: str,
    prompt: str,
    repo: Path,
    *,
    model: Optional[str],
    effort: Optional[str],
    settings: Optional[str],
    wrapper: Optional[str],
    conversation_id: str,
    timeout_s: int,
) -> Tuple[bool, str, str]:
    argv: List[str] = []
    if wrapper:
        argv.extend(shlex.split(wrapper))
    argv.extend([agy_bin, "-p", prompt, "--no-server", "--output-format", "json"])
    if model:
        argv.extend(["--model", model])
    if effort:
        argv.extend(["--effort", effort])
    if settings:
        argv.extend(["--settings", settings])
    if conversation_id:
        argv.extend(["--conversation", conversation_id])
    proc = subprocess.run(
        argv,
        cwd=str(repo),
        env=worker_env(os.environ),
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[:2000], conversation_id
    new_cid = conversation_id
    text = proc.stdout
    try:
        data = json.loads(proc.stdout)
        if isinstance(data, dict):
            text = str(data.get("response") or data.get("result") or data.get("text") or proc.stdout)
            cid = data.get("conversation_id") or data.get("conversationId")
            if isinstance(cid, str) and cid:
                new_cid = cid
    except ValueError:
        pass
    return True, text, new_cid


def _spec_prompt(repo: Path, m: Dict[str, object]) -> str:
    return (
        f"You are the Client PM/BA for {repo}. "
        f"Read {CHARTER_PATH} and {MAP_PATH} (if present). "
        f"Write {SPEC_PATH} for milestone {m['id']}: {m['outcome']}. "
        "Use numbered behavioral requirements (R1, R2, ...), public interfaces, edge cases, and non-goals. "
        "Do NOT write internal tickets or file-ownership assignments."
    )


def _scenarios_prompt(repo: Path, mdir: Path, m: Dict[str, object]) -> str:
    return (
        f"You are independent Client QA. Read ONLY {repo / CHARTER_PATH} and {repo / SPEC_PATH} (never source code). "
        f"Write black-box stdlib Python checks and scenarios.json (version 1) into {mdir} "
        f"for milestone {m['id']}: {m['outcome']}. Print `SCENARIO: ...` on failure."
    )


def _architect_prompt(repo: Path, m: Dict[str, object]) -> str:
    return (
        f"You are the Principal Architect (AGY-Gemini Carbon High) for {repo}. "
        f"Read {CHARTER_PATH}, {SPEC_PATH}, and {MAP_PATH} (if present). "
        f"Do NOT write product source code. Write {ARCH_PATH} (<= 100 lines: module boundaries, "
        "data flow, internal contracts, test strategy) and an ADR under docs/decisions/ if structural "
        f"boundaries change for milestone {m['id']}: {m['outcome']}."
    )


def _design_review_prompt(repo: Path, m: Dict[str, object]) -> str:
    return (
        f"You are the AGY-Claude Design Review staff reviewer for {repo}. "
        f"Read ONLY {CHARTER_PATH}, {SPEC_PATH}, and {ARCH_PATH} (do not edit product code). "
        f"Review the architecture for milestone {m['id']}: flag wrong abstractions, over-engineering, "
        "or contract drift. Reply with APPROVED or REVISE followed by concise bullets."
    )


def _craft_prompt(repo: Path, m: Dict[str, object], rejected: bool) -> str:
    if rejected:
        return (
            f"Remediate milestone {m['id']} (round {m['round']}) in {repo}. "
            f"Read {HANDOFF_DIR}/{BRIEF_FILE} and {HANDOFF_DIR}/{VERDICT_FILE}. "
            "Fix root causes cleanly, keep charter/spec/pre-existing tests untouched, "
            "re-run tests and ratchets, and commit your changes."
        )
    return (
        f"Build milestone {m['id']} in {repo}. "
        f"Read {HANDOFF_DIR}/{BRIEF_FILE}, {CHARTER_PATH}, and {SPEC_PATH}. "
        f"Work on branch shop/{m['id']}, write {HANDOFF_DIR}/app.json and {HANDOFF_DIR}/delivery.md, "
        "pass all tests and quality ratchets, and commit your changes."
    )


def _run_client_step(
    a: argparse.Namespace,
    store: MilestoneStore,
    m: Dict[str, object],
    *,
    label: str,
    prompt: str,
    claude_model: str,
    claude_effort: str,
    cwd: Path,
) -> Tuple[str, str]:
    """Run a Client PM/QA step on Pool 1 (`claude`), spilling over to Pool 3 (`agy` partner) on 429."""
    claude_bin = _resolve_bin(a.claude, "CLIENT_CLAUDE", "claude")
    ok, msg = _run_claude(claude_bin, prompt, claude_model, claude_effort, cwd, a.step_timeout_s)
    if ok:
        m["last_client_pool"] = "claude"
        store.save()
        return "ok", msg
    if not (_is_rate_limit(msg) and a.partner_model):
        print(f"shop_loop: {label} failed: {msg}", file=sys.stderr)
        return "failed", msg
    agy_bin = _resolve_bin(a.agy, "CLIENT_AGY", "agy")
    ok_q, reason = check_agy_quota(agy_bin, a.min_partner_quota, os.environ, pool="partner")
    if not ok_q:
        print(f"shop_loop: paused — {reason}")
        return "quota-paused", reason
    effort = a.partner_effort or claude_effort
    p_ok, p_out, _ = _run_agy(
        agy_bin,
        prompt,
        cwd,
        model=a.partner_model,
        effort=effort,
        settings=None,
        wrapper=a.worker_wrapper,
        conversation_id="",
        timeout_s=a.step_timeout_s,
    )
    if not p_ok:
        if _is_unknown_model(p_out):
            print(
                f"shop_loop: {label} partner model {a.partner_model!r} unavailable (rotated?): {p_out}",
                file=sys.stderr,
            )
        else:
            print(f"shop_loop: {label} partner overflow failed: {p_out}", file=sys.stderr)
        return "failed", p_out
    m["last_client_pool"] = "agy-partner"
    store.save()
    return "ok", p_out


def _step_once(a: argparse.Namespace, repo: Path, store: MilestoneStore, sroot: Path) -> str:
    """Execute one state transition. Returns: continue | waiting-for-shop | quota-paused | needs-user | done | failed."""
    m = store.current()
    if m is None:
        return "done"
    state = str(m["state"])
    mid = str(m["id"])

    if state == "needs-user":
        print(f"shop_loop: {mid} needs user intervention (see {HANDOFF_DIR}/{VERDICT_FILE})")
        return "needs-user"

    if state == "spec":
        status, _ = _run_client_step(
            a, store, m, label="spec", prompt=_spec_prompt(repo, m),
            claude_model="opus", claude_effort="high", cwd=repo,
        )
        if status != "ok":
            return status
        if not (repo / SPEC_PATH).is_file():
            print(f"shop_loop: spec did not write {SPEC_PATH}", file=sys.stderr)
            return "failed"
        reqs = extract_requirements((repo / SPEC_PATH).read_text(encoding="utf-8"))
        if not reqs:
            print(f"shop_loop: {SPEC_PATH} has no numbered requirements (R1..)", file=sys.stderr)
            return "failed"
        store.mark_state("scenarios")
        return "continue"

    if state == "scenarios":
        mdir = sroot / mid
        mdir.mkdir(parents=True, exist_ok=True)
        status, _ = _run_client_step(
            a, store, m, label="scenarios", prompt=_scenarios_prompt(repo, mdir, m),
            claude_model="sonnet", claude_effort="medium", cwd=mdir,
        )
        if status != "ok":
            return status
        try:
            load_manifest(mdir)
        except HandoffError as exc:
            print(f"shop_loop: invalid scenarios manifest: {exc}", file=sys.stderr)
            return "failed"
        changed = [p for p in git_changed(repo) if p.startswith("docs/")]
        if changed:
            git(repo, "add", *changed)
            git(repo, *GIT_ID, "commit", "-q", "-m", f"{mid}: client spec", "-m", f"Client-Spec: {mid}")
        spec_text = (repo / SPEC_PATH).read_text(encoding="utf-8")
        reqs = extract_requirements(spec_text)
        spec_arch = extract_architect_needed(spec_text)
        enable_arch = bool(a.architect_model) or spec_arch
        store.prepare_handoff(
            reqs, snapshot_baseline(repo), architect_needed=spec_arch, enable_architect=enable_arch
        )
        return "continue"

    if state == "architect":
        if a.mode == "interactive":
            print(f"shop_loop: {mid} needs Principal Architect design ({ARCH_PATH} + ADR).")
            print(f"Open {repo} in Antigravity as AGY-Gemini (Carbon High) and run: /architect")
            return "waiting-for-shop"
        agy_bin = _resolve_bin(a.agy, "CLIENT_AGY", "agy")
        ok_q, reason = check_agy_quota(agy_bin, a.min_quota, os.environ, pool="gemini")
        if not ok_q:
            print(f"shop_loop: paused — {reason}")
            return "quota-paused"
        ok, out, _ = _run_agy(
            agy_bin,
            _architect_prompt(repo, m),
            repo,
            model=a.architect_model or a.agy_model,
            effort=a.architect_effort,
            settings=a.agy_settings,
            wrapper=a.worker_wrapper,
            conversation_id="",
            timeout_s=a.step_timeout_s,
        )
        if not ok:
            print(f"shop_loop: AGY-Gemini architect failed: {out}", file=sys.stderr)
            return "failed"
        arch_changed = [p for p in git_changed(repo) if p.startswith((ARCH_PATH, "docs/decisions/"))]
        if arch_changed:
            git(repo, "add", *arch_changed)
            git(repo, *GIT_ID, "commit", "-q", "-m", f"{mid}: architecture design", "-m", f"Shop-Architect: {mid}")
        store.mark_architecture_ready()
        return "continue"

    if state == "design-review":
        if a.mode == "interactive":
            print(f"shop_loop: {mid} is ready for AGY-Claude Design Review.")
            print(f"Run AGY-Claude Design Review in Antigravity, then: client_tool.py design-ok {repo}")
            return "waiting-for-shop"
        if not a.review_model:
            store.mark_design_reviewed(snapshot_baseline(repo), "Skipped: no --review-model configured.")
            return "continue"
        agy_bin = _resolve_bin(a.agy, "CLIENT_AGY", "agy")
        ok_q, reason = check_agy_quota(agy_bin, a.min_partner_quota, os.environ, pool="partner")
        if not ok_q:
            print(f"shop_loop: skipping AGY-Claude design-review ({reason}); proceeding to AGY-Gemini craft")
            m["last_design_review_pool"] = "skipped-low-quota"
            store.mark_design_reviewed(snapshot_baseline(repo), f"Skipped: {reason}.")
            return "continue"
        ok, out, _ = _run_agy(
            agy_bin,
            _design_review_prompt(repo, m),
            repo,
            model=a.review_model,
            effort=a.review_effort,
            settings=None,
            wrapper=a.worker_wrapper,
            conversation_id="",
            timeout_s=a.step_timeout_s,
        )
        if not ok:
            if _is_unknown_model(out):
                print(f"shop_loop: skipping AGY-Claude design-review (model {a.review_model!r} unavailable/rotated)")
                m["last_design_review_pool"] = "skipped-rotated"
                store.mark_design_reviewed(snapshot_baseline(repo), f"Skipped: model {a.review_model} unavailable.")
                return "continue"
            print(f"shop_loop: AGY-Claude design-review failed: {out}", file=sys.stderr)
            return "failed"
        m["last_design_review_pool"] = "agy-claude"
        store.mark_design_reviewed(snapshot_baseline(repo), f"# Design Review — {mid} (`AGY-Claude`)\n\n{out}")
        return "continue"

    if state in ("ready-for-shop", "rejected"):
        if a.mode == "interactive":
            skill = "/remediate" if state == "rejected" else "/craft"
            print(f"shop_loop: {mid} ({state}, round {m['round']}) is ready for the Engineering Shop.")
            print(f"Open {repo} in Antigravity (Orchestrator mode) and run: {skill}")
            print(f"Brief: {handoff_dir(repo) / BRIEF_FILE}")
            return "waiting-for-shop"
        agy_bin = _resolve_bin(a.agy, "CLIENT_AGY", "agy")
        ok_q, reason = check_agy_quota(agy_bin, a.min_quota, os.environ, pool="gemini")
        if not ok_q:
            print(f"shop_loop: paused — {reason}")
            return "quota-paused"
        ok, out, new_cid = _run_agy(
            agy_bin,
            _craft_prompt(repo, m, rejected=(state == "rejected")),
            repo,
            model=a.agy_model,
            effort=a.agy_effort,
            settings=a.agy_settings,
            wrapper=a.worker_wrapper,
            conversation_id=str(m.get("shop_conversation_id") or ""),
            timeout_s=a.step_timeout_s,
        )
        if not ok and _is_unknown_model(out) and a.agy_fallback_model and a.agy_fallback_model != a.agy_model:
            print(f"shop_loop: model {a.agy_model!r} unavailable; retrying with fallback {a.agy_fallback_model!r}", file=sys.stderr)
            ok, out, new_cid = _run_agy(
                agy_bin,
                _craft_prompt(repo, m, rejected=(state == "rejected")),
                repo,
                model=a.agy_fallback_model,
                effort=a.agy_effort,
                settings=a.agy_settings,
                wrapper=a.worker_wrapper,
                conversation_id=str(m.get("shop_conversation_id") or ""),
                timeout_s=a.step_timeout_s,
            )
        m["shop_conversation_id"] = new_cid
        store.save()
        if not ok:
            print(f"shop_loop: agy failed: {out}", file=sys.stderr)
            return "failed"
        store.mark_state("delivered")
        return "continue"

    if state == "delivered":
        summary = run_verify_checks(repo, store, sroot)
        if summary["ok"] and not summary["dirty"]:
            atomic_write_text(repo / MAP_PATH, generate_map(repo))
            rat = summary.get("ratchets", {}) if isinstance(summary.get("ratchets"), dict) else {}
            append_quality_csv(
                handoff_dir(repo) / "quality.csv",
                mid,
                int(m["round"]),
                rat.get("metrics", {}) if isinstance(rat.get("metrics"), dict) else {},
            )
            git(repo, "add", MAP_PATH)
            git(repo, *GIT_ID, "commit", "-q", "--allow-empty", "-m", f"{mid}: accept milestone", "-m", f"Client-Accepted: {mid}")
            store.accept("Automated Client verify passed all checks.")
            print(f"shop_loop: accepted {mid} (round {m['round']})")
            return "continue"
        # Build rejection verdict without leaking scenario source.
        lines = [f"# Client Verdict — {mid} (round {m['round']})", "", "**Status:** REJECTED", ""]
        if summary["dirty"]:
            lines += ["## Uncommitted files", "- Commit all changes before delivery."]
        if summary["tamper"]:
            lines += ["", "## Tamper violations"] + [f"- {x}" for x in summary["tamper"]]  # type: ignore[union-attr]
        if summary["package_issues"]:
            lines += ["", "## package.json issues"] + [f"- {x}" for x in summary["package_issues"]]  # type: ignore[union-attr]
        if summary["app_error"]:
            lines += ["", "## app.json error", f"- {summary['app_error']}"]
        rat = summary.get("ratchets", {})
        if isinstance(rat, dict) and rat.get("violations"):
            lines += ["", "## Quality ratchet violations"] + [f"- {x}" for x in rat["violations"]]
        suite = summary.get("suite", {})
        if isinstance(suite, dict) and not suite.get("ok"):
            lines += ["", "## Test suite failures"] + [f"- {x}" for x in suite.get("lines", [])]
        sc = summary.get("scenarios", {})
        if isinstance(sc, dict) and sc.get("failed_lines"):
            lines += ["", "## Hidden acceptance failures"] + [str(x) for x in sc["failed_lines"]]
        updated = store.reject("\n".join(lines))
        if updated["state"] == "needs-user":
            print(f"shop_loop: {mid} reached max rounds ({updated['max_rounds']}); needs-user")
            return "needs-user"
        print(f"shop_loop: rejected {mid}; moving to round {updated['round']}")
        return "continue"

    raise HandoffError(f"unexpected milestone state: {state}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="shop_loop.py", description="Outer loop for Client <-> Engineering Shop")
    p.add_argument("repo")
    p.add_argument("--mode", choices=("interactive", "headless"), default="interactive")
    p.add_argument("--scenarios-dir")
    p.add_argument("--claude")
    p.add_argument("--agy")
    p.add_argument("--agy-model")
    p.add_argument("--agy-fallback-model")
    p.add_argument("--agy-effort")
    p.add_argument("--agy-settings")
    p.add_argument("--architect-model", help="AGY-Gemini model slug for Principal Architect stage (e.g. gemini-4-carbon)")
    p.add_argument("--architect-effort", default="high")
    p.add_argument("--review-model", help="AGY-Claude partner model slug for Design Review stage (e.g. claude-opus-5.5)")
    p.add_argument("--review-effort", default="high")
    p.add_argument("--partner-model", help="Optional AGY-Claude partner model slug for Client overflow")
    p.add_argument("--partner-effort", help="Effort level for AGY partner overflow calls")
    p.add_argument("--worker-wrapper")
    p.add_argument("--min-quota", type=float, default=DEFAULT_MIN_QUOTA)
    p.add_argument("--min-partner-quota", type=float, default=DEFAULT_MIN_QUOTA)
    p.add_argument("--max-steps", type=int, default=24)
    p.add_argument("--step-timeout-s", type=int, default=1800)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        repo = Path(a.repo).resolve()
        if git_toplevel(repo) != repo:
            raise HandoffError(f"{repo} is not a git repository toplevel")
        lock = acquire_lock(handoff_dir(repo))
        if lock is None:
            print("shop_loop: another loop holds .handoff/lock", file=sys.stderr)
            return 75
        try:
            store = MilestoneStore(repo)
            sroot = scenarios_root(repo, a.scenarios_dir)
            for _ in range(a.max_steps):
                outcome = _step_once(a, repo, store, sroot)
                if outcome in ("done", "waiting-for-shop", "quota-paused", "needs-user"):
                    return 0
                if outcome == "failed":
                    return 1
            print(f"shop_loop: reached max-steps ({a.max_steps})")
            return 0
        finally:
            lock.close()
    except HandoffError as exc:
        print(f"shop_loop: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
