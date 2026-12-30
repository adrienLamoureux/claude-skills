"""Run Engineering's work orders with the contractor, and hand back.

The worker is Vibe, or Claude Code as its last backup (row O7 of staffing.py): the same folders, rules, proof, marked
text and stops. They differ in the session and in what holds it: Seatbelt for Vibe, permission rules for Claude Code.

One `step` opens a batch, or makes one attempt of one order, or closes the batch. The record is saved before each
effect, so that a crashed attempt is found again: its commit counts, its half-written files are undone.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import dataclasses
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import batch_count
import claude_review
import contractor_box as box
import handoff
import hold
import kept_files
import order_commit
import order_rules
import order_sessions
import proof_repair
import proof_run
import proof_work
import ratchets
import returned_orders
import staffing
import work_orders
from order_commit import CHANGED, Stuck
from order_sessions import (BACKUP_EFFORT, BACKUP_MODEL, MISSING_REASON, SESSION_MARGIN_S, VIBE_ENV, Attempt, Ctx,
                            offer, signed_out, standing)

BACKUP_FAILED = "the Claude Code session failed"
BACKUP_UNLOCKED = "The proof's lock could not be proven on this machine, so Claude Code was not started."
BACKUP_MISSING = "The claude program was not found, so Claude Code was not started."
# Only these fixed words, a count or an exit code reach a note, the logs or an unmarked prompt. What the contractor
# wrote, printed or named goes under work_orders.WORDS_HEADING.
IMPOSSIBLE = "the contractor says the order cannot be done as written, so nothing of it was kept"
UNCHECKED = "what the contractor wrote could not be checked"
UNJUDGED = (handoff.HandoffError, ratchets.RulesError, OSError, ValueError)  # what keeps it from being judged
MAX_ANSWER = 2000  # characters of its answer kept next to why a build, test or fix failed
UNFIT = "the new tests do not fail as tests of missing code must"
PROOF_FAILED = "the proof failed"
REPAIRABLE = ([PROOF_FAILED], [UNFIT])  # the whole list of reasons of a try whose files are kept for the next one
UNWRITTEN = returned_orders.UNWRITTEN
NO_BATCH = "No batch of work orders is left in this round."
GUARD_REASON = "Vibe's lock could not be proven on this machine, so Vibe was not started."


# ---- Small helpers -------------------------------------------------------------------------------


def _words(ctx: Ctx, m: dict, oid: str) -> str:
    return (handoff.read_own(order_sessions.side_file(ctx, m, oid, "words")) or b"").decode("utf-8", "replace")


def _give_back(ctx: Ctx, item: dict, outcome: str = "interrupted") -> str:
    item.update(status="waiting", attempts=item["attempts"] - 1, by="", applying={})
    order_sessions.save(ctx)
    return outcome


def _settle(ctx: Ctx, item: dict, status: str, note: str) -> str:
    """An order that ends without an attempt."""
    item.update(status=status, note=note[:work_orders.MAX_NOTE], applying={})
    order_sessions.save(ctx)
    ctx.notify("order-returned", f"{item['id']}: {status}, {item['note']}")
    return "order"


def _finish(ctx: Ctx, m: dict, item: dict, reasons: List[str], started: float,
            figures: Optional[dict] = None, words: str = "", *, final: bool = False) -> str:
    """Record a finished attempt: done, or failed and then asked again or returned."""
    if reasons not in REPAIRABLE:
        kept_files.forget(ctx, m, item["id"])
    note = "; ".join(reasons)
    last = final or item["attempts"] >= work_orders.MAX_ATTEMPTS
    status = "done" if not reasons else "returned" if last else "waiting"
    item.update(status=status, note=note, applying={})
    kept = work_orders.MAX_DESIGN if item["kind"] in work_orders.READ_ONLY else work_orders.MAX_WORDS
    handoff.atomic_write_text(order_sessions.side_file(ctx, m, item["id"], "words"),
                              words[:kept].encode("utf-8", "replace").decode("utf-8"))
    model, effort, _ = order_sessions.worker(ctx, item["by"], item["kind"])
    run = {
        "key": f"{m['id']}:order:{m['round']}", "ticket": m["id"], "role": "contractor", "backend": item["by"],
        "model": model, "effort": effort, "attempt": item["attempts"], "start": started,
        "end": time.time(), "outcome": "failed" if reasons else "progressed", "order": item["id"],
        "batch": m["orders"]["batch"], "why": note, **(figures or {"tokens": None, "cost_usd": None}),
    }
    notice = None
    if status == "done":
        notice = ["order-done", f"{item['id']}: done by {work_orders.WORKERS[item['by']]} {item['commit'][:7]}".rstrip()]
    elif status == "returned":
        notice = ["order-returned", f"{item['id']}: {note[:160]}"]
    handoff.atomic_write_json(order_sessions.side_file(ctx, m, item["id"], "report"), {"run": run, "notice": notice})
    order_sessions.save(ctx)
    _report(ctx, m, item)
    return "order"


def _report(ctx: Ctx, m: dict, item: dict) -> None:
    """Tell what the record already says of an attempt; a kill can have come between the two."""
    path = order_sessions.side_file(ctx, m, item["id"], "report")
    data = handoff.read_own(path)
    if data is None or item["status"] == "running":  # the end was never saved, so the attempt is still to be judged
        return
    told = json.loads(data)
    ctx.tell(told["run"], told["notice"])
    path.unlink()


# ---- The offer and the batch ---------------------------------------------------------------------


def has_orders(repo: Path, m: dict) -> bool:
    """Whether `orders-ready` counts: a batch is left and there is an order file (C3)."""
    folder = handoff.handoff_dir(repo) / work_orders.ORDERS_DIR
    return (work_orders.batches_left(m) > 0 and folder.is_dir()
            and any(name.endswith(".json") for name in os.listdir(folder)))


def leave_batch(m: dict) -> bool:
    """A milestone no longer in `orders-ready` has left its batch, however it got out, so that the next request opens a
    new one. True when the record changed."""
    record = m.get("orders")
    if not record or record.get("closed"):
        return False
    record["closed"] = True
    return True


def _open(ctx: Ctx, m: dict) -> str:
    orders, refused = work_orders.read_orders(ctx.repo)
    kinds = {o.id: o.kind for o in orders}  # kept also by a valid order that a dirty tree refuses
    if any(o.kind == "design" for o in orders):  # also when a dirty tree refuses the batch
        work_orders.drop_design(ctx.repo)
    if box.dirty(ctx.repo):
        orders, refused = [], dict.fromkeys([o.id for o in orders] + list(refused), work_orders.NOT_CLEAN)
    before = m.get("orders")
    work_orders.open_batch(m, orders, refused, handoff.git_head(ctx.repo))
    for item in m["orders"]["items"]:  # a restarted round reuses the names: nothing old may pass for this batch's
        item["kind"] = kinds.get(item["id"], item["kind"])
        for kind in ("words", "report", "advice"):
            order_sessions.side_file(ctx, m, item["id"], kind).unlink(missing_ok=True)
    kept_files.forget_all(ctx.repo)
    count = batch_count.add(m, before)
    order_sessions.save(ctx)
    batch_count.tell(m, count, ctx.notify)
    for item in m["orders"]["items"]:
        if item["status"] == "refused":
            ctx.notify("order-returned", f"{item['id']}: refused, {item['note'][:160]}")
    return "order"


def _design_file(ctx: Ctx, m: dict, words: Dict[str, str]) -> None:
    for item in m["orders"]["items"]:
        if item["kind"] == "design" and item["status"] == "done":
            model, effort, _ = order_sessions.worker(ctx, item["by"], item["kind"])
            by = f"{work_orders.WORKERS[item['by']]} ({model}, {effort})"
            work_orders.write_design(ctx.repo, m, item, words[item["id"]], by)


def _facts(item: dict, corrected: str) -> List[str]:
    """What the script itself saw of an order, for results.md. A key that is absent says that it did not happen.
    `corrected` is the commit of a corrected test, or ""."""
    lines = ["proof before the work: passed"] if item.get("before") == "passed" else []
    if corrected:
        lines.append(f"test corrected: {corrected} (Vibe wrote it, Claude Code approved it); "
                     "check that it still demands as much")
    if item.get("repair") == proof_repair.REFUSED:
        lines.append("test correction not approved by Claude Code")
    tried, missed = item.get("breaks") or (0, 0)
    if missed:
        more = "; order more cases" if missed * 2 > tried else ""
        lines.append(f"broken on purpose: {missed} of {tried} not noticed{more}")
    if item.get("of") or item.get("decision"):
        lines.append("returned or split before: decisions.md says why")
    return lines


def _close(ctx: Ctx, m: dict) -> object:
    decided = returned_orders.decide_batch(ctx, m, lambda oid: _words(ctx, m, oid)) or claude_review.batch(ctx, m)
    if decided:
        return decided
    kept_files.forget_all(ctx.repo)
    words = {i["id"]: _words(ctx, m, i["id"]) for i in m["orders"]["items"]}
    _design_file(ctx, m, words)  # before the results that name it
    corrected = proof_repair.corrected(ctx.repo, m)
    facts = {i["id"]: _facts(i, corrected.get(i["id"], "")) for i in m["orders"]["items"]}
    work_orders.write_results(ctx.repo, m, words, facts)
    work_orders.close_batch(ctx.repo, m)
    m["orders"]["closed"] = True  # tells this batch from one Engineering asks for next
    ctx.guard()
    ctx.store.mark_state("orders-done")
    return "continue"


# ---- One attempt ---------------------------------------------------------------------------------


def _code_rules(ctx: Ctx, m: dict, order: work_orders.Order, changes: box.Changes) -> Tuple[List[str], List[str]]:
    """(why in our words, the findings) of the code rules; an order that answers with text is not judged."""
    found = [] if order.kind in work_orders.READ_ONLY else ratchets.check_changes(ctx.repo, m, changes)
    return [f"{len(found)} code rule(s) were broken"] * bool(found), found


class _Unread(list):
    """Why what the worker wrote could not be read at all: `_judge` then looks at nothing else."""


def _collect(a: Attempt, before: Dict[str, str]) -> Tuple[box.Changes, List[str]]:
    """(what the worker changed in its copy, the breaches that shows)."""
    try:
        return box.collect(a.here.copy, before)
    except UNJUDGED as exc:
        return {}, _Unread([str(exc)])


def _breaches(ctx: Ctx, m: dict, order: work_orders.Order, changes: box.Changes) -> List[str]:
    """The rules of the work order that `changes` break, and what git would not take from the contractor."""
    tracked = {p for p in box.git_text(ctx.repo, "ls-files", "-z").split("\0") if p}
    baseline = set((m.get("baseline") or {}).get("files") or {})
    problems = work_orders.check_changes(order, changes, baseline_tests=baseline, tracked=tracked)
    if order.kind not in work_orders.READ_ONLY:  # raises also for a path that goes through a linked folder
        problems += [f"ignored by git: {path}" for path in box.ignored(ctx.repo, sorted(changes))]
        problems += [f"a file git does not track is already there: {path}"
                     for path in box.taken(ctx.repo, changes)]
    return problems


def _judge(a: Attempt, changes: box.Changes, problems: List[str], answer: str) -> Tuple[List[str], List[str]]:
    """(why the attempt fails in our words, the same in detail). The detail names what the contractor chose."""
    if isinstance(problems, _Unread):
        return [UNCHECKED], list(problems)
    ctx, order = a.ctx, a.order
    try:
        problems += _breaches(ctx, a.m, order, changes)
        broken, found = _code_rules(ctx, a.m, order, changes)
    except UNJUDGED as exc:
        return [UNCHECKED], [str(exc)]
    reasons = [f"{len(problems)} rule(s) of the work order were broken"] if problems else []
    if order.kind in work_orders.READ_ONLY and not answer.strip():
        reasons.append(f"the {order.kind} returned no text")
    return reasons + broken, problems + found


def _prove(ctx: Ctx, order: work_orders.Order, here: box.Box, changes: box.Changes) -> Tuple[List[str], List[str]]:
    """(why in our words, what was printed): both empty when the proof passes, or for `test-first` when its tests
    fail as they must."""
    try:
        if order.kind == "test-first":
            wrong = proof_work.unfit_tests(ctx, here, changes, order.proof)
            return [UNFIT] if wrong else [], wrong
        ok, lines = proof_run.prove(here, ctx.repo, ctx.sroot, changes, order.proof)
    except (handoff.HandoffError, OSError) as exc:
        return ["the proof could not be run"], [str(exc)]
    return ([], []) if ok else ([PROOF_FAILED], lines)


def _unlocked(ctx: Ctx, item: dict) -> str:
    """The lock is not proven: nobody is started and the attempt is not counted."""
    if item["by"] != "claude":
        order_sessions.refuse(ctx.notify, "guard", GUARD_REASON)
        return _give_back(ctx, item, "order")  # the next look finds Vibe held back
    _give_back(ctx, item)
    return _settle(ctx, item, "returned", BACKUP_UNLOCKED)


def _to_tell(answer: str, detail: List[str], review: bool) -> str:
    """What is kept of a failed attempt: what the script saw, then the end of what the worker said about its work."""
    said = "" if review else answer.strip()[-MAX_ANSWER:]
    seen = "\n".join(detail)[:work_orders.MAX_WORDS - MAX_ANSWER - 100] if said else "\n".join(detail)
    return "\n\n".join(filter(None, (seen, said and f"Its own answer:\n{said}")))


def _work(a: Attempt) -> Tuple[str, List[str], str, dict]:
    """The copy, the prompt, the locks and the worker's session: (how the step ends without judging it, or ""; the
    limit the run broke; its answer; its figures)."""
    ctx, here, kind = a.ctx, a.here, a.order.kind
    review = kind in work_orders.READ_ONLY
    a.head = handoff.git_head(ctx.repo)
    a.before = box.fresh_copy(ctx.repo, here.copy)
    diff = order_commit.diff(ctx.repo, a.m, a.order) if review else ""
    earlier = "\n\n".join(filter(None, (a.item["note"], work_orders.quoted(_words(ctx, a.m, a.item["id"])))))
    rules = ratchets.order_lines(ctx.repo, a.m)
    faulty = proof_repair.may_correct(a)
    extra = proof_work.first_run(a) + [proof_repair.section(faulty)] * bool(faulty)
    extra += returned_orders.section(ctx, a.m, a.item)
    extra += kept_files.restore(a)
    prompt = work_orders.contractor_prompt(a.order, sorted(a.before), earlier, diff, rules, extra)
    handoff.atomic_write_text(here.prompt, prompt)
    backup = a.item["by"] == "claude"
    try:
        prefix = order_sessions.locks(ctx, here, review, backup)
    except handoff.HandoffError as exc:
        if ctx.stop():
            return _give_back(ctx, a.item), [], "", {}
        print(f"factory: {exc}", file=sys.stderr)
        return _unlocked(ctx, a.item), [], "", {}
    if ctx.stop():
        return _give_back(ctx, a.item), [], "", {}
    supervisor = hold.supervised(here.root / hold.STOP_FLAG)
    if backup:
        return _stand_in(a, prompt, supervisor)
    argv = [*supervisor, *prefix, *order_sessions.vibe_command(ctx, here, a.program, kind)]
    ended, reasons, answer, figures = order_sessions.vibe_session(ctx, a.m, a.item, argv, here)
    return _give_back(ctx, a.item, ended) if ended else "", reasons, answer, figures


def _stand_in(a: Attempt, prompt: str, supervisor: List[str]) -> Tuple[str, List[str], str, dict]:
    """The Claude Code session in Vibe's place, with what `_work` returns."""
    ctx = a.ctx
    ok, answer, figures = order_sessions.claude_session(ctx, a.here, prompt, a.order.kind, a.program, supervisor)
    if ctx.stop():
        return _give_back(ctx, a.item), [], "", {}
    if not ok:  # its error text is its own words
        return _finish(ctx, a.m, a.item, [BACKUP_FAILED], a.started, figures, answer, final=True), [], "", {}
    return "", [], answer, figures


