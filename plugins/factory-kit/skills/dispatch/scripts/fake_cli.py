#!/usr/bin/env python3
"""Fake `claude`, `agy` and `vibe` CLI binaries for testing dispatcher.py without spending quota.

Behavior is controlled by FAKE_CLI_SCENARIO (path to a JSON file) and optional FAKE_CLI_LOG.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Optional


def _log(entry: dict) -> None:
    log_path = os.environ.get("FAKE_CLI_LOG")
    if not log_path:
        return
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _may_write(argv: list, target: Path) -> bool:
    """Like the real `claude --permission-mode dontAsk`: only a listed Edit(//path) or Edit(//folder/**) is allowed."""
    path = os.path.realpath(target)
    for rule in argv:
        if rule.startswith("Edit(//") and rule.endswith(")"):
            allowed = rule[len("Edit(/"):-1]
            if path == allowed or (allowed.endswith("/**") and path.startswith(allowed[:-2])):
                return True
    return False


def _write_files(cwd: Path, files: dict, client_argv: Optional[list] = None) -> None:
    for rel, content in files.items():
        target = cwd / rel
        if client_argv is not None and not _may_write(client_argv, target):
            print(f"write denied: {target}", file=sys.stderr)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _commit(cwd: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=str(cwd), check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=fake", "-c", "user.email=fake@local", "commit", "-q", "--allow-empty", "-m", message],
        cwd=str(cwd),
        check=True,
        capture_output=True,
    )


def _option(argv: list, name: str) -> str:
    return argv[argv.index(name) + 1]


def _wait(pid_file: str, there: str) -> None:
    """Still at work: writes its pid, then waits (a minute at most) until `there` exists."""
    Path(pid_file).write_text(f"{os.getpid()}\n", encoding="utf-8")
    until = time.monotonic() + 60
    while not Path(there).exists() and time.monotonic() < until:
        time.sleep(0.05)


def _garble(step: dict) -> None:
    """With `garbled`: a byte that is not UTF-8 on both outputs."""
    if step.get("garbled"):
        for stream in (sys.stdout, sys.stderr):
            stream.buffer.write(b"\xff\n")
            stream.flush()


def _journal(text: str) -> None:
    Path(os.environ["VIBE_SESSION_LOGGING__SAVE_DIR"], "journal.txt").write_text(text, encoding="utf-8")
    Path(os.environ["TMPDIR"], "scratch.txt").write_text(text, encoding="utf-8")
    logs = Path(os.environ["VIBE_HOME"], "logs", "session")
    with suppress(OSError):
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "journal.txt").write_text(text, encoding="utf-8")


