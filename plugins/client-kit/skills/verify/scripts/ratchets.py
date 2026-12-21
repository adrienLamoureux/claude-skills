"""Deterministic code-quality ratchets and repo map generator.

Standard library only, Python 3.9+. No LLM required.
Checks:
  1. Python cyclomatic complexity (new/changed functions <= 10; pre-existing > 10 may not worsen).
  2. File line count cap (new files <= 400 lines; pre-existing > 400 may not grow).
  3. Silencers added in git diff (# noqa, # type: ignore, bare except:, eslint-disable, @ts-ignore, @ts-expect-error).
  4. Duplicate non-trivial 6-line blocks in added/modified code.
"""
from __future__ import annotations

import ast
import csv
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

MAX_COMPLEXITY = 10
MAX_NEW_FILE_LINES = 400
DUP_WINDOW = 6
MAP_MAX_LINES = 150

CODE_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")
SKIP_DIRS = {".git", ".handoff", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next"}
SILENCER_RES = (
    ("noqa", re.compile(r"#\s*noqa\b")),
    ("type-ignore", re.compile(r"#\s*type:\s*ignore\b")),
    ("bare-except", re.compile(r"^\s*except\s*:")),
    ("eslint-disable", re.compile(r"eslint-disable\b")),
    ("ts-ignore", re.compile(r"@ts-(?:ignore|expect-error)\b")),
)
JS_SYMBOL_RE = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(function|class|const)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
)


@dataclass
class RatchetResult:
    ok: bool
    violations: List[str] = field(default_factory=list)
    metrics: Dict[str, object] = field(default_factory=dict)


def _python_complexity(node: ast.AST) -> int:
    score = 1
    for child in ast.walk(node):
        if isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.With, ast.AsyncWith, ast.IfExp)):
            score += 1
        elif isinstance(child, ast.BoolOp):
            score += max(0, len(child.values) - 1)
        elif isinstance(child, ast.comprehension):
            score += 1 + len(child.ifs)
    return score


def _function_complexities(source: str) -> Dict[str, int]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    out: Dict[str, int] = {}

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.prefix: List[str] = []

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.prefix.append(node.name)
            self.generic_visit(node)
            self.prefix.pop()

        def _visit_func(self, node: ast.AST, name: str) -> None:
            qual = ".".join(self.prefix + [name])
            out[qual] = _python_complexity(node)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._visit_func(node, node.name)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._visit_func(node, node.name)

    Visitor().visit(tree)
    return out