def _land(a: Attempt, changes: box.Changes, reasons: List[str],
          detail: List[str]) -> Optional[Tuple[List[str], List[str], bool]]:
    """Prove and commit what passed the judging; a review has neither. (Why the attempt fails, in detail, whether to ask
    nobody again), or None when a pause or a signal cut it."""
    ctx, item = a.ctx, a.item
    write = a.order.kind not in work_orders.READ_ONLY
    if write and not reasons:
        reasons, detail = _prove(ctx, a.order, a.here, changes)
        if ctx.stop():
            return None
    ctx.guard()
    if reasons or not write:
        return reasons, detail, False
    subject, trailer = f"{a.m['id']}: {a.order.title}", f"Factory-Order: {order_sessions.marker(a.m, item['id'])}"
    item["commit"], reasons, detail, final = order_commit.commit(a, changes, subject, trailer)
    return None if reasons and ctx.stop() else (reasons, detail, final)


def _repair(a: Attempt, changes: box.Changes, problems: List[str], answer: str) -> Tuple[str, List[str]]:
    """A test that the worker says is wrong leaves `changes` and is settled on its own, when what it wrote could be
    collected whole: (how that went, "" when there was nothing to settle; why it was refused)."""
    draft = None if problems else proof_repair.take(a, answer, changes)
    if draft is None:
        return "", []
    outcome, why = proof_repair.settle(a, draft)
    return outcome, [why] if outcome == proof_repair.REFUSED else []


