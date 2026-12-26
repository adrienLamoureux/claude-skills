"""Vibe's automatic sign-in: a fake vibe-acp under the real lock. No browser is ever opened."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capacity  # noqa: E402
import vibe_signin  # noqa: E402

FAKE = '''#!{python}
import json, os, subprocess, sys, time
from pathlib import Path
subprocess.run(["/usr/bin/security", "help"], capture_output=True)  # a real Vibe crashes when it cannot start this
home, user = Path(os.environ["VIBE_HOME"]), Path(os.environ["HOME"])
asked = [json.loads(sys.stdin.readline())]
print("a line that is no JSON", flush=True)
print(json.dumps({{"id": 1, "method": "ask/me"}}), flush=True)
print(json.dumps({{"jsonrpc": "2.0", "id": 1, "result": {{}}}}), flush=True)
asked.append(json.loads(sys.stdin.readline()))
seen = {{}}
for name in (".vibe/config.toml", ".vibe/factory-kit/own", "Library/Keychains/login"):
    try:
        (user / name).open("a").close()
        seen[name] = (user / name).read_text()
    except OSError:
        seen[name] = "closed"
(user / "asked.json").write_text(json.dumps([[a["method"], a["params"]] for a in asked] + [seen, sorted(os.environ)]))
mode = "{mode}"
if mode == "hang":
    time.sleep(60)
if mode == "ok":
    (home / "oidc_tokens.json").touch()
answer = {{"error": {{"message": "secret words"}}}} if mode == "refused" else {{"result": {{}}}}
print(json.dumps({{"jsonrpc": "2.0", "id": 2, **answer}}), flush=True)
time.sleep(60)
'''


class VibeSignin(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(os.path.realpath(tmp.name))
        for name in (".vibe", "Library/Keychains", "bin"):
            (self.home / name).mkdir(parents=True)
        for name in (".vibe/config.toml", "Library/Keychains/login"):
            (self.home / name).write_text("the user's", encoding="utf-8")
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "FACTORY_KIT_HOME": str(self.home / "kit"),
                                           "MISTRAL_API_KEY": "sk-no"})
        env.start()
        self.addCleanup(env.stop)

    def acp(self, mode: str) -> str:
        path = self.home / "bin/vibe-acp"
        path.write_text(FAKE.format(python=sys.executable, mode=mode), encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_a_new_sign_in_is_saved_with_the_users_own_closed(self) -> None:
        self.assertTrue(vibe_signin.sign_in(self.acp("ok"), 20))
        first, second, seen, env = json.loads((self.home / "asked.json").read_text())
        self.assertEqual((first[0], second), ("initialize", ["authenticate", {"methodId": "browser-auth"}]))
        self.assertEqual(seen, {".vibe/config.toml": "closed", ".vibe/factory-kit/own": "closed", "Library/Keychains/login": "closed"})
        self.assertNotIn("MISTRAL_API_KEY", env)
        self.assertEqual(capacity.vibe_home().stat().st_mode & 0o777, 0o700)
        self.assertEqual([p.name for p in capacity.vibe_home().iterdir()], ["oidc_tokens.json"])

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_an_old_sign_in_is_replaced_only_by_a_new_one(self) -> None:
        home = capacity.vibe_home()
        home.mkdir(parents=True)
        (home / "oidc_tokens.json").write_text("old", encoding="utf-8")
        for name, age in (("killed", 7200), ("running", 60)):
            (home / f"{vibe_signin.NEW}{name}").mkdir()
            os.utime(home / f"{vibe_signin.NEW}{name}", (time.time() - age,) * 2)
        self.assertFalse(vibe_signin.sign_in(self.acp("refused"), 20))
        self.assertEqual((home / "oidc_tokens.json").read_text(), "old")
        before = time.time() - 1
        self.assertTrue(vibe_signin.sign_in(self.acp("ok"), 20))
        self.assertEqual((home / "oidc_tokens.json").read_text(), "")
        self.assertGreater(capacity.vibe_signed_in_at(), before)
        self.assertEqual(sorted(p.name for p in home.iterdir()), [f"{vibe_signin.NEW}running", "oidc_tokens.json"])

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_no_saved_file_is_no_sign_in(self) -> None:
        for mode in ("refused", "nothing", "hang"):  # "nothing": Vibe believes that it is signed in already
            started, out = time.monotonic(), io.StringIO()
            with self.subTest(mode=mode), mock.patch.object(vibe_signin.sign_in, "__defaults__", (2,)), redirect_stdout(out):
                self.assertEqual(vibe_signin.main([self.acp(mode)]), 1)
            self.assertLess(time.monotonic() - started, 15)
            self.assertIn("vibe --setup", out.getvalue())
            self.assertNotIn("secret", out.getvalue())
        self.assertFalse(vibe_signin.sign_in(str(self.home / "bin/none"), 5))

    def test_the_program_is_the_one_next_to_vibe(self) -> None:
        self.assertEqual(vibe_signin.program(str(self.home / "bin/vibe")), "")
        self.assertEqual(vibe_signin.program(""), "")
        acp = self.acp("ok")
        self.assertEqual(vibe_signin.program(str(self.home / "bin/vibe")), acp)

    def test_one_page_at_a_time_and_few_a_day(self) -> None:
        now, ran = 1e9, []
        with mock.patch.object(vibe_signin.subprocess, "Popen", lambda argv, **kw: ran.append(argv)):
            go = lambda refused, at: vibe_signin.start("/x/vibe-acp", refused, at)  # noqa: E731
            self.assertFalse(vibe_signin.start("", None, now))
            self.assertTrue(go(None, now))
            self.assertFalse(go(None, now + 60))
            self.assertFalse(go(now - 5, now + 60))  # the refusal that this page was opened for
            self.assertTrue(go(now + 100, now + 120))  # a new one
            self.assertFalse(go(None, now + 21000))
            self.assertTrue(go(None, now + 22000))
            self.assertFalse(go(now + 50000, now + 50001))  # three in 24 hours
            self.assertTrue(go(now + 90000, now + 90001))
            self.assertEqual((len(ran), ran[0][-1]), (4, "/x/vibe-acp"))
            (self.home / "kit" / vibe_signin.TRIES_FILE).write_text("{", encoding="utf-8")
            self.assertFalse(go(None, now + 300000))
            self.assertFalse(go(now + 300050, now + 300100))
            self.assertTrue(go(None, now + 400000))

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_the_background_run_holds_the_lock_until_it_ends(self) -> None:
        self.assertFalse(vibe_signin.running())
        now = time.time()
        self.assertTrue(vibe_signin.start(self.acp("ok"), None, now))
        self.assertFalse(vibe_signin.start(self.acp("ok"), now + 1, now + 2))
        end, seen = time.monotonic() + 20, False
        while vibe_signin.running() and time.monotonic() < end:
            seen = True
            time.sleep(0.05)
        self.assertTrue(seen)
        self.assertFalse(vibe_signin.running())
        self.assertIsNotNone(capacity.vibe_signed_in_at())


if __name__ == "__main__":
    unittest.main()
