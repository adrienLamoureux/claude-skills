"""Tests for launchd.py with a fake launchctl and a patched HOME (nothing real is touched).

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_launchd.py
"""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fake_launchctl as fake  # noqa: E402
import launchd_files as lf  # noqa: E402

LAUNCHD = HERE / "launchd.py"
SLUG = "demo"
LABEL = f"com.factory-kit.{SLUG}"


class LaunchdCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state, self.log = fake.install_fake(self, self.root)
        self.home = self.root / "home"
        self.repo = self.root / "work" / "demo"
        (self.repo / ".git").mkdir(parents=True)
        self.claude = self.root / "bin" / "claude"
        self.claude.parent.mkdir()
        self.claude.write_text("#!/bin/sh\n")
        self.plist = self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        self.copy = self.home / ".factory-kit" / "copies" / f"{SLUG}-{lf.plugin_version(HERE.parent)}"

    def argv(self, *args: str) -> list[str]:
        return [sys.executable, "-I", str(LAUNCHD), *args]

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(self.argv(*args), capture_output=True, text=True, timeout=60,
                              env=os.environ.copy())

    def install_args(self, *extra: str, repo: Path | None = None, tail: tuple = ()) -> list[str]:
        out = ["install", str(repo or self.repo), "--slug", SLUG, "--claude", str(self.claude),
               "--python", sys.executable, "--swap-poll-s", "0.05", *extra]
        return out + (["--", *tail] if tail else [])

    def install(self, *extra: str) -> subprocess.CompletedProcess:
        return self.run_cli(*self.install_args(*extra))

    def write_state(self, status: str, key: str | None) -> None:
        d = self.repo / ".factory"
        d.mkdir(exist_ok=True)
        tmp = d / "state.tmp"
        tmp.write_text(json.dumps({"slug": SLUG, "status": status, "step": {"key": key} if key else None}))
        os.replace(tmp, d / "state.json")

    def subcommands(self) -> list[str]:
        return [c[0] for c in fake.calls(self.log)]

    def written_nothing(self) -> bool:
        return not (self.home / "Library").exists() and not (self.home / ".factory-kit").exists()


