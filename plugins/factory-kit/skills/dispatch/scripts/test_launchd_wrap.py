"""Tests for launchd_wrap.py: a fake dispatcher, a fake launchctl and a patched HOME.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_launchd_wrap.py
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fake_launchctl as fake  # noqa: E402
import launchd_common as lc  # noqa: E402

WRAP = HERE / "launchd_wrap.py"
LABEL = "com.factory-kit.demo"

FAKE_DISPATCHER = textwrap.dedent('''
    import json, os, signal, sys, time
    from pathlib import Path
    repo = Path(sys.argv[2])
    out = Path(os.environ["FAKE_DISP_OUT"])
    (out / "argv.json").write_text(json.dumps(sys.argv[1:]))
    (out / "pid").write_text(str(os.getpid()))
    mode = os.environ["FAKE_DISP_MODE"]

    def state(status):
        (repo / ".factory").mkdir(exist_ok=True)
        (repo / ".factory" / "state.json").write_text(json.dumps({"status": status}))

    if mode == "done":
        state("done")
    elif mode == "needs-user":
        state("needs-user")
    elif mode == "paused":
        state("paused")
    elif mode.startswith("exit:"):
        sys.exit(int(mode.split(":")[1]))
    elif mode == "selfkill":
        os.kill(os.getpid(), signal.SIGKILL)
    elif mode == "wait":
        def on_term(signum, frame):
            (out / "got").write_text("TERM")
            state("stopped")
            sys.exit(0)
        signal.signal(signal.SIGTERM, on_term)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        (out / "started").write_text("1")
        time.sleep(30)
        sys.exit(9)
''')


class WrapCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state, self.log = fake.install_fake(self, self.root)
        self.home = self.root / "home"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.out = self.root / "out"
        self.out.mkdir()
        self.disp = self.root / "fake_dispatcher.py"
        self.disp.write_text(FAKE_DISPATCHER, encoding="utf-8")
        self.plist = lc.plist_path(LABEL)
        self.plist.parent.mkdir(parents=True)
        self.plist.write_text("<plist/>", encoding="utf-8")
        fake.set_agent(self.state, LABEL, plist=str(self.plist))
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self.reap)

    def reap(self) -> None:
        stuck = [p for p in self.procs if p.poll() is None]
        for p in stuck:
            p.kill()
            p.wait()
        if not stuck:
            return
        # A wrapper had to be killed, so its fake dispatcher may be orphaned: reap that one only.
        try:
            pid = int((self.out / "pid").read_text())
        except (OSError, ValueError):
            return
        if self.pid_alive(pid):
            os.kill(pid, signal.SIGKILL)

    @staticmethod
    def pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def cmd(self, *flags: str) -> list[str]:
        return [sys.executable, "-I", str(WRAP), str(self.repo), "--slug", "demo",
                "--dispatcher", str(self.disp), "--", *flags]

    def env(self, mode: str, **extra: str) -> dict:
        return {**os.environ, "FAKE_DISP_MODE": mode, "FAKE_DISP_OUT": str(self.out), **extra}

    def run_wrap(self, mode: str, *flags: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(self.cmd(*flags), env=self.env(mode, **extra), capture_output=True,
                              text=True, timeout=20)

    def start_wait(self) -> subprocess.Popen:
        p = subprocess.Popen(self.cmd(), env=self.env("wait"), stdout=subprocess.DEVNULL)
        self.procs.append(p)
        deadline = time.time() + 10
        while not (self.out / "started").exists():
            self.assertLess(time.time(), deadline, "fake dispatcher did not start")
            time.sleep(0.02)
        return p

    def bootouts(self) -> list[list[str]]:
        return [c for c in fake.calls(self.log) if c and c[0] == "bootout"]

    def test_done_removes_plist_and_boots_out(self) -> None:
        proc = self.run_wrap("done")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(self.plist.exists())
        self.assertEqual(self.bootouts(), [["bootout", f"gui/{os.getuid()}/{LABEL}"]])
        self.assertRegex(proc.stdout, rf"Z factory demo: run done, removing launchd agent {LABEL}\n")
        self.assertFalse(lc.agent_info(LABEL)["loaded"])

    def test_needs_user_keeps_agent(self) -> None:
        proc = self.run_wrap("needs-user")
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(self.plist.exists())
        self.assertEqual(self.bootouts(), [])
        self.assertEqual(proc.stdout, "")

    def test_paused_keeps_agent(self) -> None:
        proc = self.run_wrap("paused")
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(self.plist.exists())
        self.assertEqual(self.bootouts(), [])
        self.assertEqual(proc.stdout, "")

    def test_exit_codes_pass_through(self) -> None:
        for rc in (1, 75):
            with self.subTest(rc=rc):
                proc = self.run_wrap(f"exit:{rc}")
                self.assertEqual(proc.returncode, rc)
                self.assertTrue(self.plist.exists())
                self.assertEqual(self.bootouts(), [])

    def test_signals_forwarded_as_term(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig.name):
                for name in ("started", "got"):
                    (self.out / name).unlink(missing_ok=True)
                p = self.start_wait()
                p.send_signal(sig)
                self.assertEqual(p.wait(timeout=10), 0)
                self.assertEqual((self.out / "got").read_text(), "TERM")
                self.assertEqual(lc.read_state(self.repo)["status"], "stopped")
                self.assertTrue(self.plist.exists())
                self.assertEqual(self.bootouts(), [])

    def test_killed_child_gives_137(self) -> None:
        proc = self.run_wrap("selfkill")
        self.assertEqual(proc.returncode, 137)
        self.assertTrue(self.plist.exists())
        self.assertEqual(self.bootouts(), [])

    def test_dispatcher_argv(self) -> None:
        self.run_wrap("needs-user", "--max-steps", "7")
        argv = json.loads((self.out / "argv.json").read_text())
        self.assertEqual(argv, ["run", str(self.repo), "--slug", "demo", "--max-steps", "7"])

    def test_done_with_missing_launchctl_still_exits_zero(self) -> None:
        proc = self.run_wrap("done", FK_LAUNCHCTL=str(self.root / "no-such-launchctl"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(self.plist.exists())
        self.assertEqual(fake.calls(self.log), [])

    def test_bad_slug_is_usage_error(self) -> None:
        proc = subprocess.run([sys.executable, "-I", str(WRAP), str(self.repo), "--slug", "Bad_1",
                               "--dispatcher", str(self.disp), "--"], env=self.env("done"),
                              capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(self.plist.exists())


if __name__ == "__main__":
    unittest.main()
