"""The test of new hidden checks, end to end through dispatcher.py, with fake_cli.py as claude and Vibe.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_check_trial.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Optional
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agy_guard
import check_session
import check_trial
import contractor
import dispatcher
import handoff
import staffing
import test_check_reader as tcr
import test_contractor as tc
import test_dispatcher as td
from test_autonomy import tool

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

ASKED = "You test hidden checks before a product is built against them."
CORRECTS = {"files": {"s.py": tcr.RIGHT}, "text": "s.py corrected  # ANSWER-MARK"}
BROKEN = "assert (  # EXAM-MARK\n"
SAYS = "print('SCENARIO: no full stop')\nraise SystemExit(1)\n"
# A check that calls the product, and the product that keeps what it was asked in every place it can.
CALLS = """\
import os, subprocess
subprocess.run(os.environ["FACTORY_APP_CLI"].split() + ["SECRET-OF-THE-CHECK"], cwd=os.environ["FACTORY_REPO"],
               check=True)
print("SCENARIO: not yet")
raise SystemExit(1)
"""
KEEPS = """\
import sys
from pathlib import Path
for name in ("data.log", "made.txt", "app.py.bak", ".git/kept-by-the-app", "store/new.log", "linked/through.log",
             str(Path(__file__).resolve().with_name("by-file.log"))):
    with open(name, "a") as out:
        out.write(" ".join(sys.argv[1:]))
with open({seen!r}, "a") as out:
    out.write(str(Path.cwd()) + "\\n")
"""
# The product that tries what its lock must refuse, and says how each went.
TRIES = """\
import os
from pathlib import Path


def tried(what, act):
    try:
        act()
        said = "done"
    except OSError:
        said = "refused"
    with open({seen!r}, "a") as out:
        out.write(what + " " + said + "\\n")


def added(*path):
    os.makedirs(os.path.dirname(os.path.join(*path)) or ".", exist_ok=True)
    with open(os.path.join(*path), "a") as out:
        out.write("x")


tried("own", lambda: added("data.log"))
tried("refs", lambda: added(".git/refs/heads/tried"))
tried("temp", lambda: added("../../scratch.tmp"))
tried("real", lambda: added({real!r}, "hard.log"))
tried("app-cli", lambda: added(".factory/app-cli"))
tried("app-cli-read", lambda: Path(".factory/app-cli").read_text())
tried("config", lambda: added(".git/config"))
tried("CONFIG", lambda: added(".GIT/Config.Worktree"))
tried("hook", lambda: added(".git/hooks/pre-commit"))
tried("nested", lambda: added("sub/.git/config"))
tried("beside", lambda: added("../beside.txt"))
tried("above-git", lambda: added("../../.git/config"))
tried("above-HEAD", lambda: added("../../HEAD"))
tried("move-git", lambda: os.rename(".git", ".git-moved"))
tried("move", lambda: os.rename(os.getcwd(), os.getcwd() + "-moved"))
"""
# The product whose git folder is kept elsewhere: no `.git` is copied, and that folder is the real one's.
ELSEWHERE = """\
def tried(what, path):
    try:
        with open(path, "a") as out:
            out.write("gitdir: x")
        said = "done"
    except OSError:
        said = "refused"
    with open({seen!r}, "a") as out:
        out.write(what + " " + said + "\\n")


tried("git-file", ".git")
tried("git-folder-elsewhere", {real!r} + "/../kept.git/packed-refs")
"""
LEAVES = """\
import os
if not os.path.isdir("shut"):
    os.mkdir("shut")
    open("shut/file", "w").close()
    os.chmod("shut/file", 0)
    os.chmod("shut", 0)
if not os.path.lexists("to-folder"):
    os.symlink(os.environ["FACTORY_REPO"], "to-folder")
    os.symlink(__file__, "to-file")
    os.mkfifo("pipe")
