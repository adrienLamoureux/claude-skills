"""Milestone state, ticket checks and step prompts (frozen contracts C10, C11).

Pure logic, standard library only: no git, no subprocess. The state file is
`<state-dir>/milestones.json`, written atomically (tmp file, then os.replace).

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_milestones.py
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import store  # noqa: E402

MSTATES = ("plan", "scenarios", "build", "fix", "done", "needs-user")
MAX_TICKETS, MAX_FIX_TICKETS, MAX_VERIFY_ROUNDS, MAX_TICKET_LINES = 8, 3, 3, 400
MAX_FAILURE_LINES = 40
DOCS = ("docs/charter.md", "docs/spec.md", "docs/architecture.md")
FORBIDDEN_OWNS = ("package.json", "package-lock.json", ".gitignore",
                  "docs/charter.md", "docs/spec.md", "docs/architecture.md")
TEST_RUNNERS = ("python3", "node", "npm", "npx")
PROTECTED_DIRS = (".claude", ".git")  # a path segment with one of these names, at any depth
PROTECTED_FILES = (".mcp.json", "claude.md", "claude.local.md")  # file names, at any depth
# Paths a glob must not cover (gates.py matches owns with fnmatch.fnmatchcase, `*` crosses `/`).
# Lower case: the glob is lower-cased before it is matched.
PROTECTED_PROBES = (".claude/settings.json", ".claude/settings.local.json", ".claude/x",
                    ".claude/agents/x.md", ".claude/commands/x.md", ".claude/skills/x/skill.md",
                    ".git/hooks/post-commit", ".git/config", ".mcp.json", "claude.md", "claude.local.md")
INSTALL_WORDS = ("install", "i", "ci", "add", "update")
PACKAGE_RUNNERS = ("npm", "npx", "yarn", "pnpm")
CDK_WORDS = ("deploy", "bootstrap", "destroy")
TICKETS_RE = re.compile(r"^```json tickets[ \t]*\r?\n(.*?)^```", re.S | re.M)
MID_RE = re.compile(r"^m[0-9]+$")


class MilestoneError(Exception):
    pass


class Milestones:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        try:
            data = json.loads(self.path.read_text())
        except OSError as e:
            raise MilestoneError(f"cannot read {self.path}: {e}") from e
        except ValueError as e:
            raise MilestoneError(f"invalid JSON in {self.path}: {e}") from e
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("milestones"), list):
            raise MilestoneError(f"{self.path}: expected {{\"version\": 1, \"milestones\": [...]}}")
        self.items: list[dict] = []
        for i, m in enumerate(data["milestones"]):
            if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not isinstance(m.get("outcome"), str):
                raise MilestoneError(f"milestones[{i}]: needs string id and outcome")
            if m.get("state") not in MSTATES:
                raise MilestoneError(f"milestone {m['id']}: bad state {m.get('state')!r}")
            m.setdefault("verify_rounds", 0)
            m.setdefault("tickets", [])
            m.setdefault("verify_failure", [])
            m.setdefault("last_failure", [])
            m.setdefault("note", "")
            self.items.append(m)

    @classmethod
    def create(cls, path: Path, items: list[tuple[str, str]]) -> "Milestones":
        if Path(path).exists():
            return cls(path)
        ms = cls.__new__(cls)
        ms.path = Path(path)
        ms.items = [{"id": mid, "outcome": outcome, "state": "plan", "verify_rounds": 0, "tickets": [],
                     "verify_failure": [], "last_failure": [], "note": ""} for mid, outcome in items]
        ms.save()
        return ms

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w") as f:
            json.dump({"version": 1, "milestones": self.items}, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def get(self, mid: str) -> dict:
        for m in self.items:
            if m["id"] == mid:
                return m
        raise MilestoneError(f"no milestone {mid!r}")

    def current(self) -> dict | None:
        for m in self.items:
            if m["state"] != "done":
                return m
        return None

    def planned(self, mid: str, tickets: list[dict]) -> None:
        m = self.get(mid)
        m.update(tickets=list(tickets), state="scenarios", last_failure=[])
        self.save()

    def scenarios_ready(self, mid: str) -> None:
        self.get(mid).update(state="build", last_failure=[])
        self.save()

    def verified(self, mid: str) -> None:
        self.get(mid)["state"] = "done"
        self.save()

    def verify_failed(self, mid: str, lines: list[str], max_rounds: int) -> str:
        m = self.get(mid)
        m["verify_rounds"] += 1
        m["verify_failure"] = [str(x) for x in lines[:MAX_FAILURE_LINES]]
        if m["verify_rounds"] >= max_rounds:
            m["state"], m["note"] = "needs-user", f"verify failed {m['verify_rounds']} times"
        else:
            m["state"] = "fix"
        self.save()
        return m["state"]

    def fixed(self, mid: str, tickets: list[dict]) -> None:
        m = self.get(mid)
        m["tickets"] = m["tickets"] + list(tickets)
        m.update(state="build", last_failure=[])
        self.save()

    def failed(self, mid: str, lines: list[str]) -> None:
        self.get(mid)["last_failure"] = [str(x) for x in lines[:MAX_FAILURE_LINES]]
        self.save()

    def reopen(self) -> list[str]:
        opened = []
        for m in self.items:
            if m["state"] == "needs-user":
                m.update(state="build", verify_rounds=0, note="")
                opened.append(m["id"])
        if opened:
            self.save()
        return opened

    def all_tickets(self) -> list[dict]:
        return [t for m in self.items for t in m["tickets"]]


def parse_tickets(text: str) -> list | None:
    """The last json-tickets block in text, if it holds a JSON list."""
    blocks = TICKETS_RE.findall(text or "")
    if not blocks:
        return None
    try:
        tickets = json.loads(blocks[-1])
    except ValueError:
        return None
    return tickets if isinstance(tickets, list) else None


GLOB_CHARS = "*?["


def _protected(segments: list[str], literal_only: bool) -> bool:
    for i, seg in enumerate(segments):
        if literal_only and any(c in seg for c in GLOB_CHARS):
            continue
        if seg in PROTECTED_DIRS or (i == len(segments) - 1 and seg in PROTECTED_FILES):
            return True
    return False


def _segments(path: str) -> list[str]:
    return [s.lower() for s in path.replace("\\", "/").split("/") if s not in ("", ".")]


def is_protected_path(path: str) -> bool:
    """True if path is agent or git config at any depth: a `.claude` or `.git` segment, or a file
    named `.mcp.json`, `CLAUDE.md` or `CLAUDE.local.md` (case-insensitive)."""
    return _protected(_segments(path), literal_only=False)


YES_SHORT = re.compile(r"^-[A-Za-z]*y[A-Za-z]*$")
NPM_CONFIG_YES = re.compile(r"(?:--npm[_-]config[_-]yes|npm_config_yes=)", re.I)
NPM_VALUE_FLAGS = ("--prefix", "-C", "--workspace", "-w", "--userconfig", "--cache", "--registry")
NPX_VALUE_FLAGS = ("-p", "--package", "-c", "--call", "--node-arg")


def _is_yes_flag(w: str) -> bool:
    if w == "--yes" or YES_SHORT.match(w):
        return True
    return w.startswith("--yes=") and w[6:].lower() not in ("false", "0", "")


def _npm_subcommand(words: list[str]) -> int | None:
    """Index of the first non-flag word after `npm` (flags that take a value are skipped)."""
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
    """True if command lets npm auto-install packages: npx, npm exec or npm x with -y, --yes,
    --yes=<not false> or a short-flag cluster holding y (-yq), or any npm_config_yes setting."""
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


# tool -> subcommands that deploy or provision (None: any use of the tool does)
DEPLOY_TOOLS: dict[str, tuple[str, ...] | None] = {
    "cdk": CDK_WORDS, "aws-cdk": CDK_WORDS, "sam": ("deploy",), "terraform": ("apply", "destroy"),
    "pulumi": ("up", "destroy"), "serverless": ("deploy",), "sls": ("deploy",),
    "netlify": ("deploy",), "firebase": ("deploy",), "fly": ("deploy", "launch"),
    "flyctl": ("deploy", "launch"), "wrangler": ("deploy", "publish"), "railway": ("up",),
    "heroku": None, "gcloud": None, "az": None, "aws": None, "stripe": None,
    "kubectl": ("apply", "create"), "helm": ("install", "upgrade"), "docker": ("push",),
}
VERCEL_SAFE = ("dev", "build")
SHELLS = ("sh", "bash", "zsh", "dash")
TOOL_ALIASES = {"firebase-tools": "firebase", "netlify-cli": "netlify", "ntl": "netlify",
                "@railway/cli": "railway", "tofu": "terraform"}
PM_BUILTINS = frozenset((
    "install", "i", "add", "remove", "rm", "run", "test", "t", "build", "start", "init", "create", "link",
    "unlink", "update", "upgrade", "up", "outdated", "audit", "cache", "config", "list", "ls", "why", "info",
    "pack", "version", "help", "exec", "dlx", "x", "ci", "dev", "lint", "rebuild", "store", "prune", "dedupe",
    "import", "licenses", "workspace", "workspaces", "global", "bin", "check", "login", "logout", "whoami",
    "node", "set", "plugin", "patch", "env", "fetch", "root", "self-update", "unplug", "tag", "team",
    "owner", "access", "publish-docs",
))
SHELL_C = re.compile(r"^-[A-Za-z]*c$")
WRAPPERS = ("env", "sudo", "time", "nohup", "command", "exec", "nice")
ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SEPARATOR_CHARS = set(";&|()")


def _command_parts(command: str) -> list[list[str]]:
    """The command split into words, then into parts at `&&`, `||`, `;`, `|`, `&` and newlines."""
    lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:
        tokens = re.split(r"\s+", command.replace("\n", " ; ").strip())
    parts: list[list[str]] = [[]]
    for t in tokens:
        if t and set(t) <= SEPARATOR_CHARS:
            parts.append([])
        else:
            parts[-1].append(t)
    return [p for p in parts if p]


def _tool_args(words: list[str]) -> list[str]:
    """The words after the package runner's own flags: [tool, args...]."""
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


