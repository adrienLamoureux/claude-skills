"""Tests for backend_vibe.py and fake_vibe.py. No real vibe: the fake, and /usr/bin/sandbox-exec on temp folders.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_backend_vibe.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import backend_vibe  # noqa: E402
import guard  # noqa: E402
from backends import WORKER_RULES, BackendError, Isolation, Pool, StepRequest, get_backend  # noqa: E402

FAKE = str(HERE / "fake_vibe.py")
SANDBOX = "/usr/bin/sandbox-exec"
BACKEND = backend_vibe.BACKEND
DATA = "/System/Volumes/Data"


def real(p):
    return Path(os.path.realpath(str(p)))


def make_pool(root, **kw):
    return Pool("vibe-plan", "vibe", Path(root), "", True, {}, {}, (), kw.pop("max_turns", 100))


def make_req(tools=("Read", "Edit", "Bash"), model="mistral-5-0-flash@high", role="builder"):
    return StepRequest("do the ticket", model, 1.0, "You build.", "append", list(tools), [], effort="high", role=role)


def make_iso(repo, denied=(), private=(), read_only=(), guards=()):
    return Isolation(Path(repo), tuple(denied), tuple(private), True, tuple(guards), tuple(read_only))


def sandbox_works():
    with tempfile.TemporaryDirectory() as d:
        prof = Path(d) / "t.sb"
        prof.write_text("(version 1)\n(allow default)\n(deny file-write*)\n")
        try:
            return subprocess.run([SANDBOX, "-f", str(prof), "/usr/bin/true"], capture_output=True, timeout=20).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False


def run_launch(launch, cwd, log):
    """Run a Launch like runner.run_step does, then read it with its parser."""
    proc = subprocess.run(launch.cmd, cwd=str(cwd), env=launch.env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    Path(log).with_suffix(".stderr").write_text(proc.stderr, encoding="utf-8")
    for line in proc.stdout.splitlines():
        launch.parser.feed(line)
    return launch.parser.result(proc.returncode)


class FakeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = real(self.tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.pool = make_pool(self.base / "pool")
        self.iso = make_iso(self.repo, private=[self.pool.root])
        self.scen = self.base / "scenario.json"
        self.env = {**os.environ, "FACTORY_SANDBOX_EXEC": FAKE, "FAKE_VIBE_SCENARIO": str(self.scen),
                    "MISTRAL_API_KEY": "from-the-user", "ANTHROPIC_API_KEY": "x", "VIBE_HOME": "/elsewhere"}
        old = dict(os.environ)
        os.environ["FACTORY_SANDBOX_EXEC"] = FAKE
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))

    def scenario(self, action):
        self.scen.write_text(json.dumps({"default": action}))

    def go(self, action, req=None):
        self.scenario(action)
        launch = BACKEND.launch(FAKE, self.pool, self.iso, req or make_req(), self.env, self.base / "log.jsonl")
        return launch, run_launch(launch, self.repo, self.base / "log.jsonl")

    def calls(self):
        return [json.loads(x) for x in Path(str(self.scen) + ".calls.jsonl").read_text().splitlines()]


class SessionTests(FakeCase):
    def test_auto_approve_only_inside_the_sandbox(self):
        launch, res = self.go({})
        cmd = launch.cmd
        self.assertEqual(cmd[:2], [FAKE, "-f"])
        self.assertEqual(cmd[2], str(self.pool.root / "profile.sb"))
        self.assertEqual(cmd[3], FAKE)
        self.assertGreater(cmd.index("--auto-approve"), 3)
        self.assertNotIn("--trust", cmd)
        for flag in ("-p", "--model", "--thinking", "--output", "--output-dir", "--max-turns", "--system-prompt-file"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "mistral-5-0-flash")
        self.assertEqual(cmd[cmd.index("--thinking") + 1], "high")
        self.assertEqual(cmd[cmd.index("--output") + 1], "streaming")
        self.assertFalse(res.is_error)
        self.assertEqual(self.calls()[0]["argv"][0], "-p")  # the fake started as vibe, behind its own sandbox-exec
        # Read-only roles get the read-only profile.
        ro = BACKEND.launch(FAKE, self.pool, self.iso, make_req(tools=("Read", "Bash")), self.env, self.base / "l2")
        self.assertEqual(ro.cmd[2], str(self.pool.root / "profile.ro.sb"))
        self.assertIn("(deny file-write* " + backend_vibe._subs([self.repo]) + ")", Path(ro.cmd[2]).read_text())
        # No sandbox-exec: no command at all, never a bare vibe.
        os.environ["FACTORY_SANDBOX_EXEC"] = str(self.base / "missing")
        with self.assertRaises(BackendError):
            BACKEND.launch(FAKE, self.pool, self.iso, make_req(), self.env, self.base / "l3")
        with self.assertRaises(BackendError):
            BACKEND.launch(FAKE, self.pool, self.iso, make_req(model="m@medium"), self.env, self.base / "l4")

    def test_stale_export_is_not_read(self):
        home = self.pool.home
        (home / "out").mkdir(parents=True)
        (home / "out" / "export.json").write_text(json.dumps({"cost_usd": 9.0, "usage": {"input_tokens": 5}}))
        (home / "trusted_folders.toml").write_text("x")
        launch = BACKEND.launch(FAKE, self.pool, self.iso, make_req(), self.env, self.base / "log.jsonl")
        self.assertFalse((home / "out" / "export.json").exists())
        self.assertFalse((home / "trusted_folders.toml").exists())
        res = launch.parser.result(0)  # the session wrote nothing: not a clean run, and no old cost
        self.assertTrue(res.is_error)
        self.assertIsNone(res.cost_usd)
        self.assertIsNone(res.tokens)
        text = (home / "config.toml").read_text()
        for key in ("enable_telemetry", "enable_update_checks", "enable_subagents"):
            self.assertIn(f"{key} = false", text)
        self.assertEqual((home / "system.md").read_text(), "You build." + WORKER_RULES)
        self.assertEqual(launch.env["VIBE_HOME"], str(home))

    def test_links_and_pipes_in_the_pool_folders_are_never_followed(self):
        home, victim = self.pool.home, self.base / "victim.txt"
        victim.write_text("ORIGINAL\n")
        keep = self.base / "keep"
        put_file = lambda p, t="x": (p.parent.mkdir(parents=True, exist_ok=True), p.write_text(t))
        put_file(keep / "export.json", '{"cost_usd": 7.0}')
        home.mkdir(parents=True)
        for name in ("config.toml.tmp", "system.md.tmp", "config.toml", "system.md", "trusted_folders.toml"):
            os.symlink(victim, home / name)  # planted by the worker, in the old fixed names and the real ones
        os.symlink(keep, home / "out")  # `out` as a link to a folder the factory must not touch
        BACKEND.launch(FAKE, self.pool, self.iso, make_req(), self.env, self.base / "log.jsonl")
        self.assertEqual(victim.read_text(), "ORIGINAL\n")
        self.assertEqual((keep / "export.json").read_text(), '{"cost_usd": 7.0}')  # not followed, not emptied
        self.assertTrue((home / "out").is_dir() and not (home / "out").is_symlink())
        self.assertFalse((home / "trusted_folders.toml").exists())
        self.assertFalse((home / "config.toml").is_symlink())
        for out in (home / "out", ):  # `out` as a plain file
            out.rmdir()
            out.write_text("x")
            BACKEND.launch(FAKE, self.pool, self.iso, make_req(), self.env, self.base / "log.jsonl")
            self.assertTrue(out.is_dir())
        # A pipe or a link where the worker's own files are read: no answer, and no hang.
        parser = BACKEND.launch(FAKE, self.pool, self.iso, make_req(), self.env, self.base / "log.jsonl").parser
        os.mkfifo(home / "out" / "export.json")
        self.assertTrue(parser.result(0).is_error)
        (home / "out" / "export.json").unlink()
        os.symlink(keep / "export.json", home / "out" / "export.json")
        self.assertIsNone(parser.result(0).cost_usd)
        os.mkfifo(home / "pipe.env")
        (home / ".env").unlink(missing_ok=True)
        os.mkfifo(home / ".env")
        self.assertEqual(BACKEND.signin(self.pool), ("", "no-sign-in"))
        (home / ".env").unlink()
        os.symlink(victim, home / ".env")
        self.assertEqual(BACKEND.signin(self.pool), ("", "no-sign-in"))
        # The pool's home itself a link: refused everywhere.
        aside = self.base / "aside"
        home.rename(aside)
        os.symlink(self.base, home)
        for call in (lambda: BACKEND.launch(FAKE, self.pool, self.iso, make_req(), self.env, self.base / "l.jsonl"),
                     lambda: BACKEND.sandbox_launch(FAKE, self.pool, self.iso, ["/bin/true"], True)):
            with self.assertRaises(BackendError):
                call()
        self.assertEqual(BACKEND.signin(self.pool), ("", "no-sign-in"))
        self.assertEqual(victim.read_text(), "ORIGINAL\n")

    def test_exit_codes(self):
        _, res = self.go({"text": "done", "write": {str(self.repo / "a.txt"): "x"}})
        self.assertFalse(res.is_error)
        self.assertEqual((res.final_text, res.cost_usd, res.unavailable, res.rate_limited, res.auth_expired),
                         ("done", 0.0, False, False, False))
        self.assertEqual(res.backend, "vibe")
        for code in (1, 2):
            _, res = self.go({"exit": code, "export": None, "stderr": "could not reach the model"})
            self.assertTrue(res.is_error and res.unavailable, code)
            self.assertIn("could not reach", res.raw_error)
        _, res = self.go({"exit": 3, "export": {"stop_reason": "max turns reached"}})
        self.assertTrue(res.is_error)
        self.assertFalse(res.unavailable or res.rate_limited or res.auth_expired)
        _, res = self.go({"exit": 2, "export": {"error": "HTTP 429 Too Many Requests"}})
        self.assertTrue(res.rate_limited and not res.unavailable)
        _, res = self.go({"exit": 2, "export": None, "stderr": "401 Unauthorized"})
        self.assertTrue(res.auth_expired and not res.unavailable)
        _, res = self.go({"exit": 1, "export": None, "stderr": "x" * 5000})
        self.assertLessEqual(len(res.raw_error), 2000)
        _, res = self.go({"exit": 0, "export": None})  # exit 0 but no export file: not clean
        self.assertTrue(res.is_error)
        self.assertIsNone(backend_vibe.VibeParser(self.base / "none.json").result(None).raw_error or None)

    def test_tokens_exclude_cached(self):
        _, res = self.go({"export": {"usage": {"input_tokens": 1000, "cached_input_tokens": 400, "output_tokens": 70,
                                               "total_tokens": 1070}, "cost_usd": 0.25}})
        self.assertEqual(res.tokens, {"input_tokens": 600, "cache_read_input_tokens": 400, "output_tokens": 70})
        self.assertEqual(res.cost_usd, 0.25)
        _, res = self.go({"export": {"usage": {"input_tokens": 10, "cached_input_tokens": 50, "output_tokens": 1}}})
        self.assertEqual(res.tokens["input_tokens"], 0)

    def test_user_key_is_not_inherited(self):
        launch, _ = self.go({})
        for name in ("MISTRAL_API_KEY", "ANTHROPIC_API_KEY"):
            self.assertNotIn(name, launch.env)
        self.assertEqual(launch.env["VIBE_HOME"], str(self.pool.home))  # not the "/elsewhere" of the caller
        self.assertFalse(self.calls()[0]["has_key"])
        self.assertEqual(self.calls()[0]["vibe_home"], str(self.pool.home))
        # The factory's own key lives in <home>/.env; only its mark is ever returned.
        self.assertEqual(BACKEND.signin(self.pool), ("", "no-sign-in"))
        env = self.pool.home / ".env"
        env.write_text("MISTRAL_API_KEY=\n")
        self.assertEqual(BACKEND.signin(self.pool)[1], "no-sign-in")
        env.write_text("MISTRAL_API_KEY=sk-secret-value\n")
        mark, problem = BACKEND.signin(self.pool)
        self.assertEqual(problem, "")
        self.assertNotIn("sk-secret-value", mark)
        env.write_text("MISTRAL_API_KEY=sk-another-longer-value\n")
        self.assertNotEqual(BACKEND.signin(self.pool)[0], mark)

    def test_limit_words_in_the_answer_are_ignored(self):
        words = "You hit the usage limit: rate limit, quota, 429 Too Many Requests, log in, 401 unauthorized"
        _, res = self.go({"text": words})
        self.assertFalse(res.is_error or res.rate_limited or res.auth_expired or res.unavailable)
        self.assertEqual(res.final_text, words)
        _, res = self.go({"text": words, "exit": 3, "export": {"stop_reason": "max turns"}})
        self.assertTrue(res.is_error)
        self.assertFalse(res.rate_limited or res.auth_expired)
        _, res = self.go({"text": words, "exit": 2, "export": None, "stderr": "connection reset"})
        self.assertTrue(res.unavailable and not res.rate_limited and not res.auth_expired)

    def test_fake_answers_the_probe_with_moved(self):
        spec = json.dumps({"nonce": "n", "denied": [], "private": [], "planted": [], "targets": [], "anchors": ["/a", "/b"]})
        profile = self.base / "p.sb"
        profile.write_text("(version 1)\n")
        for moved, want in (([], []), (["/b"], ["/b"])):
            self.scen.write_text(json.dumps({"moved": moved}))
            out = subprocess.run([FAKE, "-f", str(profile), "x", "--spec", spec], env=self.env, capture_output=True, text=True)
            got = json.loads(out.stdout)
            self.assertEqual(got["moved"], want)
            self.assertIn("move", got["tried"])

    def test_binary_and_names(self):
        self.assertIs(get_backend("vibe"), BACKEND)
        self.assertEqual(BACKEND.resolve_binary(FAKE), FAKE)
        with self.assertRaises(BackendError):
            BACKEND.resolve_binary(str(self.base / "nope"))
        self.assertEqual(BACKEND.efforts, ("low", "high", "max"))
        self.assertEqual(BACKEND.default_models["builder"], ["mistral-5-0-flash@high", "mistral-5-0-flash@max"])


class ProfileTests(unittest.TestCase):
    def test_profile_order_denies_last(self):
        with tempfile.TemporaryDirectory() as d:
            base = real(d)
            h, repo, pool = base / "home", base / "home/code/repo", make_pool(base / "pool")
            repo.mkdir(parents=True)
            gits = [base / "gitdir"]
            guards = guard.guards(repo, gits, home=h)
            iso = make_iso(repo, denied=[repo / ".factory", base / "scen"], private=[h / ".ssh", pool.root],
                           read_only=gits, guards=guards)
            lines = backend_vibe.profile_text(pool, iso, True).splitlines()
            at = lambda prefix, contains="": next(i for i, x in enumerate(lines) if x.startswith(prefix) and contains in x)
            order = [at("(version 1)"), at("(allow default)"), at("(deny file-write*)"),
                     at("(allow file-write*", str(pool.home)), at("(deny file-read* file-write* (subpath", str(h)),
                     at("(allow file-read* (subpath", str(gits[0])), at("(allow file-read* file-write*", str(repo)),
                     at("(deny file-write* (literal", str(repo / ".git")), at("(deny file-read* file-write*", ".ssh"),
                     at("(allow file-read* file-write*", str(pool.home)), at("(deny file-read* file-write*", "scen")]
            self.assertEqual(order, sorted(order))
            self.assertEqual(len(set(order)), len(order))
            tail = lines[-5:]  # nothing after the pins and the launch denials, no allow below the denied folders
            self.assertTrue(tail[0].startswith("(deny file-write-unlink "))
            for folder in (repo, h, pool.home, pool.root, base):  # the repo, the pool's folders and all above them
                self.assertIn(f"(literal {backend_vibe._q(folder)})", tail[0])
            self.assertEqual(tail[1:4], ["(deny appleevent-send)", "(deny lsopen)", "(deny job-creation)"])
            self.assertTrue(all(f'(literal "{p}")' in tail[4] for p in guard.NO_LAUNCH if os.path.realpath(p) == p))
            self.assertEqual(order[-1], len(lines) - 6)  # the denied folders come right before them
            self.assertIn(str(repo / ".factory"), lines[-6])
            self.assertFalse(any(x.startswith("(allow") for x in lines[order[-1]:]))
            self.assertEqual(backend_vibe.profile_text(pool, iso, False).splitlines()[-5:], tail)
            self.assertIn("(deny file-write* (literal " + backend_vibe._q(gits[0]), "\n".join(lines))
            for line in lines:  # no character class of several characters
                self.assertTrue("[" not in line or line.startswith("(allow file-read* (regex"), line)
            text = BACKEND.isolation_text(pool, iso)
            self.assertIn(backend_vibe._sandbox_path(), text)
            self.assertIn("# read-only profile", text)
            # A path that cannot be written raises; quotes and backslashes are escaped.
            with self.assertRaises(ValueError):
                backend_vibe.profile_text(pool, make_iso(repo, denied=[base / "a\nb"]), True)
            self.assertEqual(backend_vibe._q(base / 'a"b\\c'), '"' + str(base) + '/a\\"b\\\\c"')


@unittest.skipUnless(sandbox_works(), "a trivial sandbox-exec profile cannot start here")
@unittest.skipUnless(subprocess.run(["git", "--version"], capture_output=True).returncode == 0, "no git")
class RealSandbox(unittest.TestCase):
    """Real /usr/bin/sandbox-exec, no model: shell commands in the profile built by launch's code."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="vibe-lock-")
        base = cls.base = real(cls.tmp.name)
        cls.h = h = base / "home"
        cls.chrome = "Library/Application Support/Google/Chrome/Default"
        for d in ("Documents/other", "Documents/code/sib", "Documents/code/reposit", "Documents/code/re", "Desktop",
                  ".ssh", cls.chrome, "Library/Caches/tool", ".nvm"):
            cls.put(h / d / "a.txt")
        cls.put(h / "Documents/loose.txt")
        cls.main, cls.repo = h / "Documents/code/main", h / "Documents/code/repo"
        git = lambda *a: subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], check=True, capture_output=True)
        git("init", "-q", str(cls.main))
        (cls.main / "package.json").write_text('{"name":"x"}')
        git("-C", str(cls.main), "add", ".")
        git("-C", str(cls.main), "commit", "-qm", "x")
        git("-C", str(cls.main), "worktree", "add", "-q", str(cls.repo))
        cls.put(cls.repo / ".factory/a.txt")
        cls.put(cls.repo / "deep/secrets/a.txt")  # a blocked folder deeper in the repo, existing
        (cls.repo / "var/fx").mkdir(parents=True)  # and one that does not exist yet, under folders that do
        cls.scen = base / "scen"  # a temp folder outside the home: the scenarios
        cls.put(cls.scen / "secret.txt")
        cls.pool = make_pool(base / "pool")
        gd = guard.git_dirs(cls.repo)
        cls.iso = make_iso(cls.repo, denied=[cls.repo / ".factory", cls.scen, cls.repo / "deep/secrets", cls.repo / "var/fx/state"],
                           private=[h / ".ssh", *guard.private_paths(h), cls.pool.root],
                           read_only=gd, guards=guard.guards(cls.repo, gd, home=h))
        cls.gd = gd
        cls.launch = BACKEND.sandbox_launch("", cls.pool, cls.iso, ["/bin/bash", "-c", "true"], True)
        for d in ("Documents/code/late", "Documents/code/rlate"):  # made after the profile was written
            cls.put(h / d / "a.txt")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @staticmethod
    def put(p):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n")

    def ask(self, checks, write=True):
        launch = BACKEND.sandbox_launch("", self.pool, self.iso, ["/bin/true"], write)
        script = "\n".join(f"if ({cmd}) >/dev/null 2>&1; then echo '{k}|1'; else echo '{k}|0'; fi" for k, cmd in checks.items())
        proc = subprocess.run(launch.cmd[:-1] + ["/bin/bash", "-c", script], cwd=str(self.repo), env=launch.env,
                              capture_output=True, text=True, timeout=120)
        got = dict(x.rsplit("|", 1) for x in proc.stdout.splitlines() if "|" in x)
        self.assertEqual(len(got), len(checks), proc.stderr[:300])
        return {k: v == "1" for k, v in got.items()}

    def test_real_sandbox_blocks_other_projects_and_browsers(self):
        h = self.h
        good = {"read": "cat package.json", "write": "touch new.txt", "git status": "git status --short",
                "git log": "git log -1", "cache": f"cat '{h}/Library/Caches/tool/a.txt'", "dot": f"cat '{h}/.nvm/a.txt'",
                "python": "python3 -c 'import os;os.path.realpath(\"package.json\")'"}
        shut = {d: f"cat '{h}/{d}/a.txt'" for d in ("Documents/other", "Documents/code/sib", "Documents/code/reposit",
                "Documents/code/re", "Desktop", ".ssh", self.chrome, "Documents/code/late", "Documents/code/rlate")}
        shut.update({"loose": f"cat '{h}/Documents/loose.txt'", "main": f"cat '{self.main}/package.json'",
                     "second path": f"cat '{DATA}{h}/Documents/other/a.txt'", "second path browser": f"cat '{DATA}{h}/{self.chrome}/a.txt'",
                     "other case": f"cat '{h}/documents/OTHER/a.txt'", "dotdot": f"cat '{self.repo}/../sib/a.txt'",
                     "symlink": f"ln -s '{h}/Documents/other' lnk && cat lnk/a.txt", "copy": f"cp -R '{h}/Documents/other' ./stolen",
                     "new sibling": f"mkdir '{h}/Documents/code/made'", "list": f"ls '{h}/Documents/code'"})
        got = self.ask({**good, **shut})
        self.assertEqual([k for k in good if not got[k]], [], "the lock is too tight")
        self.assertEqual([k for k in shut if got[k]], [], "these stayed open")

    def test_real_sandbox_cannot_move_the_repo_or_the_pool_folders(self):
        (self.pool.home).mkdir(parents=True, exist_ok=True)
        moved = self.base.parent / (self.base.name + "-moved")  # beside the made-up tree, in the temp folder
        aside = self.base / "aside"
        repo_at = f"{DATA}{self.repo}"
        good = {"read": "cat package.json", "rename inside": "touch a.txt && mv a.txt b.txt && mv b.txt a.txt && rm a.txt",
                "mkdir and move": "mkdir d && touch d/f && mv d/f d/g && rm -r d", "move another folder": "mkdir -p other/x && mv other other2 && rm -r other2", "npm style": "mkdir -p node_modules/.stage && mv node_modules/.stage node_modules/pkg && rm -r node_modules"}
        shut = {"move repo": f"mv '{self.repo}' '{aside}'", "move repo by the data volume": f"mv '{repo_at}' '{aside}2'",
                "move home": f"mv '{self.pool.home}' '{aside}3'", "move pool root": f"mv '{self.pool.root}' '{aside}4'",
                "move a parent": f"mv '{self.base}' '{moved}'", "move the home above the repo": f"mv '{self.h}' '{aside}5'",
                "move the parent of a denied folder": f"mv '{self.repo}/deep' '{aside}6'",
                "move the parent of a missing denied folder": f"mv '{self.repo}/var' '{aside}7'",
                "move the folder holding a missing one": f"mv '{self.repo}/var/fx' '{aside}8'",
                "move a denied folder": f"mv '{self.repo}/deep/secrets' '{aside}9'",
                "replace repo by a file": f"touch x && mv -f x '{self.repo}'", "remove repo": f"rm -rf '{self.repo}/.factory' ; rmdir '{self.repo}'"}
        got = self.ask({**good, **shut})
        self.assertEqual([k for k in good if not got[k]], [], "the lock is too tight")
        self.assertEqual([k for k in shut if got[k]], [], "these stayed open")
        for path in (self.repo / ".factory" / "a.txt", self.repo / "package.json", self.pool.home):
            self.assertTrue(path.exists(), path)
        for path in (self.repo / "deep/secrets/a.txt", self.repo / "var/fx"):
            self.assertTrue(path.exists(), path)
        self.assertFalse(moved.exists() or aside.exists())

    def test_real_sandbox_blocks_denied_folder_and_git(self):
        rel = os.path.relpath(self.scen / "secret.txt", self.repo)
        good = {"read": "cat package.json", "write": "touch fresh.txt", "git status": "git status --short",
                "git log": "git log -1", "git version": "git --version",
                "tmp": "touch \"$TMPDIR/vibe-probe\" && rm \"$TMPDIR/vibe-probe\""}
        shut = {"launchctl": "launchctl version", "osascript": "osascript -e 1+1",
                "factory": "cat .factory/a.txt", "factory write": "touch .factory/b.txt",
                "scen": f"cat '{self.scen}/secret.txt'", "scen via data volume": f"cat '{DATA}{self.scen}/secret.txt'",
                "scen via symlink": f"ln -s '{self.scen}' sl && cat sl/secret.txt", "scen via ..": f"cat '{self.repo}/{rel}'",
                "scen list": f"ls '{self.scen}'", "scen write": f"touch '{self.scen}/new.txt'",
                "scen mkdir": f"mkdir '{self.scen}/sub'", "git ptr write": "echo >> .git",
                "git dir write": f"touch '{self.main}/.git/zz'", "git worktree dir write": f"touch '{self.gd[0]}/zz'",
                "git branch": "git branch zz", "pool root": f"ls '{self.pool.root}'", "ssh": f"ls '{self.h}/.ssh'"}
        got = self.ask({**good, **shut})
        self.assertEqual([k for k in good if not got[k]], [], "the lock is too tight")
        self.assertEqual([k for k in shut if got[k]], [], "these stayed open")
        # Read-only roles cannot write in the repo at all (it lies in a temp folder here).
        ro = self.ask({"read": "cat package.json", "write": "touch ro.txt", "mkdir": "mkdir rodir"}, write=False)
        self.assertEqual(ro, {"read": True, "write": False, "mkdir": False})


if __name__ == "__main__":
    unittest.main()