def _keep(a: Attempt, changes: box.Changes, reasons: List[str]) -> None:
    """A try that failed only its proof leaves its files for the next one."""
    if reasons in REPAIRABLE:
        kept_files.save(a, changes)


def _deliver(a: Attempt, before: Dict[str, str], reasons: List[str], answer: str, figures: dict) -> str:
    """Judge what the worker did, prove it, commit it and record the attempt."""
    ctx, m, item = a.ctx, a.m, a.item
    review = a.order.kind in work_orders.READ_ONLY
    changes, problems = ({}, []) if reasons else _collect(a, before)
    repair, refusal = _repair(a, changes, problems, answer)
    if repair == proof_repair.INTERRUPTED:
        return _give_back(ctx, item)
    blocked = "" if review or repair else work_orders.cannot_do(answer)
    if blocked:  # another attempt would end the same, and a proof that passes would not answer the reason
        return _finish(ctx, m, item, [IMPOSSIBLE], a.started, figures, blocked, final=True)
    detail: List[str] = []
    if not reasons:
        reasons, detail = _judge(a, changes, problems, answer)
    landed = _land(a, changes, reasons, detail)
    if landed is None:
        return _give_back(ctx, item)
    reasons, detail, final = landed
    detail = refusal + detail
    words = _to_tell(answer, detail, review) if reasons else answer.strip() if review else proof_work.break_code(a, changes)
    _keep(a, changes, reasons)
    return _finish(ctx, m, item, reasons, a.started, figures, words, final=final)


