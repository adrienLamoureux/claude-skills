#!/usr/bin/env python3
"""Catch what `claude plugin validate --strict` lets through, for every plugin under plugins/.

1. Frontmatter (skills, agents, commands, output styles) is single-line `key: value` entries
   that YAML reads the way they look: no duplicate key, closed quotes, no unquoted value that
   YAML rejects or cuts at a ` #` comment. validate passes a duplicated key and invalid YAML.
2. Skills and agents have a name matching their folder or file, a description, and known
   `model` / `effort` values.
3. Every bundled file a plugin names exists inside the plugin, which is all an installed
   plugin holds: `<skill-dir>/...`, `<NAME-skill-dir>/...` (the plugin's skill NAME),
   `${CLAUDE_PLUGIN_ROOT}/...` or `<plugin-root>/...`, and a bare `scripts/...`,
   `references/...` or `assets/...` in a skill that ships that folder. validate passes a skill
   whose script is missing.

Usage: check_plugins.py [ROOT]  (default: this repo). Exit 1 on any problem.
Standard library only, so it runs wherever validate.sh runs.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

EFFORTS = {"low", "medium", "high", "xhigh", "max"}
MODELS = {"haiku", "sonnet", "opus", "fable", "inherit"}
SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
KEY_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*):(?:[ \t]+(.*?))?[ \t]*$")
DOUBLE_QUOTED = re.compile(r'^"(?:[^"\\]|\\.)*"$')
SINGLE_QUOTED = re.compile(r"^'(?:[^']|'')*'$")
PATH = r"([A-Za-z0-9_./-]*[A-Za-z0-9_])"
SKILL_REF = re.compile(r"<(?:([a-z0-9][a-z0-9-]*?)-)?skill-dir>/" + PATH)
ROOT_REF = re.compile(r"(?:\$\{CLAUDE_PLUGIN_ROOT\}|<plugin-root>)/" + PATH)
BARE_REF = re.compile(r"(?<![\w./<>$}-])((?:scripts|references|assets)/[A-Za-z0-9_./-]*[A-Za-z0-9_])")


class Report:
    def __init__(self, root: Path):
        self.root = root
        self.problems: list[str] = []
        self.refs = 0

    def add(self, path: Path, line: int, message: str) -> None:
        self.problems.append(f"{path.relative_to(self.root)}:{line}: {message}")


def scalar(raw: str | None) -> tuple[str | None, str | None]:
    """Return (value, problem) for one frontmatter value, as YAML would read it."""
    if raw is None or raw == "":
        return None, None
    if raw[0] == '"':
        if not DOUBLE_QUOTED.match(raw):
            return None, "double-quoted value is not closed, or has text after the closing quote"
        try:
            return json.loads(raw), None
        except ValueError:
            return raw[1:-1], None
    if raw[0] == "'":
        if not SINGLE_QUOTED.match(raw):
            return None, "single-quoted value is not closed, or has text after the closing quote"
        return raw[1:-1].replace("''", "'"), None
    if raw[0] in "[]{}#&*!|>%@`," or (raw[0] in "-?:" and (len(raw) == 1 or raw[1] == " ")):
        return None, f"unquoted value starts with `{raw[0]}`, which YAML reads as syntax; quote it"
    if ": " in raw or raw.endswith(":"):
        return None, "unquoted value contains `: `, which YAML rejects; quote it"
    if " #" in raw:
        return None, "unquoted value contains ` #`, where YAML cuts it as a comment; quote it"
    return raw, None


def frontmatter(path: Path, report: Report) -> dict[str, tuple[str | None, int]] | None:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        report.add(path, 1, "no frontmatter: the file must start with a `---` line")
        return None
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        report.add(path, 1, "frontmatter is never closed by a `---` line")
        return None
    fields: dict[str, tuple[str | None, int]] = {}
    for i in range(1, end):
        line, number = lines[i], i + 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in " \t":
            report.add(path, number, "indented frontmatter line: keep each key and its value on one line")
            continue
        match = KEY_LINE.match(line)
        if not match:
            report.add(path, number, "frontmatter line is not `key: value`")
            continue
        key = match.group(1)
        value, problem = scalar(match.group(2))
        if problem:
            report.add(path, number, f"`{key}`: {problem}")
        if key in fields:
            report.add(path, number, f"duplicate key `{key}` (first on line {fields[key][1]}); YAML keeps only one")
            continue
        # Keep the raw text of a bad value so later checks do not also call it missing.
        fields[key] = (match.group(2) if problem else value, number)
    return fields


def check_common(path: Path, fields: dict, report: Report) -> None:
    """Description, model and effort, shared by skills and agents."""
    description, line = fields.get("description", (None, 1))
    if not description:
        report.add(path, line, "missing or empty `description`")
    for key, allowed in (("effort", EFFORTS), ("model", MODELS)):
        if key not in fields:
            continue
        value, line = fields[key]
        if value not in allowed and not (key == "model" and str(value).startswith("claude-")):
            report.add(path, line, f"`{key}: {value}` is not one of {', '.join(sorted(allowed))}")


def check_skill(skill_dir: Path, report: Report) -> None:
    path = skill_dir / "SKILL.md"
    if not path.is_file():
        report.add(skill_dir, 0, "skill folder has no SKILL.md")
        return
    fields = frontmatter(path, report)
    if fields is None:
        return
    name, line = fields.get("name", (None, 1))
    if not name:
        report.add(path, line, "missing `name`")
    elif name != skill_dir.name:
        report.add(path, line, f"`name: {name}` does not match its folder `{skill_dir.name}`")
    elif not SKILL_NAME.match(name) or len(name) > 64:
        report.add(path, line, f"`name: {name}` must be lowercase letters, digits and hyphens, at most 64")
    description, line = fields.get("description", (None, 1))
    if description and len(description) > 1024:
        report.add(path, line, f"`description` is {len(description)} characters; the limit is 1024")
    check_common(path, fields, report)


def check_agent(path: Path, report: Report) -> None:
    fields = frontmatter(path, report)
    if fields is None:
        return
    name, line = fields.get("name", (None, 1))
    if name != path.stem:
        report.add(path, line, f"`name: {name}` does not match the file name `{path.stem}`")
    if "maxTurns" in fields:
        value, line = fields["maxTurns"]
        if not (value or "").isdigit() or int(value) < 1:
            report.add(path, line, f"`maxTurns: {value}` must be a positive whole number")
    check_common(path, fields, report)


def check_ref(source: Path, line: int, ref: str, target: Path, plugin: Path, report: Report) -> None:
    report.refs += 1
    resolved = Path(os.path.normpath(target))
    if os.path.commonpath([resolved, plugin]) != str(plugin):
        report.add(source, line, f"`{ref}` points outside the plugin; an installed plugin holds only its own folder")
    elif not resolved.exists():
        report.add(source, line, f"`{ref}` names {resolved.relative_to(report.root)}, which does not exist")


def check_refs(path: Path, plugin: Path, skill_dir: Path | None, report: Report) -> None:
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        for match in SKILL_REF.finditer(line):
            name, rel = match.group(1), match.group(2)
            if name is None and skill_dir is None:
                report.add(path, number, f"`{match.group(0)}`: `<skill-dir>` means nothing outside a skill; "
                           "name the skill, as in `<plan-skill-dir>`")
                continue
            base = plugin / "skills" / name if name else skill_dir
            if not base.is_dir():
                report.add(path, number, f"`{match.group(0)}`: the plugin has no skill `{name}`")
                continue
            check_ref(path, number, match.group(0), base / rel, plugin, report)
        for match in ROOT_REF.finditer(line):
            check_ref(path, number, match.group(0), plugin / match.group(1), plugin, report)
        if skill_dir is not None:
            for match in BARE_REF.finditer(line):
                rel = match.group(1)
                # A skill that ships no such folder is naming a file in the user's repo.
                if (skill_dir / rel.split("/", 1)[0]).is_dir():
                    check_ref(path, number, rel, skill_dir / rel, plugin, report)


def check_plugin(plugin: Path, report: Report) -> tuple[int, int]:
    skills = sorted(p for p in (plugin / "skills").glob("*") if p.is_dir())
    agents = sorted((plugin / "agents").glob("*.md"))
    for skill_dir in skills:
        check_skill(skill_dir, report)
        for path in sorted(skill_dir.rglob("*.md")):
            check_refs(path, plugin, skill_dir, report)
    for path in agents:
        check_agent(path, report)
        check_refs(path, plugin, None, report)
    for folder in ("commands", "output-styles"):
        for path in sorted((plugin / folder).glob("*.md")):
            frontmatter(path, report)
            check_refs(path, plugin, None, report)
    for path in sorted(plugin.rglob("*.json")):
        check_refs(path, plugin, None, report)
    return len(skills), len(agents)


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
    report = Report(root)
    plugins = sorted(p for p in (root / "plugins").glob("*") if (p / ".claude-plugin" / "plugin.json").is_file())
    skills = agents = 0
    for plugin in plugins:
        s, a = check_plugin(plugin, report)
        skills, agents = skills + s, agents + a
    summary = f"{len(plugins)} plugins, {skills} skills, {agents} agents, {report.refs} bundled-file references"
    if report.problems:
        print("\n".join(report.problems))
        print(f"check_plugins: {len(report.problems)} problem(s) in {summary}", file=sys.stderr)
        return 1
    print(f"check_plugins: OK, {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
