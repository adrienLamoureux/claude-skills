#!/usr/bin/env python3
"""A hold that ends by itself (the dispatcher waits in its own process), keeping the Mac awake while it works, and
running a command that cannot outlive the process that asked for it.

Usage, from `supervised()` only: hold.py <parent pid> <stop flag> <command ...>

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Set

UNKNOWN_WAIT_S, MARGIN_S, MAX_WAIT_S = 300, 60, 1800
POLL_S, BEAT_S = 2, 20
CAFFEINATE = "/usr/bin/caffeinate"
STOP_TIMEOUT_S = 5
STOP_FLAG = "stop"  # in the contractor's folder: a pause or a signal was asked
WATCH_S, KILL_S, PS_TIMEOUT_S = 0.2, 1, 10
CWD_TIMEOUT_S = 2
DRAIN_S, DRAIN_MIN_S = 3, 0.3  # for the output of an ended command, which a child of its own may still hold open
CHUNK = 65536
ENDED = 128 + signal.SIGTERM  # the exit code of a command that was ended before it was done


def wait_s(until: Optional[float], now: float) -> float:
    """How long to wait before deciding again: just past a known reset, never more than half an hour."""
    if until is None or until <= now:
        return UNKNOWN_WAIT_S
    return min(until - now + MARGIN_S, MAX_WAIT_S)


def wait(
    seconds: float, *, beat: Callable[[], None], stop: Callable[[], bool],
    sleep: Callable[[float], None] = time.sleep, wall: Callable[[], float] = time.time,
    mono: Callable[[], float] = time.monotonic,
) -> bool:
    """False when `stop()` is true. The time has passed when either clock says so: the monotonic one stands still
    while the Mac sleeps, and the wall clock can be set back."""
    def since(mark: tuple) -> float:
        return max(wall() - mark[0], mono() - mark[1])

    started = beaten = (wall(), mono())
    while not stop():
        if since(beaten) >= BEAT_S:  # before the end check, so a Mac that wakes reports at once
            beat()
            beaten = (wall(), mono())
        if since(started) >= seconds:
            return True
        sleep(POLL_S)
    return False


class Awake:
    """`caffeinate` for as long as this process lives, only on macOS with FACTORY_KEEP_AWAKE=1. A hold stops it."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None

    def start(self) -> None:
        if self._proc or sys.platform != "darwin" or os.environ.get("FACTORY_KEEP_AWAKE") != "1":
            return
        try:
            self._proc = subprocess.Popen(
                [CAFFEINATE, "-is", "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            print(f"factory: cannot keep the Mac awake: {exc}", file=sys.stderr)

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


# ---- A command that cannot outlive whoever asked for it --------------------------------------------


def supervised(flag: Path) -> List[str]:
    """Command prefix. What follows runs in a process group of its own, which is ended, with what it started, when the
    command ends, when this process is gone (also by SIGKILL), on SIGTERM, or when `flag` appears. When the command runs
    in a folder below the flag's, what still works in that folder is ended too. Its output is passed on, and waited for
    only a few seconds after it ends."""
    return [sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(os.getpid()), str(flag)]


@contextmanager
def flagged(stop: Callable[[], bool], flag: Path) -> Iterator[None]:
    """While inside, `flag` appears as soon as `stop()` is true, which ends what `supervised(flag)` runs."""
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.unlink(missing_ok=True)
    done = threading.Event()

    def watch() -> None:
        while not done.wait(WATCH_S):
            if stop():
                flag.touch()
                return

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
        flag.unlink(missing_ok=True)


def _send(group: int, sig: int) -> bool:
    try:
        os.killpg(group, sig)
    except OSError:
        return False
    return True


def _groups_below(root: int) -> Set[int]:
    """The process groups of everything `root` started, as far as the chain of parents still shows it."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid="], capture_output=True, text=True,
                             timeout=PS_TIMEOUT_S, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    children: dict = {}
    for line in out.splitlines():
        pid, parent, group = map(int, line.split())
        children.setdefault(parent, []).append((pid, group))
    todo, groups = [root], set()
    while todo:
        for pid, group in children.get(todo.pop(), []):
            todo.append(pid)
            groups.add(group)
    return groups


def _working_in() -> list:
    """(process group, working folder) of every process of this user that the system shows."""
    if sys.platform.startswith("linux"):
        found = []
        for name in filter(str.isdigit, os.listdir("/proc")):
            try:
                found.append((os.getpgid(int(name)), os.readlink(f"/proc/{name}/cwd")))
            except OSError:
                pass
        return found
    try:
        out = subprocess.run(["/usr/sbin/lsof", "-a", "-u", str(os.getuid()), "-d", "cwd", "-F", "pgn"],
                             capture_output=True, text=True, errors="replace", timeout=CWD_TIMEOUT_S).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found, group = [], 0
    for line in out.splitlines():
        if line[:1] == "g":
            group = int(line[1:])
        elif line[:1] == "n":
            found.append((group, line[1:]))
    return found


def _groups_in(folder: str) -> Set[int]:
    """The groups of what works in `folder`: it finds a child that left the command's group and lost its parent."""
    return {group for group, cwd in _working_in() if group > 1 and (cwd == folder or cwd.startswith(folder + os.sep))}


def _end(proc: subprocess.Popen, folder: str) -> None:
    """The command's group and those of what it started: looked for first, as an orphan no longer shows a parent.
    `folder` is the run's own, or "" when it has none."""
    groups = {proc.pid} | _groups_below(os.getpid()) | (_groups_in(folder) if folder else set())
    groups -= {os.getpgrp()}
    for sig in (signal.SIGTERM, signal.SIGKILL):
        left = [group for group in groups if _send(group, sig)]
        until = time.monotonic() + KILL_S
        while left and time.monotonic() < until:
            time.sleep(0.05)
            proc.poll()  # reaped: a zombie would keep its group
            left = [group for group in left if _send(group, 0)]
    proc.wait()


def _relay(source: int, target: int) -> threading.Thread:
    """Pass the command's output on. What it started holds this pipe, never the one of whoever asked."""
    def copy() -> None:
        try:
            for chunk in iter(lambda: os.read(source, CHUNK), b""):
                while chunk:
                    chunk = chunk[os.write(target, chunk):]
        except OSError:
            pass  # nobody reads any more

    thread = threading.Thread(target=copy, daemon=True)
    thread.start()
    return thread


def _drain(relays: List[threading.Thread], over: Callable[[], bool]) -> None:
    started = time.monotonic()
    while any(t.is_alive() for t in relays):
        spent = time.monotonic() - started
        if spent >= DRAIN_S or (spent >= DRAIN_MIN_S and over()):
            return
        time.sleep(0.05)


def supervise(args: List[str]) -> int:
    parent, flag, command = int(args[0]), args[1], args[2:]
    asked: List[int] = []
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda signum, frame: asked.append(signum))

    def over() -> bool:
        return bool(asked) or os.getppid() != parent or os.path.exists(flag)

    if over():
        return ENDED
    here = os.getcwd()
    folder = here if here.startswith(os.path.realpath(os.path.dirname(flag)) + os.sep) else ""
    merged = os.path.sameopenfile(1, 2)  # then one pipe, so that the two keep their order
    try:
        proc = subprocess.Popen(command, start_new_session=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT if merged else subprocess.PIPE)
    except OSError as exc:
        print(f"factory: {command[0]} could not start: {exc}", file=sys.stderr)
        return 127
    relays = [_relay(pipe.fileno(), target) for pipe, target in ((proc.stdout, 1), (proc.stderr, 2)) if pipe]
    code = None
    try:
        while code is None and not over():
            try:
                code = proc.wait(timeout=WATCH_S)
            except subprocess.TimeoutExpired:
                pass
    finally:
        _end(proc, folder)
        _drain(relays, over)
    return ENDED if code is None else code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(supervise(sys.argv[1:]))
