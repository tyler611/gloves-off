"""Derived AGY terminal/tool observations; never retain vendor reasoning or logs."""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from glovesoff import agy_isolation as isolation
from glovesoff import cli_source
from glovesoff.transport import Usage


def _integer(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def _nonfinite(value: str) -> None:
    raise ValueError("nonfinite JSON value")


def diagnostic_codes(text: str) -> tuple[str, ...]:
    """Only fixed classifications, never vendor text or account identifiers."""
    lowered = text.lower()
    markers = {
        "eligibility_failed": "eligibility check failed",
        "dns_failed": "lookup ",
        "tls_failed": "tls",
        "certificate_failed": "certificate",
        "permission_denied": "operation not permitted",
        "permission_denied_text": "permission denied",
        "auth_expired": "expired",
        "auth_refresh": "refresh",
        "auth_required": "not authenticated",
        "connection_refused": "connection refused",
        "quota": "quota",
        "timeout": "timed out",
        "auth_load": "failed to load",
    }
    return tuple(sorted(code for code, marker in markers.items() if marker in lowered))


def log_diagnostics(path: Path) -> dict[str, Any]:
    """Classify a bounded log tail before deletion; never retain arbitrary vendor text."""
    ceiling = 262_144
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1):
                return {"status": "unsafe_file"}
            source.seek(max(0, info.st_size - ceiling))
            data = source.read(ceiling)
    except FileNotFoundError:
        return {"status": "missing"}
    except OSError:
        return {"status": "unavailable"}
    # Only native error/warning headers. Source, prompts and reasoning can also be
    # present in vendor logs; they must not supply arbitrary diagnostic strings.
    lines = [line for line in data.decode(errors="replace").splitlines()
             if re.match(r"^[EW]\d{4} \d{2}:\d{2}:\d{2}\.", line)]
    errors = "\n".join(lines)
    codes = set(diagnostic_codes(errors))
    for code, marker in {
        "empty_response": "empty response", "no_content": "no content",
        "no_response": "no response", "context_length": "context length",
        "output_limit": "max output tokens", "generation_error": "generating and executing",
    }.items():
        if marker in errors.lower():
            codes.add(code)
    return {
        "status": "classified", "bytes": info.st_size, "scanned_bytes": len(data),
        "truncated": info.st_size > ceiling, "error_warning_lines": len(lines),
        "codes": sorted(codes),
        "http_statuses": sorted({int(value) for value in
                                 re.findall(r"\bError ([45]\d{2}), Message:", errors)}),
        "rpc_codes": sorted(set(re.findall(
            r"\bcode = (ResourceExhausted|InvalidArgument|Unavailable|Internal|"
            r"DeadlineExceeded|Unauthenticated|PermissionDenied|Cancelled)\b", errors,
        ))),
    }


def final_json(text: str) -> str:
    """Unwrap only a sole JSON fence; never extract an object from surrounding prose."""
    stripped = text.strip()
    match = re.fullmatch(r"```(?:json)?[ \t]*\n(.*?)\n```", stripped, flags=re.DOTALL)
    payload = match.group(1) if match else stripped
    # Refuse duplicate keys/nonfinite values before shared schema validation.
    value = json.loads(payload, object_pairs_hook=_unique, parse_constant=_nonfinite)
    return json.dumps(value, allow_nan=False)


@dataclass(frozen=True)
class Parsed:
    final: str
    usage: Usage
    errors: tuple[str, ...]
    reads: tuple[str, ...]
    tool_errors: int
    tool_steps: int
    counters: dict[str, int | None]
    terminal_status: str
    error_steps: int
    denied_actions: int = 0
    unexpected_tools: tuple[str, ...] = ()
    web_searches: int = 0


