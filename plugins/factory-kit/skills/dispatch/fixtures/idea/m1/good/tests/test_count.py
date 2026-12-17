import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def tally(text):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "in.txt"
        path.write_text(text, encoding="utf-8")
        proc = subprocess.run([sys.executable, "-m", "tally", str(path)], cwd=ROOT,
                              capture_output=True, text=True)
    return proc.stdout.strip()


class CountTest(unittest.TestCase):
    def test_four_words(self):
        self.assertEqual(tally("a b c d"), "4")

    def test_empty(self):
        self.assertEqual(tally(""), "0")


if __name__ == "__main__":
    unittest.main()
