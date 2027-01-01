"""Shared .handoff/ protocol: charter parsing, milestone state, tamper checks, and app validation.

Standard library only, Python 3.9+. Both factory-kit (Client PM/BA/QA/Judge) and the external
Engineering Orchestrator exchange state strictly through these files inside the product repo.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

import code_rules

HANDOFF_DIR = ".handoff"
MILESTONE_FILE = "milestone.json"
RECORD_FILE = "record.json"
RESEARCH_BRIEF_FILE = "research-brief.md"
RESEARCH_FILE = "research.md"
QUESTIONS_FILE = "questions.md"
ANSWERS_FILE = "answers.md"
UX_REVIEW_FILE = "ux-review.md"
BRIEF_FILE = "brief.md"
APP_FILE = "app.json"
DELIVERY_FILE = "delivery.md"
VERDICT_FILE = "verdict.md"
LAST_VERIFY_FILE = "last-verify.json"
QUALITY_CSV = "quality.csv"

CHARTER_PATH = "docs/charter.md"
SPEC_PATH = "docs/spec.md"
MAP_PATH = "docs/map.md"

STATES = (
    "research",
    "research-done",
    "spec",
    "scenarios",
    "ready-for-engineering",
    "needs-clarification",
    "orders-ready",
    "orders-done",
    "delivered",
    "accepted",
    "rejected",
    "needs-user",
    "done",
)
# The only changes to a milestone that Engineering may ask for, by the state the Client recorded.
_FROM_BUILD = ("delivered", "needs-clarification", "orders-ready")
ENGINEERING_MAY_ASK: Dict[str, Tuple[str, ...]] = {
    "research": ("research-done", "needs-clarification"),
    "ready-for-engineering": _FROM_BUILD,
    "ready-for-shop": _FROM_BUILD,
    "rejected": _FROM_BUILD,
    "orders-done": _FROM_BUILD,
}
DEFAULT_MAX_ROUNDS = 3
STACK_KEYS = ("python", "node", "react", "web", "aws-cdk")
LOCAL_HOSTS = ("127.0.0.1", "localhost")
APP_KINDS = ("http", "cli")
MAX_READY_TIMEOUT_S = 300
DEFAULT_READY_TIMEOUT_S = 60

CHARTER_FENCE = re.compile(r"^```json charter[ \t]*\r?\n(.*?)^```[ \t]*$", re.S | re.M)
REQ_RE = re.compile(r"(?m)^(?:#+\s+|-\s+|\*\s+|\|\s*)\**(R[0-9]+)\**\b")
MID_RE = re.compile(r"^m[0-9]+$")
YES_SHORT = re.compile(r"^-[A-Za-z]*y[A-Za-z]*$")
NPM_CONFIG_YES = re.compile(r"(?:--npm[_-]config[_-]yes|npm_config_yes=)", re.I)
SHELL_C = re.compile(r"^-[A-Za-z]*c$")
ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

PROTECTED_DIRS = (".claude", ".gemini", ".agents", ".git", ".factory")
PROTECTED_FILES = (".mcp.json", "claude.md", "claude.local.md", "gemini.md", "agents.md")
TEST_DIRS = {"tests", "test", "__tests__"}
SKIP_DIRS = {".git", ".handoff", ".factory", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
FACTORY_RUNTIME_FILES = frozenset(("state.json", "runs.jsonl", "verify.jsonl", "notify.log", "lock", "pause", ".gitignore", "agy.sb", "agy-guard-verified.json",
                                  "product.sb", "app-cli", "failures.json", "stop-after-step", RECORD_FILE))
NOTE_RE = re.compile(r"\.factory/note-m[0-9]+\.md")  # the Client's note, written by hand at any time


def _is_factory_runtime(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if NOTE_RE.fullmatch(norm):
        return True
    parts = norm.split("/")
    return len(parts) == 2 and parts[0] == ".factory" and parts[1] in FACTORY_RUNTIME_FILES

CDK_WORDS = ("deploy", "bootstrap", "destroy")
DEPLOY_TOOLS: Dict[str, Optional[Tuple[str, ...]]] = {
    "cdk": CDK_WORDS,
    "aws-cdk": CDK_WORDS,
    "sam": ("deploy",),
    "terraform": ("apply", "destroy"),
    "tofu": ("apply", "destroy"),
    "pulumi": ("up", "destroy"),
    "serverless": ("deploy",),
    "sls": ("deploy",),
    "netlify": ("deploy",),
    "firebase": ("deploy",),
    "fly": ("deploy", "launch"),
    "flyctl": ("deploy", "launch"),
    "wrangler": ("deploy", "publish"),
    "railway": ("up",),
    "heroku": None,
    "gcloud": None,
    "az": None,
    "aws": None,
    "stripe": None,
    "kubectl": ("apply", "create"),
    "helm": ("install", "upgrade"),
    "docker": ("push",),
}
TOOL_ALIASES = {
    "firebase-tools": "firebase",
    "netlify-cli": "netlify",
    "ntl": "netlify",
    "@railway/cli": "railway",
}
VERCEL_SAFE = ("dev", "build")
SHELLS = ("sh", "bash", "zsh", "dash")
WRAPPERS = ("env", "sudo", "time", "nohup", "command", "exec", "nice")
NPM_VALUE_FLAGS = ("--prefix", "-C", "--workspace", "-w", "--userconfig", "--cache", "--registry")
NPX_VALUE_FLAGS = ("-p", "--package", "-c", "--call", "--node-arg")
PM_VALUE_FLAGS = (
    "--filter", "-F", "--cwd", "-C", "--dir", "--prefix", "--workspace", "--registry",
    "--filter-prod", "--config", "--loglevel", "--reporter",
)
PM_BUILTINS = frozenset((
    "install", "i", "add", "remove", "rm", "run", "test", "t", "build", "start", "init", "create",
    "link", "unlink", "update", "upgrade", "up", "outdated", "audit", "cache", "config", "list",
    "ls", "why", "info", "pack", "version", "help", "exec", "dlx", "x", "ci", "dev", "lint",
    "rebuild", "store", "prune", "dedupe", "workspace", "workspaces", "global", "bin", "check",
    "node", "set", "plugin", "patch", "env", "fetch", "root",
))
SEPARATOR_CHARS = set(";&|()")
# A repo can name programs for git to run. These settings win over the repo's own; the lock keeps Engineering from
# writing the rest (.git/config, .git/hooks), see agy_guard.git_rules(); nested_repos refuses a repository moved in.
GIT_SAFE = (
    "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
    "-c", "diff.ignoreSubmodules=all",
)
SECRET_PREFIXES = ("ANTHROPIC_", "CLAUDE", "OPENAI_", "CODEX_", "MISTRAL_", "VIBE_", "AWS_")
SECRET_EXACT = {"GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL", "AGY_ADC_AUTH"}
SECRET_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class HandoffError(Exception):
    """Invalid charter, state, app manifest, or protocol violation."""


@dataclass
class Charter:
    slug: str
    stack: List[str]
    milestones: List[Tuple[str, str]]  # [(m1, outcome), ...]


@dataclass
class AppConfig:
    kind: str
    cli: str = ""
    build: str = ""
    start: str = ""
    url: str = ""
    ready: str = "/"
    ready_timeout_s: float = DEFAULT_READY_TIMEOUT_S
    suite: str = ""


def handoff_dir(repo: Path) -> Path:
    return Path(repo).resolve() / HANDOFF_DIR


def ensure_handoff_gitignore(repo: Path) -> Path:
    d = handoff_dir(repo)
    d.mkdir(parents=True, exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n", encoding="utf-8")
    return d


def read_own(path: Path, limit: Optional[int] = None) -> Optional[bytes]:
    """Read a regular file without following symlinks or blocking on FIFO pipes."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: List[bytes] = []
        left = limit
        while left is None or left > 0:
            chunk = os.read(fd, 1 << 20 if left is None else min(left, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            left = None if left is None else left - len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _write_own_bytes(path: Path, payload: bytes, mode: int = 0o600) -> None:
    """Write atomically via a random temp name in path.parent; refuse symlink parent."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise HandoffError(f"refusing to write through symlink directory: {path.parent}")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), mode)
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: object) -> None:
    _write_own_bytes(Path(path), (json.dumps(data, indent=2) + "\n").encode("utf-8"))


def atomic_write_text(path: Path, text: str) -> None:
    _write_own_bytes(Path(path), text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def strip_env(base: Mapping[str, str]) -> Dict[str, str]:
    """Drop credentials, pay-as-you-go keys and unrelated tool settings before running anything Engineering owns."""
    out = {
        k: v for k, v in base.items()
        if k not in SECRET_EXACT and not k.startswith(SECRET_PREFIXES) and not k.endswith(SECRET_SUFFIXES)
    }
    out["PYTHONDONTWRITEBYTECODE"] = "1"
    out["npm_config_yes"] = "false"
    return out


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """Every git call of the Client: it runs outside the lock, in a repo that Engineering edits."""
    return subprocess.run(["git", *GIT_SAFE, *args], cwd=str(repo), capture_output=True, text=True, check=False)


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = run_git(repo, *args)
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise HandoffError(f"git {' '.join(args)} failed: {detail}")
    return proc


def git_toplevel(path: Path) -> Optional[Path]:
    proc = run_git(path, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip()).resolve()


def git_head(repo: Path) -> str:
    proc = git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def git_changed(repo: Path) -> List[str]:
    tracked = [p for p in git(repo, "diff", "--name-only", "-z", "HEAD", check=False).stdout.split("\0") if p]
    untracked = [
        p for p in git(repo, "ls-files", "--others", "--exclude-standard", "-z", check=False).stdout.split("\0") if p
    ]
    return sorted(set(tracked) | set(untracked))


def parse_charter_text(text: str) -> Charter:
    blocks = CHARTER_FENCE.findall(text or "")
    if len(blocks) != 1:
        raise HandoffError(f"charter needs exactly one ```json charter block, found {len(blocks)}")
    try:
        data = json.loads(blocks[0])
    except ValueError as exc:
        raise HandoffError(f"charter JSON invalid: {exc}") from None
    if not isinstance(data, dict) or data.get("version") != 1:
        raise HandoffError('charter block requires {"version": 1, "slug", "stack", "milestones"}')
    slug = data.get("slug")
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise HandoffError(f"charter slug must be kebab-case, got {slug!r}")
    stack = data.get("stack")
    if not isinstance(stack, list) or not stack or not all(isinstance(s, str) and s in STACK_KEYS for s in stack):
        raise HandoffError(f"charter stack must be a non-empty subset of {', '.join(STACK_KEYS)}")
    if any(s in ("react", "web", "aws-cdk") for s in stack) and "node" not in stack:
        raise HandoffError("charter stack with react, web, or aws-cdk must also include node")
    raw_ms = data.get("milestones")
    if not isinstance(raw_ms, list) or not 1 <= len(raw_ms) <= 12:
        raise HandoffError("charter milestones must be a list of 1 to 12 outcomes")
    milestones: List[Tuple[str, str]] = []
    for i, item in enumerate(raw_ms, 1):
        if not isinstance(item, str) or not item.strip() or "\n" in item or "\r" in item:
            raise HandoffError(f"milestone {i} must be one non-empty line")
        if len(item.strip()) > 200:
            raise HandoffError(f"milestone {i} exceeds 200 characters")
        milestones.append((f"m{i}", item.strip()))
    return Charter(slug=slug, stack=list(stack), milestones=milestones)


def load_charter(repo: Path) -> Charter:
    path = Path(repo) / CHARTER_PATH
    if not path.is_file():
        raise HandoffError(f"missing {CHARTER_PATH}")
    return parse_charter_text(path.read_text(encoding="utf-8"))


def extract_requirements(spec_text: str) -> List[str]:
    """Return unique numbered requirement IDs (R1, R2, ...) found in docs/spec.md."""
    seen: List[str] = []
    for match in REQ_RE.finditer(spec_text or ""):
        rid = match.group(1)
        if rid not in seen:
            seen.append(rid)
    return seen


def fold(name: str) -> str:
    """A name as it is compared with the names the rules keep: macOS opens `conftest.py` or `CLAUDE.md` by spellings
    that lower() does not bring together. The same as lower() for an ASCII name."""
    return unicodedata.normalize("NFKC", name).casefold()


def is_protected_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    segs = [fold(s) for s in norm.split("/") if s and s != "."]
    if not segs:
        return False
    for i, seg in enumerate(segs):
        if seg in PROTECTED_DIRS:
            return True
        if i == len(segs) - 1 and seg in PROTECTED_FILES:
            return True
    return False


def is_test_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    parts = norm.split("/")
    name = parts[-1]
    lower = name.lower()
    if any(p.lower() in TEST_DIRS for p in parts[:-1]):
        return lower.endswith((".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"))
    if lower.startswith("test_") and lower.endswith(".py"):
        return True
    if lower.endswith("_test.py"):
        return True
    if re.search(r"\.(test|spec)\.(js|mjs|cjs|ts|tsx|jsx)$", lower):
        return True
    return False


def snapshot_baseline(repo: Path) -> Dict[str, object]:
    """Capture baseline HEAD commit and SHA-256 hashes of charter, spec, tests, and protected configs."""
    repo = Path(repo).resolve()
    files: Dict[str, str] = {}
    for rel in (CHARTER_PATH, SPEC_PATH):
        p = repo / rel
        if p.is_file():
            files[rel] = sha256_file(p)
    protected: Dict[str, str] = {}
    for root, dirs, filenames in os.walk(repo):
        root_p = Path(root)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS or d in (".claude", ".gemini", ".agents", ".factory"))
        for fn in sorted(filenames):
            full = root_p / fn
            if not full.is_file() or full.is_symlink():
                continue
            rel = full.relative_to(repo).as_posix()
            if rel.startswith(".handoff/") or rel.startswith(".git/") or _is_factory_runtime(rel):
                continue
            if is_protected_path(rel):
                protected[rel] = sha256_file(full)
            elif is_test_path(rel):
                files[rel] = sha256_file(full)
    return {"head": git_head(repo), "files": files, "protected": protected}


def check_tamper(repo: Path, baseline: Dict[str, object]) -> List[str]:
    """Detect edits/deletions to charter, spec, pre-existing tests, and protected agent configs."""
    repo = Path(repo).resolve()
    violations: List[str] = []
    base_files = baseline.get("files") if isinstance(baseline, dict) else {}
    if isinstance(base_files, dict):
        for rel, expected_sha in sorted(base_files.items()):
            p = repo / rel
            if not p.is_file() or p.is_symlink():
                violations.append(f"deleted or replaced protected/baseline file: {rel}")
            elif sha256_file(p) != expected_sha:
                kind = "contract doc" if rel in (CHARTER_PATH, SPEC_PATH) else "pre-existing test"
                violations.append(f"modified {kind}: {rel}")
    base_prot = baseline.get("protected") if isinstance(baseline, dict) else {}
    if not isinstance(base_prot, dict):
        base_prot = {}
    current_prot: Dict[str, str] = {}
    for root, dirs, filenames in os.walk(repo):
        root_p = Path(root)
        dirs[:] = sorted(d for d in dirs if d not in (".git", ".handoff", "node_modules", "__pycache__", ".venv", "venv"))
        for fn in sorted(filenames):
            full = root_p / fn
            if not full.is_file() and not full.is_symlink():
                continue
            rel = full.relative_to(repo).as_posix()
            if _is_factory_runtime(rel):
                continue
            if is_protected_path(rel):
                current_prot[rel] = "symlink" if full.is_symlink() else sha256_file(full)
    for rel in sorted(set(base_prot) | set(current_prot)):
        if rel not in base_prot:
            violations.append(f"added protected agent config: {rel}")
        elif rel not in current_prot:
            violations.append(f"deleted protected agent config: {rel}")
        elif base_prot[rel] != current_prot[rel]:
            violations.append(f"modified protected agent config: {rel}")
    return violations


# ---- Deploy & auto-install guards --------------------------------------------------------------

def _is_yes_flag(w: str) -> bool:
    if w == "--yes" or YES_SHORT.match(w):
        return True
    return w.startswith("--yes=") and w[6:].lower() not in ("false", "0", "")


def _npm_subcommand(words: List[str]) -> Optional[int]:
    i = 0
    while i < len(words):
        if words[i] in NPM_VALUE_FLAGS:
            i += 2
        elif words[i].startswith("-"):
            i += 1
        else:
            return i
    return None


def npx_auto_yes(command: str) -> bool:
    if NPM_CONFIG_YES.search(command):
        return True
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    for i, w in enumerate(words):
        if " " in w and w != command and npx_auto_yes(w):
            return True
        rest = words[i + 1:]
        if w == "npx":
            run = True
        elif w == "npm":
            sub = _npm_subcommand(rest)
            run = sub is not None and rest[sub] in ("exec", "x")
        else:
            run = False
        if run and any(_is_yes_flag(x) for x in rest):
            return True
    return False


def _command_parts(command: str) -> List[List[str]]:
    lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:
        tokens = re.split(r"\s+", command.replace("\n", " ; ").strip())
    parts: List[List[str]] = [[]]
    for tok in tokens:
        if tok and set(tok) <= SEPARATOR_CHARS:
            parts.append([])
        else:
            parts[-1].append(tok)
    return [p for p in parts if p]


def _tool_args(words: List[str]) -> List[str]:
    i = 0
    while i < len(words):
        if words[i] == "--":
            return words[i + 1:]
        if words[i] in NPX_VALUE_FLAGS:
            i += 2
        elif words[i].startswith("-"):
            i += 1
        else:
            break
    return words[i:]


def _pm_args(words: List[str]) -> List[str]:
    i = 0
    while i < len(words):
        w = words[i]
        if w == "--":
            return words[i + 1:]
        if w in PM_VALUE_FLAGS:
            i += 2
        elif w.startswith("-"):
            i += 1
        else:
            break
    return words[i:]


def _pm_deploys(words: List[str]) -> bool:
    args = _pm_args(words)
    if not args:
        return False
    first, tail = args[0], args[1:]
    if first == "publish" or (first == "npm" and _pm_args(tail)[:1] == ["publish"]):
        return True
    if first in ("dlx", "exec"):
        return _deploys(_tool_args(tail))
    if first in ("run", "run-script"):
        return _pm_args(tail)[:1] == ["deploy"]
    if first == "workspace":
        return _pm_deploys(tail[1:])
    if first not in PM_BUILTINS and not first.startswith(("./", "/")):
        return _deploys(args)
    return False


def _deploys(words: List[str]) -> bool:
    while words:
        w = words[0]
        if ENV_ASSIGN.match(w):
            words = words[1:]
        elif os.path.basename(w) in WRAPPERS:
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[1:]
        else:
            break
    if not words:
        return False
    if "cdk" in words and any(w in CDK_WORDS for w in words[words.index("cdk") + 1:]):
        return True
    name, rest = (words[0] if words[0].startswith("@") else os.path.basename(words[0])), words[1:]
    if name in SHELLS:
        for i, w in enumerate(rest[:-1]):
            if SHELL_C.match(w):
                return deploy_command(rest[i + 1])
    if name in ("npx", "bunx"):
        return _deploys(_tool_args(rest))
    if name in ("pnpm", "yarn", "bun"):
        return _pm_deploys(rest)
    if name == "npm":
        sub = _npm_subcommand(rest)
        if sub is None:
            return False
        if rest[sub] == "publish":
            return True
        return rest[sub] in ("exec", "x") and _deploys(_tool_args(rest[sub + 1:]))
    name = "@" + name[1:].split("@")[0] if name.startswith("@") else name.split("@")[0]
    name = TOOL_ALIASES.get(name, name)
    if name == "vercel":
        sub = next((x for x in rest if not x.startswith("-")), None)
        return sub not in VERCEL_SAFE
    if name in DEPLOY_TOOLS:
        subs = DEPLOY_TOOLS[name]
        return subs is None or any(x in subs for x in rest)
    return False


def deploy_command(cmd: str) -> bool:
    return any(_deploys(part) for part in _command_parts(cmd))


def validate_app_data(data: object) -> AppConfig:
    if not isinstance(data, dict):
        raise HandoffError("app.json must be a JSON object")
    kind = data.get("kind")
    if kind not in APP_KINDS:
        raise HandoffError(f'app.json: "kind" must be one of {", ".join(APP_KINDS)}')
    for key in ("cli", "build", "start", "url", "ready", "suite"):
        if key in data and not isinstance(data[key], str):
            raise HandoffError(f'app.json: "{key}" must be a string')
    for key in ("cli", "build", "start", "suite"):
        val = data.get(key, "")
        if val and deploy_command(val):
            raise HandoffError(f'app.json: "{key}" must not deploy, provision, or publish')
        if val and npx_auto_yes(val):
            raise HandoffError(f'app.json: "{key}" must not use npx -y/--yes or npm_config_yes')
    suite, cli = data.get("suite", "").strip(), data.get("cli", "").strip()
    if kind == "cli":
        if not cli:
            raise HandoffError('app.json: kind "cli" requires "cli"')
        return AppConfig(kind="cli", cli=cli, suite=suite)
    start = data.get("start", "").strip()
    url = data.get("url", "").strip()
    if not start or not url:
        raise HandoffError('app.json: kind "http" requires "start" and "url"')
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        port = None
    if parsed.scheme not in ("http", "https") or parsed.hostname not in LOCAL_HOSTS or not port:
        raise HandoffError('app.json: "url" must use 127.0.0.1 or localhost with an explicit port')
    ready = (data.get("ready") or "/").strip() or "/"
    if not ready.startswith("/"):
        raise HandoffError('app.json: "ready" must start with "/"')
    timeout = data.get("ready_timeout_s", DEFAULT_READY_TIMEOUT_S)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= MAX_READY_TIMEOUT_S:
        raise HandoffError(f'app.json: "ready_timeout_s" must be in (0, {MAX_READY_TIMEOUT_S}]')
    return AppConfig(
        kind="http",
        cli=cli,
        build=data.get("build", "").strip(),
        start=start,
        url=url.rstrip("/"),
        ready=ready,
        ready_timeout_s=float(timeout),
        suite=suite,
    )


def validate_app(path: Path) -> AppConfig:
    path = Path(path)
    if not os.path.lexists(path):
        raise HandoffError(f"missing {path.name}")
    raw_bytes = read_own(path, limit=1 << 20)
    if raw_bytes is None:
        raise HandoffError(f"{path.name} must be a regular file (not a symlink or pipe)")
    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HandoffError(f"invalid JSON in {path.name}: {exc}") from None
    return validate_app_data(raw)


def validate_package_scripts(repo: Path) -> List[str]:
    pkg = Path(repo) / "package.json"
    if not pkg.is_file():
        return []
    try:
        scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts")
    except (OSError, ValueError, AttributeError):
        return ["package.json could not be parsed"]
    if not isinstance(scripts, dict):
        return []
    problems: List[str] = []
    for name, cmd in sorted(scripts.items()):
        if isinstance(cmd, str) and deploy_command(cmd):
            problems.append(f"package.json script {name!r} runs a deploy/provisioning command")
        if isinstance(cmd, str) and npx_auto_yes(cmd):
            problems.append(f"package.json script {name!r} uses npx -y/--yes")
    return problems


# ---- Milestone state store --------------------------------------------------------------------

def render_research_brief(milestone: Dict[str, object], slug: str, questions_text: str) -> str:
    mid = milestone["id"]
    outcome = milestone["outcome"]
    lines = [
        f"# Research Brief — {slug} / {mid}",
        "",
        f"**Milestone outcome:** {outcome}",
        "",
        "## Read first",
        f"- `{CHARTER_PATH}` — product goal, non-goals, kill criteria, approved stack",
        f"- `{MAP_PATH}` — generated repo map (if present)",
        "",
        "## Research Questions",
        questions_text.strip(),
        "",
        "## Contract",
        "1. Do NOT edit product source code, contract docs, pre-existing tests, or protected dirs (`.factory/`, `.claude/`, `.gemini/`, `.agents/`).",
        "2. Engineering owns all technical investigation methods and sources.",
        f"3. Write verified findings, options evaluated, technical constraints, local mock/test strategy, and open product/human decisions to `{HANDOFF_DIR}/{RESEARCH_FILE}`.",
        "4. Mark milestone state `research-done` when finished.",
        f"5. If the brief is contradictory or blocked on a product/human decision before research can finish, write concrete options to `{HANDOFF_DIR}/{QUESTIONS_FILE}` and mark milestone state `needs-clarification`.",
    ]
    return "\n".join(lines) + "\n"


def client_note(repo: Path, mid: str) -> str:
    """What the Client wrote by hand for this milestone's brief, kept in its private folder; "" when there is no file."""
    path = Path(repo).resolve() / ".factory" / f"note-{mid}.md"
    if not os.path.lexists(path):
        return ""
    if git(repo, "ls-files", "--", ":(icase).factory").stdout:  # Engineering can commit a note that a checkout writes
        raise HandoffError(f"git tracks a file under .factory/, so the note at {path} cannot be trusted")
    raw = read_own(path, limit=4 << 20)
    if raw is None:
        raise HandoffError(f"{path} must be a regular file (not a symlink or pipe)")
    return raw.decode("utf-8", "replace").strip()


def render_brief(
    milestone: Dict[str, object],
    slug: str,
    requirements: List[str],
    rejected: bool = False,
    *,
    has_research: bool = False,
    has_answers: bool = False,
    note: str = "",
) -> str:
    mid = milestone["id"]
    outcome = milestone["outcome"]
    rnd = milestone["round"]
    max_rounds = milestone["max_rounds"]
    reqs = ", ".join(requirements) if requirements else "(none listed)"
    lines = [
        f"# Engineering Brief — {slug} / {mid} (round {rnd} of {max_rounds})",
        "",
        f"**Milestone outcome:** {outcome}",
        f"**Requirements in scope:** {reqs}",
        "",
        "## Read first",
        f"- `{CHARTER_PATH}` — product goal, non-goals, kill criteria, approved stack",
        f"- `{SPEC_PATH}` — behavioral requirements (source of truth; do NOT edit)",
        f"- `{MAP_PATH}` — generated repo map (if present)",
    ]
    if has_research:
        lines.append(f"- `{HANDOFF_DIR}/{RESEARCH_FILE}` — verified pre-spec research findings (if applicable)")
    if has_answers:
        lines.append(f"- `{HANDOFF_DIR}/{ANSWERS_FILE}` — Client answers to prior clarification questions")
    if rejected:
        lines += [
            f"- `{HANDOFF_DIR}/{VERDICT_FILE}` — **REJECTION FEEDBACK from Client QA/Judge** (fix root causes)",
        ]
    lines += [
        "",
        "## Contract",
        f"1. Work on branch `factory/{mid}` (create from current HEAD if absent) and commit logical checkpoints.",
        "2. Engineering owns all internal architecture, design, decomposition, review, implementation, and testing decisions.",
        f"3. Do NOT modify `{CHARTER_PATH}`, `{SPEC_PATH}`, pre-existing tests, or protected dirs (`.factory/`, `.claude/`, `.gemini/`, `.agents/`).",
        "4. Do NOT search outside the repo for hidden acceptance scenarios.",
        "5. Do NOT run deploy/provisioning commands or `npx -y`.",
        f"6. Write `{HANDOFF_DIR}/{APP_FILE}` describing how to build, start/invoke, and run the full test suite.",
        f"7. Write `{HANDOFF_DIR}/{DELIVERY_FILE}` summarizing changes and requirement-to-test mapping.",
        "8. Commit all changes cleanly and mark milestone state `delivered` only after all tests and ratchets pass.",
        f"9. If requirements are ambiguous, contradictory, or blocked by an external dependency/decision, write concrete options to `{HANDOFF_DIR}/{QUESTIONS_FILE}` and mark milestone state `needs-clarification` instead of guessing.",
    ]
    if note:
        lines += ["", "## Note from the Client", "", note]
    return "\n".join(lines) + "\n"


class RepoChanged(HandoffError):
    """The repo folder or the Client's record is no longer the one that was opened."""


def factory_dir(repo: Path) -> Path:
    """The Client's private folder. The lock keeps Engineering from reading or writing it."""
    d = Path(repo).resolve() / ".factory"
    d.mkdir(parents=True, exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n", encoding="utf-8")
    return d


def _read_milestones(path: Path) -> Dict[str, object]:
    if not os.path.lexists(path):
        raise HandoffError(f"missing {path}; run init first")
    raw_bytes = read_own(path, limit=4 << 20)
    if raw_bytes is None:
        raise HandoffError(f"{path} must be a regular file (not a symlink or pipe)")
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HandoffError(f"cannot read {path}: {exc}") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("milestones"), list):
        raise HandoffError(f"{path}: invalid format")
    return data


def _first_base(m: Mapping[str, object], *baselines: Optional[Mapping[str, object]]) -> str:
    """The first handoff's commit, set once: a later baseline would make unfinished code old code."""
    return str(m.get("quality_base") or next(filter(None, (b.get("head") for b in baselines if b)), ""))


def new_milestone(mid: str, outcome: str, max_rounds: int) -> Dict[str, object]:
    """A milestone of the record before anything was done on it."""
    return {"id": mid, "outcome": outcome, "state": "spec", "round": 1, "max_rounds": max_rounds,
            "requirements": [], "baseline": {}, "last_verify": None, "history": [], "engineering_conversation_id": ""}


class MilestoneStore:
    """The Client's record of every milestone, kept in .factory/record.json.

    `.handoff/milestone.json` is a copy that Engineering reads and edits. Of its edits the Client takes one: the new
    state of the current milestone, if ENGINEERING_MAY_ASK allows it. `ignored` says that there were others.
    """

    def __init__(self, repo: Path) -> None:
        self.repo = Path(repo).resolve()
        self.path = handoff_dir(self.repo) / MILESTONE_FILE
        self.record = self.repo / ".factory" / RECORD_FILE
        self.ignored = False
        self._seen = self._record_bytes()
        if os.path.lexists(self.record):
            self.data = _read_milestones(self.record)
            self.reload()
        else:  # a project from before 1.0.1: its shared file becomes the record at the first save
            self.data = _read_milestones(self.path)

    def _record_bytes(self) -> Optional[bytes]:
        return read_own(self.record, limit=4 << 20) if os.path.lexists(self.record) else None

    def check_unchanged(self) -> None:
        """Raise RepoChanged if the record on disk is not the one this object last read or wrote."""
        if self._record_bytes() != self._seen:
            raise RepoChanged(f"{self.record} was changed or replaced by something else")

    def reload(self) -> None:
        """Take the state Engineering asks for; keep the rest as this object holds it, whatever is on disk."""
        try:
            shared = _read_milestones(self.path)
        except HandoffError:
            self.ignored = True  # removed or unreadable: the next save writes it again
            return
        m = self.current()
        if m is not None:
            entry = next((x for x in shared["milestones"] if isinstance(x, dict) and x.get("id") == m["id"]), {})  # type: ignore[union-attr]
            if entry.get("state") in ENGINEERING_MAY_ASK.get(str(m["state"]), ()):
                m["state"] = entry["state"]
        self.ignored = json.dumps(shared, sort_keys=True) != json.dumps(self.data, sort_keys=True)

    def save(self) -> None:
        # The record goes last: after a crash in between, the Client redoes its own step instead of skipping it.
        self.check_unchanged()
        ensure_handoff_gitignore(self.repo)
        self.data["code_rules_sha"] = code_rules.checker_sha()
        atomic_write_json(self.path, self.data)
        atomic_write_json(factory_dir(self.repo) / RECORD_FILE, self.data)
        self._seen = self._record_bytes()

    @classmethod
    def init(cls, repo: Path, charter: Charter, max_rounds: int = DEFAULT_MAX_ROUNDS) -> "MilestoneStore":
        repo = Path(repo).resolve()
        ensure_handoff_gitignore(repo)
        items = [new_milestone(mid, outcome, max_rounds) for mid, outcome in charter.milestones]
        data = {
            "version": 1,
            "slug": charter.slug,
            "stack": charter.stack,
            "max_rounds": max_rounds,
            "accepted_count": 0,
            "milestones": items,
        }
        store = cls.__new__(cls)
        store.repo, store.path = repo, handoff_dir(repo) / MILESTONE_FILE
        store.record, store.ignored, store.data = repo / ".factory" / RECORD_FILE, False, data
        store._seen = store._record_bytes()
        store.save()
        return store

    @property
    def slug(self) -> str:
        return str(self.data["slug"])

    @property
    def milestones(self) -> List[Dict[str, object]]:
        return self.data["milestones"]  # type: ignore[return-value]

    def current(self) -> Optional[Dict[str, object]]:
        for m in self.milestones:
            if m["state"] != "accepted":
                return m
        return None

    def done_ids(self) -> List[str]:
        return [str(m["id"]) for m in self.milestones if m["state"] == "accepted"]

    def request_research(
        self,
        questions_text: str,
        baseline: Optional[Dict[str, object]] = None,
    ) -> Dict[str, object]:
        self.check_unchanged()
        m = self.current()
        if m is None:
            raise HandoffError("all milestones are already accepted")
        if baseline is not None and not m.get("baseline"):
            m["baseline"] = baseline
        m["state"] = "research"
        brief = render_research_brief(m, self.slug, questions_text)
        atomic_write_text(handoff_dir(self.repo) / RESEARCH_BRIEF_FILE, brief)
        self.save()
        return m

    def _write_brief(self, m: Dict[str, object], requirements: List[str], rejected: bool) -> None:
        """The brief is written anew each time, so the Client's note is added to each one."""
        hd = handoff_dir(self.repo)
        brief = render_brief(
            m,
            self.slug,
            requirements,
            rejected,
            has_research=(hd / RESEARCH_FILE).is_file(),
            has_answers=(hd / ANSWERS_FILE).is_file(),
            note=client_note(self.repo, str(m["id"])),
        )
        atomic_write_text(hd / BRIEF_FILE, brief)

    def prepare_handoff(
        self,
        requirements: List[str],
        baseline: Dict[str, object],
    ) -> Dict[str, object]:
        self.check_unchanged()
        m = self.current()
        if m is None:
            raise HandoffError("all milestones are already accepted")
        m["requirements"] = list(requirements)
        m["quality_base"] = _first_base(m, baseline)
        m["baseline"] = baseline
        m["state"] = "ready-for-engineering"
        self.data["accepted_count"] = len(self.done_ids())
        self._write_brief(m, requirements, rejected=False)
        self.save()
        return m

    def record_answers(
        self,
        answers_text: str,
        *,
        requirements: Optional[List[str]] = None,
        baseline: Optional[Dict[str, object]] = None,
        next_state: str = "ready-for-engineering",
    ) -> Dict[str, object]:
        if next_state not in STATES:
            raise HandoffError(f"unknown state: {next_state}")
        self.check_unchanged()
        m = self.current()
        if m is None:
            raise HandoffError("no active milestone")
        hd = handoff_dir(self.repo)
        atomic_write_text(hd / ANSWERS_FILE, answers_text.rstrip() + "\n")
        if requirements is not None:
            m["requirements"] = list(requirements)
        if next_state == "ready-for-engineering":
            m["quality_base"] = _first_base(m, m.get("baseline"), baseline)
        if baseline is not None:
            m["baseline"] = baseline
        m["state"] = next_state
        if next_state == "ready-for-engineering":
            reqs = [str(r) for r in m.get("requirements", [])]  # type: ignore[union-attr]
            self._write_brief(m, reqs, rejected=int(m.get("round", 1)) > 1)
        self.save()
        return m

    def mark_state(self, state: str) -> Dict[str, object]:
        if state not in STATES:
            raise HandoffError(f"unknown state: {state}")
        m = self.current()
        if m is None:
            raise HandoffError("no active milestone")
        m["state"] = state
        self.save()
        return m

    def record_verify(self, summary: Dict[str, object]) -> None:
        self.check_unchanged()
        m = self.current()
        if m is None:
            raise HandoffError("no active milestone")
        m["last_verify"] = summary
        atomic_write_json(handoff_dir(self.repo) / LAST_VERIFY_FILE, summary)
        self.save()

    def accept(self, note: str = "") -> Dict[str, object]:
        self.check_unchanged()
        m = self.current()
        if m is None:
            raise HandoffError("no active milestone")
        m["state"] = "accepted"
        self.data["accepted_count"] = len(self.done_ids())
        m.setdefault("history", []).append(  # type: ignore[attr-defined]
            {"t": time.time(), "round": m["round"], "verdict": "ACCEPTED", "note": note}
        )
        verdict = (
            f"# Client Verdict — {m['id']} (round {m['round']})\n\n"
            f"**Status:** ACCEPTED\n\n"
            f"{note or 'All tamper checks, quality ratchets, suite tests, and hidden acceptance scenarios passed.'}\n"
        )
        atomic_write_text(handoff_dir(self.repo) / VERDICT_FILE, verdict)
        # Answers belong to this milestone: keep them under its name so the next one is not offered them.
        answers = handoff_dir(self.repo) / ANSWERS_FILE
        if os.path.lexists(answers):
            os.replace(answers, answers.with_name(f"answers-{m['id']}.md"))
        self.save()
        return m

    def reject(self, verdict_text: str) -> Dict[str, object]:
        self.check_unchanged()
        m = self.current()
        if m is None:
            raise HandoffError("no active milestone")
        rnd = int(m["round"])
        max_rounds = int(m["max_rounds"])
        m.setdefault("history", []).append(  # type: ignore[attr-defined]
            {"t": time.time(), "round": rnd, "verdict": "REJECTED"}
        )
        atomic_write_text(handoff_dir(self.repo) / VERDICT_FILE, verdict_text.rstrip() + "\n")
        if rnd >= max_rounds:
            m["state"] = "needs-user"
        else:
            m["round"] = rnd + 1
            m["state"] = "rejected"
            reqs = [str(r) for r in m.get("requirements", [])]  # type: ignore[union-attr]
            self._write_brief(m, reqs, rejected=True)
        self.save()
        return m

    def reopen(self) -> Dict[str, object]:
        m = self.current()
        if m is None:
            raise HandoffError("no active milestone")
        if m.get("state") == "needs-clarification":
            m["state"] = "ready-for-engineering"
            self.save()
            return m
        m.pop("orders", None)  # the round restarts, with its batches; no review made before is one of the new round
        m.update({k: [{**r, "verdicts": -1} for r in v] for k, v in m.items() if k == "claude_reviews"}, round=1)
        m["state"] = "rejected" if (handoff_dir(self.repo) / VERDICT_FILE).is_file() else "ready-for-engineering"
        self.save()
        return m


def migrate_from_factory(repo: Path, max_rounds: int = DEFAULT_MAX_ROUNDS) -> Tuple["MilestoneStore", int]:
    """Non-destructively initialize .handoff/milestone.json from a factory-kit repo.

    Reads docs/charter.md and optional .factory/milestones.json (left as it is). Milestones marked
    `done` in factory-kit are preserved as `accepted`; the first unfinished milestone starts at
    `spec`. Refuses if .handoff/milestone.json already exists.
    """
    repo = Path(repo).resolve()
    target = handoff_dir(repo) / MILESTONE_FILE
    if os.path.lexists(target):
        raise HandoffError(f"{target} already exists; refusing to overwrite")
    charter = load_charter(repo)
    done_ids = set()
    legacy_path = repo / ".factory" / "milestones.json"
    if os.path.lexists(legacy_path):
        raw = read_own(legacy_path, limit=4 << 20)
        if raw is None:
            raise HandoffError(f"{legacy_path} must be a regular file (not a symlink or pipe)")
        try:
            legacy = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise HandoffError(f"invalid JSON in {legacy_path}: {exc}") from None
        for entry in legacy.get("milestones", []) if isinstance(legacy, dict) else []:
            if isinstance(entry, dict) and entry.get("state") == "done" and isinstance(entry.get("id"), str):
                done_ids.add(entry["id"])
    store = MilestoneStore.init(repo, charter, max_rounds=max_rounds)
    preserved = 0
    for m in store.milestones:
        if str(m["id"]) in done_ids:
            m["state"] = "accepted"
            m["history"] = [{"t": time.time(), "round": 0, "verdict": "ACCEPTED", "note": "Preserved from factory-kit"}]
            preserved += 1
    store.save()
    return store, preserved