def parse(raw: bytes, work: Path, model: str, *, web: bool = False) -> Parsed:
    """`model` is the one this run requested; the init event must report exactly it.

    `web` is whether this run offered search; without it a search refuses the run.
    """
    errors: set[str] = set()
    if not raw.endswith(b"\n"):
        errors.add("partial_stream")
    initialized = terminals = user_turns = 0
    conversation = ""
    final = ""
    counters: dict[str, int | None] = {}
    steps: dict[int, tuple[str, str]] = {}
    reads: set[str] = set()
    tool_errors = tools = searches = 0
    terminal_status = "missing"
    error_steps = denied = 0
    unexpected: list[str] = []
    for line in raw.splitlines():
        try:
            event = json.loads(line, object_pairs_hook=_unique, parse_constant=_nonfinite)
        except (ValueError, UnicodeError, RecursionError):
            errors.add("malformed_event")
            continue
        if not isinstance(event, dict):
            errors.add("malformed_event")
            continue
        if terminals:
            errors.add("after_terminal")
        kind = event.get("event")
        value = event.get(kind) if isinstance(kind, str) else None
        if not isinstance(value, dict):
            errors.add("malformed_event")
            continue
        if kind == "init":
            initialized += 1
            conversation = event.get("conversation_id", "")
            if (
                initialized != 1
                or not isinstance(conversation, str)
                or not conversation
                or value.get("cwd") != str(work)
                or not model
                or value.get("model") != model
                or value.get("agent") != isolation.AGENT
                or value.get("permission_mode") != "request-review"
            ):
                errors.add("init_mismatch")
            # init.tools is the vendor registry, not the applied custom-agent tools.
        elif kind == "step_update":
            if initialized != 1 or value.get("conversation_id") != conversation:
                errors.add("conversation_mismatch")
            index = _integer(value.get("step_index"))
            state, step = value.get("state"), value.get("step_type")
            if (
                index is None
                or state not in ("ACTIVE", "DONE", "ERROR")
                or step not in ("user_input", "agent_response", "tool", "error_message")
            ):
                errors.add("unknown_step")
                continue
            previous = steps.get(index)
            if previous and (previous[0] != step or previous[1] != "ACTIVE"):
                errors.add("step_lifecycle")
            steps[index] = (step, state)
            if step == "error_message":
                # Installed 1.2.2, 1.2.11 and 1.5.12 emit this when the provider returns no
                # content.
                # It carries no error text in the observed stream. Classify the
                # vendor failure without treating it as a benign lifecycle step.
                errors.add("vendor_error_step")
                if state != "ACTIVE":
                    error_steps += 1
            if step == "user_input" and state == "DONE":
                user_turns += 1
            if step == "tool":
                info = value.get("tool_info", {})
                name = value.get("tool_name")
                if not isinstance(info, dict) or name not in isolation.tools(web):
                    errors.add("unexpected_tool")
                    # Keep only a bounded identifier so a vendor tool change can be named
                    # later; anything else is reduced to a fixed classification.
                    label = (
                        name if isinstance(name, str)
                        and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name) else "unrecognized"
                    )
                    if label not in unexpected and len(unexpected) < 8:
                        unexpected.append(label)
                    continue
                if state in ("DONE", "ERROR"):
                    tools += 1
                    if info.get("error") or state == "ERROR":
                        tool_errors += 1
                    elif name == isolation.SEARCH_TOOL:
                        searches += 1  # Counted only; a query is private model text.
                    elif name == "read_file":
                        # A headless denial is also DONE without an error; its path is
                        # still checked, so an outside target cannot pass as a read.
                        parameters = info.get("parameters", {})
                        path = (
                            parameters.get("Path")
                            if isinstance(parameters, dict)
                            else None
                        )
                        if isinstance(path, str):
                            try:
                                relative = Path(path).relative_to(work)
                                if (
                                    relative.parts
                                    and relative.parts[0] in ("current", "base")
                                    and ".." not in relative.parts
                                ):
                                    reads.add(relative.as_posix())
                                elif relative.as_posix() != cli_source.INDEX:
                                    errors.add("outside_source_read")
                            except ValueError:
                                errors.add("outside_source_read")
                if value.get("subagent_info"):
                    errors.add("unexpected_delegation")
        elif kind == "result":
            terminals += 1
            status = value.get("status")
            terminal_status = status if status in (
                "SUCCESS", "ERROR", "CANCELLED", "TIMEOUT",
            ) else "unknown"
            if initialized != 1 or value.get("conversation_id") != conversation:
                errors.add("conversation_mismatch")
            if value.get("status") != "SUCCESS" or value.get("error"):
                errors.add("vendor_error")
                if isinstance(value.get("error"), str):
                    errors.update(diagnostic_codes(value["error"]))
            if type(value.get("num_turns")) is not int or value["num_turns"] != 1:
                errors.add("user_turn_count")
            # 1.5.10+ lists permissions headless mode auto-denied, then ends the turn.
            denials = value.get("denied_actions", [])
            if not isinstance(denials, list) or not all(isinstance(d, dict) for d in denials):
                errors.add("malformed_event")
            else:
                denied += len(denials)
            response = value.get("response")
            if not isinstance(response, str) or not response.strip():
                errors.add("missing_final")
            else:
                final = response
            usage = value.get("usage", {})
            if isinstance(usage, dict):
                counters = {
                    key: _integer(usage.get(key))
                    for key in (
                        "input_tokens",
                        "output_tokens",
                        "thinking_tokens",
                        "cache_read_tokens",
                        "total_tokens",
                    )
                }
        else:
            errors.add("unknown_event")
    if initialized != 1 or terminals != 1 or user_turns != 1:
        errors.add("incomplete_lifecycle")
    if any(state == "ACTIVE" for _, state in steps.values()):
        errors.add("unfinished_step")
    usage = (
        Usage(
            prompt_tokens=counters.get("input_tokens"),
            completion_tokens=counters.get("output_tokens"),
            reasoning_tokens=counters.get("thinking_tokens"),
        )
        if terminals == 1
        else Usage()
    )
    return Parsed(
        final if not errors else "",
        usage,
        tuple(sorted(errors)),
        tuple(sorted(reads)),
        tool_errors,
        tools,
        counters if terminals == 1 else {},
        terminal_status if terminals == 1 else "unknown",
        error_steps,
        denied,
        tuple(unexpected),
        searches,
    )
