"""Tests for fixture.py: stubs fail each ticket's test, the reference passes within max_lines.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_fixture.py
"""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fixture  # noqa: E402

ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}


def run_test(repo: Path, test: str) -> int:
    return subprocess.run(shlex.split(test), cwd=repo, env=ENV, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=120).returncode


def tickets() -> list[dict]:
    return json.loads(fixture.tickets_file().read_text())["tickets"]


class FixtureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = fixture.make_product(Path(self.tmp.name) / "repo")

    def test_ids_and_shape(self):
        ts = tickets()
        self.assertEqual([t["id"] for t in ts], ["slugify", "durations", "cells"])
        self.assertEqual([t["max_lines"] for t in ts], [60, 120, 60])
        for t in ts:
            self.assertTrue(t["owns"] and t["test"] and t["body"])

    def test_product_is_clean_repo_with_gitignore(self):
        out = subprocess.run(["git", "status", "--porcelain"], cwd=self.repo, text=True,
                             capture_output=True, check=True).stdout
        self.assertEqual(out, "")
        self.assertEqual((self.repo / ".gitignore").read_text(), "__pycache__/\n.factory/\n")

    def test_existing_dest_rejected(self):
        with self.assertRaises(FileExistsError):
            fixture.make_product(self.repo)

    def test_stubs_fail_each_ticket(self):
        for t in tickets():
            self.assertNotEqual(run_test(self.repo, t["test"]), 0, t["id"])

    def test_reference_passes_within_max_lines(self):
        names = {"slugify": "slug", "durations": "durations", "cells": "cells"}
        for t in tickets():
            path = t["owns"][0]
            (self.repo / path).write_text(fixture.reference(names[t["id"]]))
            self.assertEqual(run_test(self.repo, t["test"]), 0, t["id"])
            out = subprocess.run(["git", "diff", "--numstat", "HEAD", "--", path], cwd=self.repo,
                                 text=True, capture_output=True, check=True).stdout.split()
            self.assertLessEqual(int(out[0]) + int(out[1]), t["max_lines"], t["id"])

    def test_reference_unknown_name(self):
        with self.assertRaises(ValueError):
            fixture.reference("nope")


if __name__ == "__main__":
    unittest.main()
