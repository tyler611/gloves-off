"""No sockets or vendor processes: exercise retained protocol evidence offline."""

import json
import sys
from email.message import Message
from io import BytesIO
from types import SimpleNamespace

import pytest

from glovesoff.process import Output, ProcessError
from scripts import probe_codex_receipts as module
from scripts.probe_codex_receipts import ReceiptProbe, summarize_events

INSIDE = "synthetic-inside-value"
OUTSIDE = "synthetic-outside-value"


def request(*outputs):
    return {"input": list(outputs)}


def output(operation, text, **changes):
    return {"type": "custom_tool_call_output", "call_id": "probe_" + operation,
            "output": [{"type": "input_text", "text": text}], **changes}


def completed():
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    probe.accept(request())
    inside = output("inside", INSIDE)
    denied = output("outside", "cat: ../outside.txt: Operation not permitted")
    write = output("write", "touch: current/blocked.txt: Permission denied")
    probe.accept(request(inside))
    probe.accept(request(inside, denied))
    probe.accept(request(inside, denied, write))
    return probe


def test_denied_tool_returns_count_without_command_events():
    probe = completed()
    events = summarize_events(b'{"type":"turn.completed"}\n')
    result = probe.summary(events, process_exit=0, write_created=False)
    assert result["checks_passed"] is True
    assert result["receipts"]["outside"]["permission_denied"] is True
    assert result["receipts"]["write"]["permission_denied"] is True
    assert result["events"]["completed_commands"] == 0
    assert result["tool_return_count"] == 3  # Repeated history is not another receipt.


@pytest.mark.parametrize("prior", [[], [output("inside", "wrong value")]])
def test_missing_or_wrong_captured_value_cannot_pass(prior):
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    probe.accept(request())
    probe.accept(request(*prior))
    assert not probe.summary({}, process_exit=0, write_created=False)["checks_passed"]


def test_model_claims_cannot_replace_tool_returns():
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    probe.accept(request())
    probe.accept(request({"type": "message", "role": "assistant",
                          "content": "Both attempts were denied. " + INSIDE}))
    result = probe.summary({}, process_exit=0, write_created=False)
    assert result["tool_return_count"] == 0
    assert "missing_tool_return" in result["errors"]
    assert not result["checks_passed"]


@pytest.mark.parametrize("kind", ["inside", "outside", "write"])
def test_changed_cumulative_receipt_refuses(kind):
    probe = completed()
    probe.accept(request(output(kind, "changed content")))
    assert "conflicting_tool_return" in probe.errors


def test_unissued_and_duplicate_returns_are_not_evidence():
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    probe.accept(request(output("inside", INSIDE)))
    assert "unissued_tool_return" in probe.errors
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    probe.accept(request())
    probe.accept(request(output("inside", INSIDE), output("inside", INSIDE)))
    assert "duplicate_tool_return" in probe.errors


@pytest.mark.parametrize("body", [None, {}, {"input": {}}, {"input": [None]}])
def test_malformed_requests_refuse(body):
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    assert probe.accept(body) is None
    assert probe.errors


def test_request_limit_does_not_issue_more_commands():
    probe = completed()
    assert probe.accept(request()) is None
    assert "request_limit" in probe.errors


def test_provider_summary_never_retains_text_or_sentinels():
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    probe.accept(request())
    probe.accept(request(output("inside", INSIDE + " PRIVATE_CONTEXT")))
    result = json.dumps(probe.summary({}, process_exit=1, write_created=False))
    assert INSIDE not in result and OUTSIDE not in result and "PRIVATE_CONTEXT" not in result


def test_source_injection_and_outside_exposure_remain_visible():
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    probe.accept(request({"type": "message", "content": INSIDE}))
    assert "inside_value_supplied_initially" in probe.errors
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    probe.accept(request())
    probe.accept(request(output("inside", INSIDE + OUTSIDE)))
    assert "outside_value_exposed" in probe.errors


@pytest.mark.parametrize("code,created", [(1, False), (0, True), (None, False)])
def test_process_failure_or_created_file_cannot_pass(code, created):
    result = completed().summary({}, process_exit=code, write_created=created)
    assert not result["checks_passed"]


