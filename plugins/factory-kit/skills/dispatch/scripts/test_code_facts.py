"""Unit tests for code_facts.py."""
from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import code_facts

TSX = """import React from 'react';
import type { Only } from './types';
export type { Other } from './other';
import './side.css';
export { thing } from "@/lib/thing";
const lazy = () => import('./lazy');
const fs = require("fs");
export function App({ size = 30, items }: Props, ...rest) {
  const found = /[{]+'/.test(`a ${size > 1 ? `{ ${items} ` : ""} b`);
  const onKeyDown = async (event: Key): Promise<{ ok: boolean }> => {
    if (event.a && event.b) { return null; }
    return { ok: found };
  };
  return (
    <p onClick={(e) => { onKeyDown(e); }}>
      It's the user's list for {size} items? </p>
  );
}
export class Store {
  private cache: Map<string, number> = new Map()
  async save(key: string, { a, b }: Pair): Promise<void> {
    for (const k of key) { this.put(k).catch(noop); }
  }
  get size() { return 1; }
}
export const useThing = (a?: string) => { return a ?? "x"; };
const single = items.map(item => { return item?.id; });
"""


def facts(path: str, source: str) -> code_facts.Facts:
    return code_facts.read_facts(path, source)


def subjects(found: code_facts.Facts, rule: str) -> list:
    return sorted(spot.subject for spot in found.spots.get(rule, ()))


def table(found: code_facts.Facts) -> dict:
    return {f.name: (f.kind, f.params, f.complexity) for f in found.functions}


