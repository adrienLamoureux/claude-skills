#!/usr/bin/env python3
"""Install, remove and inspect the per-product launchd agent that runs the factory dispatcher.

install copies the skill outside protected folders, writes the plist, loads it, and swaps a
running agent only at a step boundary. resume cancels a pause or restarts a paused run. Every
launchctl call goes through launchd_common.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import plistlib
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import launchd_files as lf  # noqa: E402
from pause import clear_pause, pause_requested  # noqa: E402
from launchd_common import (SLUG_RE, agent_info, copy_dir, factory_home, label_for, logs_dir,  # noqa: E402
                            plist_path, read_state, run_launchctl, service, domain, utc_iso)

UNLOAD_TIMEOUT_S = 30


class Usage(Exception):
    """Bad invocation: exit 2."""


class Failed(Exception):
    """launchctl failed, agent did not (un)load, or the swap timed out: exit 1."""


class Parser(argparse.ArgumentParser):
    def error(self, message: str):  # noqa: D401
        raise Usage(message)


def build_parser() -> argparse.ArgumentParser:
    p = Parser(prog="launchd.py", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=Parser)

    def swap(sp):
        sp.add_argument("--now", action="store_true", help="stop a running agent without waiting")
        sp.add_argument("--swap-poll-s", type=float, default=5)
        sp.add_argument("--swap-timeout-s", type=float, default=3600)

    i = sub.add_parser("install")
    i.add_argument("repo")
    i.add_argument("--slug", required=True)
    i.add_argument("--claude")
    i.add_argument("--python")
    i.add_argument("--path")
    i.add_argument("--dry-run", action="store_true")
    swap(i)
    u = sub.add_parser("uninstall")
    u.add_argument("--slug", required=True)
    swap(u)
    s = sub.add_parser("status")
    s.add_argument("--slug", required=True)
    r = sub.add_parser("resume")
    r.add_argument("repo")
    r.add_argument("--slug", required=True)
    r.add_argument("--wait-s", type=float, default=20)
    r.add_argument("--poll-s", type=float, default=0.5)
    return p


def plist_info(label: str) -> tuple[Path | None, Path | None]:
    """(repo, copy) read from the installed plist; None for what is not there."""
    try:
        data = plistlib.loads(plist_path(label).read_bytes())
    except (OSError, ValueError):
        return None, None
    repo = data.get("WorkingDirectory")
    copy = None
    for arg in data.get("ProgramArguments") or []:
        if isinstance(arg, str) and Path(arg).name == lf.WRAPPER.name:
            copy = Path(arg).parent.parent
    return (Path(repo) if isinstance(repo, str) else None), copy


def step_key(state: dict) -> str | None:
    step = state.get("step")
    return step.get("key") if isinstance(step, dict) else None


def stop_agent(label: str, repo: Path | None, *, now: bool, poll_s: float, timeout_s: float) -> bool:
    """Safe stop. Returns True if an agent was loaded and is now unloaded; raises Failed."""
    info = agent_info(label)
    if not info["loaded"]:
        return False
    state = read_state(repo) if repo else {}
    key = step_key(state)
    if not now and info["pid"] is not None and state.get("status") == "running" and key:
        print(f"waiting for {label} to finish step {key} (up to {timeout_s:g} s)", flush=True)
        deadline = time.monotonic() + timeout_s
        while True:
            time.sleep(poll_s)
            state = read_state(repo)
            if step_key(state) != key or state.get("status") != "running":
                break
            if agent_info(label)["pid"] is None:
                break
            if time.monotonic() >= deadline:
                raise Failed(f"timed out after {timeout_s:g} s waiting for {label} to finish "
                             f"step {key}; nothing changed (use --now to stop it anyway)")
    run_launchctl("bootout", service(label))
    end = time.monotonic() + UNLOAD_TIMEOUT_S
    while agent_info(label)["loaded"]:
        if time.monotonic() >= end:
            raise Failed(f"{label} is still loaded {UNLOAD_TIMEOUT_S} s after bootout")
        time.sleep(0.2)
    return True


def resolve_claude(arg: str | None) -> str:
    cands = [arg] if arg else [shutil.which("claude"), str(Path.home() / ".local" / "bin" / "claude")]
    for c in cands:
        if c and Path(c).is_file():
            return c
    raise Usage(f"no claude binary found ({arg or 'PATH, ~/.local/bin/claude'}); pass --claude PATH")


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def validate_run_flags(repo: Path, slug: str, run_flags: list[str]) -> None:
    """Parse the flags with the dispatcher's own parser so a typo fails here, not in the agent."""
    import dispatcher  # noqa: PLC0415 (only install needs it)
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            ns = dispatcher.build_parser().parse_args(["run", str(repo), "--slug", slug, *run_flags])
    except SystemExit as exc:
        lines = err.getvalue().strip().splitlines()
        raise Usage(f"invalid dispatcher run flags: {lines[-1] if lines else 'rejected by dispatcher.py'}") from exc
    # argparse accepts shortened names (--state, --sl), which the raw-string check cannot see
    if getattr(ns, "state_dir", None) is not None:
        raise Usage("the state dir is fixed to <repo>/.factory; do not pass --state-dir after '--'")
    if ns.slug != slug:
        raise Usage(f"--slug after '--' ({ns.slug!r}) differs from --slug {slug!r}; pass it once, before '--'")