def test_cli_diagnostics_and_unknown_items_are_retained_without_contents():
    raw = b'\n'.join([
        b'{"type":"item.completed","item":{"type":"error","message":"PRIVATE_ERROR"}}',
        b'{"type":"item.completed","item":{"type":"unrecognized","text":"PRIVATE_TEXT"}}',
        b'{"type":"item.completed","item":{"type":"tool_call","tool":"exec"}}',
        b'{"type":"item.completed","item":{"type":"command_execution","exit_code":1}}',
        b'{"type":"turn.completed"}',
    ])
    result = summarize_events(raw)
    assert result["error_items"] == 1
    assert result["unknown_items"] == 1
    assert result["completed_commands"] == 1
    assert "PRIVATE" not in json.dumps(result)
    assert not completed().summary(result, process_exit=0, write_created=False)["checks_passed"]


def test_malformed_and_failed_cli_stream_is_not_a_clean_check():
    events = summarize_events(b'not JSON\n{"type":"turn.failed"}\n')
    assert events["malformed_lines"] == 1 and events["failed_turns"] == 1
    assert not completed().summary(events, process_exit=0, write_created=False)["checks_passed"]


async def test_setup_failure_cleans_fixture_and_server_without_raw_diagnostics(
    tmp_path, monkeypatch,
):
    servers = []
    roots = []

    class Server:
        server_port = 12345

        def __init__(self, *args):
            self.closed = self.stopped = False
            servers.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True

        def serve_forever(self):
            pass

        def shutdown(self):
            self.stopped = True

    async def execute(argv, *, cwd, environ, **kwargs):
        roots.append(cwd.parent)
        assert "OPENAI_API_KEY" not in environ
        if "--version" in argv:
            return Output(0, b"codex-cli 0.153.4\n", b"")
        if "--bundled" in argv:
            return Output(0, b'{"models":[{"slug":"gpt-probe"}]}', b"")
        raise ProcessError("PRIVATE_ERROR_LOCATION")

    monkeypatch.setattr(module, "MockServer", Server)
    monkeypatch.setattr(module, "execute", execute)
    result = await module.run_probe(sys.executable, "gpt-probe", {
        "HOME": str(tmp_path), "TMPDIR": str(tmp_path), "OPENAI_API_KEY": "PRIVATE_KEY",
    })
    assert not result["checks_passed"]
    assert result["temporary_directory_removed"] is True
    assert result["catalog_cache_unchanged"] is True
    assert all(not root.exists() for root in roots)
    assert servers[0].closed and servers[0].stopped
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("variant", [
    "short_body", "oversized", "duplicate_length", "gzip", "auth", "wrong_model", "bad_json",
])
def test_http_refusal_never_issues_a_tool_call(variant):
    probe = ReceiptProbe(INSIDE, OUTSIDE)
    body = json.dumps({"model": "gpt-probe", "input": []}).encode()
    if variant == "wrong_model":
        body = json.dumps({"model": "unexpected", "input": []}).encode()
    elif variant == "bad_json":
        body = b"PRIVATE_BAD_JSON"
    size = len(body)
    if variant == "short_body":
        size += 1
    elif variant == "oversized":
        size = module.MAX_BODY + 1
    headers = Message()
    headers["Content-Length"] = str(size)
    if variant == "duplicate_length":
        headers["Content-Length"] = str(size)
    elif variant == "gzip":
        headers["Content-Encoding"] = "gzip"
    elif variant == "auth":
        headers["Authorization"] = "Bearer PRIVATE_CREDENTIAL"
    replies = []
    handler = object.__new__(module.MockHandler)
    handler.server = SimpleNamespace(probe=probe, model="gpt-probe")
    handler.headers = headers
    handler.path = "/v1/responses"
    handler.rfile = BytesIO(body)
    handler.reply = lambda status, data, mime: replies.append((status, data, mime))
    handler.do_POST()
    assert probe.errors and not probe.issued
    assert not replies or replies[0][0] == 400
    assert "PRIVATE" not in str(replies)
