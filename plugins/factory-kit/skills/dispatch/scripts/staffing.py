#!/usr/bin/env python3
"""Who works, by fixed rules (rows A1 to A5 and O1 to O9). No model is ever asked.

The `staff_*` functions and `expected_cost` are pure: everything they judge comes in as plain dicts.
Usage: staffing.py show <repo> | contractor on|off <repo> | check-reader on|off <repo> | screen-review on|off <repo>
       staffing.py claude-reviews|claude-orders|screen-tests|fresh-after-design|less-agy on|off <repo>
       staffing.py autonomy on|off <repo>
"""
from __future__ import annotations

import argparse
import copy
import difflib
import fcntl
import json
import math
import os
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capacity  # noqa: E402
from handoff import HandoffError, atomic_write_json  # noqa: E402
from launchd_common import factory_home  # noqa: E402

STAFFING_FILE, LOCK_FILE = "staffing.json", "staffing.lock"
MAX_ATTEMPTS = 2
APPROVAL = "approval"  # no order kind: Claude Code's yes or no to a corrected test (proof_repair.py)
CLAUDE_STEP = "claude-step"  # no order kind: a step of Claude Code's own, as staff_client
EFFORTS = ("low", "medium", "high", "xhigh", "max")
REVIEW_MODEL, REVIEW_EFFORT, REVIEW_TIME_LIMIT_S = "sonnet", "high", 1800
READ_ONLY = ("review", "design")  # the order kinds that change nothing and answer with text
NEW_MILESTONE_CAP = 0.80
DEFAULT_COST, MIN_COST, MAX_COST = 0.11, 0.02, 0.60
COST_SAMPLE, MIN_SAMPLE, COST_WINDOW = 5, 3, "gemini-weekly"
BACKUP_AGY_UNDER, BACKUP_CLAUDE_OVER = 0.35, 0.50
EPS = 1e-9  # a reading of 1 - 80/100 is still "at" a reserve of 0.20
NAMES = {"agy": "AGY Gemini", "claude": "Claude Code"}
WINDOWS = {"weekly": "week", "five_hour": "5-hour limit"}
THINKING, NANO_THINKING = "high", "low"  # the user's choice; Mistral refuses "medium" for both models
FLASH, DESIGN_THINKING = "mistral-5-flash", "max"  # the one model a design order is given its own effort on
TIME_LIMIT_S, TEST_TIME_LIMIT_S = 1200, 1800  # seconds, when the staffing file names none
# The user's consents for a product, each on its own, and what each one sends to Mistral.
SENT = {"contractor": "this product's tracked files",
        "check_reader": "docs/spec.md and the hidden checks of each milestone"}
CHOICES = ("screen_review",)  # product switches that send nothing and are on by default
LESS_AGY = ("claude_reviews", "claude_orders", "screen_tests", "fresh_after_design")  # product switches, off by default
LESS_ALL = "less_agy"  # the command that sets all of LESS_AGY at once
OWN_STEPS = ("autonomy",)  # Claude Code takes routine steps itself; off by default, apart from LESS_AGY


