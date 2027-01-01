"""Hidden black-box acceptance scenario runner and app lifecycle manager.

Standard library only, Python 3.9+.
Raw scenario logs stay inside `<scenarios-dir>/<mid>/runs/`; only filtered `SCENARIO: ` and `app: `
lines leave this module so the Engineering Shop never sees hidden test source code or paths.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import nested_repos
from handoff import AppConfig, HandoffError, _write_own_bytes, strip_env

MAX_SCENARIOS = 12
MAX_TITLE_CHARS = 200
SCENARIO_TIMEOUT_S = 60
BUILD_TIMEOUT_S = 300
SUITE_TIMEOUT_S = 300
MANIFEST = "scenarios.json"
SCRIPT_SUFFIXES = (".py", ".js", ".mjs", ".sh")
LINE_PREFIX = "SCENARIO: "
MAX_LINES_PER_SCENARIO = 5
MAX_LINE_CHARS = 200
MAX_FAILURE_LINES = 40
POLL_S = 0.2
KILL_GRACE_S = 3.0
ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@dataclass
class Scenario:
    id: str
    title: str
    run: str


@dataclass
class VerifyResult:
    ok: bool
    passed: List[str]
    failed: List[Dict[str, object]]


def scenarios_root(repo: Path, explicit: Optional[str] = None) -> Path:
    repo = Path(repo).resolve()
    root = Path(explicit).expanduser().resolve() if explicit else repo.parent / f"{repo.name}.scenarios"
    if root == repo or repo in root.parents:
        raise HandoffError(f"scenarios dir {root} must live outside the repo {repo}")
    return root


def _check_run(mdir: Path, sid: str, run: str) -> None:
    try:
        words = shlex.split(run)
    except ValueError as exc:
        raise HandoffError(f"{MANIFEST}: {sid}: invalid run command: {exc}") from None
    if not words:
        raise HandoffError(f"{MANIFEST}: {sid}: empty run command")
    base = mdir.resolve()
    for word in words:
        if not word.endswith(SCRIPT_SUFFIXES):
            continue
        if ".." in Path(word).parts or Path(word).is_absolute():
            raise HandoffError(f"{MANIFEST}: {sid}: script {word} must stay inside {mdir.name}")
        target = (base / word).resolve()
        if base not in target.parents or not target.is_file():
            raise HandoffError(f"{MANIFEST}: {sid}: script {word} does not exist")


def load_manifest(mdir: Path) -> List[Scenario]:
    mdir = Path(mdir)
    path = mdir / MANIFEST
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise HandoffError(f"{MANIFEST} is missing in {mdir.name}") from None
    except (OSError, ValueError) as exc:
        raise HandoffError(f"{MANIFEST} invalid JSON: {exc}") from None
    if not isinstance(data, dict) or data.get("version") != 1:
        raise HandoffError(f'{MANIFEST}: expected {{"version": 1, "scenarios": [...]}}')
    raw = data.get("scenarios")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SCENARIOS:
        raise HandoffError(f'{MANIFEST}: "scenarios" must hold 1..{MAX_SCENARIOS} items')
    out: List[Scenario] = []
    seen = set()
    for i, entry in enumerate(raw, 1):
        if not isinstance(entry, dict):
            raise HandoffError(f"{MANIFEST}: scenario {i} is not an object")
        sid, title, run = entry.get("id"), entry.get("title"), entry.get("run")
        if not isinstance(sid, str) or not ID_RE.match(sid):
            raise HandoffError(f"{MANIFEST}: scenario {i} id must be kebab-case")
        if sid in seen:
            raise HandoffError(f"{MANIFEST}: duplicate scenario id {sid}")
        seen.add(sid)
        if not isinstance(title, str) or not title.strip() or "\n" in title or len(title.strip()) > MAX_TITLE_CHARS:
            raise HandoffError(f"{MANIFEST}: scenario {sid} needs a single-line title <= {MAX_TITLE_CHARS} chars")
        if not isinstance(run, str) or not run.strip():
            raise HandoffError(f"{MANIFEST}: scenario {sid} needs a non-empty run command")
        _check_run(mdir, sid, run)
        out.append(Scenario(id=sid, title=title.strip(), run=run))
    return out


def _kill_group(pgid: int, grace_s: float = KILL_GRACE_S) -> None:
    if pgid <= 1 or pgid == os.getpgrp():
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            break
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass


def _run_group(argv: List[str], timeout_s: float, **kwargs) -> subprocess.CompletedProcess:
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True, **kwargs) as proc:
        try:
            out, err = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_group(proc.pid)
            try:
                out, err = proc.communicate(timeout=KILL_GRACE_S)
            except subprocess.TimeoutExpired as late:
                out, err = late.output or b"", late.stderr or b""
            raise subprocess.TimeoutExpired(argv, timeout_s, output=out, stderr=err) from None
        return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _text(val: object) -> str:
    if val is None:
        return ""
    return val if isinstance(val, str) else val.decode("utf-8", errors="replace")  # type: ignore[union-attr]


def _scenario_lines(output: str) -> List[str]:
    return [ln.rstrip()[:MAX_LINE_CHARS] for ln in output.splitlines() if ln.startswith(LINE_PREFIX)][:MAX_LINES_PER_SCENARIO]


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _ready(url: str) -> bool:
    try:
        with _OPENER.open(url, timeout=2) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except (OSError, ValueError):
        return False


def _cli_command(repo: Path, app: AppConfig, lock: Sequence[str]) -> str:
    """What FACTORY_APP_CLI holds. Locked: a small script in .factory/, which Engineering can neither read nor write."""
    if not lock:
        return app.cli
    script = repo / ".factory" / "app-cli"
    _write_own_bytes(script, f'#!/bin/sh\nexec {shlex.join([*lock, *shlex.split(app.cli)])} "$@"\n'.encode("utf-8"), mode=0o700)
    # Scenario scripts may split this on spaces, so a repo path that has one is written relative to FACTORY_REPO.
    return str(script) if not re.search(r"\s", str(script)) else ".factory/app-cli"


def _start_app(
    repo: Path, app: AppConfig, runs: Path, round_num: int, build_timeout_s: float, lock: Sequence[str] = ()
) -> Tuple[Optional[subprocess.Popen], str]:
    from urllib.parse import urlparse

    parsed = urlparse(app.url)
    host, port = parsed.hostname or "127.0.0.1", parsed.port or 80
    if _port_open(host, port):
        return None, f"app: {host}:{port} already in use"
    log_path = runs / f"app-{round_num}.log"
    with open(log_path, "wb") as log:
        if app.build:
            try:
                built = _run_group([*lock, *shlex.split(app.build)], build_timeout_s, cwd=str(repo), env=strip_env(os.environ),
                                   stdout=log, stderr=subprocess.STDOUT)
            except subprocess.TimeoutExpired:
                return None, f"app: build timed out after {build_timeout_s:g} s"
            except OSError:
                return None, "app: build could not start"
            if built.returncode != 0:
                return None, f"app: build exited {built.returncode}"
        try:
            proc = subprocess.Popen(
                [*lock, *shlex.split(app.start)],
                cwd=str(repo),
                env=strip_env(os.environ),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError:
            return None, "app: start command could not run"
    target = app.url + app.ready
    t0 = time.monotonic()
    while True:
        if _ready(target):
            return proc, ""
        elapsed = time.monotonic() - t0
        if elapsed >= app.ready_timeout_s or proc.poll() is not None:
            _kill_group(proc.pid)
            try:
                proc.wait(timeout=KILL_GRACE_S)
            except (subprocess.TimeoutExpired, OSError):
                pass
            return None, f"app: not ready at {app.url} after {round(elapsed)} s"
        time.sleep(POLL_S)


def run_command(folder: Path, cmd: str, timeout_s: float, lock: Sequence[str] = ()) -> Tuple[Optional[int], str]:
    """(exit code, whole output) of `cmd` in `folder`. The code is None when it timed out or did not start, and the text
    then says which."""
    try:
        proc = _run_group(
            [*lock, *shlex.split(cmd)],
            timeout_s,
            cwd=str(folder),
            env=strip_env(os.environ),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
    except subprocess.TimeoutExpired:
        return None, f"suite timed out after {timeout_s:g} s"
    except OSError as exc:
        return None, f"suite could not start: {exc}"
    finally:
        nested_repos.refuse(folder)
    return proc.returncode, _text(proc.stdout)


def run_suite(repo: Path, cmd: str, timeout_s: float = SUITE_TIMEOUT_S, lock: Sequence[str] = ()) -> Tuple[bool, List[str]]:
    if not cmd:
        return True, []
    code, output = run_command(repo, cmd, timeout_s, lock)
    if code == 0:
        return True, []
    if code is None:
        return False, [output]
    tail = [ln.rstrip()[:MAX_LINE_CHARS] for ln in output.splitlines() if ln.strip()][-15:]
    return False, tail or [f"suite exited {code}"]


def _run_scenario(mdir: Path, run: str, env: Dict[str, str], timeout_s: float, log: Path) -> Optional[List[str]]:
    try:
        proc = _run_group(
            shlex.split(run),
            timeout_s,
            cwd=str(mdir),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except subprocess.TimeoutExpired as exc:
        log.write_text(_text(exc.stdout) + _text(exc.stderr), encoding="utf-8")
        return [f"{LINE_PREFIX}timed out after {timeout_s:g} s"]
    except OSError as exc:
        log.write_text(str(exc), encoding="utf-8")
        return [f"{LINE_PREFIX}could not start"]
    out = _text(proc.stdout) + "\n" + _text(proc.stderr)
    log.write_text(out, encoding="utf-8")
    if proc.returncode == 0:
        return None
    return _scenario_lines(out) or [f"{LINE_PREFIX}exited {proc.returncode}"]


def run_verify(
    repo: Path,
    root: Path,
    mids: List[str],
    app: AppConfig,
    round_num: int,
    *,
    scenario_timeout_s: float = SCENARIO_TIMEOUT_S,
    build_timeout_s: float = BUILD_TIMEOUT_S,
    lock: Sequence[str] = (),
) -> VerifyResult:
    """Run the hidden checks. `lock` is the command prefix for everything Engineering wrote; the checks run without it."""
    repo, root = Path(repo).resolve(), Path(root).resolve()
    runs = root / mids[-1] / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    passed: List[str] = []
    failed: List[Dict[str, object]] = []
    manifests = []
    for mid in mids:
        try:
            manifests.append((mid, load_manifest(root / mid)))
        except HandoffError as exc:
            failed.append({"id": mid, "title": "scenario manifest", "lines": [f"{LINE_PREFIX}{exc}"[:MAX_LINE_CHARS]]})
    proc: Optional[subprocess.Popen] = None
    try:
        env = dict(strip_env(os.environ), FACTORY_REPO=str(repo))
        problem = ""
        if app.kind == "http":
            proc, problem = _start_app(repo, app, runs, round_num, build_timeout_s, lock)
            env["FACTORY_APP_URL"] = app.url
            nested_repos.refuse(repo)  # the build and the start ran: a check may call git
        if app.cli:
            env["FACTORY_APP_CLI"] = _cli_command(repo, app, lock)
        if problem:
            failed = [{"id": "app", "title": "app start", "lines": [problem]}]
        else:
            for mid, scenarios in manifests:
                mdir = root / mid
                (mdir / "runs").mkdir(parents=True, exist_ok=True)
                for sc in scenarios:
                    lines = _run_scenario(mdir, sc.run, env, scenario_timeout_s, mdir / "runs" / f"{sc.id}-{round_num}.log")
                    nested_repos.refuse(repo)  # the check ran the product
                    if lines is None:
                        passed.append(f"{mid}/{sc.id}")
                    else:
                        failed.append({"id": f"{mid}/{sc.id}", "title": sc.title, "lines": lines})
    finally:
        if proc is not None:
            _kill_group(proc.pid)
            try:
                proc.wait(timeout=5)
            except (subprocess.TimeoutExpired, OSError):
                pass
        nested_repos.refuse(repo)
    result = VerifyResult(ok=not failed, passed=passed, failed=failed)
    (runs / f"verify-{round_num}.json").write_text(
        json.dumps({"round": round_num, "ok": result.ok, "passed": passed, "failed": failed}, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


def failure_lines(result: VerifyResult) -> List[str]:
    out: List[str] = []
    for item in result.failed:
        out.append(f"- {item['id']}: {item['title']}")
        out.extend("  " + str(line) for line in item["lines"])  # type: ignore[union-attr]
    return out[:MAX_FAILURE_LINES]
