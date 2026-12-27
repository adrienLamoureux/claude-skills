"""`campaign_tool.py quality`: the code rules on what a campaign changed.

code_rules.py (a copy of factory-kit's, like the other code_*.py files) judges the change."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List

sys.path.insert(0, str(Path(__file__).resolve().parent))

from code_rules import Finding, RulesError, check_repo


def _git_output(*args: str) -> str:
    """One line from git in the current repository; "" outside one or on any failure."""
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def record_base(root: Path) -> None:
    """Keep the commit the campaign starts from: what `judge` compares with."""
    head = _git_output("rev-parse", "--verify", "HEAD")
    if head and not (root / "base.txt").exists():
        (root / "base.txt").write_text(head + "\n", encoding="utf-8")


def judge(root: Path) -> Dict[str, object]:
    """Findings since <root>/base.txt, else HEAD; the run folder's own files are not judged."""
    top = _git_output("rev-parse", "--show-toplevel")
    if not top:
        return {"ok": False, "errors": ["not inside a git repository"]}
    repo, folder = Path(top).resolve(), root.resolve()
    base_file = folder / "base.txt"
    base = base_file.read_text(encoding="utf-8").strip() if base_file.exists() \
        else _git_output("rev-parse", "HEAD")
    try:
        report = check_repo(repo, base)
    except RulesError as error:
        return {"ok": False, "errors": [str(error)]}

    def rows(findings: Iterable[Finding]) -> List[Dict[str, str]]:
        return [{"key": f.key, "text": f.text()} for f in findings if folder not in (repo / f.path).parents]

    blocking = rows(report.blocking)
    return {"ok": not blocking, "base": base, "blocking": blocking, "warnings": rows(report.warnings)}
