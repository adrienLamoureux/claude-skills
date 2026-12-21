"""The milestone step machine behind the driver (contract C12).

The driver owns one `MilestoneFlow` in milestone mode. It picks the plan, scenarios, verify and
fix steps around the ticket loop, builds their session requests, checks what each session
returned, and runs the script verify. A milestone moves plan -> scenarios -> build -> verify ->
done, or to fix and back to build when the hidden scenarios fail. No model is called here and
nothing sleeps. The planner's commit, then milestones.json, then the ticket store: a restart
syncs the store from milestones.json.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_factory.py
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gates  # noqa: E402
import install  # noqa: E402
from backends import StepRequest  # noqa: E402
from identities import IdentityError, load_identity, session_request  # noqa: E402
from milestones import (DOCS, Milestones, MilestoneError, check_tickets, deploy_command, fix_prompt,  # noqa: E402
                        forbidden_test, npx_auto_yes, parse_tickets, plan_prompt, scenarios_prompt)
from scenarios import MAX_SCENARIOS, ScenarioError, load_manifest, parse_app  # noqa: E402
from steps import DriverError, Step  # noqa: E402
from store import StoreError  # noqa: E402
from verify import failure_lines, run_verify  # noqa: E402

PLAN_FILES = ["docs/spec.md", "docs/architecture.md", "package.json", "package-lock.json"]
NEEDED_DOCS = ("docs/spec.md", "docs/architecture.md")
SESSIONS_DIR = "sessions"  # under the scenarios root; milestone ids (m1, m2...) never collide with it
NO_BLOCK = "the reply must end with a ```json tickets block holding a JSON list"


class MilestoneFlow:
    def __init__(self, drv, milestones: Milestones, root: Path, *, max_tickets: int,
                 max_fix_tickets: int, max_verify_rounds: int) -> None:
        self.drv, self.ms, self.root = drv, milestones, Path(root)
        self.repo, self.dir, self.store = drv.repo, drv.dir, drv.store
        self.max_tickets, self.max_fix_tickets = max_tickets, max_fix_tickets
        self.max_verify_rounds = max_verify_rounds

    # ---- places the identities name
    def places(self) -> dict[str, Path]:
        return {"repo": self.repo, "scenarios": self.root}

    def docs(self) -> list[str]:
        return [str(self.repo / d) for d in DOCS]

    def sessions_dir(self) -> Path:
        """Where the scenario writer's raw session logs go: beside the scenarios, never in the repo."""
        return self.root / SESSIONS_DIR

    # ---- which step is next
    def before_tickets(self) -> Step | None:
        """The step a milestone needs before any ticket runs, or None to run the ticket loop."""
        m = self.ms.current()
        if m is None:
            done = sum(x["state"] == "done" for x in self.store.tickets)
            dropped = sum(x["state"] == "dropped" for x in self.store.tickets)
            return Step("final", "final", "", "",
                        f"{len(self.ms.items)} milestones verified, {done} tickets done, {dropped} dropped")
        if m["state"] == "needs-user":
            return Step("needs-user", "needs-user", "", m["id"], f"{m['id']} ({m['note']})")
        if m["state"] == "plan":
            return Step(f"{m['id']}:plan:1", "plan", "planner", m["id"])
        if m["state"] == "scenarios":
            return Step(f"{m['id']}:scenarios:1", "scenarios", "scenario-writer", m["id"],
                        cwd=str(self.root / m["id"]))
        return None

    def after_tickets(self) -> Step:
        """No ticket is open or blocked: fix the failed scenarios, else verify the milestone."""
        m = self.ms.current()
        if m is None:
            raise DriverError("no milestone is open")
        if m["state"] == "fix":
            return Step(f"{m['id']}:fix:{m['verify_rounds']}", "fix", "verifier", m["id"])
        return Step(f"{m['id']}:verify:{m['verify_rounds'] + 1}", "verify", "", m["id"])

    # ---- session requests
    def request(self, step: Step, backend: str, ladder: list | None = None) -> tuple[StepRequest, int]:
        try:
            m = self.ms.get(step.ticket)
            ident = load_identity(step.role, self.drv.identities)
            if step.kind == "plan":
                index = [x["id"] for x in self.ms.items].index(m["id"]) + 1
                prompt = plan_prompt(self.repo, m, index, len(self.ms.items),
                                     [t["id"] for t in self.store.tickets], self.max_tickets)
            elif step.kind == "scenarios":
                mdir = self.root / m["id"]
                shutil.rmtree(mdir, ignore_errors=True)
                mdir.mkdir(parents=True)
                prompt = scenarios_prompt(self.repo, mdir, m, MAX_SCENARIOS)
            else:
                prompt = fix_prompt(self.repo, m, self.max_fix_tickets)
            req = session_request(ident, prompt, backend, 0, self.drv.budget_usd, self.places(), ladder)
        except (IdentityError, MilestoneError, OSError) as exc:
            raise DriverError(self._hide(str(exc))) from None
        return req, self.drv.timeout_s or ident.timeout_s

    # ---- what a finished session did
    def after_session(self, step: Step, final_text: str) -> bool:
        """True when the session moved its milestone on; False records why and tries again."""
        try:
            if step.kind == "plan":
                return self._plan(step, final_text)
            if step.kind == "scenarios":
                return self._scenarios(step)
            return self._fix(step, final_text)
        except (gates.GateError, StoreError, MilestoneError, OSError) as exc:
            raise DriverError(self._hide(str(exc))) from None

    def _reject(self, step: Step, lines: list[str]) -> bool:
        """Record the rejection, keep the repo changes in quarantine, return False."""
        self.ms.failed(step.ticket, [self._hide(x) for x in lines])
        self._quarantine(step)
        return False

    def _hide(self, text: str) -> str:
        """The text without the scenarios path: milestones.json and notify.log sit in the repo."""
        for root in {str(self.root), str(self.root.resolve())}:
            text = text.replace(root, "<scenarios>")
        return text

    def _quarantine(self, step: Step) -> None:
        name = step.key.replace(":", "-")
        n = 1
        while (self.dir / "quarantine" / f"{name}-{n}").exists():
            n += 1
        gates.quarantine(self.repo, self.dir / "quarantine" / f"{name}-{n}")

    def _tickets(self, step: Step, text: str, limit: int) -> list[dict] | list[str]:
        """The checked tickets, or the rejection lines (strings)."""
        raw = parse_tickets(text)
        if raw is None:
            return [NO_BLOCK]
        try:
            return check_tickets(raw, {t["id"] for t in self.store.tickets}, limit)
        except MilestoneError as exc:
            return [str(exc)]

    def _plan(self, step: Step, text: str) -> bool:
        tickets = self._tickets(step, text, self.max_tickets)
        if tickets and isinstance(tickets[0], str):
            return self._reject(step, tickets)
        gates.discard_outside(self.repo, PLAN_FILES)
        problem = self._docs_problem()
        if problem:
            return self._reject(step, [problem])
        lines = install.lock(self.repo, self.drv.gate_timeout_s)
        if lines:
            return self._reject(step, lines)
        mid = step.ticket
        gates.git(self.repo, "add", "-A")
        gates.git(self.repo, *gates.GIT_ID, "commit", "-q", "--allow-empty", "--no-verify",
                  "-m", f"{mid}: plan", "-m", f"Factory-Plan: {mid}")
        self.ms.planned(mid, tickets)
        self.store.add(tickets)
        return True

    def _docs_problem(self) -> str:
        for rel in NEEDED_DOCS:
            if not (self.repo / rel).is_file():
                return f"{rel} was not written"
        try:
            app = parse_app((self.repo / "docs/architecture.md").read_text(encoding="utf-8"))
        except ScenarioError as exc:
            return f"docs/architecture.md: {exc}"
        reason = forbidden_test(app.suite) if app.suite else None  # the dispatcher runs it after every commit
        if reason:
            return f"app.suite: {reason}"
        # the dispatcher runs these itself (verify, npm ci) with its own environment and credentials
        commands = {f"app.{k}": getattr(app, k) for k in ("build", "start", "cli")}
        try:
            scripts = json.loads((self.repo / "package.json").read_text(encoding="utf-8")).get("scripts")
        except (OSError, ValueError, AttributeError):
            scripts = None
        if isinstance(scripts, dict):
            commands.update({f"package.json script {k}": v for k, v in scripts.items()})
        for where, cmd in commands.items():
            if isinstance(cmd, str) and deploy_command(cmd):
                return f"{where} must not deploy, bootstrap or destroy (a human approves every deploy)"
            if isinstance(cmd, str) and npx_auto_yes(cmd):
                return f"{where} must not auto-confirm npx downloads (--yes, -y or npm_config_yes); pin the package in package.json instead"
        return ""

    def _scenarios(self, step: Step) -> bool:
        mid = step.ticket
        try:
            load_manifest(self.root / mid)
        except ScenarioError as exc:
            return self._reject(step, [str(exc)])
        if gates.changed(self.repo):  # the writer never edits the product repo
            self._quarantine(step)
        self.ms.scenarios_ready(mid)
        return True

    def _fix(self, step: Step, text: str) -> bool:
        tickets = self._tickets(step, text, self.max_fix_tickets)
        if tickets and isinstance(tickets[0], str):
            return self._reject(step, tickets)
        if gates.changed(self.repo):  # the verifier only reads
            self._quarantine(step)
        self.ms.fixed(step.ticket, tickets)
        self.store.add(tickets)
        return True

    # ---- script verify
    def run_verify(self, step: Step) -> None:
        """Install, then run the hidden scenarios of m1..current against the app; record the result."""
        mid = step.ticket
        try:
            lines = install.install(self.repo, self.drv.gate_timeout_s)
            if lines:
                raise DriverError("; ".join(lines[:3]))
            m = self.ms.get(mid)
            app = parse_app((self.repo / "docs/architecture.md").read_text(encoding="utf-8"))
            ids = [x["id"] for x in self.ms.items]
            result = run_verify(self.repo, self.root, ids[:ids.index(mid) + 1], app, m["verify_rounds"] + 1,
                                build_timeout_s=self.drv.gate_timeout_s)
            line = {"t": time.time(), "key": step.key, "milestone": mid, "ok": result.ok,
                    "passed": len(result.passed), "failed": [f["id"] for f in result.failed]}
            with open(self.dir / "verify.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line) + "\n")
            if gates.changed(self.repo):  # a build must not leave the tree dirty for the next gate
                self._quarantine(step)
            if result.ok:
                self.ms.verified(mid)
            else:
                self.ms.verify_failed(mid, failure_lines(result), self.max_verify_rounds)
        except (gates.GateError, StoreError, MilestoneError, ScenarioError, OSError) as exc:
            raise DriverError(self._hide(str(exc))) from None
