"""Tests for driver_campaign.py. Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_driver_campaign.py"""
from __future__ import annotations

import importlib.util
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from driver_campaign import CampaignDriver, DriverError, HEADLESS  # noqa: E402

REPO_ROOT = HERE.parents[4]
TRIAL = REPO_ROOT / "prototypes" / "campaign-kit-trial" / "trial.py"
SLUG = "textkit-spec"


def load_trial():
    spec = importlib.util.spec_from_file_location("trial_fixture", TRIAL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["trial_fixture"] = mod
    spec.loader.exec_module(mod)
    return mod


class DriverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trial = load_trial()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.trial.setup(Path(self.tmp.name) / "run", "spec")
        self.repo = Path(self.tmp.name) / "run" / "repo"
        self.driver = CampaignDriver(self.repo, SLUG, REPO_ROOT / "plugins" / "campaign-kit")
        self.rounds = self.driver.run_dir / "rounds" / "1"

    def put(self, rel: str, text: str) -> None:
        path = self.driver.run_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def lanes(self) -> None:
        self.put("rounds/1/durations.md", "durations done\n")
        self.put("rounds/1/slugify.md", "slugify done\n")

    def test_sequence(self):
        s = self.driver.next_step()
        self.assertEqual(s.key, "execute:1")
        self.assertTrue(s.prompt.startswith(f"/campaign-kit:execute {SLUG}"))
        self.assertIn(HEADLESS, s.prompt)
        self.assertEqual((s.budget_usd, s.model, s.timeout_s), (2.0, "sonnet", 1800))
        self.assertFalse(s.needs_user or s.final)
        self.assertEqual(s.token, self.driver.next_step().token)

        self.lanes()
        s = self.driver.next_step()
        self.assertEqual((s.key, s.budget_usd), ("check:1", 1.0))
        self.assertTrue(s.prompt.startswith(f"/campaign-kit:execute {SLUG}"))

        self.put("rounds/1/check.md", 'x\n```json check-manifest\n{"round": 1}\n```\n')
        self.put("rounds/1/review.md",
                 'x\n```json review-manifest\n{"round": 1, "verdict": "stop-done"}\n```\n')
        s = self.driver.next_step()
        self.assertEqual(s.key, "report:1")
        self.assertTrue(s.prompt.startswith(f"/campaign-kit:review {SLUG}"))

        self.put("outcome.md", "finished\n")
        s = self.driver.next_step()
        self.assertTrue(s.final)
        self.assertEqual((s.name, s.prompt), ("done", ""))

    def test_budget_override(self):
        d = CampaignDriver(self.repo, SLUG, REPO_ROOT / "plugins" / "campaign-kit", budget_usd=0.5,
                           timeout_s=60)
        s = d.next_step()
        self.assertEqual((s.budget_usd, s.timeout_s), (0.5, 60))

    def test_reapproves_round(self):
        plan = self.rounds / "plan.md"
        plan.write_text(re.sub(r'"approved":\s*true', '"approved": false', plan.read_text("utf-8")),
                        encoding="utf-8")
        self.assertIn('"approved": false', plan.read_text("utf-8"))
        s = self.driver.next_step()
        self.assertEqual(s.key, "execute:1")
        self.assertIn('"approved": true', plan.read_text("utf-8"))

    def test_brief_needs_user(self):
        brief = self.driver.run_dir / "brief.md"
        brief.write_text(re.sub(r'"approved":\s*true', '"approved": false', brief.read_text("utf-8")),
                         encoding="utf-8")
        s = self.driver.next_step()
        self.assertEqual(s.name, "approve-brief")
        self.assertTrue(s.needs_user)
        self.assertEqual(s.prompt, "")

    def test_bad_plugin_dir(self):
        d = CampaignDriver(self.repo, SLUG, Path(self.tmp.name) / "nope")
        with self.assertRaises(DriverError):
            d.next_step()

    def test_snapshot_and_quarantine(self):
        before = self.driver.snapshot()
        self.assertIn("brief.md", before)
        self.assertEqual(before, sorted(before))
        self.lanes()
        self.assertEqual(self.driver.next_step().key, "check:1")
        dest = Path(self.tmp.name) / "q"
        moved = self.driver.quarantine(before, dest)
        self.assertEqual(sorted(moved), ["rounds/1/durations.md", "rounds/1/slugify.md"])
        self.assertTrue((dest / "rounds" / "1" / "durations.md").is_file())
        self.assertEqual(self.driver.snapshot(), before)
        s = self.driver.next_step()
        self.assertEqual(s.key, "execute:1")
        self.assertEqual(s.raw["lanes"], ["durations", "slugify"])

    def test_extra_args(self):
        args = self.driver.extra_args("claude")
        self.assertEqual(args[:2], ["--plugin-dir", str(self.driver.plugin_dir)])
        self.assertIn("dontAsk", args)
        self.assertIn(str(self.driver.tool), args[-1])
        self.assertNotIn("{tool}", args[-1])
        self.assertEqual(self.driver.extra_args("codex"), [])


if __name__ == "__main__":
    unittest.main()
