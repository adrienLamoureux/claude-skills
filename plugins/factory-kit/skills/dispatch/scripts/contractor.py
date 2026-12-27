"""Run Engineering's work orders with the contractor, and hand back.

The worker is Vibe, or Claude Code as its last backup (row O7 of staffing.py): the same folders, rules, proof, marked
text and stops. They differ in the session and in what holds it: Seatbelt for Vibe, permission rules for Claude Code.

One `step` opens a batch, or makes one attempt of one order, or closes the batch. The record is saved before each
effect, so that a crashed attempt is found again: its commit counts, its half-written files are undone.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import capacity
import contractor_box as box
import handoff
import hold
import ratchets
import staffing
import work_orders

SESSION_MARGIN_S = 120  # over Vibe's own --time-limit
BACKUP_MODEL, BACKUP_EFFORT = "sonnet", "medium"  # of the Claude Code session that stands in for Vibe
BACKUP_FAILED = "the Claude Code session failed"
BACKUP_UNLOCKED = "The proof's lock could not be proven on this machine, so Claude Code was not started."
BACKUP_MISSING = "The claude program was not found, so Claude Code was not started."
EXPORT_LIMIT = 4 << 20
VIBE_ENV = {
    "VIBE_ENABLE_TELEMETRY": "false", "VIBE_OUTSIDE_WORKDIR": "deny", "VIBE_ENABLE_SUBAGENTS": "false",
    "VIBE_ENABLE_CONNECTORS": "false", "VIBE_ENABLE_UPDATE_CHECKS": "false", "VIBE_ENABLE_MCP": "false",
    "VIBE_ENABLE_BACKGROUND_PROCESSES": "false",
}
# Only these fixed words, a count or an exit code reach a note, the logs or an unmarked prompt. What the contractor
# wrote, printed or named goes under work_orders.WORDS_HEADING.
UNLIKE = "file(s) on disk are not byte for byte what git has committed"
CHANGED = "the repository changed while the contractor worked, so nothing was written"
IMPOSSIBLE = "the contractor says the order cannot be done as written, so nothing of it was kept"
MAX_ANSWER = 2000  # characters of its answer kept next to why a build, test or fix failed
NO_BATCH = "No batch of work orders is left in this round."
MISSING_REASON = "The vibe program was not found."
GUARD_REASON = "Vibe's lock could not be proven on this machine, so Vibe was not started."


@dataclass
class Ctx:
    """What the dispatcher lends to a step."""
    repo: Path
    slug: str
    store: handoff.MilestoneStore
    sroot: Path
    policy: dict
    vibe_bin: Callable[[], str]  # "" when there is none
    run: Callable[..., subprocess.CompletedProcess]  # (argv, cwd, env, timeout_s)
    staff: Callable[[dict], object]  # order facts -> "interrupted" or a decision; it writes a hold itself
    running: Callable[[str, dict], None]
    tell: Callable[[dict, Optional[list]], None]  # a runs.jsonl line and its notice, once however often asked
    notify: Callable[[str, str], None]
    needs_user: Callable[[str], None]
    guard: Callable[[], None]  # raises when the repo or the record was replaced
    stop: Callable[[], bool]  # a pause or a signal
    claude_bin: Callable[[], str]  # "" when there is none
    claude: Callable[..., Tuple[bool, str, dict]]  # (bin, prompt, cwd, timeout_s, write, prefix) -> ok, text, figures


class Stuck(Exception):
    """An interrupted order cannot be undone without destroying somebody's edit."""


# ---- Small helpers -------------------------------------------------------------------------------


def _marker(m: dict, oid: str) -> str:
    return f"{m['id']}/r{m['round']}/b{m['orders']['batch']}/{oid}"


def _side_file(ctx: Ctx, m: dict, oid: str, kind: str) -> Path:
    """Where an attempt's `words` and its not yet told `report` wait: outside the record, of which Engineering reads a
    copy, and outside every folder a run may write."""
    return box.box_for(ctx.repo).root / f"{kind}-{_marker(m, oid).replace('/', '-')}"


