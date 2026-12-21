"""Tests for backend_codex.py and fake_codex.py. Only the fake runs; no real codex, model or sign-in.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_backend_codex.py
"""
from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import backend_codex  # noqa: E402
import guard  # noqa: E402
from backend_codex import BACKEND, CodexParser  # noqa: E402
from backends import BackendError, Isolation, Pool, StepRequest, WORKER_RULES, get_backend  # noqa: E402
from store import parse_verdict  # noqa: E402

CHROME = "Library/Application Support/Google/Chrome/Default"
FORBIDDEN = ("--sandbox", "-s", "--ignore-user-config", "--ephemeral", "-c", "--config",
             "--dangerously-bypass-approvals-and-sandbox")


def write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def event(**kw) -> str:
    return json.dumps(kw)


def done(use=None) -> str:
    return event(type="turn.completed", usage=use or {"input_tokens": 1000, "cached_input_tokens": 400, "output_tokens": 50})


def message(text: str) -> str:
    return event(type="item.completed", item={"id": "i1", "type": "agent_message", "text": text})


def rules_of(config: str) -> dict:
    """The filesystem rules of a written config.toml: path or glob -> rule."""
    out, on = {}, False
    for line in config.splitlines():
        if line.startswith("["):
            on = line == "[permissions.factory.filesystem]"
        elif on and line.strip():
            key, _, value = line.rpartition(" = ")
            assert key not in out, f"rule written twice: {key}"
            out[json.loads(key)] = json.loads(value)
    return out


def covered(path: str, rules: dict) -> bool:
    """Is the path denied? A literal rule covers its subtree; in a glob `*` stays inside one name, `/**` means anything below."""
    parts = path.split("/")
    expanded = []
    for key, value in rules.items():  # the short spellings guard.codex_globs writes: `n{,/**}` and `x**` (= `x*` and `x*/**`)
        last = key.rsplit("/", 1)[-1]
        if key.endswith("{,/**}"):
            expanded += [(key[:-6], value), (key[:-6] + "/**", value)]
        elif last.endswith("**") and last != "**":
            expanded += [(key[:-1], value), (key[:-1] + "/**", value)]
        else:
            expanded.append((key, value))
    for key, value in expanded:
        if value != "deny":
            continue
        if path == key or path.startswith(key + "/"):
            return True
        pat = key.split("/")
        deep = pat[-1] == "**"
        pat = pat[:-1] if deep else pat
        if len(parts) >= len(pat) + (1 if deep else 0) and all(fnmatch.fnmatchcase(a, b) for a, b in zip(parts, pat)) and (deep or len(parts) == len(pat)):
            return True
    return False


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="codex-test-")).resolve()
        cls.home = cls.tmp / "home"
        for d in ("Documents/other", "Documents/code/sib", "Desktop", ".ssh", CHROME, "Library/Caches/tool", ".nvm"):
            write(cls.home / d / "a.txt")
        main, cls.repo = cls.home / "Documents/code/main", cls.home / "Documents/code/repo"
        git = lambda *a: subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], check=True, capture_output=True)
        git("init", "-q", str(main))
        write(main / "package.json", "{}")
        git("-C", str(main), "add", ".")
        git("-C", str(main), "commit", "-qm", "x")
        git("-C", str(main), "worktree", "add", "-q", str(cls.repo))
        cls.guards = guard.guards(cls.repo, (), home=cls.home)
        cls.git_dirs = guard.git_dirs(cls.repo)
        cls.scen_dir = cls.home / "scenarios-not-there"
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def pool(self, network=True) -> Pool:
        type(self).n += 1
        return Pool("chatgpt-plan", "codex", self.tmp / f"pool{self.n}", "", network, {}, {}, (), 100)

    def iso(self, pool, **kw) -> Isolation:
        args = dict(repo=self.repo, denied=(self.scen_dir, self.repo / ".factory"),
                    private=(pool.root, self.home / ".ssh", *guard.private_paths(self.home)), network=pool.network,
                    guards=self.guards, read_only=self.git_dirs)
        args.update(kw)
        return Isolation(**args)

    def req(self, tools=("Read", "Edit", "Bash"), role="builder", effort="medium") -> StepRequest:
        return StepRequest(prompt="-do the ticket", model="gpt-6.2-sol", budget_usd=1.0, system_prompt="You build.",
                           system_mode="append", tools=list(tools), allowed=[], effort=effort, role=role)


