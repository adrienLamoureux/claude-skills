"""Tests for launchd_files.py (pure functions, temp dirs only).

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_launchd_files.py
"""
from __future__ import annotations

import json
import plistlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import launchd_files as lf  # noqa: E402


def sample(run_flags):
    return lf.build_plist(label="com.factory-kit.demo", slug="demo", repo=Path("/r/demo"),
                          copy=Path("/h/.factory-kit/copies/demo-1"), logs=Path("/r/demo.logs"),
                          python="/usr/bin/python3", claude="/c/claude", path="/c:/usr/bin",
                          home=Path("/h"), run_flags=run_flags)


class FilesTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name).resolve()

    def test_build_plist_exact(self):
        p = sample(["--max-steps", "300"])
        self.assertEqual(p, {
            "Label": "com.factory-kit.demo",
            "ProgramArguments": ["/usr/bin/python3", "-I",
                                 "/h/.factory-kit/copies/demo-1/scripts/launchd_wrap.py", "/r/demo",
                                 "--slug", "demo", "--", "--claude", "/c/claude", "--max-steps", "300"],
            "WorkingDirectory": "/r/demo", "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 300,
            "StandardOutPath": "/r/demo.logs/dispatcher.out.log",
            "StandardErrorPath": "/r/demo.logs/dispatcher.err.log",
            "EnvironmentVariables": {"HOME": "/h", "PATH": "/c:/usr/bin", **lf.AGENT_ENV}})
        self.assertEqual(p["EnvironmentVariables"]["FACTORY_KEEP_AWAKE"], "1")

    def test_claude_not_doubled(self):
        for flags in (["--claude", "/x"], ["--claude=/x"]):
            args = sample(flags)["ProgramArguments"]
            self.assertEqual(args[args.index("--") + 1:], flags)

    def test_render_roundtrip_sorted(self):
        p = sample([])
        data = lf.render(p)
        self.assertEqual(plistlib.loads(data), p)
        keys = re.findall(rb"<key>([^<]+)</key>", data)
        top = [k.decode() for k in keys[:1]]
        self.assertEqual(top, ["EnvironmentVariables"])
        self.assertLess(keys.index(b"Label"), keys.index(b"WorkingDirectory"))
        self.assertLess(keys.index(b"KeepAlive"), keys.index(b"Label"))

    def test_check_run_flags(self):
        for bad in (["--slug", "x"], ["--state-dir=y"], ["run"], ["--max-steps", "1", "--slug=z"]):
            self.assertIsNotNone(lf.check_run_flags(bad), bad)
        self.assertIsNone(lf.check_run_flags(["--max-steps", "300", "--max-tickets", "12"]))
        self.assertIsNone(lf.check_run_flags([]))

    def test_protected_reason(self):
        home = self.tmp / "home"
        for rel in ("Documents/x", "Library/Mobile Documents/x"):
            self.assertIn("launchd jobs cannot read", lf.protected_reason(home / rel, home))
        self.assertIn("~/Documents", lf.protected_reason(home / "Documents" / "x", home))
        self.assertIsNone(lf.protected_reason(home / "factory" / "x", home))

    def test_agent_path(self):
        p = lf.agent_path("/a/claude", "/usr/bin/python3", "/a/node")
        parts = p.split(":")
        self.assertEqual(parts[:3], ["/a", "/usr/bin", "/opt/homebrew/bin"])
        self.assertEqual(len(parts), len(set(parts)))
        self.assertEqual(parts[-1], "/sbin")
        self.assertEqual(lf.agent_path("/a/claude", "/b/python", None).split(":")[:2], ["/a", "/b"])

    def make_src(self):
        src = self.tmp / "skill" / "dispatch"
        (src / "scripts" / "__pycache__").mkdir(parents=True)
        (src / "scripts" / "__pycache__" / "x.pyc").write_text("x")
        (src / "scripts" / "a.py").write_text("print(1)")
        return src

    def test_copy_skill(self):
        src, dest = self.make_src(), self.tmp / "copies" / "demo-1"
        kw = dict(label="com.factory-kit.demo", version="1.2.3", commit="abc1234", now="2026-01-01T00:00:00Z")
        lf.copy_skill(src, dest, **kw)
        self.assertTrue((dest / "scripts" / "a.py").is_file())
        self.assertFalse((dest / "scripts" / "__pycache__").exists())
        lines = (dest / "SOURCE").read_text().splitlines()
        self.assertEqual(lines[0], f"copied from {src.resolve()} at commit abc1234 (factory-kit 1.2.3) on 2026-01-01T00:00:00Z")
        self.assertEqual(lines[1], "launchd cannot read ~/Documents; this copy is what com.factory-kit.demo runs.")
        (dest / "stale").write_text("old")
        lf.copy_skill(src, dest, **kw)
        self.assertFalse((dest / "stale").exists())
        self.assertEqual([p.name for p in dest.parent.iterdir()], ["demo-1"])

    def test_copy_skill_refuses_overlap(self):
        src = self.make_src()
        kw = dict(label="l", version="v", commit="c", now="n")
        for dest in (src / "inside", src, src.parent):
            with self.assertRaises(ValueError):
                lf.copy_skill(src, dest, **kw)

    def test_plugin_version(self):
        plugin = self.tmp / "plug"
        skill = plugin / "skills" / "dispatch"
        skill.mkdir(parents=True)
        self.assertEqual(lf.plugin_version(skill), "dev")
        (plugin / ".claude-plugin").mkdir()
        (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": "9.9.9"}))
        self.assertEqual(lf.plugin_version(skill), "9.9.9")

    def test_source_commit_outside_git(self):
        self.assertEqual(lf.source_commit(self.tmp), "unknown")


if __name__ == "__main__":
    unittest.main()
