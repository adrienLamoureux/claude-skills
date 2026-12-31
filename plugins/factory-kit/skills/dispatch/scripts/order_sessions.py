"""Who works on a work order and how one session goes: Vibe under its lock, or Claude Code standing in for it.

Also what a step is lent (`Ctx`) and what one attempt works with (`Attempt`). What happens next is contractor.py's.

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import capacity
import contractor_box as box
import handoff
import less_agy
import staffing
import work_orders

SESSION_MARGIN_S = 120  # over Vibe's own --time-limit
BACKUP_MODEL, BACKUP_EFFORT = "sonnet", "medium"  # of the Claude Code session that stands in for Vibe
EXPORT_LIMIT = 4 << 20
# Vibe's ways of stopping that are limits of ours, and the `contractor` setting of each.
OUR_LIMITS = {"turn_limit": "max_turns", "token_limit": "max_tokens", "deadline": "time_limit_s",
              "time limit": "time_limit_s"}
TIMED_OUT = "stopped after its time limit of"  # how dispatcher.py words a session that it stopped
SETTINGS_AT = f"~/.factory-kit/{staffing.STAFFING_FILE}"
VIBE_ENV = {
    "VIBE_ENABLE_TELEMETRY": "false", "VIBE_OUTSIDE_WORKDIR": "deny", "VIBE_ENABLE_SUBAGENTS": "false",
    "VIBE_ENABLE_CONNECTORS": "false", "VIBE_ENABLE_UPDATE_CHECKS": "false", "VIBE_ENABLE_MCP": "false",
    "VIBE_ENABLE_BACKGROUND_PROCESSES": "false",
}
MISSING_REASON = "The vibe program was not found."
CRITICAL_WORK = """## Critical work
One more key is allowed: `"critical": true` or `"critical": false`, in every order that changes files. Critical = \
sign-in, personal data, money, data that cannot be restored, a root cause nobody found. Only an order that says `false` \
goes to Claude Code after the contractor failed; any other comes back to you.