def _words(ctx: Ctx, m: dict, oid: str) -> str:
    return (handoff.read_own(_side_file(ctx, m, oid, "words")) or b"").decode("utf-8", "replace")


def _save(ctx: Ctx) -> None:
    ctx.guard()
    ctx.store.save()


def _refuse(notify: Callable[[str, str], None], kind: str, reason: str) -> None:
    """Vibe cannot be asked: remembered for every product, never an attempt or a failure. A missing program is looked
    for again every few minutes, so it is told only when it is new: not the same as what was remembered before."""
    strikes = capacity.vibe_refused(kind, reason, time.time())["strikes"]
    if kind != "missing" or strikes == 1:
        notify("contractor-unavailable", reason)


def _absent(vibe_bin: Callable[[], str]) -> str:
    """Why Vibe cannot even be started: "missing", "signin" or ""."""
    return "missing" if not vibe_bin() else "signin" if capacity.vibe_signed_in_at() is None else ""


def signed_out(now: float) -> bool:
    """No sign-in of Vibe for the factory, or one that Vibe refused and that was not renewed since."""
    held = capacity.gather("", "", os.environ, now)["vibe"]
    return capacity.vibe_signed_in_at() is None or bool(held and held["kind"] == "signin")


def _absent_reason(kind: str) -> str:
    return MISSING_REASON if kind == "missing" else capacity.REASONS[kind]


def _give_back(ctx: Ctx, item: dict, outcome: str = "interrupted") -> str:
    item.update(status="waiting", attempts=item["attempts"] - 1, by="", applying={})
    _save(ctx)
    return outcome


def _settle(ctx: Ctx, item: dict, status: str, note: str) -> str:
    """An order that ends without an attempt."""
    item.update(status=status, note=note[:work_orders.MAX_NOTE], applying={})
    _save(ctx)
    ctx.notify("order-returned", f"{item['id']}: {status}, {item['note']}")
    return "order"


def _worker(ctx: Ctx, by: str, kind: str) -> Tuple[str, str, str]:
    """(model, effort, the name in the commit trailer) of who is working."""
    if by == "claude":
        return BACKUP_MODEL, BACKUP_EFFORT, f"Claude Code ({BACKUP_MODEL})"
    cfg = ctx.policy["contractor"]
    return cfg["model"], staffing.order_thinking(cfg, kind), f"Vibe ({cfg['model']})"


def _finish(ctx: Ctx, m: dict, item: dict, reasons: List[str], started: float,
            figures: Optional[dict] = None, words: str = "", *, final: bool = False) -> str:
    """Record a finished attempt: done, or failed and then asked again or returned."""
    note = "; ".join(reasons)
    last = final or item["attempts"] >= work_orders.MAX_ATTEMPTS
    status = "done" if not reasons else "returned" if last else "waiting"
    item.update(status=status, note=note, applying={})
    kept = work_orders.MAX_DESIGN if item["kind"] in work_orders.READ_ONLY else work_orders.MAX_WORDS
    handoff.atomic_write_text(_side_file(ctx, m, item["id"], "words"),
                              words[:kept].encode("utf-8", "replace").decode("utf-8"))
    model, effort, _ = _worker(ctx, item["by"], item["kind"])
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
    handoff.atomic_write_json(_side_file(ctx, m, item["id"], "report"), {"run": run, "notice": notice})
    _save(ctx)
    _report(ctx, m, item)
    return "order"


def _report(ctx: Ctx, m: dict, item: dict) -> None:
    """Tell what the record already says of an attempt; a kill can have come between the two."""
    path = _side_file(ctx, m, item["id"], "report")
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


