"""Pure helpers for launchd.py: plist, skill copy and path checks (no launchctl)."""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

PROTECTED = ("Documents", "Desktop", "Downloads", "Library/Mobile Documents")
PATH_TAIL = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
AGENT_ENV = {"AWS_SHARED_CREDENTIALS_FILE": "/dev/null", "AWS_CONFIG_FILE": "/dev/null",
             "AWS_EC2_METADATA_DISABLED": "true",
             # The dispatcher keeps the Mac awake itself while it works, and lets it sleep during a hold.
             "FACTORY_KEEP_AWAKE": "1"}
WRAPPER = Path("scripts") / "launchd_wrap.py"


def protected_reason(path: Path, home: Path) -> str | None:
    resolved = Path(path).resolve()
    base = Path(home).resolve()
    for p in PROTECTED:
        root = base / p
        if resolved == root or root in resolved.parents:
            return f"{path} is under ~/{p}, which launchd jobs cannot read (macOS privacy protection)"
    return None


def check_run_flags(flags: list[str]) -> str | None:
    if flags and not flags[0].startswith("-"):
        return f"dispatcher run flags must start with '-', got {flags[0]!r}"
    for f in flags:
        for name in ("--slug", "--state-dir"):
            if f == name or f.startswith(name + "="):
                return f"{name} is set by the installer and cannot be passed after '--'"
    return None


def agent_path(claude: str, python: str, node: str | None) -> str:
    dirs = [os.path.dirname(claude)]
    if node:
        dirs.append(os.path.dirname(node))
    dirs.append(os.path.dirname(python))
    dirs.extend(PATH_TAIL)
    seen: list[str] = []
    for d in dirs:
        if d and d not in seen:
            seen.append(d)
    return ":".join(seen)


def build_plist(*, label: str, slug: str, repo: Path, copy: Path, logs: Path, python: str, claude: str,
                path: str, home: Path, run_flags: list[str]) -> dict:
    has_claude = any(f == "--claude" or f.startswith("--claude=") for f in run_flags)
    flags = list(run_flags) if has_claude else ["--claude", claude, *run_flags]
    return {
        "Label": label,
        "ProgramArguments": [python, "-I", str(copy / WRAPPER),
                             str(repo), "--slug", slug, "--", *flags],
        "WorkingDirectory": str(repo),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 300,
        "StandardOutPath": str(logs / "dispatcher.out.log"),
        "StandardErrorPath": str(logs / "dispatcher.err.log"),
        "EnvironmentVariables": {"HOME": str(home), "PATH": path, **AGENT_ENV},
    }


def render(plist: dict) -> bytes:
    return plistlib.dumps(plist, fmt=plistlib.FMT_XML, sort_keys=True)


def plugin_version(skill_dir: Path) -> str:
    try:
        data = json.loads((Path(skill_dir).parents[1] / ".claude-plugin" / "plugin.json").read_text())
        return str(data["version"])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return "dev"


def source_commit(skill_dir: Path) -> str:
    try:
        r = subprocess.run(["git", "-C", str(skill_dir), "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    out = r.stdout.strip()
    return out if r.returncode == 0 and out else "unknown"


def copy_skill(src: Path, dest: Path, *, label: str, version: str, commit: str, now: str) -> None:
    src, dest = Path(src).resolve(), Path(dest).resolve()
    if dest == src or src in dest.parents or dest in src.parents:
        raise ValueError(f"copy destination {dest} and source {src} must not overlap")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f"{dest.name}.tmp-{os.getpid()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(src, tmp, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (tmp / "SOURCE").write_text(
        f"copied from {src} at commit {commit} (factory-kit {version}) on {now}\n"
        f"launchd cannot read ~/Documents; this copy is what {label} runs.\n")
    if dest.exists():
        shutil.rmtree(dest)
    os.replace(tmp, dest)