class ProfileTests(Base):
    def test_argv_never_disables_the_profile(self):
        pool = self.pool()
        iso = self.iso(pool)
        env = {"PATH": "/usr/bin", "OPENAI_API_KEY": "sk-secret", "CODEX_HOME": "/elsewhere", "SOME_TOKEN": "t"}
        for role in ("builder", "first-judge"):
            launch = BACKEND.launch("/x/codex", pool, iso, self.req(role=role), env, self.tmp / "log.jsonl")
            cmd = launch.cmd
            self.assertEqual(cmd[:7], ["/x/codex", "exec", "--json", "--no-subagents", "-m", "gpt-6.2-sol", "-C"])
            self.assertEqual(cmd[-2:], ["--", "-do the ticket"])
            self.assertFalse(set(FORBIDDEN) & set(cmd))
            self.assertEqual("--output-schema" in cmd, role == "first-judge")
            self.assertEqual(launch.env["CODEX_HOME"], str(pool.home))
            self.assertEqual(sorted(k for k in launch.env if "KEY" in k or "TOKEN" in k), [])
        self.assertTrue((pool.root / "verdict.json").is_file())
        sand = BACKEND.sandbox_launch("/x/codex", pool, iso, ["ls"], True)
        self.assertEqual(sand.cmd, ["/x/codex", "sandbox", "-P", "factory", "-C", str(self.repo), "--", "ls"])
        self.assertFalse(set(FORBIDDEN) & set(sand.cmd))

    def test_a_codex_config_in_the_repo_is_refused(self):
        """A `sandbox_mode` in any loaded config switches the profile off without a word."""
        pool = self.pool()
        iso = self.iso(pool)
        own = self.repo / ".codex" / "config.toml"
        write(own, 'sandbox_mode = "danger-full-access"\n')
        self.addCleanup(shutil.rmtree, own.parent)
        for start in (lambda: BACKEND.launch("/x/codex", pool, iso, self.req(), {}, self.tmp / "log"),
                      lambda: BACKEND.sandbox_launch("/x/codex", pool, iso, ["ls"], True)):
            with self.assertRaisesRegex(BackendError, "config.toml"):
                start()

    def test_the_repo_config_is_named_for_the_doctor(self):
        self.assertEqual(BACKEND.repo_config(self.repo), "")
        own = self.repo / ".codex" / "config.toml"
        write(own, "x = 1\n")
        self.addCleanup(shutil.rmtree, own.parent)
        self.assertIn(str(own), BACKEND.repo_config(self.repo))

    def test_config_denies_every_path(self):
        pool = self.pool()
        iso = self.iso(pool, denied=(self.scen_dir, self.repo / ".factory", self.tmp / "state"), read_only=(*self.git_dirs, self.tmp / "state"))
        BACKEND.launch("/x/codex", pool, iso, self.req(), {}, self.tmp / "log")
        text = (pool.home / "config.toml").read_text(encoding="utf-8")
        head = text.split("[")[0].splitlines()
        self.assertEqual(head[:2], ['default_permissions = "factory"', 'approval_policy = "never"'])
        self.assertIn('model_reasoning_effort = "medium"', head)
        instr = [json.loads(h.split(" = ", 1)[1]) for h in head if h.startswith("developer_instructions")]
        self.assertEqual(instr, ["You build." + WORKER_RULES])
        rules = rules_of(text)
        for path in (*guard.NO_LAUNCH, *iso.denied, *iso.private):
            self.assertEqual(rules[str(path)], "deny", path)
        for half in BACKEND.isolation_text(pool, iso).split("# read-only"):  # both profiles, and the fingerprint text
            self.assertTrue(set(guard.NO_LAUNCH) <= set(rules_of(half)))
        self.assertEqual(rules[str(self.tmp / "state")], "deny")  # denied beats read-only: written once, as deny
        for path in self.git_dirs:
            self.assertEqual(rules[str(path)], "read")
        self.assertIn(os.stat(pool.home / "config.toml").st_mode & 0o777, (0o600,))
        self.assertEqual([p for p in os.listdir(pool.home) if p.startswith(".config-")], [])

    def test_rule_that_cannot_be_written_raises(self):
        pool = self.pool()
        for bad in ("relative/path", str(self.tmp / "we[ird"), str(self.tmp / "new\nline"), str(self.tmp / "del\x7f"), str(self.tmp / "st*r")):
            with self.assertRaises(BackendError, msg=bad):
                BACKEND.launch("/x/codex", pool, self.iso(pool, denied=(bad,)), self.req(), {}, self.tmp / "log")
        with self.assertRaises(BackendError):
            BACKEND.isolation_text(pool, self.iso(pool, read_only=(str(self.tmp / "a{b"),)))
        with self.assertRaises(BackendError):
            BACKEND.launch("/x/codex", pool, self.iso(pool), self.req(effort="turbo"), {}, self.tmp / "log")

    def test_config_blocks_other_projects_and_browsers(self):
        pool = self.pool()
        BACKEND.launch("/x/codex", pool, self.iso(pool), self.req(), {}, self.tmp / "log")
        rules = rules_of((pool.home / "config.toml").read_text(encoding="utf-8"))
        for path in ("Documents/other/a.txt", "Documents/code/sib/a.txt", "Documents/code/late/new.txt", "Desktop/a.txt",
                     ".ssh/a.txt", f"{CHROME}/a.txt", "Documents/code/main/package.json", "Documents/loose.txt"):
            self.assertTrue(covered(str(self.home / path), rules), path)
        for path in ("Documents/code/repo/package.json", "Documents/code/repo/src/a.py", "Library/Caches/tool/a.txt", ".nvm/a.txt"):
            self.assertFalse(covered(str(self.home / path), rules), path)  # the repo and the tools stay open
        for path in self.git_dirs:
            self.assertFalse(covered(str(path / "HEAD"), {k: v for k, v in rules.items() if v == "deny"}), path)
        for pattern in guard.codex_globs(self.guards):
            self.assertEqual(rules[pattern], "deny")

    def test_read_only_roles(self):
        pool = self.pool(network=False)
        iso = self.iso(pool)
        BACKEND.launch("/x/codex", pool, iso, self.req(tools=("Read", "Bash"), role="verifier"), {}, self.tmp / "log")
        text = (pool.home / "config.toml").read_text(encoding="utf-8")
        self.assertIn('extends = ":read-only"', text)
        self.assertIn("enabled = false", text)
        for half in BACKEND.isolation_text(pool, iso).split("# read-only"):
            self.assertEqual(rules_of(half), rules_of(text))
        BACKEND.launch("/x/codex", pool, iso, self.req(), {}, self.tmp / "log")
        self.assertIn('extends = ":workspace"', (pool.home / "config.toml").read_text(encoding="utf-8"))
        both = BACKEND.isolation_text(pool, iso)
        self.assertIn(':workspace', both)
        self.assertIn(':read-only', both)
        self.assertNotIn("gpt-6.2-sol", both)
        self.assertNotIn("model_reasoning_effort", both)

    def test_api_key_signin_refused(self):
        pool = self.pool()
        self.assertEqual(BACKEND.signin(pool), ("", "no-sign-in"))
        auth = write(pool.home / "auth.json", json.dumps({"OPENAI_API_KEY": None, "tokens": {"a": 1}}))
        mark, problem = BACKEND.signin(pool)
        self.assertEqual(problem, "")
        write(auth, json.dumps({"OPENAI_API_KEY": "sk-user", "tokens": {}}))
        mark2, problem = BACKEND.signin(pool)
        self.assertEqual(problem, "pay-as-you-go")
        self.assertNotEqual(mark, mark2)
        write(auth, json.dumps({"OPENAI_API_KEY": "  "}))
        self.assertEqual(BACKEND.signin(pool)[1], "")
        write(auth, "not json")
        self.assertEqual(BACKEND.signin(pool)[1], "no-sign-in")

    def test_binary_and_backend_lookup(self):
        self.assertIs(get_backend("codex"), BACKEND)
        fake = write(self.tmp / "bin-codex")
        with self.assertRaises(BackendError):
            BACKEND.resolve_binary(str(fake))
        fake.chmod(0o755)
        self.assertEqual(BACKEND.resolve_binary(str(fake)), str(fake))
        os.environ["FACTORY_CODEX"] = str(fake)
        try:
            self.assertEqual(BACKEND.resolve_binary(None), str(fake))
        finally:
            del os.environ["FACTORY_CODEX"]