def offer(
    repo: Path, m: dict, policy: dict, vibe_bin: Callable[[], str], notify: Callable[[str, str], None],
) -> bool:
    """Write or remove contractor.md: offered only when on, a batch is left and Vibe is ready."""
    left = work_orders.batches_left(m)
    on = policy["contractor_on"] and left > 0
    if on:
        now = time.time()
        on = capacity.gather("", "", os.environ, now)["vibe"] is None  # only what is remembered: no tool is run
        absent = _absent(vibe_bin) if on else ""
        if absent:
            _refuse(notify, absent, _absent_reason(absent))
            on = False
    if on or os.path.lexists(handoff.handoff_dir(repo) / work_orders.CONTRACTOR_FILE):
        work_orders.write_offer(repo, on, left)
    return on


def standing(policy: dict, held: Optional[dict], vibe_bin: Callable[[], str]) -> dict:
    """state.json's "contractor" (C9). Ready only when an offer could be made."""
    on = policy["contractor_on"]
    absent = _absent(vibe_bin) if on and held is None else ""
    if absent:
        held = {"kind": absent, "reason": _absent_reason(absent), "until": time.time()}
    return {"on": on, "ready": on and held is None, **(held or {"kind": "", "reason": "", "until": None})}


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
    if any(o.kind == "design" for o in orders):  # also when a dirty tree refuses the batch
        work_orders.drop_design(ctx.repo)
    if box.dirty(ctx.repo):
        orders, refused = [], dict.fromkeys([o.id for o in orders] + list(refused), work_orders.NOT_CLEAN)
    work_orders.open_batch(m, orders, refused, handoff.git_head(ctx.repo))
    for item in m["orders"]["items"]:  # a restarted round reuses the names: nothing old may pass for this batch's
        for kind in ("words", "report"):
            _side_file(ctx, m, item["id"], kind).unlink(missing_ok=True)
    _save(ctx)
    for item in m["orders"]["items"]:
        if item["status"] == "refused":
            ctx.notify("order-returned", f"{item['id']}: refused, {item['note'][:160]}")
    return "order"


def _design_file(ctx: Ctx, m: dict, words: Dict[str, str]) -> None:
    for item in m["orders"]["items"]:
        if item["kind"] == "design" and item["status"] == "done":
            model, effort, _ = _worker(ctx, item["by"], item["kind"])
            by = f"{work_orders.WORKERS[item['by']]} ({model}, {effort})"
            work_orders.write_design(ctx.repo, m, item, words[item["id"]], by)


def _close(ctx: Ctx, m: dict) -> str:
    words = {i["id"]: _words(ctx, m, i["id"]) for i in m["orders"]["items"]}
    _design_file(ctx, m, words)  # before the results that name it
    work_orders.write_results(ctx.repo, m, words)
    work_orders.close_batch(ctx.repo, m)
    m["orders"]["closed"] = True  # tells this batch from one Engineering asks for next
    ctx.guard()
    ctx.store.mark_state("orders-done")
    return "continue"


# ---- One attempt ---------------------------------------------------------------------------------


def _authors(repo: Path, m: dict, order: work_orders.Order) -> List[str]:
    """Which contractors wrote the files under review: the trailers of this milestone's order commits. Not only those
    since the baseline, which a clarification replaces. Each file is also followed back through its renames; when git
    cannot say who wrote one, Vibe counts as its author."""
    log = ("log", "--no-show-signature", "--format=%B%x00")
    try:
        found = box.git_text(repo, *log, "HEAD", "--", *order.read)  # keeps what --follow leaves out at a merge
        followed = [box.git_text(repo, *log, "--follow", "HEAD", "--", path) for path in order.read]
    except handoff.HandoffError:
        return ["vibe"]
    if not all(followed):
        return ["vibe"]
    bodies = "\0".join([found, *followed]).split("\0")
    names = [line.partition(": ")[2] for body in bodies if f"\nFactory-Order: {m['id']}/" in body
             for line in body.splitlines() if line.startswith("Factory-Contractor: ")]
    return sorted({"claude" if name.startswith("Claude Code") else "vibe" for name in names})