PM_VALUE_FLAGS = ("--filter", "-F", "--cwd", "-C", "--dir", "--prefix", "--workspace", "--registry",
                  "--filter-prod", "--config", "--loglevel", "--reporter")


def _pm_args(words: list[str]) -> list[str]:
    """The words after pnpm, yarn or bun's own options and their values: [subcommand-or-tool, args...]."""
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


def _pm_deploys(words: list[str]) -> bool:
    """True if `pnpm|yarn|bun <words>` (words: after the manager name) publishes or runs a deploy tool."""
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


def _deploys(words: list[str]) -> bool:
    """True if one command (no separators) runs a deploy or provisioning tool."""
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
    """True if cmd, or a `&&`/`;`/`|`-joined part of it, runs a deploy or provisioning tool, directly
    or through npx, npm exec or npm x (see DEPLOY_TOOLS; `cdk synth` and `vercel dev|build` pass)."""
    return any(_deploys(part) for part in _command_parts(cmd))


def forbidden_test(test: str) -> str | None:
    """The reason a ticket test command is not allowed, or None."""
    try:
        words = shlex.split(test)
    except ValueError as e:
        return f"bad test command: {e}"
    if not words or words[0] not in TEST_RUNNERS:
        return f"test must start with one of {', '.join(TEST_RUNNERS)}"
    if npx_auto_yes(test):
        return "test must not auto-install packages with npx -y or --yes"
    if words[0] in PACKAGE_RUNNERS and any(w in INSTALL_WORDS for w in words[1:]):
        return "test must not install or change packages"
    if deploy_command(test):
        return "test must not deploy, provision or publish"
    return None