def _run_order(ctx: Ctx, m: dict, item: dict, order: work_orders.Order, here: box.Box, program: str) -> str:
    a = Attempt(ctx, m, item, order, here, program, time.time())
    ended, reasons, answer, figures = _work(a)
    return ended or _deliver(a, a.before, reasons, answer, figures)


def _attempt(ctx: Ctx, m: dict, item: dict, order: work_orders.Order, by: str, program: str) -> str:
    box.wipe_reading(ctx.repo)  # it holds hidden checks: while it cannot be removed, nobody is started
    model, effort, _ = order_sessions.worker(ctx, by, order.kind)
    shared, own = box.box_for(ctx.repo), secrets.token_hex(4)
    # Folders of its own: what an earlier attempt left running can write none of them.
    here = dataclasses.replace(shared, copy=shared.copy / own, out=shared.out / own, proof=shared.proof / own)
    item.update(status="running", attempts=item["attempts"] + 1, by=by, applying={})
    order_sessions.save(ctx)
    ctx.running(f"{work_orders.WORKERS[by]} is working on order {item['id']} of {m['id']}", {
        "key": f"{m['id']}:order:{m['round']}", "kind": "order", "ticket": m["id"], "role": "contractor",
        "model": model, "effort": effort, "attempt": item["attempts"], "started": time.time(),
    })
    box.clean(shared)
    try:
        with hold.flagged(ctx.stop, shared.root / hold.STOP_FLAG):
            return _run_order(ctx, m, item, order, here, os.path.abspath(program))
    except (handoff.HandoffError, OSError, ValueError, subprocess.SubprocessError):
        if not ctx.stop() or item["applying"] or item["status"] != "running":
            raise
        return _give_back(ctx, item)  # the pause or signal is what broke it: a command of ours was killed
    finally:
        box.clean(shared)


