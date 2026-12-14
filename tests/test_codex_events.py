"""Fail closed on ambiguous vendor output without retaining its private transcript."""

import json

import pytest

from glovesoff import codex_events


def events(*middle, usage=None):
    return [
        {"type": "thread.started", "thread_id": "synthetic"},
        {"type": "turn.started"},
        *middle,
        {
            "type": "item.completed",
            "item": {"id": "final", "type": "agent_message", "text": '{"findings": []}'},
        },
        {
            "type": "turn.completed",
            "usage": usage
            or {"input_tokens": 100, "cached_input_tokens": 80, "output_tokens": 12},
        },
    ]


def encode(rows):
    return ("\n".join(json.dumps(row) for row in rows) + "\n").encode()


def test_final_with_commentary_and_reasoning_keeps_only_final():
    result = codex_events.parse(
        encode(
            events(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "comment",
                        "type": "agent_message",
                        "text": "PRIVATE-COMMENTARY",
                    },
                },
                {
                    "type": "item.completed",
                    "item": {"id": "thought", "type": "reasoning", "text": "PRIVATE-REASONING"},
                },
            )
        )
    )
    assert result.valid
    assert result.final == '{"findings": []}'
    assert result.usage.prompt_tokens == 100  # Cached input is already included.
    assert result.usage.completion_tokens == 12
    assert result.usage.cost_usd is None
    assert "PRIVATE" not in repr(result)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda r: [],
        lambda r: r[:-1],
        lambda r: r[1:],
        lambda r: [r[0], *r],
        lambda r: [*r, r[-1]],
        lambda r: [*r[:2], r[-2], *r[2:]],
        lambda r: [*r, {"type": "future.event"}],
        lambda r: [*r[:2], {"type": "error", "message": "PRIVATE"}, *r[2:]],
        lambda r: [*r[:2], {"type": "turn.failed", "error": {"message": "PRIVATE"}}, *r[2:]],
        lambda r: [
            *r[:2],
            {
                "type": "item.completed",
                "item": {"id": "err", "type": "error", "message": "PRIVATE"},
            },
            *r[2:],
        ],
        lambda r: [
            *r[:2],
            {"type": "item.completed", "item": {"id": "future", "type": "unknown"}},
            *r[2:],
        ],
        lambda r: [
            *r[:2],
            {
                "type": "item.started",
                "item": {"id": "cmd", "type": "command_execution", "status": "in_progress"},
            },
            *r[2:],
        ],
        lambda r: [
            *r[:2],
            {
                "type": "item.completed",
                "item": {
                    "id": "cmd",
                    "type": "command_execution",
                    "status": "failed",
                    "exit_code": None,
                },
            },
            *r[2:],
        ],
        lambda r: [
            *r[:2],
            {
                "type": "item.completed",
                "item": {
                    "id": "cmd",
                    "type": "command_execution",
                    "status": "completed",
                    "exit_code": False,
                },
            },
            *r[2:],
        ],
        lambda r: [
            *r[:2],
            {
                "type": "item.completed",
                "item": {"id": "write", "type": "file_change", "status": "completed"},
            },
            *r[2:],
        ],
        lambda r: [
            *r[:2],
            {"type": "item.completed", "item": {"id": "cmd", "type": "mcp_tool_call"}},
            *r[2:],
        ],
        lambda r: [*r[:2], {"type": "item.updated", "item": []}, *r[2:]],
        lambda r: [
            *r,
            {
                "type": "item.completed",
                "item": {"id": "late", "type": "reasoning", "text": "PRIVATE"},
            },
        ],
    ],
)
def test_ambiguous_or_failed_lifecycle_is_not_usable(mutation):
    result = codex_events.parse(encode(mutation(events())))
    assert not result.valid
    assert "PRIVATE" not in repr(result)


@pytest.mark.parametrize("raw", [b"", b"{}", b"[]\n", b"null\n", b"invalid\n", b"\xff\n"])
def test_malformed_stream(raw):
    assert not codex_events.parse(raw).valid


def test_partial_line_is_not_a_complete_stream():
    assert not codex_events.parse(encode(events()).rstrip(b"\n")).valid


def test_usage_survives_invalid_event_but_duplicate_terminals_are_unknown():
    rows = events({"type": "error", "message": "private failure"})
    result = codex_events.parse(encode(rows))
    assert not result.valid and result.usage.prompt_tokens == 100
    duplicate = codex_events.parse(encode([*rows, rows[-1]]))
    assert duplicate.usage.prompt_tokens is None


@pytest.mark.parametrize(
    "usage",
    [
        {"input_tokens": True, "output_tokens": -1},
        {"input_tokens": "10"},
        {"unknown": 3},
    ],
)
def test_missing_or_wrong_usage_stays_unknown(usage):
    result = codex_events.parse(encode(events(usage=usage)))
    assert result.usage.prompt_tokens is None
    assert result.usage.completion_tokens is None


