"""The text of a rejection that the Client's script checks give: what goes into .handoff/verdict.md.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

from typing import List, Sequence


def _delivery_sections(summary: dict) -> List[str]:
    """What is wrong with the delivery itself."""
    lines: List[str] = []
    if summary["dirty"]:
        lines += ["## Uncommitted files", "- Commit all changes before delivery."]
    if summary["tamper"]:
        lines += ["", "## Tamper violations"] + [f"- {x}" for x in summary["tamper"]]
    if summary["package_issues"]:
        lines += ["", "## package.json issues"] + [f"- {x}" for x in summary["package_issues"]]
    if summary["app_error"]:
        lines += ["", "## app.json error", f"- {summary['app_error']}"]
    return lines


def _check_sections(summary: dict) -> List[str]:
    """What the quality ratchets and the product's test suite found."""
    lines: List[str] = []
    rat = summary.get("ratchets", {})
    if isinstance(rat, dict) and rat.get("violations"):
        lines += ["", "## Quality ratchet violations"] + [f"- {x}" for x in rat["violations"]]
    suite = summary.get("suite", {})
    if isinstance(suite, dict) and not suite.get("ok"):
        lines += ["", "## Test suite failures"] + [f"- {x}" for x in suite.get("lines", [])]
    return lines


def verdict_text(mid: str, rnd: int, summary: dict, failed_lines: list, twice: Sequence[str] = ()) -> str:
    """The verdict of a failed verify; `summary` is that of `run_verify_checks`, `twice` what check_twice.py found."""
    lines = [f"# Client Verdict — {mid} (round {rnd})", "", "**Status:** REJECTED", ""]
    lines += _delivery_sections(summary) + _check_sections(summary)
    if failed_lines:
        lines += ["", "## Hidden acceptance failures"] + [str(x) for x in failed_lines]
    if twice:
        lines += ["", "## Checked twice", *twice]
    return "\n".join(lines)