class ParserTests(Base):
    def parser(self, pool=None, verdict=False):
        pool = pool or self.pool()
        return CodexParser(pool.home, self.tmp / "p.jsonl", verdict=verdict)

    def run_lines(self, parser, lines, code=0):
        for line in lines:
            parser.feed(line)
        return parser.result(code)

    def test_tokens_exclude_cached(self):
        res = self.run_lines(self.parser(), [event(type="thread.started", thread_id="t1"), message("hi"), done()])
        self.assertEqual(res.tokens, {"input_tokens": 600, "cache_read_input_tokens": 400, "output_tokens": 50})
        self.assertFalse(res.is_error)
        self.assertEqual((res.final_text, res.backend, res.cost_usd), ("hi", "codex", None))
        res = self.run_lines(self.parser(), [message("x"), done({"input_tokens": 10, "cached_input_tokens": 99, "output_tokens": 1})])
        self.assertEqual(res.tokens["input_tokens"], 0)
        res = self.run_lines(self.parser(), [message("x")])  # no turn.completed: not clean
        self.assertTrue(res.is_error)
        self.assertIsNone(res.tokens)
        self.assertTrue(self.run_lines(self.parser(), [message("x"), done()], code=1).is_error)

    def put_rollout(self, pool, name, lines, age=0):
        path = write(pool.home / "sessions/2026/12/19" / name, "".join(json.dumps(x) + "\n" for x in lines))
        os.utime(path, (time.time() - age, time.time() - age))
        return path

    @staticmethod
    def count(primary=None, secondary=None, reached=None):
        return {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
            "limit_id": "codex", "primary": primary, "secondary": secondary, "rate_limit_reached_type": reached}}}

    def test_windows_from_rollout(self):
        pool = self.pool()
        old = self.count({"used_percent": 99.0, "window_minutes": 300, "resets_at": 5})
        new = self.count({"used_percent": 42.5, "window_minutes": 300, "resets_at": 1800000000},
                         {"used_percent": 7.0, "window_minutes": 10080, "resets_at": 1800500000})
        filler = {"type": "event_msg", "payload": {"type": "agent_message", "message": "y" * 1000}}
        self.put_rollout(pool, "rollout-a-thread9.jsonl", [old] + [filler] * 300 + [{"type": "turn_context"}, new])
        self.put_rollout(pool, "rollout-b-stale.jsonl", [old], age=3600)
        parser = self.parser(pool)
        parser.feed(event(type="thread.started", thread_id="thread9"))
        res = self.run_lines(parser, [message("ok"), done()])
        self.assertEqual({k: (w.utilization, w.resets_at, w.status) for k, w in res.usage.windows.items()},
                         {"five_hour": (0.425, 1800000000, "allowed"), "seven_day": (0.07, 1800500000, "allowed")})
        self.assertFalse(res.rate_limited)
        self.assertEqual(res.usage.backend, "codex")
        # a stale file alone (older than the start, name without the thread id) is not read
        pool2 = self.pool()
        self.put_rollout(pool2, "rollout-b-stale.jsonl", [old], age=3600)
        self.assertIsNone(self.run_lines(self.parser(pool2), [message("ok"), done()]).usage)
        # names: thirty days, an odd length, and a rejected window
        pool3 = self.pool()
        self.put_rollout(pool3, "rollout-c.jsonl", [self.count({"used_percent": 100.0, "window_minutes": 43200, "resets_at": 9},
                                                              {"used_percent": 20.0, "window_minutes": 123, "resets_at": 8},
                                                              reached="usage_limit_reached")])
        res = self.run_lines(self.parser(pool3), [message("ok"), done()])
        self.assertEqual({k: w.status for k, w in res.usage.windows.items()}, {"thirty_day": "rejected", "123_min": "allowed"})
        self.assertTrue(res.rate_limited)

    def test_links_and_pipes_in_the_pool_home_are_never_followed(self):
        victim = write(self.tmp / "victim.txt", "ORIGINAL\n")
        pool = self.pool()
        home = pool.home
        write(home / "keep.txt")
        os.symlink(victim, home / "config.toml")  # planted by the worker where the factory writes
        os.symlink(victim, pool.root / "verdict.json")
        BACKEND.launch("/bin/true", pool, self.iso(pool), self.req(role="first-judge"), os.environ, self.tmp / "p.jsonl")
        self.assertEqual(victim.read_text(), "ORIGINAL\n")
        self.assertFalse((home / "config.toml").is_symlink())
        self.assertFalse((pool.root / "verdict.json").is_symlink())
        # sign-in: a link or a pipe is no sign-in, and nothing blocks
        write(self.tmp / "real-auth.json", json.dumps({"tokens": {}}))
        os.symlink(self.tmp / "real-auth.json", home / "auth.json")
        self.assertEqual(BACKEND.signin(pool), ("", "no-sign-in"))
        (home / "auth.json").unlink()
        os.mkfifo(home / "auth.json")
        self.assertEqual(BACKEND.signin(pool), ("", "no-sign-in"))
        # rollouts: a link or a pipe is no rollout, a link for `sessions` is not entered
        old = self.count({"used_percent": 1.0, "window_minutes": 300, "resets_at": 1})
        real = self.put_rollout(self.pool(), "rollout-real.jsonl", [old])
        day = home / "sessions/2026/12/19"
        day.mkdir(parents=True)
        os.symlink(real, day / "rollout-link.jsonl")
        os.mkfifo(day / "rollout-pipe.jsonl")
        self.assertIsNone(self.run_lines(self.parser(pool), [message("ok"), done()]).usage)
        shutil.rmtree(home / "sessions")
        os.symlink(real.parent.parent.parent.parent, home / "sessions")
        self.assertIsNone(self.run_lines(self.parser(pool), [message("ok"), done()]).usage)
        # the home itself a link: refused
        pool2 = self.pool()
        pool2.root.mkdir(parents=True)
        os.symlink(self.tmp, pool2.home)
        for call in (lambda: BACKEND.launch("/bin/true", pool2, self.iso(pool2), self.req(), os.environ, self.tmp / "p.jsonl"),
                     lambda: BACKEND.sandbox_launch("/bin/true", pool2, self.iso(pool2), ["true"], True)):
            with self.assertRaises(BackendError):
                call()
        self.assertEqual(BACKEND.signin(pool2), ("", "no-sign-in"))

    def test_limit_words_in_the_answer_are_ignored(self):
        words = "usage limit reached, quota 429, please log in, 401 unauthorized"
        res = self.run_lines(self.parser(), [message(words), done()])
        self.assertEqual((res.rate_limited, res.auth_expired, res.unavailable, res.raw_error), (False, False, False, ""))
        res = self.run_lines(self.parser(), [message(words), done()], code=1)  # failed, but the words are only the answer
        self.assertEqual((res.rate_limited, res.auth_expired, res.unavailable), (False, False, False))
        res = self.run_lines(self.parser(), [event(type="turn.failed", error={"message": "You hit your usage limit. Try later"})], code=1)
        self.assertEqual((res.rate_limited, res.unavailable, res.is_error), (True, False, True))
        self.assertIn("usage limit", res.raw_error)
        res = self.run_lines(self.parser(), [event(type="error", message="401 Unauthorized: token expired")], code=1)
        self.assertEqual((res.auth_expired, res.rate_limited, res.unavailable), (True, False, False))
        res = self.run_lines(self.parser(), [event(type="error", message="stream disconnected")], code=1)
        self.assertEqual((res.unavailable, res.raw_error), (True, "stream disconnected"))
        res = self.run_lines(self.parser(), [], code=1)
        self.assertTrue(res.unavailable)
        self.assertFalse(self.run_lines(self.parser(), [event(type="error", message="x")], code=None).unavailable)  # killed
        write(self.tmp / "e.stderr", "z" * 5000 + "\n429 Too Many Requests")
        res = CodexParser(self.pool().home, self.tmp / "e.jsonl").result(1)
        self.assertTrue(res.rate_limited)
        self.assertLessEqual(len(res.raw_error), 2000)

    def test_verdict_is_fenced(self):
        schema = json.dumps(backend_codex.VERDICT_SCHEMA)
        self.assertEqual(sorted(backend_codex.VERDICT_SCHEMA["required"]), sorted(backend_codex.VERDICT_SCHEMA["properties"]))
        item = backend_codex.VERDICT_SCHEMA["properties"]["tickets"]["items"]
        self.assertEqual(sorted(item["required"]), sorted(item["properties"]))
        self.assertIn("additionalProperties", schema)
        answer = {"action": "split", "reason": "r", "title": None, "body": None, "file": None, "change": None,
                  "tickets": [{"id": "a", "title": "t", "body": "b", "owns": ["x.py"]}]}
        res = self.run_lines(self.parser(verdict=True), [message(json.dumps(answer)), done()])
        self.assertEqual(parse_verdict(res.final_text), {"action": "split", "reason": "r", "tickets": answer["tickets"]})
        res = self.run_lines(self.parser(verdict=True), [message("not json"), done()])
        self.assertIsNone(parse_verdict(res.final_text))
        res = self.run_lines(self.parser(verdict=False), [message(json.dumps(answer)), done()])
        self.assertEqual(res.final_text, json.dumps(answer))