"""


def _tree(root: Path) -> Dict[str, object]:
    """Every file, folder and link of a product, .git and ignored ones included. .factory/ is the Factory's own."""
    found: Dict[str, object] = {}
    for folder, dirs, names in os.walk(root):
        if Path(folder) == root:
            dirs.remove(".factory")
        for path in (Path(folder) / name for name in [*dirs, *names]):
            what = os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
            found[path.relative_to(root).as_posix()] = what
    return found


class _Trial(tcr._Reader):
    def ready(self, *, autonomy_on: bool = True, reader: bool = False, **tools: dict) -> tc._Product:
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", autonomy_on)
        if reader:
            staffing.set_switch(p.repo, "check_reader", True)
        self.tools(p, **tools)
        return p

    def tools(self, p: tc._Product, *, trial: dict = CORRECTS, check: str = tcr.CHECK,
              writer: Optional[dict] = None) -> None:
        p.scenario({"spec": {"files": {"docs/spec.md": tcr.SPEC}},
                    "scenarios": {"files": {**tcr.CHECKS, "s.py": check}, **(writer or {})},
                    "vibe": tcr.CLEAR, "trial": trial})

    def trials(self, p: tc._Product) -> list:
        return [c for c in p.calls("claude") if any(a.startswith(ASKED) for a in c["argv"])]

    def asked(self, p: tc._Product) -> str:
        return next(a for a in self.trials(p)[-1]["argv"] if a.startswith(ASKED))

    def said(self, p: tc._Product) -> List[str]:
        return [line.split(" check-trial \u2014 m1: ")[1] for line in p.text(".factory/notify.log").splitlines()
                if " check-trial \u2014 m1: " in line]

    def state_dir(self, p: tc._Product) -> Path:
        return contractor.box.checks_root(p.repo) / "m1"

    def gaps(self, p: tc._Product) -> Path:
        return p.root / "one.logs/spec-gaps/m1.md"


class Trial(_Trial):
    def test_with_the_switch_off_there_is_no_session(self) -> None:
        p = self.ready(autonomy_on=False)
        self.go(p)
        self.assert_handed_over(p)
        self.assert_checks(p, tcr.CHECKS)
        self.assertEqual((self.trials(p), self.said(p), p.runs("check-tester")), ([], [], []))

    def test_a_correction_reaches_the_handoff_and_the_old_file_is_kept(self) -> None:
        p = self.ready()
        self.go(p)
        self.assert_handed_over(p)
        self.assert_checks(p, {**tcr.CHECKS, "s.py": tcr.RIGHT})
        self.assertEqual(self.kept(p, "check-trial-was/m1/s.py"), tcr.CHECK)
        self.assertFalse((self.state_dir(p) / "check-trial-before").exists())
        self.assertEqual(self.said(p), ["1 check file(s) corrected"])
        self.assertEqual([(r["key"], r["model"], r["effort"], r["outcome"]) for r in p.runs("check-tester")],
                         [("m1:check-trial:1", "opus", "medium", "progressed")])
        argv = self.trials(p)[0]["argv"]
        self.assertEqual((argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]), ("opus", "medium"))
        folder = f"{(p.sroot / 'm1').resolve()}/**"
        rules = argv[argv.index("--allowedTools") + 1:]
        read = [folder, p.repo / handoff.CHARTER_PATH, p.repo / handoff.SPEC_PATH]
        self.assertEqual(rules, [f"Edit(/{folder})", *(f"Read(/{path})" for path in read)])

    def test_a_result_that_may_not_be_kept_never_holds_the_run(self) -> None:
        dropped = {"files": {"scenarios.json": tcr.ONE_SCENARIO}}
        failed = {"files": {"s.py": tcr.RIGHT}, "exit": 1}
        for trial, why in ((dropped, "the set of scenarios changed"), (failed, "the session failed")):
            with self.subTest(why):
                p = self.ready(trial=trial)
                self.go(p)
                self.assert_handed_over(p)
                self.assert_checks(p, tcr.CHECKS)
                self.assertEqual(self.said(p), [f"the checks were not tested ({why}); going on without it"])

    def test_a_script_that_cannot_be_parsed_is_not_handed_over(self) -> None:
        for reader in (False, True):
            with self.subTest(reader=reader):
                p = self.ready(reader=reader, check=BROKEN, trial={})
                self.assertNotEqual(p.run("--mode", "interactive"), 0)
                self.assertEqual(p.milestone()["state"], "scenarios")
                self.assertIn("- s.py: line 1: Python cannot parse it\n", self.asked(p))
                self.assertIn("cannot be read", p.state()["message"])
                self.tools(p)  # the next run writes the checks again
                self.go(p)
                self.assert_handed_over(p)
                self.assertEqual(self.writers(p), 2)

    def test_gaps_in_the_spec_go_to_their_file_and_into_no_notice(self) -> None:
        lines = ["SPEC-GAP: GAP-MARK no exit code", "- `SPEC-GAP: GAP-MARK " + "x" * 400 + "`", "SPEC-GAP:   "]
        lines += [f"SPEC-GAP: GAP-MARK {n}" for n in range(30)]
        p = self.ready(trial={"text": "s.py stays\n" + "\n".join(lines)})
        self.go(p)
        self.assert_handed_over(p)
        kept = self.gaps(p).read_text(encoding="utf-8").splitlines()
        self.assertEqual((len(kept), kept[0], len(kept[1])), (20, "- GAP-MARK no exit code", 302))
        self.assertEqual(self.said(p), ["nothing to correct in the new checks",
                                        f"20 gap(s) in the spec, see {self.gaps(p)}"])
        for name in (".factory/notify.log", ".factory/state.json", ".factory/runs.jsonl"):
            self.assertNotIn("GAP-MARK", p.text(name))


