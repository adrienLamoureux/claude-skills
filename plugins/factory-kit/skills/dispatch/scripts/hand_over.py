"""The hand-over page (contract C5): where a product stands and what comes next, from the kit's own records.

track.py hand-over prints it and writes it to <repo>.logs/hand-over.md. It holds ids, counts, states, times, paths and
the kit's own words only: never state.json's message, notify.log, the text of a finding or a question, a run's `why` or
the output of a tool. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import json
import re
import shlex
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Mapping, Optional, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agy_jobs
import autonomy
import deliver
import less_agy
import readings
import staffing
import standing_go
import work_orders
from dispatcher import FAILURES_FILE, MAX_STEP_FAILURES
from handoff import (ANSWERS_FILE, HANDOFF_DIR, QUESTIONS_FILE, STATES, VERDICT_FILE, HandoffError, MilestoneStore,
                     atomic_write_text, git_changed, git_head)
from launchd_common import factory_home, logs_dir, read_state
from quality_cmds import dispatcher_holds

PAGE_FILE, START_FILE = "hand-over.md", "start-command"
LAST_READINGS = 20
SHORT_SHA = 12
AGY_STATES = ("research", "ready-for-engineering", "ready-for-shop", "rejected", "orders-done")
SWITCHES = ("contractor", "check_reader", "screen_review", *staffing.LESS_AGY, *staffing.OWN_STEPS)
CLAUDE_WINDOW = "seven_day"
FIX_STATES = ("orders-done", "ready-for-engineering")  # where AGY answers a review
MILESTONE_FLAG = re.compile(r"(?<!\S)(--milestone(?:=|\s+))\S+")  # in a stored start command
Step = Tuple[str, str, str]  # (who is waited for, the command, a note or "")


@dataclass(frozen=True)
class Facts:
    repo: Path
    slug: str
    m: Mapping[str, object]  # the milestone at work, or the last one when all are accepted
    done: bool
    policy: dict
    runs: List[dict]
    state: dict
    head: str


def _tool(script: str, *args: object) -> str:
    return " ".join(["python3", "-I", shlex.quote(str(HERE / script)), *(shlex.quote(str(a)) for a in args)])


def keep_start(repo: Path, command: str) -> None:
    """Keep how this product's run is started, without a --max-steps."""
    line = command.strip()
    if len(line.splitlines()) != 1:
        raise HandoffError("--start needs one non-empty line")
    words = line.split()
    for flag in [w for w in words if w == "--max-steps" or w.startswith("--max-steps=")]:
        at = words.index(flag)
        line = line.replace(" ".join(words[at:at + (2 if flag == "--max-steps" else 1)]), "").strip()
    path = logs_dir(repo) / START_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, line + "\n")


def _start(f: Facts) -> str:
    try:
        line = (logs_dir(f.repo) / START_FILE).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        line = ""
    line = MILESTONE_FLAG.sub(lambda found: f"{found.group(1)}{f.m.get('id')}", line)  # the one now at work
    return f"{line or _tool('dispatcher.py', 'run', f.repo, '--slug', f.slug)} --max-steps 1"


def _claude_fixes(f: Facts) -> bool:
    """With the switch on, Claude Code mends a rejection or the findings of a final review itself."""
    state = f.m.get("state")
    return f.policy["autonomy_on"] and (state == "rejected" or state == "orders-done" and less_agy.to_fix(f.m))


def _at_work(f: Facts) -> Optional[Step]:
    if not dispatcher_holds(f.repo):
        return None
    return "the run at work", _tool("track.py", "wait", f.repo), ""


def _all_accepted(f: Facts) -> Optional[Step]:
    return ("nobody: every milestone is accepted", "none", "") if f.done else None


def _agy_used_up(f: Facts) -> Optional[Step]:
    if f.m.get("state") not in AGY_STATES or _claude_fixes(f):
        return None
    if not less_agy.over_limit(f.runs, str(f.m.get("id")), f.policy):
        return None
    return ("the user: the milestone used up its limit of AGY Gemini's week", _start(f),
            f"First the user raises less_agy.milestone_limit in {factory_home() / staffing.STAFFING_FILE}.")