def _git_show(repo: Path, rev: str, rel: str) -> Optional[str]:
    if not rev:
        return None
    proc = subprocess.run(
        ["git", "show", f"{rev}:{rel}"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout if proc.returncode == 0 else None


def _changed_files(repo: Path, base_head: str) -> List[str]:
    found = set()
    if base_head:
        diff = subprocess.run(
            ["git", "diff", "--name-only", base_head, "HEAD"],
            cwd=str(repo),
            capture_output=True,
            text=True,
            check=False,
        )
        found.update(line.strip() for line in diff.stdout.splitlines() if line.strip())
    wt = subprocess.run(
        ["git", "diff", "--name-only", "HEAD"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    found.update(line.strip() for line in wt.stdout.splitlines() if line.strip())
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    found.update(line.strip() for line in untracked.stdout.splitlines() if line.strip())
    return sorted(found)


def _added_lines_by_file(repo: Path, base_head: str) -> Dict[str, List[str]]:
    added: Dict[str, List[str]] = defaultdict(list)
    diffs = []
    if base_head:
        diffs.append(
            subprocess.run(
                ["git", "diff", "-U0", base_head, "HEAD"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=False,
            ).stdout
        )
    diffs.append(
        subprocess.run(
            ["git", "diff", "-U0", "HEAD"],
            cwd=str(repo),
            capture_output=True,
            text=True,
            check=False,
        ).stdout
    )
    for text in diffs:
        cur = ""
        for line in text.splitlines():
            if line.startswith("+++ b/"):
                cur = line[6:].strip()
            elif line.startswith("+") and not line.startswith("+++") and cur:
                added[cur].append(line[1:])
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    for rel in untracked.stdout.splitlines():
        rel = rel.strip()
        p = repo / rel
        if rel.endswith(CODE_SUFFIXES) and p.is_file() and not p.is_symlink():
            try:
                added[rel].extend(p.read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError:
                pass
    return added


def _norm_line(line: str) -> str:
    s = line.strip()
    if not s or s.startswith(("#", "//", "/*", "*")):
        return ""
    return re.sub(r"\s+", " ", s)


def _find_duplicates(repo: Path, touched_code: List[str], window: int = DUP_WINDOW) -> List[str]:
    """Detect non-trivial duplicated 6-line blocks where at least one occurrence is in a touched file."""
    touched_set = set(touched_code)
    blocks: Dict[Tuple[str, ...], List[Tuple[str, int]]] = defaultdict(list)
    for rel in _walk_code_files(repo):
        p = repo / rel
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        normed = [(i + 1, _norm_line(ln)) for i, ln in enumerate(lines)]
        normed = [(ln_no, txt) for ln_no, txt in normed if txt]
        if len(normed) < window:
            continue
        for i in range(len(normed) - window + 1):
            chunk = tuple(normed[j][1] for j in range(i, i + window))
            if sum(len(x) for x in chunk) < 90:
                continue
            blocks[chunk].append((rel, normed[i][0]))
    found: List[str] = []
    seen_pairs = set()
    for locs in blocks.values():
        if len(locs) < 2:
            continue
        if not any(rel in touched_set for rel, _ in locs):
            continue
        a, b = locs[0], locs[1]
        key = (a[0], a[1], b[0], b[1])
        if key in seen_pairs:
            continue
        seen_pairs.add(key)
        found.append(f"duplicate {window}-line block: {a[0]}:{a[1]} and {b[0]}:{b[1]}")
        if len(found) >= 10:
            break
    return found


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


def check_ratchets(repo: Path, base_head: str = "") -> RatchetResult:
    repo = Path(repo).resolve()
    violations: List[str] = []
    changed = [rel for rel in _changed_files(repo, base_head) if rel.endswith(CODE_SUFFIXES)]
    added_map = _added_lines_by_file(repo, base_head)

    max_cc = 0
    over_cc = 0
    total_lines = 0

    for rel in changed:
        p = repo / rel
        if not p.is_file() or p.is_symlink():
            continue
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = src.splitlines()
        old_src = _git_show(repo, base_head, rel)
        old_lines = len(old_src.splitlines()) if old_src is not None else 0

        if old_src is None and len(lines) > MAX_NEW_FILE_LINES:
            violations.append(f"file too large (new): {rel} has {len(lines)} lines (max {MAX_NEW_FILE_LINES})")
        elif old_src is not None and old_lines > MAX_NEW_FILE_LINES and len(lines) > old_lines:
            violations.append(f"oversized file grew: {rel} {old_lines} -> {len(lines)} lines")

        if rel.endswith(".py"):
            cur_cc = _function_complexities(src)
            old_cc = _function_complexities(old_src) if old_src else {}
            for fn, cc in sorted(cur_cc.items()):
                max_cc = max(max_cc, cc)
                if cc > MAX_COMPLEXITY:
                    over_cc += 1
                    prev = old_cc.get(fn)
                    if prev is None:
                        violations.append(f"complexity > {MAX_COMPLEXITY}: {rel}:{fn} = {cc}")
                    elif cc > prev:
                        violations.append(f"complexity worsened: {rel}:{fn} {prev} -> {cc}")

    for rel, lines in sorted(added_map.items()):
        if not rel.endswith(CODE_SUFFIXES):
            continue
        for ln in lines:
            for label, rx in SILENCER_RES:
                if rx.search(ln):
                    violations.append(f"new silencer ({label}) in {rel}: {ln.strip()[:80]}")
                    break

    dups = _find_duplicates(repo, changed)
    violations.extend(dups)

    for rel in _walk_code_files(repo):
        p = repo / rel
        try:
            total_lines += len(p.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            pass

    metrics = {
        "changed_code_files": len(changed),
        "total_code_lines": total_lines,
        "max_complexity": max_cc,
        "functions_over_10": over_cc,
        "duplicates": len(dups),
        "violations": len(violations),
    }
    return RatchetResult(ok=not violations, violations=violations, metrics=metrics)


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
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["milestone", "round", "changed_code_files", "total_code_lines", "max_complexity", "functions_over_10", "duplicates", "violations"]
    exists = path.is_file()
    with open(path, "a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        if not exists:
            writer.writeheader()
        row = {"milestone": milestone, "round": round_num}
        for key in fields[2:]:
            row[key] = metrics.get(key, 0)
        writer.writerow(row)
