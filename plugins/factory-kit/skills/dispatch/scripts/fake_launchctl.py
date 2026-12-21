#!/usr/bin/env python3
"""Fake launchctl for tests: run as $FK_LAUNCHCTL. Never touches the real launchd.

State lives in $FAKE_LAUNCHCTL_STATE (JSON), calls are logged to $FAKE_LAUNCHCTL_LOG,
$FAKE_LAUNCHCTL_FAIL=<subcommand> makes that subcommand fail.
"""
from __future__ import annotations

import json
import os
import plistlib
import sys
from pathlib import Path
from unittest import mock

ENV_STATE, ENV_LOG, ENV_FAIL = "FAKE_LAUNCHCTL_STATE", "FAKE_LAUNCHCTL_LOG", "FAKE_LAUNCHCTL_FAIL"


def _load(state: Path) -> dict:
    try:
        return json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(state: Path, data: dict) -> None:
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_name(f"{state.name}.{os.getpid()}.tmp")  # a reader never sees a half-written file
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, state)


def install_fake(case, root: Path) -> tuple[Path, Path]:
    Path(__file__).chmod(0o755)
    state, log = root / "launchctl.json", root / "launchctl.log"
    env = {"FK_LAUNCHCTL": str(Path(__file__).resolve()), ENV_STATE: str(state),
           ENV_LOG: str(log), "HOME": str(root / "home")}
    patcher = mock.patch.dict(os.environ, env)
    patcher.start()
    (root / "home").mkdir(parents=True, exist_ok=True)
    os.environ.pop(ENV_FAIL, None)
    case.addCleanup(patcher.stop)
    return state, log


def set_agent(state: Path, label: str, *, pid: int | None = 4242, runs: int = 1,
              last_exit: str = "(never exited)", plist: str = "") -> None:
    data = _load(state)
    data[label] = {"pid": pid, "runs": runs, "last_exit": last_exit, "plist": plist}
    _save(state, data)


def drop_agent(state: Path, label: str) -> None:
    data = _load(state)
    data.pop(label, None)
    _save(state, data)


def calls(log: Path) -> list[list[str]]:
    try:
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x]
    except OSError:
        return []


def _block(target: str, entry: dict) -> str:
    lines = [f"{target} = {{", "\tactive count = 1", f"\tpath = {entry.get('plist', '')}"]
    if entry.get("pid") is None:
        lines.append("\tstate = not running")
    else:
        lines += ["\tstate = running", f"\tpid = {entry['pid']}"]
    lines += [f"\truns = {entry.get('runs', 0)}", f"\tlast exit code = {entry.get('last_exit', '')}",
              "\tenvironment = {", "\t\tpid = 1", "\t}", "}"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    log = os.environ.get(ENV_LOG)
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(args) + "\n")
    if not args:
        return 64
    cmd, rest = args[0], args[1:]
    if os.environ.get(ENV_FAIL) == cmd:
        sys.stderr.write("fake failure\n")
        return 5
    state = Path(os.environ.get(ENV_STATE, "launchctl.json"))
    data = _load(state)
    if cmd == "bootstrap" and len(rest) == 2:
        try:
            label = plistlib.loads(Path(rest[1]).read_bytes())["Label"]
        except (OSError, ValueError, KeyError):
            label = None
        if label is None or label in data:
            sys.stderr.write("Bootstrap failed: 5: Input/output error\n")
            return 5
        data[label] = {"pid": 4242, "runs": 1, "last_exit": "(never exited)", "plist": rest[1]}
        _save(state, data)
        return 0
    if cmd in ("bootout", "print", "kickstart") and rest:
        target = rest[-1]
        label = target.split("/", 2)[-1] if target.count("/") >= 1 else target
        entry = data.get(label)
        if cmd == "bootout":
            if entry is None:
                sys.stderr.write("Boot-out failed: 3: No such process\n")
                return 3
            del data[label]
            _save(state, data)
            return 0
        if entry is None:
            if cmd == "print":
                sys.stderr.write(f'Could not find service "{label}" in domain for user gui: '
                                 f"{os.getuid()}\n")
            return 113
        if cmd == "print":
            sys.stdout.write(_block(target, entry))
            return 0
        entry["runs"] = entry.get("runs", 0) + 1
        entry["pid"] = 4243
        _save(state, data)
        return 0
    return 64


if __name__ == "__main__":
    sys.exit(main())
