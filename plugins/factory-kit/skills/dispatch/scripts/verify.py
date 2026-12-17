"""Script verify: run the hidden scenarios of milestones against the running app.

No model is called. An http app is built and started in its own process group,
polled until ready, and always killed afterwards. Raw scenario output stays in
`<root>/<mid>/runs/`; only filtered `SCENARIO:` and `app:` lines are returned.

Run command (self-check is in the test file):
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_verify.py
"""
from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import runner  # noqa: E402
from scenarios import (SCENARIO_TIMEOUT_S, App, ScenarioError, load_manifest)  # noqa: E402

APP_FILE = "app.json"
LINE_PREFIX = "SCENARIO: "
MAX_LINES_PER_SCENARIO = 5
MAX_LINE_CHARS = 200
MAX_FAILURE_LINES = 40
POLL_S = 0.2
KILL_GRACE_S = 3.0
BUILD_TIMEOUT_S = 600


@dataclass
class VerifyResult:
    ok: bool
    passed: list[str]
    failed: list[dict]


def _proc_start(pid: int) -> str:
    """The process start time (`ps -o lstart=`), or "" when the pid is gone or ps fails.

    It survives a re-exec (python3 -> Python.app, npx -> npm exec), unlike the command name.
    """
    if pid <= 0:
        return ""
    try:
        proc = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True,
                              text=True, timeout=10, env=dict(os.environ, TZ="UTC", LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return ""
    return " ".join(proc.stdout.split()) if proc.returncode == 0 else ""


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_orphan_app(root: Path) -> None:
    """Kill the app group a crashed run left in `<root>/app.json`, then remove the file.

    The group dies only when the recorded pid is alive with the recorded start time, so a
    reused pid is left alone. A record without a start time falls back to the argv0 name.
    """
    path = Path(root) / APP_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pid, pgid = int(data["pid"]), int(data["pgid"])
        start, argv0 = str(data.get("start") or ""), str(data.get("argv0") or "")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pid = pgid = 0
        start = argv0 = ""
    if pgid > 1 and pgid != os.getpgrp():
        if start:
            mine = _group_alive(pgid) and _proc_start(pid) == start
        else:
            mine = bool(argv0) and runner.orphan_alive(pid, pgid, argv0)
        if mine:
            runner.kill_group(pgid, KILL_GRACE_S)
    try:
        path.unlink()
    except OSError:
        pass


def _cut(line: str) -> str:
    return line.rstrip()[:MAX_LINE_CHARS]


def _scenario_lines(output: str) -> list[str]:
    lines = [_cut(ln) for ln in output.splitlines() if ln.startswith(LINE_PREFIX)]
    return lines[:MAX_LINES_PER_SCENARIO]


def _text(data: bytes | str | None) -> str:
    if data is None:
        return ""
    return data if isinstance(data, str) else data.decode("utf-8", errors="replace")


def _run_group(argv: list[str], timeout_s: float, **kwargs) -> subprocess.CompletedProcess:
    """Like subprocess.run, but in its own session; a timeout kills the whole group."""
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True, **kwargs) as proc:
        try:
            out, err = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            runner.kill_group(proc.pid, KILL_GRACE_S)
            try:
                out, err = proc.communicate(timeout=KILL_GRACE_S)
            except subprocess.TimeoutExpired as late:
                # a descendant outside the group still holds a pipe: keep what we have
                out, err = late.output or b"", late.stderr or b""
            raise subprocess.TimeoutExpired(argv, timeout_s, output=out, stderr=err) from None
        return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _run_scenario(mdir: Path, run: str, env: dict[str, str], timeout_s: float,
                  log: Path) -> list[str] | None:
    """None when the scenario passed, else its filtered SCENARIO lines."""
    n = f"{timeout_s:g}"
    try:
        proc = _run_group(shlex.split(run), timeout_s, cwd=str(mdir), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired as exc:
        log.write_text(_text(exc.stdout) + _text(exc.stderr), encoding="utf-8")
        return [f"{LINE_PREFIX}timed out after {n} s"]
    except OSError as exc:
        log.write_text(str(exc), encoding="utf-8")
        return [f"{LINE_PREFIX}could not start"]
    out = _text(proc.stdout) + "\n" + _text(proc.stderr)
    log.write_text(out, encoding="utf-8")
    if proc.returncode == 0:
        return None
    return _scenario_lines(out) or [f"{LINE_PREFIX}exited {proc.returncode}"]


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _ready(url: str) -> bool:
    try:
        with _OPENER.open(url, timeout=2) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except (OSError, ValueError):
        return False


def _start_app(repo: Path, root: Path, app: App, runs: Path, round_: int,
               build_timeout_s: float) -> tuple[subprocess.Popen | None, str]:
    """Build and start the http app. Returns (process, "") or (None, failure line)."""
    parsed = urlparse(app.url)
    host, port = parsed.hostname or "127.0.0.1", parsed.port or 80
    if _port_open(host, port):
        return None, f"app: {host}:{port} in use before start"
    log_path = runs / f"app-{round_}.log"
    with open(log_path, "wb") as log:
        if app.build:
            try:
                built = _run_group(shlex.split(app.build), build_timeout_s, cwd=str(repo),
                                   stdout=log, stderr=subprocess.STDOUT)
            except subprocess.TimeoutExpired:
                return None, f"app: build timed out after {build_timeout_s:g} s"
            except OSError:
                return None, "app: build could not start"
            if built.returncode != 0:
                return None, f"app: build exited {built.returncode}"
        argv = shlex.split(app.start)
        try:
            proc = subprocess.Popen(argv, cwd=str(repo), stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError:
            return None, "app: start could not run"
    record = {"pid": proc.pid, "pgid": proc.pid, "argv0": argv[0], "start": _proc_start(proc.pid)}
    (root / APP_FILE).write_text(json.dumps(record), encoding="utf-8")
    return proc, ""


def _wait_ready(proc: subprocess.Popen, app: App) -> str:
    """Poll until a status < 500. Returns "" when ready, else the failure line."""
    target = app.url + app.ready
    t0 = time.monotonic()
    while True:
        if _ready(target):
            return ""
        elapsed = time.monotonic() - t0
        if elapsed >= app.ready_timeout_s or proc.poll() is not None:
            return f"app: not ready at {app.url} after {round(elapsed)} s"
        time.sleep(POLL_S)


def _stop_app(proc: subprocess.Popen | None, root: Path) -> None:
    if proc is not None:
        runner.kill_group(proc.pid, KILL_GRACE_S)
        try:
            proc.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            pass
    try:
        (root / APP_FILE).unlink()
    except OSError:
        pass


def run_verify(repo: Path, root: Path, mids: list[str], app: App, round_: int, *,
               scenario_timeout_s: float = SCENARIO_TIMEOUT_S,
               build_timeout_s: float = BUILD_TIMEOUT_S) -> VerifyResult:
    """Run every scenario of `mids` in order against the app; earlier milestones are regression."""
    repo, root = Path(repo).resolve(), Path(root)
    stop_orphan_app(root)
    runs = root / mids[-1] / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    passed: list[str] = []
    failed: list[dict] = []
    manifests = []
    for mid in mids:
        try:
            manifests.append((mid, load_manifest(root / mid)))
        except ScenarioError as exc:
            failed.append({"id": mid, "title": "scenario manifest", "lines": [_cut(f"{LINE_PREFIX}{exc}")]})
    proc: subprocess.Popen | None = None
    try:
        env = dict(os.environ, FACTORY_REPO=str(repo), PYTHONDONTWRITEBYTECODE="1")
        problem = ""
        if app.kind == "http":
            proc, problem = _start_app(repo, root, app, runs, round_, build_timeout_s)
            if proc is not None:
                problem = _wait_ready(proc, app)
            env["FACTORY_APP_URL"] = app.url
        else:
            env["FACTORY_APP_CLI"] = app.cli
        if problem:
            failed = [{"id": "app", "title": "app start", "lines": [problem]}]
        else:
            for mid, scenarios in manifests:
                mdir = root / mid
                (mdir / "runs").mkdir(parents=True, exist_ok=True)
                for sc in scenarios:
                    lines = _run_scenario(mdir, sc.run, env, scenario_timeout_s,
                                          mdir / "runs" / f"{sc.id}-{round_}.log")
                    if lines is None:
                        passed.append(f"{mid}/{sc.id}")
                    else:
                        failed.append({"id": f"{mid}/{sc.id}", "title": sc.title, "lines": lines})
    finally:
        _stop_app(proc, root)
    result = VerifyResult(ok=not failed, passed=passed, failed=failed)
    (runs / f"verify-{round_}.json").write_text(
        json.dumps({"round": round_, "ok": result.ok, "passed": passed, "failed": failed}, indent=2),
        encoding="utf-8")
    return result


def failure_lines(result: VerifyResult) -> list[str]:
    """`- <id>: <title>` then each line indented by two spaces; at most 40 lines."""
    out: list[str] = []
    for item in result.failed:
        out.append(f"- {item['id']}: {item['title']}")
        out.extend("  " + line for line in item["lines"])
    return out[:MAX_FAILURE_LINES]
