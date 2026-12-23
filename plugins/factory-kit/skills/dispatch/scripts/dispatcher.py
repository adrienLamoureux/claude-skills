#!/usr/bin/env python3
"""factory-kit autonomous outer loop.

Drives the strict black-box Client <-> Engineering Orchestrator contract:
  - Client (`Claude Code`): writes behavioral milestone specs (docs/spec.md),
    independent hidden acceptance scenarios (<repo>.scenarios/<mid>/), verifies
    deliveries, and accepts or rejects milestones.
  - Engineering Orchestrator (`agy`): invoked as a single opaque call per round.
    Claude Code never assumes or prescribes internal Engineering roles, models,
    or stages.

Writes .factory/state.json, runs.jsonl, verify.jsonl, and notify.log so launchd.py,
track.py, report.py, and the Run Panel all work seamlessly.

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
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agy_guard  # noqa: E402
from factory_tool import GIT_ID, run_verify_checks  # noqa: E402
from handoff import (  # noqa: E402
    ANSWERS_FILE,
    BRIEF_FILE,
    CHARTER_PATH,
    HANDOFF_DIR,
    MAP_PATH,
    MILESTONE_FILE,
    QUESTIONS_FILE,
    RESEARCH_BRIEF_FILE,
    RESEARCH_FILE,
    SPEC_PATH,
    VERDICT_FILE,
    HandoffError,
    MilestoneStore,
    RepoChanged,
    atomic_write_json,
    atomic_write_text,
    extract_requirements,
    factory_dir as _state_dir,
    git,
    git_changed,
    git_toplevel,
    handoff_dir,
    read_own,
    snapshot_baseline,
    strip_env as worker_env,
)
from pause import clear_pause, pause_requested, request_pause  # noqa: E402
from ratchets import append_quality_csv, generate_map  # noqa: E402
from tokens import claude_figures  # noqa: E402
from verify_run import MAX_SCENARIOS, _kill_group, load_manifest, scenarios_root  # noqa: E402

DEFAULT_MIN_QUOTA = 0.15
MAX_STEP_FAILURES = 3
FAILURES_FILE = "failures.json"
CLIENT_TOOLS = "Read,Glob,Grep,Write,Edit"
AGY_TOKENS_SCOPE = "agy main conversation input+output only; no cache reads or helper agents"
COMMAND_LIMITS = (
    " Give every command you run its own time limit, background commands included, and never wait on one "
    "without a limit: a silent hang uses up this whole step."
)
PARTNER_MARKERS = ("partner", "third", "3p", "claude", "anthropic", "gpt", "openai")
_STOP_REQUESTED = False
_SESSION_PGID = 0


def _on_signal(signum: int, frame: object) -> None:
    global _STOP_REQUESTED
    _STOP_REQUESTED = True
    if _SESSION_PGID:
        try:
            os.killpg(_SESSION_PGID, signal.SIGTERM)
        except OSError:
            pass


def _run_session(argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout_s: float) -> subprocess.CompletedProcess:
    """Run one claude or agy session. Over its time limit, it and everything it started is stopped (rc 124)."""
    global _SESSION_PGID
    with subprocess.Popen(
        list(argv), cwd=str(cwd), env=dict(env), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
    ) as proc:
        _SESSION_PGID = proc.pid
        try:
            out, err = proc.communicate(timeout=timeout_s)
            return subprocess.CompletedProcess(argv, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            _kill_group(proc.pid)
            return subprocess.CompletedProcess(argv, 124, "", f"stopped after its time limit of {timeout_s:g} s")
        finally:
            _SESSION_PGID = 0


def _step_key(store: MilestoneStore) -> str:
    m = store.current()
    return f"{m['id']}:{m['state']}:{m['round']}" if m else "end"


def _failures(fdir: Path) -> dict:
    data = _read_json(fdir / FAILURES_FILE, {})
    return data if isinstance(data.get("count"), int) else {"key": "", "count": 0}


def _give_up(fdir: Path, slug: str, repo: Path, why: str) -> int:
    """Exit 0, so launchd leaves the run stopped instead of paying for the same failure every few minutes."""
    msg = f"{why} — failed {MAX_STEP_FAILURES} times in a row; fix the cause, then: dispatcher.py reset {repo}"
    _write_state(fdir, slug, "needs-user", msg, failures=MAX_STEP_FAILURES)
    _notify(fdir, slug, "needs-user", msg)
    return 0


def _count_failure(fdir: Path, slug: str, repo: Path, key: str) -> int:
    prev = _failures(fdir)
    count = prev["count"] + 1 if prev.get("key") == key else 1
    why = str(_read_json(fdir / "state.json", {}).get("message") or f"{key} failed")
    atomic_write_json(fdir / FAILURES_FILE, {"key": key, "count": count, "why": why})
    if count >= MAX_STEP_FAILURES:
        return _give_up(fdir, slug, repo, why)
    _write_state(fdir, slug, "stopped", why, failures=count)
    return 1


def _read_json(path: Path, default: dict) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else default
    except (OSError, ValueError):
        return default


def _append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def _notify(fdir: Path, slug: str, kind: str, text: str) -> None:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    line = f"{stamp} factory {slug}: {kind} — {text}"
    with open(fdir / "notify.log", "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line, file=sys.stderr, flush=True)


def _take_request(store: MilestoneStore, fdir: Path, slug: str, conversation_id: str) -> Dict[str, object]:
    """After an Engineering session: take the state it asks for and write the Client's record back over the rest."""
    store.reload()
    if store.ignored:
        _notify(fdir, slug, "record-restored", f"Engineering changed {HANDOFF_DIR}/{MILESTONE_FILE} beyond its state; ignored")
    m = store.current()
    if m is None:
        raise HandoffError("no active milestone")
    m["engineering_conversation_id"] = conversation_id
    store.save()
    return m


