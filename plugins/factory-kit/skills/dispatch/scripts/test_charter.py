"""Tests for charter.py and init_product.py. Run: python3 -I <this file>"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import charter  # noqa: E402
import init_product  # noqa: E402

SCRIPT = HERE / "init_product.py"


def make_text(block: dict | None = None, skip: str = "", blocks: int = 1) -> str:
    data = {"version": 1, "slug": "tally", "stack": ["python"],
            "milestones": ["Counts the words of a file", "Counts lines with --lines"]}
    data.update(block or {})
    parts = [f"# tally\n"]
    for h in charter.HEADINGS:
        if h != skip:
            parts.append(f"## {h}\ntext\n")
    parts.append(("```json charter\n" + json.dumps(data) + "\n```\n") * blocks)
    return "\n".join(parts)


class ParseTests(unittest.TestCase):
    def test_valid(self):
        c = charter.parse_charter(make_text())
        self.assertEqual(c.slug, "tally")
        self.assertEqual(c.stack, ["python"])
        self.assertEqual([m[0] for m in c.milestones], ["m1", "m2"])
        self.assertEqual(c.milestones[0][1], "Counts the words of a file")

    def assert_bad(self, text: str, fragment: str):
        with self.assertRaises(charter.CharterError) as ctx:
            charter.parse_charter(text)
        self.assertIn(fragment, str(ctx.exception))

    def test_errors(self):
        self.assert_bad(make_text(skip="Kill criteria"), "Kill criteria")
        self.assert_bad(make_text(blocks=0), "no ```json charter")
        self.assert_bad(make_text(blocks=2), "more than one")
        self.assert_bad(make_text({"slug": "Bad Slug"}), "slug")
        self.assert_bad(make_text({"stack": ["ruby"]}), "unknown stack")
        self.assert_bad(make_text({"stack": []}), "stack")
        self.assert_bad(make_text({"stack": ["react"]}), "requires 'node'")
        self.assert_bad(make_text({"stack": ["aws-cdk"]}), "requires 'node'")
        self.assert_bad(make_text({"stack": ["web"]}), "requires 'node'")
        self.assert_bad(make_text({"milestones": []}), "1 to 8")
        self.assert_bad(make_text({"milestones": [f"o{i}" for i in range(9)]}), "1 to 8")
        self.assert_bad(make_text({"milestones": ["two\nlines"]}), "one line")
        self.assert_bad(make_text({"milestones": ["x" * 201]}), "200")

    def test_node_stack_ok(self):
        c = charter.parse_charter(make_text({"stack": ["node", "react", "web"]}))
        self.assertEqual(c.stack, ["node", "react", "web"])

    def test_load_charter(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.assertIsNone(charter.load_charter(repo))
            (repo / "docs").mkdir()
            (repo / charter.CHARTER_PATH).write_text(make_text())
            self.assertEqual(charter.load_charter(repo).slug, "tally")


class RunCommandTests(unittest.TestCase):
    def test_paths_with_spaces_are_quoted(self):
        import shlex
        dest = Path("/tmp/my product").resolve()
        cmd = init_product.run_command(dest, "tally")
        self.assertIn(f"'{dest}'", cmd)
        self.assertIn(str(dest), shlex.split(cmd))


class InitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.file = self.root / "charter.md"
        self.file.write_text(make_text())

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True)

    def test_check(self):
        proc = self.cli("check", str(self.file))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "charter ok: tally, 2 milestones")
        self.file.write_text(make_text(skip="Goal"))
        proc = self.cli("check", str(self.file))
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(proc.stderr.startswith("factory: "))

    def test_init(self):
        dest = self.root / "prod"
        proc = self.cli("init", str(self.file), str(dest))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], f"product repo: {dest}")
        self.assertEqual(lines[1], f"scenarios dir: {self.root}/prod.scenarios")
        self.assertTrue(lines[2].startswith("run: python3 -I ") and "--slug tally --max-steps 300" in lines[2])
        self.assertEqual(lines[2][5:], init_product.run_command(dest, "tally"))
        log = subprocess.run(["git", "log", "--format=%B"], cwd=dest, capture_output=True, text=True).stdout
        self.assertEqual(len(subprocess.run(["git", "rev-list", "--all"], cwd=dest,
                                            capture_output=True, text=True).stdout.split()), 1)
        self.assertIn("charter: tally", log)
        self.assertIn("Factory-Charter: tally", log)
        self.assertEqual((dest / ".gitignore").read_text(), init_product.GITIGNORE)
        self.assertEqual((dest / "docs" / "charter.md").read_text(), self.file.read_text())
        self.assertTrue((dest / "README.md").read_text().startswith("# tally"))

    def test_empty_existing_dest_ok(self):
        dest = self.root / "empty"
        dest.mkdir()
        self.assertEqual(init_product.init_product(self.file, dest).slug, "tally")

    def test_refuses_non_empty(self):
        dest = self.root / "full"
        dest.mkdir()
        (dest / "x").write_text("x")
        proc = self.cli("init", str(self.file), str(dest))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("not empty", proc.stderr)

    def test_refuses_inside_git_repo(self):
        outer = self.root / "outer"
        outer.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=outer, check=True)
        proc = self.cli("init", str(self.file), str(outer / "inner"))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("git work tree", proc.stderr)
        self.assertFalse((outer / "inner").exists())

    def test_refuses_inside_factory_repo(self):
        with self.assertRaises(charter.CharterError):
            init_product.init_product(self.file, HERE / "_never_created_product")
        self.assertFalse((HERE / "_never_created_product").exists())


if __name__ == "__main__":
    unittest.main()
