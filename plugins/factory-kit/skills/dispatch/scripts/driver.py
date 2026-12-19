"""The factory driver: the ticket state machine behind the dispatcher (contract C5).

The card's state picks the next step: todo -> build -> gate -> done. A model only writes code
(builder) or judges a ticket that failed the gate twice (judge). The gate is a script, and each
passing gate is a commit in the product repo. This module holds no loop and no sleeping; the
dispatcher calls it. State lives in `<state-dir>/tickets.json`, `gates.jsonl` and `quarantine/`.
With `docs/charter.md` in the repo and no `--tickets` file, milestone mode wraps the same loop
in plan, scenarios, verify and fix steps (flow.py); it adds `milestones.json` and `verify.jsonl`.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_dispatcher.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gates  # noqa: E402
import install  # noqa: E402
from backends import StepRequest  # noqa: E402
from charter import CHARTER_PATH, CharterError, load_charter  # noqa: E402
from flow import MilestoneFlow  # noqa: E402
from identities import IDENTITIES_DIR, IdentityError, load_identity, request as identity_request  # noqa: E402
from milestones import (MAX_FIX_TICKETS, MAX_TICKETS, MAX_VERIFY_ROUNDS, Milestones,  # noqa: E402
                        MilestoneError, is_protected_path)
from scenarios import scenarios_root  # noqa: E402
from steps import LIST_STATES, ROLES, SCRIPT_KINDS, DriverError, Step, UsageError  # noqa: E402,F401
from store import Store, StoreError, parse_verdict  # noqa: E402

GATE_LINES_LOGGED = 10
GLOB_CHARS = "*?["
NOTHING_LEFT = "only protected paths changed; nothing left to commit"
SESSION_KINDS = ("plan", "scenarios", "fix")


def check_repo(repo: Path) -> Path:
    """The resolved product repo; UsageError unless it is a git toplevel apart from the one holding factory-kit."""
    repo = Path(repo).resolve()
    if gates.toplevel(repo) != repo:
        raise UsageError(f"{repo} is not a git repository toplevel")
    home = gates.toplevel(HERE)
    if home is not None and repo == home:
        raise UsageError(f"{repo} is the repository that holds factory-kit; use a separate product repo")
    return repo


class FactoryDriver:
    def __init__(self, repo: Path, state_dir: Path, *, tickets: Path | None = None,
                 identities: Path = IDENTITIES_DIR, budget_usd: float | None = None,
                 timeout_s: int | None = None, gate_timeout_s: float = 600,
                 scenarios_dir: Path | None = None, max_tickets: int = MAX_TICKETS,
                 max_fix_tickets: int = MAX_FIX_TICKETS, max_verify_rounds: int = MAX_VERIFY_ROUNDS) -> None:
        self.repo = check_repo(repo)
        self.dir = Path(state_dir)
        self.identities, self.budget_usd = Path(identities), budget_usd
        self.timeout_s, self.gate_timeout_s = timeout_s, gate_timeout_s
        self.flow: MilestoneFlow | None = None
        path = self.dir / "tickets.json"
        try:
            charter = load_charter(self.repo) if tickets is None else None
        except (CharterError, OSError) as exc:
            raise UsageError(f"{CHARTER_PATH}: {exc}") from None
        root = None
        if charter is not None:
            try:
                root = scenarios_root(self.repo, str(scenarios_dir) if scenarios_dir else None)
            except ValueError as exc:
                raise UsageError(str(exc)) from None
        try:
            if charter is not None and not path.exists():
                self._write_empty_store(path)
            if path.exists():
                self.store = Store(path)
            elif tickets is None:
                raise UsageError(f"no tickets at {path}; pass --tickets FILE to seed them")
            else:
                self.store = Store.seed(path, Path(tickets))
            if charter is not None:
                ms = Milestones.create(self.dir / "milestones.json", charter.milestones)
                self.store.add(ms.all_tickets())  # a restart after a plan commit syncs the store
                self.flow = MilestoneFlow(self, ms, root, max_tickets=max_tickets,
                                          max_fix_tickets=max_fix_tickets,
                                          max_verify_rounds=max_verify_rounds)
            self._ignored_start = self._ignored_snapshot()  # the user's own ignored files survive every discard
            self.store.reconcile(gates.done_ids(self.repo))
        except (StoreError, MilestoneError, gates.GateError, OSError) as exc:
            raise DriverError(str(exc)) from None

    def _in_flight(self) -> bool:
        """A ticket is between its build and its gate, or a session step is recorded in state.json."""
        if any(t["state"] in ("build", "gate") for t in self.store.tickets):
            return True
        try:
            st = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(st, dict) and bool(st.get("step"))

    def _ignored_snapshot(self) -> set[str]:
        """The user's ignored agent-config files, kept in `<state>/ignored-protected.json`. Taken when no
        ticket is in flight; a restart in flight reuses it, so ignored config a build wrote before the
        stop is not mistaken for the user's own."""
        saved = self.dir / "ignored-protected.json"
        if self._in_flight():
            try:
                data = json.loads(saved.read_text(encoding="utf-8"))
                if isinstance(data, list) and all(isinstance(p, str) for p in data):
                    return set(data)
            except (OSError, ValueError):
                pass  # no usable snapshot (a run from before it was saved): take one now
        found = self._ignored_protected()
        saved.parent.mkdir(parents=True, exist_ok=True)
        tmp = saved.with_name(saved.name + ".tmp")
        tmp.write_text(json.dumps(sorted(found)), encoding="utf-8")
        os.replace(tmp, saved)
        return found

    @staticmethod
    def _write_empty_store(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "tickets": []}), encoding="utf-8")
        os.replace(tmp, path)

    def require_clean(self) -> None:
        """UsageError when the tree is dirty and no ticket waits at its gate."""
        try:
            cur = self.store.current()
            dirty = gates.changed(self.repo)
        except (StoreError, gates.GateError) as exc:
            raise DriverError(str(exc)) from None
        if dirty and (cur is None or cur["state"] != "gate"):
            raise UsageError(f"{self.repo} has uncommitted changes ({', '.join(dirty[:5])}) and no ticket "
                             "is at its gate; commit or discard them")

    def next_step(self) -> Step:
        try:
            if self.flow is not None:
                step = self.flow.before_tickets()
                if step is not None:
                    return step
            t = self.store.current()
            if t is None:
                return self._idle()
            kind = LIST_STATES[t["state"]]
            if kind in ("build", "gate"):
                self._install()
            if t["state"] == "todo":
                self.store.mark(t["id"], "build")
        except (StoreError, MilestoneError) as exc:
            raise DriverError(str(exc)) from None
        return Step(f"{t['id']}:{kind}:{t['round']}", kind, ROLES[kind], t["id"])

    def before_work(self) -> bool:
        """True when the next step is a session or a verify, not a gate, the end or a stop for the
        user. Unlike next_step it changes nothing: no install, no `todo -> build`."""
        try:
            if self.flow is not None:
                step = self.flow.before_tickets()
                if step is not None:
                    return step.kind not in ("final", "needs-user")
            t = self.store.current()
            if t is None:
                return self._idle().kind not in ("final", "needs-user")
            return t["state"] != "gate"
        except (StoreError, MilestoneError) as exc:
            raise DriverError(str(exc)) from None

    def park(self, dest: Path) -> list[str]:
        """Leave the product repo ready for a stop that can last days: a ticket left in `build` goes
        back to `todo` (same round, so the same step key) and its stray ignored agent config goes,
        so the next start takes a fresh snapshot of the user's own; then any changed file is
        quarantined in dest. Returns those paths."""
        try:
            t = self.store.current()
            if t is not None and t["state"] == "build":
                self._discard_ignored(t["owns"])
                self.store.mark(t["id"], "todo")
            return self.quarantine(dest) if gates.changed(self.repo) else []
        except (StoreError, gates.GateError, OSError) as exc:
            raise DriverError(str(exc)) from None

    def _install(self) -> None:
        lines = install.install(self.repo, self.gate_timeout_s)  # no lockfile or already installed: no-op
        if lines:
            raise DriverError("; ".join(lines[:3]))

    def _idle(self) -> Step:
        blocked = self.store.blocked()
        if blocked:
            text = "; ".join(f"{t['id']} ({t['note']})" for t in blocked)
            return Step("needs-user", "needs-user", "", blocked[0]["id"], text)
        if self.flow is not None:
            return self.flow.after_tickets()
        done = sum(t["state"] == "done" for t in self.store.tickets)
        dropped = sum(t["state"] == "dropped" for t in self.store.tickets)
        return Step("final", "final", "", "", f"{done} tickets done, {dropped} dropped")

    def request(self, step: Step, backend: str) -> tuple[StepRequest, int]:
        if step.kind in SESSION_KINDS and self.flow is not None:
            return self.flow.request(step, backend)
        places, docs = ({"repo": self.repo}, None) if self.flow is None else (self.flow.places(), self.flow.docs())
        try:
            ident = load_identity(step.role, self.identities)
            req = identity_request(ident, self.store.get(step.ticket), step.kind, backend, self.repo,
                                   self.budget_usd, places=places, docs=docs)
        except (IdentityError, StoreError) as exc:
            raise DriverError(str(exc)) from None
        return req, self.timeout_s or ident.timeout_s

    def run_script(self, step: Step) -> None:
        """A free script step: the gate of a ticket or the verify of a milestone."""
        if step.kind == "verify" and self.flow is not None:
            self.flow.run_verify(step)
        else:
            self.run_gate(step)

    def run_gate(self, step: Step) -> None:
        t = self.store.get(step.ticket)
        try:
            dropped = self._discard_protected(t["owns"])
            res = gates.run_gate(self.repo, t["owns"], t["test"], t["max_lines"], self.gate_timeout_s)
            if res.ok:
                gates.discard_outside(self.repo, t["owns"])  # files the test wrote never reach the commit
                dropped = sorted({*dropped, *self._discard_protected(t["owns"])})  # nor agent config it wrote
                if dropped and not gates.changed(self.repo):  # a build that changed nothing keeps its 0.2.0 commit
                    res.ok = False
                    res.lines.append(NOTHING_LEFT)
            else:
                dropped = sorted({*dropped, *self._discard_ignored(t["owns"])})  # quarantine keeps ignored files
            if dropped:
                res.lines.insert(0, "protected paths discarded: " + ", ".join(dropped[:GATE_LINES_LOGGED])
                                 + (f" and {len(dropped) - GATE_LINES_LOGGED} more"
                                    if len(dropped) > GATE_LINES_LOGGED else ""))
            sha = gates.commit(self.repo, t["id"], t["title"]) if res.ok else ""
            if not res.ok:
                gates.quarantine(self.repo, self.dir / "quarantine" / f"{t['id']}-r{t['round']}-gate")
            self._log_gate(step, res, sha, dropped)
            if res.ok:
                self.store.gate_passed(t["id"], sha)
            else:
                self.store.gate_failed(t["id"], res.lines)
        except (gates.GateError, StoreError, OSError) as exc:
            raise DriverError(str(exc)) from None

    @staticmethod
    def _literal_owns(owns: list[str]) -> set[str]:
        """Owns entries with no glob character, lowercased (APFS ignores case): a ticket names these on purpose."""
        return {o.replace("\\", "/").lower() for o in owns if not any(c in o for c in GLOB_CHARS)}

    def _discard_protected(self, owns: list[str]) -> list[str]:
        """Before the gate checks: restore tracked and delete untracked agent-config files (any
        `.claude`/`.git` segment, `.mcp.json`, `CLAUDE.md`, `CLAUDE.local.md`, at any depth) the build
        changed, whatever the ticket owns by glob, then delete new git-ignored ones. A path the ticket
        owns literally is kept (a hand-written ticket may edit agent config it names). Returns the
        paths, sorted."""
        repo = self.repo
        named = self._literal_owns(owns)
        tracked = [p for p in gates.git(repo, "diff", "--name-only", "--no-renames", "-z", "HEAD").split("\0")
                   if p]
        untracked = [p for p in gates.git(repo, "ls-files", "--others", "--exclude-standard", "-z")
                     .split("\0") if p]
        dropped: set[str] = set()
        for path in tracked:
            if not is_protected_path(path) or path.lower() in named:
                continue
            if gates._run(repo, ("cat-file", "-e", f"HEAD:{path}")).returncode == 0:
                gates.git(repo, "checkout", "-q", "HEAD", "--", path)
            else:  # staged as new: not in HEAD
                gates.git(repo, "rm", "-q", "-f", "--cached", "--", path)
                gates._unlink(repo, path)
            dropped.add(path)
        for path in untracked:
            if is_protected_path(path) and path.lower() not in named:
                gates._unlink(repo, path)
                dropped.add(path)
        dropped.update(self._discard_ignored(owns))
        return sorted(dropped)

    def _ignored_protected(self) -> set[str]:
        """Agent-config files that git ignores and that exist now (an ignored directory is expanded)."""
        out = gates.git(self.repo, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z")
        found: set[str] = set()
        for path in out.split("\0"):
            if not path or not is_protected_path(path):
                continue
            if not path.endswith("/"):
                found.add(path)
                continue
            for root, dirs, files in os.walk(self.repo / path):
                base = Path(root).relative_to(self.repo)
                found.update((base / f).as_posix() for f in files)
                found.update((base / d).as_posix() for d in dirs if (Path(root) / d).is_symlink())
        return found

    def _discard_ignored(self, owns: list[str]) -> list[str]:
        """Delete ignored agent-config files that were not there at driver start and are not owned literally."""
        named = self._literal_owns(owns)
        new = sorted(p for p in self._ignored_protected() - self._ignored_start if p.lower() not in named)
        for path in new:
            gates._unlink(self.repo, path)
        return new

    def _log_gate(self, step: Step, res: gates.GateResult, sha: str, dropped: list[str] | None = None) -> None:
        line = {"t": time.time(), "key": step.key, "ticket": step.ticket, "ok": res.ok, "size": res.size,
                "changed": res.changed, "lines": res.lines[:GATE_LINES_LOGGED], "commit": sha}
        if dropped:
            line["discarded"] = dropped
        with open(self.dir / "gates.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")

    def after_session(self, step: Step, clean: bool, final_text: str) -> bool:
        """True when the session moved its ticket on: a build to the gate, a judge to a new state."""
        if not clean:
            return False
        if step.kind in SESSION_KINDS and self.flow is not None:
            return self.flow.after_session(step, final_text)
        try:
            if step.kind == "build":
                self.store.mark(step.ticket, "gate")
                return True
            verdict = parse_verdict(final_text)
            if verdict is None:
                return False
            self.store.apply_verdict(step.ticket, verdict)
        except StoreError:
            return False
        return True

    def quarantine(self, dest: Path) -> list[str]:
        try:
            return gates.quarantine(self.repo, dest)
        except gates.GateError as exc:
            raise DriverError(str(exc)) from None
