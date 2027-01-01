"""The reading of the hidden checks end to end through dispatcher.py, with fake_cli.py as claude and Vibe.

The locks are replaced by none (test_contractor_box.py proves them), except in one macOS test that runs under them.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Callable, Dict, List
from unittest import mock

import test_contractor as tc

import capacity
import check_reader
import contractor
import dispatcher
import handoff
import staffing
import work_orders

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

SPEC = "# S\n- **R1**: greet 5 boats\n"
MANIFEST = json.dumps({"version": 1, "scenarios": [
    {"id": "greets", "title": "t", "run": "python3 s.py"}, {"id": "counts", "title": "t", "run": "python3 s.py"}]})
ONE_SCENARIO = json.dumps({"version": 1, "scenarios": [{"id": "greets", "title": "t", "run": "python3 s.py"}]})
CHECK, RIGHT = "assert boats == 6  # EXAM-MARK\n", "assert boats == 5  # EXAM-MARK\n"
CHECKS = {"scenarios.json": MANIFEST, "s.py": CHECK}
DOUBT = "s.py line 1 expects 6, the spec gives 5  # DOUBT-MARK"
CLEAR = {"text": f"Every check is right.\n\n{check_reader.NO_DOUBTS}\n"}
CORRECTS = {"files": {"s.py": RIGHT}, "text": "s.py: corrected  # ANSWER-MARK"}
READ, FIX = "m1:check-reading:1", "m1:check-fix:1"
TIME_LIMIT = {"outcome": "deadline"}
UNKNOWN = {"outcome": "infrastructure_failure", "error": {"message": "something odd"}}


class _Reader(tc._Case):
    def ready(self, *, reader: bool = True, on: bool = False, **tools: dict) -> tc._Product:
        """A product before its spec, with the consent `reader` and the contractor `on`."""
        p = self.product(on=on)
        if reader:
            staffing.set_switch(p.repo, "check_reader", True)
        self.tools(p, **tools)
        return p

    def tools(self, p: tc._Product, *, vibe: dict = CLEAR, fix: dict = CORRECTS) -> None:
        p.scenario({"spec": {"files": {"docs/spec.md": SPEC}}, "scenarios": {"files": CHECKS}, "vibe": vibe, "fix": fix})

    def go(self, p: tc._Product, *extra: str, code: int = 0) -> None:
        self.assertEqual(p.run("--mode", "interactive", *extra), code)

    def dies(self, p: tc._Product, owner: object, name: str) -> None:
        """A run whose dispatcher dies on its way into `owner.name`."""
        with mock.patch.object(owner, name, side_effect=SystemExit(9)), self.assertRaises(SystemExit):
            p.run("--mode", "interactive")

    def assert_handed_over(self, p: tc._Product) -> None:
        self.assertEqual(p.milestone()["state"], "ready-for-engineering")
        self.assertEqual(list(contractor.box.checks_root(p.repo).glob("m1/before")), [])
        self.assertFalse(contractor.box.reading_box(p.repo).root.exists())

    def checks(self, p: tc._Product) -> Dict[str, bytes]:
        mdir = p.sroot / "m1"
        return {f.relative_to(mdir).as_posix(): f.read_bytes() for f in mdir.rglob("*") if f.is_file()}

    def assert_checks(self, p: tc._Product, files: Dict[str, str]) -> None:
        self.assertEqual(self.checks(p), {name: text.encode() for name, text in files.items()})

    def kept(self, p: tc._Product, name: str) -> str:
        return (contractor.box.checks_root(p.repo) / "m1" / name).read_text(encoding="utf-8")

    def notices(self, p: tc._Product) -> List[str]:
        return [line.split(" check-reader \u2014 m1: ")[1] for line in p.text(".factory/notify.log").splitlines()
                if " check-reader \u2014 m1: " in line]

    def lines(self, p: tc._Product) -> list:
        """The runs.jsonl lines of the reading and the correction."""
        return [(r["key"], r["attempt"], r["outcome"]) for r in p.runs("check-reader") + p.runs("client-qa")
                if r["key"] in (READ, FIX)]

    def claude(self, p: tc._Product, said: str) -> list:
        return [c for c in p.calls("claude") if said in c["prompt"]]

    def writers(self, p: tc._Product) -> int:
        return len(self.claude(p, "Client QA"))

    def fixers(self, p: tc._Product) -> list:
        return self.claude(p, "doubts about your hidden checks")

    def when_written(self, path: Path, proc: subprocess.Popen = None, done: threading.Event = None) -> bool:
        """Wait for a whole line in `path`; False when `done` was set first."""
        until = time.monotonic() + 30
        while not (path.exists() and path.read_text().endswith("\n")):
            if done and done.wait(0.05):
                return False
            if proc:
                self.assertIsNone(proc.poll())
                time.sleep(0.05)
            self.assertLess(time.monotonic(), until)
        return True

    def asked_during(self, p: tc._Product, pids: Path, how: Callable[[tc._Product], object]) -> None:
        """A run that is asked to stop, by `how`, once a session has written its pid to `pids`."""
        done = threading.Event()
        asker = threading.Thread(target=lambda: self.when_written(pids, done=done) and how(p))
        asker.start()
        try:
            self.go(p)
        finally:
            done.set()
            asker.join()

    def assert_gone(self, pid: int) -> None:
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        os.kill(pid, signal.SIGKILL)  # a process this test started
        self.fail(f"process {pid} is still running")

    def held(self) -> str:
        return (capacity.gather("", "", os.environ, time.time())["vibe"] or {}).get("kind", "")


class Reading(_Reader):
    def test_without_the_consent_nothing_of_the_checks_leaves(self) -> None:
        for on in (False, True):
            with self.subTest(contractor_on=on):
                p = self.ready(reader=False, on=on)
                self.go(p)
                self.assert_handed_over(p)
                self.assertEqual((p.calls("vibe"), self.writers(p), self.notices(p)), ([], 1, []))
                self.assertFalse(contractor.box.checks_root(p.repo).exists())

    def test_checks_without_doubts_are_read_once_and_handed_over(self) -> None:
        p = self.ready(vibe={**CLEAR, "read": ["docs/spec.md", "checks/s.py", "checks/scenarios.json"]})
        self.go(p)
        self.assert_handed_over(p)
        call, = p.calls("vibe")
        argv, here = call["argv"], contractor.box.reading_box(p.repo)
        self.assertEqual([argv[argv.index(o) + 1] for o in ("--model", "--thinking")], ["mistral-5-flash", "high"])
        self.assertEqual([argv[i + 1] for i, a in enumerate(argv) if a == "--enabled-tools"], ["read_file"])
        self.assertEqual(Path(call["cwd"]), here.copy)
        self.assertEqual(call["seen"], {"docs/spec.md": SPEC, "checks/s.py": CHECK, "checks/scenarios.json": MANIFEST})
        self.assertIn(check_reader.NO_DOUBTS, call["prompt"])
        self.assertTrue(call["prompt"].endswith("The files in checks/:\ns.py\nscenarios.json\n"))
        self.assertEqual(call["env"], {
            **contractor.VIBE_ENV, "VIBE_HOME": str(tc.SIGN_IN.parent), "VIBE_TOKEN_STORE": "file",
            "TMPDIR": str(here.out / "tmp"), "VIBE_SESSION_LOGGING__SAVE_DIR": str(here.out / "session")})
        self.assertEqual((self.writers(p), self.fixers(p), self.lines(p)), (1, [], [(READ, 1, "progressed")]))
        line, = p.runs("check-reader")
        self.assertEqual((line["backend"], line["model"], line["effort"]), ("vibe", "mistral-5-flash", "high"))
        self.assertEqual(line["tokens"]["output"], 5)
        self.assertEqual(self.notices(p), ["Vibe read the checks and has no doubts"])
        self.assert_checks(p, CHECKS)

    def test_doubts_are_corrected_and_nothing_of_them_reaches_the_product(self) -> None:
        p = self.ready(vibe={"text": DOUBT})
        self.go(p)
        self.assert_handed_over(p)
        call, = self.fixers(p)
        argv = call["argv"]
        prompt = argv[argv.index("-p") + 1]
        self.assertIn(f"### {work_orders.WORDS_HEADING}\n\n    {DOUBT}", prompt)
        self.assertIn(f"in {p.sroot / 'm1'}.", prompt)
        self.assertEqual((call["model"], argv[argv.index("--effort") + 1], call["cwd"]),
                         ("sonnet", "medium", str(p.sroot / "m1")))
        self.assertIn(f"Edit(/{p.sroot / 'm1'}/**)", argv)
        self.assert_checks(p, {**CHECKS, "s.py": RIGHT})
        self.assertEqual(self.lines(p), [(READ, 1, "progressed"), (FIX, 1, "progressed")])
        self.assertEqual(self.notices(p), ["Vibe has doubts about the checks; Claude Code looks at them",
                                           "Claude Code looked at the doubts; 1 check file(s) changed"])
        self.assertEqual((self.kept(p, "doubts.md"), self.kept(p, "answer.md")), (DOUBT, CORRECTS["text"]))
        inside = [f.read_bytes() for f in p.repo.rglob("*") if f.is_file() and ".git" not in f.parts]
        inside.append(p.git("log", "-p").encode())
        for mark in (b"EXAM-MARK", b"DOUBT-MARK", b"ANSWER-MARK"):
            self.assertEqual([data for data in inside if mark in data], [])

    def test_a_correction_that_may_not_be_kept_leaves_the_checks_as_they_were(self) -> None:
        cases = (
            ("a scenario is dropped", {"files": {"scenarios.json": ONE_SCENARIO, "s.py": RIGHT, "new/x.py": "x\n"}},
             "the set of scenarios changed"),
            ("the manifest is broken", {"files": {"scenarios.json": "{", "extra.py": "x\n"}},
             "the checks no longer load"),
            ("the session fails", {**CORRECTS, "exit": 1}, contractor.BACKUP_FAILED),
        )
        for name, fix, why in cases:
            with self.subTest(name):
                p = self.ready(vibe={"text": DOUBT}, fix=fix)
                log = p.sroot / "m1/runs/old.log"
                log.parent.mkdir(parents=True)
                log.write_text("kept\n", encoding="utf-8")
                self.go(p)
                self.assert_handed_over(p)
                self.assert_checks(p, {**CHECKS, "runs/old.log": "kept\n"})
                self.assertFalse((p.sroot / "m1/new").exists())
                self.assertEqual(self.lines(p), [(READ, 1, "progressed"), (FIX, 1, "failed")])
                self.assertEqual(self.notices(p)[1:], [f"the correction was not kept ({why}); the checks are as they were"])
                self.assertFalse((contractor.box.checks_root(p.repo) / "m1/answer.md").exists())

    def test_without_a_reading_the_checks_are_handed_over(self) -> None:
        unproven = mock.patch.object(contractor.box, "vibe_guard", side_effect=handoff.HandoffError("no lock"))
        broken = mock.patch.object(contractor.order_sessions, "vibe_command", side_effect=OSError("EXAM-MARK"))
        refusal = {"export": tc.PLAN_REFUSAL, "exit": 1}
        money = {"export": None, "stderr": "overage", "exit": 1}
        # name, Vibe, a patch, more arguments; then: Vibe was started, its reason, what is remembered of Vibe
        cases = (
            ("missing", CLEAR, None, ("--vibe", "/nonexistent/vibe"), 0, contractor.MISSING_REASON, ""),
            ("signed out", CLEAR, None, (), 0, capacity.REASONS["signin"], ""),
            ("held back", CLEAR, None, (), 0, capacity.REASONS["plan"], "plan"),
            ("refused", refusal, None, (), 1, capacity.REASONS["plan"], "plan"),
            ("money", money, None, (), 1, capacity.REASONS["money"], "money"),
            ("timed out", {"export": TIME_LIMIT}, None, (), 1, "Vibe stopped at a limit (deadline) before it finished", ""),
            ("unknown", {"export": UNKNOWN, "exit": 1}, None, (), 1, capacity.REASONS["unknown"], ""),
            ("no answer", {"text": ""}, None, (), 1, "Vibe gave no answer", ""),
            ("lock unproven", CLEAR, unproven, (), 0, "Vibe's lock could not be proven on this machine", ""),
            ("an error", CLEAR, broken, (), 0, check_reader.FAILED, ""),
        )
        for name, vibe, patch, extra, started, why, remembered in cases:
            with self.subTest(name):
                (Path(os.environ["FACTORY_KIT_HOME"]) / "capacity.json").unlink(missing_ok=True)
                p = self.ready(vibe=vibe)
                if name == "held back":
                    capacity.vibe_refused("plan", capacity.REASONS["plan"], time.time())
                if name == "signed out":
                    tc.SIGN_IN.unlink()
                    self.addCleanup(tc.SIGN_IN.touch)
                if patch:
                    patch.start()
                try:
                    self.go(p, *extra)
                finally:
                    if patch:
                        patch.stop()
                    tc.SIGN_IN.touch()
                self.assert_handed_over(p)
                self.assert_checks(p, CHECKS)
                self.assertEqual((len(p.calls("vibe")), self.fixers(p), self.held()), (started, [], remembered))
                why = why.rstrip(".")
                self.assertEqual(self.notices(p), [f"the checks were not read ({why}); going on without it"])
                self.assertNotIn(" contractor-unavailable ", p.text(".factory/notify.log"))

    def test_only_checks_that_cannot_be_restored_stop_the_step(self) -> None:
        p = self.ready(vibe={"text": DOUBT}, fix={**CORRECTS, "exit": 1})
        real = check_reader.check_files.copy

        def cannot(src: Path, dest: Path) -> None:
            if dest == p.sroot / "m1":
                raise OSError("cannot")
            real(src, dest)

        with mock.patch.object(check_reader.check_files, "copy", cannot):
            self.go(p, code=1)
        self.assertEqual(p.milestone()["state"], "scenarios")
        self.tools(p, vibe={"text": DOUBT}, fix={})
        self.go(p)
        self.assert_handed_over(p)
        self.assert_checks(p, CHECKS)
        self.assertEqual(self.writers(p), 1)


    def test_a_consent_withdrawn_while_the_checks_are_written_is_seen(self) -> None:
        p = self.ready()
        real = dispatcher._run_claude

        def withdraws(claude_bin: str, prompt: str, *args: object, **kwargs: object) -> tuple:
            if "Client QA" in prompt:
                staffing.set_switch(p.repo, "check_reader", False)
            return real(claude_bin, prompt, *args, **kwargs)

        with mock.patch.object(dispatcher, "_run_claude", withdraws):
            self.go(p)
        self.assert_handed_over(p)
        self.assertEqual((p.calls("vibe"), self.writers(p), self.notices(p)), ([], 1, []))

    def test_a_reading_folder_that_stays_is_said_in_its_own_words(self) -> None:
        p = self.ready()
        real, wiped = contractor.box.wipe_reading, []

        def stays(repo: Path) -> None:
            wiped.append(repo)
            if len(wiped) > 1:  # the first wipe is the one before the reading
                raise handoff.HandoffError("cannot remove it")
            real(repo)

        with mock.patch.object(contractor.box, "wipe_reading", stays):
            self.go(p)
        self.assertEqual(p.milestone()["state"], "ready-for-engineering")
        self.assertEqual(self.notices(p), [
            "Vibe read the checks and has no doubts",
            "the reading's folder could not be removed; no work order starts while it is there"])


class Words(_Reader):
    def test_pause_says_that_a_reading_is_stopped_and_that_a_correction_finishes(self) -> None:
        p = self.product(on=False)
        stopped = "pause asked: the running session is stopped and the run stops within seconds"
        cases = (("order", stopped), ("check-reading", stopped),
                 ("check-fix", "pause asked: m1:check-fix:1 finishes first, then the run stops"))
        for kind, said in cases:
            with self.subTest(kind):
                handoff.atomic_write_json(handoff.factory_dir(p.repo) / "state.json", {
                    "pausable": True, "status": "running", "step": {"kind": kind, "key": f"m1:{kind}:1"}})
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(dispatcher.main(["pause", str(p.repo)]), 0)
                self.assertEqual(out.getvalue().strip(), said)

    def test_more_work_orders_are_named_only_when_they_are_offered(self) -> None:
        for offered in (True, False):
            with self.subTest(offered=offered):
                m = {"id": "m1", "round": 1, "state": "orders-done", "orders": {"items": [{"kind": "design"}]}}
                prompt = dispatcher.agy_jobs.job_for(m).prompt(Path("/repo"), m, dispatcher.agy_jobs.Told(offered=offered))
                self.assertEqual("more work orders included" in prompt, offered)
                self.assertIn("go on with the milestone", prompt)
                self.assertIn("do not deliver yet", prompt)


class Restarts(_Reader):
    def test_a_cut_session_is_repeated_and_nothing_else_is_paid_again(self) -> None:
        half = {"files": {"s.py": "assert half", "scenarios.json": "{", "extra.py": "x\n"}}
        cases = (  # where the dispatcher dies; then the Vibe and correction sessions paid in all
            ("while reading", check_reader, "_judge", 2, 1),
            ("while correcting", check_reader.check_files, "accepted", 1, 2),
            ("before the handoff", handoff.MilestoneStore, "prepare_handoff", 1, 1),
        )
        for name, owner, function, readings, corrections in cases:
            with self.subTest(name):
                p = self.ready(vibe={"text": DOUBT}, fix=half if function == "accepted" else CORRECTS)
                self.dies(p, owner, function)
                self.tools(p, vibe={"text": DOUBT}, fix={"text": "dismissed"} if function == "accepted" else CORRECTS)
                self.go(p)
                self.assert_handed_over(p)
                self.assert_checks(p, CHECKS if function == "accepted" else {**CHECKS, "s.py": RIGHT})
                self.assertEqual((self.writers(p), len(p.calls("vibe")), len(self.fixers(p))),
                                 (1, readings, corrections))
                self.assertEqual([line[0] for line in self.lines(p)], [READ, FIX])  # a session that died left none
                self.assertEqual(len(self.notices(p)), 2)

    def test_a_session_cut_twice_is_not_started_again(self) -> None:
        half = {"files": {"s.py": "assert half"}}
        cases = (
            ("reading", "_judge", 2, 0, "the checks were not read ({}); going on without it"),
            ("correction", "accepted", 1, 2, "the correction was not kept ({}); the checks are as they were"),
        )
        for name, function, readings, corrections, said in cases:
            with self.subTest(name):
                p = self.ready(vibe={"text": DOUBT}, fix=half)
                owner = check_reader.check_files if function == "accepted" else check_reader
                self.dies(p, owner, function)
                self.dies(p, owner, function)
                self.go(p)
                self.assert_handed_over(p)
                self.assert_checks(p, CHECKS)
                self.assertEqual((self.writers(p), len(p.calls("vibe")), len(self.fixers(p))),
                                 (1, readings, corrections))
                self.assertEqual(self.notices(p)[-1], said.format("it was cut short 2 times"))

    def test_a_cut_correction_is_undone_also_when_the_reader_was_switched_off(self) -> None:
        p = self.ready(vibe={"text": DOUBT}, fix={"files": {"s.py": "assert half"}})
        self.dies(p, check_reader.check_files, "accepted")
        staffing.set_switch(p.repo, "check_reader", False)
        self.go(p)
        self.assert_handed_over(p)
        self.assert_checks(p, CHECKS)
        self.assertEqual((self.writers(p), len(p.calls("vibe")), len(self.fixers(p))), (1, 1, 1))

    def test_a_correction_that_outlives_a_killed_dispatcher_cannot_change_the_checks(self) -> None:
        p = self.ready()
        pids, go = p.root / "pid", p.root / "go"
        self.tools(p, vibe={"text": DOUBT}, fix={"files": {"s.py": "assert half\n"}, "wait": [str(pids), str(go)],
                                                 "late": {"s.py": "assert late\n"}})
        argv = [sys.executable, "-I", "-B", "-c", tc.KILLABLE, str(tc.HERE), "run", str(p.repo), "--mode", "interactive",
                "--claude", str(tc.FAKE_CLI), "--agy", str(tc.FAKE_CLI), "--vibe", str(tc.FAKE_CLI), "--hold", "exit"]
        proc = subprocess.Popen(argv, env={**os.environ, **p.env}, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            self.when_written(pids, proc)
        finally:
            proc.kill()  # SIGKILL: nothing of the dispatcher's own runs any more
            proc.wait()
        self.assert_gone(int(pids.read_text()))  # within a moment, not at once: a real restart takes longer than that
        self.tools(p, vibe={"text": DOUBT}, fix={"text": "dismissed"})
        self.go(p)
        self.assert_handed_over(p)
        go.touch()  # whatever is left of the first correction writes now
        self.assert_checks(p, CHECKS)

    def test_checks_are_written_again_when_the_spec_or_a_file_changed(self) -> None:
        for name, rel in (("the spec", "one/docs/spec.md"), ("a check", "one.scenarios/m1/s.py")):
            with self.subTest(name):
                p = self.ready()
                self.dies(p, handoff.MilestoneStore, "prepare_handoff")
                (p.root / rel).write_text(SPEC + "\n- **R2**: wave\n", encoding="utf-8")
                self.go(p)
                self.assert_handed_over(p)
                self.assertEqual((self.writers(p), len(p.calls("vibe"))), (2, 2))


class Stops(_Reader):
    def test_a_pause_or_a_signal_during_the_reading_is_no_failure(self) -> None:
        pause = lambda p: dispatcher.main(["pause", str(p.repo)])  # noqa: E731
        terminate = lambda p: os.kill(os.getpid(), signal.SIGTERM)  # noqa: E731
        for how, status in ((pause, "paused"), (terminate, "stopped")):
            with self.subTest(status):
                p = self.ready()
                pids = p.root / "pids"
                self.tools(p, vibe={"hang": str(pids)})
                self.asked_during(p, pids, how)
                self.assertEqual((p.state()["status"], p.milestone()["state"]), (status, "scenarios"))
                self.assertFalse((p.repo / ".factory/failures.json").exists())
                self.assertFalse(contractor.box.reading_box(p.repo).root.exists())
                self.assertEqual((self.notices(p), self.held()), ([], ""))
                self.tools(p)
                (p.repo / ".factory/pause").unlink(missing_ok=True)
                self.go(p)
                self.assert_handed_over(p)
                self.assertEqual((self.writers(p), self.lines(p)), (1, [(READ, 1, "failed"), (READ, 2, "progressed")]))


    def test_a_signal_during_the_correction_restores_the_checks_and_is_no_failure(self) -> None:
        p = self.ready()
        pids = p.root / "pid"
        self.tools(p, vibe={"text": DOUBT},
                   fix={"files": {"s.py": "assert half\n"}, "wait": [str(pids), str(p.root / "never")]})
        self.asked_during(p, pids, lambda _: os.kill(os.getpid(), signal.SIGTERM))
        self.assertEqual((p.state()["status"], p.milestone()["state"]), ("stopped", "scenarios"))
        self.assertFalse((p.repo / ".factory/failures.json").exists())
        self.assert_gone(int(pids.read_text()))
        self.assert_checks(p, CHECKS)
        self.tools(p, vibe={"text": DOUBT})
        self.go(p)
        self.assert_handed_over(p)
        self.assert_checks(p, {**CHECKS, "s.py": RIGHT})
        self.assertEqual((self.writers(p), len(p.calls("vibe")), len(self.fixers(p))), (1, 1, 2))
        self.assertEqual(self.lines(p), [(READ, 1, "progressed"), (FIX, 1, "failed"), (FIX, 2, "progressed")])


@unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
class UnderTheRealLocks(_Reader):
    locked = True

    def test_a_reading_leaves_no_check_text_in_vibes_home(self) -> None:
        # The product stays in /private/tmp, which Vibe's lock hides; the stand-in must be readable under it.
        tmp = tempfile.TemporaryDirectory(prefix="factory-reader-", dir="/private/tmp")
        readable = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(readable.cleanup)
        root, tools = Path(os.path.realpath(tmp.name)), Path(os.path.realpath(readable.name))
        sign_in = root / "home" / tc.SIGN_IN.relative_to(tc._HOME.name)
        sign_in.parent.mkdir(parents=True)
        sign_in.touch()
        fake = tools / "fake_cli.py"
        shutil.copy2(tc.FAKE_CLI, fake)
        p = tc._Product(root, fake)
        p.scenario_file, p.log = tools / "scenario.json", tools / "cli.jsonl"
        p.env.update(FAKE_CLI_SCENARIO=str(p.scenario_file), FAKE_CLI_LOG=str(p.log), HOME=str(root / "home"))
        staffing.set_switch(p.repo, "check_reader", True)
        self.tools(p, vibe={**CLEAR, "journal": True, "read": ["checks/s.py"]})
        real, kept = check_reader._judge, {}

        def judge(step, here, *rest):
            kept.update({f.name: "EXAM-MARK" in f.read_text() for f in here.out.rglob("*.txt")})
            return real(step, here, *rest)

        with mock.patch.object(check_reader, "_judge", judge):
            self.go(p)
        self.assert_handed_over(p)
        self.assertEqual(self.notices(p), ["Vibe read the checks and has no doubts"])
        self.assertEqual(kept, {"journal.txt": True, "scratch.txt": True})  # it did keep the session, in out/
        left = [f for f in (root / "home/.vibe").rglob("*") if f.is_file() and b"EXAM-MARK" in f.read_bytes()]
        self.assertEqual(left, [])


if __name__ == "__main__":
    unittest.main()
