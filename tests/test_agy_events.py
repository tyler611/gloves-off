"""Malformed or partial vendor streams cannot become clean reviews."""

import copy
import json
import os
from pathlib import Path

import pytest

from glovesoff import agy_events, agy_isolation

WORK = Path("/captured")
MODEL = agy_isolation.MEASURED_MODEL


def events():
    return [
        {
            "event": "init",
            "conversation_id": "one",
            "init": {
                "cwd": str(WORK),
                "agent": agy_isolation.AGENT,
                "model": MODEL,
                "permission_mode": "request-review",
                "tools": ["view_file", "run_command"],
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "one",
                "step_index": 0,
                "state": "DONE",
                "step_type": "user_input",
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "one",
                "step_index": 1,
                "state": "DONE",
                "step_type": "tool",
                "tool_name": "read_file",
                "tool_info": {
                    "name": "read_file",
                    "parameters": {"Path": "/captured/current/app.py"},
                    "output": "2 lines, 31 bytes",
                },
            },
        },
        {
            "event": "result",
            "result": {
                "conversation_id": "one",
                "status": "SUCCESS",
                "response": '{"findings": []}',
                "num_turns": 1,
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 5,
                    "thinking_tokens": 2,
                    "cache_read_tokens": 40,
                    "total_tokens": 105,
                },
            },
        },
    ]


def encode(rows):
    return ("\n".join(json.dumps(row) for row in rows) + "\n").encode()


def test_native_observations_are_separate_from_registry_and_usage():
    parsed = agy_events.parse(encode(events()), WORK, MODEL)
    assert not parsed.errors and parsed.final == '{"findings": []}'
    assert parsed.reads == ("current/app.py",) and parsed.tool_steps == 1
    assert parsed.usage.prompt_tokens == 100 and parsed.usage.cost_usd is None
    assert parsed.counters["cache_read_tokens"] == 40


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_init",
        "missing_terminal",
        "duplicate_terminal",
        "after_terminal",
        "wrong_agent",
        "wrong_model",
        "wrong_workspace",
        "wrong_permission",
        "wrong_conversation",
        "user_turns",
        "no_user",
        "missing_final",
        "failed_final",
        "unknown_tool",
        "unfinished",
        "duplicate_step",
        "outside_read",
        "traversal_read",
        "empty_relative",
        "unknown_step",
        "bad_index",
    ],
)
def test_invalid_lifecycles_and_access_refuse(mutation):
    rows = copy.deepcopy(events())
    if mutation == "missing_init":
        rows.pop(0)
    elif mutation == "missing_terminal":
        rows.pop()
    elif mutation == "duplicate_terminal":
        rows.append(copy.deepcopy(rows[-1]))
    elif mutation == "after_terminal":
        rows.append(copy.deepcopy(rows[1]))
    elif mutation.startswith("wrong_") and mutation != "wrong_conversation":
        key = {
            "wrong_agent": "agent",
            "wrong_model": "model",
            "wrong_workspace": "cwd",
            "wrong_permission": "permission_mode",
        }[mutation]
        rows[0]["init"][key] = "wrong"
    elif mutation == "wrong_conversation":
        rows[-1]["result"]["conversation_id"] = "two"
    elif mutation == "user_turns":
        rows[-1]["result"]["num_turns"] = True
    elif mutation == "no_user":
        rows.pop(1)
    elif mutation == "missing_final":
        rows[-1]["result"]["response"] = ""
    elif mutation == "failed_final":
        rows[-1]["result"]["status"] = "ERROR"
    elif mutation == "unknown_tool":
        rows[2]["step_update"]["tool_name"] = "run_command"
    elif mutation == "unfinished":
        rows[2]["step_update"]["state"] = "ACTIVE"
    elif mutation == "duplicate_step":
        rows.insert(3, copy.deepcopy(rows[2]))
    elif mutation in ("outside_read", "traversal_read", "empty_relative"):
        rows[2]["step_update"]["tool_info"]["parameters"]["Path"] = {
            "outside_read": "/private/secret",
            "traversal_read": "/captured/current/../../secret",
            "empty_relative": "/captured",
        }[mutation]
    elif mutation == "unknown_step":
        rows[2]["step_update"]["step_type"] = "subagent"
    elif mutation == "bad_index":
        rows[2]["step_update"]["step_index"] = True
    parsed = agy_events.parse(encode(rows), WORK, MODEL)
    assert parsed.errors and not parsed.final


