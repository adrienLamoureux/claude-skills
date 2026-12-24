"""Tests for hold.py: fake clocks and a fake `caffeinate`, so nothing really waits or keeps the Mac awake."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hold  # noqa: E402


class Clock:
    def __init__(self) -> None:
        self.wall, self.mono, self.slept, self.beats = 1000.0, 50.0, 0.0, []
        self.asleep = 0.0  # seconds the wall clock moves in the next sleep while the monotonic one stands still
        self.drift = 1.0  # how fast the wall clock goes; 0 is a clock that keeps being set back

    def sleep(self, seconds: float) -> None:
        self.slept += seconds
        self.wall += seconds * self.drift + self.asleep
        self.mono += seconds
        self.asleep = 0.0

    def wait(self, seconds: float, stop=lambda: False) -> bool:
        return hold.wait(seconds, beat=lambda: self.beats.append(self.slept), stop=stop,
                         sleep=self.sleep, wall=lambda: self.wall, mono=lambda: self.mono)


class HoldTests(unittest.TestCase):
    def test_wait_s(self) -> None:
        for until, expected in ((None, 300), (999.0, 300), (1000.0, 300), (1100.0, 160), (90000.0, 1800)):
            with self.subTest(until=until):
                self.assertEqual(hold.wait_s(until, 1000.0), expected)

    def test_the_whole_time_passes_with_a_beat_every_20_s(self) -> None:
        clock = Clock()
        self.assertTrue(clock.wait(60))
        self.assertEqual((clock.slept, clock.beats), (60, [20, 40, 60]))

    def test_stop_ends_it_within_one_poll(self) -> None:
        clock = Clock()
        self.assertFalse(clock.wait(1800, stop=lambda: clock.slept >= 31))
        self.assertLessEqual(clock.slept, 31 + hold.POLL_S)
        self.assertFalse(Clock().wait(1800, stop=lambda: True))

    def test_time_the_mac_slept_counts_and_the_beat_is_fresh_at_once(self) -> None:
        clock = Clock()
        clock.asleep = 7200
        self.assertTrue(clock.wait(1800))
        self.assertEqual((clock.slept, clock.beats), (2, [2]))

    def test_a_wall_clock_set_back_does_not_lengthen_it(self) -> None:
        clock = Clock()
        clock.drift = 0
        self.assertTrue(clock.wait(60))
        self.assertEqual(clock.slept, 60)


class SupervisedTests(unittest.TestCase):
    def test_the_flag_the_caller_s_time_limit_and_the_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            flag, pid_file = Path(tmp) / "stop", Path(tmp) / "pid"
            code = ("import subprocess, sys, time\n"
                    "apart = subprocess.Popen(['sleep', '60'], start_new_session=True)\n"
                    f"open({str(pid_file)!r}, 'w').write(str(apart.pid))\ntime.sleep(60)\n")

            def run(*command: str, **kwargs) -> subprocess.CompletedProcess:
                return subprocess.run([*hold.supervised(flag), *command], capture_output=True, text=True, **kwargs)

            self.assertEqual(run(sys.executable, "-c", "print('out'); raise SystemExit(7)").returncode, 7)
            self.assertEqual(run(str(Path(tmp) / "none")).returncode, 127)
            stop = threading.Timer(1, flag.touch)
            stop.start()
            self.assertEqual(run(sys.executable, "-c", code, timeout=15).returncode, hold.ENDED)
            stop.join()
            apart = int(pid_file.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(apart, 0)
            self.assertEqual(run(sys.executable, "-c", code, timeout=15).returncode, hold.ENDED)  # flag there: no start
            self.assertEqual(int(pid_file.read_text()), apart)


class AwakeTests(unittest.TestCase):
    def _start(self, platform: str, env: dict) -> mock.MagicMock:
        with mock.patch.object(hold.sys, "platform", platform), mock.patch.dict(os.environ, env), \
                mock.patch.object(hold.subprocess, "Popen") as popen:
            awake = hold.Awake()
            awake.start()
            awake.start()  # a second start adds no second process
            awake.stop()
            awake.stop()
        return popen

    def test_caffeinate_runs_only_on_macos_when_asked(self) -> None:
        popen = self._start("darwin", {"FACTORY_KEEP_AWAKE": "1"})
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(popen.call_args[0][0], [hold.CAFFEINATE, "-is", "-w", str(os.getpid())])
        self.assertEqual(popen.return_value.terminate.call_count, 1)
        for platform, flag in (("linux", "1"), ("darwin", ""), ("darwin", "0")):
            with self.subTest(platform=platform, flag=flag):
                self.assertEqual(self._start(platform, {"FACTORY_KEEP_AWAKE": flag}).call_count, 0)

    def test_a_missing_caffeinate_does_not_fail_the_run(self) -> None:
        with mock.patch.object(hold.sys, "platform", "darwin"), mock.patch.dict(os.environ, {"FACTORY_KEEP_AWAKE": "1"}), \
                mock.patch.object(hold.subprocess, "Popen", side_effect=OSError("none")), mock.patch("sys.stderr"):
            awake = hold.Awake()
            awake.start()
            awake.stop()


if __name__ == "__main__":
    unittest.main()
