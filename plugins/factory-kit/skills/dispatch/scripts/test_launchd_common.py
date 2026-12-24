"""Tests for launchd_common.py and fake_launchctl.py (fake launchctl, patched HOME).

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_launchd_common.py
"""
from __future__ import annotations

import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fake_launchctl as fake  # noqa: E402
import launchd_common as lc  # noqa: E402

LABEL = "com.factory-kit.demo"


class CommonCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state, self.log = fake.install_fake(self, self.root)
        self.home = self.root / "home"

    def test_factory_kit_home_replaces_the_default(self) -> None:
        with mock.patch.dict(os.environ, {"FACTORY_KIT_HOME": str(self.root / "fk")}):
            self.assertEqual(lc.factory_home(), self.root / "fk")
            self.assertEqual(lc.copy_dir("demo", "1"), self.root / "fk/copies/demo-1")
        with mock.patch.dict(os.environ, {"FACTORY_KIT_HOME": ""}):
            self.assertEqual(lc.factory_home(), self.home / ".factory-kit")

    @mock.patch.dict(os.environ, {"FACTORY_KIT_HOME": ""})
    def test_paths_under_patched_home(self) -> None:
        self.assertEqual(lc.label_for("demo"), LABEL)
        self.assertEqual(lc.plist_path(LABEL), self.home / "Library/LaunchAgents" / f"{LABEL}.plist")
        self.assertEqual(lc.factory_home(), self.home / ".factory-kit")
        self.assertEqual(lc.copy_dir("demo", "0.4.0"), self.home / ".factory-kit/copies/demo-0.4.0")
        self.assertEqual(lc.logs_dir(Path("/x/proj")), Path("/x/proj.logs"))
        self.assertEqual(lc.service(LABEL), f"gui/{os.getuid()}/{LABEL}")
        self.assertTrue(lc.SLUG_RE.match("a-1"))
        self.assertFalse(lc.SLUG_RE.match("-a"))
        self.assertFalse(lc.SLUG_RE.match("A"))

    def test_launchctl_binary_default(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("FK_LAUNCHCTL", None)
            self.assertEqual(lc.launchctl_binary(), "launchctl")
        self.assertEqual(lc.launchctl_binary(), str(HERE / "fake_launchctl.py"))

    def test_agent_info_loaded(self) -> None:
        fake.set_agent(self.state, LABEL, pid=4242, runs=3, last_exit="1")
        info = lc.agent_info(LABEL)
        self.assertEqual(info, {"plist": False, "loaded": True, "pid": 4242, "runs": 3,
                                "last_exit": "1"})
        self.assertEqual(fake.calls(self.log), [["print", f"gui/{os.getuid()}/{LABEL}"]])

    def test_agent_info_plist_flag(self) -> None:
        path = lc.plist_path(LABEL)
        path.parent.mkdir(parents=True)
        path.write_bytes(b"x")
        self.assertTrue(lc.agent_info(LABEL)["plist"])

    def test_agent_info_not_loaded(self) -> None:
        self.assertEqual(lc.agent_info(LABEL), {"plist": False, "loaded": False, "pid": None,
                                                "runs": 0, "last_exit": None})

    def test_agent_info_pid_null(self) -> None:
        fake.set_agent(self.state, LABEL, pid=None, runs=2)
        info = lc.agent_info(LABEL)
        self.assertTrue(info["loaded"])
        self.assertIsNone(info["pid"])
        self.assertEqual(info["runs"], 2)

    def test_agent_info_unparsable_numbers(self) -> None:
        proc = mock.Mock(returncode=0, stdout="x = {\n\tpid = abc\n\truns = many\n\tlast exit code = 9\n}\n")
        with mock.patch.object(lc, "run_launchctl", return_value=proc):
            info = lc.agent_info(LABEL)
        self.assertEqual((info["pid"], info["runs"], info["last_exit"]), (None, 0, "9"))

    def test_missing_binary(self) -> None:
        with mock.patch.dict(os.environ, {"FK_LAUNCHCTL": str(self.root / "nope")}):
            self.assertIsNone(lc.run_launchctl("print", "x"))
            self.assertFalse(lc.agent_info(LABEL)["loaded"])

    def test_fake_bootstrap_bootout(self) -> None:
        plist = self.root / "a.plist"
        plist.write_bytes(plistlib.dumps({"Label": LABEL}))
        uid = f"gui/{os.getuid()}"
        self.assertEqual(lc.run_launchctl("bootstrap", uid, str(plist)).returncode, 0)
        self.assertEqual(lc.agent_info(LABEL)["pid"], 4242)
        again = lc.run_launchctl("bootstrap", uid, str(plist))
        self.assertEqual(again.returncode, 5)
        self.assertIn("Bootstrap failed: 5", again.stderr)
        self.assertEqual(lc.run_launchctl("bootstrap", uid, str(self.root / "none")).returncode, 5)
        self.assertEqual(lc.run_launchctl("bootout", lc.service(LABEL)).returncode, 0)
        out = lc.run_launchctl("bootout", lc.service(LABEL))
        self.assertEqual(out.returncode, 3)
        self.assertIn("Boot-out failed: 3", out.stderr)

    def test_fake_print_and_kickstart(self) -> None:
        miss = lc.run_launchctl("print", lc.service(LABEL))
        self.assertEqual(miss.returncode, 113)
        self.assertIn(f'Could not find service "{LABEL}"', miss.stderr)
        self.assertEqual(lc.run_launchctl("kickstart", "-k", lc.service(LABEL)).returncode, 113)
        fake.set_agent(self.state, LABEL, plist="/p")
        shown = lc.run_launchctl("print", lc.service(LABEL)).stdout
        self.assertTrue(shown.startswith(f"{lc.service(LABEL)} = {{\n\tactive count = 1\n\tpath = /p\n"))
        self.assertIn("\t\tpid = 1\n", shown)
        self.assertEqual(lc.run_launchctl("kickstart", "-k", lc.service(LABEL)).returncode, 0)
        info = lc.agent_info(LABEL)
        self.assertEqual((info["pid"], info["runs"]), (4243, 2))
        fake.drop_agent(self.state, LABEL)
        self.assertFalse(lc.agent_info(LABEL)["loaded"])

    def test_fake_unknown_and_fail(self) -> None:
        self.assertEqual(lc.run_launchctl("frobnicate").returncode, 64)
        os.environ[fake.ENV_FAIL] = "print"
        proc = lc.run_launchctl("print", lc.service(LABEL))
        self.assertEqual(proc.returncode, 5)
        self.assertIn("fake failure", proc.stderr)
        self.assertFalse(lc.agent_info(LABEL)["loaded"])

    def test_calls_empty_without_log(self) -> None:
        self.assertEqual(fake.calls(self.log), [])

    def test_read_state(self) -> None:
        repo = self.root / "repo"
        self.assertEqual(lc.read_state(repo), {})
        (repo / ".factory").mkdir(parents=True)
        (repo / ".factory/state.json").write_text("{nope")
        self.assertEqual(lc.read_state(repo), {})
        (repo / ".factory/state.json").write_text('{"status": "done"}')
        self.assertEqual(lc.read_state(repo), {"status": "done"})

    def test_utc_iso(self) -> None:
        self.assertEqual(lc.utc_iso(0), "1970-01-01T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
