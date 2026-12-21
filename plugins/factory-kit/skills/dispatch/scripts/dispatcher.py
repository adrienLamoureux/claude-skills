"""factory-kit dispatcher: runs the ticket loop, one fresh session per step (contract C5).

A plain loop, no LLM. The driver's ticket state picks each step: a builder session, a script
gate (free, no session) or a judge session. With docs/charter.md in the repo and no --tickets,
milestone mode adds plan, scenarios and fix sessions and a script verify around that loop. The
dispatcher runs a session on the backend routed for its role, waits when that backend's allowance
is high, survives kill -9 and restart, and notifies the user when it needs them. State lives in
<state-dir> (default <repo>/.factory/): lock, state.json, tickets.json, milestones.json,
runs.jsonl, gates.jsonl, verify.jsonl, notify.log, steps/, quarantine/.

    python3 -I dispatcher.py run <repo> --slug <slug> [--tickets FILE] [--claude PATH] [--state-dir DIR]
        [--scenarios-dir DIR] [--suite CMD] [--blind-wait-s S] [--max-tickets N] [--max-fix-tickets N] [--max-verify-rounds N] ...
    python3 -I dispatcher.py status <repo> [--state-dir DIR]
    python3 -I dispatcher.py reset <repo> [--state-dir DIR]   # clear failures, reopen blocked tickets
    python3 -I dispatcher.py pause <repo> [--state-dir DIR]   # no lock: the run stops before its next session
    python3 -I dispatcher.py resume <repo> [--state-dir DIR]  # no lock: clears the request only (launchd.py resume starts it)

A pause lets the step in flight and its gate finish, then ends the run with status `paused` (exit 0). The
request is the file <state-dir>/pause (pause.py); only `resume` and a run that ends `done` remove it.

Exit codes: 0 done / needs the user / paused / stopped, 1 unexpected error, 2 usage or config
error (message `factory: ...` on stderr), 75 another dispatcher holds the lock.
Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_dispatcher.py
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shlex
import signal
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import isolation  # noqa: E402
from backends import BackendError, get_backend, load_config, load_pools, lock_pool, routes  # noqa: E402
from doctor import SIGNIN, WHY_TEXT  # noqa: E402
from driver import DriverError, FactoryDriver, UsageError, check_repo  # noqa: E402
from identities import IDENTITIES_DIR  # noqa: E402
from milestones import MAX_FIX_TICKETS, MAX_TICKETS, MAX_VERIFY_ROUNDS, MilestoneError, Milestones  # noqa: E402
from pacing import classify, usage_from_json, wait_until  # noqa: E402
from pause import clear_pause, pause_requested, request_pause  # noqa: E402
from pools import IN_USE_S, PoolBook  # noqa: E402
from runner import kill_group, orphan_alive, run_step  # noqa: E402
from steps import SCRIPT_KINDS  # noqa: E402
from store import MAX_FIRST_TRIES, Store, StoreError  # noqa: E402
from tokens import compact_tokens  # noqa: E402

EXIT_LOCKED = 75
FALLBACK_WAIT_S = 900  # rate limited, but no usable reset time: the default of --blind-wait-s
MAX_BLIND_LIMITS = 3  # waits per step key for a limit with no reset time (all pools together); then each one counts as a failure
WORKER_ROLES = ("builder", "verifier", "first-judge")  # the roles a worker pool may serve


def iso(t: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if t is None else t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def state_dir(a: argparse.Namespace) -> Path:
    return Path(a.state_dir) if a.state_dir else Path(a.repo).resolve() / ".factory"


def write_notify(d: Path, slug: str, kind: str, text: str) -> None:
    """One line in notify.log, and the same on stderr."""
    line = f"{iso()} factory {slug}: {kind} — {text}\n"
    with open(d / "notify.log", "a", encoding="utf-8") as fh:
        fh.write(line)
    sys.stderr.write(line)
    sys.stderr.flush()


def resume_hint(repo: Path, slug: str, d: Path | None = None) -> str:
    """The command that ends a pause and starts the run again."""
    if d is not None and d.resolve() != (repo / ".factory").resolve():  # launchd.py reads only <repo>/.factory
        return "to go on: " + shlex.join(["python3", "-I", str(HERE / "dispatcher.py"), "resume", str(repo),
                                           "--state-dir", str(d)]) + " (then start the run again)"
    return "to go on: " + shlex.join(["python3", "-I", str(HERE / "launchd.py"), "resume", str(repo), "--slug", slug])


def limits_in_force(config: dict) -> dict:
    """Each backend's usage limits as the run applies them (config.json and CLI overrides included)."""
    out: dict = {}
    for name, cfg in config["backends"].items():
        try:
            default = get_backend(name).default_limits
        except BackendError:
            default = {}
        limits = cfg.get("limits", default) if isinstance(cfg, dict) else default
        out[name] = {k: v for k, v in limits.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    return out


def acquire_lock(d: Path):
    """Return the open lock file (keep it referenced for the process lifetime), or None if held."""
    d.mkdir(parents=True, exist_ok=True)
    if not (d / ".gitignore").exists():
        (d / ".gitignore").write_text("*\n", encoding="utf-8")
    fh = open(d / "lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        print(f"factory: another dispatcher holds {d / 'lock'}", file=sys.stderr)
        return None
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def load_state(d: Path, slug: str | None) -> dict:
    st = {"version": 1, "pid": 0, "slug": slug or "", "status": "stopped", "step": None, "last_beat": 0,
          "sleep_until": {}, "usage": {}, "failures": {}, "completed": [], "message": "", "limit_hits": {}}
    path = d / "state.json"
    if path.exists():
        st.update(json.loads(path.read_text(encoding="utf-8")))
    if not isinstance(st["limit_hits"], dict):
        st["limit_hits"] = {}
    if slug:
        st["slug"] = slug
    return st


def save_state(d: Path, st: dict) -> None:
    tmp = d / "state.json.tmp"
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, d / "state.json")


class Dispatcher:
    def __init__(self, a: argparse.Namespace, config: dict) -> None:
        self.a, self.config, self.slug = a, config, a.slug
        # npx without a TTY assumes --yes and downloads a missing package; gates, verify, install
        # and every session inherit this environment, so refuse that for all of them
        os.environ["npm_config_yes"] = "false"
        self.repo = Path(a.repo).resolve()
        self.dir = state_dir(a)
        self.has_pools = "pools" in config  # without it the run is 0.6.0's: no `pools` key in state.json, no labels
        self.pools = load_pools(config)
        agent_files = sorted({n for role in dict.fromkeys([*WORKER_ROLES, *config["routing"].get("roles", {})])
                              for name in routes(config, role) if self.pools[name].backend != "claude"
                              for n in getattr(get_backend(self.pools[name].backend), "agent_files", ())})
        self.driver = FactoryDriver(
            self.repo, self.dir, tickets=Path(a.tickets) if a.tickets else None,
            identities=Path(a.identities) if a.identities else IDENTITIES_DIR,
            budget_usd=a.max_budget_usd, timeout_s=a.step_timeout_s, gate_timeout_s=a.gate_timeout_s,
            scenarios_dir=Path(a.scenarios_dir) if a.scenarios_dir else None, max_tickets=a.max_tickets,
            max_fix_tickets=a.max_fix_tickets, max_verify_rounds=a.max_verify_rounds, suite=a.suite,
            agent_files=tuple(agent_files), first_judge=bool(routes(config, "first-judge")))
        self.st = load_state(self.dir, a.slug)
        self.st["pausable"], self.st["limits"] = True, limits_in_force(config)
        # the pool book lives in state.json only when the config has `pools`; else it shares usage and limits with it
        self.book = PoolBook(config, self.st if self.has_pools else {"usage": self.st["usage"], "limits": self.st["limits"]},
                             isolation.checker(self.repo, self.dir, a.scenarios_dir), self.mark_of,
                             now=lambda: time.time() - a.reset_slack_s)  # a pool is back only `slack` after its reset
        self.stopping = False
        self.seq = max([r.get("seq", 0) for r in self.runs()], default=0)

    @staticmethod
    def mark_of(pool) -> str:
        """The sign-in mark of a worker pool: it changes when the user signs in again."""
        try:
            return str(get_backend(pool.backend).signin(pool)[0])
        except Exception:  # noqa: BLE001
            return ""

    # ---- files
    def runs(self) -> list[dict]:
        path = self.dir / "runs.jsonl"
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] \
            if path.exists() else []

    def save(self) -> None:
        self.st["pid"] = os.getpid()
        save_state(self.dir, self.st)

    def set_status(self, status: str, message: str) -> None:
        self.st["status"], self.st["message"] = status, message
        self.save()

    def beat(self) -> None:
        self.st["last_beat"] = time.time()
        self.save()

    def notify(self, kind: str, text: str) -> None:
        write_notify(self.dir, self.slug, kind, text)

    def flush_alerts(self) -> None:
        """Tell the user what the driver collected (red tests the factory will not repair), once."""
        alerts, self.driver.alerts = self.driver.alerts, []
        for text in alerts:
            self.notify("suite-red", text)

    def finish(self, status: str, kind: str, text: str) -> int:
        self.notify(kind, text)
        self.set_status(status, f"{kind}: {text}")
        return 0

    def record(self, rec: dict, out: dict) -> None:
        line = {"seq": rec["seq"], "key": rec["key"], "ticket": rec["ticket"], "role": rec["role"],
                "backend": rec["backend"], "pool": rec.get("pool", ""), "worker": rec.get("worker", ""),
                "model": rec["model"], "effort": rec.get("effort"), "attempt": rec["attempt"], **out}
        with open(self.dir / "runs.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        self.st["step"] = None
        self.save()

    def qdir(self, seq: int) -> Path:
        return self.dir / "quarantine" / f"{seq:03d}"

    # ---- start and stop
    def recover(self) -> None:
        """A step still set at startup did not finish cleanly: kill its orphan, quarantine, move on."""
        rec = self.st.get("step")
        if not rec:
            self.recover_script()
            return
        if orphan_alive(rec.get("child_pid", 0), rec.get("child_pgid", 0), rec.get("binary", "")):
            kill_group(rec["child_pgid"])
        moved = self.driver.quarantine(self.qdir(rec["seq"]))
        self.record(rec, {"start": rec.get("started", 0), "end": time.time(), "exit": None, "killed": None,
                          "clean": False, "cost_usd": None, "tokens": None, "quarantined": moved,
                          "outcome": "interrupted"})
        self.seq = max(self.seq, rec["seq"])  # keep every run's seq unique: logs and quarantine are keyed by it

    def recover_script(self) -> None:
        """A suite or verify still marked as running at startup was killed: whatever it left in the tree
        goes to quarantine, or the restart would refuse the dirty tree. A gate is never touched here: its
        ticket's built files are in the tree. Nor is the tree when any ticket stands at its gate."""
        script = self.st.get("script")
        if not isinstance(script, dict) or script.get("kind") not in ("suite", "verify"):
            return
        if any(t["state"] == "gate" for t in self.driver.store.tickets):
            return
        base = str(script.get("key", script["kind"])).replace(":", "-").replace("/", "-") + "-killed"
        n, name = 1, base
        while (self.dir / "quarantine" / name).exists():  # a folder is never reused: a second kill must not overwrite
            n += 1
            name = f"{base}-{n}"
        moved = self.driver.quarantine(self.dir / "quarantine" / name)
        if moved:  # it may be the user's edit: say so
            self.notify("files-moved", f"{len(moved)} file{'' if len(moved) == 1 else 's'} left in the tree by a run "
                        f"that was killed were moved to quarantine/{name} of the state folder "
                        f"({', '.join(moved[:5])}{', ...' if len(moved) > 5 else ''}); an edit of yours may be among them")

    def on_signal(self, signum, frame) -> None:  # noqa: ARG002
        self.stopping = True

    def finish_stopped(self) -> int:
        self.set_status("stopped", "stopped by signal")
        return 0

    # ---- loop
    def run(self) -> int:
        signal.signal(signal.SIGTERM, self.on_signal)
        signal.signal(signal.SIGINT, self.on_signal)
        try:
            self.recover()
            self.driver.require_clean()
        except UsageError as exc:
            print(f"factory: {exc}", file=sys.stderr)
            return 2
        except DriverError as exc:
            return self.finish("needs-user", "driver-error", str(exc))
        self.st["script"] = None
        self.st["status"], self.st["message"] = "running", "started"
        self.beat()
        sessions = 0
        while sessions < self.a.max_steps:
            if self.stopping:
                return self.finish_stopped()
            before = self.seq
            rc = self.iteration()
            if rc is not None:
                return rc
            sessions += self.seq != before
        self.set_status("stopped", f"max-steps {self.a.max_steps} reached")
        return 0

    def sleep_to(self, t: float, backend: str, why: str) -> None:
        self.st["sleep_until"][backend] = t
        self.beat()
        self.set_status("sleeping", f"{why}; resumes {iso(t)}")
        last = time.time()
        while not self.stopping and not pause_requested(self.dir) and time.time() < t:
            if time.time() - last >= self.a.heartbeat_s:
                self.beat()
                last = time.time()
            time.sleep(max(0.0, min(self.a.heartbeat_s, t - time.time(), 1.0)))
        self.st["sleep_until"][backend] = 0
        if pause_requested(self.dir):  # the next iteration() stops the run
            return
        self.set_status("running", "resumed after wait")

    def pause(self) -> int | None:
        """Stop between steps: park the repo, say how to go on. A gate that waits has already run."""
        dest = self.dir / "quarantine" / f"pause-{self.seq:03d}"
        moved = self.driver.park(dest)
        if not pause_requested(self.dir):  # cancelled while parking: the ticket is back to todo, go on
            self.driver.keep_snapshot()  # park() deleted it; config a later kill leaves must not count as the user's
            return None
        text = resume_hint(self.repo, self.slug, self.dir) + (f"; {len(moved)} stray file(s) moved to {dest}" if moved else "")
        return self.finish("paused", "paused", text)

    def iteration(self) -> int | None:
        a = self.a
        try:
            if pause_requested(self.dir) and self.driver.before_work():
                return self.pause()
            step = self.driver.next_step()
        except DriverError as exc:
            return self.finish("needs-user", "driver-error", str(exc))
        if step.kind == "final":
            clear_pause(self.dir)  # nothing is left to pause
            return self.finish("done", "done", step.message)
        if step.kind == "needs-user":
            return self.finish("needs-user", "needs-user", step.message)
        if step.kind in SCRIPT_KINDS:  # a free script check: no session, no pacing
            self.st["script"] = {"key": step.key, "kind": step.kind, "ticket": step.ticket, "started": time.time()}
            self.set_status("running", f"{step.key} {step.kind}")
            try:
                self.driver.run_script(step)
            except DriverError as exc:
                self.st["script"] = None
                return self.finish("needs-user", "driver-error", str(exc))
            self.st["script"] = None
            self.save()
            self.flush_alerts()
            return None
        passed = False  # the senior judge had no pool and another ticket's step was taken instead
        while True:
            failed = self.st["failures"].get(step.key, 0)
            if step.kind == "first-judge" and failed >= min(MAX_FIRST_TRIES, a.max_failures):
                return self.skip_first(step)  # a first opinion is never worth a stop
            if failed >= a.max_failures:
                return self.finish("needs-user", "step-failed",
                                   f"{step.key} failed {failed} times; fix the cause, then run reset")
            try:
                pick = self.book.pick(step.role, self.driver.store.get(step.ticket)["model"] if step.kind == "first-judge" else "")
            except (BackendError, StoreError) as exc:
                return self.finish("needs-user", "backend-error", str(exc))
            self.tell()
            if pick.pool is None and step.kind == "first-judge":
                return self.skip_first(step)  # no ready pool, or none on another model: it never sleeps
            if pick.pool is not None or step.kind != "judge" or passed:
                break
            try:
                other = self.pass_over()
            except DriverError as exc:
                return self.finish("needs-user", "driver-error", str(exc))
            if other is None:
                break
            step, passed = other, True
        pool = pick.pool
        if pool is None:
            return self.no_pool(step, pick)
        worker = pool.backend != "claude"
        try:
            backend = get_backend(pool.backend)
            binary = backend.resolve_binary((pool.binary or None) if worker else (a.claude or pool.binary or None))
            req, timeout_s = self.driver.request(step, pool.backend, pick.ladder)
            cmd = env = iso = None
            if worker:
                iso = isolation.plan(self.repo, self.dir, a.scenarios_dir, pool)
            else:
                cmd = backend.command(binary, req)
                env = backend.env(os.environ, self.config["backends"].get(pool.backend, {}))
                env["FACTORY_ROLE"] = step.role  # real claude ignores it; fake claude picks the role's script
        except (BackendError, DriverError, ValueError) as exc:
            return self.finish("needs-user", "backend-error", str(exc))
        return self.session(step, pool, backend, binary, cmd, env, iso, req, timeout_s)

    # ---- judges
    def skip_first(self, step) -> None:
        """No first opinion (two bad tries, no ready pool, or no other model): the senior judge takes the ticket."""
        try:
            self.driver.store.skip_first_judge(step.ticket)
        except StoreError as exc:
            return self.finish("needs-user", "driver-error", str(exc))
        return None

    def pass_over(self):
        """The senior judge has no pool. While a builder pool is ready, another open ticket's step instead; None
        when none is (the driver says: nothing else open, a repair waits, or more than MAX_PASSED tickets wait)."""
        ready = self.book.pick("builder").pool is not None
        self.tell()
        return self.driver.next_step(pass_judge=True) if ready else None

    # ---- pools
    def todo(self, pool, why: str) -> str:
        """What the user runs (or waits for) to bring a pool back."""
        if why in ("no-sign-in", "signed-out", "pay-as-you-go"):
            var, verb = SIGNIN.get(pool.backend, ("", "sign in"))
            return f"{WHY_TEXT[why]}: {var + '=' if var else ''}{pool.home} {pool.binary or pool.backend} {verb}"
        if why in ("not-verified", "probe-failed"):
            return f"run: python3 -I {HERE / 'doctor.py'} canary {self.repo} --pool {pool.name}"
        return WHY_TEXT.get(why, "see doctor.py check")

    def tell(self) -> None:
        """Tell the user, once each, which pool went off (or kept hitting limits with no reset time)."""
        told = self.book.untold() if self.has_pools else []
        for name, why in told:
            self.notify("pool-off", f"{name}: {why}; {self.todo(self.pools[name], why)}")
        if told:
            self.save()

    def no_pool(self, step, pick) -> int | None:
        """No pool is ready for the step's role: wait for the first one back, or ask the user."""
        names = routes(self.config, step.role)
        if pick.until is not None:
            lead = self.pools[names[0]].backend
            self.sleep_to(pick.until + self.a.reset_slack_s, lead,
                          f"{lead} allowance used up" if len(names) == 1 else f"no pool is ready ({pick.why})")
            return None
        parts = []
        for item in pick.why.split("; "):
            name, _, why = item.partition(" ")
            parts.append(f"{name}: {why}; {self.todo(self.pools[name], why)}" if name in self.pools else item)
        return self.finish("needs-user", "pool-off", " | ".join(parts) or f"no pool is set for {step.role}")

    def rest(self, step, pool, why: str) -> None:
        """After a limit: the next pick may fall back at once; only when no pool is ready the run sleeps.
        The first judge never sleeps: the next iteration skips it when no pool is ready."""
        if step.kind == "first-judge":
            return
        pick = self.book.pick(step.role)
        self.tell()
        if pick.pool is None and pick.until is not None:
            self.sleep_to(pick.until + self.a.reset_slack_s, pool.backend, f"{pool.backend} {why}")

    def log_error(self, pool, seq: int, text: str) -> None:
        line = {"t": time.time(), "pool": pool.name, "seq": seq, "class": classify(text), "text": text[:2000]}
        with open(self.dir / "pool-errors.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")

    def session(self, step, pool, backend, binary, cmd, env, iso, req, timeout_s) -> int | None:
        a = self.a
        name = pool.backend
        worker = name != "claude"
        seq, attempt = self.seq + 1, self.st["failures"].get(step.key, 0) + 1
        fname = f"{seq:03d}-{step.key.replace(':', '-')}-a{attempt}.jsonl"
        hidden = step.kind == "scenarios" and self.driver.flow is not None
        # the scenario writer's stream holds the scenarios' source: it goes beside them, outside
        # the repo, and its path is not recorded in state.json (which sits in the repo)
        log = self.driver.flow.sessions_dir() / fname if hidden else self.dir / "steps" / fname
        lock, parser = None, None
        if worker:
            # a worker never starts unless the lock is proven right now: first try, fallback, retry,
            # trim, after a restart. The pool's own lock is taken after the check (a probe takes it too).
            why = self.book.check(pool)
            if why:
                if why == "in-use":
                    self.book.block(pool.name, self.book.now() + IN_USE_S, "in-use")
                else:
                    self.book.turn_off(pool.name, why, self.mark_of(pool))
                self.tell()
                self.save()
                return None
            lock = lock_pool(pool)
            if lock is None:
                self.book.block(pool.name, self.book.now() + IN_USE_S, "in-use")
                self.save()
                return None
            try:
                launch = backend.launch(binary, pool, iso, req, os.environ, log)
            except (BackendError, OSError, ValueError) as exc:
                lock.close()
                return self.finish("needs-user", "backend-error", str(exc))
            cmd, env, parser = launch.cmd, launch.env, launch.parser
            env["FACTORY_ROLE"] = step.role
        else:
            parser = backend.parser()
        self.seq = seq
        rec = {"key": step.key, "ticket": step.ticket, "role": step.role, "kind": step.kind, "backend": name,
               "pool": pool.name, "worker": f"{name}/{step.ticket}" if worker else "", "model": req.model,
               "effort": req.effort, "attempt": attempt, "seq": seq, "child_pid": 0, "child_pgid": 0,
               "binary": binary, "started": time.time(), "log": "" if hidden else str(log)}
        self.st["step"] = rec
        self.st["status"], self.st["message"] = "running", f"{step.key} on {name} (attempt {attempt})"
        self.beat()
        try:
            try:
                self.driver.prepare(step)  # after state.json holds the step: a kill here is cleaned up by recover()
            except DriverError as exc:
                try:
                    moved = self.driver.quarantine(self.qdir(seq))
                except DriverError:
                    moved = []
                now = time.time()
                self.record(rec, {"start": now, "end": now, "exit": None, "killed": None, "clean": False,
                                  "cost_usd": None, "tokens": None, "quarantined": moved, "outcome": "failed"})
                return self.finish("needs-user", "driver-error", str(exc))
            if self.has_pools and step.kind in ("build", "trim"):  # who builds it now, one save, before the session
                self.driver.store.assign(step.ticket, pool.name, rec["worker"], req.model)

            def on_start(pid: int, pgid: int) -> None:
                rec["child_pid"], rec["child_pgid"], rec["started"] = pid, pgid, time.time()
                self.beat()

            def on_tick() -> str | None:
                if self.stopping:
                    return "signal"
                if time.time() - self.st["last_beat"] >= a.heartbeat_s:
                    self.beat()
                if parser.rejected_at is not None and time.time() - parser.rejected_at >= a.limit_grace_s:
                    return "rate-limited"
                return None

            out = run_step(cmd, Path(step.cwd) if step.cwd else self.repo, env, log, on_start, parser.feed, on_tick,
                           timeout_s, tick_s=min(1.0, a.heartbeat_s))
            res = parser.result(out.exit_code)
        finally:
            if lock is not None:
                lock.close()  # before any later pick: a probe takes this lock too
        self.book.saw(pool.name, res.usage)
        if res.raw_error:
            self.log_error(pool, seq, res.raw_error)
        clean = out.exit_code == 0 and out.killed is None and not res.is_error
        fault = None
        try:
            moved = [] if clean else self.driver.quarantine(self.qdir(seq))
        except DriverError as exc:
            moved, fault = [], exc

        def done(outcome: str) -> None:
            self.record(rec, {"start": out.started, "end": out.ended, "exit": out.exit_code,
                              "killed": out.killed, "clean": clean, "cost_usd": res.cost_usd,
                              "tokens": compact_tokens(res.tokens), "quarantined": moved, "outcome": outcome})

        if self.stopping:
            done("interrupted")
            return self.finish_stopped()
        if fault is not None:
            done("failed")
            return self.finish("needs-user", "driver-error", str(fault))
        try:
            progressed = self.driver.after_session(step, clean, res.final_text)
            self.flush_alerts()
        except DriverError as exc:
            done("failed")
            return self.finish("needs-user", "driver-error", str(exc))
        if res.auth_expired and not clean:
            if worker or len(routes(self.config, step.role)) > 1:  # off until the sign-in changes; another pool may serve
                self.book.turn_off(pool.name, "signed-out", self.mark_of(pool) if worker else "")
                done("auth-expired")
                self.tell()
                return None
            done("auth-expired")
            return self.finish("needs-user", "auth-expired",
                               "login expired; run `claude setup-token` or /login, then restart")
        if progressed:
            self.st["completed"].append(step.key)
            self.st["limit_hits"].pop(step.key, None)
            self.book.progress(pool.name)
            done("progressed")
            return None
        until, hits, now = None, self.st["limit_hits"].get(step.key, 0), int(time.time())
        if res.rate_limited or out.killed == "stopped":
            usage = res.usage or usage_from_json(self.book.entries[pool.name]["usage"])
            until = wait_until(usage, self.book.limits_of(pool.name), now)
            # a worker's reset time counts only from a window that is rejected or over its limit (wait_until)
            if until is None and usage is not None and not worker:
                until = max((w.resets_at for w in usage.windows.values() if w.resets_at > now), default=None)
        if until is None and (res.rate_limited or res.unavailable or out.killed == "stopped") and hits < MAX_BLIND_LIMITS:
            if not self.has_pools:
                self.book.entries[pool.name]["blind"] = hits  # 0.6.0 kept its count per step key, saved
            until = now + self.book.blind_wait(pool.name, a.blind_wait_s)  # 1, 4, 16 times the base, then fail
            self.st["limit_hits"][step.key] = hits + 1
        if step.kind == "first-judge" and until is not None:
            self.st["failures"][step.key] = attempt  # a limit or an outage is one of its MAX_FIRST_TRIES too
        if until is not None:
            self.book.block(pool.name, until, "unavailable" if res.unavailable and not res.rate_limited else "limit")
            done("unavailable" if res.unavailable and not res.rate_limited else "rate-limited")
            self.rest(step, pool, "unavailable" if res.unavailable and not res.rate_limited else "rate limited")
            return None
        self.st["failures"][step.key] = attempt
        done("timeout" if out.killed == "timeout" else "unavailable" if res.unavailable else "failed")
        return None


def apply_overrides(config: dict, a: argparse.Namespace) -> None:
    claude = config["backends"].setdefault("claude", {})
    limits = claude.setdefault("limits", {})
    for key, val in (("five_hour", a.five_hour_max), ("seven_day", a.weekly_max)):
        if val is not None:
            if not 0 <= val <= 1:
                raise BackendError(f"{key} limit must be from 0 to 1")
            limits[key] = val
    if a.limit_wait_ms is not None:
        claude["limit_wait_ms"] = a.limit_wait_ms


def cmd_run(a: argparse.Namespace) -> int:
    try:
        check_repo(Path(a.repo))  # before the lock, so nothing is created in a wrong directory
    except DriverError as exc:
        print(f"factory: {exc}", file=sys.stderr)
        return 2
    d = state_dir(a)
    lock = acquire_lock(d)  # noqa: F841 (held for the process lifetime)
    if lock is None:
        return EXIT_LOCKED
    if pause_requested(d):
        st = load_state(d, a.slug)
        if st["status"] == "paused":  # already parked and told: stay stopped. Anything else goes on to park first.
            return stay_paused(d, st, Path(a.repo).resolve())
    try:
        config = load_config(Path(a.config) if a.config else d / "config.json")
        apply_overrides(config, a)
        dispatcher = Dispatcher(a, config)
    except (BackendError, DriverError) as exc:
        print(f"factory: {exc}", file=sys.stderr)
        return 2
    return dispatcher.run()


def stay_paused(d: Path, st: dict, repo: Path) -> int:
    """A start that finds a run already paused: say so on stderr, start nothing."""
    sys.stderr.write(f"factory {st['slug']}: paused — {resume_hint(repo, st['slug'], d)}\n")
    return 0


def cmd_pause(a: argparse.Namespace) -> int:
    d = state_dir(a)
    if not d.is_dir():
        print(f"factory: no run at {d}", file=sys.stderr)
        return 2
    try:
        st = json.loads((d / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st = st if isinstance(st, dict) else {}
    status = st.get("status")
    if status == "done":
        print("nothing to pause: the run is done")
        return 0
    if status in ("running", "sleeping") and st.get("pausable") is not True:
        print("factory: this run's dispatcher is older than 0.5.0 and cannot pause; reinstall its agent first",
              file=sys.stderr)
        return 2
    request_pause(d)
    step = st.get("step")
    if status == "running" and isinstance(step, dict) and step.get("key"):
        print(f"pause asked: {step['key']} finishes first, then the run stops")
    elif status == "running":
        print("pause asked: the run stops before its next session or verify")
    elif status == "sleeping":
        print("pause asked: the run is waiting and stops within seconds")
    else:
        print("pause asked: no step is running; the run will not start until resume")
    return 0


def cmd_resume(a: argparse.Namespace) -> int:
    print("pause cleared" if clear_pause(state_dir(a)) else "no pause was asked")
    return 0


def cmd_status(a: argparse.Namespace) -> int:
    path = state_dir(a) / "state.json"
    if not path.exists():
        print(f"factory: no state at {path}", file=sys.stderr)
        return 2
    print(path.read_text(encoding="utf-8"), end="")
    return 0


def cmd_reset(a: argparse.Namespace) -> int:
    d = state_dir(a)
    lock = acquire_lock(d)  # noqa: F841
    if lock is None:
        return EXIT_LOCKED
    reopened: list[str] = []
    try:
        if (d / "tickets.json").exists():
            reopened = Store(d / "tickets.json").reopen()
        if (d / "milestones.json").exists():
            reopened += Milestones(d / "milestones.json").reopen()
    except (StoreError, MilestoneError) as exc:
        print(f"factory: {exc}", file=sys.stderr)
        return 2
    st = load_state(d, None)
    for entry in (st.get("pools") or {}).values():  # B4: blocks, waits and told-once marks go; usage and limits stay
        if isinstance(entry, dict):
            entry.update(blocked_until=0, blind=0, why="", off="", off_mark="", told="")
    st.update(failures={}, limit_hits={}, status="stopped",
              message=f"reset: failures cleared, reopened {', '.join(reopened) or 'nothing'}")
    save_state(d, st)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dispatcher.py", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "status", "reset", "pause", "resume"):
        sp = sub.add_parser(name)
        sp.add_argument("repo")
        sp.add_argument("--state-dir")
    r = sub.choices["run"]
    r.add_argument("--slug", required=True)
    r.add_argument("--tickets")
    r.add_argument("--identities")
    r.add_argument("--claude")
    r.add_argument("--config")
    r.add_argument("--five-hour-max", type=float)
    r.add_argument("--weekly-max", type=float)
    r.add_argument("--limit-wait-ms", type=int)
    r.add_argument("--reset-slack-s", type=float, default=60)
    r.add_argument("--step-timeout-s", type=int)
    r.add_argument("--gate-timeout-s", type=float, default=600)
    r.add_argument("--limit-grace-s", type=float, default=120)
    r.add_argument("--max-budget-usd", type=float)
    r.add_argument("--max-failures", type=int, default=3)
    r.add_argument("--blind-wait-s", type=float, default=FALLBACK_WAIT_S,
                   help="first wait after a limit with no known reset time; then 4 and 16 times that")
    r.add_argument("--heartbeat-s", type=float, default=30)
    r.add_argument("--max-steps", type=int, default=50)
    r.add_argument("--scenarios-dir")
    r.add_argument("--suite", help="command that runs every test of the repo; '' = off; default: the factory-app key")
    r.add_argument("--max-tickets", type=int, default=MAX_TICKETS)
    r.add_argument("--max-fix-tickets", type=int, default=MAX_FIX_TICKETS)
    r.add_argument("--max-verify-rounds", type=int, default=MAX_VERIFY_ROUNDS)
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return {"run": cmd_run, "status": cmd_status, "reset": cmd_reset, "pause": cmd_pause,
                "resume": cmd_resume}[a.cmd](a)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
