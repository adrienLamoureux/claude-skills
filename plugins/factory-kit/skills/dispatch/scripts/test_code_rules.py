"""Unit tests for code_rules.py and code_policy.py."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import code_rules

LAYERS = {"version": 1, "atomic": "web/src/components", "layers": [
    {"name": "routes", "paths": ["app/routes/**"]},
    {"name": "services", "paths": ["app/services/**"], "forbid": ["http", "react"]},
]}

COLUMNS = ("changed_code_files total_code_lines max_complexity functions_over_10 duplicates violations warnings "
           "exceptions magic_numbers env_reads outside_urls same_constants").split()


def func(name: str, lines: int = 3, params: str = "", branches: int = 0) -> str:
    """A Python function of exactly `lines` lines, complexity `branches` + 1."""
    body = [f"    if {name}_{at}:\n        pass" for at in range(branches)]
    body += [f"    {name}_v{at} = {at % 9}" for at in range(lines - 1 - 2 * branches)]
    return "\n".join([f"def {name}({params}):", *body]) + "\n"


def judge(old: dict, new: dict, policy: object = None, allowed: tuple = ()) -> code_rules.Report:
    return code_rules.check(old, new, code_rules.load_policy(json.dumps(policy) if policy else None), allowed)


def keys(findings: tuple) -> list:
    return sorted(finding.key for finding in findings)


def blocked(old: dict, new: dict, policy: object = None) -> list:
    return keys(judge(old, new, policy).blocking)


class FunctionTests(unittest.TestCase):
    def test_new_blocks_old_passes_worse_blocks(self) -> None:
        long = {"a.py": func("long", 60)}
        self.assertEqual(blocked({}, long), ["function-length:a.py:long"])
        self.assertEqual(blocked(long, {"a.py": long["a.py"] + "X = 1\n"}), [])
        found = judge(long, {"a.py": func("long", 61)}).blocking[0]
        self.assertEqual((found.value, found.limit, found.was, found.line), (61, 50, 60, 1))
        self.assertEqual(found.text(), "function-length:a.py:long (line 1): 61, limit 50, was 60")
        self.assertEqual(found.as_dict()["level"], "block")

    def test_moved_and_renamed_class_is_old(self) -> None:
        long = func("long", 60)
        self.assertEqual(blocked({"a.py": long, "b.py": ""}, {"a.py": "", "b.py": long}), [])
        inside = "class {}:\n" + "".join(f"    {line}\n" for line in long.splitlines())
        self.assertEqual(blocked({"a.py": inside.format("Old")}, {"a.py": inside.format("New")}), [])
        self.assertEqual(blocked({"a.py": long}, {"a.py": long, "b.py": long.replace("long_v", "other_v")}),
                         ["function-length:b.py:long"])

    def test_arrow_and_dunder_move_only_by_whole_name(self) -> None:
        def klass(name: str) -> str:
            return f"class {name}:\n" + "".join(f"    {line}\n" for line in func("__init__", 60).splitlines())

        def outer(name: str) -> str:
            return f"function {name}() {{\n  run(() => {{\n" + "    go();\n" * 60 + "  });\n}\n"

        self.assertEqual(blocked({"a.py": klass("A")}, {"b.py": klass("A")}), [])
        self.assertEqual(blocked({"a.py": klass("A")}, {"b.py": klass("B")}), ["function-length:b.py:B.__init__"])
        self.assertIn("function-length:b.ts:two.<arrow>", blocked({"a.ts": outer("one")}, {"b.ts": outer("two")}))

    def test_two_of_one_name_longest_with_longest(self) -> None:
        def arrows(*sizes: int) -> str:
            return "".join("run(() => {\n" + "  go();\n" * size + "});\n" for size in sizes)

        old = {"a.ts": arrows(20, 70)}
        self.assertEqual(blocked(old, {"a.ts": arrows(70, 20)}), [])
        self.assertEqual(blocked(old, {"a.ts": arrows(72, 20)}), ["function-length:a.ts:<arrow>"])

    def test_limits_by_kind(self) -> None:
        params = "a, b, c, d, e, f, g, h"
        source = func("wide", 3, params) + func("tangled", 25, "", 11)
        self.assertEqual(blocked({}, {"a.py": source}), ["complexity:a.py:tangled", "params:a.py:wide"])
        self.assertEqual(blocked({}, {"tests/test_a.py": func("test_wide", 79, params)}), [])
        view = "export function View() {\n" + "  go();\n" * 90 + "}\n"
        self.assertEqual(blocked({}, {"View.tsx": view}), [])
        self.assertEqual(blocked({}, {"View.tsx": view}, {"version": 1, "limits": {"ui_function": 60}}),
                         ["function-length:View.tsx:View"])

    def test_complexity_by_language(self) -> None:
        def script(score: int, tag: str = "a") -> str:  # lines no other file holds, or they would be copies
            return "function pick() {\n" + "".join(f"  if ({tag}{at}) {{ go(); }}\n" for at in range(score - 1)) + "}\n"

        self.assertEqual(blocked({}, {"a.py": func("f", 25, "", 9), "a.ts": script(15), "B.tsx": script(15, "b")}), [])
        for path in ("a.py", "a.ts", "B.tsx", "a.test.ts"):
            source = func("pick", 25, "", 10) if path == "a.py" else script(16)
            self.assertEqual(blocked({}, {path: source}), [f"complexity:{path}:pick"])
        self.assertEqual(blocked({}, {"a.ts": script(16)}, {"version": 1, "limits": {"script_complexity": 16}}), [])


class TreeRuleTests(unittest.TestCase):
    def test_file_length(self) -> None:
        def sized(lines: int) -> dict:
            return {"a.py": "#\n" * lines}

        self.assertEqual(blocked(sized(499), sized(501)), ["file-length:a.py:file"])
        self.assertEqual(blocked(sized(600), sized(599)), [])
        self.assertEqual(blocked(sized(600), {"sub/a.py": sized(600)["a.py"]}), [])
        self.assertEqual(blocked(sized(600), {"sub/a.py": "#\n" * 590}), [])
        self.assertEqual(blocked(sized(600), {"sub/b.py": "#\n" * 590}), ["file-length:sub/b.py:file"])

    def test_copied_blocks(self) -> None:
        block = "".join(f"total_{at} = compute_something(first, second)\n" for at in range(8))
        found = judge({"a.py": block}, {"a.py": block, "b.py": "import os\n" + block}).blocking
        self.assertEqual([(f.key, f.line, f.value) for f in found], [("copied-block:b.py:a.py", 2, 8)])
        self.assertEqual(blocked({"z.py": block}, {"b.py": block, "z.py": block}), ["copied-block:b.py:z.py"])  # new
        both = {"a.py": block, "b.py": block}
        self.assertEqual(blocked(both, {"a.py": block + "X = 1\n", "b.py": block}), [])
        self.assertEqual(blocked(both, {"a.py": block, "c.py": block}), [])
        self.assertEqual(blocked({}, {"a.py": block + block}), ["copied-block:a.py:a.py"])
        declared = {"version": 1, "copies": [["a.py", "b.py"]]}
        self.assertEqual(blocked(both, both, declared), [])
        self.assertIn("copied-block:b.py:a.py", blocked({"a.py": block}, {**both, "b.py": block + "Y = 2\n"}, declared))
        for old, new in (("a.py", "test_b.py"), ("test_a.py", "b.py")):  # either of the two is a test
            report = judge({old: block}, {old: block, new: block})
            self.assertEqual((keys(report.warnings), report.ok), ([f"copied-block:{new}:{old}"], True))
            self.assertEqual(report.metrics["duplicates"], 1)  # a warned copy is still a duplicate
        old = {"a_test.py": block, "z.py": block}  # the product original counts, not the test that sorts first
        self.assertEqual(blocked(old, {**old, "n.py": block}), ["copied-block:n.py:z.py"])

    def test_import_cycles(self) -> None:
        old = {"app/a.py": "from app import b\n", "app/b.py": "import app.a\n", "app/c.py": ""}
        self.assertEqual(blocked(old, {**old, "app/c.py": "X = 1\n"}), [])
        new = {**old, "app/c.py": "from . import d\n", "app/d.py": "if TYPE_CHECKING:\n    from .c import X\n"}
        self.assertEqual(blocked(old, new), ["import-cycle:app/c.py:c.py+d.py"])
        web = {"web/src/a.ts": "import { b } from '@/lib';\n", "web/src/lib/index.ts": "export * from '../a';\n"}
        self.assertEqual(blocked({}, web), ["import-cycle:web/src/a.ts:a.ts+index.ts"])

    def test_js_suffix_finds_the_typescript_file(self) -> None:
        for suffix in (".ts", ".tsx"):
            new = {"web/a.ts": "import { b } from './b.js';\n", f"web/b{suffix}": "export * from './a.js';\n"}
            self.assertEqual(blocked({}, new), [f"import-cycle:web/a.ts:a.ts+b{suffix}"])

    def test_counts_only_what_rose(self) -> None:
        def reads(times: int) -> str:
            return "import os\n\ndef run():\n" + "    os.getenv('A')\n" * times

        report = judge({"a.py": reads(5)}, {"b.py": reads(3), "c.py": reads(3)})
        self.assertEqual([(f.path, f.value, f.was) for f in report.warnings], [("b.py", 3, 0), ("c.py", 3, 0)])
        self.assertEqual(report.metrics["env_reads"], 1)
        self.assertEqual(sorted(report.warnings[0].as_dict()),
                         ["key", "level", "limit", "line", "path", "rule", "subject", "text", "value", "was"])

    def test_layers_and_atomic(self) -> None:
        new = {
            "app/routes/r.py": "from app.services import s\n",
            "app/services/s.py": "from app.routes.r import handler\nimport http.client\n",
            "web/src/components/atoms/A.tsx": "import B from '../pages/B';\nimport React from 'react';\n",
            "web/src/components/pages/B.tsx": "import A from '../atoms/A';\n",
            "web/src/components/Loose.tsx": "",
        }
        found = blocked(new, new, LAYERS) + blocked({}, new, LAYERS)
        self.assertEqual([key for key in found if key.startswith("layer:")], [
            "layer:app/services/s.py:app/routes/r.py", "layer:app/services/s.py:http.client",
            "layer:web/src/components/Loose.tsx:folder",
            "layer:web/src/components/atoms/A.tsx:web/src/components/pages/B.tsx",
        ])

    def test_counted_rules_and_warnings(self) -> None:
        uses = "import os\n\ndef run(x):\n    return x._secret, os.getenv('A'), 42\n"
        found = judge({}, {"a.py": uses})
        self.assertEqual(keys(found.blocking), ["private-name:a.py:_secret"])
        self.assertEqual(keys(found.warnings), ["env-read:a.py:getenv", "magic-number:a.py:42"])
        self.assertEqual(judge({"a.py": uses}, {"b.py": uses}).blocking, ())
        self.assertEqual(judge({"a.py": uses}, {"b.py": uses}).warnings, ())
        warned = judge({}, {"config.py": "import os\nA = os.getenv('A')\n", "b.py": "LIMIT = 30\n",
                            "c.py": "LIMIT = 30\n"})
        self.assertEqual(keys(warned.warnings), ["same-constant:b.py:LIMIT"])
        self.assertEqual((warned.ok, warned.metrics["same_constants"]), (True, 1))

    def test_unreadable_secret_and_policy(self) -> None:
        secret = "def broken(:\n    k = '" + "AKIA" + "0" * 16 + "'\n"
        self.assertEqual(blocked({}, {"a.py": secret}), ["secret:a.py:aws-key", "unreadable:a.py:file"])
        self.assertEqual(blocked({"a.py": "def broken(:\n"}, {"a.py": secret}), ["secret:a.py:aws-key"])
        old, new = {".quality.json": '{"version": 1}'}, {".quality.json": '{"version": 1, "limits": {"file": 900}}'}
        self.assertEqual(blocked(old, new), ["policy:.quality.json:file"])
        self.assertFalse(judge(old, new, allowed=({"key": "policy:.quality.json:file", "value": 9},)).ok)


    def test_moved_uses_and_old_constants_are_free(self) -> None:
        use = "def run(x):\n    return x._secret\n"
        old = {"a.py": use, "b.py": "B = 1\n"}
        self.assertEqual(blocked(old, {"a.py": "", "b.py": "B = 1\n" + use}), [])
        pair = {"b.py": "LIMIT = 30\n", "c.py": "LIMIT = 30\n"}
        self.assertEqual(judge(pair, {**pair, "b.py": "LIMIT = 30\nX = 'y'\n"}).warnings, ())

    def test_unreadable_names_its_line(self) -> None:
        for path, text in (("a.ts", "const x = 1;\nfunction f() {\n"), ("a.py", "x = 1\ndef f(:\n")):
            found = judge({}, {path: text}).blocking[0]
            self.assertEqual((found.key, found.line), (f"unreadable:{path}:file", 2))
        two_lines = judge({}, {"a.py": "def f(x):\n    if x:\n    pass\n"}).blocking[0]
        self.assertEqual(two_lines.line, 3)  # Python names the `if` on line 2 first, then where it failed

    def test_a_file_that_became_readable_has_no_new_functions(self) -> None:
        broken, fixed = func("long", 60) + "def bad(:\n", func("long", 60) + "def bad():\n    pass\n"
        self.assertEqual(blocked({"a.py": broken}, {"a.py": fixed}), [])
        self.assertEqual(blocked({"a.py": broken}, {"sub/a.py": fixed}), [])  # renamed


class SecretTests(unittest.TestCase):
    ONE, TWO = ("AKIA" + letter * 16 for letter in "QZ")

    @staticmethod
    def holds(*values: str) -> str:
        return "".join(f"K{at} = '{value}'\n" for at, value in enumerate(values))

    def test_a_new_secret_blocks_though_an_old_one_left(self) -> None:
        old = {"a.py": self.holds(self.ONE), "b.py": "B = 1\n"}
        found = judge(old, {**old, "a.py": self.holds(self.TWO)}).blocking
        self.assertEqual([(f.key, f.line, f.value, f.was) for f in found], [("secret:a.py:aws-key", 1, 1, 1)])
        shown = json.dumps([f.as_dict() for f in found])
        for value in (self.ONE, self.TWO):
            self.assertNotIn(value, shown + repr(found))
            self.assertNotIn(hashlib.sha256(value.encode()).hexdigest(), shown)
        self.assertEqual(blocked(old, {**old, "b.py": self.holds(self.ONE)}), ["secret:b.py:aws-key"])  # a copy
        both = judge({}, {"a.py": self.holds(self.ONE, self.TWO)}).blocking
        self.assertEqual([(f.value, f.new_uses) for f in both], [(2, 2)])

    def test_a_moved_secret_is_free(self) -> None:
        old = {"a.py": self.holds(self.ONE), "b.py": "B = 1\n"}
        self.assertEqual(blocked(old, {**old, "a.py": "X = 1\n" + self.holds(self.ONE)}), [])
        self.assertEqual(blocked(old, {"a.py": "", "b.py": "B = 1\n" + self.holds(self.ONE)}), [])
        self.assertEqual(blocked(old, {"b.py": "B = 1\n", "c.py": self.holds(self.ONE)}), [])

    def test_private_keys_differ_by_their_body(self) -> None:
        def pem(letter: str) -> str:
            head, tail = ("-----" + word + " PRIVATE KEY-----" for word in ("BEGIN", "END"))
            return f"KEY = '''\n{head}\n{letter * 64}\n{tail}\n'''\n"

        old = {"a.py": pem("Q")}
        self.assertEqual(blocked(old, {"a.py": pem("Z")}), ["secret:a.py:private-key"])
        self.assertEqual(blocked(old, {"b.py": "if X:\n    " + pem("Q").replace("\n", "\n    ")}), [])
        header = "MARK = '-----BEGIN " + "PRIVATE KEY'\n"  # no key follows: editing the code below is free
        self.assertEqual(blocked({"a.py": header + "A = 'a'\n"}, {"a.py": header + "A = 'b'\n"}), [])


    def test_private_keys_without_their_end_line(self) -> None:
        head = "-----BEGIN " + "PRIVATE KEY-----"

        def lines(letter: str, after: str = "a") -> dict:
            return {"a.py": f"KEY = '''\n{head}\n{letter * 64}\n{letter * 64}\n'''\nA = '{after}'\n"}

        def escaped(letter: str) -> dict:
            return {"a.py": f"KEY = '{head}\\n{letter * 64}'\n"}

        for key in (lines, escaped):
            self.assertEqual(blocked(key("Q"), key("Z")), ["secret:a.py:private-key"])
        self.assertEqual(blocked(lines("Q"), lines("Q", after="b")), [])


class PolicyTests(unittest.TestCase):
    def test_exception_holds_up_to_its_value(self) -> None:
        def run_with(params: int) -> dict:
            return {"a.py": func("run", 3, ", ".join(f"p{at}" for at in range(params)))}

        allow = ({"key": "params:a.py:run", "value": 12, "reason": "parser"},)
        held = judge({}, run_with(12), allowed=allow)
        self.assertEqual((held.ok, keys(held.allowed), held.metrics["exceptions"]), (True, [allow[0]["key"]], 1))
        self.assertFalse(judge({}, run_with(13), allowed=allow).ok)

    def test_bad_policy(self) -> None:
        bad = ("{", "[]", "{}", '{"version": 2}', '{"version": true}', '{"version": 1, "extra": 0}',
               '{"version": 1, "limits": {"lines": 1}}', '{"version": 1, "limits": {"file": 0}}',
               '{"version": 1, "config_modules": ["/etc/x"]}', '{"version": 1, "atomic": "a/../b"}',
               '{"version": 1, "layers": [{"name": "a"}]}', '{"version": 1, "copies": [["a.py"]]}',
               '{"version": 1, "config_modules": ["app/*.py"]}', '{"version": 1, "limits": {"ui_complexity": 15}}')
        for text in bad:
            with self.subTest(text), self.assertRaises(code_rules.RulesError):
                code_rules.load_policy(text)

    def test_prompt_lines(self) -> None:
        def order(layers: list) -> tuple:
            return code_rules.prompt_lines(code_rules.load_policy(json.dumps(dict(LAYERS, layers=layers))))

        plain, short = code_rules.prompt_lines(), "Import only downwards, in the `layers` order of `.quality.json`."
        self.assertEqual(plain[1], "Complexity at most 10 (TypeScript 15), parameters at most 7.")
        self.assertEqual(order(LAYERS["layers"]), plain + ("Import only downwards: routes, services; pages to atoms.",))
        for count in (0, 1, 2, 3, 4, 9):
            lines = order([{"name": f"l{at}", "paths": ["x/**"]} for at in range(count)])
            self.assertEqual(lines[-1] == short, count > 3)
            self.assertLessEqual(len(" ".join(lines).split()) - 27, 40)  # 27 words are said today


def run(*args: str) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = code_rules.main(list(args))
    return status, out.getvalue()


class RepoTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name).resolve()
        self.git("init", "-q")
        self.write({"a.py": "A = 1\n", ".gitignore": "skip.py\n", "dist/out.js": "x\n", "notes.md": "x\n"})
        (self.repo / "link.py").symlink_to("a.py")
        self.commit("-A")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def commit(self, what: str) -> None:
        self.git("add", what)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgSign=false", "commit", "-qm", "one")

    def write(self, files: dict) -> None:
        for name, text in files.items():
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text(text, encoding="utf-8")

    def test_trees_and_command_line(self) -> None:
        self.write({"new.py": func("long", 60), "skip.py": "x = 1\n", "lib.min.js": "x\n"})
        self.assertEqual(code_rules.tree_at(self.repo, "HEAD"), {"a.py": "A = 1\n"})
        self.assertEqual(sorted(code_rules.tree_on_disk(self.repo)), ["a.py", "new.py"])
        report = code_rules.check_repo(self.repo, "")
        self.assertEqual((keys(report.blocking), list(report.metrics)), (["function-length:new.py:long"], COLUMNS))
        status, text = run("check", str(self.repo))
        lines = ["BLOCK function-length:new.py:long (line 1): 60, limit 50, was 0", "1 blocking, 0 warnings"]
        self.assertEqual((status, text.splitlines()), (1, lines))
        report = json.loads(run("check", str(self.repo), "--json")[1])
        self.assertEqual((report["ok"], len(report["sha"]), report["metrics"]["changed_code_files"]), (False, 64, 1))
        counts = run("check", str(self.repo), "--counts")[1].splitlines()
        self.assertEqual((len(counts), counts[1]), (16, "function-length\tblock\t1\t0\t0"))
        self.assertEqual(run("check", str(self.repo), "--head", "HEAD")[0], 0)
        self.assertEqual(run("check", str(self.repo), "--all", "--head", "HEAD")[0], 0)
        self.assertEqual(run("check", str(self.repo), "--base", "nope")[0], 2)
        self.write({".quality.json": '{"version": 1, "extra": 1}'})
        self.commit(".quality.json")
        self.assertEqual(run("check", str(self.repo))[0], 2)
        limits = run("limits")[1]
        self.assertIn("complexity\t10\nscript_complexity\t15\n", limits)
        self.assertIn("warns_in_tests\tcopied-block", limits)
        self.assertEqual(run("--sha")[1].strip(), code_rules.checker_sha())


if __name__ == "__main__":
    unittest.main()
