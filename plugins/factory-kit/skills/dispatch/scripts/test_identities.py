"""Tests for identities.py. No process is spawned.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_identities.py
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import identities  # noqa: E402
from identities import IdentityError  # noqa: E402

CWD = Path("/work/repo")


def ticket(**over: object) -> dict:
    t = {"id": "slugify", "title": "Make slugify", "body": "Write the slug rules.",
         "owns": ["textkit/slug.py"], "test": "python3 -m unittest spec.test_slug",
         "max_lines": 60, "state": "build", "round": 1, "tier": 0, "gate_failures": 0,
         "judged": False, "last_failure": [], "commit": "", "parent": "", "note": ""}
    t.update(over)
    return t


class LoadTests(unittest.TestCase):
    def test_shipped_files(self) -> None:
        builder = identities.load_identity("builder")
        self.assertEqual(builder.role, "builder")
        self.assertEqual(builder.models, {"claude": ["haiku", "sonnet"]})
        self.assertEqual(builder.tools, ["Read", "Glob", "Grep", "Edit", "Write", "Bash"])
        self.assertEqual(builder.owns, ["{ticket}"])
        self.assertEqual((builder.budget_usd, builder.timeout_s, builder.system), (1.0, 1800, "replace"))
        judge = identities.load_identity("judge")
        self.assertEqual(judge.tools, ["Read", "Glob", "Grep"])
        self.assertEqual(judge.allowed, ["Read", "Glob", "Grep"])
        self.assertEqual(judge.models, {"claude": ["opus"]})
        self.assertEqual(judge.owns, [])
        self.assertEqual(judge.timeout_s, 900)

    def test_shipped_prompts(self) -> None:
        for role in ("builder", "judge"):
            prompt = identities.load_identity(role).prompt
            self.assertTrue(prompt)
            self.assertLessEqual(len(prompt.splitlines()), 15, role)
            self.assertNotIn("```json identity", prompt)
        self.assertIn("```json verdict", identities.load_identity("judge").prompt)

    def test_judge_prompt_has_contract_rule(self) -> None:
        prompt = identities.load_identity("judge").prompt
        self.assertIn("Schemas, shared types and docs are the contract: never loosen them to make a test "
                      "pass. When test data no longer matches them, the test data is stale and is what "
                      "must change.", prompt)
        self.assertIn('{"action": "outside", "file": "web/Studio.test.tsx", "change": "what to change '
                      'in it", "reason": "why"}', prompt)
        self.assertIn("outside:", prompt)

    def test_planner_asks_for_a_suite(self) -> None:
        prompt = identities.load_identity("planner").prompt
        self.assertEqual(prompt.count('"suite"'), 3)  # two examples and the sentence
        self.assertIn("expected", prompt)

    def write(self, tmp: str, text: str, role: str = "x") -> Path:
        (Path(tmp) / f"{role}.md").write_text(text)
        return Path(tmp)

    GOOD = ('# x\n\n```json identity\n{"role": "x", "tools": [], "allowed": [], "owns": [],'
            ' "models": {"claude": ["haiku"]}, "budget_usd": 0.5, "timeout_s": 60,'
            ' "system": "append"}\n```\n\n  Do the thing.\n')

    def test_custom_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ident = identities.load_identity("x", self.write(tmp, self.GOOD))
            self.assertEqual(ident.prompt, "Do the thing.")
            self.assertEqual((ident.system, ident.budget_usd), ("append", 0.5))

    def test_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(IdentityError):  # no file
                identities.load_identity("nope", Path(tmp))
            cases = {
                "no block": "# x\n\nJust words.\n",
                "bad json": "# x\n\n```json identity\n{not json}\n```\nWords.\n",
                "wrong info string": self.GOOD.replace("json identity", "json"),
                "missing key": self.GOOD.replace('"tools": [], ', ""),
                "empty prompt": self.GOOD.split("```\n")[0] + "```\n\n",
                "wrong role": self.GOOD.replace('"role": "x"', '"role": "y"'),
                "bad system": self.GOOD.replace('"append"', '"other"'),
                "unknown effort": self.GOOD.replace('"owns"', '"effort": {"claude": ["huge"]}, "owns"'),
                "effort not by backend": self.GOOD.replace('"owns"', '"effort": "low", "owns"'),
                "no effort level": self.GOOD.replace('"owns"', '"effort": {"claude": []}, "owns"'),
            }
            for name, text in cases.items():
                with self.assertRaises(IdentityError, msg=name):
                    identities.load_identity("x", self.write(tmp, text))
            with self.assertRaises(IdentityError) as ctx:
                identities.load_identity("x", self.write(tmp, cases["missing key"]))
            self.assertIn("tools", str(ctx.exception))


class ModelTests(unittest.TestCase):
    def test_capping(self) -> None:
        builder = identities.load_identity("builder")
        got = [identities.model_for(builder, "claude", tier) for tier in (0, 1, 5)]
        self.assertEqual(got, ["haiku", "sonnet", "sonnet"])
        judge = identities.load_identity("judge")
        self.assertEqual(identities.model_for(judge, "claude", 3), "opus")

    def test_effort(self) -> None:
        want = {"builder": ["medium", "medium", "medium"], "judge": ["high"] * 3, "planner": ["high"] * 3,
                "scenario-writer": ["medium"] * 3, "verifier": ["medium"] * 3}
        for role, levels in want.items():
            ident = identities.load_identity(role)
            self.assertIn("claude", ident.effort, role)  # set in the file, not left to the default
            self.assertEqual([identities.effort_for(ident, "claude", t) for t in (0, 1, 5)], levels, role)
        ident.effort = {"claude": ["low", "high"]}
        self.assertEqual([identities.effort_for(ident, "claude", t) for t in (0, 1, 5)], ["low", "high", "high"])
        self.assertEqual(identities.effort_for(ident, "codex", 0), "medium")
        self.assertEqual(identities.session_request(ident, "p", "claude", 1).effort, "high")
        judge = identities.load_identity("judge")
        self.assertEqual(identities.request(judge, ticket(), "judge", "claude", CWD).effort, "high")

    def test_other_backend_raises(self) -> None:
        with self.assertRaises(IdentityError):
            identities.model_for(identities.load_identity("builder"), "codex", 0)


class AllowedTests(unittest.TestCase):
    def test_two_path_ticket(self) -> None:
        t = ticket(owns=["a/x.py", "a/y.py"], test="python3 -m unittest spec.test_x")
        self.assertEqual(identities.allowed_for(identities.load_identity("builder"), t), [
            "Read", "Glob", "Grep", "Edit(a/x.py)", "Edit(a/y.py)",
            "Write(a/x.py)", "Write(a/y.py)", "Bash(python3 -m unittest spec.test_x:*)"])

    def test_no_owned_path_drops_the_rule(self) -> None:
        judge = identities.load_identity("judge")
        self.assertEqual(identities.allowed_for(judge, ticket()), ["Read", "Glob", "Grep"])
        builder = identities.load_identity("builder")
        got = identities.allowed_for(builder, ticket(owns=[]))
        self.assertEqual(got, ["Read", "Glob", "Grep", "Bash(python3 -m unittest spec.test_slug:*)"])

    def test_braces_are_not_formatted(self) -> None:
        got = identities.allowed_for(identities.load_identity("builder"),
                                     ticket(owns=["a{b}.py"], test="t {x}"))
        self.assertIn("Edit(a{b}.py)", got)
        self.assertIn("Bash(t {x}:*)", got)


class RenderTests(unittest.TestCase):
    HEAD = ("Working directory: /work/repo\nTicket slugify: Make slugify\n\n"
            "Write the slug rules.\n\nOwned paths: textkit/slug.py\n"
            "Test: python3 -m unittest spec.test_slug\nSize limit: 60 changed lines\n")

    def test_build(self) -> None:
        self.assertEqual(identities.render("build", ticket(), CWD), self.HEAD)

    def test_retry(self) -> None:
        t = ticket(last_failure=["test: `x` exited 1", "FAIL: test_a"])
        self.assertEqual(identities.render("build", t, CWD),
                         self.HEAD + "\nThe last attempt failed the gate:\ntest: `x` exited 1\nFAIL: test_a\n")

    def test_judge(self) -> None:
        t = ticket(gate_failures=2, last_failure=["size: 90 changed lines > 60"], owns=["a.py", "b.py"])
        head = self.HEAD.replace("Owned paths: textkit/slug.py", "Owned paths: a.py, b.py")
        self.assertEqual(identities.render("judge", t, CWD),
                         head + "\nGate failures: 2. The last gate output:\nsize: 90 changed lines > 60\n")

    def test_unknown_kind(self) -> None:
        with self.assertRaises(IdentityError):
            identities.render("gate", ticket(), CWD)

    def test_render_trim(self) -> None:
        t = ticket(state="trim", last_failure=["size: 439 changed lines > 400"])
        self.assertEqual(identities.render("trim", t, CWD),
                         self.HEAD + "The last attempt passed its test but is too big:\n"
                         "size: 439 changed lines > 400\n"
                         "Its files are already in the working tree. Make the change smaller without "
                         "changing what it does, then run the test again.\n")

    def test_render_judge_repair_and_rejection(self) -> None:
        plain = identities.render("judge", ticket(), CWD)
        self.assertNotIn("repair ticket", plain)
        self.assertNotIn("verdict rejected", plain)
        line = "This is a repair ticket: only sharpen or drop it.\n"
        for over in ({"repair_for": "slug"}, {"repairs": ["a.test > b"]}):
            self.assertEqual(identities.render("judge", ticket(**over), CWD), plain + "\n" + line)
        got = identities.render("judge", ticket(note="verdict rejected: file is owned"), CWD)
        self.assertEqual(got, plain + "\nverdict rejected: file is owned\n")
        self.assertEqual(identities.render("judge", ticket(note="some other note"), CWD), plain)
        both = identities.render("judge", ticket(repair_for="x", note="verdict rejected: r"), CWD)
        self.assertTrue(both.endswith(line + "\nverdict rejected: r\n"))


class RequestTests(unittest.TestCase):
    def test_build_request(self) -> None:
        builder = identities.load_identity("builder")
        req = identities.request(builder, ticket(tier=1), "build", "claude", CWD)
        self.assertEqual(req.model, "sonnet")
        self.assertEqual(req.budget_usd, 1.0)
        self.assertEqual(req.system_prompt, builder.prompt)
        self.assertEqual(req.system_mode, "replace")
        self.assertEqual(req.tools, builder.tools)
        self.assertIn("Edit(textkit/slug.py)", req.allowed)
        self.assertTrue(req.prompt.startswith("Working directory: /work/repo\n"))
        self.assertEqual(req.prompt, identities.render("build", ticket(tier=1), CWD))
        req.tools.append("X")  # a copy: the identity is not changed
        self.assertNotIn("X", builder.tools)

    def test_budget_override_and_judge(self) -> None:
        judge = identities.load_identity("judge")
        req = identities.request(judge, ticket(tier=2, gate_failures=2), "judge", "claude", CWD, 0.25)
        self.assertEqual((req.model, req.budget_usd, req.tools), ("opus", 0.25, ["Read", "Glob", "Grep"]))
        self.assertTrue(req.prompt.endswith("Gate failures: 2. The last gate output:\n\n"))
        with self.assertRaises(IdentityError):
            identities.request(judge, ticket(), "judge", "codex", CWD)


class DeniedTests(unittest.TestCase):
    def test_optional_denied_loads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "x.md").write_text(LoadTests.GOOD)
            self.assertEqual(identities.load_identity("x", Path(tmp)).denied, [])
            (Path(tmp) / "x.md").write_text(LoadTests.GOOD.replace('"tools": []', '"denied": ["Bash(rm:*)"], "tools": []'))
            self.assertEqual(identities.load_identity("x", Path(tmp)).denied, ["Bash(rm:*)"])

    def test_non_list_denied_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ('"Bash"', '[1]'):
                (Path(tmp) / "x.md").write_text(LoadTests.GOOD.replace('"tools": []', f'"denied": {bad}, "tools": []'))
                with self.assertRaises(IdentityError):
                    identities.load_identity("x", Path(tmp))

    def test_place_rules(self) -> None:
        places = {"scenarios": Path("/abs/x")}
        self.assertEqual(identities.place_rules(["Read({scenarios}/**)", "Read({repo}/docs/**)", "Read"], places),
                         ["Read(//abs/x/**)", "Read"])
        both = {"repo": Path("/r"), "scenarios": Path("/s")}
        self.assertEqual(identities.place_rules(["Read({repo}/docs/**)"], both), ["Read(//r/docs/**)"])

    def test_denied_for_builder(self) -> None:
        builder = identities.load_identity("builder")
        self.assertNotIn("Read({scenarios}/**)", identities.denied_for(builder))
        self.assertIn("Read(//abs/x/**)", identities.denied_for(builder, {"scenarios": Path("/abs/x")}))
        self.assertIn("Bash(curl:*)", identities.denied_for(builder))
        req = identities.request(builder, ticket(), "build", "claude", CWD, places={"scenarios": Path("/abs/x")})
        self.assertIn("Read(//abs/x/**)", req.denied)


class SessionTests(unittest.TestCase):
    def test_session_request(self) -> None:
        scen = identities.load_identity("scenario-writer")
        places = {"repo": Path("/r"), "scenarios": Path("/s")}
        req = identities.session_request(scen, "go", "claude", places=places)
        self.assertEqual((req.prompt, req.model, req.budget_usd), ("go", "sonnet", 1.0))
        self.assertEqual(req.allowed, ["Read(//r/docs/**)", "Read(//s/**)", "Edit(//s/**)", "Write(//s/**)"])
        planner = identities.load_identity("planner")
        req = identities.session_request(planner, "p", "claude", places={"scenarios": Path("/s")})
        self.assertEqual(req.denied, ["Read(//s/**)", "Edit(//s/**)", "Write(//s/**)"])
        self.assertEqual(req.model, "opus")

    def test_ticket_rule_raises(self) -> None:
        with self.assertRaises(IdentityError):
            identities.session_request(identities.load_identity("builder"), "p", "claude")

    def test_render_with_docs(self) -> None:
        text = identities.render("build", ticket(), CWD, ["/r/docs/spec.md", "/r/docs/architecture.md"])
        self.assertIn("Size limit: 60 changed lines\nRead first: /r/docs/spec.md, /r/docs/architecture.md\n", text)
        self.assertEqual(identities.render("build", ticket(), CWD, []), identities.render("build", ticket(), CWD))
        self.assertIn("Read first: /d\n", identities.render("judge", ticket(), CWD, ["/d"]))


class ShippedRolesTests(unittest.TestCase):
    def test_all_five_load(self) -> None:
        for role in ("builder", "judge", "planner", "scenario-writer", "verifier"):
            ident = identities.load_identity(role)
            self.assertLessEqual(len(ident.prompt.splitlines()), 25, role)
        self.assertIn("```json tickets", identities.load_identity("planner").prompt)
        self.assertIn("```json tickets", identities.load_identity("verifier").prompt)
        writer = identities.load_identity("scenario-writer").prompt
        self.assertIn("SCENARIO:", writer)
        self.assertIn("scenarios.json", writer)
        self.assertEqual(identities.load_identity("judge").denied, ["Read({scenarios}/**)"])


if __name__ == "__main__":
    unittest.main()