def _failed_thrice(f: Facts) -> Optional[Step]:
    try:
        count = json.loads((f.repo / ".factory" / FAILURES_FILE).read_text(encoding="utf-8"))["count"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not readings.is_number(count) or count < MAX_STEP_FAILURES:
        return None
    return (f"the user: a step failed {MAX_STEP_FAILURES} times in a row", _tool("dispatcher.py", "reset", f.repo),
            "Fix the cause first.")


def _locked_changed(f: Facts, critical: str = "") -> bool:
    """Whether an answer would be refused for a changed locked file, as autonomy.py decides it. With `critical` "no",
    a standing go that covers the change lets it through."""
    try:
        autonomy.check_locked(f.repo, f.m, "", critical=critical)
    except HandoffError:
        return True
    return False


def _waits_on(passed_on: bool, locked: bool, covered: bool, state: object) -> str:
    """Who the question row waits for. A go never settles a question the run passed on to the user."""
    if covered and not passed_on:
        return "Claude Code: the standing go covers the changed locked test"
    if state == "scenarios":
        return "the user: a locked test was changed"
    if locked and not covered:
        return "the user: a locked test was changed and a question waits"
    return "the user: a question waits for them"


def _flag(locked: bool, covered: bool) -> str:
    """What `answer` needs beside the text."""
    if covered:
        return " --critical no"
    return " --on-word TEXT" if locked else ""


def _question(f: Facts) -> Optional[Step]:
    """A question only the user can settle: one the run's answer passed on, or one asked beside a changed locked file.
    A changed locked file that the standing go covers does not wait for the user."""
    state = f.m.get("state")
    passed_on = state == "needs-user" and deliver.question_waits(f.repo)
    locked = (passed_on or state in autonomy.RUN_STATES) and _locked_changed(f)
    if not (passed_on or locked):
        return None
    covered = locked and not _locked_changed(f, "no")
    note = f"Read {HANDOFF_DIR}/{ANSWERS_FILE if passed_on else QUESTIONS_FILE} first."
    if state == "scenarios":
        note = "Look at the changed locked files first (git log)."
    command = f"{_tool('factory_tool.py', 'answer', f.repo)} --text TEXT{_flag(locked, covered)}"
    return _waits_on(passed_on, locked, covered, state), command, note


def _screens_asked(f: Facts) -> Optional[Step]:
    record = f.m.get("screen_review")
    if f.m.get("state") != "delivered" or not isinstance(record, dict):
        return None
    if (record.get("state"), record.get("round"), record.get("head")) != ("asked", f.m.get("round"), f.head):
        return None
    command = f"{_tool('factory_tool.py', 'screen-review', f.repo)} --pass SUMMARY [--smaller FILE]"
    return "Claude Code: the screen review", command, "With a blocking fault: --faults FILE instead of --pass."


def _fixes_owed(f: Facts) -> Optional[Step]:
    state = f.m.get("state")  # a delivery still has its findings on record, and the kit's checks come next
    if state != "rejected" and not (state in FIX_STATES and less_agy.to_fix(f.m)):
        return None
    if _claude_fixes(f):
        command = _tool("factory_tool.py", "deliver", f.repo, "--saved-data", "no")
        return ("Claude Code: fix and commit, then deliver", command,
                "If a fix touches saved data: --saved-data-checked TEXT instead of --saved-data no.")
    return "AGY Gemini, in the next step", _start(f), ""


def _check_cut_off(f: Facts) -> Optional[Step]:
    if f.m.get("state") != "orders-done":
        return None
    key = f"{f.m.get('id')}:engineer:{f.m.get('round')}"
    last = next((r for r in reversed(f.runs) if r.get("key") == key), {})
    if last.get("outcome") != "failed":
        return None
    if f.policy["autonomy_on"] and not deliver.against(f.repo, f.m, "finish-delivery", "", ""):
        return ("Claude Code: AGY's last step failed", _tool("factory_tool.py", "deliver", f.repo),
                f"Only if nothing is left open in {HANDOFF_DIR}/{agy_jobs.CHECK_FILE}; else: {_start(f)}")
    return "AGY Gemini: its last step failed, the next one tries again", _start(f), ""


def _settled(f: Facts) -> bool:
    """Whether a command has written the record since the run last wrote its state."""
    try:
        record, state = ((f.repo / ".factory" / name).stat().st_mtime for name in ("record.json", "state.json"))
    except OSError:
        return False
    return record > state


def _needs_user(f: Facts) -> Optional[Step]:
    if f.m.get("state") != "needs-user":
        if f.state.get("status") != "needs-user" or _settled(f):
            return None
        return "the user: the run stopped for them (see .factory/notify.log)", _start(f), "Fix the cause first."
    extra = ""
    if f.policy["autonomy_on"] and not f.m.get("extra_checks"):
        command = _tool("factory_tool.py", "deliver", f.repo, "--saved-data", "no")
        extra = f"If only code rules failed, after an own fix Claude Code may ask for one extra check: {command}"
    return "the user", _tool("dispatcher.py", "reset", f.repo), extra


def _next_run(f: Facts) -> Step:
    return "nobody: start the next step", _start(f), ""


# The first row that answers wins.
ROWS = (_at_work, _all_accepted, _agy_used_up, _failed_thrice, _question, _screens_asked, _fixes_owed, _check_cut_off,
        _needs_user, _next_run)


def next_step(f: Facts) -> Step:
    return next(step for step in (row(f) for row in ROWS) if step)


def _when(t: object) -> str:
    return time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(t)) if readings.is_number(t) else "time unknown"


