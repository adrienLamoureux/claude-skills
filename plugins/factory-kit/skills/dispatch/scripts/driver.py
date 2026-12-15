"""The factory driver: the ticket state machine behind the dispatcher (contract C5).

The card's state picks the next step: todo -> build -> gate -> done. A model only writes code
(builder) or judges a ticket that failed the gate twice (judge). The gate is a script, and each
passing gate is a commit in the product repo. This module holds no loop and no sleeping; the
dispatcher calls it. State lives in `<state-dir>/tickets.json`, `gates.jsonl` and `quarantine/`.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_dispatcher.py
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gates  # noqa: E402
from backends import StepRequest  # noqa: E402
from identities import IDENTITIES_DIR, IdentityError, load_identity, request as identity_request  # noqa: E402
from store import Store, StoreError, parse_verdict  # noqa: E402

ROLES = {"build": "builder", "judge": "judge", "gate": ""}
LIST_STATES = {"todo": "build", "build": "build", "judge": "judge", "gate": "gate"}
GATE_LINES_LOGGED = 10


class DriverError(Exception):
    """A store, git or identity failure."""


class UsageError(DriverError):
    """A setup problem the user must fix; the dispatcher exits 2."""


@dataclass
class Step:
    key: str
    kind: str  # build | judge | gate | final | needs-user
    role: str  # builder | judge | ""
    ticket: str
    message: str = ""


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
                 timeout_s: int | None = None, gate_timeout_s: float = 600) -> None:
        self.repo = check_repo(repo)
        self.dir = Path(state_dir)
        self.identities, self.budget_usd = Path(identities), budget_usd
        self.timeout_s, self.gate_timeout_s = timeout_s, gate_timeout_s
        path = self.dir / "tickets.json"
        try:
            if path.exists():
                self.store = Store(path)
            elif tickets is None:
                raise UsageError(f"no tickets at {path}; pass --tickets FILE to seed them")
            else:
                self.store = Store.seed(path, Path(tickets))
            self.store.reconcile(gates.done_ids(self.repo))
        except (StoreError, gates.GateError) as exc:
            raise DriverError(str(exc)) from None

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
            t = self.store.current()
            if t is None:
                return self._idle()
            kind = LIST_STATES[t["state"]]
            if t["state"] == "todo":
                self.store.mark(t["id"], "build")
        except StoreError as exc:
            raise DriverError(str(exc)) from None
        return Step(f"{t['id']}:{kind}:{t['round']}", kind, ROLES[kind], t["id"])

    def _idle(self) -> Step:
        blocked = self.store.blocked()
        if blocked:
            text = "; ".join(f"{t['id']} ({t['note']})" for t in blocked)
            return Step("needs-user", "needs-user", "", blocked[0]["id"], text)
        done = sum(t["state"] == "done" for t in self.store.tickets)
        dropped = sum(t["state"] == "dropped" for t in self.store.tickets)
        return Step("final", "final", "", "", f"{done} tickets done, {dropped} dropped")

    def request(self, step: Step, backend: str) -> tuple[StepRequest, int]:
        try:
            ident = load_identity(step.role, self.identities)
            req = identity_request(ident, self.store.get(step.ticket), step.kind, backend, self.repo,
                                   self.budget_usd)
        except (IdentityError, StoreError) as exc:
            raise DriverError(str(exc)) from None
        return req, self.timeout_s or ident.timeout_s

    def run_gate(self, step: Step) -> None:
        t = self.store.get(step.ticket)
        try:
            res = gates.run_gate(self.repo, t["owns"], t["test"], t["max_lines"], self.gate_timeout_s)
            if res.ok:
                gates.discard_outside(self.repo, t["owns"])  # files the test wrote never reach the commit
            sha = gates.commit(self.repo, t["id"], t["title"]) if res.ok else ""
            if not res.ok:
                gates.quarantine(self.repo, self.dir / "quarantine" / f"{t['id']}-r{t['round']}-gate")
            self._log_gate(step, res, sha)
            if res.ok:
                self.store.gate_passed(t["id"], sha)
            else:
                self.store.gate_failed(t["id"], res.lines)
        except (gates.GateError, StoreError, OSError) as exc:
            raise DriverError(str(exc)) from None

    def _log_gate(self, step: Step, res: gates.GateResult, sha: str) -> None:
        line = {"t": time.time(), "key": step.key, "ticket": step.ticket, "ok": res.ok, "size": res.size,
                "changed": res.changed, "lines": res.lines[:GATE_LINES_LOGGED], "commit": sha}
        with open(self.dir / "gates.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")

    def after_session(self, step: Step, clean: bool, final_text: str) -> bool:
        """True when the session moved its ticket on: a build to the gate, a judge to a new state."""
        if not clean:
            return False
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
