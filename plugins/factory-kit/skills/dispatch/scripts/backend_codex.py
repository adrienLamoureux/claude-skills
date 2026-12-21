"""Codex as a worker backend (contract B2, B3, B9): one session of `codex exec` under a permission profile.

The lock is a profile in the pool's own CODEX_HOME/config.toml, written before every call. The command line
never carries --sandbox, -s, -c, --ignore-user-config or --ephemeral: each would switch the profile off or
hide it. A rule that cannot be written raises BackendError; it is never left out.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_backend_codex.py
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import guard  # noqa: E402
from backends import BackendError, Launch, WORKER_RULES, worker_env  # noqa: E402
from pacing import RAW_ERROR_MAX, StepResult, Usage, Window, classify  # noqa: E402

APP_BINARY = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
PROFILE = "factory"
WINDOW_NAMES = {300: "five_hour", 10080: "seven_day", 43200: "thirty_day"}
TAIL_BYTES = 256 * 1024
STDERR_TAIL = 4000
AUTH_MAX = 1 << 20
MAX_ERRORS = 20
GLOB_CHARS = "*?[]{}\\"
VERDICT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["action", "reason", "title", "body", "tickets", "file", "change"],
    "properties": {
        "action": {"type": "string", "enum": ["sharpen", "split", "outside", "drop"]},
        "reason": {"type": "string"},
        "title": {"type": ["string", "null"]},
        "body": {"type": ["string", "null"]},
        "file": {"type": ["string", "null"]},
        "change": {"type": ["string", "null"]},
        "tickets": {"type": ["array", "null"], "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "title", "body", "owns"],
            "properties": {"id": {"type": "string"}, "title": {"type": "string"}, "body": {"type": "string"},
                           "owns": {"type": "array", "items": {"type": "string"}}}}},
    },
}


# ---- the profile in config.toml ------------------------------------------------------------------

def _string(value: object) -> str:
    """A TOML basic string (JSON escapes are valid TOML); a text that cannot be written raises."""
    text = str(value)
    if "\x7f" in text:
        raise BackendError("codex: a rule holds a DEL character")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise BackendError("codex: a rule holds a character that is not text") from None
    return json.dumps(text, ensure_ascii=False)


def _key(path: object) -> str:
    text = str(path)
    if not os.path.isabs(text):
        raise BackendError(f"codex: rule path is not absolute: {text!r}")
    if any(ord(c) < 0x20 for c in text):
        raise BackendError(f"codex: rule path holds a control character: {text!r}")
    return _string(text)


def _literal(path: object) -> str:
    """A path that must match itself: a glob character would make the rule match something else."""
    text = str(path)
    if any(c in text for c in GLOB_CHARS):
        raise BackendError(f"codex: cannot write a rule for {text!r}: its name holds a glob character")
    return _key(text)


def _rules(iso) -> dict:
    """path or glob -> "deny" | "read"; one key once (TOML forbids a repeat), deny first so it wins."""
    rules: dict = {}
    for g in iso.guards:
        _literal(g.folder)
    try:
        globs = guard.codex_globs(iso.guards)
    except ValueError as exc:
        raise BackendError(f"codex: {exc}") from None
    for pattern in globs:
        rules[_key(pattern)] = "deny"
    for path in (*guard.NO_LAUNCH, *iso.denied, *iso.private):  # NO_LAUNCH: programs that start things outside the lock
        rules[_literal(path)] = "deny"
    for path in iso.read_only:
        rules.setdefault(_literal(path), "read")
    return rules


def _profile(iso, write: bool) -> str:
    lines = [f"[permissions.{PROFILE}]", f"extends = {_string(':workspace' if write else ':read-only')}", "",
             f"[permissions.{PROFILE}.network]", f"enabled = {'true' if iso.network else 'false'}", "",
             f"[permissions.{PROFILE}.filesystem]"]
    lines += [f"{key} = {_string(value)}" for key, value in _rules(iso).items()]
    return "\n".join(lines) + "\n"


def _config(iso, write: bool, effort: str = "", instructions: str = "") -> str:
    head = [f"default_permissions = {_string(PROFILE)}", 'approval_policy = "never"']
    if effort:
        head.append(f"model_reasoning_effort = {_string(effort)}")
    if instructions:
        head.append(f"developer_instructions = {_string(instructions)}")
    return "\n".join(head) + "\n\n" + _profile(iso, write)


def _own_dir(path) -> Path:
    try:
        return guard.own_dir(path)
    except ValueError as exc:  # a link where the pool's folder should be: the worker put it there
        raise BackendError(f"backend codex: {exc}") from None


def _write_config(pool, text: str) -> None:
    """Atomic, in a folder the worker can write: a random name, never a link followed."""
    guard.write_own(_own_dir(pool.home) / "config.toml", text)


def _own_config(repo) -> str:
    """Codex can load <repo>/.codex/config.toml, and a `sandbox_mode` in it switches the profile off silently."""
    path = Path(repo) / ".codex" / "config.toml"
    return f"codex: {path} could switch the lock off: remove it, or leave this pool out" if os.path.lexists(path) else ""


def _refuse_own_config(repo) -> None:
    text = _own_config(repo)
    if text:
        raise BackendError(text)


# ---- reading a session --------------------------------------------------------------------------

def _num(value: object) -> float | None:
    return None if isinstance(value, bool) or not isinstance(value, (int, float)) else float(value)


def _drop_nulls(value: object) -> object:
    if isinstance(value, dict):
        return {k: _drop_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_drop_nulls(v) for v in value]
    return value


def _fence(text: str) -> str:
    """The schema answer is a bare JSON object: hand it on as the `json verdict` block parse_verdict reads."""
    try:
        obj = json.loads(text)
    except ValueError:
        return text
    if not isinstance(obj, dict):
        return text
    return "```json verdict\n" + json.dumps(_drop_nulls(obj), ensure_ascii=False) + "\n```\n"


def _error_text(event: dict) -> str:
    err = event.get("error")
    for candidate in (err.get("message") if isinstance(err, dict) else err, event.get("message")):
        if isinstance(candidate, str) and candidate:
            return candidate
    return json.dumps(event, ensure_ascii=False)


class CodexParser:
    """Reads `codex exec --json` lines, then the newest rollout file for the allowance windows."""

    def __init__(self, home: Path, log: Path, verdict: bool = False, now=time.time) -> None:
        self.home, self.log, self.verdict, self._now = Path(home), Path(log), verdict, now
        self.started = now()
        self.usage: Usage | None = None
        self.rejected_at: float | None = None  # a Codex limit shows only after the step: nothing to cut short
        self.lines = 0
        self.thread = ""
        self.completed = False
        self.text = ""
        self.errors: list = []
        self.tokens = {"input": 0, "cached": 0, "output": 0}

    def feed(self, line: str) -> None:
        try:
            event = json.loads(line.strip())
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        self.lines += 1
        kind = event.get("type")
        if kind == "thread.started" and isinstance(event.get("thread_id"), str):
            self.thread = event["thread_id"]
        elif kind == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                self.text = item["text"]
        elif kind == "turn.completed":
            self.completed = True
            use = event.get("usage") if isinstance(event.get("usage"), dict) else {}
            for key, name in (("input_tokens", "input"), ("cached_input_tokens", "cached"), ("output_tokens", "output")):
                self.tokens[name] += int(_num(use.get(key)) or 0)
        elif kind in ("turn.failed", "error") and len(self.errors) < MAX_ERRORS:
            self.errors.append(_error_text(event))

    def _rollout(self) -> Path | None:
        found = []
        sessions = self.home / "sessions"
        if os.path.islink(self.home) or os.path.islink(sessions):
            return None
        for path in sessions.glob("**/rollout-*.jsonl"):
            try:
                st = os.lstat(path)  # a link or a pipe the worker left is no rollout
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                found.append((st.st_mtime, path))
        named = [f for f in found if self.thread and self.thread in f[1].name]
        recent = [f for f in found if f[0] >= self.started - 1.0]
        pick = named or recent
        return max(pick)[1] if pick else None

    def _windows(self) -> Usage | None:
        path = self._rollout()
        if path is None:
            return None
        raw = guard.read_own(path, TAIL_BYTES, tail=True)
        if raw is None:
            return None
        tail = raw.decode("utf-8", errors="replace")
        for raw in reversed(tail.splitlines()):
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            payload = event.get("payload") if isinstance(event, dict) else None
            if not isinstance(payload, dict) or payload.get("type") != "token_count":
                continue
            limits = payload.get("rate_limits")
            if isinstance(limits, dict):
                return self._usage(limits)
        return None

    def _usage(self, limits: dict) -> Usage | None:
        windows = {}
        for slot in ("primary", "secondary"):
            raw = limits.get(slot)
            if not isinstance(raw, dict):
                continue
            minutes = _num(raw.get("window_minutes"))
            used = _num(raw.get("used_percent"))
            if minutes is None or used is None:
                continue
            name = WINDOW_NAMES.get(int(minutes), f"{int(minutes)}_min")
            windows[name] = Window(used / 100.0, int(_num(raw.get("resets_at")) or 0), "allowed")
        if limits.get("rate_limit_reached_type") and windows:
            full = [w for w in windows.values() if w.utilization >= 1.0]
            for win in (full or list(windows.values())):
                win.status = "rejected"
        return Usage("codex", windows, int(self._now())) if windows else None

    def _stderr_tail(self) -> str:
        raw = guard.read_own(self.log.with_suffix(".stderr"), STDERR_TAIL, tail=True)
        return raw.decode("utf-8", errors="replace").strip() if raw else ""

    def result(self, exit_code: int | None) -> StepResult:
        clean = exit_code == 0 and self.completed
        try:
            self.usage = self._windows()
        except OSError:
            self.usage = None
        rejected = self.usage is not None and any(w.status == "rejected" for w in self.usage.windows.values())
        limited = auth = unavailable = False
        raw = ""
        if not clean:  # the words of the answer never count: only what the tool reported
            raw = "\n".join([*self.errors, self._stderr_tail()]).strip()
            kind = classify(raw)
            limited, auth = kind == "limit", kind == "auth"
            unavailable = exit_code is not None and not limited and not auth and not self.completed
        tokens = None
        if self.completed:
            tokens = {"input_tokens": max(0, self.tokens["input"] - self.tokens["cached"]),
                      "cache_read_input_tokens": self.tokens["cached"], "output_tokens": self.tokens["output"]}
        return StepResult(
            backend="codex", exit_code=exit_code, cost_usd=None, tokens=tokens, usage=self.usage,
            snapshots=[self.usage] if self.usage else [], is_error=not clean, auth_expired=auth,
            rate_limited=limited or rejected,
            final_text=_fence(self.text) if self.verdict and self.text else self.text, lines=self.lines,
            unavailable=unavailable, raw_error=raw[:RAW_ERROR_MAX])


# ---- the backend --------------------------------------------------------------------------------

class CodexBackend:
    name = "codex"
    default_limits = {"five_hour": 0.9, "seven_day": 0.9, "thirty_day": 0.9}
    efforts = ("low", "medium", "high", "xhigh", "max", "ultra")
    default_models = {"builder": ["gpt-6.2-sol@medium", "gpt-6.2-sol@high"], "verifier": ["gpt-6.2-sol@medium"],
                      "first-judge": ["gpt-6.2-sol@high"]}
    agent_files = (".codex", ".agents", "agents.md")

    def resolve_binary(self, explicit: str | None) -> str:
        """explicit > FACTORY_CODEX > PATH > the ChatGPT app's copy; always absolute."""
        candidate = explicit or os.environ.get("FACTORY_CODEX") or shutil.which("codex") or APP_BINARY
        candidate = os.path.abspath(os.path.expanduser(candidate))
        if not (os.path.isfile(candidate) and os.access(candidate, os.X_OK)):
            raise BackendError(f"backend codex: not an executable file: {candidate}")
        return candidate

    def signin(self, pool) -> tuple:
        """(mark, problem): the mark changes when the user signs in again; an API key is pay-as-you-go."""
        path = pool.home / "auth.json"
        raw = None if os.path.islink(pool.home) else guard.read_own(path, AUTH_MAX)  # a link or a pipe is no sign-in
        try:
            st = os.lstat(path)
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, AttributeError):
            return "", "no-sign-in"
        mark = f"{st.st_mtime_ns}:{st.st_size}"
        if not isinstance(data, dict):
            return mark, "no-sign-in"
        key = data.get("OPENAI_API_KEY")
        if isinstance(key, str) and key.strip() or data.get("auth_mode") in ("apikey", "api_key"):
            return mark, "pay-as-you-go"
        return mark, ""

    def isolation_text(self, pool, iso) -> str:
        """The write and the read-only profile; no model, no prompt."""
        return _config(iso, True) + "\n# read-only\n" + _config(iso, False)

    def _env(self, pool, base) -> dict:
        env = worker_env(base)
        env["CODEX_HOME"] = str(pool.home)
        return env

    def repo_config(self, repo) -> str:
        return _own_config(repo)

    def sandbox_launch(self, binary, pool, iso, cmd, write):
        _refuse_own_config(iso.repo)
        _write_config(pool, _config(iso, write))
        argv = [binary, "sandbox", "-P", PROFILE, "-C", str(iso.repo), "--", *cmd]
        return Launch(argv, self._env(pool, os.environ), None)

    def launch(self, binary, pool, iso, req, base_env, log):
        if req.effort not in self.efforts:
            raise BackendError(f"backend codex: effort {req.effort!r} is not one of {', '.join(self.efforts)}")
        _refuse_own_config(iso.repo)
        write = "Edit" in req.tools
        _write_config(pool, _config(iso, write, req.effort, (req.system_prompt or "") + WORKER_RULES))
        argv = [binary, "exec", "--json", "--no-subagents", "-m", req.model, "-C", str(iso.repo)]
        judge = req.role == "first-judge"
        if judge:
            schema = pool.root / "verdict.json"
            _own_dir(pool.root)
            guard.write_own(schema, json.dumps(VERDICT_SCHEMA))
            argv += ["--output-schema", str(schema)]
        argv += ["--", req.prompt]
        return Launch(argv, self._env(pool, base_env), CodexParser(pool.home, log, verdict=judge))


BACKEND = CodexBackend()
