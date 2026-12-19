#!/usr/bin/env python3
"""A Claude-shaped fake for tests. Accepts any argv; never calls a real model.

Scenario file at env FAKE_CLAUDE_SCENARIO:
  {"calls": [Action, ...], "default": Action}
Invocation n (0-based, counter in <scenario>.count under flock) uses calls[n],
or default past the end. Action keys, all optional:
  events (list of objects printed as JSON lines), partial (relpath -> content,
  written before the sleep), sleep_s, write (relpath -> content, written after
  the sleep), result (merged into the result event), exit (exit code).
Optional "roles": {"<role>": {"calls": [Action], "default": Action}}: when env
FACTORY_ROLE names a listed role, that role's own counter (<scenario>.count.<role>)
picks calls[k], past the end default, else {}. Otherwise the global counter
decides; it advances on every call. The start record holds "role".
Calls are logged to <scenario>.calls.jsonl (start and end lines).

Run command (self-check is in test_runner.py):
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_runner.py
"""
import fcntl
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

ENV_KEYS = ("CLAUDE_CODE_RETRY_WATCHDOG", "CLAUDE_CODE_RETRY_WATCHDOG_MAX_USAGE_LIMIT_WAIT_MS",
            "KIT_ROUTING", "CLAUDE_EFFORT", "CLAUDE_CODE_EFFORT_LEVEL")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _append(path: Path, obj: dict) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj) + "\n")


def _overlap(calls_path: Path, me: int) -> bool:
    if not calls_path.exists():
        return False
    open_pids: dict[int, bool] = {}
    for line in calls_path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("event") == "start":
            open_pids[rec["pid"]] = True
        elif rec.get("event") == "end":
            open_pids.pop(rec["pid"], None)
    return any(p != me and _alive(p) for p in open_pids)


def _write_files(files: dict) -> None:
    for rel, content in files.items():
        target = Path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def main() -> int:
    scen_env = os.environ.get("FAKE_CLAUDE_SCENARIO")
    if not scen_env:
        print("fake_claude: FAKE_CLAUDE_SCENARIO is not set", file=sys.stderr)
        return 2
    scen_path = Path(scen_env)
    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    count_path = Path(str(scen_path) + ".count")
    calls_path = Path(str(scen_path) + ".calls.jsonl")
    pid = os.getpid()
    with open(count_path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        text = fh.read().strip()
        n = int(text) if text else 0
        fh.seek(0)
        fh.truncate()
        fh.write(str(n + 1))
        fh.flush()
        role = os.environ.get("FACTORY_ROLE", "")
        spec = scenario.get("roles", {}).get(role) if role else None
        k = 0
        if spec is not None:
            role_path = Path(str(scen_path) + ".count." + role)
            k = int(role_path.read_text().strip() or 0) if role_path.exists() else 0
            role_path.write_text(str(k + 1))
        _append(calls_path, {"i": n, "pid": pid, "event": "start", "t": time.time(), "role": role,
                             "argv": sys.argv[1:],
                             "stdin_devnull": os.path.samestat(os.fstat(0), os.stat(os.devnull)),
                             "env": {k: os.environ.get(k) for k in ENV_KEYS},
                             "overlap": _overlap(calls_path, pid)})
    if spec is not None:
        calls, default, n_pick = spec.get("calls", []), spec.get("default", {}), k
    else:
        calls, default, n_pick = scenario.get("calls", []), scenario.get("default", {}), n
    action = calls[n_pick] if n_pick < len(calls) else default

    for event in action.get("events", []):
        print(json.dumps(event), flush=True)
    _write_files(action.get("partial", {}))
    time.sleep(float(action.get("sleep_s", 0)))
    _write_files(action.get("write", {}))
    result = {"type": "result", "subtype": "success", "is_error": False,
              "total_cost_usd": 0.01, "result": "ok"}
    result.update(action.get("result", {}))
    print(json.dumps(result), flush=True)
    _append(calls_path, {"i": n, "pid": pid, "event": "end", "t": time.time()})
    return int(action.get("exit", 0))


if __name__ == "__main__":
    sys.exit(main())