def _diff(repo: Path, m: dict, order: work_orders.Order) -> str:
    base = (m.get("baseline") or {}).get("head")
    # An index that does not exist: from a real one git may take a file on disk for the blob it believes it equals.
    env = {**os.environ, "GIT_INDEX_FILE": str(box.box_for(repo).root / "no-index")}
    return box.git_text(repo, "diff", "--no-ext-diff", "--no-textconv", base, "HEAD", "--", *order.read, env=env) if base else ""


def _locks(ctx: Ctx, here: box.Box, review: bool, backup: bool) -> List[str]:
    """Vibe's lock (Claude Code has its permission rules instead); the proof's is probed too, before any token is spent."""
    prefix = [] if backup else box.vibe_guard(here, ctx.repo, ctx.sroot, write=not review)
    if not review:
        box.proof_lock(here, ctx.repo, ctx.sroot)
    return prefix


def _command(ctx: Ctx, here: box.Box, vibe: str, kind: str) -> List[str]:
    cfg = ctx.policy["contractor"]
    argv = [
        vibe, "--prompt-file", str(here.prompt), "--workdir", str(here.copy), "--model", cfg["model"],
        "--thinking", staffing.order_thinking(cfg, kind), "--output", "text", "--output-dir", str(here.out),
        "--max-turns", str(cfg["max_turns"]), "--max-tokens", str(cfg["max_tokens"]),
        "--time-limit", str(staffing.order_time_limit(cfg, kind)), "--approval-policy", "accept-edits",
    ]
    for tool in ("read_file",) if kind in work_orders.READ_ONLY else ("read_file", "edit", "write_file"):
        argv += ["--enabled-tools", tool]
    return argv


def _read_export(out: Path) -> Optional[dict]:
    raw = handoff.read_own(out / "export.json", limit=EXPORT_LIMIT)
    try:
        data = json.loads(raw.decode("utf-8", "replace")) if raw is not None else None
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _log_run(ctx: Ctx, m: dict, item: dict, proc: subprocess.CompletedProcess, export: Optional[dict],
             figures: dict, started: float) -> None:
    error = (export or {}).get("error")
    error = error if isinstance(error, dict) else {}
    capacity.log_vibe({
        "t": time.time(), "slug": ctx.slug, "order": _marker(m, item["id"]), "model": ctx.policy["contractor"]["model"],
        "outcome": str((export or {}).get("outcome") or f"no export (exit {proc.returncode})"),
        "code": str(error.get("code") or ""),
        "message": str(error.get("message") or ("" if export else proc.stderr[-capacity.MESSAGE_LIMIT:])),
        **figures, "duration_s": round(time.time() - started, 1),
    })


def _code_rules(ctx: Ctx, m: dict, order: work_orders.Order, changes: box.Changes) -> Tuple[List[str], List[str]]:
    """(why in our words, the findings) of the code rules; an order that answers with text is not judged."""
    found = [] if order.kind in work_orders.READ_ONLY else ratchets.check_changes(ctx.repo, m, changes)
    return [f"{len(found)} code rule(s) were broken"] * bool(found), found


def _judge(ctx: Ctx, m: dict, order: work_orders.Order, here: box.Box, before: Dict[str, str],
           answer: str) -> Tuple[box.Changes, List[str], List[str]]:
    """(changes, why the attempt fails in our words, the same in detail). The detail names what the contractor chose."""
    review = order.kind in work_orders.READ_ONLY
    try:
        changes, problems = box.collect(here.copy, before)
        tracked = {p for p in box.git_text(ctx.repo, "ls-files", "-z").split("\0") if p}
        baseline = set((m.get("baseline") or {}).get("files") or {})
        problems += work_orders.check_changes(order, changes, baseline_tests=baseline, tracked=tracked)
        if not review:  # raises also for a path that goes through a linked folder
            problems += [f"ignored by git: {path}" for path in box.ignored(ctx.repo, sorted(changes))]
            problems += [f"a file git does not track is already there: {path}"
                         for path in box.taken(ctx.repo, changes)]
        broken, found = _code_rules(ctx, m, order, changes)
    except (handoff.HandoffError, ratchets.RulesError, OSError, ValueError) as exc:
        return {}, ["what the contractor wrote could not be checked"], [str(exc)]
    reasons = [f"{len(problems)} rule(s) of the work order were broken"] if problems else []
    if review and not answer.strip():
        reasons.append(f"the {order.kind} returned no text")
    return changes, reasons + broken, problems + found