def _write_state(
    fdir: Path,
    slug: str,
    status: str,
    message: str,
    *,
    step: Optional[dict] = None,
    failures: int = 0,
    usage: Optional[dict] = None,
) -> None:
    prev = _read_json(fdir / "state.json", {})
    payload = {
        "version": 1,
        "slug": slug or str(prev.get("slug") or ""),
        "status": status,
        "message": message,
        "step": step,
        "script": None,
        "last_beat": time.time(),
        "pausable": True,
        "limits": {},
        "usage": usage if usage is not None else (prev.get("usage") if isinstance(prev.get("usage"), dict) else {}),
        "failures": failures,
    }
    atomic_write_json(fdir / "state.json", payload)


def _acquire_lock(fdir: Path):
    fdir.mkdir(parents=True, exist_ok=True)
    fh = open(fdir / "lock", "a+", encoding="utf-8")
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


def _extract_group_buckets(groups: object) -> List[dict]:
    out: List[dict] = []
    if not isinstance(groups, list):
        return out
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_name = group.get("name")
        buckets = group.get("buckets") or group.get("windows") or []
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            win = dict(bucket)
            if "pool" not in win and isinstance(group_name, str):
                win["pool"] = group_name
            out.append(win)
    return out


def _extract_windows(data: object) -> List[dict]:
    if isinstance(data, list):
        raw = data
    elif isinstance(data, dict):
        cmd = data.get("command")
        cmd_data = cmd.get("data") if isinstance(cmd, dict) else None
        top_data = data.get("data")
        groups = (
            cmd_data.get("groups") if isinstance(cmd_data, dict) and isinstance(cmd_data.get("groups"), list)
            else top_data.get("groups") if isinstance(top_data, dict) and isinstance(top_data.get("groups"), list)
            else data.get("groups") if isinstance(data.get("groups"), list)
            else None
        )
        if groups is not None:
            return _extract_group_buckets(groups)
        if "remaining_fraction" in data:
            raw = [data]
        else:
            cand = data.get("windows") or data.get("buckets") or []
            raw = list(cand.values()) if isinstance(cand, dict) else cand
    else:
        return []
    return [w for w in raw if isinstance(w, dict)]


def _is_partner_window(win: dict) -> bool:
    fields = [str(win[k]).lower() for k in ("id", "name", "window", "pool", "provider", "model") if isinstance(win.get(k), str)]
    hay = " ".join(fields)
    return any(marker in hay for marker in PARTNER_MARKERS)


def _quota_reading(data: object) -> Dict[str, dict]:
    """Every window of an `agy usage --json` answer, partner pools included, as kept in runs.jsonl."""
    out: Dict[str, dict] = {}
    for win in _extract_windows(data):
        rem = win.get("remaining_fraction")
        if not isinstance(rem, (int, float)) or isinstance(rem, bool):
            continue
        name = str(win.get("id") or win.get("name") or win.get("window") or "quota")
        if name in out and win.get("pool"):
            name = f"{win['pool']}: {name}"
        out[name] = {"remaining_fraction": rem, "reset_time": win.get("reset_time")}
    return out


