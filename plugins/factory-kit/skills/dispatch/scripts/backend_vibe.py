"""Vibe (Mistral) as a worker backend: one session inside a macOS sandbox (contracts B2, B9).

Vibe has no sandbox of its own, so every call is `sandbox-exec -f <profile.sb> vibe ...`, and
`--auto-approve` is only ever built together with that prefix. A rule that cannot be written
raises: a session never starts with a lock that has a hole in it.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_backend_vibe.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import guard  # noqa: E402
from backends import WORKER_RULES, BackendError, Launch, split_model, worker_env  # noqa: E402
from pacing import RAW_ERROR_MAX, StepResult, classify  # noqa: E402

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
TEMP_WRITE = ("/private/tmp", "/private/var/tmp", "/private/var/folders")  # fixed: the fingerprint is stable
CONFIG_TOML = "enable_telemetry = false\nenable_update_checks = false\nenable_subagents = false\n"
KEY_NAME = "MISTRAL_API_KEY"
STDERR_TAIL = 4096
EXPORT_MAX = 1 << 20
ENV_MAX = 1 << 16


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _sandbox_path() -> str:
    return os.environ.get("FACTORY_SANDBOX_EXEC") or SANDBOX_EXEC


def _sandbox_exec() -> str:
    path = _sandbox_path()
    if not _executable(path):
        raise BackendError(f"backend vibe: no sandbox-exec at {path}; Vibe never runs without it")
    return path


def _q(path) -> str:
    """A real path as a quoted profile string. Raises when it cannot be written safely."""
    s = os.path.realpath(str(path))
    if any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise ValueError(f"cannot write a sandbox rule for {s!r}")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _subs(paths) -> str:
    return " ".join(f"(subpath {_q(p)})" for p in paths)


def profile_text(pool, iso, write: bool) -> str:
    """The sandbox profile. Later rules win, so the order is the lock: denied folders come last."""
    rules = ["(version 1)", "(allow default)", "(deny file-write*)",
             f"(allow file-write* {_subs([pool.home, *TEMP_WRITE, '/dev'])})"]
    rules += guard.seatbelt_rules(iso.guards)
    if iso.read_only:
        rules.append(f"(allow file-read* {_subs(iso.read_only)})")
    rules.append(f"(allow {'file-read* file-write*' if write else 'file-read*'} {_subs([iso.repo])})")
    if not write:
        rules.append(f"(deny file-write* {_subs([iso.repo])})")
    for p in (Path(iso.repo) / ".git", *iso.read_only):
        rules.append(f"(deny file-write* (literal {_q(p)}) (subpath {_q(p)}))")
    if iso.private:
        rules.append(f"(deny file-read* file-write* {_subs(iso.private)})")
    rules.append(f"(allow file-read* file-write* {_subs([pool.home])})")
    if iso.denied:
        rules.append(f"(deny file-read* file-write* {_subs(iso.denied)})")
    # Last, so nothing overrides them. The repo, the pool's folders and every folder above them cannot be moved,
    # removed or replaced (a moved repo would take its .factory and .git out from under the rules above); files
    # inside stay writable. Then: no way to ask macOS to start something outside the sandbox.
    rules.append("(deny file-write-unlink " + " ".join(f"(literal {_q(p)})" for p in _pinned(pool, iso)) + ")")
    rules += ["(deny appleevent-send)", "(deny lsopen)", "(deny job-creation)",
              "(deny process-exec* " + " ".join(f"(literal {_q(p)})" for p in guard.NO_LAUNCH) + ")"]
    return "\n".join(rules) + "\n"


def _pinned(pool, iso) -> list:
    """The repo, pool.home, pool.root, .git, denied/private/read-only paths and every folder above them, as real paths."""
    paths = set()
    roots = (iso.repo, pool.home, pool.root, Path(iso.repo) / ".git", *iso.denied, *iso.private, *iso.read_only)
    for p in roots:
        real = os.path.realpath(str(p))
        paths.update([real, *map(str, Path(real).parents)])
    return sorted(paths)


def _own_dir(path: Path) -> Path:
    try:
        return guard.own_dir(path)
    except ValueError as exc:  # a link where the pool's folder should be: the worker put it there
        raise BackendError(f"backend vibe: {exc}") from None


def _clear(path: Path) -> None:
    """Remove a file, a link (never what it points to) or a folder the worker may have left."""
    if os.path.islink(path) or (os.path.lexists(path) and not os.path.isdir(path)):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
        if os.path.lexists(path):  # swapped for a link while it was removed
            os.unlink(path)


def _atomic(path: Path, text: str) -> None:
    _own_dir(path.parent)
    guard.write_own(path, text)


def _profile_file(pool, iso, write: bool) -> Path:
    path = pool.root / ("profile.sb" if write else "profile.ro.sb")  # outside what the session can write
    _atomic(path, profile_text(pool, iso, write))
    return path


def _read_export(path: Path):
    raw = None if os.path.islink(path.parent) else guard.read_own(path, EXPORT_MAX)  # never a link, never a pipe
    try:
        data = json.loads(raw.decode("utf-8")) if raw is not None else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _int(value) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


class VibeParser:
    """Reads `vibe --output streaming` lines, then out/export.json and the stderr file."""

    def __init__(self, export: Path, stderr: Path | None = None) -> None:
        self.export, self.stderr = Path(export), (Path(stderr) if stderr else None)
        self.usage = None
        self.rejected_at = None
        self.lines = 0
        self._text = ""

    def feed(self, line: str) -> None:
        try:
            event = json.loads(line.strip())
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        self.lines += 1
        if event.get("type") == "message" and event.get("role") == "assistant":
            content = event.get("content")
            if isinstance(content, str):
                self._text = content
            elif isinstance(content, list):
                parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
                self._text = "".join(p for p in parts if isinstance(p, str))

    def _stderr_tail(self) -> str:
        raw = guard.read_own(self.stderr, STDERR_TAIL, tail=True) if self.stderr else None
        return raw.decode("utf-8", "replace") if raw else ""

    def result(self, exit_code):
        export = _read_export(self.export)
        clean = exit_code == 0 and export is not None
        tokens = cost = None
        if export is not None:
            raw = export.get("usage")
            if isinstance(raw, dict):
                cached = _int(raw.get("cached_input_tokens"))
                tokens = {"input_tokens": max(_int(raw.get("input_tokens")) - cached, 0),
                          "cache_read_input_tokens": cached, "output_tokens": _int(raw.get("output_tokens"))}
            c = export.get("cost_usd")
            cost = float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) else None
        raw_error, kind = "", ""
        if not clean and exit_code is not None:
            parts = [export.get("error"), export.get("stop_reason")] if export else []
            parts = [p if isinstance(p, str) else json.dumps(p) for p in parts if p]
            parts.append(self._stderr_tail().strip())
            raw_error = "\n".join(p for p in parts if p)[:RAW_ERROR_MAX]
            kind = classify(raw_error)
        return StepResult(
            backend="vibe", exit_code=exit_code, cost_usd=cost, tokens=tokens, usage=None, snapshots=[],
            is_error=not clean, auth_expired=kind == "auth", rate_limited=kind == "limit",
            final_text=self._text, lines=self.lines,
            unavailable=not clean and kind == "" and exit_code in (1, 2),  # 3 is an ordinary failure
            raw_error=raw_error)


class VibeBackend:
    name = "vibe"
    default_limits: dict = {}  # the allowance cannot be read
    efforts = ("low", "high", "max")
    default_models = {"builder": ["mistral-5-0-flash@high", "mistral-5-0-flash@max"],
                      "verifier": ["mistral-5-0-flash@high"], "first-judge": ["mistral-5-0-flash@high"]}
    agent_files = (".vibe", "agents.md")

    def resolve_binary(self, explicit):
        """explicit > env FACTORY_VIBE > PATH lookup > /opt/homebrew/bin/vibe; always absolute."""
        candidate = explicit or os.environ.get("FACTORY_VIBE") or shutil.which("vibe") or "/opt/homebrew/bin/vibe"
        candidate = os.path.abspath(os.path.expanduser(candidate))
        if not _executable(candidate):
            raise BackendError(f"backend vibe: not an executable file: {candidate}")
        return candidate

    def signin(self, pool) -> tuple:
        """(mark, problem): the mark changes when `<home>/.env` does. The key is never read out."""
        env = pool.home / ".env"
        if os.path.islink(pool.home):  # the worker may have put a link where the home should be
            return "", "no-sign-in"
        raw = guard.read_own(env, ENV_MAX)  # a link or a pipe is no key
        try:
            st = os.lstat(env)
        except OSError:
            return "", "no-sign-in"
        if raw is None:
            return "", "no-sign-in"
        text = raw.decode("utf-8", "replace")
        has_key = any(line.strip().removeprefix("export ").strip().startswith(KEY_NAME + "=")
                      and line.split("=", 1)[1].strip().strip("'\"") for line in text.splitlines())
        return f"{st.st_mtime_ns}:{st.st_size}", ("" if has_key else "no-sign-in")

    def isolation_text(self, pool, iso) -> str:
        return "\n".join([f"sandbox-exec {_sandbox_path()}", "# write profile", profile_text(pool, iso, True),
                          "# read-only profile", profile_text(pool, iso, False),
                          "approval: --auto-approve, only after the sandbox-exec prefix", CONFIG_TOML])

    def _prefix(self, pool, iso, write: bool) -> list:
        return [_sandbox_exec(), "-f", str(_profile_file(pool, iso, write))]

    def sandbox_launch(self, binary, pool, iso, cmd, write):
        _own_dir(pool.home)
        env = worker_env(os.environ)
        env["VIBE_HOME"] = str(pool.home)
        return Launch(self._prefix(pool, iso, write) + list(cmd), env,
                      VibeParser(pool.home / "out" / "export.json"))

    def launch(self, binary, pool, iso, req, base_env, log):
        model, effort = split_model(req.model)
        effort = effort or req.effort
        if effort not in self.efforts:
            raise BackendError(f"backend vibe: effort {effort!r} is not one of {', '.join(self.efforts)}")
        write = "Edit" in req.tools
        home = _own_dir(pool.home)  # refuses a link in its place
        out = home / "out"
        _clear(out)  # a stale export is never read; a link or a file here is removed, never followed
        _clear(home / "trusted_folders.toml")
        out.mkdir(mode=0o700)
        _atomic(home / "config.toml", CONFIG_TOML)
        _atomic(home / "system.md", req.system_prompt + WORKER_RULES)
        prompt = " " + req.prompt if req.prompt.startswith("-") else req.prompt
        cmd = self._prefix(pool, iso, write) + [
            binary, "-p", prompt, "--model", model, "--thinking", effort, "--output", "streaming",
            "--output-dir", str(out), "--max-turns", str(pool.max_turns),
            "--system-prompt-file", str(home / "system.md"), "--auto-approve"]
        env = worker_env(base_env)
        env["VIBE_HOME"] = str(home)
        return Launch(cmd, env, VibeParser(out / "export.json", Path(log).with_suffix(".stderr")))


BACKEND = VibeBackend()