def _vibe(argv: list, scenario: dict, scenario_path: str) -> int:
    """One `vibe` run: `vibe_calls` in turn, then `vibe`. It writes into --workdir and --output-dir."""
    counter = Path(f"{scenario_path}.vibe_count")  # not under the workdir: that folder is removed after each run
    count = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    with suppress(OSError):  # the lock of a reading of the hidden checks allows neither this nor the log
        counter.write_text(str(count + 1), encoding="utf-8")
    calls = scenario.get("vibe_calls", [])
    step = calls[count] if count < len(calls) else scenario.get("vibe", {})
    work, out = Path(_option(argv, "--workdir")), Path(_option(argv, "--output-dir"))
    reading = "VIBE_SESSION_LOGGING__SAVE_DIR" in os.environ  # a reading of the hidden checks sets its TMPDIR too
    prompt = Path(_option(argv, "--prompt-file")).read_text(encoding="utf-8")
    seen = {rel: (work / rel).read_text(encoding="utf-8") for rel in step.get("read", [])}
    with suppress(OSError):
        _log({
            "tool": "vibe", "argv": argv, "cwd": str(Path.cwd()), "prompt": prompt, "seen": seen,
            "env": {k: v for k, v in os.environ.items()
                    if k.startswith(("VIBE_", "MISTRAL_")) or (reading and k == "TMPDIR")},
        })
    if step.get("journal"):  # what a real one keeps of a session: where it is told to, and in its home
        _journal(prompt + json.dumps(seen))
    _write_files(work, step.get("files", {}))
    for path, content in step.get("outside", {}).items():  # something else happens to the product meanwhile
        Path(path).write_text(content, encoding="utf-8")
    if step.get("leave"):  # exits and leaves a child running: writes its pid
        left = subprocess.Popen(["sleep", "60"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        Path(step["leave"]).write_text(f"{left.pid}\n", encoding="utf-8")
    if step.get("hang"):  # ignores SIGTERM, with a child and one in a session of its own: writes the pids, then waits
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        child = subprocess.Popen(["sleep", "60"])
        apart = subprocess.Popen(["sleep", "60"], start_new_session=True)
        Path(step["hang"]).write_text(f"{os.getpid()} {child.pid} {apart.pid}\n", encoding="utf-8")
        child.wait()
        time.sleep(60)
    export = step.get("export", {"outcome": "finished", "cost_usd": 0.0, "usage": {
        "input_tokens": 30, "cached_input_tokens": 10, "output_tokens": 5, "total_tokens": 35}})
    if export is not None:
        out.mkdir(parents=True, exist_ok=True)
        data = json.dumps(export).encode("utf-8")
        if step.get("garbled"):
            data = data.replace(b"{", b'{"note": "\xff", ', 1)
        (out / "export.json").write_bytes(data)
    _garble(step)
    if step.get("stderr"):
        print(step["stderr"], file=sys.stderr)
    print(step.get("text", "done"))
    return int(step.get("exit", 0))


def _claude_key(prompt: str) -> str:
    """Which scenario a Claude Code prompt asks for."""
    return (  # the first four are looked for first: they quote others' words or names
        "trial" if prompt.startswith("You test hidden checks before a product is built against them.")
        else "twice" if prompt.startswith("You find out who is wrong when a hidden check failed twice.")
        else "review" if prompt.startswith("You review code that another worker wrote.")
        else "decide" if "You decide what happens to one piece of work" in prompt
        else "fix" if "doubts about your hidden checks" in prompt
        else "clarify" if "questions.md" in prompt
        else "spec" if "Client PM/BA" in prompt
        else "scenarios" if "Client QA" in prompt
        else "claude"
    )


def main() -> int:
    argv = sys.argv[1:]
    cwd = Path.cwd()
    scenario_path = os.environ.get("FAKE_CLI_SCENARIO")
    scenario = json.loads(Path(scenario_path).read_text(encoding="utf-8")) if scenario_path else {}

    if "--prompt-file" in argv:
        return _vibe(argv, scenario, str(scenario_path))

    if argv == ["--version"]:
        print("fake-agy 1.0.0")
        return 0

    if argv == ["login", "--status"]:  # `signin_calls` in turn, then `signin`: "in", "out", "offline" or other words
        said = scenario.get("signin", "in")
        if scenario.get("signin_calls"):
            counter = Path(f"{scenario_path}.signin_count")
            count = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
            counter.write_text(str(count + 1), encoding="utf-8")
            said = (scenario["signin_calls"][count:] or [said])[0]
        print({"in": "Signed in as secret@example.com (Google OAuth).",
               "out": "Error: not signed in; run 'antigravity login' to sign in",
               "offline": "Error: could not verify saved credentials: dial tcp"}.get(said, said),
              file=sys.stdout if said == "in" else sys.stderr)
        return int(said != "in")

    if len(argv) >= 2 and argv[0] == "usage" and "--json" in argv:
        # A reset within a week, in whole days, so that two calls of one test give the same time.
        reset = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime((time.time() // 86400 + 6) * 86400))
        usage = scenario.get("usage", {"windows": [
            {"name": "five_hour", "remaining_fraction": 0.85, "reset_time": reset},
            {"name": "gemini-weekly", "remaining_fraction": 0.90, "reset_time": reset},
        ]})
        if scenario.get("usage_calls"):  # one answer per call, then `usage` again
            counter = Path(f"{scenario_path}.usage_count")
            count = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
            counter.write_text(str(count + 1), encoding="utf-8")
            usage = (scenario["usage_calls"][count:] or [usage])[0]
        print(json.dumps(usage))
        return int(scenario.get("usage_exit", 0))

    prompt = ""
    if "-p" in argv:
        idx = argv.index("-p")
        if idx + 1 < len(argv):
            prompt = argv[idx + 1]
    if prompt == "/usage":  # Claude Code's own command: no session, so not logged
        text = "Current session: 2% used\nCurrent week (all models): 10% used\n"
        print(json.dumps({"result": scenario.get("claude_usage", text)}))
        return 0
    model = ""
    if "--model" in argv:
        idx = argv.index("--model")
        if idx + 1 < len(argv):
            model = argv[idx + 1]

    tool = "agy" if "--no-server" in argv else "claude"
    _log({
        "tool": tool,
        "model": model,
        "argv": argv,
        "cwd": str(cwd),
        "prompt": prompt[:240],
        "env_has_gemini_key": "GEMINI_API_KEY" in os.environ,
    })

    if tool == "claude":
        key = _claude_key(prompt)
        cnt_path = Path(os.environ.get("FAKE_CLI_CLAUDE_COUNTER", str(cwd / ".handoff" / f".fake_{key}")))
        cnt = int(cnt_path.read_text(encoding="utf-8")) if cnt_path.exists() else 0
        steps = scenario.get(f"{key}_calls")
        if isinstance(steps, list) and cnt < len(steps):
            step = steps[cnt]
            cnt_path.parent.mkdir(parents=True, exist_ok=True)
            cnt_path.write_text(str(cnt + 1), encoding="utf-8")
        else:
            step = scenario.get(key, {})
        if step.get("files"):
            _write_files(cwd, step["files"], client_argv=argv)
        if step.get("wait"):  # [pid file, file to wait for]; `late` is what it writes after that
            _wait(*step["wait"])
            _write_files(cwd, step.get("late", {}), client_argv=argv)
        if step.get("stderr"):
            print(step["stderr"], file=sys.stderr)
        _garble(step)
        print(json.dumps({"result": step.get("text", "ok"), **step.get("extra", {})}))
        return int(step.get("exit", 0))

    unknown = scenario.get("unknown_models", [])
    if model and model in unknown:
        print(f"ERROR: unknown model: {model}", file=sys.stderr)
        return 1

    calls = scenario.get("agy_calls", [])
    counter_path = Path(os.environ.get("FAKE_CLI_COUNTER", str(cwd / ".handoff" / ".fake_count")))
    count = int(counter_path.read_text(encoding="utf-8")) if counter_path.exists() else 0
    counter_path.parent.mkdir(parents=True, exist_ok=True)
    counter_path.write_text(str(count + 1), encoding="utf-8")

    step = calls[count] if count < len(calls) else scenario.get("agy", {})
    if step.get("probe_read"):
        try:
            Path(str(step["probe_read"])).read_text(encoding="utf-8")
            blocked = False
        except OSError:
            blocked = True
        _log({"tool": "agy-probe", "probe_read": str(step["probe_read"]), "probe_read_blocked": blocked})
    if step.get("files"):
        _write_files(cwd, step["files"])
    if step.get("milestone_state"):
        mpath = cwd / ".handoff" / "milestone.json"
        if mpath.is_file():
            mdata = json.loads(mpath.read_text(encoding="utf-8"))
            cur = next((m for m in mdata.get("milestones", []) if m.get("state") != "accepted"), None)
            if cur is not None:
                cur["state"] = step["milestone_state"]
                mpath.write_text(json.dumps(mdata, indent=2) + "\n", encoding="utf-8")
    if step.get("commit"):
        _commit(cwd, str(step["commit"]))
    if step.get("replace_repo"):  # the folder is moved away and a copy takes its place mid-step
        os.rename(cwd, f"{cwd}.old")
        shutil.copytree(f"{cwd}.old", cwd, symlinks=True)
    print(json.dumps({"response": step.get("text", "delivered"),
                      "conversation_id": step.get("conversation_id", f"conv-{count + 1}"), **step.get("extra", {})}))
    return int(step.get("exit", 0))


if __name__ == "__main__":
    sys.exit(main())
