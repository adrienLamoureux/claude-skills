"""The product charter: parse and check `docs/charter.md` (frozen contract C5).

Standard library only. Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_charter.py
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

CHARTER_PATH = "docs/charter.md"
STACK = ("python", "node", "react", "web", "aws-cdk")
NEEDS_NODE = ("react", "web", "aws-cdk")
MAX_MILESTONES = 8
MAX_OUTCOME = 200
HEADINGS = ("Goal", "Users", "Non-goals", "Kill criteria", "Milestones", "Stack")
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
BLOCK_RE = re.compile(r"^```json charter[ \t]*\r?\n(.*?)^```", re.S | re.M)
HEADING_RE = re.compile(r"^## (.+?)[ \t]*$", re.M)


class CharterError(Exception):
    pass


@dataclass
class Charter:
    slug: str
    stack: list[str]
    milestones: list[tuple[str, str]]


def _check_milestones(raw: object) -> list[tuple[str, str]]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_MILESTONES:
        raise CharterError(f"milestones must be a list of 1 to {MAX_MILESTONES} outcomes")
    out: list[tuple[str, str]] = []
    for i, outcome in enumerate(raw, 1):
        if not isinstance(outcome, str) or not outcome.strip():
            raise CharterError(f"milestone m{i}: the outcome must be a non-empty string")
        if "\n" in outcome or "\r" in outcome:
            raise CharterError(f"milestone m{i}: the outcome must be one line")
        if len(outcome) > MAX_OUTCOME:
            raise CharterError(f"milestone m{i}: the outcome is over {MAX_OUTCOME} characters")
        out.append((f"m{i}", outcome.strip()))
    return out


def _check_stack(raw: object) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise CharterError("stack must be a non-empty list")
    for item in raw:
        if item not in STACK:
            raise CharterError(f"unknown stack {item!r}; use one of {', '.join(STACK)}")
    if len(set(raw)) != len(raw):
        raise CharterError("stack lists a name twice")
    for item in NEEDS_NODE:
        if item in raw and "node" not in raw:
            raise CharterError(f"stack {item!r} requires 'node'")
    return list(raw)


def parse_charter(text: str) -> Charter:
    found = {m.group(1) for m in HEADING_RE.finditer(text)}
    for heading in HEADINGS:
        if heading not in found:
            raise CharterError(f"missing heading '## {heading}'")
    blocks = BLOCK_RE.findall(text)
    if not blocks:
        raise CharterError("no ```json charter block")
    if len(blocks) > 1:
        raise CharterError("more than one ```json charter block")
    try:
        data = json.loads(blocks[0])
    except ValueError as exc:
        raise CharterError(f"the charter block is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise CharterError("the charter block must be a JSON object")
    if data.get("version") != 1:
        raise CharterError("the charter block needs \"version\": 1")
    slug = data.get("slug")
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise CharterError(f"bad slug {slug!r}; use lowercase letters, digits and hyphens")
    stack = _check_stack(data.get("stack"))
    return Charter(slug, stack, _check_milestones(data.get("milestones")))


def load_charter(repo: Path) -> Charter | None:
    path = Path(repo) / CHARTER_PATH
    if not path.is_file():
        return None
    return parse_charter(path.read_text(encoding="utf-8"))
