#!/usr/bin/env python3
"""Try a change of kit in the middle of a milestone, on a copy of the product with made-up tools and checks.

  carry_over_trial.py <repo> --work DIR

The product is copied to DIR/<name>. Of <repo>.logs only the contractor's words are copied; <repo>.scenarios and the
logs of its checks are never opened. A batch with returned orders that nobody decided about is taken up first. HOME and FACTORY_KIT_HOME point into DIR and fake_cli.py stands in for claude,
agy and Vibe, so nothing is spent. One line per check, "ok ..." or "FAIL ..."; exit 0 or 1. What the runs printed is
in DIR/trial.log. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import contractor_box as box
import dispatcher
import factory_tool
import order_rules
import ratchets
import staffing
import work_orders
from handoff import BRIEF_FILE, HANDOFF_DIR, HandoffError, MilestoneStore, git_toplevel, run_git, sha256_file
from launchd_common import logs_dir
from quality_cmds import free_repo

SKIPPED = ("node_modules", ".venv", "venv")
NINTH_RULE = "9. "  # of the brief's contract: what follows it was written by hand
APP = json.dumps({"kind": "cli", "cli": "python3 -c pass"})
AGY_STEP = {"files": {f"{HANDOFF_DIR}/app.json": APP, f"{HANDOFF_DIR}/delivery.md": "# Delivery\n"},
            "milestone_state": "delivered", "conversation_id": "conv-trial"}
CHECK = {True: "raise SystemExit(0)\n", False: "print('SCENARIO: a made-up failure')\nraise SystemExit(1)\n"}


class Trial:
    """The copy of one product in `work`, and what its checks said."""

    def __init__(self, source: Path, work: Path) -> None:
        self.work, self.repo = work, work / source.name
        self.sroot = work / f"{source.name}.scenarios"
        self.failed = False

    def say(self, ok: object, text: str) -> None:
        print(f"{'ok' if ok else 'FAIL'} {text}")
        self.failed = self.failed or not ok

    def milestone(self) -> Mapping[str, object]:
        m = MilestoneStore(self.repo).current()
        if m is None:
            raise HandoffError("all milestones are already accepted")
        return m

    def step(self, steps: int) -> None:
        """Run the dispatcher on the copy, with fake_cli.py as all three tools."""
        tool = str(self.work / "fake_cli.py")
        argv = ["run", str(self.repo), "--claude", tool, "--agy", tool, "--vibe", tool, "--no-agy-sandbox",
                "--hold", "exit", "--max-steps", str(steps)]
        with open(self.work / "trial.log", "a", encoding="utf-8") as log, redirect_stdout(log), redirect_stderr(log):
            dispatcher.main(argv)


def _copy(source: Path, trial: Trial) -> None:
    if trial.work == source or source in trial.work.parents:
        raise HandoffError("--work must lie outside the repo")
    if not (source / ".git").is_dir():  # a linked worktree: a commit in the copy would move the real branch
        raise HandoffError(f"{source} keeps its git folder elsewhere, so a copy would not be apart from it")
    for made in (trial.repo, logs_dir(trial.repo), trial.sroot):
        if made.exists():
            raise HandoffError(f"{made} is already there; give an empty --work folder")
    shutil.copytree(source, trial.repo, symlinks=True, ignore=shutil.ignore_patterns(*SKIPPED))
    target = logs_dir(trial.repo) / "contractor"
    target.mkdir(parents=True)
    for words in (logs_dir(source) / "contractor").glob("words-*"):
        shutil.copyfile(words, target / words.name)
    for left in ("pause", dispatcher.FAILURES_FILE):  # of the real run: the copy starts free
        (trial.repo / ".factory" / left).unlink(missing_ok=True)


def _check(trial: Trial, mid: str, passes: bool) -> None:
    """One made-up check for a milestone, in place of its hidden ones."""
    folder = trial.sroot / mid
    folder.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "made-up", "title": "made up", "run": "python3 check.py"}
    (folder / "scenarios.json").write_text(json.dumps({"version": 1, "scenarios": [scenario]}), encoding="utf-8")
    (folder / "check.py").write_text(CHECK[passes], encoding="utf-8")


def _set_up(source: Path, trial: Trial) -> Dict[str, str]:
    """The copy, its made-up tools and checks; returns the environment the runs get."""
    trial.work.mkdir(parents=True, exist_ok=True)
    _copy(source, trial)
    store = MilestoneStore(trial.repo)
    for mid in store.done_ids():
        _check(trial, mid, True)
    _check(trial, str(trial.milestone()["id"]), False)
    shutil.copyfile(HERE / "fake_cli.py", trial.work / "fake_cli.py")
    os.chmod(trial.work / "fake_cli.py", 0o755)
    (trial.work / "scenario.json").write_text(json.dumps({"agy": AGY_STEP}), encoding="utf-8")
    home = trial.work / "home"
    signed_in = home / ".vibe" / "factory-kit" / "oidc_tokens.json"
    signed_in.parent.mkdir(parents=True, exist_ok=True)
    signed_in.write_text("", encoding="utf-8")
    return {"HOME": str(home), "FACTORY_KIT_HOME": str(home / ".factory-kit"), "FACTORY_KEEP_AWAKE": "0",
            "FAKE_CLI_SCENARIO": str(trial.work / "scenario.json"), "FAKE_CLI_LOG": str(trial.work / "cli.jsonl")}


def _found(trial: Trial) -> None:
    m = trial.milestone()
    orders = m.get("orders") or {}
    ok = m["state"] == "orders-done" and orders.get("closed") and orders.get("round") == m["round"]
    trial.say(ok, f"state, round and batch: {m['id']} is {m['state']}, round {m['round']}, batch {orders.get('batch')}")


def _undecided(trial: Trial) -> List[dict]:
    items = (trial.milestone().get("orders") or {}).get("items", ())
    return [i for i in items if i["status"] == "returned" and not i.get("decision")]


def _asked(trial: Trial) -> Optional[work_orders.Order]:
    """The first returned order that Claude Code is asked about."""
    labels = order_rules.read_labels(trial.repo)
    orders = {o.id: o for o in work_orders.read_orders(trial.repo)[0]}
    return next((orders[i["id"]] for i in _undecided(trial)
                 if not order_rules.for_agy(i, orders.get(i["id"]), labels.get(i["id"], ""), True)), None)


def _made_up_parts(order: work_orders.Order) -> List[dict]:
    """A split that covers the order's files; a folder/** gets made-up files inside it."""
    files: List[str] = []
    for entry in order.allow:
        inside = (1, 2) if len(order.allow) == 1 else (len(files),)
        files += [f"{entry[:-2]}test_trial_{n}.py" for n in inside] if entry.endswith("/**") else [entry]
    count = min(order_rules.MAX_PARTS, len(files))
    return [{"title": f"Trial part {n + 1}", "goal": "Made up by the trial.", "allow": files[n::count], "read": [],
             "proof": "python3 -c pass"} for n in range(count)]