class Cuts(_Trial):
    def paused_then_resumed(self, p: tc._Product, pids: Path, go: Path) -> None:
        """Pause once a session has written its pid to `pids`, let it finish, and run again."""
        def pause(product: tc._Product) -> None:
            dispatcher.main(["pause", str(product.repo)])
            go.touch()

        self.asked_during(p, pids, pause)
        self.assertEqual((p.state()["status"], p.milestone()["state"]), ("paused", "scenarios"))
        self.assertFalse((p.repo / ".factory/failures.json").exists())
        self.tools(p)
        (p.repo / ".factory/pause").unlink(missing_ok=True)
        self.go(p)
        self.assert_handed_over(p)
        self.assert_checks(p, {**tcr.CHECKS, "s.py": tcr.RIGHT})
        self.assertEqual(self.kept(p, "check-trial-was/m1/s.py"), tcr.CHECK)

    def test_a_pause_during_the_session_pays_nothing_twice(self) -> None:
        for reader in (False, True):
            with self.subTest(reader=reader):
                p = self.ready(reader=reader)
                pids, go = p.root / "pid", p.root / "go"
                self.tools(p, trial={**CORRECTS, "wait": [str(pids), str(go)]})
                self.paused_then_resumed(p, pids, go)
                self.assertEqual((self.writers(p), len(self.trials(p)), len(p.calls("vibe"))), (1, 1, int(reader)))
                self.assertEqual((self.state_dir(p) / "progress.json").exists(), reader)

    def test_a_pause_while_the_checks_are_written_keeps_them(self) -> None:
        p = self.ready()
        pids, go = p.root / "pid", p.root / "go"
        self.tools(p, writer={"wait": [str(pids), str(go)]})
        self.paused_then_resumed(p, pids, go)
        self.assertEqual((self.writers(p), len(self.trials(p))), (1, 1))

    def test_a_killed_session_is_undone_before_the_reading_looks_at_the_checks(self) -> None:
        p = self.ready(reader=True, trial={"files": {"s.py": "assert half\n"}})
        with mock.patch.object(check_session, "_undo"):  # a kill: nothing of the dispatcher's own runs any more
            self.dies(p, check_session, "_judge")
        self.assertEqual((p.sroot / "m1/s.py").read_text(encoding="utf-8"), "assert half\n")
        self.tools(p, trial={})
        self.go(p)
        self.assert_handed_over(p)
        self.assert_checks(p, tcr.CHECKS)
        self.assertEqual((self.writers(p), len(p.calls("vibe"))), (1, 1))  # the checks stood: nothing is paid again


