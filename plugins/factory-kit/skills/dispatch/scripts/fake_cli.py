#!/usr/bin/env python3
"""Fake `claude` and `agy` CLI binaries for testing dispatcher.py without spending quota.

Behavior is controlled by FAKE_CLI_SCENARIO (path to a JSON file) and optional FAKE_CLI_LOG.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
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


def main() -> int:
    argv = sys.argv[1:]
    cwd = Path.cwd()
    scenario_path = os.environ.get("FAKE_CLI_SCENARIO")
    scenario = json.loads(Path(scenario_path).read_text(encoding="utf-8")) if scenario_path else {}

    if argv == ["--version"]:
        print("fake-agy 1.0.0")
        return 0

    if len(argv) >= 2 and argv[0] == "usage" and "--json" in argv:
        usage = scenario.get(
            "usage",
            {"windows": [{"name": "five_hour", "remaining_fraction": 0.85, "reset_time": "2099-01-01T00:00:00Z"}]},
        )
        print(json.dumps(usage))
        return 0

    prompt = ""
    if "-p" in argv:
        idx = argv.index("-p")
        if idx + 1 < len(argv):
            prompt = argv[idx + 1]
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
        key = (
            "clarify" if "questions.md" in prompt
            else "spec" if "Client PM/BA" in prompt
            else "scenarios" if "Client QA" in prompt
            else "claude"
        )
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
        if step.get("stderr"):
            print(step["stderr"], file=sys.stderr)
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
