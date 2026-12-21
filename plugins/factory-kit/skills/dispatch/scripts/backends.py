"""The backend seam, routing config and per-backend settings (contracts C3a, C6).

A backend knows how to build one session's command line and environment and
which parser reads its output. The dispatcher never names a flag itself.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_backends.py
"""
from __future__ import annotations

import copy
import fcntl
import importlib
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Protocol

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from pacing import ClaudeStreamParser, EventParser, classify  # noqa: E402,F401  (classify is re-exported)

DEFAULT_LIMIT_WAIT_MS = 60000
CLAUDE_ONLY = ("planner", "scenario-writer", "judge")  # roles that never run on a worker pool
CLAUDE_POOL = "claude-plan"
DEFAULT_POOL_ROOT = "~/.factory-pools"
DEFAULT_MAX_TURNS = 100
BACKEND_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")
POOL_NAME = re.compile(r"[a-z][a-z0-9_-]*\Z")
POOL_KEYS = ("backend", "root", "binary", "network", "limits", "models", "deny", "allow", "max_turns")
# Appended to a worker's system prompt.
WORKER_RULES = (
    "\n\nRules for this session: do not run git commit or any other git command that changes "
    "history; do not install packages or run a package manager; do not read, list or write any "
    "path outside the working directory.\n")
SECRET_PREFIXES = ("ANTHROPIC_", "CLAUDE", "OPENAI_", "CODEX_", "MISTRAL_", "VIBE_", "AWS_")
SECRET_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET")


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
    role: str = ""  # the identity's role: which pool list serves it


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


CLAUDE = ClaudeBackend()
CLAUDE.efforts = EFFORTS


def get_backend(name: str):
    """"claude", else the object BACKEND of backend_<name>.py beside this file (imported on first use)."""
    if name == "claude":
        return CLAUDE
    if not isinstance(name, str) or not BACKEND_NAME.match(name):
        raise BackendError(f"backend {name}: unknown")
    module = f"backend_{name}"
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name == module:
            raise BackendError(f"backend {name}: unknown") from None
        raise BackendError(f"backend {name}: cannot load: {exc}") from None
    except Exception as exc:  # a broken module is a config problem, not a crash
        raise BackendError(f"backend {name}: cannot load: {exc}") from None
    backend = getattr(mod, "BACKEND", None)
    if backend is None:
        raise BackendError(f"backend {name}: {module}.py has no BACKEND")
    return backend


@dataclass(frozen=True)
class Pool:
    name: str
    backend: str
    root: Path
    binary: str  # "" = let the backend find it
    network: bool
    limits: dict
    models: dict  # role -> ["model@effort", ...]
    deny: tuple
    max_turns: int
    allow: tuple = ()  # more paths the worker may read, as absolute real paths

    @property
    def home(self) -> Path:
        """CODEX_HOME or VIBE_HOME of this pool."""
        return self.root / "home"


@dataclass(frozen=True)
class Isolation:
    repo: Path
    denied: tuple
    private: tuple
    network: bool
    guards: tuple = ()
    read_only: tuple = ()


@dataclass
class Launch:
    cmd: list
    env: dict
    parser: object


class WorkerBackend(Protocol):
    """Codex and Vibe: one file `backend_<name>.py` each, exposing BACKEND."""

    name: str
    default_limits: dict
    efforts: tuple
    default_models: dict  # role -> ["model@effort", ...]
    agent_files: tuple

    def resolve_binary(self, explicit: str | None) -> str: ...  # always absolute

    def signin(self, pool: Pool) -> tuple: ...  # (mark, problem)

    def isolation_text(self, pool: Pool, iso: Isolation) -> str: ...

    def sandbox_launch(self, binary: str, pool: Pool, iso: Isolation, cmd: list, write: bool) -> Launch: ...

    def launch(self, binary: str, pool: Pool, iso: Isolation, req: StepRequest, base_env: Mapping[str, str],
               log: Path) -> Launch: ...


