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
import shutil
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
                        MilestoneError, _owns_problem, forbidden_test, is_protected_path)
from scenarios import ScenarioError, parse_app, scenarios_root  # noqa: E402
from steps import JUDGE_KINDS, LIST_STATES, ROLES, SCRIPT_KINDS, DriverError, Step, UsageError  # noqa: E402,F401
from store import (CONTRACT_RULE, MAX_PASSED, Store, StoreError, is_repair,  # noqa: E402
                   parse_verdict)
from suite import SuiteState, files_of, log as suite_log, run as suite_run  # noqa: E402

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
                 max_fix_tickets: int = MAX_FIX_TICKETS, max_verify_rounds: int = MAX_VERIFY_ROUNDS,
                 suite: str | None = None, agent_files: tuple = (), first_judge: bool = False) -> None:
        self.repo = check_repo(repo)
        self.first_judge = first_judge  # a first judge is routed: a second failed gate goes to it, not to the senior
        self.agent_files = frozenset(str(n).lower() for n in agent_files)  # config files of the routed worker tools
        self.dir = Path(state_dir)
        self.suite_arg = None if suite is None else suite.strip()  # None: the factory-app key; "": off
        if self.suite_arg and forbidden_test(self.suite_arg):
            raise UsageError(f"--suite: {forbidden_test(self.suite_arg)}")
        self.suite_state = SuiteState(self.dir)
        self.alerts: list[str] = []  # texts the dispatcher sends as `suite-red`, then clears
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
        """A ticket is between its build and its gate (or waits for its trim), or a session step is recorded."""
        if any(t["state"] in ("build", "trim", "gate") for t in self.store.tickets):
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
        self._save_ignored(found)
        return found

    def _save_ignored(self, found: set[str]) -> None:
        saved = self.dir / "ignored-protected.json"
        saved.parent.mkdir(parents=True, exist_ok=True)
        tmp = saved.with_name(saved.name + ".tmp")
        tmp.write_text(json.dumps(sorted(found)), encoding="utf-8")
        os.replace(tmp, saved)

    def keep_snapshot(self) -> None:
        """Write the snapshot from memory again: a pause was cancelled after park() deleted it."""
        try:
            self._save_ignored(self._ignored_start)
        except OSError as exc:
            raise DriverError(str(exc)) from None

    @staticmethod
    def _write_empty_store(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "tickets": []}), encoding="utf-8")
        os.replace(tmp, path)

    def _protected(self, path: str) -> bool:
        """Agent or git config at any depth: is_protected_path, or a path part named like a worker tool's config."""
        if is_protected_path(path):
            return True
        return bool(self.agent_files) and any(
            part in self.agent_files for part in path.replace("\\", "/").lower().split("/"))

    def _kept_dir(self, t: dict) -> Path:
        return self.dir / "quarantine" / t["kept"]

    def _kept_owner(self, t: dict) -> dict | None:
        """The ticket whose kept files t's next step puts back in the tree, or None."""
        if t["state"] == "trim" or t["restore"]:
            return t
        if t["repair_for"] and t["state"] != "gate":  # the repair's build and test see the blocked files
            b = next((x for x in self.store.tickets if x["id"] == t["repair_for"]), None)
            if b is not None and b["state"] == "wait" and b["waits_for"] == t["id"]:
                return b
        return None

    def _current(self, pass_judge: bool = False) -> dict | None:
        """store.current(), once kept work that cannot be put back (gone, or a later commit touched
        it) was sent to a rebuild. Each rebuild clears `kept`, so the loop ends."""
        while True:
            t = self.store.current(pass_judge)
            owner = self._kept_owner(t) if t is not None else None
            if owner is None or not gates.kept_problem(self.repo, self._kept_dir(owner), owner["owns"]):
                return t
            self.store.rebuild(owner["id"])

    def require_clean(self) -> None:
        """UsageError when the tree is dirty and no ticket waits at its gate."""
        try:
            cur = self._current()
            dirty = gates.changed(self.repo)
        except (StoreError, gates.GateError) as exc:
            raise DriverError(str(exc)) from None
        if dirty and (cur is None or cur["state"] != "gate"):
            raise UsageError(f"{self.repo} has uncommitted changes ({', '.join(dirty[:5])}) and no ticket "
                             "is at its gate; commit or discard them")

    def next_step(self, pass_judge: bool = False) -> Step | None:
        """The next step. pass_judge: the senior judge has no pool, so take another open ticket's step instead;
        None when there is none (nothing else is open, a repair stands in `judge`, or more than MAX_PASSED
        tickets wait there). Then the end, the user and the suite are not looked at: the plain call did that."""
        try:
            if pass_judge and sum(t["state"] == "judge" for t in self.store.tickets) > MAX_PASSED:
                return None
            if self.flow is not None and not pass_judge:
                step = self.flow.before_tickets()
                if step is not None:
                    return step
            t = self._current(pass_judge)
            step = None if pass_judge else self._suite_step(t)  # waits for any gate; runs before verify, final and needs-user
            if step is not None:
                self._install()
                return step
            if t is None or pass_judge and t["state"] == "judge":
                return None if pass_judge else self._idle()
            kind = LIST_STATES[t["state"]]
            if kind in ("build", "trim", "gate"):
                self._install()
            if t["state"] == "todo":
                self.store.mark(t["id"], "build")
        except (StoreError, MilestoneError, gates.GateError) as exc:
            raise DriverError(str(exc)) from None
        return Step(f"{t['id']}:{kind}:{t['round']}", kind, ROLES[kind], t["id"])

    def _head(self) -> str:
        proc = gates._run(self.repo, ("rev-parse", "--verify", "-q", "HEAD"))
        return proc.stdout.strip() if proc.returncode == 0 else ""

    def _suite_cmd(self) -> str:
        """The whole-suite command, or "" when the check is off: `--suite`, else the factory-app key
        `suite` (milestone mode only), unless it is missing or refused."""
        if self.suite_arg is not None:
            return self.suite_arg
        if self.flow is None:
            return ""
        try:
            cmd = parse_app((self.repo / "docs/architecture.md").read_text(encoding="utf-8")).suite
        except (ScenarioError, OSError, ValueError):
            return ""
        return "" if not cmd or forbidden_test(cmd) else cmd

    def _suite_step(self, t: dict | None) -> Step | None:
        """The suite step when the check is on, HEAD or the command changed since the last check and no
        ticket waits at its gate."""
        if t is not None and t["state"] == "gate":
            return None
        cmd, sha = self._suite_cmd(), self._head()
        return Step(f"suite:{sha[:7]}", "suite", ROLES["suite"], "") if self.suite_state.due(cmd, sha) else None

    def before_work(self) -> bool:
        """True when the next step is a session or a verify, not a gate, the end or a stop for the
        user. Unlike next_step it changes nothing: no install, no `todo -> build`."""
        try:
            if self.flow is not None:
                step = self.flow.before_tickets()
                if step is not None:
                    return step.kind not in ("final", "needs-user")
            t = self._current()
            if self._suite_step(t) is not None:  # a ticket's own commit: the check runs; any other HEAD waits for resume
                return self.store.by_commit(self._head()) is None
            if t is None:
                return self._idle().kind not in ("final", "needs-user")
            return t["state"] != "gate"
        except (StoreError, MilestoneError, gates.GateError) as exc:
            raise DriverError(str(exc)) from None

    def park(self, dest: Path) -> list[str]:
        """Leave the product repo ready for a stop that can last days: a ticket left in `build` goes
        back to `todo` (same round, so the same step key), a `trim` stays and finds its files in
        `<state>/quarantine`, and the stray ignored agent config of both goes; then any changed file
        is quarantined in dest. The ignored-file snapshot is deleted last, so config the user adds
        during the pause counts as theirs. Returns the quarantined paths."""
        try:
            self._current()
            for t in self.store.tickets:
                if t["state"] in ("build", "trim"):
                    self._discard_ignored(t["owns"])
                if t["state"] == "build":
                    self.store.mark(t["id"], "todo")
            moved = self.quarantine(dest) if gates.changed(self.repo) else []
            (self.dir / "ignored-protected.json").unlink(missing_ok=True)
            return moved
        except (StoreError, gates.GateError, OSError) as exc:
            raise DriverError(str(exc)) from None

    def prepare(self, step: Step) -> None:
        """Put the files a step starts from in the tree: a trim its own kept files, a repair build
        the blocked ticket's. Called once state.json holds the step; a kill in between is cleaned up
        by the restart, and restoring twice gives the same tree."""
        try:
            t = self.store.get(step.ticket) if step.kind in ("build", "trim") else None
            owner = self._kept_owner(t) if t is not None and (step.kind == "trim" or t["repair_for"]) else None
            if owner is not None:
                gates.restore(self.repo, self._kept_dir(owner), owner["owns"])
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

    def request(self, step: Step, backend: str, ladder: list | None = None) -> tuple[StepRequest, int]:
        if step.kind in SESSION_KINDS and self.flow is not None:
            return self.flow.request(step, backend, ladder)
        places, docs = ({"repo": self.repo}, None) if self.flow is None else (self.flow.places(), self.flow.docs())
        try:
            ident = load_identity(step.role, self.identities)
            req = identity_request(ident, self.store.get(step.ticket), step.kind, backend, self.repo,
                                   self.budget_usd, places=places, docs=docs, ladder=ladder)
        except (IdentityError, StoreError) as exc:
            raise DriverError(str(exc)) from None
        return req, self.timeout_s or ident.timeout_s

    def run_script(self, step: Step) -> None:
        """A free script step: the gate of a ticket or the verify of a milestone."""
        if step.kind == "verify" and self.flow is not None:
            self.flow.run_verify(step)
        elif step.kind == "suite":
            self.run_suite(step)
        else:
            self.run_gate(step)

    def run_suite(self, step: Step) -> None:
        """Run every test of the product. New red tests become one repair ticket, or an alert when they
        may not be repaired (see suite.MAX_TRIES). Order: add_repair, checked, log, alerts: a kill
        in between runs the check again, and open_repairs() stops a second ticket."""
        cmd, sha = self._suite_cmd(), self._head()
        if not cmd or not sha:
            return
        try:
            res = suite_run(self.repo, cmd, self.gate_timeout_s)
            if gates.changed(self.repo):  # a test run must not leave files for the next gate
                self.quarantine(self.dir / "quarantine" / f"suite-{sha[:7]}")
            self._discard_ignored([])
            source = self.store.by_commit(sha)
            # a new product has no tests yet: that exit is logged, not told, repaired or saved as red. It stays
            # quiet until the suite was green once or named a test (`seen`), so a first ticket that adds no test is
            # no cause. After that, such an exit with no ticket to blame is told once and the run goes on
            quiet = not self.suite_state.seen
            red = [i for i in res.failing if not (quiet and i.startswith("suite: exited "))]
            repair, tell = self.suite_state.split(red, self.store.open_repairs(), self.store.repair_tries())
            # a name with a glob character would be read as a pattern that does not match itself
            named = [f for f in files_of(self.repo, repair) if not any(c in f for c in GLOB_CHARS)]
            owns = [o for o in dict.fromkeys(named + (source["owns"] if source else []))
                    if _owns_problem(o) is None]
            if source is not None and is_repair(source) or not owns:  # a repair never causes a repair
                repair, tell = [], tell + repair
            made = ""
            if repair:
                ids = "\n".join(f"- {i}" for i in repair[:20]) + (f"\n- and {len(repair) - 20} more" if len(repair) > 20 else "")
                after = source["id"] if source else "start"
                made = self.store.add_repair(
                    title=f"Repair the suite after {after}", owns=owns, test=cmd, repairs=repair,
                    taken=frozenset(gates.done_ids(self.repo)),
                    body="\n\n".join([f"These tests are red at commit {sha[:7]}:\n{ids}",
                                      "Last output:\n" + "\n".join(res.lines),
                                      "If the behaviour is right and the test data is stale, change the test. "
                                      "If the last ticket broke the behaviour, fix the code.", CONTRACT_RULE]))
            self.suite_state.checked(cmd, sha, res.ok, red)
            suite_log(self.dir, {"t": time.time(), "key": step.key, "sha": sha, "after": source["id"] if source else "",
                                 "ok": res.ok, "red": len(red), "new": [*repair, *tell], "repair": made, "told": tell})
            if tell:
                self.alerts.append(f"{len(tell)} red test(s) after {source['id'] if source else 'start'} will not be "
                                   f"repaired by the factory: {', '.join(tell[:5])}")
        except (StoreError, gates.GateError, OSError) as exc:
            raise DriverError(str(exc)) from None

    def _test_lines(self, t: dict, seen: list[str]):
        """What replaces a repair ticket's test in its gate: an outside repair runs the blocked ticket's
        test on the blocked files, a suite repair runs the whole suite (the ids it finds go in `seen`)."""
        if t["repair_for"]:
            return lambda: self._blocked_test(t)
        if t["repairs"]:
            return lambda: self._suite_test(t, seen)
        return None

    def _suite_test(self, t: dict, seen: list[str]) -> list[str]:
        res = suite_run(self.repo, t["test"], self.gate_timeout_s)
        seen.extend(res.failing)
        # a result with no finished run (timed out, could not start) is never a pass, red before or not
        bad = [i for i in res.failing
               if i in t["repairs"] or i not in self.suite_state.red or i.startswith("suite: ")]
        return [f"suite: still red: {i}" for i in bad] + res.lines if bad else []

    def run_gate(self, step: Step) -> None:
        t = self.store.get(step.ticket)
        seen: list[str] = []
        saved = ""
        safe = False  # true once an edit of the user's is copied, or there is none: only then may it be discarded
        try:
            if t["restore"]:  # a kill after its files were kept, or the repair is done: put them back
                saved = self._save_before_restore(t)
                gates.restore(self.repo, self._kept_dir(t), t["owns"])
            if t["repair_for"]:  # only the repair's own file is checked and committed
                saved = saved or self._save_before_discard(t)
                safe = True
                gates.discard_outside(self.repo, t["owns"])
            dropped = self._discard_protected(t["owns"])
            res = gates.run_gate(self.repo, t["owns"], t["test"], t["max_lines"], self.gate_timeout_s,
                                 test_lines=self._test_lines(t, seen))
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
            if saved:
                res.lines.insert(0, saved)
            sha = gates.commit(self.repo, t["id"], t["title"], t["worker"]) if res.ok else ""
            if not res.ok:
                if t["repair_for"]:
                    gates.discard_outside(self.repo, t["owns"])  # the blocked files stay in their own folder
                dest = self.dir / "quarantine" / f"{t['id']}-r{t['round']}-gate"
                gates.quarantine(self.repo, dest, on_saved=lambda: self.store.keep(t["id"], dest.name))
            self._log_gate(step, res, sha, dropped)
            if res.ok:
                self.store.gate_passed(t["id"], sha)
                if t["repairs"]:  # its commit starts no new check
                    self.suite_state.checked(t["test"], sha, not seen, seen)
            else:
                self.store.gate_failed(t["id"], res.lines, only_size=res.only_size, first_judge=self.first_judge)
        except (gates.GateError, StoreError, OSError) as exc:
            if t["repair_for"] and safe:  # the blocked files the test needed must not wait in the tree for a commit
                try:
                    gates.discard_outside(self.repo, t["owns"])
                except (gates.GateError, OSError):
                    pass
            raise DriverError(str(exc)) from None

    def _before_dir(self, t: dict) -> Path:
        """The next free `quarantine/<id>-r<round>-before[-n]`: a folder is never reused."""
        n, name = 1, f"{t['id']}-r{t['round']}-before"
        while (self.dir / "quarantine" / name).exists():
            n += 1
            name = f"{t['id']}-r{t['round']}-before-{n}"
        return self.dir / "quarantine" / name

    def _save_before_restore(self, t: dict) -> str:
        """Files in the tree before a restore (an edit made while the run was stopped) go to quarantine
        first, so the restore cannot overwrite them. Returns the line that says where, or "" if none."""
        if not gates.changed(self.repo):
            return ""
        dest = self._before_dir(t)
        moved = gates.quarantine(self.repo, dest)
        return (f"uncommitted changes saved in quarantine/{dest.name} of the state folder before the kept files "
                f"were put back: {', '.join(moved[:GATE_LINES_LOGGED])}")

    def _save_before_discard(self, t: dict) -> str:
        """An outside repair's gate discards every changed file it does not own. Copy those that are not the
        blocked ticket's own kept copy (an edit made while the run was stopped) to quarantine first. Returns
        the line that says where, or "" when there was nothing to save."""
        kept = self._kept_dir(self.store.get(t["repair_for"]))
        mine = []
        for rel in gates.changed(self.repo):
            src = self.repo / rel
            if gates._owned(t["owns"], rel) or not (src.is_file() or src.is_symlink()):
                continue
            copy = kept / rel
            if copy.is_file() and not src.is_symlink() and copy.read_bytes() == src.read_bytes():
                continue  # the blocked ticket's file as it was kept: put back for the repair's test
            mine.append(rel)
        if not mine:
            return ""
        dest = self._before_dir(t)
        for rel in mine:
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.repo / rel, dest / rel, follow_symlinks=False)
        return (f"files outside the repair were changed; copies are in quarantine/{dest.name} "
                f"of the state folder: {', '.join(mine[:GATE_LINES_LOGGED])}")

    def _blocked_test(self, t: dict) -> list[str]:
        """The test of an outside repair: the blocked ticket's files go in the tree for it, if still safe."""
        b = self.store.get(t["repair_for"])
        problem = gates.kept_problem(self.repo, self._kept_dir(b), b["owns"])
        if problem:
            return [f"the files of {b['id']} cannot be put back: {problem}"]
        gates.restore(self.repo, self._kept_dir(b), b["owns"])
        return gates._run_test(self.repo, t["test"], self.gate_timeout_s)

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
            if not self._protected(path) or path.lower() in named:
                continue
            if gates._run(repo, ("cat-file", "-e", f"HEAD:{path}")).returncode == 0:
                gates.git(repo, "checkout", "-q", "HEAD", "--", path)
            else:  # staged as new: not in HEAD
                gates.git(repo, "rm", "-q", "-f", "--cached", "--", path)
                gates._unlink(repo, path)
            dropped.add(path)
        for path in untracked:
            if self._protected(path) and path.lower() not in named:
                gates._unlink(repo, path)
                dropped.add(path)
        dropped.update(self._discard_ignored(owns))
        return sorted(dropped)

    def _ignored_protected(self) -> set[str]:
        """Agent-config files that git ignores and that exist now (an ignored directory is expanded)."""
        out = gates.git(self.repo, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z")
        found: set[str] = set()
        for path in out.split("\0"):
            if not path or not self._protected(path):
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
        """True when the session moved its ticket on: a build or trim to the gate, a judge (JUDGE_KINDS: the
        store's state tells which one) to a new state. A verdict that cannot be used is written on the ticket
        for the next senior judge; the first judge's is not (it may quote a worker)."""
        if not clean:
            return False
        if step.kind in SESSION_KINDS and self.flow is not None:
            return self.flow.after_session(step, final_text)
        try:
            if step.kind in ("build", "trim"):
                self.store.mark(step.ticket, "gate")
                return True
            verdict = parse_verdict(final_text)
            try:
                if verdict is None:
                    raise StoreError("no verdict block")
                taken = frozenset()
                if verdict.get("action") == "outside":
                    self._check_outside(verdict)
                    taken = frozenset(gates.done_ids(self.repo))
                if self.store.apply_verdict(step.ticket, verdict, taken) == "dropped":
                    left = [i for i in self.store.get(step.ticket)["repairs"] if i in self.suite_state.red]
                    if left:  # a suite repair given up: tests stay red and nobody is fixing them
                        self.alerts.append(f"{step.ticket} was dropped; still red: {', '.join(left[:5])}")
            except StoreError as exc:
                self.store.reject_verdict(step.ticket, str(exc))
                return False
        except (StoreError, gates.GateError) as exc:
            raise DriverError(str(exc)) from None
        return True

    def _check_outside(self, v: dict) -> None:
        """StoreError unless the file of an `outside` verdict is a file of HEAD the factory may edit."""
        f = str(v.get("file") or "").strip()
        while f.startswith("./"):
            f = f[2:]
        if not f:
            return  # the store names the missing text
        problem = _owns_problem(f)
        if problem:
            raise StoreError(f"outside: {f} {problem}")
        if gates._run(self.repo, ("cat-file", "-t", f"HEAD:{f}")).stdout.strip() != "blob":
            raise StoreError(f"outside: {f} is not a file in HEAD")

    def quarantine(self, dest: Path) -> list[str]:
        try:
            return gates.quarantine(self.repo, dest)
        except gates.GateError as exc:
            raise DriverError(str(exc)) from None
