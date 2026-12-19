"""factory-kit token counts (contract C3): the compact form of a result event's `usage`, as kept in
runs.jsonl. It reads Claude's key names; another backend maps its own figures to the same shape.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_pause.py
"""
from __future__ import annotations


def _count(value: object) -> int | None:
    """A non-negative, non-bool number as an int, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value < 0 or value == float("inf"):
        return None
    return int(value)


def compact_tokens(raw: object) -> dict | None:
    """{"input", "cache_write", "cache_read", "output"} from a usage dict, or None without both
    input_tokens and output_tokens. A missing or null cache figure is 0."""
    if not isinstance(raw, dict):
        return None
    tokens_in, tokens_out = _count(raw.get("input_tokens")), _count(raw.get("output_tokens"))
    if tokens_in is None or tokens_out is None:
        return None
    return {"input": tokens_in, "cache_write": _count(raw.get("cache_creation_input_tokens")) or 0,
            "cache_read": _count(raw.get("cache_read_input_tokens")) or 0, "output": tokens_out}
