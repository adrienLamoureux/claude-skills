"""Run a work order's proof: locked, on a new export of HEAD with the changes, never in the folder the worker wrote in.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import List, Tuple

import contractor_box as box
import hold
import proof_report
from handoff import read_own
from verify_run import SUITE_TIMEOUT_S, run_command, run_suite

SAVED_REPORT = ".factory-proof-report.json"  # in the proof's folder, for a runner that saves what it found
MAX_REPORT_BYTES = 4 * 1024 * 1024  # a longer one is cut, and then reads as no report


def _folder(here: box.Box, repo: Path, scenarios: Path, changes: box.Changes) -> List[str]:
    """A new export of HEAD with the changes in here.proof, and the command prefix that locks a run in it."""
    repo = Path(os.path.realpath(str(repo)))
    box.fresh_copy(repo, here.proof)
    box.write_files(here.proof, changes)
    box.clone_dependencies(repo, here.proof)
    supervisor = hold.supervised(here.root / hold.STOP_FLAG)  # the proof must not outlive this process
    return [*supervisor, *box.proof_lock(here, repo, scenarios)]


def prove(here: box.Box, repo: Path, scenarios: Path, changes: box.Changes, cmd: str) -> Tuple[bool, List[str]]:
    """Run `cmd` locked on a new export with the changes, never in the folder Vibe wrote in."""
    lock = _folder(here, repo, scenarios, changes)
    return run_suite(here.proof, cmd, SUITE_TIMEOUT_S, lock)


def report(here: box.Box, repo: Path, scenarios: Path, changes: box.Changes, proof: str,
           timeout_s: float = SUITE_TIMEOUT_S) -> proof_report.Report:
    """As `prove`, and read which tests failed and how."""
    lock = _folder(here, repo, scenarios, changes)
    saved = here.proof / SAVED_REPORT
    if os.path.lexists(saved):
        saved.unlink()  # so that only this run can have written what is read below
    code, output = run_command(here.proof, proof_report.with_report(proof, str(saved)), timeout_s, lock)
    return proof_report.read(proof, code, output, read_own(saved, MAX_REPORT_BYTES))