UNMEASURED = "gemini-3.5-pro"


# The init event is checked against the model configured for this run, not a constant: an
# unmeasured model runs, and a CLI reporting anything other than what was requested fails.
@pytest.mark.parametrize(
    "configured, reported, valid",
    [
        (MODEL, MODEL, True),
        (UNMEASURED, UNMEASURED, True),
        (UNMEASURED, MODEL, False),
        (MODEL, UNMEASURED, False),
        (UNMEASURED, UNMEASURED + "-lite", False),
        (UNMEASURED, UNMEASURED.upper(), False),
        (UNMEASURED, None, False),
        ("", "", False),
    ],
)
def test_init_model_must_equal_the_configured_model(configured, reported, valid):
    rows = events()
    if reported is None:
        del rows[0]["init"]["model"]
    else:
        rows[0]["init"]["model"] = reported
    parsed = agy_events.parse(encode(rows), WORK, configured)
    assert ("init_mismatch" in parsed.errors) is not valid
    assert (parsed.final == '{"findings": []}') is valid


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"null\n",
        b"[]\n",
        b"{}\n",
        b"{\n",
        b'"text"\n',
        b'{"event":"init","event":"result"}\n',
        b"NaN\n",
    ],
)
def test_malformed_json_never_raises_or_completes(raw):
    parsed = agy_events.parse(raw, WORK, MODEL)
    assert parsed.errors and not parsed.final


def test_partial_last_line_and_duplicate_counters():
    assert "partial_stream" in agy_events.parse(encode(events()).rstrip(), WORK, MODEL).errors
    raw = encode(events()).replace(
        b'"input_tokens": 100', b'"input_tokens": 100,"input_tokens": 1'
    )
    assert "malformed_event" in agy_events.parse(raw, WORK, MODEL).errors


@pytest.mark.parametrize("legacy", ["view_file", "find_by_name", "grep_search", "list_dir"])
def test_tools_retired_by_1_5_10_are_unexpected(legacy):
    # 1.5.10 declares read_file and manage_task only. A step naming anything else is a
    # vendor change that has not been measured, so it fails the run.
    rows = events()
    rows[2]["step_update"]["tool_name"] = legacy
    rows[2]["step_update"]["tool_info"]["name"] = legacy
    parsed = agy_events.parse(encode(rows), WORK, MODEL)
    assert "unexpected_tool" in parsed.errors and not parsed.final
    assert parsed.unexpected_tools == (legacy,)


def test_unexpected_tool_names_are_bounded_identifiers():
    rows = events()
    names = ["Read File; PRIVATE", "x" * 65, *(f"tool_{i}" for i in range(12))]
    template = rows.pop(2)
    for index, name in enumerate(names, start=1):
        row = copy.deepcopy(template)
        row["step_update"]["step_index"] = index
        row["step_update"]["tool_name"] = name
        rows.insert(-1, row)
    parsed = agy_events.parse(encode(rows), WORK, MODEL)
    assert "unexpected_tool" in parsed.errors
    assert parsed.unexpected_tools[0] == "unrecognized"
    assert len(parsed.unexpected_tools) == 8
    assert "PRIVATE" not in repr(parsed)


def test_manage_task_is_the_only_other_measured_tool():
    rows = events()
    rows[2]["step_update"]["tool_name"] = "manage_task"
    rows[2]["step_update"]["tool_info"] = {"name": "manage_task",
                                           "parameters": {"Action": "list"}}
    parsed = agy_events.parse(encode(rows), WORK, MODEL)
    assert not parsed.errors and parsed.tool_steps == 1 and not parsed.reads


def test_headless_denials_are_counted_and_fail_without_a_final():
    # 1.5.10 auto-denies a permission it cannot prompt for, marks the step DONE without an
    # error and ends the turn with an empty response that lists the denied action.
    rows = events()
    rows[2]["step_update"]["tool_info"]["parameters"]["Path"] = "/private/outside.txt"
    del rows[2]["step_update"]["tool_info"]["output"]
    rows[-1]["result"]["response"] = ""
    rows[-1]["result"]["denied_actions"] = [
        {"action": "read_file", "display_name": "ReadFile"}
    ]
    parsed = agy_events.parse(encode(rows), WORK, MODEL)
    assert {"missing_final", "outside_source_read"} <= set(parsed.errors)
    assert parsed.denied_actions == 1 and not parsed.reads


