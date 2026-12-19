"""Step kinds and their roles (frozen contract C12); the driver re-exports these names.

Standard library only. Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_dispatcher.py
"""
from __future__ import annotations

from dataclasses import dataclass


class DriverError(Exception):
    """A store, git, install or identity failure."""


class UsageError(DriverError):
    """A setup problem the user must fix; the dispatcher exits 2."""


@dataclass
class Step:
    key: str  # "<ticket>:<kind>:<round>"; the suite: "suite:<first 7 of HEAD>"
    kind: str  # build | trim | judge | gate | suite | plan | scenarios | verify | fix | final | needs-user
    role: str  # builder | judge | planner | scenario-writer | verifier | ""
    ticket: str  # a ticket id, or the milestone id for plan, scenarios, verify and fix; "" for the suite
    message: str = ""
    cwd: str = ""  # "" = the product repo


ROLES = {"build": "builder", "trim": "builder", "judge": "judge", "gate": "", "suite": "", "plan": "planner",
         "scenarios": "scenario-writer", "verify": "", "fix": "verifier"}
LIST_STATES = {"todo": "build", "build": "build", "trim": "trim", "judge": "judge", "gate": "gate"}
SCRIPT_KINDS = ("gate", "verify", "suite")