def _prove(ctx: Ctx, order: work_orders.Order, here: box.Box, changes: box.Changes) -> Tuple[List[str], List[str]]:
    """(why in our words, what was printed): both empty when the proof passes."""
    try:
        ok, lines = box.prove(here, ctx.repo, ctx.sroot, changes, order.proof)
    except (handoff.HandoffError, OSError) as exc:
        return ["the proof could not be run"], [str(exc)]
    return ([], []) if ok else (["the proof failed"], lines)


def _recover(ctx: Ctx, m: dict, item: dict) -> str:
    try:
        return box.recover(ctx.repo, _marker(m, item["id"]), m["orders"]["head"], item["applying"])
    except handoff.HandoffError as exc:  # `applying` stays recorded, so the next run looks again
        raise Stuck(f"order {item['id']}: an interrupted write was not undone, because a file was changed by someone "
                    f"else or git failed; compare the {len(item['applying'])} path(s) under `applying` in "
                    ".factory/record.json with git status") from exc


def _apply(ctx: Ctx, m: dict, item: dict, order: work_orders.Order, changes: box.Changes,
           head: str) -> Tuple[List[str], List[str], bool]:
    """Commit the proven files; (why they were not in our words, in detail, whether to ask nobody again)."""
    if handoff.git_head(ctx.repo) != head or box.dirty(ctx.repo) or box.taken(ctx.repo, changes):
        return [CHANGED], [], False  # looked at again: the proof can take minutes
    kept = box.unwritable(ctx.repo, changes)
    if kept:  # another attempt would find them the same
        return [f"{len(kept)} {UNLIKE}, so nothing was written"], kept, True
    item["applying"] = {path: hashlib.sha256(data).hexdigest() for path, (data, _) in changes.items()}
    _save(ctx)
    trailers = [f"Factory-Order: {_marker(m, item['id'])}", f"Factory-Contractor: {_worker(ctx, item['by'], order.kind)[2]}"]
    try:
        item["commit"] = box.apply_and_commit(ctx.repo, changes, f"{m['id']}: {order.title}", trailers)
    except (handoff.HandoffError, OSError) as exc:
        if isinstance(exc, box.WriteStopped):  # what was not written is not ours to undo, whatever is there
            for path in exc.unwritten:
                del item["applying"][path]
            _save(ctx)
        item["commit"] = _recover(ctx, m, item)
        item["applying"] = {}
        if not item["commit"]:
            return ["the files could not be committed"], [str(exc)], False
    return [], [], False


