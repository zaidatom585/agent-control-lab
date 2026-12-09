"""Neutral data types shared by every module.

Providers translate between these and their own API formats, so the agent loop,
orchestrator and policy code never depend on one vendor.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]
    # Provider-specific extras that must be sent back unchanged with the tool call
    # (e.g. Gemini 3 "thought signatures"). Providers that don't need it ignore it.
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = "end"  # "end" | "tool_use" | "max_tokens"
    model: str = ""
    thinking: str = ""        # reasoning models return this separately from the answer


# Neutral message shapes (plain dicts keep tracing and debugging simple):
#   {"role": "user", "content": str}
#   {"role": "assistant", "content": str, "tool_calls": [ToolCall, ...]}
#   {"role": "tool", "tool_call_id": str, "name": str, "content": str, "is_error": bool}
Message = dict[str, Any]
