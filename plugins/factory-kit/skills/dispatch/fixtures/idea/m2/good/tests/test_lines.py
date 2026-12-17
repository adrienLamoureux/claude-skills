import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def lines(text):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "in.txt"
        path.write_text(text, encoding="utf-8")
        proc = subprocess.run([sys.executable, "-m", "tally", "--lines", str(path)], cwd=ROOT,
                              capture_output=True, text=True)
    return proc.stdout.strip()


class LinesTest(unittest.TestCase):
    def test_three_lines(self):
        self.assertEqual(lines("a\nb c\nd\n"), "3")

    def test_last_line_without_newline(self):
        self.assertEqual(lines("a\nb"), "2")


if __name__ == "__main__":
    unittest.main()