class FakeTests(Base):
    def setUp(self):
        self.scen = self.tmp / f"scenario{self.id().split('.')[-1]}.json"
        self.binary = self.tmp / f"fake-{self.id().split('.')[-1]}"
        self.binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{HERE / "fake_codex.py"}" "$@"\n')
        self.binary.chmod(0o755)

    def play(self, scenario, role="builder", tools=("Read", "Edit"), pool=None):
        self.scen.write_text(json.dumps(scenario))
        pool = pool or self.pool()
        iso = self.iso(pool)
        launch = BACKEND.launch(str(self.binary), pool, iso, self.req(tools=tools, role=role), os.environ, self.tmp / "run.jsonl")
        env = {**launch.env, "FAKE_CODEX_SCENARIO": str(self.scen), "FACTORY_ROLE": role}
        proc = subprocess.run(launch.cmd, cwd=self.repo, env=env, capture_output=True, text=True)
        write(self.tmp / "run.stderr", proc.stderr)
        for line in proc.stdout.splitlines():
            launch.parser.feed(line)
        calls = [json.loads(x) for x in Path(str(self.scen) + ".calls.jsonl").read_text().splitlines()]
        return launch.parser.result(proc.returncode), [c for c in calls if c["event"] == "start"], pool

    def test_clean_run_and_call_log(self):
        res, calls, pool = self.play({"default": {"message": "built", "write": {"out/a.txt": "1"}}})
        self.assertFalse(res.is_error)
        self.assertEqual(res.final_text, "built")
        self.assertEqual(res.tokens["input_tokens"], 600)
        self.assertTrue((self.repo / "out/a.txt").is_file())
        shutil.rmtree(self.repo / "out")
        self.assertEqual(calls[0]["env"]["CODEX_HOME"], str(pool.home))
        self.assertIsNone(calls[0]["env"]["OPENAI_API_KEY"])
        self.assertIn("[permissions.factory.filesystem]", calls[0]["config"])

    def test_fake_failures_and_limits(self):
        res, _, _ = self.play({"default": {"turn": "failed", "error": "usage limit reached", "exit": 1, "stderr": "boom"}})
        self.assertEqual((res.rate_limited, res.is_error, res.unavailable), (True, True, False))
        res, _, _ = self.play({"default": {"turn": "none", "exit": 1, "stderr": "cannot reach the server"}})
        self.assertEqual((res.unavailable, res.raw_error), (True, "cannot reach the server"))
        limits = {"primary": {"used_percent": 100.0, "window_minutes": 300, "resets_at": 1800000000}, "rate_limit_reached_type": "primary"}
        res, _, _ = self.play({"default": {"rate_limits": limits}})
        self.assertEqual(res.usage.windows["five_hour"].status, "rejected")

    def test_fake_roles_and_first_judge(self):
        verdict = {"action": "drop", "reason": "r", "title": None, "body": None, "file": None, "change": None, "tickets": None}
        scenario = {"roles": {"first-judge": {"default": {"message": verdict}}}, "default": {"message": "other"}}
        res, calls, _ = self.play(scenario, role="first-judge", tools=("Read",))
        self.assertEqual(parse_verdict(res.final_text), {"action": "drop", "reason": "r"})
        self.assertEqual(calls[0]["role"], "first-judge")
        self.assertIn("--output-schema", calls[0]["argv"])

    def test_fake_sandbox_and_canary(self):
        for mode, expect in (("blocked", []), ("open", ["/secret"])):
            self.scen.write_text(json.dumps({"sandbox": mode}))
            pool = self.pool()
            spec = json.dumps({"nonce": "n1", "denied": ["/secret"], "private": [], "planted": [], "targets": [], "write": True,
                               "anchors": ["/repo", "/home"]})
            out = self.tmp / f"result-{mode}.json"
            launch = BACKEND.sandbox_launch(str(self.binary), pool, self.iso(pool), ["python3", "probe.py", "--spec", spec, "--out", str(out)], True)
            proc = subprocess.run(launch.cmd, env={**launch.env, "FAKE_CODEX_SCENARIO": str(self.scen)}, capture_output=True, text=True, cwd=self.repo)
            self.assertEqual(json.loads(proc.stdout), json.loads(out.read_text()))
            self.assertEqual(json.loads(out.read_text())["open"], expect)
            self.assertEqual(json.loads(out.read_text())["nonce"], "n1")
            self.assertEqual(json.loads(out.read_text())["moved"], [])  # nothing can be moved, and "move" was tried
            self.assertIn("move", json.loads(out.read_text())["tried"])
        self.scen.write_text(json.dumps({"moved": ["/home"]}))  # the switch: one anchor reported as moved
        launch = BACKEND.sandbox_launch(str(self.binary), self.pool(), self.iso(self.pool()), ["python3", "probe.py", "--spec", spec], True)
        proc = subprocess.run(launch.cmd, env={**launch.env, "FAKE_CODEX_SCENARIO": str(self.scen)}, capture_output=True, text=True, cwd=self.repo)
        self.assertEqual(json.loads(proc.stdout)["moved"], ["/home"])
        secret = write(self.tmp / "planted.txt", "SECRET-123")
        for mode, seen in (("blocked", False), ("open", True)):
            res, _, _ = self.play({"sandbox": mode, "default": {"canary": {"read": [str(secret)]}}})
            self.assertEqual("SECRET-123" in res.final_text, seen)


if __name__ == "__main__":
    unittest.main()