def check_copy_paths(skill: Path, copy: Path) -> None:
    """Refuse an install whose skill source overlaps the copy or lives under the factory home."""
    src, dest, fh = skill.resolve(), copy.resolve(), factory_home().resolve()
    if dest == src or src in dest.parents or dest in src.parents:
        raise Usage(f"copy destination {dest} and source {src} must not overlap")
    if src == fh or fh in src.parents:
        raise Usage(f"run install from the plugin checkout, not from a copy under {fh} (found {src})")


def cmd_install(a: argparse.Namespace, run_flags: list[str]) -> int:
    repo = Path(a.repo).resolve()
    if not (repo / ".git").exists():
        raise Usage(f"{repo} is not a git repository (no .git)")
    err = lf.check_run_flags(run_flags)
    if err:
        raise Usage(err)
    validate_run_flags(repo, a.slug, run_flags)
    home = Path.home()
    python = a.python or sys.executable
    if not Path(python).is_file():
        raise Usage(f"python {python} is not a file")
    for p in (repo, Path(python), factory_home()):
        reason = lf.protected_reason(p, home)
        if reason:
            raise Usage(reason)
    claude = resolve_claude(a.claude)
    label, skill = label_for(a.slug), HERE.parent
    copy = copy_dir(a.slug, lf.plugin_version(skill))
    check_copy_paths(skill, copy)
    logs = logs_dir(repo)
    path = a.path or lf.agent_path(claude, python, shutil.which("node"))
    plist = lf.build_plist(label=label, slug=a.slug, repo=repo, copy=copy, logs=logs, python=python,
                           claude=claude, path=path, home=home, run_flags=run_flags)
    data = lf.render(plist)
    if a.dry_run:
        print(data.decode("utf-8"), end="")
        print(f"copy: {copy}")
        print(f"logs: {logs}")
        return 0
    old_repo, _ = plist_info(label)
    stop_agent(label, old_repo or repo, now=a.now, poll_s=a.swap_poll_s, timeout_s=a.swap_timeout_s)
    try:
        lf.copy_skill(skill, copy, label=label, version=lf.plugin_version(skill),
                      commit=lf.source_commit(skill), now=utc_iso())
    except ValueError as exc:
        raise Usage(str(exc)) from exc
    logs.mkdir(parents=True, exist_ok=True)
    target = plist_path(label)
    write_atomic(target, data)
    proc = run_launchctl("bootstrap", domain(), str(target))
    if proc is None or proc.returncode != 0:
        detail = "launchctl not runnable" if proc is None else (proc.stderr.strip() or f"exit {proc.returncode}")
        raise Failed(f"launchctl bootstrap failed: {detail}")
    if not agent_info(label)["loaded"]:
        raise Failed(f"{label} did not load after bootstrap")
    print(f"installed {label}")
    print(f"plist: {target}")
    print(f"copy: {copy}")
    print(f"logs: {logs}")
    print(f"track: python3 -I {HERE / 'track.py'} wait {repo}")
    if pause_requested(repo / ".factory"):
        print(f"paused: this run stays paused until launchd.py resume {repo} --slug {a.slug}")
    return 0


