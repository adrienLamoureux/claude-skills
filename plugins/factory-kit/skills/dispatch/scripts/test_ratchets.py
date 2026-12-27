"""Unit tests for ratchets.py."""
from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ratchets  # noqa: E402


def _commit(repo: Path, **files: str) -> str:
    for name, text in files.items():
        (repo / name.replace("__", ".")).write_text(text, encoding="utf-8")
    for args in (["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "work"]):
        subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True,
                          check=True).stdout.strip()


def _long(name: str, lines: int) -> str:
    return f"def {name}():\n" + "    pass\n" * (lines - 1)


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
            (repo / "big.py").write_text("\n".join(f"v{i} = {i}" for i in range(510)) + "\n", encoding="utf-8")
            res = ratchets.check_ratchets(repo, base)
            self.assertFalse(res.ok)
            joined = "\n".join(res.violations)
            self.assertIn("complexity:complex.py:messy (line 1): 13, limit 10, was 0", joined)
            self.assertIn("silencer:complex.py:noqa", joined)
            self.assertIn("file-length:big.py:file (line 1): 510, limit 500, was 0", joined)
            self.assertEqual(res.metrics["violations"], 3)

    def test_duplication_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "prod"
            base = _init_repo(repo)
            block = "\n".join(f"    value_{i} = item.transform_step_{i}(context)" for i in range(6))
            (repo / "a.py").write_text(f"def fa(item, context):\n{block}\n    return value_5\n", encoding="utf-8")
            (repo / "b.py").write_text(f"def fb(item, context):\n{block}\n    return value_5\n", encoding="utf-8")
            res = ratchets.check_ratchets(repo, base)
            self.assertFalse(res.ok)
            self.assertTrue(any(v.startswith("copied-block:b.py:a.py") for v in res.violations), res.violations)


class _Repo(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "prod"
        self.base = _init_repo(self.repo)


class MilestoneRulesTests(_Repo):
    def test_the_quality_base_is_the_field_else_the_baseline(self) -> None:
        self.assertEqual(ratchets.quality_base({"quality_base": "aaa", "baseline": {"head": "bbb"}}), "aaa")
        self.assertEqual(ratchets.quality_base({"baseline": {"head": "bbb"}}), "bbb")
        self.assertEqual(ratchets.quality_base({"baseline": {}}), "")
        self.assertEqual(ratchets.quality_base({}), "")

    def test_an_exception_holds_up_to_its_value_and_warnings_fail_nothing(self) -> None:
        _commit(self.repo, app__py=_long("big", 60))
        key = "function-length:app.py:big"
        held = ratchets.check_ratchets(self.repo, self.base, [{"key": key, "value": 60}])
        self.assertEqual((held.ok, held.violations, held.metrics["exceptions"]), (True, [], 1))
        self.assertFalse(ratchets.check_ratchets(self.repo, self.base, [{"key": key, "value": 59}]).ok)
        _commit(self.repo, app__py="def far():\n    return 4000\n")
        warned = ratchets.check_ratchets(self.repo, self.base)
        self.assertEqual((warned.ok, warned.metrics["magic_numbers"]), (True, 1))
        self.assertTrue(warned.warnings[0].startswith("magic-number:app.py:4000"), warned.warnings)

    def test_rules_that_cannot_be_read_pass_nothing(self) -> None:
        bad = _commit(self.repo, **{"__quality__json": "{}"})
        res = ratchets.check_ratchets(self.repo, bad)
        self.assertFalse(res.ok)
        self.assertIn("version must be 1", res.violations[0])
        self.assertEqual(ratchets.order_lines(self.repo, {"quality_base": bad}), ratchets.code_rules.prompt_lines())
        with self.assertRaises(ratchets.RulesError):
            ratchets.check_changes(self.repo, {"quality_base": bad}, {})


class ContractorChangeTests(_Repo):
    def test_a_change_is_judged_against_head_with_the_policy_of_the_start(self) -> None:
        start = _commit(self.repo, **{"__quality__json": json.dumps({"version": 1, "limits": {"function": 20}})})
        _commit(self.repo, app__py=_long("theirs", 40))  # over the limit already: not the contractor's doing
        m = {"id": "m1", "quality_base": start}
        same = (_long("theirs", 40) + "\n\nX = 1\n").encode()
        self.assertEqual(ratchets.check_changes(self.repo, m, {"app.py": (same, False)}), [])
        grown = {"app.py": (_long("theirs", 41).encode(), False), "notes.txt": (b"# noqa\n" * 600, False)}
        self.assertEqual(ratchets.check_changes(self.repo, m, grown),
                         ["function-length:app.py:theirs (line 1): 41, limit 20, was 40"])
        m["quality_exceptions"] = [{"key": "function-length:app.py:theirs", "value": 41}]
        self.assertEqual(ratchets.check_changes(self.repo, m, grown), [])
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), _long("theirs", 40))

    def test_twenty_findings_at_most_are_told(self) -> None:
        source = "\n\n".join(_long(f"f{i}", 60) for i in range(25)).encode()
        self.assertEqual(len(ratchets.check_changes(self.repo, {}, {"many.py": (source, False)})), 20)

    def test_an_order_tells_the_rules_the_milestone_started_with(self) -> None:
        start = _commit(self.repo, **{"__quality__json": json.dumps({"version": 1, "atomic": "web/src"})})
        _commit(self.repo, **{"__quality__json": json.dumps({"version": 1})})
        lines = ratchets.order_lines(self.repo, {"quality_base": start})
        self.assertEqual(lines[-1], "Import only downwards: pages to atoms.")


class QualityCsvTests(unittest.TestCase):
    def test_a_file_with_the_old_columns_keeps_its_rows_and_gains_new_ones(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".handoff" / "quality.csv"
            path.parent.mkdir()
            old = "milestone,round,changed_code_files,total_code_lines,max_complexity,functions_over_10,duplicates,violations"
            path.write_bytes(f"{old}\r\nm1,1,2,30,4,0,0,0\r\n".encode())
            ratchets.append_quality_csv(path, "m2", 2, {"changed_code_files": 3, "warnings": 5, "same_constants": 1})
            ratchets.append_quality_csv(path, "m3", 1, {})
            with open(path, encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                rows = list(reader)
            self.assertEqual(reader.fieldnames, list(ratchets.QUALITY_FIELDS))
            self.assertEqual(reader.fieldnames[:8], old.split(","))
            self.assertEqual([r["milestone"] for r in rows], ["m1", "m2", "m3"])
            self.assertEqual((rows[0]["total_code_lines"], rows[0]["warnings"], rows[0]["same_constants"]), ("30", "", ""))
            self.assertEqual((rows[1]["round"], rows[1]["warnings"], rows[1]["same_constants"]), ("2", "5", "1"))

    def test_a_new_file_starts_with_the_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "quality.csv"
            ratchets.append_quality_csv(path, "m1", 1, {})
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines, [",".join(ratchets.QUALITY_FIELDS), "m1,1" + ",0" * 12])


if __name__ == "__main__":
    unittest.main()