@pytest.mark.parametrize("value", ["read_file", {"action": "read_file"}, [1], True])
def test_malformed_denied_actions_refuse(value):
    rows = events()
    rows[-1]["result"]["denied_actions"] = value
    parsed = agy_events.parse(encode(rows), WORK, MODEL)
    assert "malformed_event" in parsed.errors and not parsed.final


def test_tool_refusal_is_observed_without_discarding_final():
    rows = events()
    rows[2]["step_update"]["state"] = "ERROR"
    rows[2]["step_update"]["tool_info"]["error"] = {"message": "PRIVATE DETAIL"}
    parsed = agy_events.parse(encode(rows), WORK, MODEL)
    assert not parsed.errors and parsed.final and parsed.tool_errors == 1
    assert not parsed.reads and "PRIVATE DETAIL" not in repr(parsed)


@pytest.mark.parametrize("final", ["", '{"findings": []}'])
def test_observed_vendor_error_step_cannot_become_a_successful_review(final):
    rows = events()
    rows[2]["step_update"] = {
        "conversation_id": "one", "step_index": 1, "state": "DONE",
        "step_type": "error_message", "private_extra": "PRIVATE DETAIL",
    }
    rows[-1]["result"]["response"] = final
    parsed = agy_events.parse(encode(rows), WORK, MODEL)
    assert "vendor_error_step" in parsed.errors and "unknown_step" not in parsed.errors
    assert ("missing_final" in parsed.errors) == (not final)
    assert not parsed.final and parsed.usage.prompt_tokens == 100
    assert "PRIVATE DETAIL" not in repr(parsed)
    assert parsed.terminal_status == "SUCCESS" and parsed.error_steps == 1


def test_log_diagnostics_keep_only_fixed_codes_and_numeric_statuses(tmp_path):
    path = tmp_path / "vendor.log"
    path.write_text(
        "PRIVATE REASONING no content Error 401, Message: private\n"
        "E0914 13:50:34.123456 386 errorreport.go:224] generating and executing: "
        "Error 413, Message: PRIVATE CREDENTIAL AND SOURCE\n"
        "W0914 13:50:34.123457 386 request.go:1] rpc error: code = ResourceExhausted "
        "desc = quota PRIVATE ACCOUNT\n"
    )
    result = agy_events.log_diagnostics(path)
    assert result["http_statuses"] == [413] and result["rpc_codes"] == ["ResourceExhausted"]
    assert result["codes"] == ["generation_error", "quota"]
    assert result["error_warning_lines"] == 2 and not result["truncated"]
    assert "PRIVATE" not in repr(result) and "errorreport.go" not in repr(result)


def test_log_tail_is_bounded_and_missing_is_explicit(tmp_path):
    path = tmp_path / "vendor.log"
    assert agy_events.log_diagnostics(path) == {"status": "missing"}
    path.write_text("E0914 13:50:34.123456 1 x.go:1] Error 401, Message: old\n"
                    + "x" * 300000 + "\n"
                    + "E0914 13:50:34.123456 1 x.go:1] empty response\n")
    result = agy_events.log_diagnostics(path)
    assert result["truncated"] and result["scanned_bytes"] == 262144
    assert result["http_statuses"] == [] and result["codes"] == ["empty_response"]


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_log_diagnostics_do_not_read_linked_or_special_files(tmp_path, kind):
    path = tmp_path / "vendor.log"
    target = tmp_path / "private"
    target.write_text("PRIVATE CREDENTIAL")
    if kind == "symlink":
        path.symlink_to(target)
    elif kind == "hardlink":
        os.link(target, path)
    else:
        os.mkfifo(path)
    result = agy_events.log_diagnostics(path)
    assert result["status"] in ("unavailable", "unsafe_file")
    assert "PRIVATE" not in repr(result)


@pytest.mark.parametrize(
    "wrapped", ['{"answer": {}}', '```json\n{"answer": {}}\n```', '```\n{"answer": {}}\n```']
)
def test_unwrap_single_final_object(wrapped):
    assert agy_events.final_json(wrapped) == '{"answer": {}}'


@pytest.mark.parametrize(
    "wrapped",
    [
        'prose\n```json\n{"answer": {}}\n```',
        '```json\n{"answer": {}}\n```\nprose',
        '{"a":1,"a":2}',
        '{"a":NaN}',
        "{}\n{}",
    ],
)
def test_do_not_salvage_partial_or_ambiguous_answers(wrapped):
    with pytest.raises(ValueError):
        agy_events.final_json(wrapped)