def _hindrance(ctx: Ctx, m: dict, item: dict, order: Optional[work_orders.Order]) -> Tuple[str, str]:
    """(status, note) of an order that cannot start, or ("", ""). `order` is None when its file is not as it was."""
    if order is None:
        return "refused", "the order file changed after the batch was opened"
    why = order_rules.sensitive(order, order_rules.read_labels(ctx.repo).get(order.id, ""))
    if why:  # before anyone starts
        return "returned", why
    if box.dirty(ctx.repo):
        return "returned", work_orders.NOT_CLEAN
    if proof_work.unwritten(ctx, m, order):
        return "returned", UNWRITTEN
    # Only the files the order names exactly: under a folder/** what is really changed is looked at before the write.
    kept = box.unwritable(ctx.repo, order.allow)
    if kept:
        return "returned", f"{len(kept)} {order_commit.UNLIKE}, so the order was not run"
    return "", ""


def _assigned(ctx: Ctx, m: dict, item: dict, order: work_orders.Order, decision: dict, vibe: str) -> str:
    """Start whom staffing named, or give the order back."""
    if decision["who"] == "claude":
        claude = ctx.claude_bin()
        if not claude:
            return _settle(ctx, item, "returned", BACKUP_MISSING)
        return _attempt(ctx, m, item, order, "claude", claude)
    if decision["who"] != "vibe":
        return _settle(ctx, item, "returned", " ".join(filter(None, (decision["reason"], item["note"]))))
    if not vibe:
        return "order"  # what held Vibe back was cleared meanwhile: the next look finds the program missing again
    return _attempt(ctx, m, item, order, "vibe", vibe)


