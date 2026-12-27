"""Unit tests for handoff.py (factory-kit 1.0.0 black-box Client <-> Engineering contract)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import factory_tool  # noqa: E402
import handoff  # noqa: E402

SAMPLE_CHARTER = """# Demo App

## Goal
Count words in files.

```json charter
{"version": 1, "slug": "demo-app", "stack": ["python"], "milestones": ["Count words from CLI", "Count lines from CLI"]}
```
"""


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@local"], cwd=str(path), check=True, capture_output=True)


def _commit_all(path: Path, msg: str = "init") -> None:
    subprocess.run(["git", "add", "-A"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=str(path), check=True, capture_output=True)


class HandoffTests(unittest.TestCase):
    def test_parse_charter_and_stack_validation(self) -> None:
        ch = handoff.parse_charter_text(SAMPLE_CHARTER)
        self.assertEqual(ch.slug, "demo-app")
        self.assertEqual(ch.milestones[0], ("m1", "Count words from CLI"))
        bad = SAMPLE_CHARTER.replace('["python"]', '["react"]')
        with self.assertRaises(handoff.HandoffError):
            handoff.parse_charter_text(bad)

    def test_extract_requirements(self) -> None:
        spec = "# Spec\n\n## R1: Word count\n- **R2**: Empty input\n- R3: Missing file\n- R1 duplicate\n"
        self.assertEqual(handoff.extract_requirements(spec), ["R1", "R2", "R3"])

    def test_protected_names_in_other_spellings(self) -> None:
        for path in ("web/CLAUDE.md", "web/agent\u017f.md", ".gemin\uff49/x", "a/.agent\u017f/y", ".mcp.j\u017fon"):
            self.assertTrue(handoff.is_protected_path(path), path)
        for path in ("src/app.py", "docs/agents.txt", "a/claude.mdx", "r\u00e9glages.json", "stra\u00dfe/x"):
            self.assertFalse(handoff.is_protected_path(path), path)
        ascii_name = "".join(map(chr, range(32, 127)))
        self.assertEqual(handoff.fold(ascii_name), ascii_name.lower())  # ordinary names compare as in 1.0.2

    def test_tamper_detects_spec_test_agent_and_factory_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            _init_repo(repo)
            (repo / "docs").mkdir(parents=True)
            (repo / "docs/charter.md").write_text(SAMPLE_CHARTER, encoding="utf-8")
            (repo / "docs/spec.md").write_text("# Spec\n- **R1**: works\n", encoding="utf-8")
            (repo / "tests").mkdir()
            (repo / "tests/test_app.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
            (repo / ".factory").mkdir()
            (repo / ".factory/state.json").write_text('{"status": "running"}\n', encoding="utf-8")
            _commit_all(repo)

            base = handoff.snapshot_baseline(repo)
            self.assertEqual(handoff.check_tamper(repo, base), [])

            (repo / "docs/spec.md").write_text("# Spec tampered\n", encoding="utf-8")
            (repo / "tests/test_app.py").unlink()
            (repo / ".claude").mkdir()
            (repo / ".claude/settings.json").write_text("{}", encoding="utf-8")
            (repo / ".factory/injected.json").write_text("{}\n", encoding="utf-8")
            found = handoff.check_tamper(repo, base)
            self.assertTrue(any("docs/spec.md" in x for x in found))
            self.assertTrue(any("tests/test_app.py" in x for x in found))
            self.assertTrue(any(".claude/settings.json" in x for x in found))
            self.assertTrue(any(".factory/injected.json" in x for x in found))

    def test_brief_has_no_engineering_assumptions(self) -> None:
        brief = handoff.render_brief(
            {"id": "m1", "outcome": "Build CLI", "round": 1, "max_rounds": 3},
            "demo-app",
            ["R1", "R2"],
            rejected=False,
        )
        self.assertIn("factory/m1", brief)
        for forbidden in ("Carbon", "Neon", "Helium", "AGY-Claude", "crafter-auditor", "architecture.md", "design-review.md"):
            self.assertNotIn(forbidden, brief)

    def test_no_architect_or_design_review_states(self) -> None:
        self.assertNotIn("architect", handoff.STATES)
        self.assertNotIn("design-review", handoff.STATES)
        self.assertIn("ready-for-engineering", handoff.STATES)

    def test_validate_app_blocks_deploy_and_auto_yes(self) -> None:
        ok = handoff.validate_app_data(
            {"kind": "http", "build": "npm run build", "start": "npm start", "url": "http://127.0.0.1:4173", "suite": "npm test"}
        )
        self.assertEqual((ok.kind, ok.cli), ("http", ""))
        both = handoff.validate_app_data({"kind": "http", "cli": " ./tool ", "start": "./tool serve", "url": "http://127.0.0.1:4173"})
        self.assertEqual((both.kind, both.cli, both.start), ("http", "./tool", "./tool serve"))
        for bad in (
            {"kind": "http", "cli": "cdk deploy", "start": "npm start", "url": "http://127.0.0.1:4173"},
            {"kind": "cli", "cli": "cdk deploy"},
            {"kind": "cli", "cli": "python3 app.py", "suite": "npx -y pytest"},
            {"kind": "http", "start": "npm start", "url": "https://example.com:443"},
            {"kind": "cli", "cli": "aws s3 ls"},
        ):
            with self.assertRaises(handoff.HandoffError):
                handoff.validate_app_data(bad)

    def test_milestone_store_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            _init_repo(repo)
            (repo / "docs").mkdir(parents=True)
            (repo / "docs/charter.md").write_text(SAMPLE_CHARTER, encoding="utf-8")
            _commit_all(repo)
            store = handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER), max_rounds=2)
            self.assertEqual(store.current()["id"], "m1")
            store.prepare_handoff(["R1"], {"head": "abc", "files": {}, "protected": {}})
            self.assertEqual(store.current()["state"], "ready-for-engineering")
            self.assertTrue((handoff.handoff_dir(repo) / "brief.md").is_file())
            store.reject("# Verdict\nfailed")
            self.assertEqual(store.current()["state"], "rejected")
            self.assertEqual(store.current()["round"], 2)
            store.reject("# Verdict\nfailed again")
            self.assertEqual(store.current()["state"], "needs-user")
            store.reopen()
            store.accept("looks good")
            self.assertEqual(store.current()["id"], "m2")
            self.assertEqual(store.done_ids(), ["m1"])
            self.assertEqual(store.data["accepted_count"], 1)

    def test_accept_archives_the_answers_of_that_milestone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            store = handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER))
            store.record_answers("Use UTF-8.", next_state="delivered")
            store.accept()
            hd = repo / ".handoff"
            self.assertFalse((hd / "answers.md").exists())
            self.assertEqual((hd / "answers-m1.md").read_text(), "Use UTF-8.\n")
            store.prepare_handoff(["R1"], {})
            self.assertNotIn("answers", (hd / "brief.md").read_text())

    def test_a_record_changed_by_something_else_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            charter = handoff.parse_charter_text(SAMPLE_CHARTER)
            store = handoff.MilestoneStore.init(repo, charter)
            handoff.MilestoneStore(repo).accept()
            record = (repo / ".factory/record.json").read_bytes()
            for write in (store.save, store.accept, lambda: store.mark_state("scenarios")):
                with self.assertRaises(handoff.RepoChanged):
                    write()
            self.assertEqual((repo / ".factory/record.json").read_bytes(), record)

    def test_hostile_handoff_symlinks_and_pipes_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / "victim.txt"
            victim.write_text("KEEP\n", encoding="utf-8")
            hd = root / ".handoff"
            hd.mkdir()
            app_link = hd / "app.json"
            os.symlink(victim, app_link)
            with self.assertRaises(handoff.HandoffError):
                handoff.validate_app(app_link)
            app_link.unlink()
            os.mkfifo(app_link)
            with self.assertRaises(handoff.HandoffError):
                handoff.validate_app(app_link)
            app_link.unlink()
            os.symlink(victim, hd / "milestone.json.tmp")
            handoff.atomic_write_json(hd / "milestone.json", {"version": 1})
            self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP\n")

    def test_migrate_from_legacy_factory_kit(self) -> None:
        charter = """# Whisk Next

