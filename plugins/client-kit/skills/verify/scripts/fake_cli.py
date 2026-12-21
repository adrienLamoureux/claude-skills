#!/usr/bin/env python3
"""Fake `claude` and `agy` CLI binaries for testing shop_loop.py without spending quota.

Behavior is controlled by FAKE_CLI_SCENARIO (path to a JSON file) and optional FAKE_CLI_LOG.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _log(entry: dict) -> None:
    log_path = os.environ.get("FAKE_CLI_LOG")
    if not log_path:
        return
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _write_files(cwd: Path, files: dict) -> None:
    for rel, content in files.items():
        target = cwd / rel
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

    # Handle `agy usage --json`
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
        "prompt": prompt[:200],
        "env_has_gemini_key": "GEMINI_API_KEY" in os.environ,
    })

    if tool == "claude":
        if "Client PM/BA" in prompt:
            key = "spec"
        elif "Client QA" in prompt:
            key = "scenarios"
        else:
            key = "claude"
        step = scenario.get(key, {})
        if step.get("files"):
            _write_files(cwd, step["files"])
        if step.get("stderr"):
            print(step["stderr"], file=sys.stderr)
        print(json.dumps({"result": step.get("text", "ok")}))
        return int(step.get("exit", 0))

    # Simulate rotated / unknown model error on agy
    unknown = scenario.get("unknown_models", [])
    if model and model in unknown:
        print(f"ERROR: unknown model: {model}", file=sys.stderr)
        return 1

    # Handle partner overflow for Client PM/QA prompts
    if "Client PM/BA" in prompt and "partner_spec" in scenario:
        step = scenario["partner_spec"]
        if step.get("files"):
            _write_files(cwd, step["files"])
        print(json.dumps({"response": step.get("text", "ok"), "conversation_id": "partner-spec"}))
        return int(step.get("exit", 0))
    if "Client QA" in prompt and "partner_scenarios" in scenario:
        step = scenario["partner_scenarios"]
        if step.get("files"):
            _write_files(cwd, step["files"])
        print(json.dumps({"response": step.get("text", "ok"), "conversation_id": "partner-qa"}))
        return int(step.get("exit", 0))

    if "Principal Architect" in prompt and "architect" in scenario:
        step = scenario["architect"]
        if step.get("files"):
            _write_files(cwd, step["files"])
        print(json.dumps({"response": step.get("text", "architecture written"), "conversation_id": "arch-1"}))
        return int(step.get("exit", 0))
    if "Design Review" in prompt and "design_review" in scenario:
        step = scenario["design_review"]
        print(json.dumps({"response": step.get("text", "APPROVED"), "conversation_id": "drev-1"}))
        return int(step.get("exit", 0))

    # agy Engineering Shop worker
    calls = scenario.get("agy_calls", [])
    counter_path = Path(os.environ.get("FAKE_CLI_COUNTER", str(cwd / ".handoff" / ".fake_count")))
    count = int(counter_path.read_text(encoding="utf-8")) if counter_path.exists() else 0
    counter_path.parent.mkdir(parents=True, exist_ok=True)
    counter_path.write_text(str(count + 1), encoding="utf-8")

    step = calls[count] if count < len(calls) else scenario.get("agy", {})
    if step.get("files"):
        _write_files(cwd, step["files"])
    if step.get("commit"):
        _commit(cwd, str(step["commit"]))
    print(json.dumps({"response": step.get("text", "delivered"), "conversation_id": step.get("conversation_id", f"conv-{count + 1}")}))
    return int(step.get("exit", 0))


if __name__ == "__main__":
    sys.exit(main())
