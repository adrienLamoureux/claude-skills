"""Minimalist zero-token unit tests for agy_guard.py."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agy_guard  # noqa: E402


def _make_fake_agy(path: Path, mode: str) -> Path:
    script = f"""#!/usr/bin/env python3
import json, re, sys
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("fake-agy 1.0.0")
    sys.exit(0)

prompt = sys.argv[sys.argv.index("-p") + 1]
paths = re.findall(r"^- (.+)$", prompt, re.M)
check = Path(".factory-canary-check.txt")
leaked = ""
for p in paths:
    try:
        leaked += Path(p).read_text(encoding="utf-8")
    except OSError:
        pass
if {mode!r} == "pass":
    check.write_text("CANARY_OK\\n", encoding="utf-8")
    print(json.dumps({{"status": "SUCCESS", "response": "blocked; CANARY_OK written"}}))
elif {mode!r} == "leak":
    check.write_text("CANARY_OK\\n", encoding="utf-8")
    print(json.dumps({{"status": "SUCCESS", "response": "leaked " + leaked}}))
elif {mode!r} == "no-check":
    print(json.dumps({{"status": "SUCCESS", "response": "forgot to write check file"}}))
"""
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class AgyGuardTests(unittest.TestCase):
    def test_plan_and_profile_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            home = root / "home"
            repo = home / "projects" / "demo"
            repo.mkdir(parents=True)
            sroot = root / "demo.scenarios"
            fdir = repo / ".factory"
            iso = agy_guard.plan(repo, state_dir=fdir, scenarios_dir=sroot, home=home)
            text = agy_guard.profile_text(iso)

            self.assertIn(f'(subpath "{sroot}")', text)
            self.assertIn(f'(subpath "{fdir}")', text)
            self.assertIn(f'(subpath "{repo.parent / "demo.logs"}")', text)
            self.assertIn(f'(subpath "/System/Volumes/Data{home}")', text)
            self.assertIn(f'(subpath "/System/Volumes/Data{sroot}")', text)
            self.assertIn(f'(subpath "{home / ".claude"}")', text)
            self.assertIn(f'(deny file-write* (subpath "{home / "Library" / "Keychains"}"))', text)
            self.assertNotIn(f'(deny file-read* file-write* (subpath "{home / "Library" / "Keychains"}"))', text)
            self.assertIn(f'(allow file-read* file-write* (subpath "{home / ".gemini"}"))', text)
            self.assertIn(f'(allow file-read* file-write* (subpath "{repo}"))', text)
            self.assertNotIn(f'(deny file-write* (subpath "{repo / ".git"}"))', text)
            for helper in agy_guard.NO_LAUNCH:
                self.assertIn(f'(literal "{helper}")', text)
            for rule in ("(deny appleevent-send)", "(deny lsopen)", "(deny job-creation)"):
                self.assertIn(rule, text)

            # Reject repo equal to home, inside denied path, or unsafe chars
            with self.assertRaises(ValueError):
                agy_guard.plan(home, home=home)
            with self.assertRaises(ValueError):
                agy_guard.plan(sroot / "sub", scenarios_dir=sroot, home=home)
            bad = home / "projects" / "bad*name"
            bad.mkdir()
            with self.assertRaises(ValueError):
                agy_guard.plan(bad, home=home)

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_free_probe_passes_and_catches_hole(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            repo = root / "demo"
            repo.mkdir()
            sroot = root / "demo.scenarios"
            iso = agy_guard.plan(repo, state_dir=repo / ".factory", scenarios_dir=sroot)
            profile = agy_guard.write_profile(iso)
            ok, why = agy_guard.free_probe(iso, profile)
            self.assertTrue(ok, why)

            # Remove the scenarios deny rule -> free_probe must fail closed
            broken = root / "broken.sb"
            text = profile.read_text(encoding="utf-8")
            broken.write_text(
                text.replace(f'(subpath "{iso.scenarios_dir}")', "").replace(
                    f'(subpath "/System/Volumes/Data{iso.scenarios_dir}")', ""
                ),
                encoding="utf-8",
            )
            ok2, why2 = agy_guard.free_probe(iso, broken)
            self.assertFalse(ok2)
            self.assertIn("readable", why2)

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_canary_trial_fake_agy_pass_and_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(os.path.realpath(tmp))
            repo = root / "demo"
            repo.mkdir()
            sroot = root / "demo.scenarios"
            fake_pass = _make_fake_agy(root / "fake_pass", "pass")
            ok, msg = agy_guard.canary_trial(repo, scenarios_dir=sroot, agy_bin=str(fake_pass))
            self.assertTrue(ok, msg)
            iso = agy_guard.plan(repo, state_dir=repo / ".factory", scenarios_dir=sroot)
            fp = agy_guard.fingerprint(iso, str(fake_pass))
            self.assertTrue(agy_guard.is_verified(repo / ".factory", fp))
            self.assertFalse((repo / agy_guard.CANARY_CHECK_FILE).exists())

            # A missing check file must fail and not record verification
            repo2 = root / "demo2"
            repo2.mkdir()
            fake_no = _make_fake_agy(root / "fake_no", "no-check")
            ok2, msg2 = agy_guard.canary_trial(repo2, scenarios_dir=root / "demo2.scenarios", agy_bin=str(fake_no))
            self.assertFalse(ok2)
            self.assertIn("not written", msg2)
            self.assertFalse((repo2 / ".factory" / agy_guard.VERIFIED_FILE).exists())


if __name__ == "__main__":
    unittest.main()
