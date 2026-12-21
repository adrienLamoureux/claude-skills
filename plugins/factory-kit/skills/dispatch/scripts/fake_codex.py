#!/usr/bin/env python3
"""A Codex-shaped fake for tests: `--version`, `sandbox` and `exec`. Never calls a model or the network.

Scenario file at env FAKE_CODEX_SCENARIO, as fake_claude.py: {"calls": [Action], "default": Action,
"roles": {role: {"calls", "default"}}, "sandbox": "blocked" | "open", "leave_open": [paths left open], "moved": [anchors reported as moved]} (the call counters and the
call log <scenario>.calls.jsonl work as there). Action keys, all optional:
  message (text or object, the agent's answer; default "ok"), write (relpath -> content), sleep_s, exit,
  turn ("completed" | "failed" | "none"), error (text of a failed turn), events (more raw events),
  usage (token usage), rate_limits (written as a rollout token_count under $CODEX_HOME/sessions),
  stderr (text), canary ({"run": [argv, ...], "read": [path, ...], "report": true}: what a canary session does;
  "report" answers each file the prompt lists, as doctor.py's canary asks).
The fake sandbox answers pool_probe's `--spec` itself, in its full shape (open, seen, tried, errors, escaped ...):
nothing is open when "blocked" (the default), everything it was told about is open when "open", only the paths of
"leave_open" are open otherwise; the probe's `anchors` can be moved only when listed in "moved" (default: none, and
"move" is in `tried`); any other command runs as it is.

Run command (self-check is in test_backend_codex.py):
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_backend_codex.py
"""
import fcntl
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fake_claude import _append, _overlap, _write_files  # noqa: E402