def worker_env(base: Mapping[str, str]) -> dict:
    """The environment a worker starts from: no secret, no other tool's settings."""
    env = {}
    for key, value in base.items():
        upper = key.upper()
        if upper.startswith(SECRET_PREFIXES) or upper.endswith(SECRET_SUFFIXES):
            continue
        env[key] = value
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def lock_pool(pool: Pool):
    """Take the pool's lock (root/"lock") without waiting: the open file, or None if held."""
    pool.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fh = open(pool.root / "lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def split_model(entry: str) -> tuple:
    """"gpt-6.2-sol@medium" -> ("gpt-6.2-sol", "medium"); no "@" -> an empty effort."""
    model, sep, effort = str(entry).rpartition("@")
    return (model, effort) if sep else (str(entry), "")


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
    file, a route that cannot work (see check_routes), or a limit outside 0-1.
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
        try:
            base_limits = dict(get_backend(name).default_limits)
        except BackendError:
            base_limits = {}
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

    if "pools" in raw:
        if not isinstance(raw["pools"], dict):
            raise BackendError("config: pools must be an object")
        config["pools"] = copy.deepcopy(raw["pools"])
    check_routes(config)
    return config


def _check_models(where: str, backend: object, models: object) -> dict:
    if not isinstance(models, dict):
        raise BackendError(f"{where}.models must be an object")
    efforts = getattr(backend, "efforts", EFFORTS)
    for role, entries in models.items():
        ok = isinstance(entries, list) and entries and all(isinstance(e, str) and e for e in entries)
        if not ok:
            raise BackendError(f"{where}.models.{role} must be a non-empty list of \"model@effort\"")
        for entry in entries:
            model, effort = split_model(entry)
            if not model:
                raise BackendError(f"{where}.models.{role}: {entry!r} names no model")
            if effort and effort not in efforts:
                raise BackendError(f"{where}.models.{role}: effort {effort!r} is not one of {', '.join(efforts)}")
    return {role: list(entries) for role, entries in models.items()}


def _path(where: str, value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise BackendError(f"{where} must be a path")
    return Path(value).expanduser().resolve()


def _pool(config: dict, name: str, raw: object) -> Pool:
    where = f"config: pools.{name}"
    if not isinstance(name, str) or not POOL_NAME.match(name):
        raise BackendError(f"config: pool name {name!r} must be lower case letters, digits, - and _")
    if not isinstance(raw, dict):
        raise BackendError(f"{where} must be an object")
    unknown = [key for key in raw if key not in POOL_KEYS]
    if unknown:
        raise BackendError(f"{where}: unknown key {', '.join(map(str, unknown))}")
    if "backend" not in raw:
        raise BackendError(f"{where}: missing backend")
    backend_name = raw["backend"]
    backend = get_backend(backend_name)
    if backend_name != "claude" and not hasattr(backend, "default_models"):
        raise BackendError(f"{where}: backend {backend_name} is not a worker backend")
    root = _path(f"{where}.root", raw["root"]) if "root" in raw else (
        Path(DEFAULT_POOL_ROOT).expanduser() / name).resolve()
    binary = ""
    if "binary" in raw:
        if not isinstance(raw["binary"], str) or not os.path.isabs(os.path.expanduser(raw["binary"])):
            raise BackendError(f"{where}.binary must be an absolute path")
        binary = str(_path(f"{where}.binary", raw["binary"]))
    network = raw.get("network", True)
    if "network" in raw and backend_name != "codex":
        raise BackendError(f"{where}: network is for codex pools only")
    if not isinstance(network, bool):
        raise BackendError(f"{where}.network must be true or false")
    base = config.get("backends", {}).get("claude", {}).get("limits") if backend_name == "claude" else None
    limits = dict(base if isinstance(base, dict) else backend.default_limits)
    if "limits" in raw:
        if not isinstance(raw["limits"], dict):
            raise BackendError(f"{where}.limits must be an object")
        limits.update(raw["limits"])
    _check_limits(f"pools.{name}", limits)
    models = _check_models(where, backend, raw.get("models", {}))
    paths = {}
    for key in ("deny", "allow"):
        value = raw.get(key, [])
        if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
            raise BackendError(f"{where}.{key} must be a list of paths")
        if key == "allow" and not all(os.path.isabs(os.path.expanduser(x)) for x in value):
            raise BackendError(f"{where}.allow must be absolute paths")
        paths[key] = tuple(str(_path(f"{where}.{key}", x)) for x in value)
    max_turns = raw.get("max_turns", DEFAULT_MAX_TURNS)
    if isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns < 1:
        raise BackendError(f"{where}.max_turns must be a positive integer")
    return Pool(name, backend_name, root, binary, network, limits, models,
                paths["deny"], max_turns, paths["allow"])


def load_pools(config: dict) -> dict:
    """{name: Pool}. With no Claude pool in `pools` (or no `pools`), `claude-plan` is added."""
    raw = config.get("pools", {})
    if not isinstance(raw, dict):
        raise BackendError("config: pools must be an object")
    pools = {name: _pool(config, name, section) for name, section in raw.items()}
    if not any(pool.backend == "claude" for pool in pools.values()):
        if CLAUDE_POOL in pools:
            raise BackendError(f"config: pools.{CLAUDE_POOL} must use the claude backend")
        pools[CLAUDE_POOL] = _pool(config, CLAUDE_POOL, {"backend": "claude"})
    return pools


def ladder_for(pool: Pool, role: str) -> list | None:
    """"model@effort" entries for the role on this pool; None = use the identity's lists (Claude only)."""
    entries = pool.models.get(role)
    if not entries and pool.backend != "claude":
        entries = getattr(get_backend(pool.backend), "default_models", {}).get(role)
    return list(entries) if entries else None


def _names(config: dict, pools: dict, role: str, value: object) -> list:
    """The pool names a routing value stands for, in order."""
    items = value if isinstance(value, list) else [value]
    names = []
    for item in items:
        if not isinstance(item, str):
            raise BackendError(f"config: routing for {role}: {item!r} is not a pool name")
        if item == "claude" and item not in pools:
            item = CLAUDE_POOL if CLAUDE_POOL in pools else next(
                (n for n, p in pools.items() if p.backend == "claude"), item)
        if item not in pools:
            if "pools" not in config:
                try:
                    get_backend(item)
                except BackendError:
                    raise BackendError(f"backend {item}: unknown") from None
                raise BackendError(f"backend {item}: a worker backend needs `pools` in config.json")
            raise BackendError(f"pool {item}: unknown (routing for {role})")
        names.append(item)
    return names


def routes(config: dict, role: str) -> list:
    """Pool names in order for a role. [] only for a first-judge that is not listed (it has no default)."""
    pools = load_pools(config)
    routing = config["routing"]
    roles = routing.get("roles", {})
    if role in roles:
        value = roles[role]
    elif role == "first-judge":
        return []
    else:
        value = routing["default"]
    names = _names(config, pools, role, value)
    if not names and role != "first-judge":
        raise BackendError(f"config: routing for {role} names no pool")
    for name in names:
        pool = pools[name]
        if pool.backend != "claude" and role in CLAUDE_ONLY:
            raise BackendError(f"config: {role} runs on a Claude pool only, not {name}")
        if pool.backend == "claude" and role == "first-judge":
            raise BackendError(f"config: first-judge needs a worker pool, not {name}")
        if pool.backend != "claude" and not ladder_for(pool, role):
            raise BackendError(f"config: pool {name} has no models for {role}")
    return names


def check_routes(config: dict) -> None:
    """BackendError for any route that cannot work: run by load_config."""
    pools = load_pools(config)
    routing = config["routing"]
    _names(config, pools, "default", routing["default"])
    for role in dict.fromkeys([*routing.get("roles", {}), *CLAUDE_ONLY]):
        routes(config, role)


def route(config: dict, role: str) -> str:
    """The backend of the role's first pool. For the dispatcher until it picks pools itself."""
    pools = load_pools(config)
    names = routes(config, role)
    if not names:
        raise BackendError(f"config: no route for {role}")
    backend = pools[names[0]].backend
    if backend != "claude":
        raise BackendError(f"backend {backend}: the dispatcher cannot run worker pools yet")
    return backend
