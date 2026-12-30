"""Tests for pause.py (the request file) and tokens.py (compact token counts).

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_pause.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from pause import (PAUSE_FILE, STOPPED, clear_pause, pause_path, pause_requested, request_pause,  # noqa: E402
                   request_stop, stop_requested, take_request)
from tokens import claude_figures, compact_tokens  # noqa: E402


class PauseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_request_then_clear(self):
        self.assertEqual(pause_path(self.dir), self.dir / PAUSE_FILE)
        self.assertFalse(pause_requested(self.dir))
        self.assertFalse(clear_pause(self.dir))
        self.assertTrue(request_pause(self.dir))
        self.assertTrue(pause_requested(self.dir))
        self.assertIsInstance(json.loads(pause_path(self.dir).read_text())["t"], float)
        self.assertEqual(os.listdir(self.dir), [PAUSE_FILE])  # no temp file left
        self.assertTrue(clear_pause(self.dir))
        self.assertFalse(pause_requested(self.dir))
        self.assertFalse(clear_pause(self.dir))

    def test_second_request_leaves_the_first_untouched(self):
        self.assertTrue(request_pause(self.dir))
        pause_path(self.dir).write_text('{"t": 1}')
        self.assertFalse(request_pause(self.dir))
        self.assertEqual(json.loads(pause_path(self.dir).read_text()), {"t": 1})

    def test_a_pause_wins_over_a_stop_and_both_use_the_stop_up(self):
        self.assertIsNone(take_request(self.dir, "go"))
        request_stop(self.dir)
        request_pause(self.dir)
        self.assertEqual(take_request(self.dir, "go"), ("paused", "paused \u2014 to go on: go"))
        self.assertFalse(stop_requested(self.dir))
        clear_pause(self.dir)
        request_stop(self.dir)
        self.assertEqual(take_request(self.dir, "go"), ("stopped", STOPPED))
        self.assertEqual(os.listdir(self.dir), [])


class TokensTest(unittest.TestCase):
    def test_claude_figures_without_a_result_are_unknown(self):
        self.assertEqual(claude_figures(None), {"tokens": None, "cost_usd": None})
        self.assertEqual(claude_figures({"modelUsage": {}, "usage": {"input_tokens": 1, "output_tokens": 2},
                                         "total_cost_usd": True}),
                         {"tokens": {"input": 1, "cache_write": 0, "cache_read": 0, "output": 2}, "cost_usd": None})

    def test_full_usage(self):
        raw = {"input_tokens": 1200, "cache_creation_input_tokens": 8000, "cache_read_input_tokens": 90000,
               "output_tokens": 2100, "service_tier": "standard"}
        self.assertEqual(compact_tokens(raw), {"input": 1200, "cache_write": 8000, "cache_read": 90000, "output": 2100})

    def test_missing_or_null_cache_is_zero(self):
        self.assertEqual(compact_tokens({"input_tokens": 3, "output_tokens": 4}),
                         {"input": 3, "cache_write": 0, "cache_read": 0, "output": 4})
        self.assertEqual(compact_tokens({"input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": None,
                                         "cache_creation_input_tokens": None}),
                         {"input": 3, "cache_write": 0, "cache_read": 0, "output": 4})

    def test_no_figure(self):
        for raw in (None, [], "x", 3, {}, {"input_tokens": 3}, {"output_tokens": 4},
                    {"input_tokens": -1, "output_tokens": 4}, {"input_tokens": 3, "output_tokens": -4},
                    {"input_tokens": True, "output_tokens": 4}, {"input_tokens": 3, "output_tokens": "4"},
                    {"input_tokens": None, "output_tokens": 4}, {"input_tokens": float("nan"), "output_tokens": 4}):
            self.assertIsNone(compact_tokens(raw), raw)

    def test_floats_become_ints_and_a_bad_cache_figure_is_zero(self):
        self.assertEqual(compact_tokens({"input_tokens": 3.0, "output_tokens": 4, "cache_read_input_tokens": -5,
                                         "cache_creation_input_tokens": True}),
                         {"input": 3, "cache_write": 0, "cache_read": 0, "output": 4})


if __name__ == "__main__":
    unittest.main()
