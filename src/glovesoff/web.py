"""One operator-owned switch for reviewer web search, and which reviewers have it.

Only the vendor's own search is ever offered. No reviewer can open an address it chooses,
because source under review can carry instructions, and an address is a way to send text to
whoever wrote them. Queries go to the vendor that already received the captured source.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from glovesoff import config

ON, OFF, UNAVAILABLE = "search", "off", "unavailable"
# Native subscription reviewers whose search was measured without any other new access.
# Muse Code's is unmeasured. Pi and API reviewers have no search tool to turn on.
TRANSPORTS = frozenset({"agy_cli", "claude_cli", "codex_cli"})


def enabled(settings: Mapping[str, Any]) -> bool:
    """On unless the operator turned it off. A reviewed project cannot decide."""
    value = settings.get("web_search", True)
    if not isinstance(value, bool):
        raise config.ConfigError("'web_search' must be true or false")
    return value


def state(settings: Mapping[str, Any], transport: str, engine: str) -> str:
    if engine != "native" or transport not in TRANSPORTS:
        return UNAVAILABLE
    return ON if enabled(settings) else OFF


def label(value: str) -> str:
    return {
        ON: "web search on",
        OFF: "web search off",
        UNAVAILABLE: "no web search",
    }[value]
