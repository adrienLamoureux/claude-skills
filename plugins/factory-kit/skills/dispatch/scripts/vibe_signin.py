#!/usr/bin/env python3
"""Sign the factory's Vibe in again without a terminal: Vibe's own editor program (`vibe-acp`) opens Mistral's page in the
default browser and saves the answer. No AI takes part, and nothing is typed or clicked here: what Mistral asks for on
its page is for the user.

Usage: vibe_signin.py [<vibe-acp>]    sign in now; prints one line, exit 0 when a new sign-in was saved
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capacity  # noqa: E402
from handoff import strip_env  # noqa: E402
from launchd_common import factory_home  # noqa: E402

TRIES_FILE = "vibe-signin.json"  # when a page was opened; locked for as long as one is open
LIMIT_S = 330  # Vibe itself waits 300 s for the browser
AGAIN_S, MAX_A_DAY = 21600, 3
NEW = ".sign-in-"
NOTICE = (f"Vibe's sign-in page is opening in your browser. It may finish alone; if it asks for something, finish it there "
          f"within 5 minutes. Or, in a terminal, run: {capacity.SIGN_IN}")


def program(vibe: str) -> str:
    """vibe-acp next to the vibe program, or "" when there is none."""
    found = os.path.join(os.path.dirname(vibe), "vibe-acp") if vibe else ""
    return found if found and os.path.isfile(found) and os.access(found, os.X_OK) else ""


def _locked(home: Path) -> Optional[int]:
    """The tries file, locked: None while a page is open."""
    home.mkdir(parents=True, exist_ok=True)
    fd = os.open(home / TRIES_FILE, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def running() -> bool:
    """A page is open and waits for an answer."""
    if not (factory_home() / TRIES_FILE).exists():
        return False
    fd = _locked(factory_home())
    if fd is not None:
        os.close(fd)
    return fd is None


def start(acp: str, refused_at: Optional[float], now: float) -> bool:
    """Open the page in the background, for every product at once: one at a time, one per refusal (or every 6 hours),
    3 in 24 hours. True when this call opened it."""
    fd = _locked(factory_home()) if acp else None
    if fd is None:
        return False
    try:
        try:
            tries = [t for t in json.loads(os.pread(fd, 4096, 0) or b"[]") if now - 86400 < t <= now]
        except (ValueError, TypeError):
            tries = [now] * MAX_A_DAY  # nobody knows how many there were: none for a day
            _write(fd, tries)
        if len(tries) >= MAX_A_DAY or (tries and now - tries[-1] < AGAIN_S and (refused_at or 0) <= tries[-1]):
            return False
        _write(fd, tries + [now])
        subprocess.Popen(  # it keeps the lock through the inherited file, and ends by itself
            [sys.executable, "-I", str(Path(__file__).resolve()), acp], pass_fds=[fd], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    finally:
        os.close(fd)


def _write(fd: int, tries: List[float]) -> None:
    os.ftruncate(fd, 0)
    os.pwrite(fd, json.dumps(tries).encode(), 0)


def _lock(home: Path) -> List[str]:
    """No Keychain and no other Vibe sign-in: Vibe may tidy up one that it finds there, and that one is the user's.
    macOS's `security` may start, since Vibe crashes without it, but finds the Keychain's files closed."""
    quote = lambda p: json.dumps(os.path.realpath(p), ensure_ascii=False)  # noqa: E731
    mine = Path.home()
    return ["/usr/bin/sandbox-exec", "-p", f"""(version 1)
(allow default)
(deny file-read-data file-write* (subpath {quote(mine / 'Library/Keychains')}) (subpath {quote(mine / '.vibe')}))
(allow file-read-data file-write* (subpath {quote(home)}))"""]


def sign_in(acp: str, limit_s: float = LIMIT_S) -> bool:
    """True when a new sign-in was saved. It is made in a new folder and then moved into place: Vibe opens no page while it
    holds an old one, even one that Mistral refuses, and a try that fails leaves everything as it was."""
    home = capacity.vibe_home()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    for old in home.glob(f"{NEW}*"):  # of a try that was killed
        with suppress(OSError):
            if time.time() - old.stat().st_mtime > 3600:
                shutil.rmtree(old)
    with tempfile.TemporaryDirectory(prefix=NEW, dir=home) as tmp:
        new = Path(tmp)
        _ask(acp, new, limit_s)
        if not (new / "oidc_tokens.json").is_file():
            return False
        for name in ("auth_mechanism.json", "oidc_tokens.json"):  # the sign-in last: its date says that it is all there
            with suppress(FileNotFoundError):
                os.replace(new / name, home / name)
        os.utime(home / "oidc_tokens.json")
    return True


def _ask(acp: str, home: Path, limit_s: float) -> None:
    """Vibe's own sign-in, saved in `home`. What Vibe answers is not shown."""
    env = {**strip_env(os.environ), "VIBE_HOME": str(home), "VIBE_TOKEN_STORE": "file", "VIBE_ENABLE_TELEMETRY": "false",
           "VIBE_ENABLE_UPDATE_CHECKS": "false"}
    env["PATH"] = os.pathsep.join([env.get("PATH", ""), "/usr/bin", "/bin"])
    with subprocess.Popen([*_lock(home), acp], cwd=home, env=env, start_new_session=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:

        def end() -> None:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)

        timer = threading.Timer(limit_s, end)
        timer.daemon = True
        timer.start()
        try:
            for number, (method, params) in enumerate((
                    ("initialize", {"protocolVersion": 1, "clientCapabilities": {}}),
                    ("authenticate", {"methodId": "browser-auth"})), 1):
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}).encode() + b"\n")
                proc.stdin.flush()
                if not _answered(proc.stdout, number):
                    break
        except OSError:
            pass  # it went away
        finally:
            timer.cancel()
            end()
            with suppress(OSError):
                proc.stdin.close()


def _answered(lines: object, number: int) -> bool:
    for line in lines:
        with suppress(ValueError):
            said = json.loads(line)
            if isinstance(said, dict) and said.get("id") == number and "method" not in said:
                return "error" not in said
    return False


def main(argv: Optional[List[str]] = None) -> int:
    given = sys.argv[1:] if argv is None else argv
    acp = given[0] if given else program(shutil.which("vibe") or "")
    if not acp:
        print("vibe_signin: vibe-acp was not found", file=sys.stderr)
        return 1
    ok = sign_in(acp)
    print("Vibe is signed in for the factory." if ok else f"No new sign-in was saved. In a terminal, run: {capacity.SIGN_IN}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
