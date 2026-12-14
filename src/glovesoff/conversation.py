"""Turn the caller's last relevant exchange into a review, without reading chat history."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Any

from glovesoff import config, hosts, panel

#: What a user calls the thing they point at: "gloves off on this plan", "... on the fix".
_OBJECT = (r"(?:(?:this|that)(?:\s+(?:{0}))?|(?:the|my|your)\s+(?:{0}))".format(
    "plan|proposal|change|changes|edit|edits|fix|diff|code|commit|pr|answer|"
    "recommendation|idea|approach|design|spec|doc|draft|patch|migration"))
#: Dictation writes the name as two words, one word or with a hyphen. "On" may be left out.
_NAME = r"[$/]?gloves[ \t-]?off"
#: "Use Gloves Off", alone or "for the review", names the tool, so it is a request.
#: "Take the gloves off" alone is ordinary speech, so that form has to name its target. A
#: remark such as "the gloves are off now" matches none of these.
_DIRECT = re.compile(
    rf"(?:please\s+)?(?:{_NAME}(?:\s+(?:on\s+)?{_OBJECT})?"
    rf"|take\s+the\s+gloves\s+off\s+on\s+{_OBJECT}"
    rf"|use\s+{_NAME}(?:\s+(?:for\s+(?:the|this|a)\s+review"
    rf"|(?:on|to\s+review)\s+{_OBJECT}))?)(?:\s+please)?[.!]?", re.I,
)
_NAMED = re.compile(
    rf"(?:please +)?{_NAME}(?: +(?:on +)?{_OBJECT})? +with +([a-z0-9_-]+)"
    r"(?: +(?:using|via|on) +(native|pi))?[.!]?", re.I | re.ASCII,
)
_LEADING = re.compile(
    r"\b(?:i (?:think|suspect|believe|recommend)|my (?:diagnosis|verdict|fix)|"
    r"the (?:root )?cause is|the bug is|you should (?:approve|reject))\b", re.I,
)
_FIELDS = ("goal", "requirements", "observations", "paths")


@dataclass(frozen=True)
class Named:
    """An untrusted selection. Only a verified host signature supplies authority."""

    name: str
    engine: str
    packet_digest: str
    signature: str

    def reviewer(self, operator: Mapping[str, Any]) -> str:
        # Count even disabled and unavailable matches. Never transfer a name to
        # another account because a route went offline or became ineligible.
        alias = self.name.lower()
        matches = []
        for lens in panel.catalog(operator).values():
            if not panel.configured(operator, lens):
                continue
            if (lens.name.lower() == alias
                    or (lens.transport in hosts.RIVAL_TRANSPORTS
                        and lens.transport.removesuffix("_cli") == alias)
                    or (alias == "gemini" and lens.family == "gemini")):
                matches.append(lens)
        if len(matches) != 1:
            if not panel.set_up(operator):
                raise config.ConfigError(panel.NOT_SET_UP)
            raise config.ConfigError("Unknown or ambiguous name. Specify one reviewer ID.")
        lens = matches[0]
        expected = {"gemini": "agy_cli", "agy": "agy_cli", "codex": "codex_cli",
                    "claude": "claude_cli"}.get(alias, lens.transport)
        if (lens.transport not in hosts.RIVAL_TRANSPORTS or lens.transport != expected
                or (lens.transport == "agy_cli" and lens.family != "gemini")):
            raise config.ConfigError("Named chat requires the exact subscription route")
        return lens.name


@dataclass(frozen=True)
class Request:
    target: str | None = None
    kind: str | None = None
    text: str | None = None
    with_code: bool = False
    plan_only: bool = False
    focus: str | None = None
    named: Named | None = None


def _string(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise config.ConfigError("Supply nonempty text for the selected target and facts")
    return value


def _brief(data: dict[str, Any]) -> str | None:
    lines = []
    for key, label in zip(_FIELDS, ("Goal", "Requirement", "Observed", "Evidence path"),
                          strict=True):
        if key not in data:
            continue
        items = [data[key]] if key == "goal" else data[key]
        if not isinstance(items, list):
            raise config.ConfigError(f"{key} must be a list")
        for item in items:
            value = _string(item).strip()
            if key == "paths":
                path = PurePosixPath(value)
                if (path.is_absolute() or ".." in path.parts or ".git" in path.parts
                        or not value.isprintable() or str(path) != value):
                    raise config.ConfigError("Use repository-relative evidence paths")
            elif _LEADING.search(value):
                raise config.ConfigError("Keep diagnoses and proposed fixes out of the brief")
            lines.append(f"{label} · {' '.join(value.split())}")
    return "\n".join(lines) or None


def resolve(data: Any) -> Request | dict[str, Any]:
    """The host supplies plausible targets of the current request, never a transcript."""
    if not isinstance(data, dict):
        raise config.ConfigError("Expected a chat request object")
    invocation = _string(data.get("invocation")).strip()
    match = _NAMED.fullmatch(invocation)
    if not match and not _DIRECT.fullmatch(invocation):
        return {"outcome": "discussion", "dispatched": False}
    named = None
    if match:
        data = dict(data)
        signature = data.pop("signature", "")
        if not isinstance(signature, str) or (
            signature and not re.fullmatch("[0-9a-f]{128}", signature)
        ):
            raise config.ConfigError("Invalid named request signature")
        digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        named = Named(match[1], (match[2] or "auto").lower(), digest, signature)
    if data.keys() - {"invocation", "targets", *_FIELDS}:
        raise config.ConfigError("Use only invocation, targets, goal, requirements, "
                                 "observations and paths")
    targets = data.get("targets", [])
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise config.ConfigError("Supply a list of plausible targets")
    if len(targets) != 1:
        return {"outcome": "clarify", "dispatched": False,
                "question": "Which item should I review?" if not targets else
                "Which of the possible targets did you mean?"}
    return replace(_target(targets[0], data), named=named)


def _target(item: dict[str, Any], data: dict[str, Any]) -> Request:
    kind = _string(item.get("kind"))
    brief = _brief(data)
    if kind in ("text", "proposal") and item.keys() == {"kind", "text"}:
        if kind == "text" and data.get("paths"):
            raise config.ConfigError("Text-only reviews cannot reference project files")
        return Request(text=_string(item["text"]), with_code=kind == "proposal", focus=brief)
    if kind == "changes" and item.keys() == {"kind"}:
        return Request(kind="diff", focus=brief)
    if (kind in ("plan", "plan-only", "code", "commit", "range")
            and item.keys() == {"kind", "path"}):
        if kind == "plan-only" and data.get("paths"):
            raise config.ConfigError("A plan-only review cannot include supporting files")
        return Request(target=_string(item["path"]),
                       kind="plan" if kind == "plan-only" else kind,
                       plan_only=kind == "plan-only", focus=brief)
    raise config.ConfigError("Choose a single valid target. No fallback to working changes.")
