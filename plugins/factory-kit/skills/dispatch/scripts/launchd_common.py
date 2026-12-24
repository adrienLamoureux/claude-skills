"""Shared launchd names and a read-only launchctl reader (stdlib only).

Every launchctl call goes through run_launchctl so tests can point FK_LAUNCHCTL at a fake.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

LABEL_PREFIX = "com.factory-kit."
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def label_for(slug: str) -> str:
    return LABEL_PREFIX + slug


def plist_path(label: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"


def logs_dir(repo: Path) -> Path:
    return repo.parent / f"{repo.name}.logs"


def factory_home() -> Path:
    return Path(os.environ.get("FACTORY_KIT_HOME") or Path.home() / ".factory-kit")


def copy_dir(slug: str, version: str) -> Path:
    return factory_home() / "copies" / f"{slug}-{version}"


def launchctl_binary() -> str:
    return os.environ.get("FK_LAUNCHCTL") or "launchctl"


def domain() -> str:
    return f"gui/{os.getuid()}"


def service(label: str) -> str:
    return f"{domain()}/{label}"


def run_launchctl(*args: str, timeout: float = 30) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run([launchctl_binary(), *args], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _int(text: str) -> int | None:
    try:
        return int(text.strip())
    except ValueError:
        return None


def agent_info(label: str) -> dict:
    info = {"plist": plist_path(label).is_file(), "loaded": False, "pid": None, "runs": 0,
            "last_exit": None}
    proc = run_launchctl("print", service(label))
    if proc is None or proc.returncode != 0:
        return info
    info["loaded"] = True
    for raw in proc.stdout.splitlines():
        if not raw.startswith("\t") or raw.startswith("\t\t"):
            continue
        line = raw.strip()
        if line.startswith("pid = "):
            info["pid"] = _int(line.split("=", 1)[1])
        elif line.startswith("runs = "):
            runs = _int(line.split("=", 1)[1])
            info["runs"] = runs if runs is not None else 0
        elif line.startswith("last exit code = "):
            info["last_exit"] = line.split("=", 1)[1].strip()
    return info


def read_state(repo: Path) -> dict:
    try:
        data = json.loads((repo / ".factory" / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def utc_iso(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
