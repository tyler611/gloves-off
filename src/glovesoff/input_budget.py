"""Route context accounting without pretending wire bytes are native tokens.

Before usage is available, count one token per UTF-8 JSON byte. After a response,
use its reported input count for the unchanged prefix and byte-count additions.
This is deliberately conservative, not an exact vendor tokenizer. Keep separate
headroom for chat framing and the requested output; never subtract removed tools
or source from a reported count. No tokenizer download or extra API call is needed.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any

FRAMING_TOKENS = 8192
METHOD = "reported_prefix_plus_utf8_bytes_estimate"


def utf8_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


@dataclass
class Counter:
    previous: dict[str, Any] = field(default_factory=dict)
    prompt_tokens: int | None = None

    def observe(self, payload: dict[str, Any], prompt_tokens: int | None) -> None:
        if type(prompt_tokens) is int and prompt_tokens >= 0:
            self.previous = copy.deepcopy(payload)
            self.prompt_tokens = prompt_tokens

    def estimate(self, payload: dict[str, Any]) -> int:
        messages = payload.get("messages", [])
        previous = self.previous.get("messages", [])
        # Only reuse usage for an unchanged prefix and unchanged request options.
        # Tool definitions may be removed for finalization, but not replaced.
        ignored = {"messages", "tools", "tool_choice", "max_tokens", "max_completion_tokens"}
        same_options = all(
            payload.get(key) == self.previous.get(key)
            for key in (payload.keys() | self.previous.keys()) - ignored
        )
        same_tools = "tools" not in payload or payload["tools"] == self.previous.get("tools")
        if (self.prompt_tokens is not None and same_options and same_tools
                and messages[:len(previous)] == previous):
            return self.prompt_tokens + utf8_size(messages[len(previous):])
        return utf8_size(payload)


def room(
    payload: dict[str, Any], *, byte_limit: int | None, window_tokens: int | None,
    counter: Counter,
) -> float:
    """Conservative space for additional ASCII reply bytes; negatives cannot fit."""
    wire_room = (byte_limit - len(json.dumps(payload, ensure_ascii=True).encode())
                 if byte_limit is not None else float("inf"))
    if window_tokens is None:
        return wire_room
    output = int(payload.get("max_tokens", payload.get("max_completion_tokens", 0)))
    token_room = window_tokens - FRAMING_TOKENS - output - counter.estimate(payload)
    return min(wire_room, token_room)


def byte_limit(explicit: int | None, window_tokens: int | None = None) -> int | None:
    # JSON escaping can expand UTF-8 bytes. This is a wire-size guard, not a
    # conversion to tokens; room() separately enforces the estimated token budget.
    return explicit if explicit is not None else (
        window_tokens * 6 if window_tokens is not None else None
    )
