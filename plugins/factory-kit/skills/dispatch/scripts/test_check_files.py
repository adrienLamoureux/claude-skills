#!/usr/bin/env python3
"""Tests of check_files.unparsed and drop_links; the rest of the module is tested through test_check_reader.py."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_files
import handoff


class Unparsed(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def write(self, rel: str, data: bytes) -> None:
        (self.folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.folder / rel).write_bytes(data)

    def test_names_the_file_and_line_of_each_python_file_that_does_not_parse(self) -> None:
        self.write("good.py", b"import re\nre.compile('\\d')\n")
        self.write("bad.py", b"x = 1\nassert (\n")
        self.write("sub/nul.py", b"x = '\x00'\n")
        self.write("notes.txt", b"assert (")
        self.write("runs/old.py", b"assert (")
        found = check_files.unparsed(self.folder)
        self.assertEqual(found[0], "bad.py: line 2")
        self.assertEqual(len(found), 2)
        self.assertRegex(found[1], r"^sub/nul\.py: line \d+$")

    def test_a_link_is_refused(self) -> None:
        (self.folder / "link.py").symlink_to(self.folder / "gone.py")
        with self.assertRaises(handoff.HandoffError):
            check_files.unparsed(self.folder)


class DropLinks(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "m1"
        (self.folder / "shut/deeper").mkdir(parents=True)
        (self.folder / "shut/deeper/s.py").write_text("pass\n", encoding="utf-8")

    def test_what_is_closed_to_its_owner_is_opened_and_links_go(self) -> None:
        (self.folder / "shut/deeper/to-root").symlink_to(self.root)
        for rel in ("shut/deeper/s.py", "shut/deeper", "shut", "."):
            os.chmod(self.folder / rel, 0)
        check_files.drop_links(self.folder)
        self.assertEqual(check_files.files(self.folder), ["shut/deeper/s.py"])
        self.assertEqual(list(check_files.hashes(self.folder)), ["shut/deeper/s.py"])

    def test_a_folder_that_is_a_link_is_left_alone(self) -> None:
        link = self.root / "m2"
        link.symlink_to(self.folder)
        (self.folder / "kept").symlink_to(self.root)
        check_files.drop_links(link)
        self.assertTrue((self.folder / "kept").is_symlink())


if __name__ == "__main__":
    unittest.main()
