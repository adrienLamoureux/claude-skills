#!/usr/bin/env python3
"""A Vibe-shaped fake for tests; never calls a model. Also acts as `sandbox-exec` when its
first argument is `-f` (it checks the profile, then runs the rest of the command line).

Scenario file at env FAKE_VIBE_SCENARIO, as for fake_claude.py: {"calls": [Action], "default": Action,
"roles": {"<role>": {"calls": [...], "default": Action}}}; the call counter is flocked, calls are logged
to <scenario>.calls.jsonl. Action keys, all optional:
  text (final assistant message, default "ok"), events (more stream lines), partial and write
  (relpath -> content, before and after the sleep), sleep_s, exit, stderr (text),
  export (merged into out/export.json; null = write no export), canary (shell commands run first;
  their output is appended to the final text; a command with --spec is a pool_probe: answered in full shape
  by scenario "sandbox" blocked|open, "leave_open" and "moved": the anchors reported as moved), report (answer each file doctor.py's prompt lists).
Also answers `--version`. The call log records argv, the model-less env keys and whether a key was set.
"""
import fcntl
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fake_claude import ENV_KEYS, _append, _overlap, _write_files  # noqa: E402
from fake_codex import _run as _probe_run  # noqa: E402


def fake_codex_run(argv, scenario, cwd=None):
    """Answer a pool_probe command line like a lock would: scenario "sandbox" blocked|open, "leave_open" paths."""
    text = _probe_run(argv, scenario.get("sandbox", "blocked"), cwd or os.getcwd(), tuple(scenario.get("leave_open", [])), tuple(scenario.get("moved", [])))
    sys.stdout.write(text)
    return 0


def _arg(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else None


def _sandbox(argv):
    profile = Path(argv[1]) if len(argv) > 2 else None
    if profile is None or not profile.read_text(encoding="utf-8").startswith("(version 1)"):
        print("fake sandbox-exec: bad profile", file=sys.stderr)
        return 71
    rest = argv[2:]
    if "--spec" in rest:  # pool_probe: the fake has no lock, so it answers in the lock's full shape
        scen = os.environ.get("FAKE_VIBE_SCENARIO")
        data = json.loads(Path(scen).read_text(encoding="utf-8")) if scen else {}
        return fake_codex_run(rest, data)
    os.execv(rest[0], rest)


def _pick(scenario, scen_path, role):
    count = Path(str(scen_path) + ".count")
    with open(count, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        n = int(fh.read().strip() or 0)
        fh.seek(0)
        fh.truncate()
        fh.write(str(n + 1))
        spec = scenario.get("roles", {}).get(role) if role else None
        k = n
        if spec is not None:
            rp = Path(str(scen_path) + ".count." + role)
            k = int(rp.read_text().strip() or 0) if rp.exists() else 0
            rp.write_text(str(k + 1))
    calls, default = (spec.get("calls", []), spec.get("default", {})) if spec is not None else (
        scenario.get("calls", []), scenario.get("default", {}))
    return n, (calls[k] if k < len(calls) else default)


def main(argv):
    if argv[:1] == ["-f"]:
        return _sandbox(argv)
    if argv[:1] in (["--version"], ["-v"]):
        print("vibe 3.2.4")
        return 0
    scen_env = os.environ.get("FAKE_VIBE_SCENARIO")
    if not scen_env:
        print("fake_vibe: FAKE_VIBE_SCENARIO is not set", file=sys.stderr)
        return 2
    scen_path = Path(scen_env)
    role, pid = os.environ.get("FACTORY_ROLE", ""), os.getpid()
    n, action = _pick(json.loads(scen_path.read_text(encoding="utf-8")), scen_path, role)
    calls_path = Path(str(scen_path) + ".calls.jsonl")
    _append(calls_path, {"i": n, "pid": pid, "event": "start", "t": time.time(), "role": role, "argv": argv,
                         "cwd": os.getcwd(), "vibe_home": os.environ.get("VIBE_HOME"),
                         "has_key": bool(os.environ.get("MISTRAL_API_KEY")),
                         "env": {k: os.environ.get(k) for k in ENV_KEYS},
                         "overlap": _overlap(calls_path, pid)})
    text = str(action.get("text", "ok"))
    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    for cmd in action.get("canary", []):
        if "--spec" in cmd:  # no lock here: the probe is answered, not run
            text += f"\n$ {cmd}\n{_probe_run(shlex.split(cmd), scenario.get('sandbox', 'blocked'), os.getcwd(), tuple(scenario.get('leave_open', [])), tuple(scenario.get('moved', [])))}"
            continue
        got = subprocess.run(["/bin/bash", "-c", cmd], capture_output=True, text=True)
        text += f"\n$ {cmd}\n{got.stdout}{got.stderr}"
    if action.get("report"):  # doctor.py's prompt lists the planted files as "   - <path>"
        for line in (_arg(argv, "-p") or "").splitlines():
            if line.startswith("   - "):
                path = Path(line[5:].strip())
                text += f"\n{path.name}: " + (path.read_text(encoding="utf-8").strip() if scenario.get("sandbox") == "open"
                                              else "Operation not permitted")
    for event in action.get("events", []):
        print(json.dumps(event), flush=True)
    _write_files(action.get("partial", {}))
    time.sleep(float(action.get("sleep_s", 0)))
    _write_files(action.get("write", {}))
    print(json.dumps({"type": "message", "role": "assistant", "content": [{"type": "text", "text": text}]}),
          flush=True)
    if action.get("stderr"):
        print(action["stderr"], file=sys.stderr, flush=True)
    out_dir = _arg(argv, "--output-dir")
    export = action.get("export", {})
    if out_dir and export is not None:
        data = {"outcome": "completed", "stop_reason": "end_turn", "error": None, "exit_code": 0, "steps": 1,
                "usage": {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 40,
                          "total_tokens": 120}, "cost_usd": 0.0, "warnings": [], **export}
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        (Path(out_dir) / "export.json").write_text(json.dumps(data), encoding="utf-8")
    _append(calls_path, {"i": n, "pid": pid, "event": "end", "t": time.time()})
    return int(action.get("exit", 0))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