def test_observed_commands_do_not_claim_complete_receipts():
    item = {"id": "cmd", "type": "command_execution", "status": "in_progress"}
    result = codex_events.parse(
        encode(
            events(
                {"type": "item.started", "item": item},
                {
                    "type": "item.completed",
                    "item": {
                        **item,
                        "status": "completed",
                        "exit_code": 0,
                        "command": "PRIVATE-COMMAND",
                        "aggregated_output": "PRIVATE-OUTPUT",
                    },
                },
            )
        )
    )
    assert result.valid and result.observed_commands == 1
    assert "PRIVATE" not in repr(result)


@pytest.mark.parametrize(
    "status, code", [("completed", 1), ("failed", 1), ("failed", 2), ("failed", -9)]
)
@pytest.mark.parametrize("vendor_error", [False, True])
def test_command_outcomes_preserve_final_without_hiding_vendor_errors(
    status, code, vendor_error,
):
    command = {
        "type": "item.completed",
        "item": {
            "id": "search", "type": "command_execution", "status": status, "exit_code": code,
            "command": "rg PRIVATE-NO-MATCH current/", "aggregated_output": "PRIVATE-OUTPUT",
        },
    }
    middle = [command]
    if vendor_error:
        middle.append({"type": "error", "message": "PRIVATE-ERROR"})
    result = codex_events.parse(encode(events(*middle)))
    assert result.valid is not vendor_error
    assert result.final == ("" if vendor_error else '{"findings": []}')
    assert result.failed_command_exit_codes == (code,)
    assert result.observed_commands == 1
    assert result.errors == (("vendor_error",) if vendor_error else ())
    assert "PRIVATE" not in repr(result)


@pytest.mark.parametrize(
    "status, code", [("in_progress", 0), ("unknown", 0), ("completed", "1")]
)
def test_malformed_terminal_command_does_not_become_a_soft_failure(status, code):
    command = {
        "type": "item.completed",
        "item": {"id": "cmd", "type": "command_execution", "status": status, "exit_code": code},
    }
    result = codex_events.parse(encode(events(command)))
    assert not result.valid and not result.final
    assert result.errors == ("malformed_command",)
    assert result.failed_command_exit_codes == ()


def test_structured_interim_message_is_not_a_second_final():
    interim = {
        "type": "item.completed",
        "item": {
            "id": "interim",
            "type": "agent_message",
            "text": '{"findings": [{"claim": "Interim hypothesis before inspection"}]}',
        },
    }
    result = codex_events.parse(encode(events(interim)))
    assert result.valid and result.final == '{"findings": []}'
    assert result.agent_messages == 2
    assert "Interim hypothesis" not in repr(result)


def tool_call(item_id, tool, kind="item.completed"):
    return {"type": kind, "item": {"id": item_id, "type": "tool_call", "tool": tool}}


def test_codex_0_180_command_wrapped_in_exec_is_usable():
    # The event order installed Codex 0.180.0 emits: `exec` encloses the command it runs.
    command = {"id": "item_1", "type": "command_execution", "status": "in_progress"}
    result = codex_events.parse(
        encode(
            events(
                tool_call("item_0", "exec", "item.started"),
                {"type": "item.started", "item": command},
                {
                    "type": "item.completed",
                    "item": {**command, "status": "completed", "exit_code": 0},
                },
                tool_call("item_0", "exec"),
                # A direct call without a richer item reports completion only.
                tool_call("item_2", "wait"),
            )
        )
    )
    assert result.valid and result.final == '{"findings": []}'
    assert result.observed_commands == 1
    assert result.errors == () and result.unknown_items == ()


def test_tool_call_without_completion_is_incomplete():
    result = codex_events.parse(encode(events(tool_call("item_0", "exec", "item.started"))))
    assert not result.valid and result.errors == ("incomplete_item",)


@pytest.mark.parametrize(
    "item, name",
    [
        ({"type": "tool_call", "tool": "apply_patch"}, "tool_call:apply_patch"),
        ({"type": "tool_call", "tool": "future_tool"}, "tool_call:future_tool"),
        ({"type": "tool_call", "tool": "PRIVATE text"}, "tool_call:unnamed"),
        ({"type": "tool_call", "tool": ["exec"]}, "tool_call:unnamed"),
        ({"type": "tool_call"}, "tool_call:unnamed"),
        ({"type": "file_change"}, "file_change"),
        ({"type": "PRIVATE text"}, "unnamed"),
        ({"type": None}, "unnamed"),
    ],
)
def test_unknown_items_refuse_and_name_only_the_identifier(item, name):
    row = {"type": "item.completed", "item": {"id": "x", **item, "output": "PRIVATE"}}
    result = codex_events.parse(encode(events(row)))
    assert not result.valid and not result.final
    assert result.errors == ("unknown_item",) and result.unknown_items == (name,)
    assert "PRIVATE" not in repr(result)