def _script(trial: Trial, parts: List[dict]) -> None:
    """What the made-up Claude Code answers about the order, and what the made-up Vibe writes for each part."""
    answer = {"decision": "split", "reason": "made up by the trial", "advice": "", "parts": parts}
    calls = [{"files": {path: "# made by the trial\n" for path in part["allow"]}} for part in parts]
    scenario = {"agy": AGY_STEP, "decide": {"text": f"```json\n{json.dumps(answer)}\n```"}, "vibe_calls": calls}
    (trial.work / "scenario.json").write_text(json.dumps(scenario), encoding="utf-8")


def _parts_of(trial: Trial, oid: str) -> List[dict]:
    return [i for i in trial.milestone()["orders"]["items"] if i.get("of") == oid]


def _split_and_do(trial: Trial, order: work_orders.Order) -> None:
    """One step splits the order, the next lets Vibe do the parts and close the batch."""
    _script(trial, _made_up_parts(order))
    trial.step(1)
    parts = [i["id"] for i in _parts_of(trial, order.id)]
    trial.say(parts, f"split: {order.id} into {', '.join(parts)}" if parts else f"split: {order.id} was not split")
    if not parts:
        return
    trial.step(1)
    done = [i for i in _parts_of(trial, order.id) if i["status"] == "done"]
    closed = trial.milestone()["state"] == "orders-done"
    trial.say(closed and len(done) == len(parts),
              f"Vibe's parts: {len(done)} of {len(parts)} done, batch {'closed again' if closed else 'still open'}")


def _take_up(trial: Trial) -> None:
    """A batch that an earlier kit closed: reopen it, split the first order asked about, and let Vibe do the parts."""
    if not _undecided(trial):
        return
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        code = factory_tool.main(["reopen-batch", str(trial.repo)])
    trial.say(not code, f"reopen-batch: {out.getvalue().strip()}")
    if code:
        return
    order = _asked(trial)
    if order is None:
        trial.step(1)
        trial.say(True, "split: no returned order is for Claude Code, so AGY Gemini gets them all")
        return
    _split_and_do(trial, order)


