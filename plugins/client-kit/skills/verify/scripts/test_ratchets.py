"""Unit tests for ratchets.py."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ratchets  # noqa: E402


def _init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@local"], cwd=str(path), check=True, capture_output=True)
    (path / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(path), check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(path), capture_output=True, text=True, check=True).stdout.strip()


class RatchetTests(unittest.TestCase):
    def test_clean_code_and_map(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            base = _init_repo(repo)
            (repo / "app.py").write_text("class Greeter:\n    pass\n\ndef greet(name):\n    return f'hi {name}'\n", encoding="utf-8")
            res = ratchets.check_ratchets(repo, base)
            self.assertTrue(res.ok, res.violations)
            text = ratchets.generate_map(repo)
            self.assertIn("`app.py`", text)
            self.assertIn("class Greeter", text)
            self.assertIn("def greet(name)", text)

    def test_complexity_silencer_and_size_violations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            base = _init_repo(repo)
            branches = "\n".join(f"    if x == {i}:\n        return {i}" for i in range(12))
            (repo / "complex.py").write_text(f"def messy(x):\n{branches}\n    return -1  # noqa: E501\n", encoding="utf-8")
            (repo / "big.py").write_text("\n".join(f"v{i} = {i}" for i in range(410)) + "\n", encoding="utf-8")
            res = ratchets.check_ratchets(repo, base)
            self.assertFalse(res.ok)
            joined = "\n".join(res.violations)
            self.assertIn("complexity > 10", joined)
            self.assertIn("new silencer (noqa)", joined)
            self.assertIn("file too large", joined)

    def test_duplication_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            base = _init_repo(repo)
            block = "\n".join(f"    value_{i} = item.transform_step_{i}(context)" for i in range(6))
            (repo / "a.py").write_text(f"def fa(item, context):\n{block}\n    return value_5\n", encoding="utf-8")
            (repo / "b.py").write_text(f"def fb(item, context):\n{block}\n    return value_5\n", encoding="utf-8")
            res = ratchets.check_ratchets(repo, base)
            self.assertFalse(res.ok)
            self.assertTrue(any("duplicate 6-line block" in v for v in res.violations))


if __name__ == "__main__":
    unittest.main()