def _owns_problem(glob: str) -> str | None:
    norm = glob[2:] if glob.startswith("./") else glob
    if norm.startswith("/") or ".." in norm.split("/"):
        return "must stay inside the repo"
    if norm.startswith(("node_modules", ".factory")):
        return "must not be node_modules or .factory"
    if _protected(_segments(norm), literal_only=True):
        return "must not be agent or git config (.claude, .git, .mcp.json, CLAUDE.md)"
    if any(fnmatch.fnmatchcase(probe, norm.lower()) for probe in PROTECTED_PROBES):
        return "covers agent or git config (.claude, .git, .mcp.json, CLAUDE.md)"
    if any(fnmatch.fnmatch(path, norm) for path in FORBIDDEN_OWNS):
        return "matches a file the factory owns"
    return None


def check_tickets(raw: object, taken: set[str], limit: int) -> list[dict]:
    """Validate a planner or verifier ticket list; return cleaned tickets."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= limit:
        raise MilestoneError(f"need a list of 1 to {limit} tickets")
    out, seen = [], set()
    for i, t in enumerate(raw):
        try:
            c = store._check_input(t, f"tickets[{i}]")
        except store.StoreError as e:
            raise MilestoneError(str(e)) from e
        tid = c["id"]
        if tid in seen or tid in taken:
            raise MilestoneError(f"ticket id {tid!r} is already used")
        if MID_RE.match(tid):
            raise MilestoneError(f"ticket id {tid!r} looks like a milestone id")
        if c["max_lines"] > MAX_TICKET_LINES:
            raise MilestoneError(f"ticket {tid}: max_lines {c['max_lines']} is over {MAX_TICKET_LINES}")
        for glob in c["owns"]:
            problem = _owns_problem(glob)
            if problem:
                raise MilestoneError(f"ticket {tid}: owns {glob!r} {problem}")
        reason = forbidden_test(c["test"])
        if reason:
            raise MilestoneError(f"ticket {tid}: {reason}")
        seen.add(tid)
        out.append(c)
    return out


def _docs(repo: Path) -> str:
    return "Read these first:\n" + "".join(f"- {Path(repo) / d}\n" for d in DOCS)


def _rejection(m: dict) -> str:
    if not m.get("last_failure"):
        return ""
    return "Your last reply was rejected:\n" + "".join(f"- {x}\n" for x in m["last_failure"])


def plan_prompt(repo: Path, m: dict, index: int, total: int, ticket_ids: list[str], max_tickets: int) -> str:
    taken = ", ".join(ticket_ids) if ticket_ids else "none"
    return (f"Working directory: {repo}\n"
            f"Milestone {m['id']} ({index} of {total}): {m['outcome']}\n"
            f"{_docs(repo)}"
            f"Plan this milestone: update docs/spec.md and docs/architecture.md, then reply with 1 to "
            f"{max_tickets} tickets in a ```json tickets block.\n"
            f"Ticket ids already used (do not reuse): {taken}\n"
            f"{_rejection(m)}")


def scenarios_prompt(repo: Path, mdir: Path, m: dict, max_scenarios: int) -> str:
    return (f"Working directory: {mdir}\n"
            f"Milestone {m['id']}: {m['outcome']}\n"
            f"{_docs(repo)}"
            f"Write 1 to {max_scenarios} scenarios and scenarios.json here, in the working directory.\n"
            f"{_rejection(m)}")


def fix_prompt(repo: Path, m: dict, max_fix: int) -> str:
    shown = "".join(f"- {x}\n" for x in m.get("verify_failure", []))
    return (f"Working directory: {repo}\n"
            f"Milestone {m['id']}: {m['outcome']}\n"
            f"{_docs(repo)}"
            f"Hidden scenarios failed:\n{shown}"
            f"Write 1 to {max_fix} fix tickets in a ```json tickets block.\n"
            f"{_rejection(m)}")