def _still_blocking(trial: Trial) -> List[str]:
    m = trial.milestone()
    return ratchets.check_ratchets(trial.repo, ratchets.quality_base(m), m.get("quality_exceptions", ())).violations


def _rules(trial: Trial) -> None:
    said = "nothing to excuse"
    if _still_blocking(trial):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            factory_tool.main(["allow", str(trial.repo), "--present", "--reason", "carry-over trial"])
        said = out.getvalue().strip()
    left = _still_blocking(trial)
    trial.say(not left, f"code rules: {len(left)} still block ({said})" if left else f"code rules: pass, {said}")


def _next_session(trial: Trial) -> None:
    trial.step(1)
    log = trial.work / "cli.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    calls = [call for call in map(json.loads, lines) if call["tool"] == "agy"]
    ok = bool(calls) and "--conversation" not in calls[0]["argv"]
    trial.say(ok, "next AGY call: a new conversation" if ok else "next AGY call: none without --conversation")


def _rejection(trial: Trial) -> bool:
    was = int(trial.milestone()["round"])
    trial.step(1)
    m = trial.milestone()
    left = work_orders.batches_left(dict(m))
    ok = m["state"] == "rejected" and m["round"] == was + 1 and left == work_orders.MAX_BATCHES
    trial.say(ok, f"failing made-up check: {m['state']}, round {m['round']}, {left} batches left")
    return ok


def _hand_added(brief: str) -> Optional[List[str]]:
    """The lines after the contract, None when its last rule is not there."""
    lines = brief.splitlines()
    at = next((i for i, line in enumerate(lines) if line.startswith(NINTH_RULE)), None)
    return None if at is None else [line for line in lines[at + 1:] if line.strip()]


def _brief(trial: Trial, old: str, rewritten: bool) -> None:
    added = _hand_added(old)
    if added is None or not rewritten:
        trial.say(False, "brief: " + ("it was not written again" if added is not None else "no contract rule 9 in it"))
        return
    new = (trial.repo / HANDOFF_DIR / BRIEF_FILE).read_text(encoding="utf-8").splitlines()
    missing = [line for line in added if line not in new]
    mid = trial.milestone()["id"]
    trial.say(not missing, f"brief: {len(missing)} of {len(added)} hand-added lines are not in the new one; put them "
              f"in .factory/note-{mid}.md" if missing else f"brief: all {len(added)} hand-added lines are kept")


def _delivery(trial: Trial) -> None:
    mid = str(trial.milestone()["id"])
    _check(trial, mid, True)
    trial.step(2)
    ok = mid in MilestoneStore(trial.repo).done_ids()
    trial.say(ok, f"second delivery: {mid} is {'accepted' if ok else 'not accepted, see trial.log'}")


def _marks(repo: Path) -> Tuple[str, str]:
    """What must be as before; git is told not to refresh its index."""
    status = run_git(repo, "--no-optional-locks", "status", "--porcelain").stdout
    return status, sha256_file(repo / ".factory" / "record.json")


def _checks(source: Path, trial: Trial) -> None:
    before = _marks(source)
    brief = source / HANDOFF_DIR / BRIEF_FILE
    old = brief.read_text(encoding="utf-8") if brief.is_file() else ""
    env = _set_up(source, trial)
    with mock.patch.dict(os.environ, env), mock.patch.object(box, "vibe_guard", lambda *a, **k: []), \
            mock.patch.object(box, "proof_lock", lambda *a, **k: []):
        staffing.set_contractor(trial.repo, True)
        _found(trial)
        _take_up(trial)
        _rules(trial)
        _next_session(trial)
        _brief(trial, old, _rejection(trial))
        _delivery(trial)
    trial.say(_marks(source) == before, "source repo: unchanged")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="carry_over_trial.py", description="try a change of kit on a copy")
    parser.add_argument("repo")
    parser.add_argument("--work", required=True)
    a = parser.parse_args(argv)
    try:
        source = free_repo(a.repo)
        trial = Trial(source, Path(a.work).expanduser().resolve())
        _checks(source, trial)
    except (HandoffError, OSError, ValueError) as exc:
        print(f"FAIL trial: {exc}")
        return 1
    return int(trial.failed)


if __name__ == "__main__":
    sys.exit(main())