def _session(
    ctx: Ctx, m: dict, item: dict, argv: List[str], here: box.Box,
) -> Tuple[str, List[str], str, dict]:
    """One Vibe run in the copy: (how the step ends without judging it, or ""; the limit it broke; its answer; its
    figures)."""
    started = time.time()
    # No MISTRAL_* key from here. Vibe still uses one stored in the factory's Vibe home, so how a run is billed depends
    # on how it was signed in there: with the Mistral plan, not with an API key.
    env = {**handoff.strip_env(os.environ), **VIBE_ENV, "VIBE_HOME": str(capacity.vibe_home()), "VIBE_TOKEN_STORE": "file"}
    limit = staffing.order_time_limit(ctx.policy["contractor"], item["kind"]) + SESSION_MARGIN_S
    proc = ctx.run(argv, here.copy, env, limit)
    export = _read_export(here.out)
    verdict = capacity.classify_vibe(export, proc.returncode)
    figures = capacity.vibe_figures(export)
    _log_run(ctx, m, item, proc, export, figures, started)
    result = verdict["result"]
    money = result == "unavailable" and bool(capacity.MONEY_RE.search(proc.stderr or ""))
    if money:  # Vibe can say it there only, above all when it leaves no export
        verdict = {**verdict, "kind": "money", "reason": capacity.REASONS["money"]}
    # Without an export, a run that our own stop killed says nothing about Vibe, unless it spoke of money.
    if result == "unavailable" and (money or export is not None or not ctx.stop()):
        _refuse(ctx.notify, verdict["kind"], verdict["reason"])
    elif result in ("worked", "limit"):
        capacity.vibe_worked()
    # "stopped" without our stop is counted by --max-steps, so it cannot repeat for ever.
    end = "interrupted" if ctx.stop() else {"unavailable": "order", "stopped": "continue"}.get(result, "")
    return end, [verdict["reason"]] if result == "limit" else [], proc.stdout, figures


def _backup_session(ctx: Ctx, here: box.Box, prompt: str, kind: str, claude: str,
                    supervisor: List[str]) -> Tuple[bool, str, dict]:
    """One Claude Code session in the copy: (it ended well, what it said, its figures). Vibe is not touched."""
    write = [] if kind in work_orders.READ_ONLY else [f"{here.copy}/**"]
    limit = staffing.order_time_limit(ctx.policy["contractor"], kind) + SESSION_MARGIN_S
    # A NUL cannot be passed as an argument, and git shows one that comes late in a file as text.
    return ctx.claude(claude, prompt.replace("\0", ""), here.copy, limit, write, supervisor)


def _unlocked(ctx: Ctx, item: dict) -> str:
    """The lock is not proven: nobody is started and the attempt is not counted."""
    if item["by"] != "claude":
        _refuse(ctx.notify, "guard", GUARD_REASON)
        return _give_back(ctx, item, "order")  # the next look finds Vibe held back
    _give_back(ctx, item)
    return _settle(ctx, item, "returned", BACKUP_UNLOCKED)


def _to_tell(answer: str, detail: List[str], review: bool) -> str:
    """What is kept of a failed attempt: what the script saw, then the end of what the worker said about its work."""
    said = "" if review else answer.strip()[-MAX_ANSWER:]
    seen = "\n".join(detail)[:work_orders.MAX_WORDS - MAX_ANSWER - 100] if said else "\n".join(detail)
    return "\n\n".join(filter(None, (seen, said and f"Its own answer:\n{said}")))


