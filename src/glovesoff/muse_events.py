"""Derived Muse Code `exec --json` observations; never retain vendor text or source."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from glovesoff import agy_events, cli_source
from glovesoff import muse_isolation as isolation
from glovesoff.transport import Usage

# Every payload type the measured 1.4.24 stream emitted for the fixed command. Anything else
# fails the run: an unmeasured vendor behaviour is not interpreted.
PAYLOADS = frozenset({
    "runtime.command.accepted",
    "session.run.linked",
    "run.model.configured",
    "turn.input.user",
    "run.lifecycle.started",
    "task.stream.linked",
    "task.lifecycle.proposed",
    "task.lifecycle.accepted",
    "task.lifecycle.scheduled",
    "task.lifecycle.side_effect_intent",
    "task.lifecycle.started",
    "task.lifecycle.status",
    "task.lifecycle.output",
    "task.lifecycle.completed",
    "task.lifecycle.failed",
    "task.lifecycle.rejected",
    "tool.result",
    "run.output.delta",
    "run.usage",
    "run.terminal.completed",
    "run.terminal.failed",
})
MODEL_TASK = "model.meta.response"
TOOL_TASK = "tool.read_file"
_OPERATIONS = {MODEL_TASK: MODEL_TASK, TOOL_TASK: "tool:read_file"}
_UNAVAILABLE = re.compile(r"tool unavailable: unknown tool `([^`\n]{1,256})`")
_LABEL = re.compile(r"[a-z][a-z0-9_.:-]{0,63}")
_COUNTERS = ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens")


def _integer(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _label(value: Any) -> str:
    """A bounded identifier only; vendor text is reduced to a fixed classification."""
    return value if isinstance(value, str) and _LABEL.fullmatch(value) else "unrecognized"


@dataclass(frozen=True)
class Parsed:
    final: str
    usage: Usage
    errors: tuple[str, ...]
    reads: tuple[str, ...]
    tool_calls: int
    tool_errors: int
    refused_tools: tuple[str, ...]
    refused_tool_calls: int
    unexpected: tuple[str, ...]
    counters: dict[str, int | None]
    terminal_status: str
    model_attempt_failures: int
    run_allowance: str
    reported_models: tuple[str, ...]


@dataclass(frozen=True)
class Call:
    """One tool call the model made, as the vendor committed it to its session log."""

    call_id: str
    name: str
    arguments: dict[str, Any] | None


def session_calls(log: bytes) -> tuple[list[list[Call]], tuple[str, ...]]:
    """Committed tool-call batches from the vendor session log, in order.

    The `--json` stream carries no tool arguments; its results name only a `call_id`, which
    the provider chooses and may reuse across turns. The session log's
    `assistant_tool_calls_committed` records hold the exact arguments, one record per model
    response. Measured on 1.4.24 with an inert mock provider.
    """
    batches: list[list[Call]] = []
    errors: set[str] = set()
    for line in log.splitlines():
        try:
            record = json.loads(
                line, object_pairs_hook=agy_events._unique,
                parse_constant=agy_events._nonfinite,
            )
        except (ValueError, UnicodeError, RecursionError):
            errors.add("session_log_malformed")
            continue
        if not isinstance(record, dict):
            errors.add("session_log_malformed")
            continue
        payload = record.get("payload")
        event = payload.get("event") if isinstance(payload, dict) else None
        if (
            record.get("payload_type") != "runtime.session"
            or not isinstance(event, dict)
            or event.get("kind") != "assistant_tool_calls_committed"
        ):
            continue
        items = event.get("tool_calls")
        if not isinstance(items, list):
            errors.add("session_log_malformed")
            continue
        batch: list[Call] = []
        for item in items:
            if not isinstance(item, dict) or not all(
                isinstance(item.get(key), str) for key in ("call_id", "name", "args")
            ):
                errors.add("session_log_malformed")
                break
            try:
                arguments = json.loads(
                    item["args"], object_pairs_hook=agy_events._unique,
                    parse_constant=agy_events._nonfinite,
                )
            except (ValueError, UnicodeError, RecursionError):
                arguments = None
            batch.append(Call(
                item["call_id"], item["name"],
                arguments if isinstance(arguments, dict) else None,
            ))
        if len({call.call_id for call in batch}) != len(batch):
            errors.add("duplicate_call_id")
        batches.append(batch)
    return batches, tuple(sorted(errors))


def _safe_path(path: str) -> bool:
    """No display-ambiguous characters and no parent segments, wherever the path points."""
    return bool(path) and not any(
        char == "`" or ord(char) < 32 or ord(char) == 127 for char in path
    ) and ".." not in path.split("/")


def _index_read(path: str, work: Path) -> bool:
    """Whether a read named the harness's own file index, which is not source."""
    raw = Path(path)
    target = work / cli_source.INDEX
    try:
        return (raw if raw.is_absolute() else work / raw).resolve(strict=True) == (
            target.resolve(strict=True))
    except (OSError, RuntimeError):
        return False


