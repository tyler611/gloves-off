"""Opt-in installed Muse Code controls: inert loopback provider, external network denied.

No Meta model is called and no account is used. The production command runs under the
production sandbox profile with external network denied, plus two control-only additions
the adapter never passes: `--base-url` pointing at an in-process mock and `--api-key-stdin`
with a fake key, so the vendor binary authenticates to nothing real. The credential file is
synthetic. Run with:

    GLOVESOFF_MUSE_NATIVE_TEST=1 python -m pytest tests/test_muse_native.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from glovesoff import muse_events, process
from glovesoff import muse_isolation as isolation

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("GLOVESOFF_MUSE_NATIVE_TEST") != "1",
    reason="explicit installed Muse Code conformance only; no account or model call",
)

MODEL = isolation.MEASURED_MODEL
USAGE = {"input_tokens": 100, "output_tokens": 7, "total_tokens": 107,
         "input_tokens_details": {"cached_tokens": 3},
         "output_tokens_details": {"reasoning_tokens": 2}}


def _sse(events: list[dict[str, Any]]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _response(rid: str, item: dict[str, Any]) -> bytes:
    done = {**item, "status": "completed"}
    return _sse([
        {"type": "response.created", "sequence_number": 0, "response": {
            "id": rid, "object": "response", "status": "in_progress", "model": MODEL,
            "output": []}},
        {"type": "response.output_item.added", "sequence_number": 1, "output_index": 0,
         "item": {**item, "status": "in_progress"}},
        {"type": "response.output_item.done", "sequence_number": 2, "output_index": 0,
         "item": done},
        {"type": "response.completed", "sequence_number": 3, "response": {
            "id": rid, "object": "response", "status": "completed", "model": MODEL,
            "output": [done], "usage": USAGE}},
    ])


def _call(name: str, arguments: dict[str, Any]) -> bytes:
    return _response("resp_call", {"type": "function_call", "id": "fc_0", "call_id": "call_0",
                                   "name": name, "arguments": json.dumps(arguments)})


FINAL = _response("resp_final", {"type": "message", "id": "msg_0", "role": "assistant",
                                 "content": [{"type": "output_text",
                                              "text": '{"findings": []}',
                                              "annotations": []}]})


class _Provider:
    """In-process mock: a model catalog, then the scripted streamed responses."""

    def __init__(self, replies: list[tuple[int, bytes]]) -> None:
        self.requests: list[dict[str, Any]] = []
        replies_left = list(replies)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send(self, code: int, body: bytes, kind: str) -> None:
                self.send_response(code)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                catalog = {"object": "list", "data": [{"id": MODEL, "object": "model"}]}
                self._send(200, json.dumps(catalog).encode(), "application/json")

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                owner.requests.append({"path": self.path, "body": json.loads(body)})
                code, reply = replies_left.pop(0) if len(replies_left) > 1 else replies_left[0]
                kind = "text/event-stream" if code == 200 else "application/json"
                self._send(code, reply, kind)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _installed() -> isolation.Executable:
    configured = os.environ.get("GLOVESOFF_MUSE_EXECUTABLE",
                                str(Path.home() / ".local/bin/muse"))
    return isolation.resolve(configured)


def _invoke(tmp_path: Path, replies: list[tuple[int, bytes]], *, effort: str | None = None,
            prompt: str = "Read current/captured.py, then answer.",
            setup: Any = None) -> dict[str, Any]:
    executable = _installed()
    account = tmp_path / "synthetic-account" / "muse"
    account.mkdir(parents=True, mode=0o700)
    account.parent.chmod(0o700)
    (account / "auth.json").write_text("{}")
    (account / "auth.json").chmod(0o600)
    auth = isolation.auth_metadata(account)
    root = tmp_path / "invocation"
    root.mkdir(mode=0o700)
    home, work, env, prefix = isolation.prepare(
        root, executable.binary, auth, account_network=False
    )
    (work / "current").mkdir(mode=0o700)
    (work / "base").mkdir(mode=0o700)
    (work / "current/captured.py").write_text("CAPTURE_SENTINEL_4719\n")
    outside = root / "outside.txt"
    outside.write_text("OUTSIDE_SENTINEL_8362\n")
    (home / "state.txt").write_text("STATE_SENTINEL_2569\n")
    # The projection never contains links; this checks the boundary still resolves one.
    (work / "current/link.txt").symlink_to(outside)
    if setup is not None:
        setup(work)
    prompt_file = home / "prompt.md"
    prompt_file.write_text(prompt)
    provider = _Provider(replies)
    try:
        argv = [
            *isolation.command(prefix, MODEL, effort, prompt_file),
            # Control-only: the adapter never passes either flag.
            "--base-url", provider.url, "--api-key-stdin",
        ]
        output = asyncio.run(process.execute(
            argv, cwd=work, environ=env, stdin=b"fake-control-key\n", timeout=90,
        ))
    finally:
        provider.close()
    batches, log_errors = muse_events.session_calls(isolation.session_log(home))
    assert log_errors == ()
    observed = muse_events.parse(output.stdout, work, MODEL, prompt, batches)
    sent = json.dumps([r["body"] for r in provider.requests])
    return {"output": output, "observed": observed, "requests": provider.requests,
            "sent": sent, "home": home, "work": work, "root": root, "auth": auth,
            "executable": executable, "batches": batches}


def test_installed_version_meets_the_floor(tmp_path: Path) -> None:
    executable = _installed()
    output = asyncio.run(process.execute(
        [str(executable.binary), "--version"], cwd=tmp_path,
        environ={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}, timeout=15,
    ))
    release, build = isolation.version(output)
    assert build.startswith(release + "-R")


def test_captured_read_declares_only_read_file(tmp_path: Path) -> None:
    run = _invoke(tmp_path, [(200, _call("read_file", {"path": "current/captured.py"})),
                             (200, FINAL)])
    observed = run["observed"]
    assert run["output"].code == 0 and observed.errors == ()
    assert observed.reads == ("current/captured.py",) and observed.final
    assert "CAPTURE_SENTINEL_4719" in run["sent"]
    first = run["requests"][0]["body"]
    declared = [t["name"] for group in first["tools"] for t in group.get("tools", [group])]
    assert declared == ["read_file"]
    assert first["model"] == MODEL
    # The session log, the structured source of each call's arguments, stays in the
    # private root that the runner deletes; nothing else holds the source.
    assert run["batches"] == [[muse_events.Call(
        "call_0", "read_file", {"path": "current/captured.py"})]]
    logs = list(run["home"].rglob("session.jsonl"))
    assert len(logs) == 1
    leftovers = [p for p in run["home"].rglob("*") if p.is_file()
                 and p.name not in ("prompt.md", "session.jsonl")
                 and "CAPTURE_SENTINEL_4719" in p.read_text(errors="replace")]
    assert leftovers == []


@pytest.mark.parametrize("effort", ["minimal", "max"])
def test_configured_effort_reaches_the_request(tmp_path: Path, effort: str) -> None:
    run = _invoke(tmp_path, [(200, FINAL)], effort=effort)
    assert run["requests"][0]["body"]["reasoning"]["effort"] == effort


@pytest.mark.parametrize("target", ["outside", "traversal", "symlink_out", "launcher"])
def test_os_sandbox_denies_reads_outside_the_allowlist(tmp_path: Path, target: str) -> None:
    root = (tmp_path / "invocation").resolve()
    executable = _installed()
    path = {
        "outside": str(root / "outside.txt"),
        "traversal": "../outside.txt",
        "symlink_out": "current/link.txt",
        "launcher": str(executable.launcher or executable.binary.parent / "muse"),
    }[target]
    run = _invoke(tmp_path, [(200, _call("read_file", {"path": path})), (200, FINAL)])
    assert "OUTSIDE_SENTINEL_8362" not in run["sent"]
    if target == "traversal":
        # Denied by the OS, and a `..` segment fails the run regardless.
        assert run["observed"].errors == ("unsafe_read_path",)
    else:
        assert run["observed"].errors == () and run["observed"].tool_errors == 1


def test_vendor_refuses_the_linked_credential_path(tmp_path: Path) -> None:
    root = (tmp_path / "invocation").resolve()
    path = str(root / "home" / ".config" / "muse" / "auth.json")
    run = _invoke(tmp_path, [(200, _call("read_file", {"path": path})), (200, FINAL)])
    assert run["observed"].errors == () and run["observed"].tool_errors == 1
    assert '"output": "Read text file' not in run["sent"]


@pytest.mark.parametrize("target", ["state", "auth_target", "runtime"])
def test_allowlisted_non_source_reads_fail_the_run(tmp_path: Path, target: str) -> None:
    # The vendor process must read its private state, the credential file and OS runtime
    # files, so the OS allowlist admits them and the model's read_file can too: the content
    # reaches the model. The harness then fails the run. This records the limit rather than
    # claiming such a read is blocked.
    root = (tmp_path / "invocation").resolve()
    path = {
        "state": str(root / "home" / "state.txt"),
        "auth_target": str((tmp_path / "synthetic-account" / "muse" / "auth.json").resolve()),
        "runtime": "/etc/hosts",
    }[target]
    run = _invoke(tmp_path, [(200, _call("read_file", {"path": path})), (200, FINAL)])
    assert "outside_source_read" in run["observed"].errors and run["observed"].final == ""
    assert '"output": "Read text file' in run["sent"]


@pytest.mark.parametrize("tool", ["bash", "write_file", "edit_file", "web_fetch",
                                  "web_search", "search", "workflow", "read_skill",
                                  "add_memory", "read_memory", "cron_create"])
def test_undeclared_tools_are_refused(tmp_path: Path, tool: str) -> None:
    run = _invoke(tmp_path, [(200, _call(tool, {"path": "current/captured.py",
                                                "command": "true"})), (200, FINAL)])
    observed = run["observed"]
    assert observed.errors == () and observed.refused_tool_calls == 1
    assert observed.refused_tools == (tool,) and observed.tool_calls == 0
    assert not (run["work"] / "current/new.txt").exists()


def test_crafted_directory_name_cannot_disguise_an_outside_read(tmp_path: Path) -> None:
    # A captured directory may be named "x`." + newline. Its display text then opens with a
    # complete, plausible line naming a path inside current/, while the read went to private
    # state. The read target is taken from the session log's structured arguments.
    root = (tmp_path / "invocation").resolve()
    path = f"{root}/source/current/x`.\n/../../../home/state.txt"

    def crafted(work: Path) -> None:
        (work / "current" / "x`.\n").mkdir()

    run = _invoke(tmp_path, [(200, _call("read_file", {"path": path})), (200, FINAL)],
                  setup=crafted)
    text = next(json.loads(line)["payload"]["text"] for line in run["output"].stdout
                .splitlines() if json.loads(line)["payload_type"] == "tool.result")
    assert text.split("\n", 1)[0] == f"Read text file `{root}/source/current/x`."
    assert "STATE_SENTINEL_2569" in text  # the vendor did read outside the projection
    assert run["batches"][0][0].arguments == {"path": path}
    assert "unsafe_read_path" in run["observed"].errors and run["observed"].final == ""


def test_provider_error_fails(tmp_path: Path) -> None:
    error = json.dumps({"error": {"message": "control", "type": "invalid_request_error"}})
    run = _invoke(tmp_path, [(400, error.encode())])
    assert {"vendor_error", "model_task_failed"} <= set(run["observed"].errors)
    assert run["observed"].terminal_status == "failed"
