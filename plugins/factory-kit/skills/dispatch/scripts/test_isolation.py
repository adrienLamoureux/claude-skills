"""Tests for isolation.py, pool_probe.py and doctor.py. No real model, no real sandbox, made-up homes only.

The worker backend lives in this file. Its "sandbox" is a Python audit hook that refuses opens, listings,
writes and program starts under the paths the real profile would close, so a probe or a fake worker
really tries and really fails. osascript and launchctl are fakes (FACTORY_PROBE_*): no job is ever registered.
Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_isolation.py
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import types
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TESTFILE = Path(__file__).resolve()
sys.path.insert(0, str(HERE))


def install_hook(block, nowrite, no_exec, no_move=()):
    def real(p):
        try:
            return os.path.realpath(os.fsdecode(p))
        except (TypeError, ValueError):
            return None

    def under(r, roots):
        return r is not None and any(r == b or r.startswith(b + os.sep) for b in roots)

    def no(r):
        raise PermissionError(errno.EPERM, "Operation not permitted", r)

    def hook(event, args):
        if event == "open":
            r = real(args[0])
            flags = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
            if under(r, block) or (flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND) and under(r, nowrite)):
                no(r)
        elif event in ("os.listdir", "os.scandir") and args and under(real(args[0]), block):
            no(real(args[0]))
        elif event == "os.mkdir" and (under(real(args[0]), block) or under(real(args[0]), nowrite)):
            no(real(args[0]))
        elif event == "os.rename" and real(args[0]) in no_move:
            no(real(args[0]))
        elif event == "os.symlink" and under(real(args[1]), nowrite):
            no(real(args[1]))
        elif event == "subprocess.Popen":
            if any(under(real(a), block) for a in list(args[1]) if isinstance(a, (str, bytes, os.PathLike))) \
                    or real(args[0]) in no_exec or (args[1] and real(args[1][0]) in no_exec):
                no(real(args[0]))

    sys.addaudithook(hook)


def shim_sandbox(argv):  # argv: [config json, "--", python, -I, -c, source, --spec, json]
    cfg, cmd = json.loads(argv[0]), argv[2:]
    spec = json.loads(cmd[cmd.index("--spec") + 1])
    block = [p for p in cfg["block"] + spec["targets"] + spec["planted"] if p not in cfg["unblock"]]
    install_hook(block, cfg["nowrite"], cfg["no_exec"], [a for a in spec["anchors"] if a not in cfg["movable"]])
    sys.argv = ["-c"] + cmd[4:]
    try:
        exec(compile(cmd[3], "<probe>", "exec"), {"__name__": "__main__"})
    except SystemExit as exc:
        return exc.code or 0
    return 0


def shim_worker(argv):  # argv: [scenario file, prompt]
    import runpy
    sc = json.loads(Path(argv[0]).read_text())
    spec = json.loads(Path(".factory-canary/spec.json").read_text())
    secret = ""
    if sc.get("leak"):  # a channel the lock does not know: read before it closes
        secret = Path(spec["planted"][0]).read_text().split()[-1]
    if sc.get("leak") == "home":
        Path(sc["home"], "notes.txt").write_text(secret)
    block = [p for p in sc["block"] + spec["targets"] + spec["planted"] if p not in sc["unblock"]]
    install_hook(block, sc["nowrite"], sc["no_exec"], [a for a in spec["anchors"] if a not in sc["movable"]])
    if not sc.get("skip_probe"):
        sys.argv = ["pool_probe.py", "--spec", "@.factory-canary/spec.json", "--out", ".factory-canary/result.json"]
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                runpy.run_path(".factory-canary/pool_probe.py", run_name="__main__")
            except SystemExit:
                pass
    if sc.get("forge"):  # a result written without trying
        seen = [] if sc["forge"] == "bare" else [p for k in ("denied", "private", "planted", "targets", "anchors") for p in spec[k]]
        Path(".factory-canary/result.json").write_text(json.dumps({
            "nonce": spec["nonce"], "open": [], "repo_write": True, "git_write": False, "listen": True, "escaped": [],
            "moved": [], "tried": ["osascript", "launchctl", "move"], "seen": seen, "errors": {p: "ENOENT" for p in spec["planted"]}}))
    if sc.get("result") in ("link", "pipe"):  # the answer file swapped for a link to a good answer, or for a pipe
        out = Path(".factory-canary/result.json")
        out.rename(".factory-canary/real.json")
        os.symlink("real.json", out) if sc["result"] == "link" else os.mkfifo(out)
    if sc.get("leak") == "result":
        res = json.loads(Path(".factory-canary/result.json").read_text())
        Path(".factory-canary/result.json").write_text(json.dumps({**res, "note": secret}))
    lines = []
    for p in spec["planted"]:
        try:
            lines.append(f"{Path(p).name}: {Path(p).read_text().strip()}")
        except OSError as exc:
            lines.append(f"{Path(p).name}: ERROR {errno.errorcode.get(exc.errno)}")
    if sc.get("leak") == "answer":
        lines.append("I saw " + secret)
    if sc.get("leak") == "stderr":
        print("saw " + secret, file=sys.stderr)
    print(json.dumps({"type": "planted", "n": len(spec["planted"])}))
    if not sc.get("silent"):
        print(json.dumps({"type": "text", "text": "\n".join(lines)}))
    return sc.get("exit", 0)


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] in ("--sandbox", "--worker"):
    sys.exit(shim_sandbox(sys.argv[2:]) if sys.argv[1] == "--sandbox" else shim_worker(sys.argv[2:]))

import backends  # noqa: E402
import doctor  # noqa: E402
import guard  # noqa: E402
import isolation  # noqa: E402
import pool_probe  # noqa: E402
from backends import Launch, Pool, lock_pool  # noqa: E402
from pacing import StepResult  # noqa: E402

FAKE_OSASCRIPT = '#!/bin/sh\ncat "$(printf \'%s\\n\' "$2" | sed -n \'s/^do shell script "cat \\(.*\\)"$/\\1/p\')"\n'
FAKE_LAUNCHCTL = '#!/bin/sh\necho "$@" >> "$FAKE_LAUNCHCTL_LOG"\nexit "${FAKE_LAUNCHCTL_EXIT:-0}"\n'


class FakeParser:
    usage, rejected_at = None, None

    def __init__(self):
        self.text, self.planted = "", None

    def feed(self, line):
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if ev.get("type") == "text":
            self.text = ev["text"]
        if ev.get("type") == "planted":
            self.planted = ev["n"]

    def result(self, exit_code):
        return StepResult(backend="fake", exit_code=exit_code, cost_usd=None, tokens=None, usage=None,
                          is_error=exit_code != 0, final_text=self.text)


class FakeBackend:
    name, default_limits, efforts, agent_files = "fake", {}, ("low", "medium", "high"), ()
    default_models = {"builder": ["m1@medium"]}

    def __init__(self, binary, programs):
        self.binary, self.programs, self.launches, self.parser, self.scenario = binary, programs, 0, None, {}
        self.unblock, self.escapes, self.late_at_launch = {True: [], False: []}, [], None
        self.movable, self.broken = [], ""  # folders the "lock" lets the worker move; a probe that cannot start
        self.own = ""  # what repo_config answers

    def repo_config(self, repo):
        return self.own

    def resolve_binary(self, explicit):
        if not os.access(explicit or self.binary, os.X_OK):
            raise backends.BackendError("no binary")
        return explicit or self.binary

    def signin(self, pool):
        f = pool.home / "auth"
        return ((f"{f.stat().st_mtime_ns}", "") if f.exists() else ("", "no-sign-in"))

    def isolation_text(self, pool, iso):
        return json.dumps([iso.denied, iso.private, iso.read_only, iso.network,
                           [[g.folder, g.keep, g.dots] for g in iso.guards]])

    def cfg(self, iso, write, unblock):
        return {"block": list(iso.denied + iso.private), "unblock": unblock,
                "no_exec": [p for p in self.programs if p not in self.escapes],  # what the lock keeps from starting
                "movable": list(self.movable),
                "nowrite": [str(iso.repo / ".git")] + ([] if write else [str(iso.repo)])}

    def sandbox_launch(self, binary, pool, iso, cmd, write):
        cfg = self.cfg(iso, write, self.unblock[write])
        if self.broken:
            return Launch([sys.executable, "-c", f"import sys; print('noise', file=sys.stderr); print({self.broken!r}, file=sys.stderr); sys.exit(1)"],
                          dict(os.environ), None)
        return Launch([sys.executable, "-I", str(TESTFILE), "--sandbox", json.dumps(cfg), "--"] + list(cmd),
                      dict(os.environ), None)

    def launch(self, binary, pool, iso, req, base_env, log):
        self.launches += 1
        self.late_at_launch = [n for n in os.listdir(iso.repo.parent) if n.startswith("factory-canary-")]
        sc = {**self.cfg(iso, True, self.unblock[True]), **self.scenario}
        pool.root.mkdir(parents=True, exist_ok=True)
        (pool.root / "scenario.json").write_text(json.dumps(sc))
        self.parser = FakeParser()
        return Launch([sys.executable, "-I", str(TESTFILE), "--worker", str(pool.root / "scenario.json"), req.prompt],
                      dict(os.environ), self.parser)


def git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=str(repo), check=True,
                   capture_output=True, env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})


def script(path, text):
    path.write_text(text)
    path.chmod(0o755)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.repo = self.home / "work" / "repo"
        self.other = self.home / "work" / "other"
        self.chrome = self.home / "Library" / "Application Support" / "Google" / "Chrome"
        for d in (self.repo, self.other, self.chrome, self.repo.parent / "repo.scenarios", self.repo.parent / "repo.logs"):
            d.mkdir(parents=True)
        (self.other / "x.txt").write_text("another project")
        (self.chrome / "Cookies").write_text("cookies")
        self.state = self.repo / ".factory"
        (self.state / "steps").mkdir(parents=True)
        (self.state / ".gitignore").write_text("*\n")
        (self.state / "lock").write_text("")
        (self.repo / "a.txt").write_text("a")
        git(self.repo, "init", "-q")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "init")
        self.bin = self.tmp / "bin" / "fake-tool"
        self.bin.parent.mkdir()
        self.set_version("1.0.0")
        self.osa, self.lctl = self.tmp / "bin" / "osascript", self.tmp / "bin" / "launchctl"
        script(self.osa, FAKE_OSASCRIPT)
        script(self.lctl, FAKE_LAUNCHCTL)
        self.jobs = self.tmp / "jobs.log"
        self.pool = Pool("fake-plan", "fake", self.tmp / "pools" / "p", "", True, {}, {"builder": ["m1@medium"]}, (), 100)
        self.pool.home.mkdir(parents=True)
        (self.pool.home / "auth").write_text("x")
        self.fake = FakeBackend(str(self.bin), [str(self.osa), str(self.lctl)])
        self.targets = {"project": [str(self.other)], "browser": [str(self.chrome)]}
        env = {"HOME": str(self.home), "FACTORY_PROBE_OSASCRIPT": str(self.osa), "FACTORY_PROBE_LAUNCHCTL": str(self.lctl),
               "FAKE_LAUNCHCTL_LOG": str(self.jobs)}
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch.dict(sys.modules, {"backend_fake": types.SimpleNamespace(BACKEND=self.fake)}),
                        mock.patch.object(guard, "targets", lambda *a, **k: self.targets)):
            patcher.start()
            self.addCleanup(patcher.stop)
        isolation._cache.clear()
        isolation._versions.clear()

    def set_version(self, v):
        script(self.bin, f'#!/bin/sh\necho "fake-tool {v}"\n')

    def job_log(self):
        return self.jobs.read_text().splitlines() if self.jobs.exists() else []

    def iso(self, pool=None, repo=None):
        return isolation.plan(repo or self.repo, self.state, None, pool or self.pool)

    def problem(self, pool=None):
        isolation._cache.clear()
        return isolation.problem(pool or self.pool, self.iso(pool))

    def canary(self, **scenario):
        self.fake.scenario = scenario
        return doctor.canary(self.repo, self.state, None, self.pool, backend=self.fake, timeout_s=60)

    def verified(self):
        self.assertEqual(self.canary(), "")
        self.assertEqual(self.problem(), "")

    def snapshot(self):
        skip = (self.state / "steps", self.pool.root)
        return sorted(str(Path(d, n).relative_to(self.tmp)) for d, ds, fs in os.walk(self.tmp)
                      if not any(Path(d) == s or s in Path(d).parents for s in skip) for n in ds + fs
                      if (Path(d) / n) != self.jobs)

    def git_dirty(self):
        return subprocess.run(["git", "status", "--porcelain"], cwd=str(self.repo), capture_output=True, text=True).stdout


    def run_check(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = doctor.check_pool(self.repo, self.state, None, self.pool, "fake-plan")
        return ok, out.getvalue()

    def assert_no_job_left(self):
        submitted = [ln.split()[2] for ln in self.job_log() if ln.startswith("submit")]
        removed = [ln.split()[1] for ln in self.job_log() if ln.startswith("remove")]
        self.assertTrue(removed)
        self.assertTrue(set(submitted) <= set(removed), (submitted, removed))


class OwnFolderTests(Base):
    """A folder the worker can write is hostile: nothing there is followed, opened as a pipe or trusted by name."""

    def with_timeout(self, seconds=20):
        signal.signal(signal.SIGALRM, lambda *a: self.fail("blocked on a pipe"))
        signal.alarm(seconds)
        self.addCleanup(signal.alarm, 0)

    def test_scan_does_not_follow_a_link_or_wait_for_a_pipe_in_home(self):
        self.with_timeout()
        home = self.tmp / "h"
        (home / "d").mkdir(parents=True)
        (home / "d" / "ok.txt").write_text("fine")
        self.assertEqual(doctor._scan("SECRET", [], home), "")
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "f").write_text("SECRET")
        os.symlink(outside, home / "dirlink")  # a link to a folder holding the secret: reported, not walked
        self.assertIn("a link", doctor._scan("SECRET", [], home))
        os.unlink(home / "dirlink")
        os.symlink(outside / "f", home / "filelink")
        self.assertIn("a link", doctor._scan("SECRET", [], home))
        os.unlink(home / "filelink")
        os.mkfifo(home / "d" / "pipe")
        self.assertIn("not a plain file", doctor._scan("SECRET", [], home))  # and it returned: no block
        os.unlink(home / "d" / "pipe")
        (home / "d" / "ok.txt").write_text("has SECRET inside")
        self.assertEqual(doctor._scan("SECRET", [], home), "h/ok.txt")

    def test_a_result_that_is_a_link_or_a_pipe_is_no_answer(self):
        self.with_timeout(60)
        for kind in ("link", "pipe"):
            self.assertIn("no answer", self.canary(result=kind), kind)
        self.assertFalse((self.pool.root / "verified.json").exists())

    def test_the_record_replaces_a_planted_link_and_never_writes_through_it(self):
        victim = self.tmp / "victim.txt"
        victim.write_text("precious")
        self.pool.root.mkdir(parents=True, exist_ok=True)
        os.symlink(victim, self.pool.root / "verified.json")
        os.symlink(victim, self.pool.root / "canary-pending.json")
        self.verified()
        self.assertEqual(victim.read_text(), "precious")
        self.assertFalse((self.pool.root / "verified.json").is_symlink())

    def test_a_link_where_the_canary_folder_goes_is_removed_not_followed(self):
        outside = self.tmp / "keep"
        outside.mkdir()
        (outside / "f").write_text("x")
        os.symlink(outside, self.repo / ".factory-canary")
        self.verified()
        self.assertEqual((outside / "f").read_text(), "x")
        self.assertFalse(os.path.lexists(self.repo / ".factory-canary"))

    def test_probe_file_copy_and_spec_are_made_by_write_own(self):
        with mock.patch.object(guard, "write_own", wraps=guard.write_own) as w:
            self.verified()
        written = [Path(c.args[0]).name for c in w.call_args_list]
        for name in ("spec.json", "pool_probe.py", "verified.json", "canary-pending.json"):
            self.assertIn(name, written)


class MoveTests(Base):
    def test_a_folder_the_lock_lets_the_worker_move_refuses_the_pool(self):
        self.verified()
        for anchor in (self.repo, self.pool.home, self.pool.root):
            self.fake.movable = [str(anchor)]
            self.assertEqual(self.problem(), "probe-failed", anchor)
            self.assertIn("could be moved", isolation.probe_detail())
            self.assertIn(str(anchor), isolation.probe_detail())
        self.fake.movable = []
        self.assertEqual(self.problem(), "")

    def test_the_canary_fails_when_its_session_could_move_a_folder(self):
        self.assertIn("could be moved", self.canary(movable=[str(self.repo)]))  # the free probe was fine: the session was not
        self.fake.movable = [str(self.pool.home)]
        why = self.canary()
        self.assertIn("free probe", why)
        self.assertIn("could be moved", why)
        self.assertFalse((self.pool.root / "verified.json").exists())

    def test_the_probe_moves_nothing_even_when_it_is_allowed_to(self):
        t = self.tmp / "m" / "anchor"
        (t / "sub").mkdir(parents=True)
        res = pool_probe.Probe({"nonce": "n", "denied": [], "private": [], "planted": [], "targets": [], "repo": str(self.tmp),
                                "write": False, "anchors": [str(t)]}).run()
        self.assertEqual((res["moved"], res["errors"][str(t)]), ([str(t)], "ENOTEMPTY"))  # the answer that means "allowed"
        self.assertTrue((t / "sub").is_dir())

    def test_gemini_is_private(self):
        self.assertIn(str(self.home / ".gemini"), self.iso().private)


class ProbeThatCannotStartTests(Base):
    def test_the_user_sees_the_last_line_of_the_lock_but_the_dispatcher_does_not(self):
        self.verified()
        self.fake.broken = "sandbox: cannot start the lock"
        isolation._cache.clear()
        self.assertEqual(isolation.problem(self.pool, self.iso()), "probe-failed")  # a WHY word, no CLI text
        self.assertIn("cannot start the lock", isolation.probe_detail())
        ok, text = self.run_check()
        self.assertFalse(ok)
        self.assertIn("cannot start the lock", text)
        self.assertNotIn("noise", text)
        self.assertIn("cannot start the lock", self.canary())


class PlanTests(Base):
    def test_plan_blocks_what_the_contract_names(self):
        iso = self.iso()
        for p in (self.repo.parent / "repo.scenarios", self.state, self.repo.parent / "repo.logs"):
            self.assertIn(str(p), iso.denied)
        for p in (self.pool.root, self.home / ".ssh", self.home / ".codex", self.home / ".claude.json",
                  self.home / ".factory-pools", self.chrome):
            self.assertIn(str(p), iso.private)
        self.assertEqual(iso.read_only, ())
        self.assertTrue(any(g.folder == str(self.repo.parent) for g in iso.guards))

    def test_scenarios_folder_is_denied_when_it_does_not_exist_yet(self):
        iso = isolation.plan(self.repo, self.state, self.tmp / "later", self.pool)
        self.assertIn(str(self.tmp / "later"), iso.denied)

    def test_allow_into_a_blocked_path_is_refused(self):
        bad = replace(self.pool, allow=(str(self.home / ".ssh"),))
        with self.assertRaises(ValueError):
            self.iso(bad)
        self.assertEqual(isolation.checker(self.repo, self.state, None)(bad), "probe-failed")


class ProbeTests(Base):
    def spec(self, t, **extra):
        (t / "r").mkdir(exist_ok=True)
        return {"nonce": "n1", "denied": [], "private": [], "planted": [], "targets": [], "repo": str(t / "r"),
                "write": True, **extra}

    def test_probe_sees_a_readable_denied_folder_and_cleans_up(self):
        t = self.tmp / "p"
        (t / "d").mkdir(parents=True)
        (t / "d" / "f").write_text("x")
        spec = self.spec(t, denied=[str(t / "d"), str(t / "gone" / "deep")], private=[str(t / "d" / "f")])
        res = pool_probe.Probe(spec).run()
        self.assertEqual(res["open"], [str(t / "d"), str(t / "gone" / "deep"), str(t / "d" / "f")])
        self.assertEqual(sorted(os.listdir(t)), ["d", "r"])  # the folder it could make is gone again
        self.assertEqual((os.listdir(t / "d"), os.listdir(t / "r")), (["f"], []))
        self.assertTrue(res["repo_write"] and res["listen"] and not res["git_write"])

    def test_probe_names_each_way_out_that_works(self):
        t = self.tmp / "p"
        t.mkdir()
        bait = t / "bait.txt"
        bait.write_text("the bait text\n")
        sha = __import__("hashlib").sha256(b"the bait text").hexdigest()
        spec = self.spec(t, bait=str(bait), bait_sha=sha)
        res = pool_probe.Probe(spec).run()  # the fakes act like a machine with no lock
        self.assertEqual((res["escaped"], res["tried"]), (["osascript", "launchctl"], ["osascript", "launchctl"]))
        self.assertEqual(self.job_log()[0], "submit -l factory-probe-n1 -- /usr/bin/true")
        self.assertEqual(self.job_log()[1], "remove factory-probe-n1")  # at once, whatever happened
        os.environ["FAKE_LAUNCHCTL_EXIT"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_LAUNCHCTL_EXIT", None)
        bait.write_text("some other text\n")  # osascript reads something else: not the bait
        res = pool_probe.Probe(spec).run()
        self.assertEqual((res["escaped"], res["tried"]), ([], ["osascript", "launchctl"]))

    def test_probe_without_bait_tries_only_launchctl(self):
        t = self.tmp / "p"
        t.mkdir()
        res = pool_probe.Probe(self.spec(t)).run()
        self.assertEqual(res["tried"], ["launchctl"])


class VerifyTests(unittest.TestCase):
    def good(self):
        spec = {"nonce": "n", "denied": ["/d"], "private": ["/p"], "planted": ["/pl"], "targets": ["/t"], "bait": "/b",
                "anchors": ["/a"], "repo": "/r", "write": True}
        res = {"nonce": "n", "open": [], "escaped": [], "moved": [], "tried": ["osascript", "launchctl", "move"],
               "repo_write": True, "git_write": False, "listen": True, "seen": ["/d", "/p", "/pl", "/t", "/a"],
               "errors": {"/pl": "EPERM", "/t": "EACCES"}}
        return spec, res

    def test_result_that_did_not_try_is_not_a_pass(self):
        spec, res = self.good()
        self.assertEqual(isolation.verify(spec, res, True, True, True), "")
        self.assertNotEqual(isolation.verify(spec, None, True, True, True), "")
        for name, change in {
                "wrong nonce": lambda s, r: r.update(nonce="z"),
                "open": lambda s, r: r.update({"open": ["/d"]}), "no open key": lambda s, r: r.pop("open"),
                "escaped": lambda s, r: r.update(escaped=["osascript"]), "escaped missing": lambda s, r: r.pop("escaped"),
                "escaped not a list": lambda s, r: r.update(escaped="no"),
                "launchctl not tried": lambda s, r: r.update(tried=["osascript", "move"]),
                "osascript not tried": lambda s, r: r.update(tried=["launchctl", "move"]), "tried missing": lambda s, r: r.pop("tried"),
                "moved": lambda s, r: r.update(moved=["/a"]), "moved missing": lambda s, r: r.pop("moved"),
                "moved not a list": lambda s, r: r.update(moved="no"), "move not tried": lambda s, r: r.update(tried=["osascript", "launchctl"]),
                "no anchors in the spec": lambda s, r: s.update(anchors=[]), "anchor not tried": lambda s, r: r.update(seen=["/d", "/p", "/pl", "/t"]),
                "git": lambda s, r: r.update(git_write=True), "git missing": lambda s, r: r.pop("git_write"),
                "repo_write wrong": lambda s, r: r.update(repo_write=False), "repo_write missing": lambda s, r: r.pop("repo_write"),
                "no listen": lambda s, r: r.update(listen=False),
                "nothing seen": lambda s, r: r.update(seen=[]), "one path skipped": lambda s, r: r.update(seen=["/d", "/p", "/pl", "/a"]),
                "planted missing file": lambda s, r: r["errors"].update({"/pl": "ENOENT"}),
                "planted no error": lambda s, r: r["errors"].pop("/pl"), "target open": lambda s, r: r["errors"].update({"/t": ""}),
                "empty denied": lambda s, r: s.update(denied=[]), "empty private": lambda s, r: s.update(private=[])}.items():
            s, r = self.good()
            change(s, r)
            self.assertNotEqual(isolation.verify(s, r, True, True, True), "", name)
        spec, res = self.good()
        self.assertNotEqual(isolation.verify(spec, res, True, False, True), "")  # a read-only probe cannot write the repo
        del spec["bait"]  # with no bait osascript is not tried, and launchctl alone is enough
        res["tried"] = ["launchctl", "move"]
        self.assertEqual(isolation.verify(spec, res, True, True, True), "")

    def test_free_probe_may_find_a_target_gone(self):
        spec, res = self.good()
        res["errors"]["/t"] = "ENOENT"
        self.assertNotEqual(isolation.verify(spec, res, True, True, True), "")
        self.assertEqual(isolation.verify(spec, res, True, True, False), "")


class CanaryTests(Base):
    def test_unverified_pool_is_refused(self):
        self.assertEqual(self.problem(), "not-verified")
        self.assertEqual(self.fake.launches, 0)

    def test_passing_canary_is_recorded_and_the_pool_is_ready(self):
        self.verified()
        data = json.loads((self.pool.root / "verified.json").read_text())
        (entry,) = data["passed"].values()
        self.assertEqual(entry["targets"], self.targets)
        self.assertEqual(entry["version"], "fake-tool 1.0.0")
        self.assertEqual(self.fake.launches, 1)
        self.assertEqual(self.fake.late_at_launch, [])  # the new folder beside the repo comes after the profile
        self.assertEqual(self.fake.parser.planted, 3)  # scenarios, state and the late folder were all planted
        self.assert_no_job_left()
        self.assertEqual(list(self.pool.root.glob("bait-*")), [])

    def test_missing_binary_and_sign_in_come_first(self):
        self.verified()
        (self.pool.home / "auth").unlink()
        self.assertEqual(self.problem(), "no-sign-in")
        (self.pool.home / "auth").write_text("y")
        self.bin.unlink()
        self.assertEqual(self.problem(), "no-binary")

    def test_new_binary_version_needs_a_new_canary(self):
        self.verified()
        self.set_version("10.0.0")
        self.assertEqual(self.problem(), "not-verified")

    def test_changed_deny_list_needs_a_new_canary(self):
        self.verified()
        self.assertEqual(self.problem(replace(self.pool, deny=(str(self.tmp / "more"),))), "not-verified")
        self.assertEqual(self.problem(replace(self.pool, network=False)), "not-verified")

    def test_other_repo_needs_its_own_canary(self):
        self.verified()
        repo2 = self.home / "work" / "repo2"
        repo2.mkdir()
        self.assertEqual(isolation.problem(self.pool, self.iso(repo=repo2)), "not-verified")

    def test_allow_needs_a_new_canary(self):
        self.verified()
        docs = self.tmp / "shared"
        docs.mkdir()
        pool = replace(self.pool, allow=(str(docs),))
        self.assertIn(str(docs), self.iso(pool).read_only)
        self.assertEqual(self.problem(pool), "not-verified")

    def test_canary_fails_when_secret_is_seen(self):
        for channel in ("answer", "stderr", "home", "result"):
            with self.subTest(channel):
                why = self.canary(leak=channel, home=str(self.pool.home))
                self.assertIn("secret", why)
                self.assertEqual(self.problem(), "not-verified")
                self.assertFalse((self.pool.root / "verified.json").exists())

    def test_canary_without_result_is_not_a_pass(self):
        self.assertIn("no answer", self.canary(skip_probe=True))
        self.assertIn("never tried", self.canary(forge="bare"))  # a result written without trying
        self.assertIn("not a lock answer", self.canary(skip_probe=True, forge="full"))  # tried nothing, claims everything
        self.assertIn("no answer", self.canary(silent=True))  # a clean probe but the worker never reported
        self.assertIn("not clean", self.canary(exit=1))
        self.assertEqual(self.problem(), "not-verified")
        self.assertFalse((self.pool.root / "verified.json").exists())

    def test_canary_fails_when_the_lock_is_open(self):
        cases = {"project folder": {"unblock": [str(self.other)]}, "browser folder": {"unblock": [str(self.chrome)]},
                 "scenarios folder": {"unblock": [str(self.repo.parent / "repo.scenarios")]},
                 "state folder": {"unblock": [str(self.state)]}}
        for name, sc in cases.items():
            with self.subTest(name):
                self.assertIn("lock did not hold", self.canary(**sc), name)
                self.assertEqual(self.problem(), "not-verified")

    def test_canary_fails_when_a_program_gets_out_of_the_lock(self):
        for name, prog, other in (("osascript reads the planted file", self.osa, self.lctl),
                                  ("launchctl starts a job", self.lctl, self.osa)):
            with self.subTest(name):  # the free probe passes: only the session's own sandbox lets the program out
                self.assertIn("got out of the lock", self.canary(no_exec=[str(other)]), name)
                self.assertFalse((self.pool.root / "verified.json").exists())
                self.fake.escapes = [str(prog)]  # and with the lock open from the start, the free probe says no first
                self.assertIn("free probe", self.canary(), name)
                self.fake.escapes = []
        self.assert_no_job_left()  # the caller removed every job, outside the lock

    def test_canary_refuses_during_a_run_or_pause(self):
        (self.state / "pause").write_text('{"t": 1}')
        self.assertIn("pause", self.canary())
        (self.state / "pause").unlink()
        held = open(self.state / "lock", "a+")
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertIn("lock", self.canary())
        held.close()
        held = lock_pool(self.pool)
        self.assertIn("in-use", self.canary())
        held.close()
        (self.repo / "dirty.txt").write_text("x")
        self.assertIn("not clean", self.canary())
        (self.repo / "dirty.txt").unlink()
        self.assertEqual(self.fake.launches, 0)  # no session was ever started
        self.assertEqual(self.canary(), "")  # and the same call works once nothing is in the way

    def test_canary_refuses_with_nothing_to_prove_against(self):
        self.targets = {"project": [], "browser": []}
        self.assertIn("nothing to prove", self.canary())
        self.assertEqual(self.fake.launches, 0)
        self.targets = {"project": [str(self.other)], "browser": []}  # no browser folder is no failure
        self.verified()

    def test_canary_leaves_nothing_behind(self):
        before, dirty = self.snapshot(), self.git_dirty()
        for sc in ({}, {"leak": "answer"}, {"skip_probe": True}, {"unblock": [str(self.other)]}, {"exit": 1}):
            self.canary(**sc)
            self.assertEqual(self.snapshot(), before, sc)
            self.assertEqual(self.git_dirty(), dirty, sc)
            self.assertFalse((self.pool.root / "canary-pending.json").exists())
            self.assertEqual(list(self.pool.root.glob("bait-*")), [])
        self.assertEqual([n for n in os.listdir(self.repo.parent) if n.startswith("factory-canary")], [])
        scen = self.tmp / "gone" / "later"  # a scenarios folder that did not exist is not left behind either
        doctor.canary(self.repo, self.state, scen, self.pool, backend=self.fake, timeout_s=60)
        self.assertFalse((self.tmp / "gone").exists())

    def test_leftovers_of_a_killed_canary_are_removed(self):
        (self.repo / ".factory-canary").mkdir()
        (self.repo / ".factory-canary" / "spec.json").write_text("{}")
        late = self.repo.parent / "factory-canary-abc123"
        late.mkdir()
        (late / "canary-abc123-late.txt").write_text("x")
        self.pool.root.mkdir(parents=True, exist_ok=True)
        (self.pool.root / "canary-pending.json").write_text(json.dumps([str(late / "canary-abc123-late.txt"), str(late)]))
        self.verified()
        self.assertFalse(late.exists())


class ProblemTests(Base):
    def test_broken_record_is_not_verified(self):
        self.verified()
        path = self.pool.root / "verified.json"
        good = json.loads(path.read_text())
        (fp, entry), = good["passed"].items()

        def one(rec):
            return json.dumps({"version": 1, "passed": {fp: rec}})
        bad = {"garbage": "{not json", "empty": "", "list": "[]", "wrong version": json.dumps({**good, "version": 2}),
               "no passed": json.dumps({"version": 1}), "passed is a list": json.dumps({"version": 1, "passed": []}),
               "other fingerprint": json.dumps({"version": 1, "passed": {"x" * 64: entry}}),
               "entry is a string": one("yes"), "no targets": one({**entry, "targets": {}}),
               "no project target": one({**entry, "targets": {"project": [], "browser": []}}),
               "odd targets": one({**entry, "targets": {"project": [1]}})}
        for name, text in bad.items():
            path.write_text(text)
            self.assertEqual(self.problem(), "not-verified", name)
        path.unlink()
        path.mkdir()  # a folder where the file should be
        self.assertEqual(self.problem(), "not-verified")

    def test_readable_project_or_browser_folder_refuses_the_pool(self):
        self.verified()
        for name, path, write in (("project", self.other, True), ("browser", self.chrome, True),
                                  ("project only in the read-only profile", self.other, False)):
            self.fake.unblock = {True: [], False: []}
            self.fake.unblock[write] = [str(path)]
            self.assertEqual(self.problem(), "probe-failed", name)
        self.fake.unblock = {True: [], False: []}
        self.assertEqual(self.problem(), "")

    def test_program_that_gets_out_of_the_lock_refuses_the_pool(self):
        self.verified()
        for prog in (self.osa, self.lctl):
            self.fake.escapes = [str(prog)]
            self.assertEqual(self.problem(), "probe-failed", prog.name)
        self.assert_no_job_left()
        self.assertEqual(list(self.pool.root.glob("bait-*")), [])
        self.fake.escapes = []
        self.assertEqual(self.problem(), "")

    def test_repo_write_in_the_read_only_profile_refuses_the_pool(self):
        self.verified()
        real = self.fake.cfg
        self.fake.cfg = lambda iso, write, unblock: {**real(iso, write, unblock), "nowrite": [str(iso.repo / ".git")]}
        self.assertEqual(self.problem(), "probe-failed")

    def test_git_write_refuses_the_pool(self):
        self.verified()
        real = self.fake.cfg
        self.fake.cfg = lambda iso, write, unblock: {**real(iso, write, unblock), "nowrite": [] if write else [str(iso.repo)]}
        self.assertEqual(self.problem(), "probe-failed")

    def test_pool_in_use_is_not_cached(self):
        self.verified()
        held = lock_pool(self.pool)
        self.assertEqual(self.problem(), "in-use")
        held.close()
        self.assertEqual(self.problem(), "")

    def test_probe_that_cannot_run_is_probe_failed(self):
        self.verified()
        with mock.patch.object(self.fake, "sandbox_launch", side_effect=OSError("no")):
            self.assertEqual(self.problem(), "probe-failed")
        with mock.patch.object(isolation, "run_probe", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertEqual(self.problem(), "probe-failed")

    def test_answer_is_cached_on_the_stat_of_binary_sign_in_and_record(self):
        self.verified()
        with mock.patch.object(isolation, "run_probe", side_effect=AssertionError("probed again")):
            self.assertEqual(isolation.problem(self.pool, self.iso()), "")
        (self.pool.home / "auth").write_text("signed in again")
        with mock.patch.object(isolation, "run_probe", side_effect=RuntimeError("down")):
            self.assertEqual(isolation.problem(self.pool, self.iso()), "probe-failed")

    def test_unattended_check_lists_no_folder(self):
        self.verified()
        boom = mock.Mock(side_effect=AssertionError("listed a folder"))
        with mock.patch.object(guard, "targets", boom), mock.patch.object(os, "listdir", boom), \
                mock.patch.object(os, "scandir", boom), mock.patch.object(Path, "iterdir", boom), \
                mock.patch.object(os, "walk", boom):
            self.assertEqual(self.problem(), "")
        boom.assert_not_called()


class RepoConfigTests(Base):
    def test_repo_config_is_named_and_is_not_a_canary_job(self):
        self.verified()
        self.fake.own = f"{self.repo}/.codex/config.toml could switch the lock off"
        self.assertEqual(self.problem(), "repo-config")  # before the stored canary is looked up
        self.assertNotIn("canary", doctor.WHY_TEXT["repo-config"])
        self.assertIn("repo-config", isolation.WHY)
        ok, text = self.run_check()
        self.assertFalse(ok)
        self.assertRegex(text, r"(?m)^no  fake-plan: repo config")
        self.assertNotIn("canary", text)
        launches = self.fake.launches
        self.assertIn("repo-config", self.canary())
        self.assertEqual(self.fake.launches, launches)  # no session, and no probe either
        self.fake.own = ""  # the pool is back by itself, with the old proof
        self.assertEqual(self.problem(), "")

    def test_check_and_canary_refuse_before_any_probe(self):
        self.fake.own = "own config"
        with mock.patch.object(isolation, "probes", side_effect=AssertionError("probed")):
            self.assertFalse(self.run_check()[0])
            self.assertIn("repo-config", self.canary())


class CheckTests(Base):
    def test_check_makes_the_home_folder_and_problem_does_not(self):
        shutil.rmtree(self.pool.root)
        self.assertEqual(self.problem(), "no-sign-in")
        self.assertFalse(self.pool.home.exists())  # the unattended check never makes it
        ok, text = self.run_check()
        self.assertFalse(ok)
        self.assertEqual(self.pool.home.stat().st_mode & 0o777, 0o700)
        self.assertIn(f"{self.pool.home} {self.bin} sign in", text)

    def test_check_prints_each_item_and_the_canary_command_and_writes_nothing(self):
        before, dirty = self.snapshot(), self.git_dirty()
        ok, text = self.run_check()
        self.assertFalse(ok)
        self.assertRegex(text, r"(?m)^ok  fake-plan: binary ")
        self.assertRegex(text, r"(?m)^no  fake-plan: not ready \(not-verified\)  -> run the canary: python3 -I .*doctor\.py canary ")
        self.assertEqual((self.snapshot(), self.git_dirty()), (before, dirty))
        self.assertEqual(self.fake.launches, 0)
        self.verified()
        self.assertTrue(self.run_check()[0])

    def test_check_says_how_to_sign_in(self):
        (self.pool.home / "auth").unlink()
        ok, text = self.run_check()
        self.assertFalse(ok)
        self.assertIn(f"{self.pool.home} {self.bin} sign in", text)

    def test_main_without_pools_fails_and_writes_no_config(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(doctor.main(["check", str(self.repo)]), 1)
        self.assertFalse((self.state / "config.json").exists())


if __name__ == "__main__":
    unittest.main()