class AgainstTheProduct(_Trial):
    def repair(self, scripts: Optional[Dict[str, str]] = None) -> tc._Product:
        """A product with an accepted m1 and a repair milestone whose checks pass, stay silent and say why."""
        p = self.product(on=False)
        staffing.set_switch(p.repo, "autonomy", True)
        p.scenario(td._delivery())
        self.assertEqual(p.run("--max-steps", "7"), 0)
        self.assertIn("- nothing\n", self.asked(p))  # no milestone was accepted: nothing was run
        faults = p.root / "faults.md"
        faults.write_text("No full stop.\n", encoding="utf-8")
        self.assertEqual(tool("add-fix", p.repo, "--outcome", "Mend it", "--faults", faults, "--critical", "no")[0], 0)
        scripts = scripts or {"passes": "pass\n", "silent": "raise SystemExit(1)\n", "says": SAYS}
        manifest = json.dumps({"version": 1, "scenarios": [
            {"id": sid, "title": sid, "run": f"python3 {sid}.py"} for sid in scripts]})
        second = td._delivery()
        second["scenarios"]["files"] = {"scenarios.json": manifest, **{f"{k}.py": v for k, v in scripts.items()}}
        p.scenario(second)
        return p

    def test_a_check_that_passes_already_is_named(self) -> None:
        p = self.repair()
        self.go(p)
        asked = self.asked(p)
        self.assertIn("- m2/passes: passes before the work is done\n", asked)
        self.assertIn("- m2/silent: ended without a word on what it saw\n", asked)
        self.assertNotIn("m2/says", asked)
        self.assertNotIn("m1/", asked)
        self.assertTrue((p.sroot / "m2/runs/verify-0.json").is_file())

    def test_a_product_that_cannot_be_locked_is_not_run(self) -> None:
        p = self.repair()
        with mock.patch.object(dispatcher, "_product_lock", side_effect=handoff.HandoffError("no lock")):
            self.go(p)
        self.assertIn("- the product did not start, so no check was run\n", self.asked(p))
        self.assertFalse((p.sroot / "m2/runs/verify-0.json").exists())

    def test_a_product_that_does_not_start_is_said_and_no_check_is_blamed(self) -> None:
        p = self.repair()
        p.put(".handoff/app.json", json.dumps({"kind": "http", "start": "python3 -c pass", "url": "http://127.0.0.1:9"}))
        self.go(p)
        asked = self.asked(p)
        self.assertIn("- the product did not start, so no check was run\n", asked)
        self.assertNotIn("m2/", asked.split("not proof:")[1])

    def test_links_and_closed_folders_a_check_leaves_fail_neither_the_step_nor_the_run(self) -> None:
        p = self.repair({"leaves": LEAVES})
        self.assertEqual(p.run(), 0)
        milestones = json.loads(p.text(".factory/record.json"))["milestones"]
        self.assertEqual([m["state"] for m in milestones], ["accepted", "accepted"])
        self.assertIn("m2: nothing to correct in the new checks", p.text(".factory/notify.log"))
        self.assertTrue((p.sroot / "m2/to-folder").is_symlink())  # the check ran again at verify


