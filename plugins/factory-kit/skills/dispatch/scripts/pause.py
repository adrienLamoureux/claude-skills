"""factory-kit pause request (contract C1): a file in the state dir that the dispatcher honours
between steps. `<state dir>/pause` holds {"t": <epoch>}. Only `resume` and a run that ends `done`
clear it; `reset`, SIGTERM and a crash keep it.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_pause.py
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

PAUSE_FILE = "pause"


def pause_path(state_dir: Path) -> Path:
    return Path(state_dir) / PAUSE_FILE


def pause_requested(state_dir: Path) -> bool:
    return pause_path(state_dir).exists()


def request_pause(state_dir: Path) -> bool:
    """Write the request; False, and nothing touched, when one is already there."""
    path = pause_path(state_dir)
    if path.exists():
        return False
    tmp = path.with_name(f"{PAUSE_FILE}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps({"t": time.time()}), encoding="utf-8")
    os.replace(tmp, path)
    return True


def clear_pause(state_dir: Path) -> bool:
    """Remove the request; True when it was there."""
    try:
        pause_path(state_dir).unlink()
    except FileNotFoundError:
        return False
    return True
