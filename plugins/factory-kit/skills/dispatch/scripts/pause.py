"""factory-kit pause request (contract C1): a file in the state dir that the dispatcher honours
between steps. `<state dir>/pause` holds {"t": <epoch>}. Only `resume` and a run that ends `done`
clear it; `reset`, SIGTERM and a crash keep it.

A second request, `<state dir>/stop-after-step`, ends the run once the step it is at has finished, a running work order
included. The run that ends on either request uses it up, as does one that ends `done`. One left by a run that ended by
itself is dropped by the next start; after a failed step or a crash it stays.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_pause.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from time import time
from typing import Any, Optional, Tuple

PAUSE_FILE = "pause"
STOP_FILE = "stop-after-step"
STOPPED = "stopped after a step, as asked; start the run again to go on"
BUSY = ("running", "sleeping")  # the state.json statuses that a stop request is taken in


def pause_path(state_dir: Path) -> Path:
    return Path(state_dir) / PAUSE_FILE


def pause_requested(state_dir: Path) -> bool:
    return pause_path(state_dir).exists()


def _request(path: Path) -> bool:
    """Write the request; False, and nothing touched, when one is already there."""
    if path.exists():
        return False
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps({"t": time()}), encoding="utf-8")
    os.replace(tmp, path)
    return True


def _clear(path: Path) -> bool:
    """Remove the request; True when it was there."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def request_pause(state_dir: Path) -> bool:
    return _request(pause_path(state_dir))


def clear_pause(state_dir: Path) -> bool:
    return _clear(pause_path(state_dir))


def stop_requested(state_dir: Path) -> bool:
    return (Path(state_dir) / STOP_FILE).exists()


def any_request(state_dir: Path) -> bool:
    """A pause or a stop after a step: either one ends a wait between two steps."""
    return pause_requested(state_dir) or stop_requested(state_dir)


def request_stop(state_dir: Path) -> bool:
    return _request(Path(state_dir) / STOP_FILE)


def clear_stop(state_dir: Path) -> bool:
    return _clear(Path(state_dir) / STOP_FILE)


def drop_left_over(state_dir: Path, failures: int) -> None:
    """Before a run writes its state: drop a stop request that the last run never took up, as it would end this one at
    once. After a failed step or a crash it stays: launchd starts that run again by itself."""
    if not failures and _state(Path(state_dir)).get("status") not in BUSY:
        clear_stop(state_dir)


def take_request(state_dir: Path, resume: str) -> Optional[Tuple[str, str]]:
    """(status and notice kind, message) when a request ends the run here, else None. A pause wins, and `resume` is the
    command it names; either way a stop request is used up."""
    if pause_requested(state_dir):
        said = ("paused", f"paused — to go on: {resume}")
    elif stop_requested(state_dir):
        said = ("stopped", STOPPED)
    else:
        return None
    clear_stop(state_dir)
    return said


def _state(state_dir: Path) -> dict:
    """state.json as the dispatcher last wrote it; empty when there is none to read."""
    try:
        data = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _what_finishes(state: dict) -> str:
    step = state.get("step")
    if state.get("status") == "sleeping":
        return "the run is waiting and stops within seconds"
    if isinstance(step, dict) and step.get("key"):
        order = " and its running work order" if step.get("kind") == "order" else ""
        return f"{step['key']}{order} finishes first, then the run stops"
    return "the step the run is at finishes first, then it stops"


def cmd_stop_after_step(a: argparse.Namespace) -> int:
    """`dispatcher.py stop-after-step <repo> [--cancel]`: exit 2, and nothing written, when no run is at work."""
    state_dir = Path(a.repo).resolve() / ".factory"
    if a.cancel:
        print("stop request removed" if clear_stop(state_dir) else "no stop was asked")
        return 0
    state = _state(state_dir)
    if state.get("status") not in BUSY:
        print("factory: no run is at work, so there is no step to stop after; nothing was written", file=sys.stderr)
        return 2
    request_stop(state_dir)
    print(f"stop asked: {_what_finishes(state)}")
    return 0


def cmd_pause(a: argparse.Namespace) -> int:
    repo = Path(a.repo).resolve()
    fdir = repo / ".factory"
    state_file = fdir / "state.json"
    if not state_file.is_file():
        print(f"factory: no run at {fdir}", file=sys.stderr)
        return 2
    state = _state(fdir)
    if state.get("pausable") is not True:
        print("factory: this run's dispatcher is older than 0.5.0 and cannot pause; reinstall its agent first", file=sys.stderr)
        return 2
    status = state.get("status")
    if status == "done":
        print("nothing to pause: the run is done")
        return 0
    request_pause(fdir)
    step = state.get("step")
    if status == "running" and isinstance(step, dict) and step.get("kind") in ("order", "check-reading"):
        print("pause asked: the running session is stopped and the run stops within seconds")
    elif status == "running" and isinstance(step, dict) and step.get("key"):
        print(f"pause asked: {step['key']} finishes first, then the run stops")
    elif status == "sleeping":
        print("pause asked: the run is waiting and stops within seconds")
    elif status == "running":
        print("pause asked: the run stops before its next session or verify")
    else:
        print("pause asked: no step is running; the run will not start until resume")
    return 0


def cmd_resume(a: argparse.Namespace) -> int:
    repo = Path(a.repo).resolve()
    fdir = repo / ".factory"
    if clear_pause(fdir):
        print("pause cleared")
    else:
        print("no pause was asked")
    return 0


def add_parsers(sub: Any) -> None:
    """`pause`, `resume` and `stop-after-step`, on the subparsers of dispatcher.py."""
    for name, fn in (("pause", cmd_pause), ("resume", cmd_resume)):
        sp = sub.add_parser(name)
        sp.add_argument("repo")
        sp.set_defaults(fn=fn)
    stop = sub.add_parser("stop-after-step")
    stop.add_argument("repo")
    stop.add_argument("--cancel", action="store_true", help="remove the request")
    stop.set_defaults(fn=cmd_stop_after_step)