def _read_quota(agy_bin: str, base_env: Mapping[str, str]) -> Optional[Dict[str, dict]]:
    """A reading for the record only: None when it cannot be had, never a reason to fail a step."""
    try:
        proc = subprocess.run([agy_bin, "usage", "--json"], capture_output=True, text=True,
                              env=worker_env(base_env), timeout=30, check=False)
        return (_quota_reading(json.loads(proc.stdout)) or None) if proc.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def check_gemini_quota(
    agy_bin: str, min_remaining: float, base_env: Mapping[str, str], reading: Optional[Dict[str, dict]] = None,
) -> Tuple[bool, str, dict]:
    """Gate on native Gemini quota only, never on partner pools. `reading`, if given, is filled with every window."""
    proc = subprocess.run(
        [agy_bin, "usage", "--json"],
        capture_output=True,
        text=True,
        env=worker_env(base_env),
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        return True, f"usage check exited {proc.returncode}; proceeding", {}
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return True, "usage JSON unreadable; proceeding", {}
    if reading is not None:
        reading.update(_quota_reading(data))
    windows_out: Dict[str, dict] = {}
    for win in _extract_windows(data):
        if _is_partner_window(win):
            continue
        rem = win.get("remaining_fraction")
        name = str(win.get("id") or win.get("name") or win.get("window") or "quota")
        if isinstance(rem, (int, float)) and not isinstance(rem, bool):
            windows_out[name] = {"utilization": round(1.0 - float(rem), 4)}
            if rem < min_remaining:
                reset = win.get("reset_time") or "unknown reset"
                return (
                    False,
                    f"low agy gemini quota on {name}: {rem:.2f} < {min_remaining:.2f} (reset: {reset})",
                    {"agy": {"seen_at": time.time(), "windows": windows_out}},
                )
    usage = {"agy": {"seen_at": time.time(), "windows": windows_out}} if windows_out else {}
    return True, "gemini quota ok", usage


def _run_claude(
    claude_bin: str, prompt: str, model: str, effort: str, cwd: Path, timeout_s: int,
    *, write: Sequence[str], read: Sequence[Path] = (),
) -> Tuple[bool, str, dict]:
    """One Client session. `dontAsk` refuses whatever is not listed, so it writes only `write` (absolute paths or `/**`
    globs) and reads only `cwd` and `read`. It loads no project settings: Engineering can write those, hooks included.
    The third value is the session's {"tokens", "cost_usd"}, also for a failed one that reported them."""
    rules = [f"Edit(/{p})" for p in write] + [f"Read(/{p})" for p in read]
    argv = [
        claude_bin, "-p", prompt,
        "--model", model,
        "--effort", effort,
        "--output-format", "json",
        "--permission-mode", "dontAsk",
        "--setting-sources", "",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--tools", CLIENT_TOOLS,
        "--allowedTools", *rules,
    ]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", npm_config_yes="false")
    env.pop("CLAUDE_EFFORT", None)
    env.pop("CLAUDE_CODE_EFFORT_LEVEL", None)
    proc = _run_session(argv, cwd, env, timeout_s)
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        data = None
    figures = claude_figures(data)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[:2000], figures
    if not isinstance(data, dict):
        return True, proc.stdout, figures
    return True, str(data.get("result") or data.get("text") or proc.stdout), figures


def _prepare_agy_sandbox(
    a: argparse.Namespace,
    repo: Path,
    fdir: Path,
    sroot: Path,
    agy_bin: str,
) -> Tuple[Optional[List[str]], bool, Optional[str]]:
    """Return (sandbox_prefix, turbo_enabled, error_msg). Fails closed on error."""
    if a.worker_wrapper:
        return shlex.split(a.worker_wrapper), True, None
    if getattr(a, "no_agy_sandbox", False):
        return [], False, None
    if sys.platform != "darwin":
        return None, False, "built-in AGY sandbox requires macOS sandbox-exec (pass --worker-wrapper or --no-agy-sandbox)"
    try:
        iso = agy_guard.plan(repo, state_dir=fdir, scenarios_dir=sroot)
        profile = agy_guard.write_profile(iso)
        ok_p, why_p = agy_guard.free_probe(iso, profile)
        if not ok_p:
            return None, False, f"AGY sandbox free probe failed: {why_p}"
        if not getattr(a, "skip_canary", False):
            fp = agy_guard.fingerprint(iso, agy_bin)
            if not agy_guard.is_verified(fdir, fp):
                return (
                    None,
                    False,
                    f"AGY sandbox canary not verified for this repo/profile; run: python3 -I {HERE / 'agy_guard.py'} canary {repo}",
                )
        return [agy_guard.sandbox_exec_path(), "-f", str(profile)], True, None
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return None, False, f"AGY sandbox setup failed: {exc}"


def _product_lock(a: argparse.Namespace, repo: Path, fdir: Path, sroot: Path) -> List[str]:
    """The lock for the build, tests and app that Engineering wrote: same choice as for `agy` itself."""
    if a.worker_wrapper:
        return shlex.split(a.worker_wrapper)
    if getattr(a, "no_agy_sandbox", False):
        return []
    return agy_guard.product_lock(repo, state_dir=fdir, scenarios_dir=sroot)


def _run_agy(
    agy_bin: str,
    prompt: str,
    repo: Path,
    *,
    model: Optional[str],
    effort: Optional[str],
    settings: Optional[str],
    sandbox_prefix: Sequence[str] = (),
    turbo: bool = False,
    conversation_id: str,
    timeout_s: int,
) -> Tuple[bool, str, str, Optional[int]]:
    """One Engineering session: (ok, text, conversation id, `usage.total_tokens`). That total is what `agy` reports:
    the main conversation's input and output so far, with no cache reads or helper agents."""
    argv: List[str] = list(sandbox_prefix)
    argv.extend([agy_bin, "-p", prompt, "--no-server", "--output-format", "json"])
    if turbo:
        argv.extend(["--dangerously-skip-permissions", "--mode", "auto"])
    if model:
        argv.extend(["--model", model])
    if effort:
        argv.extend(["--effort", effort])
    if settings:
        argv.extend(["--settings", settings])
    if conversation_id:
        argv.extend(["--conversation", conversation_id])
    proc = _run_session(argv, repo, worker_env(os.environ), timeout_s)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[:2000], conversation_id, None
    new_cid = conversation_id
    text = proc.stdout
    tokens: Optional[int] = None
    try:
        data = json.loads(proc.stdout)
        if isinstance(data, dict):
            text = str(data.get("response") or data.get("result") or data.get("text") or proc.stdout)
            cid = data.get("conversation_id") or data.get("conversationId")
            if isinstance(cid, str) and cid:
                new_cid = cid
            usage = data.get("usage")
            if isinstance(usage, dict) and isinstance(usage.get("total_tokens"), int):
                tokens = usage["total_tokens"]
    except ValueError:
        pass
    return True, text, new_cid, tokens


def _previous_total(fdir: Path, conversation_id: str) -> Optional[int]:
    """The `tokens_total` last recorded for this conversation."""
    try:
        lines = (fdir / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("conversation_id") == conversation_id:
            total = rec.get("tokens_total")
            if isinstance(total, int):
                return total
    return None


def _agy_figures(
    fdir: Path, resumed: str, conversation_id: str, total: Optional[int],
    quota_start: Dict[str, dict], quota_end: Optional[Dict[str, dict]],
) -> dict:
    """The runs.jsonl figures of one Engineering step. `agy` adds its total up across resumes, so `tokens` is the
    difference since the last step of the same conversation; unknown when that step left no total."""
    step = total
    if total is not None and resumed and resumed == conversation_id:
        before = _previous_total(fdir, conversation_id)
        step = None if before is None else total - before if total >= before else total
    return {
        "tokens": step, "tokens_total": total, "tokens_scope": AGY_TOKENS_SCOPE,
        "conversation_id": conversation_id, "quota_start": quota_start or None, "quota_end": quota_end,
        "cost_usd": None,
    }


def _research_prompt(repo: Path, m: Dict[str, object]) -> str:
    return (
        f"Research milestone {m['id']} in {repo}. "
        f"Read {HANDOFF_DIR}/{RESEARCH_BRIEF_FILE}, {CHARTER_PATH}, and {MAP_PATH} (if present). "
        "Do NOT edit product code or contract docs. You own all research methods and sources. "
        f"Write verified findings to {HANDOFF_DIR}/{RESEARCH_FILE} and mark research-done, "
        f"or write concrete options to {HANDOFF_DIR}/{QUESTIONS_FILE} and mark needs-clarification if blocked."
        f"{COMMAND_LIMITS}"
    )


def _spec_prompt(repo: Path, m: Dict[str, object], *, has_research: bool = False) -> str:
    extra = f" Read {HANDOFF_DIR}/{RESEARCH_FILE} first and ground requirements in verified findings." if has_research else ""
    return (
        f"You are the Client PM/BA for {repo}. "
        f"Read {CHARTER_PATH} and {MAP_PATH} (if present).{extra} "
        f"Write {SPEC_PATH} for milestone {m['id']}: {m['outcome']}. "
        "Use numbered behavioral requirements (R1, R2, ...), public interfaces, edge cases, and non-goals. "
        "For UI milestones, include observable UX journeys and loading/empty/error states. "
        "Do NOT prescribe internal architecture, tickets, roles, or file ownership."
    )


def _clarify_prompt(repo: Path, m: Dict[str, object]) -> str:
    return (
        f"You are the Client PM/BA for {repo}. "
        f"Read {HANDOFF_DIR}/{QUESTIONS_FILE}, {CHARTER_PATH}, and {SPEC_PATH} (if present). "
        f"Write clear product/spec resolutions to {HANDOFF_DIR}/{ANSWERS_FILE} (and amend {SPEC_PATH} if needed). "
        f"If a human decision (budget, credentials, legal/ToS, or major scope change) is required, start {HANDOFF_DIR}/{ANSWERS_FILE} with 'NEEDS-USER:' and list the options. "
        "Do NOT prescribe internal Engineering architecture, roles, or models."
    )


def _scenarios_prompt(repo: Path, mdir: Path, m: Dict[str, object]) -> str:
    return (
        f"You are independent Client QA. Read ONLY {repo / CHARTER_PATH} and {repo / SPEC_PATH} (never source code). "
        f"Write black-box stdlib Python checks and scenarios.json (version 1) into {mdir} "
        f"for milestone {m['id']}: {m['outcome']}. "
        f"scenarios.json holds at most {MAX_SCENARIOS} scenarios: cover several requirements in one where needed. "
        'scenarios.json is exactly {"version": 1, "scenarios": [{"id": "greets-by-name", "title": "one line", '
        '"run": "python3 check_greets.py"}]}: lower-case kebab ids, each script directly in that folder. '
        "Scripts must reach the app ONLY through the environment: FACTORY_APP_URL (http apps), or FACTORY_APP_CLI "
        "(cli apps: a command to split on spaces, add arguments to, and run with cwd=os.environ['FACTORY_REPO']). "
        "Never start the app's own files: that would run them outside their lock. "
        "Exit 0 on success; on failure print one `SCENARIO: ...` line on what was seen and exit 1, never source or tracebacks."
    )


def _engineering_prompt(repo: Path, m: Dict[str, object], rejected: bool, *, has_answers: bool = False) -> str:
    ans = f" Also read {HANDOFF_DIR}/{ANSWERS_FILE}." if has_answers else ""
    clarify = (
        f" If blocked by ambiguous or contradictory requirements, write concrete options to "
        f"{HANDOFF_DIR}/{QUESTIONS_FILE} and mark needs-clarification instead of guessing."
    )
    if rejected:
        return (
            f"Remediate milestone {m['id']} (round {m['round']}) in {repo}. "
            f"Read {HANDOFF_DIR}/{BRIEF_FILE} and {HANDOFF_DIR}/{VERDICT_FILE}.{ans} "
            "You own all engineering decisions. Fix root causes cleanly, keep protected files untouched, "
            f"commit your changes, and mark delivered.{clarify}{COMMAND_LIMITS}"
        )
    return (
        f"Deliver milestone {m['id']} in {repo}. "
        f"Read {HANDOFF_DIR}/{BRIEF_FILE}, {CHARTER_PATH}, and {SPEC_PATH}.{ans} "
        f"Work on branch factory/{m['id']}. You own all engineering decisions. "
        f"Write {HANDOFF_DIR}/app.json and {HANDOFF_DIR}/delivery.md, commit cleanly, and mark delivered.{clarify}{COMMAND_LIMITS}"
    )


def _check_same_repo(repo: Path, fdir: Path, lock, store: MilestoneStore) -> None:
    """Raise RepoChanged unless the folder and the record are still the ones this dispatcher opened. The lock file is
    held open, so no new file can take its identity."""
    try:
        here, held = os.stat(fdir / "lock"), os.fstat(lock.fileno())
    except OSError:
        here = held = None
    if here is None or (here.st_dev, here.st_ino) != (held.st_dev, held.st_ino):
        raise RepoChanged(f"{repo} was replaced or removed while this dispatcher ran")
    store.check_unchanged()


def _step_once(
    a: argparse.Namespace, repo: Path, fdir: Path, store: MilestoneStore, sroot: Path, guard: Callable[[], None],
) -> str:
    """Execute one state transition. Returns: continue | waiting | quota-paused | needs-user | done | failed."""
    slug = a.slug or store.slug
    m = store.current()
    if m is None:
        clear_pause(fdir)
        done_n = len(store.done_ids())
        _write_state(fdir, slug, "done", f"{done_n} milestones accepted")
        _notify(fdir, slug, "done", f"{done_n} milestones accepted")
        return "done"

    state = str(m["state"])
    mid = str(m["id"])
    rnd = int(m["round"])

    if state == "needs-user":
        msg = f"{mid} needs user intervention (see {HANDOFF_DIR}/{VERDICT_FILE})"
        _write_state(fdir, slug, "needs-user", msg)
        _notify(fdir, slug, "needs-user", msg)
        return "needs-user"

    if state == "research":
        if a.mode == "interactive":
            msg = f"{mid} (research) ready for Antigravity Orchestrator: run /research"
            _write_state(fdir, slug, "stopped", msg)
            print(f"factory: {msg}")
            print(f"brief: {handoff_dir(repo) / RESEARCH_BRIEF_FILE}")
            return "waiting"
        agy_bin = _resolve_bin(a.agy, "FACTORY_AGY", "agy")
        sb_prefix, turbo, sb_err = _prepare_agy_sandbox(a, repo, fdir, sroot, agy_bin)
        if sb_err:
            _write_state(fdir, slug, "needs-user", sb_err)
            _notify(fdir, slug, "sandbox-refused", sb_err)
            print(f"factory: {sb_err}", file=sys.stderr)
            return "needs-user"
        quota_start: Dict[str, dict] = {}
        ok_q, reason, usage = check_gemini_quota(agy_bin, a.min_quota, os.environ, quota_start)
        if not ok_q:
            _write_state(fdir, slug, "sleeping", f"paused: {reason}", usage=usage)
            print(f"factory: paused — {reason}")
            return "quota-paused"
        key = f"{mid}:research:{rnd}"
        started = time.time()
        _write_state(
            fdir, slug, "running", f"researching {mid}",
            step={"key": key, "kind": "research", "ticket": mid, "role": "engineering",
                  "model": a.agy_model or "orchestrator", "effort": a.agy_effort or "",
                  "attempt": rnd, "started": started},
            usage=usage,
        )
        ok, out, new_cid, tokens = _run_agy(
            agy_bin,
            _research_prompt(repo, m),
            repo,
            model=a.agy_model,
            effort=a.agy_effort,
            settings=a.agy_settings,
            sandbox_prefix=sb_prefix or (),
            turbo=turbo,
            conversation_id=str(m.get("engineering_conversation_id") or ""),
            timeout_s=a.step_timeout_s,
        )
        quota_end = _read_quota(agy_bin, os.environ)
        guard()
        figures = _agy_figures(
            fdir, str(m.get("engineering_conversation_id") or ""), new_cid, tokens, quota_start, quota_end
        )
        _append_jsonl(fdir / "runs.jsonl", {
            "key": key, "ticket": mid, "role": "engineering", "backend": "agy",
            "model": a.agy_model or "orchestrator", "effort": a.agy_effort or "",
            "attempt": rnd, "start": started, "end": time.time(),
            "outcome": "progressed" if ok else "failed", **figures,
        })
        m = _take_request(store, fdir, slug, new_cid)
        if not ok:
            _write_state(fdir, slug, "stopped", f"research failed for {mid}", failures=1)
            _notify(fdir, slug, "step-failed", f"{key}: {out[:160]}")
            return "failed"
        if m.get("state") == "needs-clarification" and (handoff_dir(repo) / QUESTIONS_FILE).is_file():
            return "continue"
        if (handoff_dir(repo) / RESEARCH_FILE).is_file():
            if m.get("state") != "research-done":
                store.mark_state("research-done")
            return "continue"
        _write_state(fdir, slug, "stopped", f"research did not write {HANDOFF_DIR}/{RESEARCH_FILE}: {out[:200]}", failures=1)
        return "failed"

    if state == "research-done":
        store.mark_state("spec")
        return "continue"

    if state == "spec":
        key = f"{mid}:spec:{rnd}"
        started = time.time()
        _write_state(
            fdir, slug, "running", f"writing spec for {mid}",
            step={"key": key, "kind": "spec", "ticket": mid, "role": "client-pm", "model": "opus",
                  "effort": "high", "attempt": rnd, "started": started},
        )
        claude_bin = _resolve_bin(a.claude, "FACTORY_CLAUDE", "claude")
        has_research = (handoff_dir(repo) / RESEARCH_FILE).is_file()
        ok, out, figures = _run_claude(
            claude_bin, _spec_prompt(repo, m, has_research=has_research), "opus", "high", repo, a.step_timeout_s,
            write=[str(repo / SPEC_PATH)],
        )
        guard()
        _append_jsonl(fdir / "runs.jsonl", {
            "key": key, "ticket": mid, "role": "client-pm", "backend": "claude", "model": "opus",
            "effort": "high", "attempt": rnd, "start": started, "end": time.time(),
            "outcome": "progressed" if ok else "failed", **figures,
        })
        if not ok:
            _write_state(fdir, slug, "stopped", f"spec failed for {mid}", failures=1)
            _notify(fdir, slug, "step-failed", f"{key}: {out[:160]}")
            return "failed"
        if not (repo / SPEC_PATH).is_file():
            _write_state(fdir, slug, "stopped", f"spec did not write {SPEC_PATH}: {out[:200]}", failures=1)
            return "failed"
        if not extract_requirements((repo / SPEC_PATH).read_text(encoding="utf-8")):
            _write_state(fdir, slug, "stopped", f"{SPEC_PATH} has no R1.. requirements", failures=1)
            return "failed"
        store.mark_state("scenarios")
        return "continue"

    if state == "scenarios":
        key = f"{mid}:scenarios:{rnd}"
        started = time.time()
        mdir = sroot / mid
        mdir.mkdir(parents=True, exist_ok=True)
        _write_state(
            fdir, slug, "running", f"writing scenarios for {mid}",
            step={"key": key, "kind": "scenarios", "ticket": mid, "role": "client-qa", "model": "sonnet",
                  "effort": "medium", "attempt": rnd, "started": started},
        )
        claude_bin = _resolve_bin(a.claude, "FACTORY_CLAUDE", "claude")
        prompt = _scenarios_prompt(repo, mdir, m)
        for last_try in (False, True):
            ok, out, figures = _run_claude(
                claude_bin, prompt, "sonnet", "medium", mdir, a.step_timeout_s,
                write=[f"{mdir.resolve()}/**"], read=[repo / CHARTER_PATH, repo / SPEC_PATH],
            )
            guard()
            invalid = None
            if ok:
                try:
                    load_manifest(mdir)
                except HandoffError as exc:
                    invalid = exc
            _append_jsonl(fdir / "runs.jsonl", {
                "key": key, "ticket": mid, "role": "client-qa", "backend": "claude", "model": "sonnet",
                "effort": "medium", "attempt": rnd, "start": started, "end": time.time(),
                "outcome": "progressed" if ok and invalid is None else "failed", **figures,
            })
            if not ok:
                _write_state(fdir, slug, "stopped", f"scenarios failed for {mid}", failures=1)
                _notify(fdir, slug, "step-failed", f"{key}: {out[:160]}")
                return "failed"
            if invalid is None:
                break
            if last_try:
                raise invalid
            _notify(fdir, slug, "scenarios-retry", f"{key}: {str(invalid)[:160]}")
            prompt = (f"{_scenarios_prompt(repo, mdir, m)} Your files already in that folder were refused: "
                      f"{str(invalid)[:400]}. Fix them.")
            started = time.time()
        changed = [p for p in git_changed(repo) if p.startswith("docs/")]
        if changed:
            git(repo, "add", *changed)
            git(repo, *GIT_ID, "commit", "-q", "-m", f"{mid}: client spec", "-m", f"Factory-Spec: {mid}")
        reqs = extract_requirements((repo / SPEC_PATH).read_text(encoding="utf-8"))
        store.prepare_handoff(reqs, snapshot_baseline(repo))
        return "continue"

    if state in ("ready-for-engineering", "ready-for-shop", "rejected"):
        rejected = state == "rejected"
        if a.mode == "interactive":
            skill = "/remediate" if rejected else "/craft"
            msg = f"{mid} ({state}, round {rnd}) ready for Antigravity Orchestrator: run {skill}"
            _write_state(fdir, slug, "stopped", msg)
            print(f"factory: {msg}")
            print(f"brief: {handoff_dir(repo) / BRIEF_FILE}")
            return "waiting"
        agy_bin = _resolve_bin(a.agy, "FACTORY_AGY", "agy")
        sb_prefix, turbo, sb_err = _prepare_agy_sandbox(a, repo, fdir, sroot, agy_bin)
        if sb_err:
            _write_state(fdir, slug, "needs-user", sb_err)
            _notify(fdir, slug, "sandbox-refused", sb_err)
            print(f"factory: {sb_err}", file=sys.stderr)
            return "needs-user"
        quota_start: Dict[str, dict] = {}
        ok_q, reason, usage = check_gemini_quota(agy_bin, a.min_quota, os.environ, quota_start)
        if not ok_q:
            _write_state(fdir, slug, "sleeping", f"paused: {reason}", usage=usage)
            print(f"factory: paused — {reason}")
            return "quota-paused"
        key = f"{mid}:engineer:{rnd}"
        started = time.time()
        _write_state(
            fdir, slug, "running", f"engineering {mid} (round {rnd})",
            step={"key": key, "kind": "engineer", "ticket": mid, "role": "engineering",
                  "model": a.agy_model or "orchestrator", "effort": a.agy_effort or "",
                  "attempt": rnd, "started": started},
            usage=usage,
        )
        has_answers = (handoff_dir(repo) / ANSWERS_FILE).is_file()
        ok, out, new_cid, tokens = _run_agy(
            agy_bin,
            _engineering_prompt(repo, m, rejected=rejected, has_answers=has_answers),
            repo,
            model=a.agy_model,
            effort=a.agy_effort,
            settings=a.agy_settings,
            sandbox_prefix=sb_prefix or (),
            turbo=turbo,
            conversation_id=str(m.get("engineering_conversation_id") or ""),
            timeout_s=a.step_timeout_s,
        )
        if not ok and a.agy_fallback_model and a.agy_fallback_model != a.agy_model and re.search(
            r"unknown model|model not found|unsupported model|invalid model", out, re.I
        ):
            ok, out, new_cid, tokens = _run_agy(
                agy_bin,
                _engineering_prompt(repo, m, rejected=rejected, has_answers=has_answers),
                repo,
                model=a.agy_fallback_model,
                effort=a.agy_effort,
                settings=a.agy_settings,
                sandbox_prefix=sb_prefix or (),
                turbo=turbo,
                conversation_id=str(m.get("engineering_conversation_id") or ""),
                timeout_s=a.step_timeout_s,
            )
        quota_end = _read_quota(agy_bin, os.environ)
        guard()
        figures = _agy_figures(
            fdir, str(m.get("engineering_conversation_id") or ""), new_cid, tokens, quota_start, quota_end
        )
        _append_jsonl(fdir / "runs.jsonl", {
            "key": key, "ticket": mid, "role": "engineering", "backend": "agy",
            "model": a.agy_model or "orchestrator", "effort": a.agy_effort or "",
            "attempt": rnd, "start": started, "end": time.time(),
            "outcome": "progressed" if ok else "failed", **figures,
        })
        m = _take_request(store, fdir, slug, new_cid)
        if not ok:
            _write_state(fdir, slug, "stopped", f"engineering failed for {mid}", failures=1)
            _notify(fdir, slug, "step-failed", f"{key}: {out[:160]}")
            return "failed"
        if m.get("state") == "needs-clarification" and (handoff_dir(repo) / QUESTIONS_FILE).is_file():
            return "continue"
        store.mark_state("delivered")
        return "continue"

    if state == "needs-clarification":
        key = f"{mid}:clarify:{rnd}"
        started = time.time()
        _write_state(
            fdir, slug, "running", f"answering clarification for {mid}",
            step={"key": key, "kind": "clarify", "ticket": mid, "role": "client-pm", "model": "opus",
                  "effort": "high", "attempt": rnd, "started": started},
        )
        claude_bin = _resolve_bin(a.claude, "FACTORY_CLAUDE", "claude")
        ok, out, figures = _run_claude(
            claude_bin, _clarify_prompt(repo, m), "opus", "high", repo, a.step_timeout_s,
            write=[str(handoff_dir(repo) / ANSWERS_FILE), str(repo / SPEC_PATH)],
        )
        guard()
        _append_jsonl(fdir / "runs.jsonl", {
            "key": key, "ticket": mid, "role": "client-pm", "backend": "claude", "model": "opus",
            "effort": "high", "attempt": rnd, "start": started, "end": time.time(),
            "outcome": "progressed" if ok else "failed", **figures,
        })
        if not ok:
            _write_state(fdir, slug, "stopped", f"clarification failed for {mid}", failures=1)
            _notify(fdir, slug, "step-failed", f"{key}: {out[:160]}")
            return "failed"
        ans_raw = read_own(handoff_dir(repo) / ANSWERS_FILE, limit=4 << 20)
        answers_text = ans_raw.decode("utf-8", errors="replace") if ans_raw else ""
        if not answers_text.strip():
            _write_state(fdir, slug, "stopped", f"clarification did not write {HANDOFF_DIR}/{ANSWERS_FILE}: {out[:200]}", failures=1)
            return "failed"
        if answers_text.lstrip().startswith("NEEDS-USER:"):
            store.mark_state("needs-user")
            msg = f"{mid} clarification escalated to user (see {HANDOFF_DIR}/{ANSWERS_FILE})"
            _write_state(fdir, slug, "needs-user", msg)
            _notify(fdir, slug, "needs-user", msg)
            return "needs-user"
        changed = [p for p in git_changed(repo) if p.startswith("docs/")]
        if changed:
            git(repo, "add", *changed)
            git(repo, *GIT_ID, "commit", "-q", "-m", f"{mid}: client spec clarification", "-m", f"Factory-Spec-Clarification: {mid}")
        spec_file = repo / SPEC_PATH
        reqs = extract_requirements(spec_file.read_text(encoding="utf-8")) if spec_file.is_file() else None
        next_state = "ready-for-engineering" if spec_file.is_file() else "research"
        store.record_answers(answers_text, requirements=reqs, baseline=snapshot_baseline(repo), next_state=next_state)
        return "continue"

    if state == "delivered":
        key = f"{mid}:verify:{rnd}"
        _write_state(fdir, slug, "running", f"verifying {mid} (round {rnd})")
        summary = run_verify_checks(repo, store, sroot, _product_lock(a, repo, fdir, sroot))
        guard()
        sc = summary.get("scenarios", {}) if isinstance(summary.get("scenarios"), dict) else {}
        passed = sc.get("passed", []) if isinstance(sc.get("passed"), list) else []
        failed_lines = sc.get("failed_lines", []) if isinstance(sc.get("failed_lines"), list) else []
        _append_jsonl(fdir / "verify.jsonl", {
            "t": time.time(), "key": key, "milestone": mid, "ok": bool(summary["ok"] and not summary["dirty"]),
            "passed": len(passed), "failed": failed_lines,
        })
        if summary["ok"] and not summary["dirty"]:
            atomic_write_text(repo / MAP_PATH, generate_map(repo))
            rat = summary.get("ratchets", {}) if isinstance(summary.get("ratchets"), dict) else {}
            append_quality_csv(
                handoff_dir(repo) / "quality.csv",
                mid,
                rnd,
                rat.get("metrics", {}) if isinstance(rat.get("metrics"), dict) else {},
            )
            git(repo, "add", MAP_PATH)
            git(repo, *GIT_ID, "commit", "-q", "--allow-empty", "-m", f"{mid}: accept milestone", "-m", f"Factory-Accepted: {mid}")
            store.accept("Automated Client verify passed all checks.")
            print(f"factory: accepted {mid} (round {rnd})")
            return "continue"
        lines = [f"# Client Verdict — {mid} (round {rnd})", "", "**Status:** REJECTED", ""]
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
        if failed_lines:
            lines += ["", "## Hidden acceptance failures"] + [str(x) for x in failed_lines]
        updated = store.reject("\n".join(lines))
        if updated["state"] == "needs-user":
            msg = f"{mid} reached max rounds ({updated['max_rounds']}); needs-user"
            _write_state(fdir, slug, "needs-user", msg)
            _notify(fdir, slug, "needs-user", msg)
            return "needs-user"
        print(f"factory: rejected {mid}; moving to round {updated['round']}")
        return "continue"

    raise HandoffError(f"unexpected milestone state: {state}")


def cmd_run(a: argparse.Namespace) -> int:
    global _STOP_REQUESTED
    _STOP_REQUESTED = False
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    repo = Path(a.repo).resolve()
    if git_toplevel(repo) != repo:
        raise HandoffError(f"{repo} is not a git repository toplevel")
    fdir = _state_dir(repo)
    lock = _acquire_lock(fdir)
    if lock is None:
        print("factory: another dispatcher holds .factory/lock", file=sys.stderr)
        return 75
    try:
        store = MilestoneStore(repo)
        slug = a.slug or store.slug
        sroot = scenarios_root(repo, a.scenarios_dir)
        store.save()  # the record exists before Engineering first runs, also in a project from before 1.0.1
        failed = _failures(fdir)
        if failed["count"] >= MAX_STEP_FAILURES:
            return _give_up(fdir, slug, repo, str(failed.get("why") or failed["key"]))
        _write_state(fdir, slug, "running", "started")
        def guard() -> None:
            _check_same_repo(repo, fdir, lock, store)

        for _ in range(a.max_steps):
            guard()
            if _STOP_REQUESTED:
                _write_state(fdir, slug, "stopped", "stopped by signal")
                return 0
            if pause_requested(fdir):
                msg = f"paused — to go on: launchd.py resume {repo} --slug {slug}"
                _write_state(fdir, slug, "paused", msg)
                _notify(fdir, slug, "paused", msg)
                return 0
            key = _step_key(store)
            try:
                outcome = _step_once(a, repo, fdir, store, sroot, guard)
            except RepoChanged:
                raise
            except (HandoffError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                guard()  # a replaced repo can be why the step raised
                _write_state(fdir, slug, "stopped", f"{key}: {str(exc)[:400]}")
                _notify(fdir, slug, "step-failed", f"{key}: {str(exc)[:160]}")
                outcome = "failed"
            if outcome == "failed" and _STOP_REQUESTED:
                _write_state(fdir, slug, "stopped", "stopped by signal")
                return 0
            if outcome in ("done", "waiting", "quota-paused", "needs-user"):
                return 0
            if outcome == "failed":
                return _count_failure(fdir, slug, repo, key)
            (fdir / FAILURES_FILE).unlink(missing_ok=True)
        _write_state(fdir, slug, "stopped", f"reached max-steps ({a.max_steps})")
        return 0
    except RepoChanged as exc:
        # Exit 0 and write nothing into the folder: it is no longer ours, and launchd must not restart on it.
        print(f"factory: stopped, nothing written: {exc}. Check the repo, then start the dispatcher again.",
              file=sys.stderr, flush=True)
        return 0
    finally:
        lock.close()


def cmd_status(a: argparse.Namespace) -> int:
    repo = Path(a.repo).resolve()
    state_file = repo / ".factory" / "state.json"
    if not state_file.is_file():
        print(f"factory: no state at {state_file}", file=sys.stderr)
        return 2
    print(state_file.read_text(encoding="utf-8"), end="")
    return 0


def cmd_pause(a: argparse.Namespace) -> int:
    repo = Path(a.repo).resolve()
    fdir = repo / ".factory"
    state_file = fdir / "state.json"
    if not state_file.is_file():
        print(f"factory: no run at {fdir}", file=sys.stderr)
        return 2
    state = _read_json(state_file, {})
    if state.get("pausable") is not True:
        print("factory: this run's dispatcher is older than 0.5.0 and cannot pause; reinstall its agent first", file=sys.stderr)
        return 2
    status = state.get("status")
    if status == "done":
        print("nothing to pause: the run is done")
        return 0
    request_pause(fdir)
    step = state.get("step")
    if status == "running" and isinstance(step, dict) and step.get("key"):
        print(f"pause asked: {step['key']} finishes first, then the run stops")
    elif status == "sleeping":
        print("pause asked: the run is waiting and stops within seconds")
    elif status == "running":
        print("pause asked: the run stops before its next session or verify")
    else:
        print("pause asked: no step is running; the run will not start until resume")
    return 0


def cmd_resume(a: argparse.Namespace) -> int:
    repo = Path(a.repo).resolve()
    fdir = repo / ".factory"
    if clear_pause(fdir):
        print("pause cleared")
    else:
        print("no pause was asked")
    return 0


def cmd_reset(a: argparse.Namespace) -> int:
    repo = Path(a.repo).resolve()
    fdir = _state_dir(repo)
    store = MilestoneStore(repo)
    m = store.current()
    if m is not None and m.get("state") == "needs-user":
        store.reopen()
    (fdir / FAILURES_FILE).unlink(missing_ok=True)
    slug = store.slug
    _write_state(fdir, slug, "stopped", "reset", failures=0)
    print(f"factory: reset {slug}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dispatcher.py", description="factory-kit autonomous outer loop")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run")
    r.add_argument("repo")
    r.add_argument("--slug")
    r.add_argument("--mode", choices=("headless", "interactive"), default="headless")
    r.add_argument("--scenarios-dir")
    r.add_argument("--claude")
    r.add_argument("--agy")
    r.add_argument("--agy-model")
    r.add_argument("--agy-fallback-model")
    r.add_argument("--agy-effort")
    r.add_argument("--agy-settings")
    r.add_argument("--worker-wrapper")
    r.add_argument("--no-agy-sandbox", action="store_true", help="Disable macOS Seatbelt sandbox and Turbo flags")
    r.add_argument("--skip-canary", action="store_true", help="Skip canary verification check (still runs Seatbelt + free probe)")
    r.add_argument("--min-quota", type=float, default=DEFAULT_MIN_QUOTA)
    r.add_argument("--max-steps", type=int, default=40)
    r.add_argument("--step-timeout-s", type=int, default=1800)
    r.set_defaults(fn=cmd_run)

    for name, fn in (("status", cmd_status), ("pause", cmd_pause), ("resume", cmd_resume), ("reset", cmd_reset)):
        sp = sub.add_parser(name)
        sp.add_argument("repo")
        sp.set_defaults(fn=fn)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return int(a.fn(a))
    except HandoffError as exc:
        print(f"factory: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