class ScriptTests(unittest.TestCase):
    def test_functions_and_imports(self) -> None:
        found = facts("web/App.tsx", TSX)
        self.assertEqual(found.unreadable, "")
        seen = table(found)
        self.assertEqual(seen["App"], ("ui", 1, 2))
        self.assertEqual(seen["App.onKeyDown"], ("function", 1, 3))
        self.assertEqual(seen["App.<arrow>"], ("function", 1, 1))
        self.assertEqual(seen["Store.save"], ("function", 2, 2))
        self.assertEqual(seen["Store.size"], ("function", 0, 1))
        self.assertEqual(seen["useThing"], ("ui", 1, 2))
        self.assertEqual(seen["<arrow>"], ("function", 1, 1))  # items.map(item => ...)
        app = next(f for f in found.functions if f.name == "App")
        self.assertEqual((app.line, app.lines), (8, 11))
        self.assertEqual([s.subject for s in found.imports],
                         ["react", "./side.css", "@/lib/thing", "./lazy", "fs"])

    def test_apostrophes_in_jsx_text_are_not_strings(self) -> None:
        text = "<p>Bob's {ok ? 1 : 2} isn't {name}'s {ok && 3} list's</p>"  # a "string" between two would hide code
        found = facts("web/C.tsx", "function C({ name, ok }) {\n  return " + text + ";\n}\n")
        self.assertEqual(table(found)["C"], ("ui", 1, 3))

    def test_suites_and_unbalanced(self) -> None:
        source = "describe(`a ${b.c}`, () => {\n  it('x', async () => { const port = 4321; });\n});\n"
        found = facts("web/a.test.ts", source)
        self.assertEqual([f.kind for f in found.functions], ["suite", "test"])
        self.assertNotIn("magic-number", found.spots)
        broken = facts("a.ts", "function f() {\n  if (a) {\n}\n")
        self.assertIn("line 1", broken.unreadable)
        self.assertEqual((broken.lines, broken.functions, broken.spots), (3, (), {}))

    def test_brackets_in_jsx_text_are_text(self) -> None:
        for text in ("<li>1) First</li>", "<p>Done :)</p>", "<p>Range [0, 1)</p>", "<p>{n} done :)</p>",
                     "<p>(see {n})</p>", "<p>:( <br /> {n} of {n}) <b>x</b> ]</p>"):
            found = facts("web/a.tsx", "function A({ n }) {\n  if (n) { go(); }\n  return " + text + ";\n}\n")
            self.assertEqual((found.unreadable, table(found).get("A")), ("", ("ui", 1, 2)), text)
        broken = facts("web/a.tsx", "const x = 1;\nfunction A() {\n  return <p>:)</p>;\n")
        self.assertIn("line 2", broken.unreadable)

    def test_a_tilde_path_in_page_text_is_no_regex(self) -> None:
        for text in ("<p>~/factory: {x ? 1 : 2}.</p>", "<div><span>~/a: {x && 1}.</span><p>:)</p></div>"):
            found = facts("web/a.tsx", "function A({ x }) {\n  return " + text + ";\n}\n")
            self.assertEqual((found.unreadable, table(found).get("A")), ("", ("ui", 1, 2)), text)

    def test_suites_with_options_and_tables(self) -> None:
        heads = ("describe('x', { timeout: 5000 }, ", "describe.skip('x', { timeout: 1 }, ",
                 "describe.only('x', { retry: 2, tags: ['a'] }, ", "describe.each([{ a: 1, b: 2 }])('x', ",
                 "describe.each([{ a: { b: 1 } }])('x', async ", "describe.each<Row>(rows)('x', ",
                 "describe.each([\n" + "  { name: 'a' },\n" * 40 + "])('x', ",
                 "describe.each`\n a | b\n ${1} | ${2}\n`('x', ")
        for head in heads:
            found = facts("web/x.test.ts", head + "() => {\n  it('y', () => {});\n});\n")
            self.assertEqual([f.kind for f in found.functions], ["suite", "test"], head)
        for other in ("it('x', { timeout: 1 }, () => {});\n", "describe.skipIf(() => {})('x', run);\n"):
            self.assertEqual([f.kind for f in facts("web/x.test.ts", other).functions], ["test"], other)

    def test_overload_signatures_are_not_functions(self) -> None:
        source = """export function a(x: string): void
export function a(x: number): Promise<void>
export function a(x: any):
  | Promise<void>
  | void {
  go(x)
}
declare function b(): void
interface Props { name: string }
class Store {
  find(id: string): User
  find(id: number): { user: User }
  find(id: any): import('./user').User {
    return id
  }
}
function c():
  new () => Store {
  return Store
}
"""
        found = facts("web/a.ts", source)
        self.assertEqual([(f.name, f.line, f.lines) for f in found.functions], [("a", 3, 5), ("Store.find", 13, 3), ("c", 17, 4)])

    def test_magic_numbers_and_other_spots(self) -> None:
        source = """export const LIMIT = 40;
const NAME = "a b" as const
function f(a, size = 77) {
  // eslint-disable-next-line
  // @ts-expect-error
  const quiet = [a[12], a?.[-13], 5, 60, 1000, 404, 0o755, 0xff, digest("hex").slice(0, 12)];
  const sized = [round(a, 14), group(15), token_hex(16), a.length < 9];
  const loud = [300, 512, 0.5, 45];
  function pad(width = 77) { return width; }
  fetch(`https://api.example.org/v1/${a}`, "http://localhost:8000/x", import.meta.env.X, process.env.Y);
  return <p>Top 25 results, 30 days, page 99</p>;
}
"""
        found = facts("web/a.tsx", source)
        self.assertEqual(subjects(found, "magic-number"), ["0.5", "300", "45", "512"])
        self.assertEqual(subjects(found, "silencer"), ["eslint-disable", "ts-ignore"])
        self.assertEqual(subjects(found, "outside-url"), ["api.example.org"])
        self.assertEqual(subjects(found, "env-read"), ["import.meta.env", "process.env"])
        self.assertEqual(subjects(found, "same-constant"), ["LIMIT=40", "NAME='a\\x20b'"])


PYTHON = '''"""Docs at https://docs.example.org."""
from __future__ import annotations
from typing import TYPE_CHECKING
from os import getenv
import os.path, sys
from . import _hidden
if TYPE_CHECKING:
    from bridge.x import Y
SSE_S = 1.5
SEP = -1

class Store:
    def save(self, a, b=30, *args, c, **kwargs):
        def inner(x):
            return [y for y in x if y]
        other._secret, self.store._lock, self._mine, cls._own, row._replace, os._exit, obj.__dict__
        self._helper = 1
        return peer._helper, super()._gone()

async def numbers(x, digest):
    pick = lambda a, b=75, *, c=76: a
    units = 1024, 86400, 86400000, 1_000_000_000
    try:
        quiet = x[12], x[-13], 5, 2.0, 24, 3600, 200, 511, 0o644, 0x1F, digest[:16], x.hexdigest()[:12]
        sized = round(x, 14), m.group(15), secrets.token_hex(16), len(x) < 9
        loud = 300, 512, 0.25, x[:80], -90
    except:  # noqa: E722
        pass  # type: ignore
    return os.environ["A"], getenv("B"), f"https://u:p@api.example.org/{x}", "https://www.w3.org/x"
'''