def _source_read(path: str, work: Path) -> str | None:
    """The projected file a successful read named, or None unless it exists in current/base."""
    raw = Path(path)
    candidate = raw if raw.is_absolute() else work / raw
    try:
        resolved = candidate.resolve(strict=True)
        relative = resolved.relative_to(work.resolve(strict=True))
    except (ValueError, OSError, RuntimeError):
        return None
    if (
        len(relative.parts) < 2
        or relative.parts[0] not in ("current", "base")
        or not resolved.is_file()
    ):
        return None
    return relative.as_posix()


def parse(
    raw: bytes, work: Path, model: str, prompt: str, batches: Sequence[Sequence[Call]],
) -> Parsed:
    """`model` and `prompt` are what this run requested; the stream must report them.

    `batches` are the committed tool calls from the session log. Every tool result is
    matched to exactly one of them, and a read's target is taken from that call's
    arguments, never from the result's display text.
    """
    errors: set[str] = set()
    if not raw.endswith(b"\n"):
        errors.add("partial_stream")
    session = command = ""
    counts = {"configured": 0, "input": 0, "started": 0, "usage": 0, "terminal": 0}
    tasks: dict[str, str] = {}
    finished: set[str] = set()
    reads: set[str] = set()
    refused: list[str] = []
    unexpected: list[str] = []
    models: set[str] = set()
    tool_calls = tool_errors = refused_calls = attempt_failures = 0
    totals: dict[str, int | None] = {}
    terminal_status = "missing"
    allowance = "unknown"
    final = ""
    # Tool results between two model responses answer one committed batch.
    groups: list[list[tuple[Any, Any, str]]] = []
    group: list[tuple[Any, Any, str]] = []
    expected_prompt = hashlib.sha256(prompt.encode()).hexdigest()

    def unexpected_label(value: Any) -> None:
        label = _label(value)
        if label not in unexpected and len(unexpected) < 8:
            unexpected.append(label)

    for line in raw.splitlines():
        try:
            record = json.loads(
                line, object_pairs_hook=agy_events._unique,
                parse_constant=agy_events._nonfinite,
            )
        except (ValueError, UnicodeError, RecursionError):
            errors.add("malformed_event")
            continue
        if not isinstance(record, dict):
            errors.add("malformed_event")
            continue
        if counts["terminal"]:
            errors.add("after_terminal")
        kind = record.get("payload_type")
        payload = record.get("payload")
        stream = record.get("stream")
        if (
            record.get("schema_version") != 1
            or record.get("payload_schema_version") != 1
            or not isinstance(payload, dict)
            or not isinstance(stream, dict)
            or stream.get("kind") not in ("session", "exec.usage")
            or not isinstance(stream.get("id"), str)
        ):
            errors.add("malformed_event")
            continue
        if kind not in PAYLOADS:
            errors.add("unknown_event")
            unexpected_label(kind)
            continue
        session = session or stream["id"]
        if stream["id"] != session:
            errors.add("session_mismatch")
        identifier = payload.get("command_id")
        command = command or (identifier if isinstance(identifier, str) else "")
        if identifier != command:
            errors.add("command_mismatch")
        run_stream = payload.get("run_stream")
        if run_stream is not None and (
            not isinstance(run_stream, dict) or run_stream.get("id") != command
        ):
            errors.add("command_mismatch")
        if kind == "run.model.configured":
            counts["configured"] += 1
            reported = payload.get("model_id")
            models.add(_label(reported))
            if payload.get("provider_id") != "meta" or reported != model:
                errors.add("model_mismatch")
        elif kind == "turn.input.user":
            counts["input"] += 1
            text = payload.get("prompt")
            if not isinstance(text, str) or (
                hashlib.sha256(text.encode()).hexdigest() != expected_prompt
            ):
                errors.add("prompt_mismatch")
        elif kind == "run.lifecycle.started":
            counts["started"] += 1
        elif kind.startswith("task.lifecycle."):
            event = payload.get("event")
            task = payload.get("task_id")
            if not isinstance(event, dict) or not isinstance(task, str):
                errors.add("malformed_event")
                continue
            phase = kind.removeprefix("task.lifecycle.")
            if phase == "proposed":
                task_kind = event.get("task_kind")
                if task in tasks or not isinstance(task_kind, str) or not (
                    task_kind in (MODEL_TASK, TOOL_TASK) or task_kind.startswith("tool.")
                ):
                    errors.add("unexpected_task")
                    unexpected_label(task_kind)
                    continue
                tasks[task] = task_kind
                if task_kind == MODEL_TASK and group:
                    groups.append(group)
                    group = []
                continue
            if task not in tasks:
                errors.add("unexpected_task")
                continue
            if tasks[task] not in (MODEL_TASK, TOOL_TASK):
                # Measured: a call to an undeclared tool is proposed, then rejected as an
                # unknown tool and never runs. Any other phase means it ran: fail.
                failure = event.get("failure_kind")
                if (
                    phase == "rejected"
                    and task not in finished
                    and isinstance(failure, dict)
                    and failure.get("bad_args_kind") == "unknown_tool"
                ):
                    finished.add(task)
                else:
                    errors.add("unexpected_tool")
                    unexpected_label(tasks[task].removeprefix("tool."))
                continue
            if phase == "side_effect_intent":
                if event.get("operation") != _OPERATIONS[tasks[task]]:
                    errors.add("unexpected_task")
                    unexpected_label(event.get("operation"))
                if event.get("parent_task_id") is not None:
                    errors.add("unexpected_delegation")
            elif phase == "status":
                details = event.get("details")
                facets = details.get("facets", []) if isinstance(details, dict) else []
                if isinstance(details, dict) and details.get("phase") == "stream_failed":
                    attempt_failures += 1
                if not isinstance(facets, list):
                    errors.add("malformed_event")
            elif phase in ("completed", "failed", "rejected"):
                if task in finished:
                    errors.add("task_lifecycle")
                finished.add(task)
                if phase == "failed" and tasks[task] == MODEL_TASK:
                    errors.add("model_task_failed")
                    reason = event.get("reason")
                    if isinstance(reason, str):
                        errors.update(agy_events.diagnostic_codes(reason))
        elif kind == "tool.result":
            facts = payload.get("correlation_facts")
            text = payload.get("text")
            if not isinstance(text, str):
                errors.add("unrecognized_tool_result")
                continue
            group.append((payload.get("call_id"), facts, text))
            if facts is None:
                # Measured: a call to an undeclared tool never runs; the vendor answers it
                # as unavailable. Counted and named, not treated as an executed tool.
                match = _UNAVAILABLE.match(text)
                if not match:
                    errors.add("unrecognized_tool_result")
                    continue
                refused_calls += 1
                label = _label(match[1])
                if label not in refused and len(refused) < 8:
                    refused.append(label)
                continue
            if not isinstance(facts, dict) or facts.get("tool_name") not in isolation.TOOLS:
                errors.add("unexpected_tool")
                unexpected_label(facts.get("tool_name") if isinstance(facts, dict) else None)
                continue
            tool_calls += 1
        elif kind == "run.usage":
            counts["usage"] += 1
            rows = payload.get("models")
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                errors.add("malformed_event")
                continue
            totals = dict.fromkeys(_COUNTERS, 0)
            for row in rows:
                if row.get("model") != model:
                    errors.add("model_mismatch")
                models.add(_label(row.get("model")))
                for key in _COUNTERS:
                    value = _integer(row.get(key))
                    current = totals[key]
                    totals[key] = None if value is None or current is None else current + value
            for key, name in (
                ("calls", "model_calls"), ("completed_calls", "completed_model_calls"),
                ("failed_calls", "failed_model_calls"),
                ("cancelled_calls", "cancelled_model_calls"),
            ):
                totals[name] = _integer(payload.get(key))
            # 1.5.1 always reports true with an explicit list of child models. An empty list
            # is the same statement as the earlier false: no child ran.
            if payload.get("children_included") is not False and not (
                payload.get("children_included") is True
                and payload.get("children") == {"models": []}
            ):
                errors.add("unexpected_delegation")
            value = payload.get("allowance")
            allowance = (
                "reported" if isinstance(value, dict) and value
                else "absent" if value is None else "unrecognized"
            )
        elif kind.startswith("run.terminal."):
            counts["terminal"] += 1
            status = payload.get("terminal")
            terminal_status = status if status in ("completed", "failed") else "unknown"
            if kind != f"run.terminal.{terminal_status}":
                errors.add("vendor_error")
            if status != "completed":
                errors.add("vendor_error")
                reason = payload.get("reason")
                if isinstance(reason, str):
                    errors.update(agy_events.diagnostic_codes(reason))
            text = payload.get("text")
            if status == "completed" and (not isinstance(text, str) or not text.strip()):
                errors.add("missing_final")
            elif status == "completed" and isinstance(text, str):
                final = text
    if group:
        groups.append(group)
    if len(groups) > len(batches):
        errors.add("unrecognized_tool_result")
    elif len(groups) < len(batches):
        errors.add("unanswered_tool_call")
    for results, batch in zip(groups, batches, strict=False):
        by_id = {call.call_id: call for call in batch}
        if len(by_id) != len(batch):
            errors.add("duplicate_call_id")
        answered: set[str] = set()
        for call_id, facts, text in results:
            call = by_id.get(call_id) if isinstance(call_id, str) else None
            if call is None or call.call_id in answered:
                errors.add("unrecognized_tool_result")
                continue
            answered.add(call.call_id)
            if facts is None:
                match = _UNAVAILABLE.match(text)
                if not match or match[1] != call.name:
                    errors.add("tool_result_mismatch")
                continue
            if not isinstance(facts, dict) or facts.get("tool_name") not in isolation.TOOLS:
                continue  # already failed as unexpected_tool
            path = (call.arguments or {}).get("path")
            if call.name != "read_file" or (path is not None and not isinstance(path, str)):
                errors.add("unrecognized_tool_result")
                continue
            if isinstance(path, str) and not _safe_path(path):
                errors.add("unsafe_read_path")
                continue
            outcome = facts.get("outcome")
            if outcome == "failure":
                # Schema-invalid arguments may carry no path; the tool failed, nothing read.
                tool_errors += 1
            elif outcome == "success" and isinstance(path, str):
                # Second factor only: the whole first line must name exactly this path.
                if text.split("\n", 1)[0] != f"Read text file `{path}`.":
                    errors.add("tool_result_mismatch")
                    continue
                if _index_read(path, work):
                    continue
                source = _source_read(path, work)
                if source is None:
                    errors.add("outside_source_read")
                else:
                    reads.add(source)
            else:
                errors.add("unrecognized_tool_result")
        if answered != set(by_id):
            errors.add("unanswered_tool_call")
    if any(counts[key] != 1 for key in counts):
        errors.add("incomplete_lifecycle")
    if set(tasks) - finished:
        errors.add("unfinished_task")
    return Parsed(
        final if not errors else "",
        Usage(
            prompt_tokens=totals.get("input_tokens"),
            completion_tokens=totals.get("output_tokens"),
            reasoning_tokens=totals.get("reasoning_tokens"),
        ) if counts["usage"] == 1 else Usage(),
        tuple(sorted(errors)),
        tuple(sorted(reads)),
        tool_calls,
        tool_errors,
        tuple(refused),
        refused_calls,
        tuple(unexpected),
        totals if counts["usage"] == 1 else {},
        terminal_status if counts["terminal"] == 1 else "unknown",
        attempt_failures,
        allowance,
        tuple(sorted(models)),
    )