"""  # in contractor.md only while `claude_orders` is on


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
    claude: Callable[..., Tuple[bool, str, dict]]  # (bin, prompt, cwd, seconds, write, prefix, who)
    left: Optional[Tuple[int, int]] = None  # (tokens, seconds) a try's second session may still use; None: its first


@dataclass
class Attempt:
    """One attempt of one order."""
    ctx: Ctx
    m: dict
    item: dict
    order: work_orders.Order
    here: box.Box  # folders of its own
    program: str
    started: float
    head: str = ""  # HEAD the work must still stand on
    before: Dict[str, str] = field(default_factory=dict)  # {path: sha256} of the copy the worker was given


# ---- Who works -----------------------------------------------------------------------------------


def marker(m: dict, oid: str) -> str:
    return f"{m['id']}/r{m['round']}/b{m['orders']['batch']}/{oid}"


def side_file(ctx: Ctx, m: dict, oid: str, kind: str) -> Path:
    """Where an order's `words`, `advice`, kept files and not yet told `report` wait: outside the record, of which
    Engineering reads a copy, and outside every folder a run may write."""
    return box.box_for(ctx.repo).root / f"{kind}-{marker(m, oid).replace('/', '-')}"


def save(ctx: Ctx) -> None:
    ctx.guard()
    ctx.store.save()


def refuse(notify: Callable[[str, str], None], kind: str, reason: str) -> None:
    """Vibe cannot be asked: remembered for every product, never an attempt or a failure. A missing program is looked
    for again every few minutes, so it is told only when it is new: not the same as what was remembered before."""
    strikes = capacity.vibe_refused(kind, reason, time.time())["strikes"]
    if kind != "missing" or strikes == 1:
        notify("contractor-unavailable", reason)


def absent(vibe_bin: Callable[[], str]) -> str:
    """Why Vibe cannot even be started: "missing", "signin" or ""."""
    return "missing" if not vibe_bin() else "signin" if capacity.vibe_signed_in_at() is None else ""


def absent_reason(kind: str) -> str:
    return MISSING_REASON if kind == "missing" else capacity.REASONS[kind]


def worker(ctx: Ctx, by: str, kind: str) -> Tuple[str, str, str]:
    """(model, effort, the name in the commit trailer) of who is working."""
    if by == "claude":
        return BACKUP_MODEL, BACKUP_EFFORT, f"Claude Code ({BACKUP_MODEL})"
    cfg = ctx.policy["contractor"]
    return cfg["model"], staffing.order_thinking(cfg, kind), f"Vibe ({cfg['model']})"


# ---- Stops at our own limits ---------------------------------------------------------------------


def _limit_hit(ctx: Ctx, name: str, stop: str, setting: str, value: int, note: str = "") -> None:
    ctx.notify("limit-hit", f"{name}: stopped at {stop}; {setting} is {value} in {SETTINGS_AT}{note}")


def vibe_limit_hit(ctx: Ctx, name: str, kind: str, export: Optional[dict], verdict: dict) -> None:
    """A notice when Vibe stopped at a limit that the staffing file sets. A price limit, a length and a refusal are not."""
    if verdict["result"] != "limit" or ctx.stop():
        return
    outcome = str((export or {}).get("outcome"))
    why = outcome if outcome in capacity.LIMIT_OUTCOMES else "time limit"
    if why not in OUR_LIMITS:
        return
    key, cfg = OUR_LIMITS[why], ctx.policy["contractor"]
    value = staffing.order_time_limit(cfg, kind) if key == "time_limit_s" else cfg[key]
    note = " (it counts cached re-reads)" if key == "max_tokens" else ""
    _limit_hit(ctx, name, why, f"contractor.{key}", value, note)


def _running_order(ctx: Ctx) -> str:
    items = ((ctx.store.current() or {}).get("orders") or {}).get("items") or []
    return next((i["id"] for i in items if i["status"] == "running"), "a session")


# ---- Whether Vibe can be asked -------------------------------------------------------------------


def signed_out(now: float) -> bool:
    """No sign-in of Vibe for the factory, or one that Vibe refused and that was not renewed since."""
    held = capacity.gather("", "", os.environ, now)["vibe"]
    return capacity.vibe_signed_in_at() is None or bool(held and held["kind"] == "signin")


def offer(
    repo: Path, m: dict, policy: dict, vibe_bin: Callable[[], str], notify: Callable[[str, str], None],
) -> bool:
    """Write or remove contractor.md: offered only when on, a batch is left and Vibe is ready. A fix of the findings of
    a final review is AGY's own, so none is offered for it."""
    for line in policy.get("unknown", []):
        notify("unknown-setting", line)
    left = work_orders.batches_left(m)
    on = policy["contractor_on"] and left > 0 and not less_agy.to_fix(m)
    if on:
        now = time.time()
        on = capacity.gather("", "", os.environ, now)["vibe"] is None  # only what is remembered: no tool is run
        why = absent(vibe_bin) if on else ""
        if why:
            refuse(notify, why, absent_reason(why))
            on = False
    if on or os.path.lexists(handoff.handoff_dir(repo) / work_orders.CONTRACTOR_FILE):
        work_orders.write_offer(repo, on, left, CRITICAL_WORK if policy["claude_orders_on"] else "")
    return on


def standing(policy: dict, held: Optional[dict], vibe_bin: Callable[[], str]) -> dict:
    """state.json's "contractor" (C9). Ready only when an offer could be made."""
    on = policy["contractor_on"]
    why = absent(vibe_bin) if on and held is None else ""
    if why:
        held = {"kind": why, "reason": absent_reason(why), "until": time.time()}
    return {"on": on, "ready": on and held is None, **(held or {"kind": "", "reason": "", "until": None})}


def program(ctx: Ctx) -> str:
    """The vibe program, or "" when it is missing or not signed in. Looked for before anybody is staffed: it is then never
    taken for Vibe being back, which would end a hold that goes on. What Vibe last said is not replaced."""
    vibe = ctx.vibe_bin()
    why = absent(lambda: vibe)
    if why and ctx.policy["contractor_on"] and capacity.gather("", "", os.environ, time.time())["vibe"] is None:
        refuse(ctx.notify, why, absent_reason(why))
    return "" if why else vibe


# ---- The sessions --------------------------------------------------------------------------------


def locks(ctx: Ctx, here: box.Box, review: bool, backup: bool) -> List[str]:
    """Vibe's lock (Claude Code has its permission rules instead); the proof's is probed too, before any token is spent."""
    prefix = [] if backup else box.vibe_guard(here, ctx.repo, ctx.sroot, write=not review)
    if not review:
        box.proof_lock(here, ctx.repo, ctx.sroot)
    return prefix


def _may_use(ctx: Ctx, tokens: int, seconds: int) -> Tuple[int, int]:
    """(tokens, seconds) of this session: the settings', or what the first session of the try left."""
    return getattr(ctx, "left", None) or (tokens, seconds)