def cmd_uninstall(a: argparse.Namespace) -> int:
    label = label_for(a.slug)
    repo, copy = plist_info(label)
    stopped = stop_agent(label, repo, now=a.now, poll_s=a.swap_poll_s, timeout_s=a.swap_timeout_s)
    target = plist_path(label)
    had_plist = target.is_file()
    target.unlink(missing_ok=True)
    if not stopped and not had_plist:
        print(f"nothing to remove for {label}")
        return 0
    print(f"removed {label}")
    if copy is not None and copy.exists():
        print(f"copy kept: {copy}")
    return 0


def cmd_status(a: argparse.Namespace) -> int:
    label = label_for(a.slug)
    repo, copy = plist_info(label)
    print(json.dumps({**agent_info(label), "label": label, "plist_path": str(plist_path(label)),
                      "repo": str(repo) if repo else None, "copy": str(copy) if copy else None}))
    return 0


def pid_alive(pid: object) -> bool:
    """True when a process with this pid exists (signal 0 sends nothing)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # PermissionError: the process exists
        return True
    return True


def cmd_resume(a: argparse.Namespace) -> int:
    """Cancel a pause, or clear it and start a stopped run again (kickstart)."""
    repo = Path(a.repo).resolve()
    if not (repo / ".factory").is_dir():
        raise Usage(f"no .factory in {repo}")
    label = label_for(a.slug)
    plist_repo, _ = plist_info(label)
    if plist_repo is not None and plist_repo.resolve() != repo:
        raise Usage(f"{label} is installed for {plist_repo}, not {repo}")
    if read_state(repo).get("status") == "done":
        print("nothing to resume: the run is done")
        return 0
    clear_pause(repo / ".factory")
    time.sleep(a.poll_s)  # a dispatcher that is stopping can save its status first
    state, info = read_state(repo), agent_info(label)
    cancelled = "pause cancelled: the run goes on"
    if not info["loaded"]:
        print(cancelled if state.get("status") in ("running", "sleeping") and pid_alive(state.get("pid")) else
              f"pause cleared; no launchd agent {label} is loaded: start the run again the way you started it")
        return 0
    deadline = time.monotonic() + a.wait_s
    while info["pid"] is not None:  # kickstart does nothing to a live job
        if state.get("status") in ("running", "sleeping"):
            print(cancelled)
            return 0
        if time.monotonic() >= deadline:
            raise Failed(f"{label} (pid {info['pid']}) did not exit within {a.wait_s:g} s")
        time.sleep(a.poll_s)
        state, info = read_state(repo), agent_info(label)
    beat = state.get("last_beat")
    proc = run_launchctl("kickstart", service(label))
    if proc is None or proc.returncode != 0:
        detail = "launchctl not runnable" if proc is None else (proc.stderr.strip() or f"exit {proc.returncode}")
        raise Failed(f"launchctl kickstart failed: {detail}")
    deadline = time.monotonic() + a.wait_s
    while time.monotonic() < deadline:
        time.sleep(a.poll_s)
        state = read_state(repo)
        if state.get("last_beat") != beat:
            print(f"resumed {label}: {state.get('status')}")
            return 0
    info = agent_info(label)
    if info["pid"] is not None:
        print(f"started {label}; it has not reported yet")
        return 0
    raise Failed(f"{label} started but did not get going (last exit code {info['last_exit']}); "
                 f"see {logs_dir(repo) / 'dispatcher.err.log'}")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    run_flags: list[str] = []
    if "--" in args:
        i = args.index("--")
        args, run_flags = args[:i], args[i + 1:]
    try:
        a = build_parser().parse_args(args)
        if not SLUG_RE.match(a.slug):
            raise Usage(f"slug {a.slug!r} must match {SLUG_RE.pattern}")
        if run_flags and a.cmd != "install":
            raise Usage(f"{a.cmd} takes no arguments after '--'")
        if a.cmd == "install":
            return cmd_install(a, run_flags)
        return {"uninstall": cmd_uninstall, "status": cmd_status, "resume": cmd_resume}[a.cmd](a)
    except Usage as exc:
        print(f"launchd: {exc}", file=sys.stderr)
        return 2
    except Failed as exc:
        print(f"launchd: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
