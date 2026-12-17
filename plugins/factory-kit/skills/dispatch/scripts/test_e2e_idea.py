"""e2e_idea.py must do nothing without --confirm-spend."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "e2e_idea.py"


class E2EIdeaTest(unittest.TestCase):
    def test_without_flag_exits_2_and_creates_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            proc = subprocess.run([sys.executable, "-I", str(SCRIPT), "--workdir", str(work)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Nothing was run", proc.stdout)
            self.assertFalse(work.exists())

    def test_default_charter_path_is_the_idea_fixture(self):
        sys.path.insert(0, str(HERE))
        import e2e_idea
        self.assertEqual(e2e_idea.DEFAULT_CHARTER.name, "charter.md")
        self.assertEqual(e2e_idea.DEFAULT_CHARTER.parent.name, "idea")


if __name__ == "__main__":
    unittest.main()
