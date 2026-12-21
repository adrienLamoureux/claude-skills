"""Tests for guard.py. Made-up home folders in temp folders only; no real folder of the user is listed or read.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_guard.py
"""
import fnmatch
import itertools
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import guard  # noqa: E402

SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def put(path, text="x\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="guard-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        self.home = self.root / "my home"  # a space on purpose
        self.code = self.home / "Documents" / "code"
        self.repo = self.code / "repo"
        put(self.repo / "package.json", "{}\n")

    def folders(self, gs):
        return [Path(g.folder) for g in gs]


class OtherNamesTests(unittest.TestCase):
    def blocked(self, globs, name):
        # the disk ignores case, so the deny rules are matched without case
        return any(fnmatch.fnmatchcase(name.lower(), g.lower()) for g in globs)

    def test_other_names_is_exact(self):
        layouts = [(["repo", "main"], False), (["code"], False), (["a"], False), (["ab", "a"], False), (["a-b", "a"], False),
                   (["Ab", "aB", "c"], False), (["a.", "a"], False), ([".git"], False), (["Library", "Applications", "Documents"], True),
                   (["whisk-next", "whisk-next.logs"], False), (["x.y-z_1~,"], False), (["a b", "a+b", "a@b"], False),
                   (["-x", "9a"], False), (["factory", ".claude"], True), ([], False), ([], True)]
        alphabet = ["a", "A", "b", "B", "-", ".", "x", " ", "c"]
        names = {"".join(p) for n in range(1, 5) for p in itertools.product(alphabet, repeat=n)} - {".", ".."}
        for kept, dots in layouts:
            names_here = names | set(kept) | {k[:j] for k in kept for j in range(1, len(k))} | {k + c for k in kept for c in "a-.2 "}
            globs = guard.other_names(kept, dots)
            keptl = {k.lower() for k in kept}
            for name in names_here - {".", ".."}:
                opened = name.lower() in keptl or (dots and name.startswith("."))
                self.assertEqual(self.blocked(globs, name), not opened, (kept, dots, name))

    def test_odd_name_is_refused(self):
        for bad in ("a*b", "a?b", "[a]", 'a"b', "a(b)", "a\\b", "a/b", "é", ""):
            with self.assertRaises(ValueError, msg=bad):
                guard.other_names(["fine", bad])
            with self.assertRaises(ValueError, msg=bad):
                guard.Guard("/x", (bad,), False)
        for bad in ("/x/a*b", '/x/a"b', "/x/a{b}", "/x/a[b]", "/x/a\\b", "/x/a\nb", "relative"):
            with self.assertRaises(ValueError, msg=bad):
                guard.Guard(bad, ("ok",), False)


class GuardsTests(Base):
    def test_home_and_parents_are_guarded(self):
        gs = guard.guards(self.repo, (), home=self.home)
        self.assertEqual(self.folders(gs), [self.home, self.home / "Documents", self.code])
        self.assertEqual(gs[0].keep, ("Applications", "Documents", "Library"))
        self.assertTrue(gs[0].dots)
        self.assertEqual((gs[1].keep, gs[2].keep), (("code",), ("repo",)))
        self.assertFalse(gs[1].dots or gs[2].dots)
        for g in gs:  # the repo itself is not guarded, nor is anything inside it
            self.assertNotEqual(Path(g.folder), self.repo)
        self.assertEqual(gs, guard.guards(str(self.repo), [], home=str(self.home)))  # stable

    def test_repo_outside_home(self):
        home = Path("/zzq-no-such/me")
        gs = guard.guards("/zzq-no-such-projects/area/repo", (), home=home)
        by = {g.folder: g for g in gs}
        self.assertEqual(sorted(by), ["/zzq-no-such-projects/area", "/zzq-no-such/me"])
        self.assertEqual(by["/zzq-no-such-projects/area"].keep, ("repo",))
        for parent in ("/zzq-top-repo", "/opt/repo", "/usr/repo", "/Volumes/repo", "/private/repo", "/Users/Shared/repo",
                       str(self.root / "repo")):
            self.assertEqual(len(guard.guards(parent, (), home=home)), 1, parent)  # nothing but home
        with self.assertRaises(ValueError):  # the parent would hold the home folder
            guard.guards("/zzq-no-such/repo", (), home=home)
        with self.assertRaises(ValueError):
            guard.guards(self.home, (), home=self.home)
        with self.assertRaises(ValueError):
            guard.guards(self.root, (), home=self.home)

    def test_worktree_keeps_only_its_git_dir(self):
        main = self.code / "main"
        put(main / "package.json", "{}\n")
        put(main / ".git" / "HEAD", "ref: refs/heads/x\n")
        gitdir = main / ".git" / "worktrees" / "repo"
        put(gitdir / "commondir", "../..\n")
        put(self.repo / ".git", f"gitdir: {gitdir}\n")
        self.assertEqual(guard.git_dirs(self.repo), (gitdir, main / ".git"))
        self.assertEqual(guard.git_dirs(main), ())
        gs = guard.guards(self.repo, (), home=self.home)
        self.assertEqual(self.folders(gs), [self.home, self.home / "Documents", self.code, main])
        self.assertEqual(gs[2].keep, ("main", "repo"))
        self.assertEqual((gs[3].keep, gs[3].dots), ((".git",), False))  # nothing inside .git is guarded
        # a relative gitdir and a git dir without commondir (a submodule) work too
        sub = self.code / "sub"
        put(sub / ".git", "gitdir: ../main/.git/modules/sub\n")
        self.assertEqual(guard.git_dirs(sub), (main / ".git" / "modules" / "sub",))
        # a plain repo, a missing .git and a broken pointer give ()
        self.assertEqual(guard.git_dirs(self.code / "none"), ())
        put(self.code / "bad" / ".git", "not a pointer\n")
        self.assertEqual(guard.git_dirs(self.code / "bad"), ())

    def test_allow_is_kept_and_checked(self):
        refs = self.home / "Documents" / "refs" / "docs"
        gs = guard.guards(self.repo, [refs], home=self.home)
        self.assertEqual(self.folders(gs), [self.home, self.home / "Documents", self.code, refs.parent])
        self.assertEqual(gs[1].keep, ("code", "refs"))
        self.assertEqual(gs[3].keep, ("docs",))  # the allowed folder itself is not guarded
        self.assertEqual(guard.guards(self.repo, [self.repo / "sub"], home=self.home), guard.guards(self.repo, (), home=self.home))
        self.assertEqual(guard.guards(self.repo, [self.home / "Library" / "Foo"], home=self.home),
                         guard.guards(self.repo, (), home=self.home))  # Library is open already
        self.assertEqual(len(guard.guards(self.repo, [self.root / "shared"], home=self.home)), 3)  # a temp folder
        far = guard.guards(self.repo, ["/zzq-allow/area/docs"], home=self.home)
        self.assertIn("/zzq-allow/area", [g.folder for g in far])
        refused = [self.home, self.home / "Documents", self.code, self.repo, self.root, self.repo / "..",
                   self.home / "Library", self.home / "Library" / "Safari", self.home / "Library" / "Safari" / "x",
                   self.home / "Library" / "Application Support" / "Google" / "Chrome" / "Default",
                   self.home / "Library" / "Mobile Documents", self.home / "Library" / "Keychains", "relative/path"]
        for bad in refused:
            with self.assertRaises(ValueError, msg=str(bad)):
                guard.guards(self.repo, [bad], home=self.home)
        with self.assertRaises(ValueError):  # a denied path, given by the caller
            guard.check_allow([self.home / "Documents" / "secret" / "x"], self.repo, [self.home / "Documents" / "secret"], self.home)
        self.assertEqual(guard.check_allow([self.home / "Documents" / "ok"], self.repo, [self.home / "Documents" / "secret"], self.home),
                         (self.home / "Documents" / "ok",))

    def test_private_paths_do_not_depend_on_the_disk(self):
        before = guard.private_paths(self.home)
        for p in before:
            p.mkdir(parents=True, exist_ok=True)
        self.assertEqual(guard.private_paths(self.home), before)
        other = Path("/zzq-no-such/other")
        rel = lambda paths, h: [str(p.relative_to(h)) for p in paths]  # noqa: E731
        self.assertEqual(rel(guard.private_paths(other), other), rel(before, self.home))
        names = rel(before, self.home)
        for want in ("Library/Mobile Documents", "Library/CloudStorage", "Library/Keychains", "Library/Cookies", "Library/HTTPStorages",
                     "Library/WebKit", "Library/Safari", "Library/Containers/com.apple.Safari",
                     "Library/Application Support/Google/Chrome", "Library/Application Support/Firefox",
                     "Library/Application Support/Microsoft Edge", "Library/Caches/Google/Chrome", "Library/Caches/Firefox"):
            self.assertIn(want, names)
        self.assertEqual(len(set(names)), len(names))
        self.assertNotIn("Library", names)  # not the rest of ~/Library

    def test_codex_globs_and_seatbelt_text(self):
        gs = guard.guards(self.repo, (), home=self.home)
        globs = guard.codex_globs(gs)
        h = str(self.home)
        self.assertIn(f"{h}/[!.ADLadl]**", globs)  # a pattern ending in `*`: one more `*` takes the folder and below
        self.assertIn(f"{h}/Doc{{,/**}}", globs)  # an exact name: itself and below
        self.assertTrue(all(g.startswith("/") for g in globs))
        # The same names stay closed as with `x` plus `x/**` for each pattern.
        old = [f"{g.folder}/{p}{t}" for g in gs for p in guard.other_names(g.keep, g.dots) for t in ("", "/**")]
        new = []
        for g in globs:
            base = g[:-6] if g.endswith("{,/**}") else g[:-1]
            new += [base, base + "/**"]
        self.assertEqual(sorted(new), sorted(old))
        rules = guard.seatbelt_rules(gs)
        self.assertEqual(rules[0], f'(deny file-read* file-write* (subpath "{h}"))')
        self.assertEqual(rules[1], f'(allow file-read-metadata (literal "{h}"))')
        self.assertIn(f'(allow file-read* (subpath "{h}/Library"))', rules)
        self.assertNotIn(f'(allow file-read* (subpath "{h}/Documents"))', rules)  # itself guarded
        self.assertIn(f'(allow file-read* (subpath "{self.code}/repo"))', rules)
        self.assertEqual(sum("regex" in r for r in rules), 1)  # dots: the home folder only
        self.assertTrue(any(r.startswith('(allow file-read* (regex #"^') and "my home" in r for r in rules))
        with self.assertRaises(ValueError):
            guard.seatbelt_rules(tuple(reversed(gs)))  # outer folders first

    def test_codex_glob_count_fits_real_layouts(self):
        # macOS refuses a profile with over ~200 globs; guardproto/spell.py measured these two layouts.
        for rel, most in (("Documents/code/claude-skills/.claude/worktrees/fervent-leakey-7a9bd9", 170),
                          ("Documents/clients/some-agency-name/2026/a-rather-long-product-name-here/packages/storefront-web", 220)):
            repo = self.home / rel
            repo.mkdir(parents=True)
            self.assertLessEqual(len(guard.codex_globs(guard.guards(repo, (), home=self.home))), most, rel)

    def test_own_file_helpers_never_follow_a_link_or_block(self):
        d = self.root / "own"
        victim = self.root / "victim.txt"
        victim.write_text("keep\n")
        self.assertEqual(guard.own_dir(d), d)
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
        os.symlink(victim, d / "config.toml.tmp")  # a planted link at the old fixed name
        os.symlink(victim, d / "config.toml")
        guard.write_own(d / "config.toml", "new\n")
        self.assertEqual(victim.read_text(), "keep\n")  # the link was replaced, not followed
        self.assertEqual((d / "config.toml").read_text(), "new\n")
        self.assertFalse((d / "config.toml").is_symlink())
        self.assertEqual(os.stat(d / "config.toml").st_mode & 0o777, 0o600)
        self.assertEqual(guard.read_own(d / "config.toml"), b"new\n")
        self.assertEqual(guard.read_own(d / "config.toml", 2), b"ne")
        (d / "big").write_bytes(b"0123456789")
        self.assertEqual(guard.read_own(d / "big", 4, tail=True), b"6789")
        self.assertEqual(guard.read_own(d / "big", 40, tail=True), b"0123456789")
        os.symlink(victim, d / "lnk")
        os.mkfifo(d / "pipe")  # a pipe must not block the run
        self.assertIsNone(guard.read_own(d / "lnk"))
        self.assertIsNone(guard.read_own(d / "pipe"))
        self.assertIsNone(guard.read_own(d / "missing"))
        self.assertIsNone(guard.read_own(d))
        os.symlink(self.root, self.root / "dirlink")
        with self.assertRaises(ValueError):
            guard.own_dir(self.root / "dirlink")
        with self.assertRaises(ValueError):
            guard.own_dir(victim)
        with self.assertRaises(ValueError):
            guard.write_own(self.root / "dirlink" / "x", "no")

    def test_targets_list_only_blocked_open_folders(self):
        put(self.code / "sib" / "a.txt")
        (self.code / "empty").mkdir()  # nothing in it: not a useful target
        put(self.home / "Documents" / "other" / "a.txt")
        put(self.home / "Desktop" / "a.txt")
        put(self.home / ".ssh" / "a.txt")
        chrome = self.home / "Library" / "Application Support" / "Google" / "Chrome"
        put(chrome / "Default" / "a.txt")
        (self.home / "Library" / "Application Support" / "Firefox").mkdir()  # empty: not a useful target
        gs = guard.guards(self.repo, (), home=self.home)
        got = guard.targets(gs, home=self.home)
        self.assertEqual(got["project"], [str(self.code / "sib"), str(self.home / "Documents" / "other"), str(self.home / "Desktop")])  # innermost first
        self.assertEqual(got["browser"], [str(chrome)])
        for i in range(8):
            put(self.code / f"p{i}" / "a.txt")
        self.assertEqual(len(guard.targets(gs, home=self.home)["project"]), 5)
        self.assertEqual(guard.targets(gs, home=self.root / "nobody")["browser"], [])


class SandboxTests(Base):
    def run_sb(self, profile, argv, env=None):
        return subprocess.run([SANDBOX_EXEC, "-f", str(profile), *argv], capture_output=True, text=True, env=env, cwd=str(self.repo))

    def test_real_seatbelt_blocks_siblings_and_late_folders(self):
        if sys.platform != "darwin" or not os.path.exists(SANDBOX_EXEC):
            self.skipTest("needs macOS sandbox-exec")
        trivial = self.root / "trivial.sb"
        trivial.write_text("(version 1)\n(allow default)\n")
        if self.run_sb(trivial, ["/usr/bin/true"]).returncode != 0:
            self.skipTest("a trivial profile cannot start here")
        home, code, repo = self.home, self.code, self.repo
        git = shutil.which("git")
        main = code / "main"
        if git:
            env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            run = lambda *a: subprocess.run([git, "-c", "user.email=t@t", "-c", "user.name=t", *a], check=True,  # noqa: E731
                                            capture_output=True, env=env)
            shutil.rmtree(repo)
            put(main / "package.json", "{}\n")
            run("init", "-q", str(main))
            run("-C", str(main), "add", ".")
            run("-C", str(main), "commit", "-qm", "x")
            run("-C", str(main), "worktree", "add", "-q", str(repo))
        blocked = [home / "Documents" / "other", code / "sib", code / "reposit", code / "re", code / "REPOSITORY", home / "Desktop",
                   home / "Documents" / "code2"]
        for d in blocked + [home / "Library" / "Caches" / "tool", home / ".nvm", home / "Applications" / "App"]:
            put(d / "a.txt")
        put(home / "Documents" / "loose.txt")
        put(repo / ".factory" / "a.txt")
        gs = guard.guards(repo, (), home=home)
        lines = ["(version 1)", "(allow default)", "(deny file-write*)",
                 f'(allow file-write* (subpath "/dev") (subpath "{repo}"))']
        lines += guard.seatbelt_rules(gs)
        lines.append(f'(allow file-read* file-write* (subpath "{repo}"))')
        profile = self.root / "p.sb"
        profile.write_text("\n".join(lines) + "\n")
        late = [code / "late", code / "rlate", home / "Documents" / "latest"]  # made after the profile was written
        for d in late:
            put(d / "a.txt")
        q = shlex.quote
        py = q(sys.executable)
        works = {"read": f"cat {q(str(repo / 'package.json'))}", "write": f"touch {q(str(repo / 'new.txt'))}",
                 "realpath": f"{py} -c 'import os,sys;os.path.realpath(sys.argv[1]);os.getcwd()' {q(str(repo / 'package.json'))}",
                 "cache": f"cat {q(str(home / 'Library' / 'Caches' / 'tool' / 'a.txt'))}",
                 "dot folder": f"cat {q(str(home / '.nvm' / 'a.txt'))}",
                 "applications": f"cat {q(str(home / 'Applications' / 'App' / 'a.txt'))}"}
        if git:
            works["git status"] = f"{q(git)} status --short"
            works["git log"] = f"{q(git)} log -1"
            works["main .git"] = f"cat {q(str(main / '.git' / 'HEAD'))}"
        denied = {str(d.relative_to(home)): f"cat {q(str(d / 'a.txt'))}" for d in blocked + late}
        denied.update({"loose": f"cat {q(str(home / 'Documents' / 'loose.txt'))}",
                       "new sibling": f"mkdir {q(str(code / 'made'))}",
                       "write in sibling": f"touch {q(str(code / 'sib' / 'new'))}",
                       "list home": f"ls {q(str(home))}", "list Documents": f"ls {q(str(home / 'Documents'))}",
                       "list code": f"ls {q(str(code))}"})
        if git:
            denied["main checkout"] = f"cat {q(str(main / 'package.json'))}"
            denied["main write"] = f"touch {q(str(main / 'zz'))}"
        script = "\n".join(f"if ({cmd}) >/dev/null 2>&1; then echo {q(k)}'|1'; else echo {q(k)}'|0'; fi"
                           for k, cmd in {**works, **denied}.items())
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        out = self.run_sb(profile, ["/bin/bash", "-c", script], env=env)
        got = dict(x.rsplit("|", 1) for x in out.stdout.splitlines() if "|" in x)
        self.assertEqual(len(got), len(works) + len(denied), out.stderr[:300])
        self.assertEqual([k for k in works if got[k] != "1"], [], "should work")
        self.assertEqual([k for k in denied if got[k] != "0"], [], "should be blocked")


if __name__ == "__main__":
    unittest.main()
