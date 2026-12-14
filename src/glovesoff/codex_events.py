"""Bounded Codex JSONL observations, not a complete native tool receipt ledger."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from glovesoff import findings
from glovesoff.transport import Usage

# Codex 0.178.0 began reporting calls that have no richer item as `tool_call`, by name only.
# Nearly all models run commands through `exec`, so these appear in almost every review.
# These are the tools 0.180.0 offers under the fixed command, except the file editor:
# `apply_patch` and any unlisted tool still refuse the run. Commands stay read-only through
# the permission profile, as they do for `command_execution`.
TOOL_CALLS = frozenset(
    {
        "exec",
        "wait",
        "exec_command",
        "write_stdin",
        "sleep",
        "tool_search",
        "send_message_to_user_async",
        "request_user_input_async",
    }
)
_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def _name(value: Any) -> str:
    """A bounded identifier; anything else could be private text."""
    return value if isinstance(value, str) and _NAME.fullmatch(value) else "unnamed"


def known_tool_call(item: dict[str, Any]) -> bool:
    tool = item.get("tool")
    return item.get("type") == "tool_call" and isinstance(tool, str) and tool in TOOL_CALLS


def integer(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


@dataclass(frozen=True)
class Parsed:
    valid: bool
    final: str
    usage: Usage
    observed_commands: int
    completed_turns: int
    agent_messages: int
    errors: tuple[str, ...]
    failed_command_exit_codes: tuple[int, ...] = ()
    unknown_items: tuple[str, ...] = ()
    web_searches: int = 0


def parse(raw: bytes, *, web: bool = False) -> Parsed:
    """`web` is whether this run offered search; without it a search item refuses the run."""
    errors: set[str] = set()
    unknown: set[str] = set()
    if not raw.endswith(b"\n"):
        errors.add("partial_stream")
    thread = started = completed = commands = searches = 0
    messages: list[str] = []
    states: dict[str, tuple[str, str]] = {}
    failed_command_exit_codes: list[int] = []
    usage = Usage()
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            errors.add("malformed_event")
            continue
        if not isinstance(event, dict):
            errors.add("malformed_event")
            continue
        kind = event.get("type")
        if completed:
            errors.add("after_terminal")
        if kind == "thread.started":
            thread += 1
            if thread != 1 or started or not isinstance(event.get("thread_id"), str):
                errors.add("thread_lifecycle")
        elif kind == "turn.started":
            started += 1
            if thread != 1 or started != 1:
                errors.add("turn_lifecycle")
        elif kind == "turn.completed":
            completed += 1
            if thread != 1 or started != 1:
                errors.add("turn_lifecycle")
            counters = event.get("usage")
            if isinstance(counters, dict):
                # Codex input_tokens already includes cached_input_tokens.
                usage = Usage(
                    prompt_tokens=integer(counters.get("input_tokens")),
                    completion_tokens=integer(counters.get("output_tokens")),
                )
        elif kind in ("error", "turn.failed"):
            errors.add("vendor_error")
        elif kind in ("item.started", "item.updated", "item.completed"):
            if thread != 1 or started != 1:
                errors.add("item_lifecycle")
            item = event.get("item")
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                errors.add("malformed_item")
                continue
            item_id, item_type = item["id"], item.get("type")
            if not isinstance(item_type, str) or (
                item_type
                not in ("agent_message", "reasoning", "command_execution", "todo_list")
                and not known_tool_call(item)
                and not (web and item_type == "web_search")
            ):
                if item_type == "error":
                    errors.add("vendor_error")
                    continue
                errors.add("unknown_item")
                name = _name(item_type)
                if item_type == "tool_call":
                    name += ":" + _name(item.get("tool"))
                if len(unknown) < 16:
                    unknown.add(name)
                continue
            previous = states.get(item_id)
            if previous and (
                previous[0] != item_type
                or previous[1] == "item.completed"
                or kind == "item.started"
            ):
                errors.add("item_lifecycle")
            if kind == "item.updated" and previous is None:
                errors.add("item_lifecycle")
            states[item_id] = (item_type, kind)
            if kind == "item.completed":
                if item_type == "agent_message":
                    text = item.get("text")
                    if isinstance(text, str):
                        messages.append(text)
                    else:
                        errors.add("malformed_message")
                elif item_type == "web_search":
                    # Counted only. A query is model text and stays private, like commands.
                    searches += 1
                elif item_type == "command_execution":
                    commands += 1
                    status, code = item.get("status"), item.get("exit_code")
                    if status not in ("completed", "failed") or type(code) is not int:
                        errors.add("malformed_command")
                    elif status == "failed" or code != 0:
                        # A no-match search or a diff can exit 1 normally. This is an
                        # observed command outcome, not a broken stream or missing final.
                        # Preserve only the code; command text/output remain private.
                        failed_command_exit_codes.append(code)
        else:
            errors.add("unknown_event")
    if thread != 1 or started != 1 or completed != 1 or not messages:
        errors.add("incomplete_lifecycle")
    if any(state != "item.completed" for _, state in states.values()):
        errors.add("incomplete_item")
    # The measured Codex CLI versions drop message phase in exec JSONL. Its final_message
    # and SDK select the last completed agent message, including when earlier
    # commentary happens to be JSON. Never infer finality from JSON object keys.
    return Parsed(
        not errors,
        messages[-1] if messages and not errors else "",
        usage if completed == 1 else Usage(),
        commands,
        completed,
        len(messages),
        tuple(sorted(errors)),
        tuple(failed_command_exit_codes),
        tuple(sorted(unknown)),
        searches,
    )


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def schema(purpose: str) -> dict[str, Any]:
    """Strict vendor schema; shared parsers still validate the actual final answer."""
    text = {"type": "string"}
    if purpose == "recruitment":
        texts = {"type": "array", "items": text, "maxItems": 64}
        return _object(
            {
                "answer": _object(
                    {
                        "outcome": {"type": "string", "enum": ["answered", "unresolved"]},
                        "summary": text,
                        "evidence": texts,
                        "counter_evidence": texts,
                        "uncertainty": text,
                    }
                )
            }
        )
    if purpose != "discovery":
        raise ValueError("unsupported Codex investigation purpose")
    location = {
        "file": text,
        "start": {"type": "integer", "minimum": 1},
        "end": {"type": "integer", "minimum": 1},
    }
    anchors = []
    for kind in findings.ANCHOR_KINDS:
        fields: dict[str, Any] = {"kind": {"type": "string", "enum": [kind]}}
        if kind in ("code", "diff"):
            fields.update(location)
        if kind == "diff":
            fields["diff_side"] = {"type": "string", "enum": list(findings.DIFF_SIDES)}
        if kind == "plan":
            fields["plan_section"] = text
        anchors.append(_object(fields))
    return _object(
        {
            "findings": {
                "type": "array",
                "items": _object(
                    {
                        "claim": text,
                        "failure_scenario": text,
                        "severity": {"type": "string", "enum": list(findings.SEVERITIES)},
                        "confidence": {"type": "string", "enum": list(findings.CONFIDENCES)},
                        "anchor": {"anyOf": anchors},
                    }
                ),
            }
        }
    )
