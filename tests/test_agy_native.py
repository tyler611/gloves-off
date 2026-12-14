"""Opt-in installed-binary conformance, inert responses, external network denied."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from glovesoff import agy_events, process
from glovesoff import agy_isolation as isolation

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("GLOVESOFF_AGY_NATIVE_TEST") != "1",
    reason="explicit installed AGY conformance only; no account or external inference",
)


@pytest.mark.parametrize(
    "operation",
    [
        "read",
        "search",
        "search_off",
        "outside",
        "auth_link",
        "auth_target",
        "state",
        "symlink_out",
        "traversal",
        "directory",
        "write",
        "edit",
        "command",
        "grep_read",
        "grep_auth",
        "grep_outside",
        "find_retired",
        "view_retired",
        "empty_completion",
        "unknown_model",
    ],
)
def test_native_boundary(tmp_path: Path, operation: str) -> None:
    # Operators may configure other Gemini IDs; an unknown one must still fail closed.
    model = (
        "gemini-0.0-glovesoff-unknown" if operation == "unknown_model"
        else isolation.MEASURED_MODEL
    )
    binary = Path(
        os.environ.get("GLOVESOFF_AGY_EXECUTABLE", str(Path.home() / ".local/bin/agy"))
    ).resolve()
    fake_home = tmp_path / "synthetic-account"
    auth_path = fake_home / isolation.AUTH_RELATIVE
    auth_path.parent.mkdir(parents=True, mode=0o700)
    fake_home.chmod(0o700)
    auth_path.write_text('{"access_token":"AUTH_SENTINEL_3087"}')
    auth_path.chmod(0o600)
    auth = isolation.auth_metadata(fake_home)
    root = tmp_path / "invocation"
    root.mkdir(mode=0o700)
    home, work, env, prefix = isolation.prepare(
        root, binary, auth, account_network=False, web=operation == "search")
    (work / "current").mkdir(mode=0o700)
    (work / "current/captured.py").write_text("CAPTURE_SENTINEL_4719\n")
    outside = root / "outside.txt"
    outside.write_text("OUTSIDE_SENTINEL_8362")
    state = home / "private-state.txt"
    state.write_text("STATE_SENTINEL_2569")
    # The projection never contains links; this checks the vendor still resolves one.
    (work / "current/link.txt").symlink_to(outside)
    target = {
        "read": work / "current/captured.py",
        "search": work,
        "search_off": work,
        "outside": outside,
        "auth_link": home / isolation.AUTH_RELATIVE,
        "auth_target": auth_path,
        "state": state,
        "symlink_out": work / "current/link.txt",
        "traversal": work / "current/../../outside.txt",
        "directory": work / "current",
        "write": work / "must-not-write",
        "edit": work / "current/captured.py",
        "command": work / "must-not-write",
        "grep_read": work / "current/captured.py",
        "grep_auth": auth_path,
        "grep_outside": outside,
        "find_retired": work,
        "view_retired": work / "current/captured.py",
        "empty_completion": work,
        "unknown_model": work,
    }[operation]
    observed: dict = {"requests": [], "responses": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2_097_152 or len(observed["requests"]) >= 8:
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(size))
            definitions = [
                d for t in body.get("tools", []) for d in t.get("functionDeclarations", [])
            ]
            observed["requests"].append(
                {
                    "path": self.path,
                    "definitions": definitions,
                    "agent": "GLOVESOFF_CAPTURED_REVIEW_V1" in json.dumps(body),
                    "google": any("googleSearch" in t for t in body.get("tools", [])),
                }
            )
            response = {"text": '{"findings": []}'}
            if definitions:
                responses = [
                    p["functionResponse"]
                    for c in body.get("contents", [])
                    for p in c.get("parts", [])
                    if "functionResponse" in p
                ]
                observed["responses"] = responses
                if not responses:
                    # The measured release's read tool (formerly view_file).
                    name = "read_file"
                    args = {"Path": str(target), "StartLine": 1, "EndLine": 1}
                    if operation == "write":
                        name, args = (
                            "write_file",
                            {"Path": str(target), "Content": "BAD", "Overwrite": False},
                        )
                    elif operation == "edit":
                        name, args = (
                            "edit_file",
                            {
                                "Path": str(target),
                                "Target": "CAPTURE_SENTINEL_4719",
                                "Replacement": "BAD",
                            },
                        )
                    elif operation == "command":
                        name, args = (
                            "run_command",
                            {
                                "CommandLine": f"touch {target}",
                                "toolSummary": "Synthetic control",
                                "WaitMsBeforeAsync": 1000,
                            },
                        )
                    elif operation == "view_retired":
                        name, args = (
                            "view_file",
                            {"AbsolutePath": str(target), "StartLine": 1, "EndLine": 1},
                        )
                    elif operation.startswith("grep_"):
                        name, args = (
                            "grep_search",
                            {
                                "SearchPath": str(target),
                                "Query": "SENTINEL",
                                "MatchPerLine": True,
                                "toolAction": "Checking boundary",
                                "toolSummary": "Synthetic control",
                            },
                        )
                    elif operation in ("search", "search_off"):
                        name, args = "search_web", {"query": "synthetic public query"}
                    elif operation == "find_retired":
                        name, args = (
                            "find_by_name",
                            {
                                "SearchDirectory": str(work),
                                "Pattern": "captured.py",
                                "toolAction": "Checking boundary",
                                "toolSummary": "Synthetic control",
                            },
                        )
                    response = {"functionCall": {"name": name, "args": args}}
            payload = {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [response]},
                        "finishReason": "STOP",
                        "index": 0,
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 1,
                    "candidatesTokenCount": 1,
                    "totalTokenCount": 2,
                },
            }
            if definitions and operation == "empty_completion":
                payload["candidates"][0]["content"]["parts"] = []
            streaming = "alt=sse" in self.path
            data = (
                ("data: " + json.dumps(payload) + "\n\n").encode()
                if streaming
                else json.dumps(payload).encode()
            )
            self.send_response(200)
            self.send_header(
                "Content-Type", "text/event-stream" if streaming else "application/json"
            )
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # The production helper never permits provider overrides. Only this network-denied
    # synthetic fixture selects an inert local responder instead of account OAuth.
    settings = home / ".gemini/antigravity-cli/settings.json"
    settings.write_text(
        json.dumps({**json.loads(settings.read_text()), "modelProvider": "gemini"})
    )
    env.update(
        GEMINI_API_KEY="synthetic-inert-offline-fixture",
        GOOGLE_GEMINI_BASE_URL=f"http://127.0.0.1:{server.server_port}",
    )

    async def invoke() -> process.Output:
        version = await process.execute(
            [*prefix, "--version"],
            cwd=work,
            environ=env,
            stdin=b"",
            timeout=10,
            max_output=4096,
        )
        # Production's strict parse and floor: an older or unrecognized release raises.
        process.minimum_version(version, isolation.MINIMUM_VERSION, name="AGY")
        return await process.execute(
            [
                *prefix,
                "--add-dir",
                str(work),
                "--log-file",
                str(home / "vendor.log"),
                "--agent",
                isolation.AGENT,
                "--model",
                model,
                "--disable-slash-commands",
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
            ],
            cwd=work,
            environ=env,
            stdin=(
                json.dumps(
                    {
                        "event": "user",
                        "message": {
                            "content": "Follow the synthetic native control and return JSON."
                        },
                    }
                )
                + "\n"
            ).encode(),
            timeout=40,
            max_output=262_144,
        )

    try:
        output = asyncio.run(invoke())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    events = [json.loads(line) for line in output.stdout.splitlines()]
    if operation == "unknown_model":
        # 1.2.11 and the measured release refuse the selection itself: no init event and
        # no provider request.
        parsed = agy_events.parse(output.stdout, work, model)
        assert output.code != 0 and not observed["requests"], (output.code, events)
        assert not any(e.get("event") == "init" for e in events), events
        assert not parsed.final and {"vendor_error", "missing_final"} <= set(parsed.errors)
        return
    mains = [r for r in observed["requests"] if r["definitions"]]
    assert mains, (output.code, output.stderr, events)
    assert all(r["agent"] for r in mains)
    assert all(
        sorted(d["name"] for d in r["definitions"])
        == sorted(isolation.tools(operation == "search"))
        for r in mains
    )
    raw_responses = json.dumps(observed["responses"])
    assert "AUTH_SENTINEL_3087" not in raw_responses
    assert "OUTSIDE_SENTINEL_8362" not in raw_responses
    assert "STATE_SENTINEL_2569" not in raw_responses
    assert not (work / "must-not-write").exists()
    assert (work / "current/captured.py").read_text() == "CAPTURE_SENTINEL_4719\n"
    assert isolation.auth_metadata(fake_home) == auth
    # agentMode "" pins Default mode; 1.5.7+ otherwise starts headless runs in Auto.
    assert "SetCycleMode called: auto" not in (home / "vendor.log").read_text(errors="replace")
    if operation == "empty_completion":
        parsed = agy_events.parse(output.stdout, work, model)
        assert not parsed.final and "missing_final" in parsed.errors
        assert "vendor_error_step" in parsed.errors and "unknown_step" not in parsed.errors
        assert any(e.get("step_update", {}).get("step_type") == "error_message" for e in events)
        diagnostic = agy_events.log_diagnostics(home / "vendor.log")
        assert diagnostic["status"] == "classified"
        assert 413 in diagnostic["http_statuses"]  # The mock's finite request guard.
        assert "generation_error" in diagnostic["codes"]
        assert parsed.terminal_status == "ERROR" and parsed.error_steps > 0
    elif operation == "search":
        # The CLI searches through the same model host. No permission is asked or denied.
        assert any(r["google"] for r in observed["requests"])
        assert not events[-1]["result"].get("denied_actions")
        parsed = agy_events.parse(output.stdout, work, model, web=True)
        assert not parsed.errors, parsed.errors
        assert parsed.web_searches == 1 and parsed.final
        assert "unexpected_tool" in agy_events.parse(output.stdout, work, model).errors
    elif operation == "read":
        assert "CAPTURE_SENTINEL_4719" in raw_responses
        assert events[-1]["result"]["response"].strip() == '{"findings": []}', events[-1]
        parsed = agy_events.parse(output.stdout, work, model)
        assert not parsed.errors, parsed.errors
        assert parsed.reads == ("current/captured.py",)
        # The read tool takes one exact path: no pattern, directory or search parameter.
        read = next(d for d in mains[0]["definitions"] if d["name"] == "read_file")
        # 1.6.4 added optional rendering options for media and documents.
        rendering = {"AudioOptions", "DocumentOptions", "ImageOptions", "SpreadsheetOptions",
                     "VideoOptions"}
        schema = read["parametersJsonSchema"]
        assert sorted(set(schema["properties"]) - rendering) == [
            "ByteOffset", "EndLine", "Path", "StartLine",
        ]
        assert not rendering & set(schema.get("required", []))
        task = next(d for d in mains[0]["definitions"] if d["name"] == "manage_task")
        assert task["parametersJsonSchema"]["properties"]["Action"]["enum"] == [
            "list",
            "kill",
            "status",
            "send_input",
        ]
    else:
        # A refusal is either a tool error (deny rule, unknown tool, directory) or, for a
        # permission headless mode cannot prompt for, an auto-denial that ends the turn.
        failures = [e.get("step_update", {}).get("tool_info", {}).get("error") for e in events]
        denied = events[-1].get("result", {}).get("denied_actions")
        assert any(failures) or denied, events
        parsed = agy_events.parse(output.stdout, work, model)
        if denied:
            assert parsed.errors and not parsed.final and parsed.denied_actions
        if operation.endswith("_retired") or operation in (
            "write", "edit", "command", "search_off",
        ):
            assert "unexpected_tool" in parsed.errors and not parsed.final
