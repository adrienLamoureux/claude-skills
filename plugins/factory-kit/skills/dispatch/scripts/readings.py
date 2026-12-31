"""What AGY and Claude Code had used of their limits at the start of each step (contract C5).

<repo>.logs/readings.jsonl holds one JSON object per line, only appended to; hand_over.py reads it. The figures are
those state.json already holds, as shares used. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Dict, List, Mapping, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from launchd_common import logs_dir

READINGS_FILE = "readings.jsonl"
WORKERS = ("agy", "claude")


def is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def lines(path: Path) -> List[dict]:
    """The objects of a JSON-lines file; a missing file and a line that cannot be read give nothing."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict):
            found.append(entry)
    return found


def _shares(usage: object) -> Dict[str, float]:
    windows = usage.get("windows") if isinstance(usage, dict) else None
    if not isinstance(windows, dict):
        return {}
    return {name: w["utilization"] for name, w in windows.items()
            if isinstance(w, dict) and is_number(w.get("utilization"))}


def note(repo: Path, step: Optional[Mapping[str, object]], usage: Mapping[str, object]) -> None:
    """Keep the readings a step starts with; without a step, nothing. It never raises: a run does not stop over a
    note."""
    if step is None:
        return
    try:
        entry = {"t": time.time(), "key": str(step["key"]), **{w: _shares(usage.get(w)) for w in WORKERS}}
        path = logs_dir(Path(repo).resolve()) / READINGS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as e:
        print(f"factory: a reading was not kept: {type(e).__name__}", file=sys.stderr)


def rows(repo: Path, mid: str) -> List[dict]:
    """The readings of one milestone, oldest first."""
    found = lines(logs_dir(Path(repo).resolve()) / READINGS_FILE)
    return [r for r in found if str(r.get("key", "")).split(":")[0] == mid]


def used(found: List[dict], worker: str, window: str) -> Optional[float]:
    """The share of one window used between the first and the last reading: the sum of the rises, a fall counting as a
    reset, after which all that is read was used. None with fewer than two readings."""
    values = [r[worker][window] for r in found
              if isinstance(r.get(worker), dict) and is_number(r[worker].get(window))]
    if len(values) < 2:
        return None
    return sum(new - old if new >= old else new for old, new in zip(values, values[1:]))