def _state_lines(f: Facts) -> List[str]:
    state = f.m.get("state")
    where = (f"{f.m.get('id')}: {state if state in STATES else 'unknown state'}, "
             f"round {f.m.get('round')} of {f.m.get('max_rounds')}")
    last = f.runs[-1] if f.runs else None
    step = "none yet" if last is None else (
        f"{last.get('key')}, {'failed' if last.get('outcome') == 'failed' else 'ended'}, {_when(last.get('end'))}")
    changed = len(git_changed(f.repo))
    tree = f"{changed} uncommitted files" if changed else "clean tree"
    return [f"- milestone {'all accepted; the last is ' if f.done else ''}{where}", f"- last step: {step}",
            f"- HEAD: {f.head[:SHORT_SHA] or 'no commit'}, {tree}"]


def _review_line(f: Facts) -> Optional[str]:
    reviews = f.m.get("claude_reviews")
    last = reviews[-1] if isinstance(reviews, list) and reviews and isinstance(reviews[-1], dict) else {}
    if last.get("fix") != "asked" or last.get("round") != f.m.get("round"):
        return None
    return (f"- review: {last.get('must_fix')} to fix, {last.get('smaller')} smaller: "
            f"{HANDOFF_DIR}/{less_agy.REVIEW_FILE}")


def _size(found: object) -> int:
    return len(found) if isinstance(found, list) else 0


def _verify_line(f: Facts) -> Optional[str]:
    last = f.m.get("last_verify")
    if not isinstance(last, dict) or last.get("ok") and not last.get("dirty"):
        return None
    rules, suite, hidden = (last.get(k) if isinstance(last.get(k), dict) else {}
                            for k in ("ratchets", "suite", "scenarios"))
    parts = [f"{_size(last.get('tamper'))} locked files", f"{_size(last.get('package_issues'))} package issues",
             f"{_size(last.get('dirty'))} uncommitted files", f"{_size(rules.get('violations'))} code rules",
             f"suite {'ok' if suite.get('ok') else 'not ok'}",
             f"hidden checks {'ok' if hidden.get('ok') else 'not ok'}",
             f"app {'did not start' if last.get('app_error') else 'no error'}"]
    return f"- last verify (round {last.get('round')}) failed: {', '.join(parts)}: {HANDOFF_DIR}/{VERDICT_FILE}"


def _orders_line(f: Facts) -> Optional[str]:
    orders = f.m.get("orders")
    items = orders.get("items") if isinstance(orders, dict) else None
    back = [i for i in items or [] if isinstance(i, dict) and i.get("status") in ("returned", "refused")]
    if not back:
        return None
    where = f"{HANDOFF_DIR}/{work_orders.ORDERS_DIR}/{work_orders.RESULTS_FILE}"
    return f"- {len(back)} work orders came back in the last batch: {where}"


def _finding_lines(f: Facts) -> List[str]:
    if f.done:
        return ["- none"]
    found = [line for line in (_review_line(f), _verify_line(f), _orders_line(f)) if line]
    return found or ["- none on record"]


def _go_line(f: Facts) -> str:
    """The standing go that counts now, by the kit's own names; never the user's word."""
    go = standing_go.read(f.repo, time.time()) if f.policy["autonomy_on"] else None
    if not go:
        return "- standing go: none"
    names = ", ".join(name for name in standing_go.COVERS if name in go["covers"])
    return f"- standing go: {names} until {_when(go['until'])}"


def _setting_lines(f: Facts) -> List[str]:
    policy, limit = f.policy, f.policy["less_agy"]["milestone_limit"]
    on = ", ".join(f"{name.replace('_', '-')} {'on' if policy[f'{name}_on'] else 'off'}" for name in SWITCHES)
    reserves = "; ".join(
        f"{staffing.NAMES[who]} " + ", ".join(f"{staffing.WINDOWS[w]} {share:.0%}" for w, share in held.items()
                                              if w in staffing.WINDOWS)
        for who, held in policy["reserves"].items() if who in staffing.NAMES)
    points = "none" if limit is None else f"{limit * less_agy.POINTS:g} points"
    bad = ["- the settings file is not valid, so the default rules apply"] if policy["problem"] else []
    return [f"- switches: {on}", f"- AGY Gemini limit per milestone: {points}", f"- reserves: {reserves}", _go_line(f), *bad]


