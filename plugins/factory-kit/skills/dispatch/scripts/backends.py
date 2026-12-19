"""The backend seam, routing config and per-backend settings (contracts C3a, C6).

A backend knows how to build one session's command line and environment and
which parser reads its output. The dispatcher never names a flag itself.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_backends.py
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Protocol

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from pacing import ClaudeStreamParser, EventParser  # noqa: E402

NOT_IMPLEMENTED = "backend codex: not implemented in phase 1"
DEFAULT_LIMIT_WAIT_MS = 60000


EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "medium"
# The CLI reads these, and the Claude app sets one in each session's shell: a worker must not
# inherit the effort of whatever session started the dispatcher.
EFFORT_ENV = ("CLAUDE_EFFORT", "CLAUDE_CODE_EFFORT_LEVEL")


class BackendError(Exception):
    pass


@dataclass
class StepRequest:
    prompt: str  # C10, the ticket
    model: str
    budget_usd: float
    system_prompt: str  # the identity's role prompt
    system_mode: str  # "replace" | "append"
    tools: list[str]  # built-in tools, e.g. ["Read", "Edit", "Bash"]
    allowed: list[str]  # permission rules, e.g. ["Edit(textkit/slug.py)"]
    denied: list[str] = field(default_factory=list)  # deny rules, e.g. ["Read(//abs/x/**)"]
    effort: str = DEFAULT_EFFORT  # one of EFFORTS, always passed on


class Backend(Protocol):
    name: str
    default_limits: dict[str, float]

    def resolve_binary(self, explicit: str | None) -> str:
        """BackendError if not an executable file."""

    def command(self, binary: str, req: StepRequest) -> list[str]: ...

    def env(self, base: Mapping[str, str], cfg: dict) -> dict[str, str]:
        """cfg is config["backends"][name]."""

    def parser(self) -> EventParser: ...


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


class ClaudeBackend:
    name = "claude"
    default_limits = {"five_hour": 0.85, "seven_day": 0.70}

    def resolve_binary(self, explicit: str | None) -> str:
        """explicit > env FACTORY_CLAUDE > PATH lookup > ~/.local/bin/claude."""
        candidate = (
            explicit
            or os.environ.get("FACTORY_CLAUDE")
            or shutil.which("claude")
            or str(Path.home() / ".local" / "bin" / "claude")
        )
        if not _executable(candidate):
            raise BackendError(f"backend claude: not an executable file: {candidate}")
        return candidate

    def command(self, binary: str, req: StepRequest) -> list[str]:
        # The prompt stays right after -p: --tools and --allowedTools are variadic.
        argv = [
            binary, "-p", req.prompt,
            "--model", req.model,
            "--effort", req.effort,
            "--output-format", "stream-json",
            "--verbose",
            "--safe-mode",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--setting-sources", "project,local",
            "--permission-mode", "dontAsk",
            "--system-prompt" if req.system_mode == "replace" else "--append-system-prompt",
            req.system_prompt,
            "--tools", ",".join(req.tools),
            "--allowedTools", ",".join(req.allowed),
            "--max-budget-usd", f"{req.budget_usd:.2f}",
        ]
        if req.denied:
            at = argv.index("--allowedTools") + 2
            argv[at:at] = ["--disallowedTools", ",".join(req.denied)]
        return argv

    def env(self, base: Mapping[str, str], cfg: dict) -> dict[str, str]:
        env = {k: v for k, v in base.items() if k not in EFFORT_ENV}
        env.update({
            "CLAUDE_CODE_RETRY_WATCHDOG": "1",
            "CLAUDE_CODE_RETRY_WATCHDOG_MAX_USAGE_LIMIT_WAIT_MS": str(cfg["limit_wait_ms"]),
            "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "KIT_ROUTING": "off",
        })
        return env

    def parser(self) -> EventParser:
        return ClaudeStreamParser()


class CodexBackend:
    """Placeholder for a later phase: every method raises.

    The documented `codex exec` non-interactive mode
    (developers.openai.com/codex/noninteractive, read 2026-12-13):
    - command: codex exec --json --sandbox workspace-write [-o <last-message file>] "<prompt>"
    - JSONL events: thread.started, turn.started, item.* (an agent_message item
      carries `text`), turn.completed with `usage` {input_tokens,
      cached_input_tokens, output_tokens, reasoning_output_tokens},
      turn.failed, error.
    - No cost and no rate-limit event are documented, so cost_usd and usage
      will be None.
    """

    name = "codex"
    default_limits: dict[str, float] = {}

    def resolve_binary(self, explicit: str | None) -> str:
        raise BackendError(NOT_IMPLEMENTED)

    def command(self, binary: str, req: StepRequest) -> list[str]:
        raise BackendError(NOT_IMPLEMENTED)

    def env(self, base: Mapping[str, str], cfg: dict) -> dict[str, str]:
        raise BackendError(NOT_IMPLEMENTED)

    def parser(self) -> EventParser:
        raise BackendError(NOT_IMPLEMENTED)


BACKENDS: dict[str, Backend] = {"claude": ClaudeBackend(), "codex": CodexBackend()}


def get_backend(name: str) -> Backend:
    try:
        return BACKENDS[name]
    except (KeyError, TypeError):
        raise BackendError(f"backend {name}: unknown; known: claude, codex") from None


DEFAULT_CONFIG: dict = {
    "version": 1,
    "routing": {"default": "claude", "roles": {}},
    "backends": {
        "claude": {
            "limits": dict(ClaudeBackend.default_limits),
            "limit_wait_ms": DEFAULT_LIMIT_WAIT_MS,
        }
    },
}


def _check_limits(name: str, limits: object) -> dict[str, float]:
    if not isinstance(limits, dict):
        raise BackendError(f"config: backends.{name}.limits must be an object")
    for window, value in limits.items():
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1
        if not ok:
            raise BackendError(f"config: backends.{name}.limits.{window} must be a number from 0 to 1")
    return limits


def load_config(path: Path) -> dict:
    """Read config.json (C6), writing the default file when absent.

    Missing keys are filled from the defaults. BackendError for an unreadable
    file, a routed backend not in BACKENDS, or a limit outside 0-1.
    """
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n")
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise BackendError(f"config {path}: cannot read: {exc}") from None
    if not isinstance(raw, dict):
        raise BackendError(f"config {path}: must be a JSON object")

    config = copy.deepcopy(DEFAULT_CONFIG)
    if isinstance(raw.get("version"), int):
        config["version"] = raw["version"]

    routing = raw.get("routing", {})
    if not isinstance(routing, dict):
        raise BackendError("config: routing must be an object")
    if "default" in routing:
        config["routing"]["default"] = routing["default"]
    if "steps" in routing:
        raise BackendError("config: routing.steps is now routing.roles")
    roles = routing.get("roles", {})
    if not isinstance(roles, dict):
        raise BackendError("config: routing.roles must be an object")
    config["routing"]["roles"] = dict(roles)

    backends = raw.get("backends", {})
    if not isinstance(backends, dict):
        raise BackendError("config: backends must be an object")
    for name, section in backends.items():
        if not isinstance(section, dict):
            raise BackendError(f"config: backends.{name} must be an object")
        target = config["backends"].setdefault(name, {})
        base_limits = dict(BACKENDS[name].default_limits) if name in BACKENDS else {}
        target["limits"] = {**base_limits, **target.get("limits", {})}
        if "limits" in section:
            if not isinstance(section["limits"], dict):
                raise BackendError(f"config: backends.{name}.limits must be an object")
            target["limits"].update(section["limits"])
        for key, value in section.items():
            if key != "limits":
                target[key] = value
    for name, section in config["backends"].items():
        _check_limits(name, section.get("limits", {}))
        wait = section.get("limit_wait_ms", DEFAULT_LIMIT_WAIT_MS)
        if name == "claude" and (isinstance(wait, bool) or not isinstance(wait, int) or wait < 0):
            raise BackendError("config: backends.claude.limit_wait_ms must be a non-negative integer")

    routed = [config["routing"]["default"], *config["routing"]["roles"].values()]
    for name in routed:
        if not isinstance(name, str) or name not in BACKENDS:
            raise BackendError(f"backend {name}: unknown; known: claude, codex")
    return config


def route(config: dict, role: str) -> str:
    routing = config["routing"]
    return routing["roles"].get(role, routing["default"])
