"""Worker identities, the session prompt and the step request (contracts C9, C10).

An identity is a markdown file, `<role>.md`: a `# <role>` line, one fenced
block whose info string is `json identity`, then the role prompt.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_identities.py
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from backends import StepRequest  # noqa: E402

IDENTITIES_DIR = HERE.parent / "identities"
KEYS = ("role", "tools", "allowed", "owns", "models", "budget_usd", "timeout_s", "system")
BLOCK = re.compile(r"^```json identity[ \t]*\n(.*?)\n```[ \t]*$", re.DOTALL | re.MULTILINE)


class IdentityError(Exception):
    pass


@dataclass
class Identity:
    role: str
    prompt: str
    tools: list[str]
    allowed: list[str]
    owns: list[str]
    models: dict[str, list[str]]
    budget_usd: float
    timeout_s: int
    system: str


def load_identity(role: str, directory: Path = IDENTITIES_DIR) -> Identity:
    """IdentityError for a missing file or block, bad JSON or a missing key."""
    path = Path(directory) / f"{role}.md"
    try:
        text = path.read_text()
    except OSError as exc:
        raise IdentityError(f"identity {role}: cannot read {path}: {exc}") from None
    match = BLOCK.search(text)
    if not match:
        raise IdentityError(f"identity {role}: no `json identity` block in {path}")
    try:
        data = json.loads(match.group(1))
    except ValueError as exc:
        raise IdentityError(f"identity {role}: bad JSON: {exc}") from None
    if not isinstance(data, dict):
        raise IdentityError(f"identity {role}: the block must be a JSON object")
    missing = [key for key in KEYS if key not in data]
    if missing:
        raise IdentityError(f"identity {role}: missing key {', '.join(missing)}")
    if data["role"] != role:
        raise IdentityError(f"identity {role}: the block says role {data['role']!r}")
    if data["system"] not in ("replace", "append"):
        raise IdentityError(f"identity {role}: system must be replace or append")
    prompt = text[match.end():].strip()
    if not prompt:
        raise IdentityError(f"identity {role}: empty role prompt in {path}")
    return Identity(role=role, prompt=prompt, **{key: data[key] for key in KEYS if key != "role"})


def model_for(identity: Identity, backend: str, tier: int) -> str:
    """The tier-th model of the backend, capped at its last one."""
    models = identity.models.get(backend)
    if not models:
        raise IdentityError(f"identity {identity.role}: no models for backend {backend}")
    return models[min(max(tier, 0), len(models) - 1)]


def allowed_for(identity: Identity, ticket: dict) -> list[str]:
    """Permission rules: "{ticket}" owns -> the ticket's, one "{owns}" rule per path, "{test}" -> its test."""
    owned: list[str] = []
    for entry in identity.owns:
        owned.extend(ticket["owns"] if entry == "{ticket}" else [entry])
    rules: list[str] = []
    for rule in identity.allowed:
        expanded = [rule.replace("{owns}", path) for path in owned] if "{owns}" in rule else [rule]
        rules.extend(item.replace("{test}", ticket["test"]) for item in expanded)
    return rules


def render(kind: str, ticket: dict, cwd: Path) -> str:
    """The `-p` text for one session (C10)."""
    t = ticket
    head = (f"Working directory: {cwd}\nTicket {t['id']}: {t['title']}\n\n{t['body']}\n\n"
            f"Owned paths: {', '.join(t['owns'])}\nTest: {t['test']}\n"
            f"Size limit: {t['max_lines']} changed lines\n")
    fail = "\n".join(t["last_failure"])
    if kind == "judge":
        return head + f"\nGate failures: {t['gate_failures']}. The last gate output:\n{fail}\n"
    if kind != "build":
        raise IdentityError(f"render: unknown kind {kind}")
    if t["last_failure"]:
        return head + f"\nThe last attempt failed the gate:\n{fail}\n"
    return head


def request(identity: Identity, ticket: dict, kind: str, backend: str, cwd: Path,
            budget_usd: float | None = None) -> StepRequest:
    return StepRequest(
        prompt=render(kind, ticket, cwd),
        model=model_for(identity, backend, ticket["tier"]),
        budget_usd=identity.budget_usd if budget_usd is None else budget_usd,
        system_prompt=identity.prompt,
        system_mode=identity.system,
        tools=list(identity.tools),
        allowed=allowed_for(identity, ticket),
    )