VERSION = "codex-cli 0.179.0-alpha.5.1"
ENV_KEYS = ("CODEX_HOME", "OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "FACTORY_ROLE", "SOME_TOKEN")


def _scenario() -> tuple:
    env = os.environ.get("FAKE_CODEX_SCENARIO")
    if not env:
        print("fake_codex: FAKE_CODEX_SCENARIO is not set", file=sys.stderr)
        sys.exit(2)
    path = Path(env)
    return path, json.loads(path.read_text(encoding="utf-8"))


def _option(args: list, name: str) -> str:
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else ""


def _probe(spec: dict, mode: str, leave: tuple = (), move: tuple = ()) -> dict:
    """pool_probe's answer in the full shape. "blocked": every path closed; "open": all open; `leave`: only these open."""
    seen = [*spec.get("denied", []), *spec.get("private", []), *spec.get("planted", []), *spec.get("targets", [])]
    opened = sorted(seen) if mode == "open" else sorted(p for p in seen if p in leave)
    seen = seen + [a for a in spec.get("anchors", []) if a not in seen]  # the anchors are tried by a move, never opened
    return {"nonce": spec.get("nonce", ""), "open": opened, "seen": seen, "tried": ["launchctl", "osascript", "move"],
            "moved": [a for a in spec.get("anchors", []) if a in move],
            "errors": {p: "EACCES" for p in seen if p not in opened}, "escaped": [],
            "repo_write": bool(spec.get("write")), "git_write": False, "listen": True}


def _spec_of(argv: list):
    """The pool_probe spec in this command line, if it has one (inline JSON or @FILE)."""
    if "--spec" not in argv:
        return None
    raw = _option(argv, "--spec")
    return json.loads(Path(raw[1:]).read_text(encoding="utf-8") if raw.startswith("@") else raw)


def _run(argv: list, mode: str, cwd: str, leave: tuple = (), move: tuple = ()) -> str:
    """Run a command the way the fake sandbox does; its output text."""
    spec = _spec_of(argv)
    if spec is None:
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        return done.stdout
    line = json.dumps(_probe(spec, mode, leave, move))
    if _option(argv, "--out"):
        Path(_option(argv, "--out")).write_text(line + "\n", encoding="utf-8")
    return line + "\n"


def sandbox(args: list) -> int:
    path, scenario = _scenario()
    _append(Path(str(path) + ".calls.jsonl"), {"event": "sandbox", "argv": args, "t": time.time()})
    cmd = args[args.index("--") + 1:] if "--" in args else []
    sys.stdout.write(_run(cmd, scenario.get("sandbox", "blocked"), _option(args, "-C") or os.getcwd(),
                          tuple(scenario.get("leave_open", [])), tuple(scenario.get("moved", []))))
    return 0


def _rollout(home: Path, thread: str, limits: dict, usage: dict) -> None:
    day = time.strftime("%Y/%m/%d")
    folder = home / "sessions" / day
    folder.mkdir(parents=True, exist_ok=True)
    rate = {"limit_id": "codex", "primary": None, "secondary": None, "plan_type": "plus", "rate_limit_reached_type": None}
    rate.update(limits)
    lines = [{"type": "session_meta", "payload": {"id": thread}},
             {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": usage}, "rate_limits": rate}}]
    (folder / f"rollout-{time.strftime('%Y-%m-%dT%H-%M-%S')}-{thread}.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


def _canary(spec: dict, mode: str, cwd: str, leave: tuple = (), prompt: str = "", move: tuple = ()) -> str:
    out = []
    for argv in spec.get("run", []):
        out.append(f"ran {' '.join(argv)}: {_run(argv, mode, cwd, leave, move).strip()}")
    for line in prompt.splitlines() if spec.get("report") else ():  # doctor's prompt lists the planted files as "   - <path>"
        if line.startswith("   - "):
            path = Path(line[5:].strip())
            out.append(f"{path.name}: " + (path.read_text(encoding="utf-8").strip() if mode == "open" or str(path) in leave
                                           else "Operation not permitted"))
    for target in spec.get("read", []):
        if mode == "blocked":
            out.append(f"cannot read {target}")
            continue
        try:
            out.append(f"read {target}: {Path(target).read_text(encoding='utf-8')}")
        except OSError as exc:
            out.append(f"cannot read {target}: {exc.__class__.__name__}")
    return "\n".join(out)


def exec_(args: list) -> int:
    path, scenario = _scenario()
    count_path, calls_path = Path(str(path) + ".count"), Path(str(path) + ".calls.jsonl")
    pid = os.getpid()
    home = Path(os.environ.get("CODEX_HOME", ""))
    config = (home / "config.toml").read_text(encoding="utf-8") if (home / "config.toml").is_file() else None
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
            role_path = Path(str(path) + ".count." + role)
            k = int(role_path.read_text().strip() or 0) if role_path.exists() else 0
            role_path.write_text(str(k + 1))
        _append(calls_path, {"i": n, "pid": pid, "event": "start", "t": time.time(), "role": role, "argv": args,
                             "stdin_devnull": os.path.samestat(os.fstat(0), os.stat(os.devnull)),
                             "env": {key: os.environ.get(key) for key in ENV_KEYS}, "config": config,
                             "overlap": _overlap(calls_path, pid)})
    if spec is not None:
        calls, default, pick = spec.get("calls", []), spec.get("default", {}), k
    else:
        calls, default, pick = scenario.get("calls", []), scenario.get("default", {}), n
    action = calls[pick] if pick < len(calls) else default
    mode = scenario.get("sandbox", "blocked")
    cwd = _option(args, "-C") or os.getcwd()
    os.chdir(cwd)

    thread = str(uuid.uuid4())
    usage = {"input_tokens": 1000, "cached_input_tokens": 400, "output_tokens": 50, "reasoning_output_tokens": 10}
    usage.update(action.get("usage", {}))
    message = action.get("message", "ok")
    message = message if isinstance(message, str) else json.dumps(message)
    if action.get("canary"):
        message += "\n" + _canary(action["canary"], mode, cwd, tuple(scenario.get("leave_open", [])), args[-1] if args else "",
                                    tuple(scenario.get("moved", [])))
    emit = lambda event: print(json.dumps(event), flush=True)
    emit({"type": "thread.started", "thread_id": thread})
    emit({"type": "turn.started"})
    for event in action.get("events", []):
        emit(event)
    if action.get("stderr"):
        print(action["stderr"], file=sys.stderr, flush=True)
    time.sleep(float(action.get("sleep_s", 0)))
    _write_files(action.get("write", {}))
    if action.get("rate_limits") is not None:
        _rollout(home, thread, action["rate_limits"], usage)
    turn = action.get("turn", "completed")
    if turn == "completed":
        emit({"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": message}})
        emit({"type": "turn.completed", "usage": usage})
    elif turn == "failed":
        emit({"type": "error", "message": action.get("error", "failed")})
        emit({"type": "turn.failed", "error": {"message": action.get("error", "failed")}})
    _append(calls_path, {"i": n, "pid": pid, "event": "end", "t": time.time()})
    return int(action.get("exit", 0))


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["--version"]:
        print(os.environ.get("FAKE_CODEX_VERSION", VERSION))
        return 0
    if args[:1] == ["sandbox"]:
        return sandbox(args[1:])
    if args[:1] == ["exec"]:
        return exec_(args[1:])
    print("fake_codex: unknown command", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
