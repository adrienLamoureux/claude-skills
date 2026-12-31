"""Deterministic code-quality ratchets and repo map generator.

The rules are those of code_rules.py, the same checker in every kit; here they are applied to a product and a milestone.
Only new or worsened code breaks one. Standard library only, Python 3.9+. No LLM required.
"""
from __future__ import annotations

import ast
import csv
import io
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Mapping, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import code_rules
from code_rules import RulesError
from handoff import atomic_write_text, read_own

MAP_MAX_LINES = 150
MAX_TOLD = 20  # findings told about a contractor's change
HOW_COUNTED = (  # what a worker that cannot run the checker could not otherwise tell
    "Complexity is 1 per function, plus 1 for each branch, loop, `except`, `with`, conditional expression, "
    f"comprehension and extra `and`/`or`. {code_rules.COPIED_LINES} equal lines in a row are a copy, a secret in code "
    "is refused, and a script counts all this at the end."
)
QUALITY_FIELDS = (
    "milestone", "round", "changed_code_files", "total_code_lines", "max_complexity", "functions_over_10",
    "duplicates", "violations", "warnings", "exceptions", "magic_numbers", "env_reads", "outside_urls",
    "same_constants",
)

CODE_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")
SKIP_DIRS = {".git", ".handoff", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next"}
JS_SYMBOL_RE = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(function|class|const)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
)


@dataclass
class RatchetResult:
    ok: bool
    violations: List[str] = field(default_factory=list)
    metrics: Dict[str, object] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


def quality_base(m: Mapping[str, object]) -> str:
    """The commit whose code counts as old for a milestone: where its code started, "" before that."""
    baseline = m.get("baseline")
    head = baseline.get("head") if isinstance(baseline, dict) else ""
    return str(m.get("quality_base") or head or "")


def check_ratchets(repo: Path, base_head: str = "", allowed: Sequence[Mapping[str, object]] = ()) -> RatchetResult:
    """The files on disk against `base_head` (HEAD when ""), with the Client's exceptions."""
    try:
        report = code_rules.check_repo(Path(repo).resolve(), base_head, allowed)
    except RulesError as exc:  # nothing was judged, so nothing passes
        return RatchetResult(False, [f"the code rules could not be applied: {exc}"], {"violations": 1})
    return RatchetResult(report.ok, [f.text() for f in report.blocking], dict(report.metrics),
                         [f.text() for f in report.warnings])


def _policy(repo: Path, m: Mapping[str, object]) -> code_rules.Policy:
    """The policy the milestone started with."""
    tree = code_rules.tree_at(repo, quality_base(m) or "HEAD")
    return code_rules.load_policy(tree.get(code_rules.POLICY_FILE))


def order_lines(repo: Path, m: Mapping[str, object]) -> Tuple[str, ...]:
    """The product's rules as a work order tells them; the defaults when its policy cannot be read, which
    check_changes() then reports."""
    try:
        lines = code_rules.prompt_lines(_policy(repo, m))
    except RulesError:
        return code_rules.prompt_lines()
    return (*lines[:2], HOW_COUNTED, *lines[2:])  # after the limits it explains


def check_changes(repo: Path, m: Mapping[str, object], changes: Mapping[str, Tuple[bytes, bool]]) -> List[str]:
    """The findings that would block if `changes` (path -> content, executable bit) were committed on HEAD."""
    head = code_rules.tree_at(repo, "HEAD")
    changed = {path: data.decode("utf-8", errors="replace").replace("\r\n", "\n")
               for path, (data, _) in changes.items() if code_rules.is_checked(path)}
    report = code_rules.check(head, {**head, **changed}, _policy(repo, m), m.get("quality_exceptions") or ())
    return [finding.text() for finding in report.blocking][:MAX_TOLD]


def _walk_code_files(repo: Path) -> List[str]:
    files: List[str] = []
    for root, dirs, names in _walk_repo(repo):
        for fn in names:
            if fn.endswith(CODE_SUFFIXES):
                files.append((Path(root) / fn).relative_to(repo).as_posix())
    return sorted(files)


def _walk_repo(repo: Path) -> List[Tuple[str, List[str], List[str]]]:
    import os

    out = []
    for root, dirs, names in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        out.append((root, dirs, sorted(names)))
    return out


def _py_signatures(src: str) -> List[str]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return ["(syntax error)"]
    sigs: List[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            sigs.append(f"class {node.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                args = [a.arg for a in node.args.args]
                prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
                sigs.append(f"{prefix}{node.name}({', '.join(args)})")
    return sigs[:8]


def _js_signatures(src: str) -> List[str]:
    sigs: List[str] = []
    for ln in src.splitlines():
        m = JS_SYMBOL_RE.match(ln.strip())
        if m:
            sigs.append(f"{m.group(1)} {m.group(2)}")
            if len(sigs) >= 8:
                break
    return sigs


def generate_map(repo: Path) -> str:
    """Generate a compact docs/map.md (<= 150 lines) of code modules, public symbols, and sizes."""
    repo = Path(repo).resolve()
    lines = ["# Repository Map", "", "Auto-generated by `client-kit` / `ratchets.py`. Do not edit by hand.", ""]
    lines.append("| File | Lines | Public symbols |")
    lines.append("|---|---:|---|")
    for rel in _walk_code_files(repo):
        p = repo / rel
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        count = len(src.splitlines())
        sigs = _py_signatures(src) if rel.endswith(".py") else _js_signatures(src)
        sym = ", ".join(sigs) if sigs else "—"
        lines.append(f"| `{rel}` | {count} | {sym} |")
        if len(lines) >= MAP_MAX_LINES - 1:
            lines.append("| ... | ... | (truncated) |")
            break
    return "\n".join(lines) + "\n"


def append_quality_csv(path: Path, milestone: str, round_num: int, metrics: Dict[str, object]) -> None:
    """Add one row. The file is written whole and atomically: one with the columns of an earlier version keeps its
    rows, their new cells empty."""
    path = Path(path)
    old = (read_own(path) or b"").decode("utf-8", errors="replace")
    row = {"milestone": milestone, "round": round_num, **{key: metrics.get(key, 0) for key in QUALITY_FIELDS[2:]}}
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=QUALITY_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows([*csv.DictReader(io.StringIO(old)), row])
    atomic_write_text(path, out.getvalue())
