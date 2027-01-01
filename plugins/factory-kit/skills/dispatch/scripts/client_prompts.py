"""The prompts of the Client's sessions that the dispatcher starts: the spec, a clarification, the hidden checks.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict

import fix_milestone
from handoff import (ANSWERS_FILE, CHARTER_PATH, HANDOFF_DIR, MAP_PATH, QUESTIONS_FILE, RESEARCH_FILE,
                     SPEC_PATH)
from verify_run import MAX_SCENARIOS


def spec(repo: Path, m: Dict[str, object], *, has_research: bool = False) -> str:
    extra = f" Read {HANDOFF_DIR}/{RESEARCH_FILE} first and ground requirements in verified findings." if has_research else ""
    return (
        f"You are the Client PM/BA for {repo}. "
        f"Read {CHARTER_PATH} and {MAP_PATH} (if present).{extra} "
        f"Write {SPEC_PATH} for milestone {m['id']}: {m['outcome']}. "
        "Use numbered behavioral requirements (R1, R2, ...), public interfaces, edge cases, and non-goals. "
        "For UI milestones, include observable UX journeys and loading/empty/error states. "
        "Do NOT prescribe internal architecture, tickets, roles, or file ownership."
    ) + fix_milestone.spec_note(repo, m)


def clarify(repo: Path, m: Dict[str, object]) -> str:
    return (
        f"You are the Client PM/BA for {repo}. "
        f"Read {HANDOFF_DIR}/{QUESTIONS_FILE}, {CHARTER_PATH}, and {SPEC_PATH} (if present). "
        f"Write clear product/spec resolutions to {HANDOFF_DIR}/{ANSWERS_FILE} (and amend {SPEC_PATH} if needed). "
        f"If a human decision (budget, credentials, legal/ToS, or major scope change) is required, start {HANDOFF_DIR}/{ANSWERS_FILE} with 'NEEDS-USER:' and list the options. "
        "Do NOT prescribe internal Engineering architecture, roles, or models."
    )


def scenarios(repo: Path, mdir: Path, m: Dict[str, object]) -> str:
    return (
        f"You are independent Client QA. Read ONLY {repo / CHARTER_PATH} and {repo / SPEC_PATH} (never source code). "
        f"Write black-box stdlib Python checks and scenarios.json (version 1) into {mdir} "
        f"for milestone {m['id']}: {m['outcome']}. "
        f"scenarios.json holds at most {MAX_SCENARIOS} scenarios: cover several requirements in one where needed. "
        'scenarios.json is exactly {"version": 1, "scenarios": [{"id": "greets-by-name", "title": "one line", '
        '"run": "python3 check_greets.py"}]}: lower-case kebab ids, each script directly in that folder. '
        "Scripts must reach the app ONLY through the environment: FACTORY_APP_URL (an app with a server) and FACTORY_APP_CLI "
        "(an app with a command: split it on spaces, add arguments to, and run with cwd=os.environ['FACTORY_REPO']). "
        "Never start the app's own files: that would run them outside their lock. "
        "Compare paths only after resolving both sides (os.path.realpath). Demand only what the spec states. "
        "Exit 0 on success; on failure print one `SCENARIO: ...` line on what was seen and exit 1, never source or tracebacks."
    )