def _run_order(ctx: Ctx, m: dict, item: dict, order: work_orders.Order, here: box.Box, program: str) -> str:
    started, review = time.time(), order.kind in work_orders.READ_ONLY
    head = handoff.git_head(ctx.repo)
    changes: box.Changes = {}
    detail: List[str] = []
    before = box.fresh_copy(ctx.repo, here.copy)
    diff = _diff(ctx.repo, m, order) if review else ""
    earlier = "\n\n".join(filter(None, (item["note"], work_orders.quoted(_words(ctx, m, item["id"])))))
    prompt = work_orders.contractor_prompt(order, sorted(before), earlier, diff, ratchets.order_lines(ctx.repo, m))
    handoff.atomic_write_text(here.prompt, prompt)
    backup = item["by"] == "claude"
    try:
        prefix = _locks(ctx, here, review, backup)
    except handoff.HandoffError as exc:
        if ctx.stop():
            return _give_back(ctx, item)
        print(f"factory: {exc}", file=sys.stderr)
        return _unlocked(ctx, item)
    if ctx.stop():
        return _give_back(ctx, item)
    supervisor = hold.supervised(here.root / hold.STOP_FLAG)
    if backup:
        ok, answer, figures = _backup_session(ctx, here, prompt, order.kind, program, supervisor)
        if ctx.stop():
            return _give_back(ctx, item)
        if not ok:  # its error text is its own words
            return _finish(ctx, m, item, [BACKUP_FAILED], started, figures, answer, final=True)
        reasons = []
    else:
        argv = [*supervisor, *prefix, *_command(ctx, here, program, order.kind)]
        ended, reasons, answer, figures = _session(ctx, m, item, argv, here)
        if ended:
            return _give_back(ctx, item, ended)
    blocked = "" if review else work_orders.cannot_do(answer)
    if blocked:  # another attempt would end the same, and a proof that passes would not answer the reason
        return _finish(ctx, m, item, [IMPOSSIBLE], started, figures, blocked, final=True)
    if not reasons:
        changes, reasons, detail = _judge(ctx, m, order, here, before, answer)
    if not reasons and not review:
        reasons, detail = _prove(ctx, order, here, changes)
        if ctx.stop():
            return _give_back(ctx, item)
    ctx.guard()
    final = False
    if not reasons and not review:
        reasons, detail, final = _apply(ctx, m, item, order, changes, head)
        if reasons and ctx.stop():
            return _give_back(ctx, item)
    words = _to_tell(answer, detail, review) if reasons else answer.strip() if review else ""
    return _finish(ctx, m, item, reasons, started, figures, words, final=final)


def _attempt(ctx: Ctx, m: dict, item: dict, order: work_orders.Order, by: str, program: str) -> str:
    box.wipe_reading(ctx.repo)  # it holds hidden checks: while it cannot be removed, nobody is started
    model, effort, _ = _worker(ctx, by, order.kind)
    shared, own = box.box_for(ctx.repo), secrets.token_hex(4)
    # Folders of its own: what an earlier attempt left running can write none of them.
    here = dataclasses.replace(shared, copy=shared.copy / own, out=shared.out / own, proof=shared.proof / own)
    item.update(status="running", attempts=item["attempts"] + 1, by=by, applying={})
    _save(ctx)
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


def _program(ctx: Ctx) -> str:
    """The vibe program, or "" when it is missing or not signed in. Looked for before anybody is staffed: it is then never
    taken for Vibe being back, which would end a hold that goes on. What Vibe last said is not replaced."""
    vibe = ctx.vibe_bin()
    absent = _absent(lambda: vibe)
    if absent and ctx.policy["contractor_on"] and capacity.gather("", "", os.environ, time.time())["vibe"] is None:
        _refuse(ctx.notify, absent, _absent_reason(absent))
    return "" if absent else vibe


def _order(ctx: Ctx, m: dict, item: dict) -> object:
    """Who does the next waiting order, and its attempt when that is Vibe or Claude Code."""
    orders, _ = work_orders.read_orders(ctx.repo)
    order = next((o for o in orders if o.id == item["id"] and o.sha256 == item["sha256"]), None)
    if order is None:
        return _settle(ctx, item, "refused", "the order file changed after the batch was opened")
    if box.dirty(ctx.repo):
        return _settle(ctx, item, "returned", work_orders.NOT_CLEAN)
    # Only the files the order names exactly: under a folder/** what is really changed is looked at before the write.
    kept = box.unwritable(ctx.repo, order.allow)
    if kept:
        return _settle(ctx, item, "returned", f"{len(kept)} {UNLIKE}, so the order was not run")
    authors = _authors(ctx.repo, m, order) if order.kind in work_orders.READ_ONLY else []
    vibe = _program(ctx)
    decision = ctx.staff({"kind": order.kind, "attempts": item["attempts"], "authors": authors})
    if not isinstance(decision, dict) or decision["who"] == "hold":
        return decision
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


def _resume(ctx: Ctx, m: dict, item: dict) -> str:
    """An order still `running` was cut off by a crash: its commit counts, else the attempt does."""
    item["commit"] = _recover(ctx, m, item)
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