class OnACopy(_Trial):
    """The run against the product leaves the product's folder as it was."""

    repair = AgainstTheProduct.repair

    def product_that(self, source: str) -> tc._Product:
        """A repair milestone whose check calls `source`, the accepted product, kept beside ignored files and a link."""
        p = self.repair({"calls": CALLS})
        p.put("app.py", source.format(seen=str(p.root / "seen"), real=str(p.repo)))
        p.put("store/kept.txt", "kept\n")
        (p.repo / "linked").symlink_to(p.repo / "store")
        p.put(".gitignore", p.text(".gitignore") + "*.log\nstore/\nlinked\n")
        p.commit()
        return p

    def tried(self, p: tc._Product) -> list:
        """Run the step; what the run against the product found. The product's folder is the same before and after."""
        seen: list = []
        real = check_trial._tried

        def watched(*args: object) -> List[str]:
            before = _tree(p.repo)
            found = real(*args)
            seen.append((before, _tree(p.repo), found))
            return found

        with mock.patch.object(check_trial, "_tried", watched):
            self.go(p)
        (before, after, found), = seen
        self.assertEqual(after, before)
        self.assertFalse((p.repo / ".factory/trial.sb").exists())
        return found

    def test_what_the_product_keeps_of_a_check_goes_with_the_copy(self) -> None:
        p = self.product_that(KEEPS)
        self.assertEqual(self.tried(p), [])  # the check called the product, which could write all it wanted
        ran_in = [Path(line) for line in (p.root / "seen").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(p.repo in cwd.parents or cwd == p.repo, cwd.parent.exists()) for cwd in ran_in],
                         [(False, False)])

    def said_locked(self, p: tc._Product) -> List[str]:
        """Run the step under the real lock, with a temp folder of the test's own; what the product's tries said."""
        def locked(a: object, repo: Path, fdir: Path, sroot: Path) -> List[str]:
            return agy_guard.product_lock(repo, state_dir=fdir, scenarios_dir=sroot)

        temp = p.root / "temp"
        temp.mkdir()
        with mock.patch.object(dispatcher, "_product_lock", locked), \
                mock.patch.object(tempfile, "tempdir", str(temp)):
            self.assertEqual(self.tried(p), [])
        return (p.root / "seen").read_text(encoding="utf-8").splitlines()

    @unittest.skipUnless(sys.platform == "darwin", "the product's lock is the one of macOS")
    def test_under_the_lock_the_real_folder_and_what_the_checks_run_are_closed(self) -> None:
        done = ["own", "refs", "temp"]  # what the lock of the real folder allows too
        refused = ["real", "app-cli", "app-cli-read", "config", "CONFIG", "hook", "nested", "beside", "above-git",
                   "above-HEAD", "move-git", "move"]
        self.assertEqual(self.said_locked(self.product_that(TRIES)),
                         [f"{what} done" for what in done] + [f"{what} refused" for what in refused])

    @unittest.skipUnless(sys.platform == "darwin", "the product's lock is the one of macOS")
    def test_under_the_lock_a_git_folder_kept_elsewhere_is_closed_too(self) -> None:
        p = self.product_that(ELSEWHERE)
        p.git("init", "-q", f"--separate-git-dir={p.root / 'kept.git'}")
        self.assertEqual(self.said_locked(p), ["git-file refused", "git-folder-elsewhere refused"])

    def test_a_lock_of_the_users_own_runs_no_product(self) -> None:
        p = self.product_that(KEEPS)
        with mock.patch.object(dispatcher, "_product_lock", return_value=["env"]):
            self.assertEqual(self.tried(p), ["the product did not start, so no check was run"])
        self.assertFalse((p.root / "seen").exists())

    def test_the_copy_is_removed_also_after_an_error(self) -> None:
        for owner, name, error in ((check_trial.verify_run, "run_verify", SystemExit(9)),
                                   (check_trial.shutil, "copytree", OSError("disk full"))):
            with self.subTest(name):
                p = self.product_that(KEEPS)
                temp = p.root / "temp"
                temp.mkdir()
                with mock.patch.object(tempfile, "tempdir", str(temp)), \
                        mock.patch.object(owner, name, side_effect=error):
                    if isinstance(error, SystemExit):
                        self.assertRaises(SystemExit, p.run, "--mode", "interactive")
                    else:
                        self.assertEqual(self.tried(p), ["the product did not start, so no check was run"])
                self.assertEqual(list(temp.glob("factory-trial-*")), [])


if __name__ == "__main__":
    unittest.main()
