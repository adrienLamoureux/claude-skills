"""The code rules in a product: `allow`, `set-quality`, the milestone's old code, and what Vibe is held to.

The harness is test_contractor.py's, with fake_cli.py as Vibe: never the real tools.
"""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import code_rules
import factory_tool
import handoff
from test_contractor import CHARTER, _build, _Case, _order, setUpModule, tearDownModule

LONG = "def big():\n" + "    pass\n" * 59
KEY = "function-length:app.py:big"
FINDING = f"{KEY} (line 1): 60, limit 50, was 0"
POLICY = json.dumps({"version": 1, "atomic": "web/src"})


class _Client(unittest.TestCase):
    """A new product, driven through factory_tool.py."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        (self.root / "charter.md").write_text(CHARTER, encoding="utf-8")
        self.repo = self.root / "one"
        code, self.init_said, _ = self.tool("init", str(self.root / "charter.md"), str(self.repo))
        self.assertEqual(code, 0)

    def tool(self, *args: str) -> Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = factory_tool.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def put(self, path: Path, text: str) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return str(path)

    def commit(self, rel: str, text: str) -> str:
        self.put(self.repo / rel, text)
        handoff.git(self.repo, "add", "--", rel)
        handoff.git(self.repo, *factory_tool.GIT_ID, "commit", "-q", "-m", "engineering")
        return handoff.git_head(self.repo)

    def hand_off(self) -> str:
        head = self.commit("docs/spec.md", "# S\n- **R1**: greet\n")
        handoff.MilestoneStore(self.repo).prepare_handoff(["R1"], handoff.snapshot_baseline(self.repo))
        return head

    def read(self, rel: str) -> dict:
        return json.loads((self.repo / rel).read_text(encoding="utf-8"))

    def milestone(self) -> dict:
        return self.read(".factory/record.json")["milestones"][0]

    def verify(self) -> Tuple[int, dict]:
        code, out, _ = self.tool("verify", str(self.repo), "--json", "--no-sandbox")
        return code, json.loads(out)

    def allow(self, key: str = KEY, reason: str = "one table") -> Tuple[int, str, str]:
        return self.tool("allow", str(self.repo), key, "--reason", reason)

    def deliver(self) -> None:
        """A delivery that passes everything but the code rules."""
        self.hand_off()
        self.commit("app.py", LONG + "\n\nprint('hello')\n")
        self.put(self.repo / ".handoff/app.json", json.dumps({"kind": "cli", "cli": "python3 app.py"}))
        checks = self.root / "one.scenarios/m1"
        scenario = {"id": "runs", "title": "t", "run": "python3 s.py"}
        self.put(checks / "scenarios.json", json.dumps({"version": 1, "scenarios": [scenario]}))
        self.put(checks / "s.py", "print('ok')\n")


class MilestoneTests(_Client):
    def test_init_prints_the_same_three_lines(self) -> None:
        self.assertEqual([line.split(":")[0] for line in self.init_said.splitlines()], ["repo", "scenarios", "run"])
        self.assertEqual(self.read(".handoff/milestone.json")["code_rules_sha"], code_rules.checker_sha())

    def test_an_answered_question_leaves_the_commits_before_it_judged(self) -> None:
        start = self.hand_off()
        self.commit("app.py", LONG)
        handoff.MilestoneStore(self.repo).mark_state("needs-clarification")
        self.assertEqual(self.tool("answer", str(self.repo), "--text", "Yes.")[0], 0)
        m = self.milestone()
        self.assertEqual((m["quality_base"], m["baseline"]["head"]), (start, handoff.git_head(self.repo)))
        self.assertEqual(self.verify()[1]["ratchets"]["violations"], [FINDING])

    def test_a_record_from_before_keeps_the_head_of_its_old_baseline(self) -> None:
        start = self.hand_off()
        record = self.read(".factory/record.json")
        del record["milestones"][0]["quality_base"]
        self.put(self.repo / ".factory/record.json", json.dumps(record))
        self.commit("app.py", LONG)
        handoff.MilestoneStore(self.repo).mark_state("needs-clarification")
        self.assertEqual(self.tool("answer", str(self.repo), "--text", "Yes.")[0], 0)
        self.assertEqual(self.milestone()["quality_base"], start)


class AllowTests(_Client):
    def test_an_exception_lets_verify_pass_and_the_mirror_holds_it(self) -> None:
        self.deliver()
        code, summary = self.verify()
        self.assertEqual((code, summary["ratchets"]["violations"]), (1, [FINDING]))
        self.assertEqual(self.allow()[:2], (0, f"allowed {KEY} at 60 for m1\n"))
        code, out, _ = self.tool("verify", str(self.repo), "--no-sandbox")
        self.assertEqual(code, 0, out)
        entry = self.milestone()["quality_exceptions"][0]
        self.assertEqual((entry["key"], entry["value"], entry["reason"], entry["round"]), (KEY, 60, "one table", 1))
        self.assertEqual(self.read(".handoff/milestone.json")["milestones"][0]["quality_exceptions"], [entry])

        self.commit("app.py", LONG + "    pass\n\n\nprint('hello')\n")
        self.assertEqual(self.verify()[0], 1)
        self.assertEqual(self.allow(reason="grew")[0], 0)
        self.assertEqual([(e["value"], e["reason"]) for e in self.milestone()["quality_exceptions"]], [(61, "grew")])

    def test_editing_the_mirror_by_hand_allows_nothing(self) -> None:
        self.deliver()
        mirror = self.read(".handoff/milestone.json")
        mirror["milestones"][0]["quality_exceptions"] = [{"key": KEY, "value": 999, "reason": "mine"}]
        self.put(self.repo / ".handoff/milestone.json", json.dumps(mirror))
        self.assertEqual(self.verify()[1]["ratchets"]["violations"], [FINDING])
        self.assertNotIn("quality_exceptions", self.milestone())

    def test_only_a_key_that_blocks_with_a_reason_and_never_the_policy(self) -> None:
        self.deliver()
        self.commit(".quality.json", POLICY)
        before = self.milestone()
        for key, reason, why in (("function-length:app.py:small", "x", "does not block now"),
                                 (KEY, "  ", "needs a reason"),
                                 ("policy:.quality.json:file", "x", "never allowed")):
            with self.subTest(why=why):
                code, _, err = self.allow(key, reason)
                self.assertEqual(code, 2)
                self.assertIn(why, err)
        self.assertEqual(self.milestone(), before)

    def test_present_excuses_all_that_blocks_once_and_a_growth_blocks_again(self) -> None:
        self.deliver()
        self.commit("more.py", "def huge(x):\n" + "    x += 1\n" * 59)

        def present(*extra: str) -> Tuple[int, str, str]:
            return self.tool("allow", str(self.repo), *extra, "--reason", "old")

        for args, why in (((KEY, "--present"), "either a key or --present"), ((), "either a key or --present")):
            code, _, err = present(*args)
            self.assertEqual(code, 2)
            self.assertIn(why, err)
        self.assertEqual(present("--present")[:2], (0, "allowed 2 findings for m1\n"))
        self.assertEqual(self.verify()[0], 0)
        self.assertIn("nothing blocks now", present("--present")[2])
        self.commit("app.py", LONG + "    pass\n\n\nprint('hello')\n")
        self.assertEqual(self.verify()[0], 1)
        self.assertEqual(present("--present")[:2], (0, "allowed 1 findings for m1\n"))
        entries = self.milestone()["quality_exceptions"]
        self.assertEqual(sorted(e["value"] for e in entries), [60, 61])
        self.commit(".quality.json", POLICY)
        self.assertIn("never allowed", present("--present")[2])
        self.assertEqual(self.milestone()["quality_exceptions"], entries)

    def test_present_refuses_a_secret_which_needs_its_own_key(self) -> None:
        self.deliver()
        self.commit("keys.py", "K = '" + "AKIA" + "Q" * 16 + "'\n")
        secret, before = "secret:keys.py:aws-key", self.milestone()
        code, _, err = self.tool("allow", str(self.repo), "--present", "--reason", "old")
        self.assertEqual((code, self.milestone()), (2, before))
        self.assertIn(secret, err)
        self.assertEqual(self.allow(secret, "made up")[0], 0)
        self.assertEqual(self.tool("allow", str(self.repo), "--present", "--reason", "old")[:2],
                         (0, "allowed 1 findings for m1\n"))

    def test_both_commands_refuse_while_a_dispatcher_holds_the_repo(self) -> None:
        self.deliver()
        source = self.put(self.root / "quality.json", POLICY)
        head, before = handoff.git_head(self.repo), self.milestone()
        with open(self.repo / ".factory/lock", "w", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for code, _, err in (self.allow(), self.tool("set-quality", str(self.repo), source)):
                self.assertEqual(code, 2)
                self.assertIn("a running dispatcher holds", err)
        self.assertEqual((handoff.git_head(self.repo), self.milestone()), (head, before))


class SetQualityTests(_Client):
    def test_it_commits_that_one_file(self) -> None:
        source = self.put(self.root / "quality.json", POLICY)
        self.put(self.repo / "other.py", "x = 1\n")
        handoff.git(self.repo, "add", "other.py")
        code, out, _ = self.tool("set-quality", str(self.repo), source)
        head = handoff.git_head(self.repo)
        self.assertEqual((code, out), (0, f"committed .quality.json ({head[:7]})\n"))
        self.assertEqual(handoff.git(self.repo, "show", "--name-only", "--format=%an", head).stdout.split(),
                         ["factory-kit", ".quality.json"])
        self.assertEqual(handoff.git_changed(self.repo), ["other.py"])

    def test_a_file_the_checker_refuses_and_a_started_milestone_change_nothing(self) -> None:
        source = self.put(self.root / "quality.json", '{"version": 2}')
        head = handoff.git_head(self.repo)
        for path, why in ((source, "version must be 1"), (str(self.root / "none.json"), "No such file")):
            code, _, err = self.tool("set-quality", str(self.repo), path)
            self.assertEqual(code, 2)
            self.assertIn(why, err)
        self.assertEqual(handoff.git_head(self.repo), head)
        self.assertFalse((self.repo / ".quality.json").exists())
        head = self.hand_off()
        code, _, err = self.tool("set-quality", str(self.repo), self.put(self.root / "quality.json", POLICY))
        self.assertEqual((code, handoff.git_head(self.repo)), (2, head))
        self.assertIn("m1 has started", err)


class ContractorTests(_Case):
    def test_a_long_function_fails_an_order_and_the_next_attempt_is_told(self) -> None:
        p = self.product()
        p.put(".quality.json", POLICY)
        p.ordered({"01-a": _order()})
        p.scenario({"vibe": _build(LONG)})
        head = p.git("rev-parse", "HEAD")
        self.assertEqual(p.run("--max-steps", "1"), 0)
        item = p.items()[0]
        self.assertEqual((item["status"], item["attempts"], item["note"]), ("returned", 2, "1 code rule(s) were broken"))
        first, _, second, _ = (call["prompt"] for call in p.calls("vibe"))  # each try has its second session
        for line in (*code_rules.prompt_lines()[:2], "Import only downwards: pages to atoms."):
            self.assertIn(f"- {line}", first)
        self.assertNotIn("function-length", first)
        self.assertIn("    function-length:lib/util.py:big (line 1): 60, limit 50, was 0",
                      second.split("## Problems with the earlier attempt")[1])
        self.assertEqual((p.git("rev-parse", "HEAD"), p.text("lib/util.py")), (head, "VALUE = 1\n"))
        self.assertNotIn("function-length", p.text(".factory/record.json") + p.text(".factory/notify.log"))
        self.assert_clean(p)


if __name__ == "__main__":
    unittest.main()
