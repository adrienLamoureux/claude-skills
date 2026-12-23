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


# `modelUsage` names, mapped to the names compact_tokens reads.
_MODEL_KEYS = {"input_tokens": "inputTokens", "output_tokens": "outputTokens",
               "cache_creation_input_tokens": "cacheCreationInputTokens",
               "cache_read_input_tokens": "cacheReadInputTokens"}


def claude_figures(data: object) -> dict:
    """{"tokens", "cost_usd"} from a `claude -p --output-format json` result. Tokens are summed over `modelUsage`
    (every model the call used), else read from `usage` (main loop only). The cost is Claude Code's own estimate."""
    if not isinstance(data, dict):
        return {"tokens": None, "cost_usd": None}
    per_model = data.get("modelUsage")
    models = [compact_tokens({k: m.get(v) for k, v in _MODEL_KEYS.items()})
              for m in (per_model.values() if isinstance(per_model, dict) else []) if isinstance(m, dict)]
    found = [t for t in models if t is not None]
    tokens = {k: sum(t[k] for t in found) for k in found[0]} if found else compact_tokens(data.get("usage"))
    cost = data.get("total_cost_usd")
    ok = isinstance(cost, (int, float)) and not isinstance(cost, bool) and 0 <= cost < float("inf")
    return {"tokens": tokens, "cost_usd": cost if ok else None}