def vibe_command(ctx: Ctx, here: box.Box, vibe: str, kind: str) -> List[str]:
    cfg = ctx.policy["contractor"]
    tokens, seconds = _may_use(ctx, cfg["max_tokens"], staffing.order_time_limit(cfg, kind))
    argv = [
        vibe, "--prompt-file", str(here.prompt), "--workdir", str(here.copy), "--model", cfg["model"],
        "--thinking", staffing.order_thinking(cfg, kind), "--output", "text", "--output-dir", str(here.out),
        "--max-turns", str(cfg["max_turns"]), "--max-tokens", str(tokens),
        "--time-limit", str(seconds), "--approval-policy", "accept-edits",
    ]
    for tool in ("read_file",) if kind in work_orders.READ_ONLY else ("read_file", "edit", "write_file"):
        argv += ["--enabled-tools", tool]
    return argv


def read_export(out: Path) -> Optional[dict]:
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
        "t": time.time(), "slug": ctx.slug, "order": marker(m, item["id"]), "model": ctx.policy["contractor"]["model"],
        "outcome": str((export or {}).get("outcome") or f"no export (exit {proc.returncode})"),
        "code": str(error.get("code") or ""),
        "message": str(error.get("message") or ("" if export else proc.stderr[-capacity.MESSAGE_LIMIT:])),
        **figures, "duration_s": round(time.time() - started, 1),
    })


def _remember(ctx: Ctx, verdict: dict, export: Optional[dict], stderr: str) -> dict:
    """Keep what a run says about Vibe itself. The verdict, which only stderr may make one of money."""
    result = verdict["result"]
    money = result == "unavailable" and bool(capacity.MONEY_RE.search(stderr or ""))
    if money:  # Vibe can say it there only, above all when it leaves no export
        verdict = {**verdict, "kind": "money", "reason": capacity.REASONS["money"]}
    # Without an export, a run that our own stop killed says nothing about Vibe, unless it spoke of money.
    if result == "unavailable" and (money or export is not None or not ctx.stop()):
        refuse(ctx.notify, verdict["kind"], verdict["reason"])
    elif result in ("worked", "limit"):
        capacity.vibe_worked()
    return verdict


def vibe_session(
    ctx: Ctx, m: dict, item: dict, argv: List[str], here: box.Box,
) -> Tuple[str, List[str], str, dict]:
    """One Vibe run in the copy: (how the step ends without judging it, or ""; the limit it broke; its answer; its
    figures)."""
    started = time.time()
    # No MISTRAL_* key from here. Vibe still uses one stored in the factory's Vibe home, so how a run is billed depends
    # on how it was signed in there: with the Mistral plan, not with an API key.
    env = {**handoff.strip_env(os.environ), **VIBE_ENV, "VIBE_HOME": str(capacity.vibe_home()), "VIBE_TOKEN_STORE": "file"}
    _, seconds = _may_use(ctx, 0, staffing.order_time_limit(ctx.policy["contractor"], item["kind"]))
    proc = ctx.run(argv, here.copy, env, seconds + SESSION_MARGIN_S)
    export = read_export(here.out)
    verdict = capacity.classify_vibe(export, proc.returncode)
    figures = capacity.vibe_figures(export)
    _log_run(ctx, m, item, proc, export, figures, started)
    vibe_limit_hit(ctx, item["id"], item["kind"], export, verdict)
    verdict = _remember(ctx, verdict, export, proc.stderr)
    result = verdict["result"]
    # "stopped" without our stop is counted by --max-steps, so it cannot repeat for ever.
    end = "interrupted" if ctx.stop() else {"unavailable": "order", "stopped": "continue"}.get(result, "")
    return end, [verdict["reason"]] if result == "limit" else [], proc.stdout, figures


def claude_session(ctx: Ctx, here: box.Box, prompt: str, kind: str, claude: str,
                   supervisor: List[str], oid: str = "") -> Tuple[bool, str, dict]:
    """One Claude Code session in the copy: (it ended well, what it said, its figures). Vibe is not touched."""
    write = [] if kind in work_orders.READ_ONLY else [f"{here.copy}/**"]
    setting = staffing.claude_time_limit(ctx.policy, kind)
    _, seconds = _may_use(ctx, 0, setting)
    # A NUL cannot be passed as an argument, and git shows one that comes late in a file as text.
    ok, text, figures = ctx.claude(claude, prompt.replace("\0", ""), here.copy, seconds + SESSION_MARGIN_S, write,
                                   supervisor)
    if not ok and text.startswith(TIMED_OUT) and not ctx.stop():
        _limit_hit(ctx, oid or _running_order(ctx), "its time limit", "claude_code.time_limit_s", setting)
    return ok, text, figures
