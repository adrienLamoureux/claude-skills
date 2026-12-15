"""One supervised child process, backend-agnostic.

Runs a command in its own session and process group, streams its stdout line
by line to a log file and a callback, ticks a supervisor callback, and kills
the whole group on timeout or on request. It knows nothing about any backend.

Run command (self-check is in the test file):
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_runner.py
"""
from __future__ import annotations

import os
import selectors
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

READ_SIZE = 65536
POLL_S = 0.05


@dataclass
class RunOutcome:
    exit_code: int | None   # None when we killed it
    killed: str | None      # None | "timeout" | "stopped"
    reason: str             # on_tick's reason when killed == "stopped", else ""
    pid: int
    started: float
    ended: float


def _group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _reap(pid: int) -> None:
    """Reap pid when it is our own zombie child, so its group can disappear."""
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass


def _reap_wait(pid: int, wait_s: float = 2.0) -> None:
    """Reap our own child pid, waiting briefly for a process that is still exiting."""
    end = time.monotonic() + wait_s
    while True:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return
        if done or time.monotonic() >= end:
            return
        time.sleep(POLL_S)


def kill_group(pgid: int, grace_s: float = 10.0) -> None:
    """SIGTERM the group, SIGKILL after grace_s. A dead group is ignored."""
    if pgid <= 0:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        _reap(pgid)
        if not _group_exists(pgid):
            _reap_wait(pgid)  # a dying or zombie-only group reads as gone; reap it
            return
        time.sleep(POLL_S)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return
    end = time.monotonic() + 5.0
    while time.monotonic() < end:
        _reap(pgid)
        if not _group_exists(pgid):
            _reap_wait(pgid)  # a dying or zombie-only group reads as gone; reap it
            return
        time.sleep(POLL_S)


def orphan_alive(pid: int, pgid: int, binary: str) -> bool:
    """True when the group exists and `pid` still runs a command naming `binary`."""
    if pid <= 0 or pgid <= 0:
        return False
    if not _group_exists(pgid):
        return False
    try:
        proc = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    return Path(binary).name in proc.stdout


class _LineSink:
    """Splits a byte stream on b"\\n", logs each line, hands it to on_line."""

    def __init__(self, log, on_line: Callable[[str], None]) -> None:
        self.log = log
        self.on_line = on_line
        self.buf = b""

    def _emit(self, raw: bytes) -> None:
        text = raw.decode("utf-8", errors="replace")
        self.log.write(text + "\n")
        self.log.flush()
        self.on_line(text)

    def feed(self, data: bytes) -> None:
        self.buf += data
        while True:
            idx = self.buf.find(b"\n")
            if idx < 0:
                return
            raw, self.buf = self.buf[:idx], self.buf[idx + 1:]
            self._emit(raw)

    def close(self) -> None:
        if self.buf:
            raw, self.buf = self.buf, b""
            self._emit(raw)


def run_step(args: list[str], cwd: Path, env: dict[str, str], log_path: Path,
             on_start: Callable[[int, int], None],
             on_line: Callable[[str], None],
             on_tick: Callable[[], str | None],
             timeout_s: float, tick_s: float = 1.0,
             kill_grace_s: float = 10.0) -> RunOutcome:
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    err_path = log_path.with_suffix(".stderr")
    started = time.time()
    t0 = time.monotonic()
    deadline = t0 + timeout_s
    killed: str | None = None
    reason = ""
    with open(log_path, "w", encoding="utf-8") as log, open(err_path, "wb") as err:
        proc = subprocess.Popen(args, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=err, start_new_session=True)
        pid = proc.pid
        pgid = pid  # start_new_session makes the child its own group leader
        sel = selectors.DefaultSelector()
        sink = _LineSink(log, on_line)
        fd = proc.stdout.fileno()
        eof = False
        try:
            on_start(pid, pgid)
            sel.register(fd, selectors.EVENT_READ)
            last_tick = time.monotonic()
            while not eof:
                now = time.monotonic()
                wait = max(0.0, min(tick_s, deadline - now, last_tick + tick_s - now))
                ready = sel.select(timeout=wait)
                if ready:
                    data = os.read(fd, READ_SIZE)
                    if data:
                        sink.feed(data)
                    else:
                        eof = True
                        break
                elif proc.poll() is not None:
                    # child gone but a grandchild may hold the pipe: drain once, then stop
                    while sel.select(timeout=0):
                        data = os.read(fd, READ_SIZE)
                        if not data:
                            break
                        sink.feed(data)
                    eof = True
                    break
                now = time.monotonic()
                if now >= deadline:
                    killed = "timeout"
                    break
                if now - last_tick >= tick_s:
                    last_tick = now
                    stop = on_tick()
                    if stop:
                        killed, reason = "stopped", str(stop)
                        break
            # stdout closed: keep supervising until the process itself exits
            while killed is None and proc.poll() is None:
                time.sleep(min(POLL_S, tick_s))
                now = time.monotonic()
                if now >= deadline:
                    killed = "timeout"
                elif now - last_tick >= tick_s:
                    last_tick = now
                    stop = on_tick()
                    if stop:
                        killed, reason = "stopped", str(stop)
        except BaseException:
            kill_group(pgid, kill_grace_s)
            _wait(proc)
            raise
        finally:
            sel.close()
        if killed:
            kill_group(pgid, kill_grace_s)
            _drain(fd, sink)
        code = _wait(proc)
        sink.close()
        proc.stdout.close()
    return RunOutcome(exit_code=None if killed else code, killed=killed, reason=reason,
                      pid=pid, started=started, ended=time.time())


def _drain(fd: int, sink: _LineSink) -> None:
    """Read what the dead child left in the pipe, without ever blocking."""
    end = time.monotonic() + 2.0
    sel = selectors.DefaultSelector()
    sel.register(fd, selectors.EVENT_READ)
    try:
        while time.monotonic() < end and sel.select(timeout=0.1):
            data = os.read(fd, READ_SIZE)
            if not data:
                break
            sink.feed(data)
    finally:
        sel.close()


def _wait(proc: subprocess.Popen) -> int | None:
    try:
        return proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.wait()