def _spent(run: dict) -> Tuple[float, int]:
    """(seconds, tokens) of one run; what it does not say counts nothing."""
    start, end, tokens = (run.get(key) for key in ("start", "end", "tokens"))
    seconds = end - start if readings.is_number(start) and readings.is_number(end) else 0
    counts = tokens.values() if isinstance(tokens, dict) else ()
    return seconds, sum(n for n in counts if readings.is_number(n))


def _vibe_line(f: Facts) -> str:
    tries = [r for r in f.runs if r.get("backend") == "vibe" and r.get("ticket") == f.m.get("id")]
    unfinished = sum(r.get("outcome") == "failed" for r in tries)
    seconds, tokens = (sum(figures) for figures in zip((0, 0), *(_spent(r) for r in tries)))
    return (f"- Vibe: {len(tries)} tries, {unfinished} unfinished, {seconds / 60:.0f} min, {tokens} tokens; "
            "its week is only on Mistral's page: ask the user")


def _allowance_lines(f: Facts, rows: List[dict]) -> List[str]:
    agy = staffing.milestone_used(f.runs, str(f.m.get("id"))) * less_agy.POINTS
    claude = readings.used(rows, "claude", CLAUDE_WINDOW)
    said = ("unknown (fewer than two readings)" if claude is None
            else f"at least {claude * less_agy.POINTS:.0f} points, other sessions included")
    return [f"- AGY Gemini week: at least {agy:.1f} points", f"- Claude Code week: {said}", _vibe_line(f)]


def _share(row: dict, worker: str, window: str) -> str:
    value = (row.get(worker) or {}).get(window) if isinstance(row.get(worker), dict) else None
    return f"{value:.0%}" if readings.is_number(value) else "unknown"


def _reading_lines(rows: List[dict]) -> List[str]:
    found = [f"- {_when(r.get('t'))} {r.get('key')}: AGY Gemini week {_share(r, 'agy', staffing.COST_WINDOW)} used, "
             f"Claude Code week {_share(r, 'claude', CLAUDE_WINDOW)} used" for r in rows[-LAST_READINGS:]]
    return found or ["- none yet"]


def _did_line(entry: dict) -> str:
    action = entry.get("action") if entry.get("action") in autonomy.ACTIONS else "another step"
    without = "on the standing go" if entry.get("go") else "without asking"
    word = "on the user's word" if entry.get("on_word") else without
    return (f"- {_when(entry.get('t'))} {action}, round {entry.get('round')}, at "
            f"{str(entry.get('head'))[:SHORT_SHA]}, {word}")


def _log_lines(f: Facts) -> List[str]:
    entries = autonomy.entries(f.repo, str(f.m.get("id")))
    asked = [e for e in entries if e.get("kind") == "asked"]
    followed = sum(e.get("followed") is True for e in asked)
    return [f"- {len(asked)} questions, recommendation followed {followed}",
            *(_did_line(e) for e in entries if e.get("kind") == "did"),
            f"- full log: {logs_dir(f.repo) / autonomy.LOG_FILE}"]


def _facts(repo: Path) -> Facts:
    store = MilestoneStore(repo)
    current = store.current()
    return Facts(repo=repo, slug=store.slug, m=current or store.milestones[-1], done=current is None,
                 policy=staffing.load_policy(repo), runs=readings.lines(repo / ".factory" / "runs.jsonl"),
                 state=read_state(repo), head=git_head(repo))


def build(repo: Path, now: float) -> str:
    """The page. HandoffError when the product has no readable record."""
    f = _facts(Path(repo).resolve())
    who, command, note = next_step(f)
    rows = readings.rows(f.repo, str(f.m.get("id")))
    sections = (
        ("State", _state_lines(f)),
        ("Waits for", [who]),
        ("Next command", [f"    {command}", *([note] if note else [])]),
        ("Open findings", _finding_lines(f)),
        ("Switches and limits", _setting_lines(f)),
        ("Allowances of this milestone", _allowance_lines(f, rows)),
        (f"Readings per step (last {LAST_READINGS})", _reading_lines(rows)),
        ("Questions and what was done without asking", _log_lines(f)),
    )
    page = [f"# Hand-over: {f.slug}", "", f"Written {_when(now)} by track.py hand-over."]
    for title, body in sections:
        page += ["", f"## {title}", "", *body]
    return "\n".join(page) + "\n"


def write(repo: Path, start: Optional[str] = None) -> str:
    """Keep `start` when given, then save the page to <repo>.logs/hand-over.md and return it."""
    repo = Path(repo).resolve()
    if start is not None:
        keep_start(repo, start)
    page = build(repo, time.time())
    path = logs_dir(repo) / PAGE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, page)
    return page