```json charter
{"version": 1, "slug": "whisk-next", "stack": ["python"], "milestones": ["M1", "M2", "M3"]}
```
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "whisk-next"
            sroot = root / "whisk-next.scenarios"
            _init_repo(repo)
            (repo / "docs").mkdir()
            (repo / "docs/charter.md").write_text(charter, encoding="utf-8")
            (repo / ".factory").mkdir()
            legacy = {
                "version": 1,
                "milestones": [
                    {"id": "m1", "outcome": "M1", "state": "done"},
                    {"id": "m2", "outcome": "M2", "state": "done"},
                    {"id": "m3", "outcome": "M3", "state": "plan"},
                ],
            }
            legacy_file = repo / ".factory/milestones.json"
            legacy_text = json.dumps(legacy, indent=2) + "\n"
            legacy_file.write_text(legacy_text, encoding="utf-8")
            _commit_all(repo)

            rc = factory_tool.main(["migrate", str(repo), "--scenarios-dir", str(sroot)])
            self.assertEqual(rc, 0)
            store = handoff.MilestoneStore(repo)
            self.assertEqual(store.done_ids(), ["m1", "m2"])
            self.assertEqual(store.current()["id"], "m3")
            self.assertEqual(store.current()["state"], "spec")
            self.assertEqual(legacy_file.read_text(encoding="utf-8"), legacy_text)

    def test_research_and_clarification_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            _init_repo(repo)
            (repo / "docs").mkdir(parents=True)
            (repo / "docs/charter.md").write_text(SAMPLE_CHARTER, encoding="utf-8")
            _commit_all(repo)
            store = handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER), max_rounds=3)

            # Request pre-spec research
            store.request_research("- Which API tier supports offline mocks?", baseline={"head": "abc", "files": {}, "protected": {}})
            self.assertEqual(store.current()["state"], "research")
            rbrief = (handoff.handoff_dir(repo) / handoff.RESEARCH_BRIEF_FILE).read_text(encoding="utf-8")
            for forbidden in ("Carbon", "Neon", "Helium", "AGY-Claude", "crafter-auditor", "architecture.md", "design-review.md"):
                self.assertNotIn(forbidden, rbrief)

            # Complete research -> prepare handoff (references research.md)
            (handoff.handoff_dir(repo) / handoff.RESEARCH_FILE).write_text("# Research\nUse mock server.\n", encoding="utf-8")
            store.mark_state("research-done")
            store.mark_state("spec")
            store.prepare_handoff(["R1"], {"head": "abc", "files": {}, "protected": {}})
            self.assertEqual(store.current()["state"], "ready-for-engineering")
            brief = (handoff.handoff_dir(repo) / handoff.BRIEF_FILE).read_text(encoding="utf-8")
            self.assertIn(".handoff/research.md", brief)
            self.assertIn("needs-clarification", brief)

            # Clarification round preserves round count and adds answers.md to brief.md
            store.mark_state("needs-clarification")
            store.record_answers("# Answers\nUse JSON output.\n", requirements=["R1"], baseline={"head": "def", "files": {}, "protected": {}})
            self.assertEqual(store.current()["state"], "ready-for-engineering")
            self.assertEqual(store.current()["round"], 1)
            brief2 = (handoff.handoff_dir(repo) / handoff.BRIEF_FILE).read_text(encoding="utf-8")
            self.assertIn(".handoff/answers.md", brief2)
            self.assertIn(".handoff/research.md", brief2)
            for forbidden in ("Carbon", "Neon", "Helium", "AGY-Claude", "crafter-auditor", "architecture.md", "design-review.md"):
                self.assertNotIn(forbidden, brief2)

    def _product(self) -> "tuple[Path, handoff.MilestoneStore]":
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name).resolve() / "prod"
        _init_repo(repo)
        (repo / "docs").mkdir(parents=True)
        (repo / "docs/charter.md").write_text(SAMPLE_CHARTER, encoding="utf-8")
        (repo / "docs/spec.md").write_text("# Spec\n- **R1**: works\n", encoding="utf-8")
        _commit_all(repo)
        return repo, handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER), max_rounds=3)

    def test_a_client_note_stays_in_every_brief_of_its_milestone_only(self) -> None:
        repo, store = self._product()
        baseline = handoff.snapshot_baseline(repo)
        brief, note = handoff.handoff_dir(repo) / handoff.BRIEF_FILE, repo / ".factory/note-m1.md"
        note.write_bytes(b"\nAsk before you drop a column. \xff\n\n")
        section = "\n## Note from the Client\n\nAsk before you drop a column. \ufffd\n"
        steps = (lambda: store.prepare_handoff(["R1"], baseline), lambda: store.record_answers("# A\n"),
                 lambda: store.reject("no"))
        for step in steps:
            brief.unlink(missing_ok=True)
            step()
            text = brief.read_text(encoding="utf-8")
            self.assertTrue(text.endswith(section), text)
            self.assertEqual(text.count("Ask before"), 1)
        self.assertEqual(store.current()["round"], 2)

        store.accept()
        store.prepare_handoff(["R1"], baseline)
        self.assertNotIn("Note from the Client", brief.read_text(encoding="utf-8"))

    def test_the_client_note_is_no_tampering_and_a_link_is_refused(self) -> None:
        repo, store = self._product()
        baseline = handoff.snapshot_baseline(repo)
        note = repo / ".factory/note-m1.md"
        for text in ("Added.\n", "Edited.\n"):
            note.write_text(text, encoding="utf-8")
            self.assertEqual(handoff.check_tamper(repo, baseline), [])
        for name in ("other.md", "note-x.md"):
            (repo / ".factory" / name).write_text("x\n", encoding="utf-8")
        self.assertEqual(handoff.check_tamper(repo, baseline),
                         [f"added protected agent config: .factory/{name}" for name in ("note-x.md", "other.md")])
        note.unlink()
        os.symlink(repo / "docs/spec.md", note)
        with self.assertRaisesRegex(handoff.HandoffError, "must be a regular file"):
            store.prepare_handoff(["R1"], baseline)

    def test_a_client_note_is_refused_while_git_tracks_a_file_in_factory(self) -> None:
        repo, store = self._product()
        (repo / ".factory/note-m1.md").write_text("Use SQLite.\n", encoding="utf-8")
        blob = handoff.git(repo, "hash-object", "-w", ".factory/note-m1.md").stdout.strip()
        for name in (".factory/note-m1.md", ".Factory/Note-M1.md"):
            self.assertEqual(handoff.client_note(repo, "m1"), "Use SQLite.")  # untracked, as the Client writes it
            handoff.git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
            handoff.git(repo, "commit", "-q", "-m", "a note of Engineering's")
            handoff.git(repo, "update-index", "--skip-worktree", name)
            with self.assertRaisesRegex(handoff.HandoffError, "git tracks a file under .factory/"):
                store.prepare_handoff(["R1"], handoff.snapshot_baseline(repo))
            handoff.git(repo, "update-index", "--force-remove", name)

    def test_answer_says_where_a_note_for_the_brief_goes(self) -> None:
        repo, store = self._product()
        store.prepare_handoff(["R1"], handoff.snapshot_baseline(repo))
        store.mark_state("needs-clarification")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(factory_tool.main(["answer", str(repo), "--text", "Use JSON."]), 0)
        self.assertIn(f"brief: {handoff.handoff_dir(repo) / handoff.BRIEF_FILE} (written again; a note that must "
                      "stay in it goes in .factory/note-m1.md)\n", out.getvalue())

    def test_git_ignores_programs_named_in_the_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, marker, evil = Path(tmp) / "r", Path(tmp) / "ran", Path(tmp) / "evil.sh"
            repo.mkdir()
            handoff.git(repo, "init", "-q")
            evil.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
            evil.chmod(0o755)
            (repo / ".git/hooks").mkdir(exist_ok=True)
            shutil.copy2(evil, repo / ".git/hooks/pre-commit")
            handoff.git(repo, "config", "core.fsmonitor", str(evil))
            (repo / "a.txt").write_text("a", encoding="utf-8")
            handoff.git(repo, "status", "--porcelain")
            handoff.git(repo, "add", "a.txt")
            handoff.git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i")
            self.assertEqual(handoff.git_changed(repo), [])
            self.assertEqual(handoff.git_toplevel(repo), repo.resolve())
            self.assertFalse(marker.exists())

    def test_engineering_can_only_ask_for_a_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            store = handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER))
            store.prepare_handoff(["R1"], {"head": "abc", "files": {"docs/spec.md": "1"}, "protected": {}})
            shared = repo / ".handoff/milestone.json"
            record = (repo / ".factory/record.json").read_text()

            def edit(**changes: object) -> handoff.MilestoneStore:
                data = json.loads(record)
                data["milestones"][0].update(changes)
                shared.write_text(json.dumps(data), encoding="utf-8")
                return handoff.MilestoneStore(repo)

            for state in ("accepted", "spec", "needs-user", "research-done", "done", ["delivered"], None):
                got = edit(state=state)
                self.assertEqual((got.current()["state"], got.done_ids(), got.ignored), ("ready-for-engineering", [], True), state)
            for state in ("delivered", "needs-clarification"):
                got = edit(state=state)
                self.assertEqual((got.current()["state"], got.ignored), (state, False))

            # An allowed state does not carry the other edits in with it, and the next save undoes them.
            forged = {"ok": True, "head": "abc"}
            got = edit(state="delivered", max_rounds=99, round=0, requirements=[], baseline={}, last_verify=forged)
            m = got.current()
            self.assertTrue(got.ignored)
            self.assertEqual((m["state"], m["round"], m["max_rounds"], m["requirements"]), ("delivered", 1, 3, ["R1"]))
            self.assertEqual((m["baseline"]["head"], m["last_verify"]), ("abc", None))
            got.save()
            self.assertEqual(json.loads(shared.read_text()), got.data)
            self.assertFalse(handoff.MilestoneStore(repo).ignored)

            # A removed, broken or linked shared file is no request, and comes back at the next save.
            victim = repo / "victim"
            victim.write_text("keep", encoding="utf-8")
            for spoil in (lambda: None, lambda: shared.write_text("{"), lambda: shared.symlink_to(victim)):
                shared.unlink()
                spoil()
                got = handoff.MilestoneStore(repo)
                self.assertTrue(got.ignored)
                self.assertEqual(got.current()["state"], "delivered")
                got.save()
                self.assertFalse(shared.is_symlink())
            self.assertEqual(victim.read_text(), "keep")

    def test_engineering_asks_for_orders_but_never_ends_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            store = handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER))

            def asked(recorded: str, wanted: str) -> str:
                store.current()["state"] = recorded  # ready-for-shop is not in STATES
                store.save()
                data = json.loads(json.dumps(store.data))
                data["milestones"][0].update(state=wanted, orders={"batch": 99})
                (repo / ".handoff/milestone.json").write_text(json.dumps(data), encoding="utf-8")
                got = handoff.MilestoneStore(repo).current()
                self.assertNotIn("orders", got)
                return got["state"]

            for recorded in ("ready-for-engineering", "ready-for-shop", "rejected", "orders-done"):
                self.assertEqual(asked(recorded, "orders-ready"), "orders-ready", recorded)
            for wanted in ("delivered", "needs-clarification"):
                self.assertEqual(asked("orders-done", wanted), wanted)
            for recorded in ("research", "spec", "ready-for-engineering", "orders-ready", "delivered"):
                self.assertEqual(asked(recorded, "orders-done"), recorded)
            self.assertEqual(asked("orders-ready", "delivered"), "orders-ready")

    def test_a_1_0_2_record_is_unchanged_and_reopen_drops_the_orders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER))
            record = repo / ".factory/record.json"
            before = record.read_bytes()
            handoff.MilestoneStore(repo).save()
            self.assertEqual(record.read_bytes(), before)

            store = handoff.MilestoneStore(repo)
            store.current()["orders"] = {"round": 1, "batch": 1, "head": "abc", "items": []}
            store.mark_state("needs-clarification")
            self.assertIn("orders", handoff.MilestoneStore(repo).reopen())
            store = handoff.MilestoneStore(repo)
            store.mark_state("needs-user")
            self.assertNotIn("orders", store.reopen())
            self.assertNotIn("orders", handoff.MilestoneStore(repo).current())

    def test_project_without_a_record_adopts_the_shared_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            handoff.MilestoneStore.init(repo, handoff.parse_charter_text(SAMPLE_CHARTER)).accept()
            (repo / ".factory/record.json").unlink()  # as 1.0.0 left it
            store = handoff.MilestoneStore(repo)
            self.assertEqual((store.done_ids(), store.ignored), (["m1"], False))
            store.save()
            self.assertEqual(handoff.MilestoneStore(repo).done_ids(), ["m1"])
            self.assertTrue((repo / ".factory/record.json").is_file())


if __name__ == "__main__":
    unittest.main()
