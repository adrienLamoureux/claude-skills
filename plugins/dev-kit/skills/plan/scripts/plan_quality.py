"""`plan_tool.py quality`: the code rules on what a plan changed, each finding with its slice.

code_rules.py (a copy of factory-kit's, like the other code_*.py files) judges the change."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Pattern, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from code_rules import POLICY_FILE, Finding, RulesError, check_repo

Owners = Sequence[Tuple[str, Sequence[Pattern[str]]]]  # each slice id with its `owns` patterns


def _slice_of(path: str, owners: Owners) -> str:
    return next((sid for sid, patterns in owners if any(p.match(path) for p in patterns)), "")


def judge(repo: Path, run_dir: Path, run_prefix: Optional[str], owners: Owners) -> Dict[str, object]:
    """Findings since <run_dir>/base.txt, without the run folder and the files dirty before the run."""
    base_file, dirty_file = run_dir / "base.txt", run_dir / "baseline-dirty.txt"
    if not base_file.exists():
        return {"ok": False, "errors": [f"{base_file} is missing: run baseline first"]}
    base = base_file.read_text(encoding="utf-8").strip()
    try:
        report = check_repo(repo, base)
    except RulesError as error:
        return {"ok": False, "errors": [str(error)]}
    dirty = set(dirty_file.read_text(encoding="utf-8").splitlines()) if dirty_file.exists() else set()
    planned = bool(_slice_of(POLICY_FILE, owners))  # the user approved a plan that changes the policy

    def rows(findings: Iterable[Finding]) -> List[Dict[str, str]]:
        return [{"slice": _slice_of(f.path, owners), "key": f.key, "text": f.text()} for f in findings
                if f.path not in dirty and not (run_prefix and f.path.startswith(run_prefix))
                and not (planned and f.rule == "policy")]

    blocking = rows(report.blocking)
    return {"ok": not blocking, "base": base, "blocking": blocking, "warnings": rows(report.warnings)}
