#!/usr/bin/env python3
"""Prove check_plugins.py fails: break a small plugin one way at a time and expect a problem.

The first four breakages are ones `claude plugin validate` passes without --strict, or even with
it. A gate that cannot fail protects nothing, so validate.sh runs these tests on every run.
"""
from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_plugins  # noqa: E402

PLUGIN = {
    ".claude-plugin/plugin.json": '{"name": "demo", "version": "0.1.0"}\n',
    "skills/tool/SKILL.md": (
        "---\nname: tool\ndescription: Do the thing. Use when asked to do it.\neffort: medium\n---\n\n"
        "Run `python3 <skill-dir>/scripts/tool.py`; read references/guide.md first.\n"
        "The user's own repo may hold `docs/scripts/build.sh`; that is not ours.\n"
    ),
    "skills/tool/scripts/tool.py": "print('ok')\n",
    "skills/tool/references/guide.md": "Steps for `scripts/tool.py`.\n",
    "skills/user/SKILL.md": (
        "---\nname: user\ndescription: \"Use the tool: a quoted value may hold a colon.\"\n---\n\n"
        "Call `<tool-skill-dir>/scripts/tool.py`. Gates live in `scripts/test.sh` of the user's repo.\n"
    ),
    "agents/demo-agent.md": (
        "---\nname: demo-agent\ndescription: \"demo agent: runs the tool\"\nmodel: sonnet\n"
        "effort: high\nmaxTurns: 20\n---\n\nRun `<tool-skill-dir>/scripts/tool.py`.\n"
    ),
    "hooks/hooks.json": '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", '
    '"command": "python3 ${CLAUDE_PLUGIN_ROOT}/skills/tool/scripts/tool.py"}]}]}}\n',
}


class CheckPluginsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.plugin = self.root / "plugins" / "demo"
        for rel, text in PLUGIN.items():
            path = self.plugin / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_check(self) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = check_plugins.main(["check_plugins.py", str(self.root)])
        return code, out.getvalue()

    def edit(self, rel: str, old: str, new: str) -> None:
        path = self.plugin / rel
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text, f"test setup: {old!r} not in {rel}")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def assertFails(self, expected: str) -> None:
        code, out = self.run_check()
        self.assertEqual(code, 1, f"check passed; expected a problem containing {expected!r}")
        self.assertIn(expected, out)

    def test_clean_plugin_passes(self) -> None:
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        # Six references resolve; the two paths in the user's repo are not counted.
        self.assertIn("OK, 1 plugins, 2 skills, 1 agents, 6 bundled-file references", out)

    def test_skill_without_frontmatter(self) -> None:
        self.edit("skills/tool/SKILL.md", "---\nname: tool\ndescription: Do the thing. Use when asked to do it.\n"
                  "effort: medium\n---\n", "")
        self.assertFails("skills/tool/SKILL.md:1: no frontmatter")

    def test_agent_without_frontmatter(self) -> None:
        self.edit("agents/demo-agent.md", "maxTurns: 20\n---\n", "maxTurns: 20\n")
        self.assertFails("frontmatter is never closed")

    def test_duplicate_key_and_unclosed_list(self) -> None:
        self.edit("skills/tool/SKILL.md", "name: tool\n", "name: tool\ndescription: [unclosed\n")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("unquoted value starts with `[`", out)
        self.assertIn("duplicate key `description`", out)

    def test_missing_bundled_script(self) -> None:
        (self.plugin / "skills/tool/scripts/tool.py").unlink()
        self.assertFails("`<skill-dir>/scripts/tool.py` names plugins/demo/skills/tool/scripts/tool.py, which does not exist")

    def test_missing_reference_named_bare(self) -> None:
        (self.plugin / "skills/tool/references/guide.md").rename(self.plugin / "skills/tool/references/other.md")
        self.assertFails("`references/guide.md` names")

    def test_unknown_named_skill(self) -> None:
        self.edit("agents/demo-agent.md", "<tool-skill-dir>", "<tools-skill-dir>")
        self.assertFails("the plugin has no skill `tools`")

    def test_skill_dir_in_an_agent(self) -> None:
        self.edit("agents/demo-agent.md", "<tool-skill-dir>", "<skill-dir>")
        self.assertFails("`<skill-dir>` means nothing outside a skill")

    def test_path_outside_the_plugin(self) -> None:
        self.edit("skills/tool/SKILL.md", "<skill-dir>/scripts/tool.py", "<skill-dir>/../../../../scripts/validate.sh")
        self.assertFails("points outside the plugin")

    def test_missing_hook_script(self) -> None:
        self.edit("hooks/hooks.json", "skills/tool/scripts/tool.py", "scripts/hook.py")
        self.assertFails("hooks/hooks.json:1: `${CLAUDE_PLUGIN_ROOT}/scripts/hook.py`")

    def test_unquoted_colon(self) -> None:
        self.edit("skills/user/SKILL.md", '"Use the tool: a quoted value may hold a colon."', "Use the tool: unquoted.")
        self.assertFails("contains `: `, which YAML rejects")

    def test_unquoted_comment_cuts_the_value(self) -> None:
        self.edit("skills/user/SKILL.md", '"Use the tool: a quoted value may hold a colon."', "Use it for issue #12")
        self.assertFails("where YAML cuts it as a comment")

    def test_unknown_model_and_effort(self) -> None:
        self.edit("agents/demo-agent.md", "model: sonnet\neffort: high", "model: sonet\neffort: extreme")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("`model: sonet` is not one of", out)
        self.assertIn("`effort: extreme` is not one of", out)

    def test_name_does_not_match(self) -> None:
        self.edit("skills/tool/SKILL.md", "name: tool", "name: tools")
        self.edit("agents/demo-agent.md", "name: demo-agent", "name: demo")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("does not match its folder `tool`", out)
        self.assertIn("does not match the file name `demo-agent`", out)

    def test_missing_description(self) -> None:
        self.edit("skills/tool/SKILL.md", "description: Do the thing. Use when asked to do it.\n", "")
        self.assertFails("missing or empty `description`")


if __name__ == "__main__":
    unittest.main()
