"""In-process helper for a trusted host. Never expose this function as an agent tool.

The host owns the authenticated user-event channel, its one-shot event store and
the private signing operation. No keys or trust decisions come from Gloves Off tools.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from glovesoff import chat_review, config, conversation


@dataclass(frozen=True)
class UserRequest:
    """Host-owned snapshot of one explicit user action and its selected inputs."""

    host: str
    repository: str
    packet: dict[str, Any]
    capture: str
    reviewer: str
    account: str
    model: str
    engine: str
    warning: str
    drop_families: tuple[str, ...] = ()
    tracked_only: bool = False


async def dispatch(
    *,
    take_user_request: Callable[[], UserRequest | None],
    start_review: Callable[..., Awaitable[dict[str, Any]]],
    sign: Callable[[bytes], bytes],
) -> dict[str, Any]:
    """Consume one authenticated event before preview. Never retry or accept caller text.

    take_user_request must atomically claim a fresh, direct human instruction.
    start_review must use a private connection to the trusted Gloves Off installation.
    """
    request = take_user_request()
    if request is None or "signature" in request.packet:
        raise config.ConfigError("A fresh direct user event is required")
    packet = deepcopy(request.packet)
    resolved = conversation.resolve(packet)
    if (isinstance(resolved, dict) or not resolved.named
            or request.host not in chat_review.CALLERS):
        raise config.ConfigError("Expected a direct named request with one target")
    args = {"repo": request.repository, "host": request.host,
            "tracked_only": request.tracked_only, "drop_families": list(request.drop_families)}
    preview = await start_review(**args, chat=deepcopy(packet), preview=True)
    challenge = preview.get("named_challenge")
    rows = preview.get("reviewers")
    if (not isinstance(challenge, str) or not challenge
            or preview.get("named_packet_sha256") != resolved.named.packet_digest
            or preview.get("repository") != request.repository
            or preview.get("capture") != request.capture
            or preview.get("tracked_only") != request.tracked_only
            or not isinstance(rows, list) or len(rows) != 1):
        raise config.ConfigError("No matching named preview for the authorized inputs")
    row = rows[0]
    if (row["id"] != request.reviewer or row["account"] != request.account
            or row["model"] != request.model or row["warning"] != request.warning
            or row["engine_policy"] != resolved.named.engine or row["engine"] != request.engine
            or row["billing"] != "subscription" or row["selection"] != "automatic"):
        raise config.ConfigError("Preview differs from the authorized reviewer or engine")
    packet["signature"] = sign(chat_review.DOMAIN + challenge.encode()).hex()
    return await start_review(**args, chat=packet, chat_request=challenge)