def _share(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1


def _count(v: object) -> bool:
    return type(v) is int and v > 0


def _text(v: object) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _effort(v: object) -> bool:
    return isinstance(v, str) and v in EFFORTS


def _products(v: object) -> bool:
    return isinstance(v, dict) and all(
        os.path.isabs(k) and "\0" not in k and isinstance(e, dict)
        and all(isinstance(e.get(name, False), bool) for name in (*SENT, *LESS_AGY, *OWN_STEPS, *CHOICES))
        for k, e in v.items())


SHAPE = {  # a leaf is (default, what it may hold)
    "version": (1, lambda v: type(v) is int and v == 1),
    "reserves": {"agy": {"weekly": (0.20, _share), "five_hour": (0.15, _share)},
                 "claude": {"weekly": (0.25, _share), "five_hour": (0.20, _share)}},
    "milestone_points": (None, lambda v: v is None or _share(v)),
    "vibe_auto_sign_in": (True, lambda v: isinstance(v, bool)),
    "claude_backup": (True, lambda v: isinstance(v, bool)),
    "contractor": {"model": (FLASH, _text), "thinking": (THINKING, _text), "design_thinking": (DESIGN_THINKING, _text),
                   "max_turns": (80, _count), "max_tokens": (8000000, _count),
                   "time_limit_s": (None, lambda v: v is None or _count(v))},
    "claude_code": {"time_limit_s": (None, lambda v: v is None or _count(v)), "max_decisions": (6, _count)},
    "less_agy": {"review_model": (REVIEW_MODEL, _text), "review_effort": (REVIEW_EFFORT, _effort),
                 "review_time_limit_s": (REVIEW_TIME_LIMIT_S, _count),
                 "milestone_limit": (None, lambda v: v is None or _share(v))},  # 0.30 = 30 points
    "checks": {"model": ("opus", _text), "effort": ("medium", _effort)},  # who tests hidden checks
    "unattended": {"fixes_in_a_row": (1, _count), "go_hours": (24, _count), "go_max_hours": (72, _count)},
    "products": ({}, _products),
}


def _merge(shape: dict, given: object, where: str) -> dict:
    """`given` over the defaults, unknown keys kept; ValueError when a known key holds what it may not."""
    if not isinstance(given, dict):
        raise ValueError(f"{where} must be an object")
    out = dict(given)
    for key, rule in shape.items():
        if isinstance(rule, dict):
            out[key] = _merge(rule, given.get(key, {}), f"{where}.{key}")
            continue
        default, allows = rule
        out[key] = given.get(key, copy.deepcopy(default))
        if not allows(out[key]):
            raise ValueError(f"{where}.{key} is not allowed")
    return out


def _unknown(shape: dict, given: dict) -> List[str]:
    """The names in `given` that are no setting, in blocks too: reported, never refused."""
    found = []
    for key, value in given.items():
        if key not in shape:
            close = difflib.get_close_matches(key, list(shape), 1)
            found.append(f"{key} is not a setting" + (f" ({close[0]}?)" if close else ""))
        elif isinstance(shape[key], dict):
            found += _unknown(shape[key], value)
    return found


def _read(path: Path) -> Tuple[dict, dict, str]:
    """(the file as written, the policy it means, the problem with it)."""
    try:
        try:
            given = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            given = {}
        policy = _merge(SHAPE, given, STAFFING_FILE)
        contractor = policy["contractor"]
        if "nano" in contractor["model"] and "thinking" not in given["contractor"]:
            contractor["thinking"] = NANO_THINKING
        return given, policy, ""
    except (OSError, ValueError, RecursionError) as e:
        problem = f"{path} is not valid ({e}), so the default rules apply, and the contractor and the check reader are off."
        return {}, _merge(SHAPE, {}, STAFFING_FILE), problem


def _switches(found: List[dict]) -> dict:
    """What a product's entries turn on: a consent, or a switch of LESS_AGY or OWN_STEPS, needs an entry that says so; a
    choice holds unless one says no."""
    consents = {f"{name}_on": bool(found) and all(e.get(name) is True for e in found)
                for name in (*SENT, *LESS_AGY, *OWN_STEPS)}
    return {**consents, **{f"{name}_on": all(e.get(name, True) is True for e in found) for name in CHOICES}}


def load_policy(repo: Path, home: Optional[Path] = None) -> dict:
    given, policy, problem = _read(Path(home or factory_home()) / STAFFING_FILE)
    real = os.path.realpath(repo)
    found = [e for k, e in policy["products"].items() if os.path.realpath(k) == real]
    switches = _switches(found)
    unknown = _unknown(SHAPE, given)
    for entry in given.get("products", {}).values():
        unknown += _unknown(dict.fromkeys((*SENT, *LESS_AGY, *OWN_STEPS, *CHOICES)), entry)
    if unknown:
        policy = dict(policy, unknown=unknown)
    return dict(policy, **switches, problem=problem)


def _set_switches(repo: Path, values: Dict[str, bool], home: Optional[Path]) -> None:
    """Write these switches of a product in one go; the others stay as they are."""
    home = Path(home or factory_home())
    home.mkdir(parents=True, exist_ok=True)
    with open(home / LOCK_FILE, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        given, _, problem = _read(home / STAFFING_FILE)
        if problem:
            raise HandoffError(f"{problem} Fix the file first; nothing was written.")
        real, entry, products = os.path.realpath(repo), {}, dict(given.get("products", {}))
        for key in [k for k in products if os.path.realpath(k) == real]:
            entry.update(products.pop(key))
        products[real] = {**entry, **values}
        atomic_write_json(home / STAFFING_FILE, {"version": 1, **given, "products": products})


def set_switch(repo: Path, name: str, on: bool, home: Optional[Path] = None) -> None:
    """Turn one switch of a product on or off; `name` is of SENT, LESS_AGY, OWN_STEPS or CHOICES."""
    _set_switches(repo, {name: on}, home)


def set_contractor(repo: Path, on: bool, home: Optional[Path] = None) -> None:
    set_switch(repo, "contractor", on, home)


def order_thinking(contractor: dict, kind: str) -> str:
    """Vibe's effort for an order of this kind. A refused effort would stop Vibe for every product, so only Flash is
    given `design_thinking`."""
    if kind == "design" and contractor["model"] == FLASH:
        return contractor["design_thinking"]
    return contractor["thinking"]


def order_time_limit(contractor: dict, kind: str) -> int:
    """Seconds for an order of this kind, whoever does it: the file's own `time_limit_s` holds for every kind."""
    return contractor["time_limit_s"] or (TEST_TIME_LIMIT_S if kind in ("test", "test-first") else TIME_LIMIT_S)


def claude_time_limit(policy: dict, kind: str) -> int:
    """Seconds for a Claude Code session: its own `time_limit_s`, else the time of an order of this kind."""
    return policy.get("claude_code", {}).get("time_limit_s") or order_time_limit(policy["contractor"], kind)


def _decision(who: str, reason: str, until: Optional[float] = None) -> dict:
    return {"who": who, "until": until, "reason": reason}


def _under(value: float, floor: float) -> bool:
    return value < floor - EPS


def _left(share: float) -> int:
    return math.floor(share * 100 + EPS)


def _need(share: float) -> int:
    return math.ceil(share * 100 - EPS)


def _gate_off(reserves: dict) -> bool:
    return all(reserves[w] == 0 for w in WINDOWS)


def _readable(reading: Optional[dict]) -> bool:
    return reading is not None and all(w in reading["windows"] for w in WINDOWS)


def _low(reading: dict, reserves: dict) -> List[str]:
    return [w for w in WINDOWS if _under(reading["windows"][w]["remaining"], reserves[w])]


def _until(reading: dict, low: List[str]) -> Optional[float]:
    """The latest reset of the low windows; unknown when one of them does not say."""
    resets = [reading["windows"][w]["resets_at"] for w in low]
    return None if None in resets else max(resets)


def _shortfall(worker: str, reading: dict, reserves: dict, low: List[str]) -> str:
    parts = [f"{_left(reading['windows'][w]['remaining'])}% of its {WINDOWS[w]} left "
             f"(reserve {_need(reserves[w])}%)" for w in low]
    return f"{NAMES[worker]} has {' and '.join(parts)}"


def _staff(worker: str, cap: dict, policy: dict, expected: Optional[float] = None) -> dict:
    reserves, reading, name = policy["reserves"][worker], cap[worker], NAMES[worker]
    if _gate_off(reserves):
        return _decision(worker, f"{name} goes on unchecked: both of its reserves are 0%.")  # A1
    if not _readable(reading):
        return _decision("hold", f"What {name} has left cannot be read, so the factory waits.")  # A2
    low = _low(reading, reserves)
    if low:
        return _decision("hold", f"{_shortfall(worker, reading, reserves, low)}.", _until(reading, low))  # A3
    week = reading["windows"]["weekly"]
    has = f"{name} has {_left(week['remaining'])}% of its week left"
    if expected is not None:
        needed = min(reserves["weekly"] + expected, NEW_MILESTONE_CAP)
        if _under(week["remaining"], needed):
            reason = f"{has}; starting a new milestone needs {_need(needed)}%."
            return _decision("hold", reason, week["resets_at"])  # A4
    return _decision(worker, f"{has} and neither limit is under its reserve.")  # A5


def staff_client(cap: dict, policy: dict, now: float) -> dict:
    return _staff("claude", cap, policy)


def staff_engineer(cap: dict, policy: dict, now: float, *, new_milestone: bool, expected: float) -> dict:
    return _staff("agy", cap, policy, expected if new_milestone else None)


def _backup_fits(cap: dict, reserves: dict) -> bool:
    agy, claude = cap["agy"], cap["claude"]
    if not (_readable(agy) and _readable(claude)):
        return False
    return (_under(agy["windows"]["weekly"]["remaining"], BACKUP_AGY_UNDER)
            and _under(max(BACKUP_CLAUDE_OVER, reserves["weekly"]), claude["windows"]["weekly"]["remaining"])
            and not _under(claude["windows"]["five_hour"]["remaining"], reserves["five_hour"]))


def _first_choice(cap: dict, policy: dict, kind: str) -> Optional[dict]:
    """O4 and O9: Vibe when it is ready. A design check has nobody else: it never waits and never goes to Claude Code.
    An approval is Claude Code's, on the reserves of a step of its own, or nobody's: it never waits either."""
    if kind == APPROVAL:
        decision = _staff("claude", cap, policy)  # as staff_client
        return _decision("return", decision["reason"]) if decision["who"] == "hold" else decision
    vibe = cap["vibe"]
    if vibe is None:
        return _decision("vibe", "Vibe is ready, so it takes this order.")  # O4
    if kind == "design":
        reason = "Vibe is not available and a design check is never handed to Claude Code, so Engineering does it."
        return _decision("return", reason)  # O9
    return None


def _agy_short(cap: dict, policy: dict) -> Optional[dict]:
    """O5 and O6: without Vibe, an order waits while AGY Gemini is under a reserve or cannot be read."""
    vibe, reading, reserves = cap["vibe"], cap["agy"], policy["reserves"]["agy"]
    if _gate_off(reserves):
        return None
    if not _readable(reading):
        reason = "Vibe is not available and what AGY Gemini has left cannot be read, so the order waits."
        return _decision("hold", reason, vibe["until"])  # O5
    low = _low(reading, reserves)
    if not low:
        return None
    times = [t for t in (_until(reading, low), vibe["until"]) if t is not None]
    reason = f"Vibe is not available and {_shortfall('agy', reading, reserves, low)}, so the order waits."
    return _decision("hold", reason, min(times) if times else None)  # O6


def staff_order(cap: dict, policy: dict, now: float, order: dict) -> dict:
    if order["kind"] == CLAUDE_STEP:  # before O1: it needs no contractor, and it holds as a Client session does
        return staff_client(cap, policy, now)
    if not policy["contractor_on"]:
        return _decision("return", "The contractor is off for this product, so AGY Gemini does it.")  # O1
    if order["attempts"] >= MAX_ATTEMPTS:
        return _decision("return", f"This order used its {MAX_ATTEMPTS} attempts, so AGY Gemini takes it over.")  # O2
    if order["kind"] in READ_ONLY and "vibe" in order["authors"]:
        reason = "Vibe wrote what is to be reviewed and nobody reviews their own work, so AGY Gemini does it."
        return _decision("return", reason)  # O3
    first = _first_choice(cap, policy, order["kind"])
    if first:
        return first
    waits = _agy_short(cap, policy)
    if waits:
        return waits
    reading = cap["agy"]
    barred = "claude" in order["authors"] or order.get("critical")
    if policy["claude_backup"] and not barred and _backup_fits(cap, policy["reserves"]["claude"]):
        reason = (f"Vibe is not available, AGY Gemini has {_left(reading['windows']['weekly']['remaining'])}% of its "
                  f"week left and Claude Code has {_left(cap['claude']['windows']['weekly']['remaining'])}%, so "
                  "Claude Code does this order.")
        return _decision("claude", reason)  # O7
    own = "Claude Code wrote what is to be reviewed and nobody reviews their own work, so AGY Gemini does it."
    return _decision("return", own if "claude" in order["authors"] else "Vibe is not available, so AGY Gemini does it.")  # O8


def _readings(runs: List[dict], mid: str) -> Iterator[Tuple[dict, dict]]:
    """(start, end) of AGY Gemini's week for each run of one milestone that has both."""
    for run in runs:
        if str(run.get("key", "")).split(":")[0] != mid:
            continue
        start, end = ((run.get(k) or {}).get(COST_WINDOW) for k in ("quota_start", "quota_end"))
        if start and end:
            yield start, end


def _points(runs: List[dict], mid: str) -> Optional[float]:
    """Week of AGY Gemini one milestone used; None when unknown, as when one of its runs crossed a reset."""
    used = []
    for start, end in _readings(runs, mid):
        if start.get("reset_time") != end.get("reset_time"):
            return None
        used.append(max(0.0, start["remaining_fraction"] - end["remaining_fraction"]))
    return sum(used) if used else None


def milestone_used(runs: List[dict], mid: str) -> float:
    """At least this much of AGY Gemini's week one milestone used: a run across a reset counts what it took of the new
    week, and a run without both readings counts nothing. A reset time also moves by seconds within one week, so it is
    a reset only when it differs and more is left at the end."""
    total = 0.0
    for start, end in _readings(runs, mid):
        began, left = start["remaining_fraction"], end["remaining_fraction"]
        if start.get("reset_time") != end.get("reset_time") and left > began:
            began = 1.0
        total += max(0.0, began - left)
    return total


def expected_cost(runs: List[dict], accepted: List[str], policy: dict) -> float:
    cost = policy["milestone_points"]
    if cost is None:
        known = [p for p in (_points(runs, mid) for mid in accepted[-COST_SAMPLE:]) if p is not None]
        cost = sum(known) / len(known) if len(known) >= MIN_SAMPLE else DEFAULT_COST
    return min(max(cost, MIN_COST), MAX_COST)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="staffing.py", description="factory-kit staffing: who works")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("show").add_argument("repo", type=Path)
    for name in (*SENT, *LESS_AGY, *OWN_STEPS, *CHOICES, LESS_ALL):
        consent = sub.add_parser(name.replace("_", "-"))
        consent.add_argument("switch", choices=("on", "off"))
        consent.add_argument("repo", type=Path)
    a = parser.parse_args(argv)
    if a.command == "show":
        policy = load_policy(a.repo)
        print(json.dumps(policy, indent=2))
        for line in policy.get("unknown", []):
            print(f"staffing: {line}", file=sys.stderr)
        return 0
    on, name = a.switch == "on", a.command.replace("-", "_")
    try:
        if on and not a.repo.is_dir():
            raise HandoffError(f"no such folder: {a.repo}")
        _set_switches(a.repo, dict.fromkeys(LESS_AGY if name == LESS_ALL else (name,), on), None)
    except (HandoffError, OSError) as e:
        print(f"staffing: {e}", file=sys.stderr)
        return 1
    print(f"{a.command.replace('-', ' ').capitalize()} {a.switch} for {os.path.realpath(a.repo)}.")
    if on and name in SENT:
        print(f"Vibe will be given {SENT[name]}, so they go to Mistral.\n"
              "Pay-as-you-go must be off at console.mistral.ai: factory-kit cannot switch it off for you.\n"
              "The factory needs a Vibe sign-in of its own, once, with your Mistral plan and not with an API key:\n"
              f"  {capacity.SIGN_IN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