def _order(ctx: Ctx, m: dict, item: dict) -> object:
    """Who does the next waiting order, and its attempt when that is Vibe or Claude Code."""
    returned_orders.recover(ctx, m)
    orders, _ = work_orders.read_orders(ctx.repo)
    order = next((o for o in orders if o.id == item["id"] and o.sha256 == item["sha256"]), None)
    status, note = _hindrance(ctx, m, item, order)
    if status:
        return _settle(ctx, item, status, note)
    split = returned_orders.before_first_try(ctx, m, item, order)
    if split:
        return split
    authors = order_commit.authors(ctx.repo, m, order) if order.kind in work_orders.READ_ONLY else []
    vibe = order_sessions.program(ctx)
    kind = staffing.CLAUDE_STEP if item.get("builder") == "claude" else order.kind  # handed over: no row for its kind
    decision = ctx.staff({"kind": kind, "attempts": item["attempts"], "authors": authors,
                          "critical": order_rules.kept_from_backup(ctx.policy, order)})
    if not isinstance(decision, dict) or decision["who"] == "hold":
        return decision
    return _assigned(ctx, m, item, order, decision, vibe)


def _resume(ctx: Ctx, m: dict, item: dict) -> str:
    """An order still `running` was cut off by a crash: its commit counts, else the attempt does."""
    proof_repair.resume(ctx, m, item)
    item["commit"] = order_commit.recover(ctx, m, item)
    box.clean(box.box_for(ctx.repo))
    return _finish(ctx, m, item, [] if item["commit"] else ["the last attempt was cut short"], time.time())


def step(ctx: Ctx, m: dict) -> object:
    """One step of a milestone in `orders-ready`: "order" (not counted as a step), "continue", "interrupted",
    "needs-user", or the decision of a hold."""
    record = m.get("orders")
    if not record or record.get("round") != m["round"] or record.get("closed"):
        if has_orders(ctx.repo, m):
            return _open(ctx, m)
        ctx.store.mark_state("delivered")  # as after any other Engineering session
        return "continue"
    for item in record["items"]:
        _report(ctx, m, item)
    try:
        for status, handle in (("running", _resume), ("waiting", _order)):
            item = next((i for i in record["items"] if i["status"] == status), None)
            if item is not None:
                return handle(ctx, m, item)
    except Stuck as exc:
        ctx.needs_user(str(exc))
        return "needs-user"
    return _close(ctx, m)
