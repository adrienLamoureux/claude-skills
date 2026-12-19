"""Tests for pacing.py and backends.py. No process is spawned.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_backends.py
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

import backends  # noqa: E402
import pacing  # noqa: E402
from backends import BackendError, StepRequest  # noqa: E402
from pacing import ClaudeStreamParser, Usage, Window  # noqa: E402

SAMPLE = (
    '{"type":"rate_limit_event","rate_limit_info":{"status":"allowed","resetsAt":1797131400,'
    '"rateLimitType":"five_hour","unifiedWindows":{"five_hour":{"utilization":0.11,'
    '"resetsAt":1797131400,"status":"allowed"},"seven_day":{"utilization":0.04,'
    '"resetsAt":1797361200,"status":"allowed"}}}}'
)
RESULT_OK = '{"type":"result","subtype":"success","is_error":false,"total_cost_usd":0.02,"result":"ok","usage":{"input_tokens":5}}'


def fixed_parser(t: float = 1000.0) -> ClaudeStreamParser:
    return ClaudeStreamParser(now=lambda: t)


class ParserTests(unittest.TestCase):
    def test_sample_line(self) -> None:
        p = fixed_parser(1797000000)
        p.feed(SAMPLE)
        self.assertEqual(p.usage.backend, "claude")
        self.assertEqual(p.usage.seen_at, 1797000000)
        self.assertEqual(p.usage.windows["five_hour"], Window(0.11, 1797131400, "allowed"))
        self.assertEqual(p.usage.windows["seven_day"], Window(0.04, 1797361200, "allowed"))
        self.assertIsNone(p.rejected_at)
        p.feed(RESULT_OK)
        res = p.result(0)
        self.assertEqual(res.cost_usd, 0.02)
        self.assertEqual(res.tokens, {"input_tokens": 5})
        self.assertFalse(res.is_error)
        self.assertFalse(res.rate_limited)
        self.assertFalse(res.auth_expired)
        self.assertEqual(res.final_text, "ok")
        self.assertEqual(res.lines, 2)
        self.assertEqual(len(res.snapshots), 1)
        self.assertEqual(res.exit_code, 0)

    def test_rejected_variant(self) -> None:
        event = json.loads(SAMPLE)
        event["rate_limit_info"]["unifiedWindows"]["five_hour"]["status"] = "rejected"
        event["rate_limit_info"]["unifiedWindows"]["five_hour"]["utilization"] = 1.0
        p = fixed_parser(42.5)
        p.feed(json.dumps(event))
        self.assertEqual(p.rejected_at, 42.5)
        # a later rejected line must not move rejected_at
        clock = [42.5]
        later = ClaudeStreamParser(now=lambda: clock[0])
        later.feed(json.dumps(event))
        clock[0] = 99.0
        later.feed(json.dumps(event))
        self.assertEqual(later.rejected_at, 42.5)
        res = p.result(None)
        self.assertTrue(res.rate_limited)
        self.assertTrue(res.is_error)  # no result event
        self.assertIsNone(res.exit_code)
        self.assertEqual(res.final_text, "")

    def test_top_level_rejected(self) -> None:
        event = {"type": "rate_limit_event", "rate_limit_info": {
            "status": "rejected", "resetsAt": 5000, "rateLimitType": "five_hour"}}
        p = fixed_parser(10)
        p.feed(json.dumps(event))
        self.assertEqual(p.rejected_at, 10)
        self.assertEqual(p.usage.windows["five_hour"], Window(1.0, 5000, "rejected"))

    def test_missing_unified_windows(self) -> None:
        event = {"type": "rate_limit_event", "rate_limit_info": {
            "status": "allowed", "resetsAt": 5000, "rateLimitType": "seven_day"}}
        usage = pacing.parse_rate_limit(event, 100)
        self.assertEqual(usage, Usage("claude", {"seven_day": Window(0.0, 5000, "allowed")}, 100))
        event["rate_limit_info"]["status"] = "rejected"
        usage = pacing.parse_rate_limit(event, 100)
        self.assertEqual(usage.windows["seven_day"], Window(1.0, 5000, "rejected"))

    def test_no_usable_window(self) -> None:
        self.assertIsNone(pacing.parse_rate_limit({"type": "rate_limit_event"}, 1))
        self.assertIsNone(pacing.parse_rate_limit(
            {"rate_limit_info": {"status": "allowed", "rateLimitType": "weird"}}, 1))

    def test_garbage_lines(self) -> None:
        p = fixed_parser()
        for line in ["", "   ", "not json", "{broken", "[1, 2]", "42", '"str"', "null",
                     '{"type":"assistant"}', '{"type":"assistant","message":{"content":"x"}}',
                     '{"type":"rate_limit_event","rate_limit_info":5}', '{"no":"type"}']:
            p.feed(line)
        self.assertIsNone(p.usage)
        res = p.result(1)
        self.assertTrue(res.is_error)
        self.assertFalse(res.rate_limited)
        self.assertFalse(res.auth_expired)
        self.assertEqual(res.lines, 4)  # the JSON objects only
        self.assertIsNone(res.cost_usd)
        self.assertIsNone(res.tokens)

    def test_expired_login_pair(self) -> None:
        text = "Failed to authenticate: this login reached its time limit"
        assistant = {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
        result = {"type": "result", "subtype": "success", "is_error": True, "total_cost_usd": 0,
                  "terminal_reason": "api_error", "result": text}
        p = fixed_parser()
        p.feed(json.dumps(assistant))
        p.feed(json.dumps(result))
        res = p.result(1)
        self.assertTrue(res.auth_expired)
        self.assertTrue(res.is_error)
        self.assertEqual(res.cost_usd, 0.0)

    def test_auth_marker_in_assistant_text_only(self) -> None:
        assistant = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "x"}, {"type": "text", "text": "Please run /login"}]}}
        p = fixed_parser()
        p.feed(json.dumps(assistant))
        self.assertTrue(p.result(1).auth_expired)

    def test_limit_text_error_is_rate_limited(self) -> None:
        p = fixed_parser()
        p.feed(json.dumps({"type": "result", "is_error": True, "result": "Usage limit reached"}))
        self.assertTrue(p.result(1).rate_limited)
        q = fixed_parser()
        q.feed(json.dumps({"type": "result", "is_error": False, "result": "no limit here"}))
        self.assertFalse(q.result(0).rate_limited)

    def test_multiple_snapshots_in_order(self) -> None:
        p = fixed_parser()
        p.feed(SAMPLE)
        event = json.loads(SAMPLE)
        event["rate_limit_info"]["unifiedWindows"]["five_hour"]["utilization"] = 0.5
        p.feed(json.dumps(event))
        res = p.result(0)
        self.assertEqual([s.windows["five_hour"].utilization for s in res.snapshots], [0.11, 0.5])
        self.assertEqual(res.usage.windows["five_hour"].utilization, 0.5)


class WaitUntilTests(unittest.TestCase):
    LIMITS = {"five_hour": 0.85, "seven_day": 0.70}

    def usage(self, five: float, seven: float = 0.0, five_reset: int = 2000,
              seven_reset: int = 3000, status: str = "allowed") -> Usage:
        return Usage("claude", {"five_hour": Window(five, five_reset, status),
                                "seven_day": Window(seven, seven_reset, status)}, 1000)

    def test_five_hour_thresholds(self) -> None:
        self.assertIsNone(pacing.wait_until(self.usage(0.84), self.LIMITS, 1000))
        self.assertEqual(pacing.wait_until(self.usage(0.85), self.LIMITS, 1000), 2000)
        self.assertEqual(pacing.wait_until(self.usage(0.90), self.LIMITS, 1000), 2000)

    def test_seven_day_thresholds(self) -> None:
        self.assertIsNone(pacing.wait_until(self.usage(0.1, 0.69), self.LIMITS, 1000))
        self.assertEqual(pacing.wait_until(self.usage(0.1, 0.70), self.LIMITS, 1000), 3000)

    def test_largest_reset_wins(self) -> None:
        self.assertEqual(pacing.wait_until(self.usage(0.9, 0.9), self.LIMITS, 1000), 3000)

    def test_stale_reset_does_not_block(self) -> None:
        self.assertIsNone(pacing.wait_until(self.usage(0.99, five_reset=1000), self.LIMITS, 1000))
        self.assertIsNone(pacing.wait_until(self.usage(0.99, five_reset=500), self.LIMITS, 1000))
        # one stale, one live
        self.assertEqual(pacing.wait_until(self.usage(0.99, 0.99, five_reset=500), self.LIMITS, 1000), 3000)

    def test_none_usage(self) -> None:
        self.assertIsNone(pacing.wait_until(None, self.LIMITS, 1000))

    def test_rejected_blocks_without_a_limit(self) -> None:
        usage = Usage("claude", {"weekly_opus": Window(0.1, 2500, "rejected")}, 1000)
        self.assertEqual(pacing.wait_until(usage, {}, 1000), 2500)

    def test_unlimited_window_without_rejection_does_not_block(self) -> None:
        usage = Usage("codex", {"daily": Window(0.99, 2500, "allowed")}, 1000)
        self.assertIsNone(pacing.wait_until(usage, self.LIMITS, 1000))
        self.assertIsNone(pacing.wait_until(usage, {}, 1000))

    def test_other_backend_limits_cannot_block(self) -> None:
        # a window the limits dict does not name never blocks on utilization
        usage = Usage("codex", {"hourly": Window(1.0, 2500, "allowed")}, 1000)
        self.assertIsNone(pacing.wait_until(usage, {"five_hour": 0.85}, 1000))

    def test_json_round_trip(self) -> None:
        usage = self.usage(0.5, 0.25)
        data = pacing.usage_to_json(usage)
        self.assertEqual(data, {"backend": "claude", "windows": {
            "five_hour": {"utilization": 0.5, "resets_at": 2000, "status": "allowed"},
            "seven_day": {"utilization": 0.25, "resets_at": 3000, "status": "allowed"}},
            "seen_at": 1000})
        self.assertEqual(pacing.usage_from_json(json.loads(json.dumps(data))), usage)
        self.assertIsNone(pacing.usage_to_json(None))
        self.assertIsNone(pacing.usage_from_json(None))


class ClaudeBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = backends.get_backend("claude")

    def test_command(self) -> None:
        req = StepRequest("do it", "sonnet", 2.0, "be brief", "replace",
                          ["Read", "Edit", "Bash"], ["Read", "Edit(a.py)", "Bash(t:*)"])
        self.assertEqual(self.backend.command("/bin/claude", req), [
            "/bin/claude", "-p", "do it", "--model", "sonnet", "--effort", "medium",
            "--output-format", "stream-json",
            "--verbose", "--safe-mode", "--strict-mcp-config", "--no-session-persistence",
            "--disable-slash-commands", "--setting-sources", "project,local",
            "--permission-mode", "dontAsk", "--system-prompt", "be brief",
            "--tools", "Read,Edit,Bash", "--allowedTools", "Read,Edit(a.py),Bash(t:*)",
            "--max-budget-usd", "2.00"])
        req = StepRequest("x", "haiku", 0.5, "p", "append", ["Read"], ["Read"])
        argv = self.backend.command("c", req)
        self.assertEqual(argv[-2:], ["--max-budget-usd", "0.50"])
        self.assertNotIn("--system-prompt", argv)
        i = argv.index("--append-system-prompt")
        self.assertEqual(argv[i:i + 2], ["--append-system-prompt", "p"])
        self.assertEqual(argv[:3], ["c", "-p", "x"])

    def test_command_denied(self) -> None:
        plain = StepRequest("p", "m", 1.0, "s", "replace", ["Read"], ["Read"])
        denied = StepRequest("p", "m", 1.0, "s", "replace", ["Read"], ["Read"], ["Read(//x/**)", "Bash(curl:*)"])
        base = self.backend.command("c", plain)
        self.assertNotIn("--disallowedTools", base)
        argv = self.backend.command("c", denied)
        i = argv.index("--allowedTools")
        self.assertEqual(argv[i + 2:i + 4], ["--disallowedTools", "Read(//x/**),Bash(curl:*)"])
        argv.pop(i + 2)
        argv.pop(i + 2)
        self.assertEqual(argv, base)

    def test_effort_is_pinned_not_inherited(self) -> None:
        req = StepRequest("p", "haiku", 1.0, "s", "replace", ["Read"], ["Read"], effort="low")
        argv = self.backend.command("c", req)
        self.assertEqual(argv[argv.index("--effort") + 1], "low")
        base = {"PATH": "/usr/bin", "CLAUDE_EFFORT": "xhigh", "CLAUDE_CODE_EFFORT_LEVEL": "max"}
        env = self.backend.env(base, {"limit_wait_ms": 1})
        self.assertEqual([k for k in env if "EFFORT" in k], [])
        self.assertEqual(base["CLAUDE_EFFORT"], "xhigh")  # base untouched

    def test_env(self) -> None:
        base = {"PATH": "/usr/bin", "KIT_ROUTING": "on"}
        env = self.backend.env(base, {"limit_wait_ms": 60000})
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertEqual(env["CLAUDE_CODE_RETRY_WATCHDOG"], "1")
        self.assertEqual(env["CLAUDE_CODE_RETRY_WATCHDOG_MAX_USAGE_LIMIT_WAIT_MS"], "60000")
        self.assertEqual(env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"], "1")
        self.assertEqual(env["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertEqual(env["KIT_ROUTING"], "off")
        self.assertEqual(base["KIT_ROUTING"], "on")  # base untouched

    def test_defaults_and_parser(self) -> None:
        self.assertEqual(self.backend.name, "claude")
        self.assertEqual(self.backend.default_limits, {"five_hour": 0.85, "seven_day": 0.70})
        self.assertIsInstance(self.backend.parser(), ClaudeStreamParser)

    def test_resolve_binary_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            explicit = Path(tmp) / "explicit"
            from_env = Path(tmp) / "from_env"
            plain = Path(tmp) / "plain"
            for f in (explicit, from_env):
                f.write_text("#!/bin/sh\n")
                f.chmod(0o755)
            plain.write_text("x")  # not executable
            saved = os.environ.get("FACTORY_CLAUDE")
            try:
                os.environ["FACTORY_CLAUDE"] = str(from_env)
                self.assertEqual(self.backend.resolve_binary(str(explicit)), str(explicit))
                self.assertEqual(self.backend.resolve_binary(None), str(from_env))
                with self.assertRaises(BackendError):
                    self.backend.resolve_binary(str(plain))
                with self.assertRaises(BackendError):
                    self.backend.resolve_binary(str(Path(tmp) / "missing"))
                os.environ["FACTORY_CLAUDE"] = str(plain)
                with self.assertRaises(BackendError):
                    self.backend.resolve_binary(None)
            finally:
                if saved is None:
                    os.environ.pop("FACTORY_CLAUDE", None)
                else:
                    os.environ["FACTORY_CLAUDE"] = saved


class CodexBackendTests(unittest.TestCase):
    def test_every_method_raises(self) -> None:
        codex = backends.get_backend("codex")
        self.assertEqual(codex.name, "codex")
        self.assertEqual(codex.default_limits, {})
        req = StepRequest("p", "m", 1.0, "s", "replace", [], [])
        calls = [
            lambda: codex.resolve_binary(None),
            lambda: codex.command("codex", req),
            lambda: codex.env({}, {}),
            lambda: codex.parser(),
        ]
        for call in calls:
            with self.assertRaises(BackendError) as ctx:
                call()
            self.assertIn("not implemented in phase 1", str(ctx.exception))

    def test_unknown_backend(self) -> None:
        with self.assertRaises(BackendError) as ctx:
            backends.get_backend("gpt")
        self.assertEqual(str(ctx.exception), "backend gpt: unknown; known: claude, codex")


class ConfigTests(unittest.TestCase):
    def test_writes_defaults_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state" / "config.json"
            config = backends.load_config(path)
            self.assertTrue(path.exists())
            self.assertEqual(json.loads(path.read_text()), config)
            self.assertEqual(config, {
                "version": 1,
                "routing": {"default": "claude", "roles": {}},
                "backends": {"claude": {"limits": {"five_hour": 0.85, "seven_day": 0.70},
                                        "limit_wait_ms": 60000}}})
            self.assertEqual(backends.load_config(path), config)

    def test_defaults_are_not_shared(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = backends.load_config(Path(tmp) / "c.json")
            config["backends"]["claude"]["limits"]["five_hour"] = 0.1
            config["routing"]["roles"]["x"] = "codex"
            again = backends.load_config(Path(tmp) / "d.json")
            self.assertEqual(again["backends"]["claude"]["limits"]["five_hour"], 0.85)
            self.assertEqual(again["routing"]["roles"], {})

    def write(self, tmp: str, data: object) -> Path:
        path = Path(tmp) / "config.json"
        path.write_text(json.dumps(data) if not isinstance(data, str) else data)
        return path

    def test_fills_missing_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"backends": {"claude": {"limits": {"five_hour": 0.5}}}})
            config = backends.load_config(path)
            self.assertEqual(config["backends"]["claude"]["limits"], {"five_hour": 0.5, "seven_day": 0.70})
            self.assertEqual(config["backends"]["claude"]["limit_wait_ms"], 60000)
            self.assertEqual(config["routing"], {"default": "claude", "roles": {}})
            path = self.write(tmp, {})
            self.assertEqual(backends.load_config(path)["backends"]["claude"]["limits"]["seven_day"], 0.70)

    def test_rejects_unknown_routed_backend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"routing": {"roles": {"builder": "gpt"}}})
            with self.assertRaises(BackendError) as ctx:
                backends.load_config(path)
            self.assertIn("gpt", str(ctx.exception))
            path = self.write(tmp, {"routing": {"default": "gpt"}})
            with self.assertRaises(BackendError):
                backends.load_config(path)

    def test_accepts_codex_route(self) -> None:
        # codex is a known (stub) backend: loading succeeds, spawning fails later
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"routing": {"roles": {"builder": "codex"}}})
            config = backends.load_config(path)
            self.assertEqual(backends.route(config, "builder"), "codex")

    def test_rejects_limits_outside_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for bad in (1.5, -0.1, "0.5", True, None):
                path = self.write(tmp, {"backends": {"claude": {"limits": {"five_hour": bad}}}})
                with self.assertRaises(BackendError, msg=repr(bad)):
                    backends.load_config(path)
            for ok in (0, 1, 0.0, 1.0):
                path = self.write(tmp, {"backends": {"claude": {"limits": {"five_hour": ok}}}})
                backends.load_config(path)

    def test_rejects_unreadable_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for text in ("{not json", "[]", '{"routing": 3}', '{"backends": {"claude": 1}}'):
                with self.assertRaises(BackendError, msg=text):
                    backends.load_config(self.write(tmp, text))

    def test_rejects_old_routing_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"routing": {"steps": {"execute": "claude"}}})
            with self.assertRaises(BackendError) as ctx:
                backends.load_config(path)
            self.assertEqual(str(ctx.exception), "config: routing.steps is now routing.roles")
            with self.assertRaises(BackendError):
                backends.load_config(self.write(tmp, {"routing": {"roles": []}}))

    def test_route(self) -> None:
        config = {"routing": {"default": "claude", "roles": {"judge": "codex"}}}
        self.assertEqual(backends.route(config, "judge"), "codex")
        self.assertEqual(backends.route(config, "builder"), "claude")
        self.assertEqual(backends.route({"routing": {"default": "claude", "roles": {}}}, "x"), "claude")


if __name__ == "__main__":
    unittest.main()