class TestInstall(LaunchdCase):
    def test_fresh_install(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()[-5:]
        self.assertEqual(lines, [f"installed {LABEL}", f"plist: {self.plist}", f"copy: {self.copy}",
                                 f"logs: {self.repo.parent / 'demo.logs'}",
                                 f"track: python3 -I {HERE / 'track.py'} wait {self.repo}"])
        data = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(data["Label"], LABEL)
        self.assertEqual(data["WorkingDirectory"], str(self.repo))
        self.assertEqual(data["ProgramArguments"][:4], ["/usr/bin/caffeinate", "-is", sys.executable, "-I"])
        self.assertEqual(data["ProgramArguments"][4], str(self.copy / lf.WRAPPER))
        self.assertEqual(data["EnvironmentVariables"]["HOME"], str(self.home))
        self.assertIn(str(self.claude), data["ProgramArguments"])
        self.assertTrue((self.copy / "scripts" / "dispatcher.py").is_file())
        self.assertIn("this copy is what", (self.copy / "SOURCE").read_text())
        self.assertTrue((self.repo.parent / "demo.logs").is_dir())
        uid = os.getuid()
        self.assertIn(["bootstrap", f"gui/{uid}", str(self.plist)], fake.calls(self.log))
        self.assertNotIn("bootout", self.subcommands())

    def test_run_flags_land_in_plist(self):
        r = self.run_cli(*self.install_args(tail=("--max-steps", "300")))
        self.assertEqual(r.returncode, 0, r.stderr)
        args = plistlib.loads(self.plist.read_bytes())["ProgramArguments"]
        self.assertEqual(args[-2:], ["--max-steps", "300"])
        self.assertEqual(args[args.index("--") + 1], "--claude")

    def test_dry_run_writes_nothing(self):
        r = self.install("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"<string>{LABEL}</string>", r.stdout)
        self.assertIn(f"copy: {self.copy}", r.stdout)
        self.assertIn("logs: ", r.stdout)
        self.assertTrue(self.written_nothing())
        self.assertFalse((self.repo.parent / "demo.logs").exists())
        self.assertEqual(fake.calls(self.log), [])

    def test_usage_errors_write_nothing(self):
        docs = self.home / "Documents" / "demo"
        (docs / ".git").mkdir(parents=True)
        nogit = self.root / "work" / "nogit"
        nogit.mkdir()
        cases = {
            "protected repo": self.install_args(repo=docs),
            "bad slug": ["install", str(self.repo), "--slug", "Bad_Slug", "--claude", str(self.claude)],
            "no git": self.install_args(repo=nogit),
            "slug after --": self.install_args(tail=("--slug", "x")),
            "state-dir after --": self.install_args(tail=("--state-dir=/tmp/x",)),
            "positional after --": self.install_args(tail=("run",)),
            "no claude": ["install", str(self.repo), "--slug", SLUG, "--claude", str(self.root / "nope")],
            "uninstall bad slug": ["uninstall", "--slug", "A b"],
        }
        for name, args in cases.items():
            with self.subTest(name):
                r = self.run_cli(*args)
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertTrue(r.stderr.startswith("launchd: "), r.stderr)
        self.assertFalse((self.home / "Library").exists())
        self.assertFalse((self.home / ".factory-kit").exists())
        self.assertEqual(fake.calls(self.log), [])

    def test_protected_message(self):
        docs = self.home / "Documents" / "demo"
        (docs / ".git").mkdir(parents=True)
        r = self.run_cli(*self.install_args(repo=docs))
        self.assertIn("~/Documents", r.stderr)

    def test_bootstrap_failure(self):
        with mock.patch.dict(os.environ, {fake.ENV_FAIL: "bootstrap"}):
            r = self.install()
        self.assertEqual(r.returncode, 1)
        self.assertIn("launchd: ", r.stderr)
        self.assertIn("fake failure", r.stderr)

    def test_abbreviated_forbidden_flag_writes_nothing(self):
        cases = {"--state": ("--state", "/tmp/x"), "--state-d": ("--state-d", "/tmp/x"),
                 "--sl": ("--sl", "other")}
        for name, tail in cases.items():
            with self.subTest(name):
                r = self.run_cli(*self.install_args(tail=tail))
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertTrue(r.stderr.startswith("launchd: "), r.stderr)
                self.assertTrue(self.written_nothing())
                self.assertFalse((self.repo.parent / "demo.logs").exists())
                self.assertNotIn("bootout", self.subcommands())
                self.assertEqual(fake.calls(self.log), [])

    def test_misspelt_run_flag_writes_nothing(self):
        for name, tail in {"unknown flag": ("--max-stepz", "3"), "bad value": ("--max-steps", "abc")}.items():
            with self.subTest(name):
                r = self.run_cli(*self.install_args(tail=tail))
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertTrue(r.stderr.startswith("launchd: "), r.stderr)
                self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertTrue(self.written_nothing())
        self.assertFalse((self.repo.parent / "demo.logs").exists())
        self.assertEqual(fake.calls(self.log), [])


class TestSwap(LaunchdCase):
    def first_install(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        (self.copy / "marker").write_text("old copy")
        self.write_state("running", "a")

    def test_swap_waits_for_step_boundary(self):
        self.first_install()
        proc = subprocess.Popen(self.argv(*self.install_args()), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=os.environ.copy())
        self.addCleanup(proc.kill)
        self.assertIn("waiting for", proc.stdout.readline())
        time.sleep(0.4)
        self.assertIsNone(proc.poll())
        self.assertNotIn("bootout", self.subcommands())
        self.assertTrue((self.copy / "marker").exists())
        self.write_state("running", "b")
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err)
        subs = self.subcommands()
        self.assertIn("bootout", subs)
        self.assertLess(subs.index("bootout"), len(subs) - 1 - subs[::-1].index("bootstrap"))
        self.assertEqual(subs.count("bootstrap"), 2)
        self.assertFalse((self.copy / "marker").exists())
        self.assertTrue((self.copy / "scripts" / "dispatcher.py").is_file())

    def test_now_skips_wait(self):
        self.first_install()
        r = self.install("--now")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("waiting for", r.stdout)
        self.assertEqual(self.subcommands().count("bootout"), 1)

    def test_swap_timeout_changes_nothing(self):
        self.first_install()
        before = self.plist.read_bytes()
        n = self.subcommands().count("bootstrap")
        r = self.install("--swap-timeout-s", "0.3")
        self.assertEqual(r.returncode, 1)
        self.assertIn("timed out", r.stderr)
        self.assertEqual(self.plist.read_bytes(), before)
        self.assertNotIn("bootout", self.subcommands())
        self.assertEqual(self.subcommands().count("bootstrap"), n)
        self.assertTrue((self.copy / "marker").exists())

    def test_pid_null_stops_at_once(self):
        self.first_install()
        fake.set_agent(self.state, LABEL, pid=None)
        r = self.install("--swap-timeout-s", "0.3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("waiting for", r.stdout)
        self.assertIn("bootout", self.subcommands())

    def test_pid_lost_during_wait_stops_without_key_change(self):
        self.first_install()
        proc = subprocess.Popen(self.argv(*self.install_args()), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=os.environ.copy())
        self.addCleanup(proc.kill)
        self.assertIn("waiting for", proc.stdout.readline())
        time.sleep(0.3)
        self.assertIsNone(proc.poll())
        self.assertNotIn("bootout", self.subcommands())
        fake.set_agent(self.state, LABEL, pid=None)
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn("bootout", self.subcommands())
        state = json.loads((self.repo / ".factory" / "state.json").read_text())
        self.assertEqual((state["status"], state["step"]["key"]), ("running", "a"))

    def snapshot(self) -> dict[str, bytes | None]:
        return {str(p.relative_to(self.root)): (p.read_bytes() if p.is_file() else None)
                for p in sorted(self.root.rglob("*"))
                if p.name != "launchctl.log" and "__pycache__" not in p.parts}

    def test_overlapping_copy_refused_before_stop(self):
        self.first_install()
        skill = HERE.parent
        home_copy = self.home / ".factory-kit" / "copies" / "demo-dev"
        shutil.copytree(skill, home_copy, ignore=shutil.ignore_patterns("__pycache__"))
        other = self.home / ".factory-kit" / "elsewhere"
        shutil.copytree(skill, other, ignore=shutil.ignore_patterns("__pycache__"))
        parent = self.root / "skillhome"
        shutil.copytree(skill, parent, ignore=shutil.ignore_patterns("__pycache__"))
        cases = {"dest is src": (home_copy, {}), "src under factory home": (other, {}),
                 "src contains dest": (parent, {"HOME": str(parent)})}
        for name, (where, env) in cases.items():
            with self.subTest(name):
                before, calls = self.snapshot(), fake.calls(self.log)
                for extra in ((), ("--dry-run",), ("--now",)):
                    r = subprocess.run([sys.executable, "-I", str(where / "scripts" / "launchd.py"),
                                        *self.install_args(*extra)], capture_output=True, text=True,
                                       timeout=60, env={**os.environ, **env})
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertTrue(r.stderr.startswith("launchd: "), r.stderr)
                self.assertNotIn("bootout", self.subcommands())
                self.assertEqual(fake.calls(self.log), calls)
                self.assertEqual(self.snapshot(), before)

    def test_not_running_state_stops_at_once(self):
        self.first_install()
        self.write_state("sleeping", "a")
        r = self.install("--swap-timeout-s", "0.3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("waiting for", r.stdout)

    def test_uninstall_waits_then_times_out(self):
        self.first_install()
        r = self.run_cli("uninstall", "--slug", SLUG, "--swap-poll-s", "0.05", "--swap-timeout-s", "0.3")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(self.plist.is_file())
        self.assertNotIn("bootout", self.subcommands())


class TestUninstallStatus(LaunchdCase):
    def test_uninstall_twice(self):
        self.assertEqual(self.install().returncode, 0)
        r = self.run_cli("uninstall", "--slug", SLUG)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [f"removed {LABEL}", f"copy kept: {self.copy}"])
        self.assertFalse(self.plist.exists())
        self.assertTrue(self.copy.is_dir())
        self.assertEqual(json.loads(self.state.read_text()), {})
        again = self.run_cli("uninstall", "--slug", SLUG)
        self.assertEqual(again.returncode, 0)
        self.assertEqual(again.stdout.strip(), f"nothing to remove for {LABEL}")

    def test_status_keys(self):
        keys = {"plist", "loaded", "pid", "runs", "last_exit", "label", "plist_path", "repo", "copy"}
        r = self.run_cli("status", "--slug", SLUG)
        self.assertEqual(r.returncode, 0, r.stderr)
        info = json.loads(r.stdout)
        self.assertEqual(set(info), keys)
        self.assertEqual((info["loaded"], info["repo"], info["copy"]), (False, None, None))
        self.assertEqual(self.install().returncode, 0)
        info = json.loads(self.run_cli("status", "--slug", SLUG).stdout)
        self.assertEqual(set(info), keys)
        self.assertEqual((info["loaded"], info["pid"], info["plist"]), (True, 4242, True))
        self.assertEqual((info["label"], info["repo"], info["copy"]),
                         (LABEL, str(self.repo), str(self.copy)))
        self.assertEqual(info["plist_path"], str(self.plist))


class TestResume(LaunchdCase):
    def setUp(self) -> None:
        super().setUp()
        self.pause = self.repo / ".factory" / "pause"

    def put_state(self, status: str, beat: float = 1.0, pid: int | None = None) -> None:
        self.write_state(status, None)
        data = json.loads((self.repo / ".factory" / "state.json").read_text())
        extra = {} if pid is None else {"pid": pid}
        (self.repo / ".factory" / "state.json").write_text(json.dumps({**data, "last_beat": beat, **extra}))

    def setup_run(self, status: str, *, pid: int | None, asked: bool = True) -> None:
        self.assertEqual(self.install().returncode, 0)
        fake.set_agent(self.state, LABEL, pid=pid)
        self.put_state(status)
        if asked:
            self.pause.write_text('{"t": 1}')

    def later(self, ready, act) -> None:
        def work() -> None:
            end = time.monotonic() + 15
            while not ready() and time.monotonic() < end:
                time.sleep(0.02)
            act()
        threading.Thread(target=work, daemon=True).start()

    def kicked(self) -> bool:
        return "kickstart" in self.subcommands()

    def resume(self, *extra: str, repo: Path | None = None) -> subprocess.CompletedProcess:
        return self.run_cli("resume", str(repo or self.repo), "--slug", SLUG, "--poll-s", "0.05",
                            "--wait-s", "2", *extra)

    def test_paused_run_is_kickstarted_once(self):
        self.setup_run("paused", pid=None)
        self.later(self.kicked, lambda: self.put_state("running", beat=2.0))
        r = self.resume()
        self.assertEqual((r.returncode, r.stdout.strip()), (0, f"resumed {LABEL}: running"), r.stderr)
        self.assertFalse(self.pause.exists())
        self.assertEqual(self.subcommands().count("kickstart"), 1)

    def test_waits_for_the_wrapper_to_exit_before_kickstart(self):
        self.setup_run("paused", pid=4242)
        t0 = time.monotonic()
        self.later(lambda: time.monotonic() - t0 > 0.3, lambda: fake.set_agent(self.state, LABEL, pid=None))
        self.later(self.kicked, lambda: self.put_state("running", beat=2.0))
        r = self.resume("--wait-s", "10")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, f"resumed {LABEL}: running"), r.stderr)
        self.assertEqual(self.subcommands().count("kickstart"), 1)

    def test_pid_that_never_exits_fails(self):
        self.setup_run("paused", pid=4242)
        r = self.resume("--wait-s", "0.3")
        self.assertEqual(r.returncode, 1)
        self.assertIn("did not exit", r.stderr)
        self.assertFalse(self.kicked())

    def test_running_step_only_cancels_the_pause(self):
        self.setup_run("running", pid=4242)
        for status in ("running", "sleeping"):
            with self.subTest(status):
                self.put_state(status)
                self.pause.write_text('{"t": 1}')
                r = self.resume()
                self.assertEqual((r.returncode, r.stdout.strip()), (0, "pause cancelled: the run goes on"))
                self.assertFalse(self.pause.exists())
                self.assertFalse(self.kicked())

    def test_no_agent(self):
        self.put_state("paused")
        self.pause.write_text('{"t": 1}')
        r = self.resume()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), f"pause cleared; no launchd agent {LABEL} is loaded: "
                                           "start the run again the way you started it")
        self.assertFalse(self.pause.exists())
        self.put_state("running", pid=os.getpid())  # a live hand-started run
        self.assertEqual(self.resume().stdout.strip(), "pause cancelled: the run goes on")

    def test_no_agent_and_a_dead_pid_is_not_running(self):
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        for pid in (gone.pid, None):  # a crashed hand-started run, or a state that names no pid
            with self.subTest(pid=pid):
                self.put_state("running", pid=pid)
                self.pause.write_text('{"t": 1}')
                r = self.resume()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout.strip(), f"pause cleared; no launchd agent {LABEL} is loaded: "
                                                   "start the run again the way you started it")

    def test_done_run_has_nothing_to_resume(self):
        self.setup_run("done", pid=None)
        r = self.resume()
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "nothing to resume: the run is done"))
        self.assertFalse(self.kicked())

    def test_usage_errors(self):
        r = self.resume()
        self.assertEqual((r.returncode, r.stderr.startswith("launchd: no .factory in")), (2, True))
        self.setup_run("paused", pid=None)
        other = self.root / "work" / "other"
        (other / ".factory").mkdir(parents=True)
        r = self.resume(repo=other)
        self.assertEqual(r.returncode, 2)
        self.assertIn("installed for", r.stderr)
        self.assertTrue(self.pause.exists())
        self.assertFalse(self.kicked())

    def test_kickstart_failure(self):
        self.setup_run("paused", pid=None)
        with mock.patch.dict(os.environ, {fake.ENV_FAIL: "kickstart"}):
            r = self.resume()
        self.assertEqual(r.returncode, 1)
        self.assertIn("kickstart failed", r.stderr)

    def test_started_but_silent(self):
        self.setup_run("paused", pid=None)
        r = self.resume("--wait-s", "0.3")  # the fake starts a pid 4243 that never reports
        self.assertEqual((r.returncode, r.stdout.strip()), (0, f"started {LABEL}; it has not reported yet"))

    def test_started_then_exited_names_the_log(self):
        self.setup_run("paused", pid=None)
        # the fake logs the call before it saves the new pid: wait for that save, then exit the job
        self.later(lambda: fake._load(self.state).get(LABEL, {}).get("pid") is not None,
                   lambda: fake.set_agent(self.state, LABEL, pid=None, last_exit="78"))
        r = self.resume("--wait-s", "1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("last exit code 78", r.stderr)
        self.assertIn(str(self.repo.parent / "demo.logs" / "dispatcher.err.log"), r.stderr)

    def test_install_says_a_pause_is_asked(self):
        (self.repo / ".factory").mkdir()
        self.pause.write_text('{"t": 1}')
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[-1], f"paused: this run stays paused until "
                                                    f"launchd.py resume {self.repo} --slug {SLUG}")

    def test_paused_state_swaps_at_once(self):
        self.setup_run("paused", pid=4242, asked=False)
        r = self.install("--swap-timeout-s", "0.3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("waiting for", r.stdout)
        self.assertIn("bootout", self.subcommands())


if __name__ == "__main__":
    unittest.main()