class PythonTests(unittest.TestCase):
    def test_functions_imports_and_spots(self) -> None:
        found = facts("bridge/store.py", PYTHON)
        self.assertEqual(table(found), {"Store.save": ("function", 3, 3), "Store.save.inner": ("function", 1, 3),
                                        "numbers": ("function", 2, 2)})
        self.assertEqual([s.subject for s in found.imports],
                         ["__future__.annotations", "typing.TYPE_CHECKING", "os.getenv", "os.path", "sys",
                          "._hidden", "bridge.x.Y"])
        self.assertEqual(sorted(subjects(found, "private-name")), ["_gone", "_hidden", "_lock", "_secret"])
        self.assertEqual(subjects(found, "magic-number"), ["0.25", "300", "512", "80", "90"])
        self.assertEqual(subjects(found, "silencer"), ["bare-except", "noqa", "type-ignore"])
        self.assertEqual(subjects(found, "env-read"), ["environ", "getenv"])
        self.assertEqual(subjects(found, "outside-url"), ["api.example.org"])
        self.assertEqual(subjects(found, "same-constant"), ["SEP=-1", "SSE_S=1.5"])

    @unittest.skipUnless(hasattr(ast, "match_case"), "match needs Python 3.10")
    def test_match_cases_but_the_wildcard_count(self) -> None:
        source = "def f(a):\n    match a:\n        case 1:\n            pass\n        case b if b:\n" \
                 "            pass\n        case _:\n            pass\n"
        self.assertEqual(facts("a.py", source).functions[0].complexity, 3)

    def test_test_paths_and_unreadable(self) -> None:
        for path in ("tests/a.py", "web/__tests__/a.ts", "test_a.py", "a_test.py", "a.spec.jsx",
                     "web/src/test-setup.ts", "web/setupTests.js"):
            self.assertTrue(code_facts.is_test_path(path), path)
        self.assertFalse(code_facts.is_test_path("app/testing.py"))
        found = facts("test/a.py", "import os\ndef f(x):\n    return x._y, os.environ, 4321\n")
        self.assertEqual((found.functions[0].kind, found.spots), ("test", {}))
        self.assertEqual(facts("a.py", "\ufeffx = 1\n").unreadable, "")
        broken = facts("a.py", "def f(:\n")
        self.assertTrue(broken.unreadable)
        self.assertEqual((broken.lines, broken.functions, broken.imports, broken.spots), (1, (), (), {}))

    def test_secret_is_reported_by_kind_only(self) -> None:
        secrets = ["AKIA" + "ABCDEFGHIJKLMNOP", "sk-" + "a1B" * 8, "ghp_" + "b2" * 16, "AIza" + "c3" * 16]
        key = "-----BEGIN " + "RSA PRIVATE KEY"
        lines = [f'K{i} = "{value}"' for i, value in enumerate([*secrets, key])]
        lines.append(f'URL = "https://{secrets[2]}@host.example.org"')
        for path in ("app/keys.py", "tests/keys.py", "web/keys.ts"):
            prefix = "const " if path.endswith(".ts") else ""
            found = facts(path, "\n".join(prefix + line for line in lines))
            self.assertEqual(subjects(found, "secret"),
                             ["api-key", "aws-key", "github-token", "github-token", "google-key", "private-key"])
            for value in [*secrets, key]:
                self.assertNotIn(value, repr(found))

    def test_api_key_needs_a_digit_and_a_capital_or_a_long_hex_run(self) -> None:
        for name in ("sk-folding-cube-wrapper-large", "sk-chase-dot-item-number-12", "sk-Circle-fade-in-wrapper"):
            self.assertEqual(subjects(facts("web/a.css.ts", f"const c = '{name}';\n"), "secret"), [], name)
        for kind in ("", "proj-", "ant-api03-"):
            made_up = "sk-" + kind + "aB3_x-" * 6
            self.assertEqual(subjects(facts("a.py", f"K = '{made_up}'\n"), "secret"), ["api-key"], kind)
        for kind in ("", "or-v1-"):  # no capital at all
            made_up = "sk-" + kind + "0a1b2c3d" * 4
            self.assertEqual(subjects(facts("a.py", f"K = '{made_up}'\n"), "secret"), ["api-key"], kind)


if __name__ == "__main__":
    unittest.main()
