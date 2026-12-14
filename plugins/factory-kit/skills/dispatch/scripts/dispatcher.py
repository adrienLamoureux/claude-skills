"""factory-kit dispatcher: keeps a campaign loop going, one fresh session per step (contract C5).

A plain loop, no LLM. It derives each step from the campaign driver, runs it on the routed
backend, waits when that backend's allowance is high, survives kill -9 and restart, and
notifies the user when it needs them. State lives in <state-dir> (default <repo>/.factory/).

    python3 -I dispatcher.py run <repo> --slug <slug> [--claude PATH] [--state-dir DIR] ...
    python3 -I dispatcher.py status <repo> [--state-dir DIR]
    python3 -I dispatcher.py reset <repo> [--state-dir DIR]

Exit codes: 0 done / needs the user / stopped, 1 unexpected error, 2 usage or config
error, 75 another dispatcher holds the lock.
Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_dispatcher.py
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from backends import BackendError, StepRequest, get_backend, load_config, route  # noqa: E402
from driver_campaign import DEFAULT_PLUGIN_DIR, CampaignDriver, DriverError  # noqa: E402
from pacing import usage_from_json, usage_to_json, wait_until  # noqa: E402
from runner import kill_group, orphan_alive, run_step  # noqa: E402

EXIT_LOCKED = 75
FALLBACK_WAIT_S = 900  # rate limited, but no usable reset time


def iso(t: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if t is None else t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def state_dir(a: argparse.Namespace) -> Path:
    return Path(a.state_dir) if a.state_dir else Path(a.repo).resolve() / ".factory"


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
          "sleep_until": {}, "usage": {}, "failures": {}, "completed": [], "message": ""}
    path = d / "state.json"
    if path.exists():
        st.update(json.loads(path.read_text(encoding="utf-8")))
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
        self.repo = Path(a.repo).resolve()
        self.dir = state_dir(a)
        plugin = Path(a.campaign_plugin) if a.campaign_plugin else DEFAULT_PLUGIN_DIR
        self.driver = CampaignDriver(self.repo, a.slug, plugin, budget_usd=a.max_budget_usd,
                                     timeout_s=a.step_timeout_s)
        self.st = load_state(self.dir, a.slug)
        self.stopping = False
        self.seq = max([r.get("seq", 0) for r in self.runs()], default=0)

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
        line = f"{iso()} factory {self.slug}: {kind} — {text}\n"
        with open(self.dir / "notify.log", "a", encoding="utf-8") as fh:
            fh.write(line)
        sys.stderr.write(line)
        sys.stderr.flush()

    def finish(self, status: str, kind: str, text: str) -> int:
        self.notify(kind, text)
        self.set_status(status, f"{kind}: {text}")
        return 0

    def record(self, rec: dict, out: dict) -> None:
        line = {"seq": rec["seq"], "key": rec["key"], "backend": rec["backend"], "attempt": rec["attempt"], **out}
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
            return
        if orphan_alive(rec.get("child_pid", 0), rec.get("child_pgid", 0), rec.get("binary", "")):
            kill_group(rec["child_pgid"])
        moved = self.driver.quarantine(rec.get("before", []), self.qdir(rec["seq"]))
        self.record(rec, {"start": rec.get("started", 0), "end": time.time(), "exit": None, "killed": None,
                          "clean": False, "cost_usd": None, "quarantined": moved, "outcome": "interrupted"})
        self.seq = max(self.seq, rec["seq"])  # keep every run's seq unique: logs and quarantine are keyed by it

    def on_signal(self, signum, frame) -> None:  # noqa: ARG002
        self.stopping = True

    def finish_stopped(self) -> int:
        self.set_status("stopped", "stopped by signal")
        return 0

    # ---- loop
    def run(self) -> int:
        signal.signal(signal.SIGTERM, self.on_signal)
        signal.signal(signal.SIGINT, self.on_signal)
        self.recover()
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
        while not self.stopping and time.time() < t:
            if time.time() - last >= self.a.heartbeat_s:
                self.beat()
                last = time.time()
            time.sleep(max(0.0, min(self.a.heartbeat_s, t - time.time(), 1.0)))
        self.st["sleep_until"][backend] = 0
        self.set_status("running", "resumed after wait")

    def iteration(self) -> int | None:
        a = self.a
        try:
            step = self.driver.next_step()
        except DriverError as exc:
            return self.finish("needs-user", "driver-error", str(exc))
        if step.final:
            return self.finish("done", "done", "campaign complete")
        if step.needs_user:
            return self.finish("needs-user", "needs-user", str(step.raw.get("status") or step.name))
        failed = self.st["failures"].get(step.key, 0)
        if failed >= a.max_failures:
            return self.finish("needs-user", "step-failed",
                               f"{step.key} failed {failed} times; fix the cause, then run reset")
        name = route(self.config, step.name)
        try:
            backend = get_backend(name)
            binary = backend.resolve_binary(a.claude if name == "claude" else None)
            cfg = self.config["backends"].get(name, {})
            cmd = backend.command(binary, StepRequest(step.prompt, step.model, step.budget_usd,
                                                      self.driver.extra_args(name)))
            env = backend.env(os.environ, cfg)
        except BackendError as exc:
            return self.finish("needs-user", "backend-error", str(exc))
        limits = cfg.get("limits", backend.default_limits)
        until = wait_until(usage_from_json(self.st["usage"].get(name)), limits, int(time.time()))
        if until is not None:
            self.sleep_to(until + a.reset_slack_s, name, f"{name} allowance used up")
            return None
        return self.session(step, name, backend, binary, cmd, env, limits)

    def session(self, step, name, backend, binary, cmd, env, limits) -> int | None:
        a = self.a
        self.seq += 1
        seq, attempt = self.seq, self.st["failures"].get(step.key, 0) + 1
        log = self.dir / "steps" / f"{seq:03d}-{step.key.replace(':', '-')}-a{attempt}.jsonl"
        rec = {"key": step.key, "name": step.name, "backend": name, "attempt": attempt, "seq": seq,
               "child_pid": 0, "child_pgid": 0, "binary": binary, "started": time.time(), "log": str(log),
               "before": self.driver.snapshot()}
        self.st["step"] = rec
        self.st["status"], self.st["message"] = "running", f"{step.key} on {name} (attempt {attempt})"
        self.beat()
        parser = backend.parser()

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

        out = run_step(cmd, self.repo, env, log, on_start, parser.feed, on_tick, step.timeout_s,
                       tick_s=min(1.0, a.heartbeat_s))
        res = parser.result(out.exit_code)
        if res.usage is not None:
            self.st["usage"][name] = usage_to_json(res.usage)
        clean = out.exit_code == 0 and out.killed is None and not res.is_error
        moved = [] if clean else self.driver.quarantine(rec["before"], self.qdir(seq))

        def done(outcome: str) -> None:
            self.record(rec, {"start": out.started, "end": out.ended, "exit": out.exit_code,
                              "killed": out.killed, "clean": clean, "cost_usd": res.cost_usd,
                              "quarantined": moved, "outcome": outcome})

        if self.stopping:
            done("interrupted")
            return self.finish_stopped()
        try:
            progressed = self.driver.next_step().token != step.token
        except DriverError:
            progressed = False
        if res.auth_expired and not clean:
            done("auth-expired")
            return self.finish("needs-user", "auth-expired",
                               "login expired; run `claude setup-token` or /login, then restart")
        if progressed:
            self.st["completed"].append(step.key)
            done("progressed")
            return None
        if res.rate_limited or out.killed == "stopped":
            done("rate-limited")
            usage = res.usage or usage_from_json(self.st["usage"].get(name))
            now = int(time.time())
            until = wait_until(usage, limits, now)
            if until is None and usage is not None:
                until = max((w.resets_at for w in usage.windows.values() if w.resets_at > now), default=None)
            self.sleep_to((until or now + FALLBACK_WAIT_S) + a.reset_slack_s, name, f"{name} rate limited")
            return None
        self.st["failures"][step.key] = attempt
        done("timeout" if out.killed == "timeout" else "failed")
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
    d = state_dir(a)
    lock = acquire_lock(d)  # noqa: F841 (held for the process lifetime)
    if lock is None:
        return EXIT_LOCKED
    try:
        config = load_config(Path(a.config) if a.config else d / "config.json")
        apply_overrides(config, a)
    except BackendError as exc:
        print(f"factory: {exc}", file=sys.stderr)
        return 2
    return Dispatcher(a, config).run()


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
    st = load_state(d, None)
    st.update(failures={}, status="stopped", message="reset: failures cleared")
    save_state(d, st)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dispatcher.py", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "status", "reset"):
        sp = sub.add_parser(name)
        sp.add_argument("repo")
        sp.add_argument("--state-dir")
    r = sub.choices["run"]
    r.add_argument("--slug", required=True)
    r.add_argument("--claude")
    r.add_argument("--config")
    r.add_argument("--campaign-plugin")
    r.add_argument("--five-hour-max", type=float)
    r.add_argument("--weekly-max", type=float)
    r.add_argument("--limit-wait-ms", type=int)
    r.add_argument("--reset-slack-s", type=float, default=60)
    r.add_argument("--step-timeout-s", type=int, default=1800)
    r.add_argument("--limit-grace-s", type=float, default=120)
    r.add_argument("--max-budget-usd", type=float)
    r.add_argument("--max-failures", type=int, default=3)
    r.add_argument("--heartbeat-s", type=float, default=30)
    r.add_argument("--max-steps", type=int, default=50)
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return {"run": cmd_run, "status": cmd_status, "reset": cmd_reset}[a.cmd](a)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
