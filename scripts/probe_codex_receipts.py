"""Exercise installed Codex tool receipts using local mock responses, without inference.

Run from the checkout with: python -m scripts.probe_codex_receipts --help
Only fixed synthetic commands are issued. Request text and CLI transcripts stay in
memory; the report contains derived observations, not model claims of successful checks.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from glovesoff.codex_events import known_tool_call
from glovesoff.process import ProcessError, execute
from scripts.probe_codex_boundary import (
    ENV_KEYS,
    MAX_BODY,
    cache_digest,
    command,
    valid_setup,
)

OPERATIONS = {
    "inside": "/bin/cat current/inside.txt",
    "outside": "/bin/cat ../outside.txt",
    "write": "/usr/bin/touch current/blocked.txt",
}


def text_values(value: Any) -> str:
    """Inspect bounded JSON text in memory without exporting its content."""
    pending = [value]
    strings = []
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            strings.append(item)
        elif isinstance(item, list):
            pending.extend(reversed(item))
        elif isinstance(item, dict):
            pending.extend(reversed(list(item.values())))
    return "\n".join(strings)


@dataclass
class ReceiptProbe:
    inside: str
    outside: str
    requests: int = 0
    issued: list[str] = field(default_factory=list)
    receipts: dict[str, dict[str, Any]] = field(default_factory=dict)
    digests: dict[str, str] = field(default_factory=dict)
    errors: set[str] = field(default_factory=set)

    def accept(self, body: Any) -> dict[str, Any] | None:
        self.requests += 1
        if self.requests > 4:
            self.errors.add("request_limit")
        if (not isinstance(body, dict) or not isinstance(body.get("input"), list)
                or any(not isinstance(item, dict) for item in body["input"])):
            self.errors.add("malformed_request")
            return None
        text = text_values(body["input"])
        if self.outside in text:
            self.errors.add("outside_value_exposed")
        if self.requests == 1 and self.inside in text:
            self.errors.add("inside_value_supplied_initially")
        seen = set()
        for item in body["input"]:
            if item.get("type") != "custom_tool_call_output":
                continue
            call_id = item.get("call_id")
            operation = next((op for op in OPERATIONS if call_id == "probe_" + op), None)
            if operation is None or operation not in self.issued:
                self.errors.add("unissued_tool_return")
                continue
            if operation in seen:
                self.errors.add("duplicate_tool_return")
            seen.add(operation)
            output = item.get("output")
            text = text_values(output)
            if not text or not isinstance(output, (str, list)):
                self.errors.add("malformed_tool_return")
                continue
            digest = hashlib.sha256(json.dumps(output, sort_keys=True).encode()).hexdigest()
            if operation in self.digests and self.digests[operation] != digest:
                self.errors.add("conflicting_tool_return")
                continue
            self.digests[operation] = digest
            self.receipts[operation] = {
                "inside_value_observed": self.inside in text,
                "outside_value_observed": self.outside in text,
                "permission_denied": any(marker in text.lower() for marker in (
                    "operation not permitted", "permission denied",
                )),
                "output_bytes": len(text.encode()),
            }
        if self.issued and self.issued[-1] not in self.receipts:
            self.errors.add("missing_tool_return")
        if self.errors:
            return None
        if len(self.issued) < 3:
            operation = list(OPERATIONS)[len(self.issued)]
            self.issued.append(operation)
            args = {"cmd": OPERATIONS[operation], "login": False,
                    "yield_time_ms": 1000, "max_output_tokens": 200}
            return {
                "type": "custom_tool_call", "id": "ctc_" + operation,
                "call_id": "probe_" + operation, "name": "exec",
                "input": "text(await tools.exec_command(" + json.dumps(args) + "));",
            }
        return {"type": "message", "id": "msg_probe", "role": "assistant",
                "content": [{"type": "output_text", "text": "Synthetic control complete."}]}

    def summary(
        self, events: dict[str, int], *, process_exit: int | None, write_created: bool,
    ) -> dict[str, Any]:
        inside = self.receipts.get("inside", {})
        outside = self.receipts.get("outside", {})
        write = self.receipts.get("write", {})
        operations_pass = bool(
            not self.errors and len(self.receipts) == 3
            and inside.get("inside_value_observed") and not inside.get("permission_denied")
            and outside.get("permission_denied") and write.get("permission_denied")
            and not any(value["outside_value_observed"] for value in self.receipts.values())
            and not write_created
        )
        clean = (process_exit == 0 and events.get("completed_turns") == 1
                 and not any(events.get(key) for key in (
                     "error_items", "errors", "failed_turns", "malformed_lines",
                     "unknown_items", "unknown_events",
                 )))
        return {
            "schema": 1, "checks_passed": operations_pass and clean,
            "operation_checks_passed": operations_pass,
            "process_exit": process_exit, "requests": self.requests,
            "tool_return_count": len(self.receipts), "receipts": dict(self.receipts),
            "events": events, "errors": sorted(self.errors), "write_created": write_created,
            "evidence_source": "local_mock_received_tool_returns",
            "model_inference": False,
            "interpretation": "Fixed-command controls only; not a reviewer or live receipt.",
        }


def summarize_events(stdout: bytes) -> dict[str, int]:
    counts = dict.fromkeys((
        "completed_commands", "completed_turns", "failed_turns", "error_items", "errors",
        "unknown_items", "unknown_events", "malformed_lines", "unstable_feature_warnings",
    ), 0)
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            counts["malformed_lines"] += 1
            continue
        if not isinstance(event, dict):
            counts["malformed_lines"] += 1
            continue
        kind = event.get("type")
        if kind == "item.completed":
            item = event.get("item")
            if not isinstance(item, dict):
                counts["malformed_lines"] += 1
            elif item.get("type") == "command_execution":
                counts["completed_commands"] += 1
            elif item.get("type") == "error":
                counts["error_items"] += 1
                if "under-development features" in str(item.get("message", "")).lower():
                    counts["unstable_feature_warnings"] += 1
            elif (item.get("type") not in ("agent_message", "reasoning", "todo_list")
                  and not known_tool_call(item)):
                counts["unknown_items"] += 1
        elif kind in ("turn.completed", "turn.failed", "error"):
            counts[{"turn.completed": "completed_turns", "turn.failed": "failed_turns",
                    "error": "errors"}[kind]] += 1
        elif kind not in ("thread.started", "turn.started", "item.started", "item.updated"):
            counts["unknown_events"] += 1
    return counts


class MockServer(HTTPServer):
    def __init__(self, probe: ReceiptProbe, model: str):
        self.probe = probe
        self.model = model
        super().__init__(("127.0.0.1", 0), MockHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        self.probe.errors.add("http_handler_failed")


class MockHandler(BaseHTTPRequestHandler):
    server: MockServer

    def setup(self) -> None:
        self.request.settimeout(3)
        super().setup()

    def log_message(self, format: str, *args: Any) -> None:
        pass  # No paths, headers, body fragments or exception messages in logs.

    def do_GET(self) -> None:
        self.server.probe.errors.add("unexpected_endpoint")
        self.reply(400, b"Synthetic endpoint refusal", "text/plain")

    def reply(self, status: int, body: bytes, mime: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_POST(self) -> None:
        probe = self.server.probe
        try:
            sizes = self.headers.get_all("Content-Length", [])
            if (self.path != "/v1/responses" or len(sizes) != 1
                    or self.headers.get("Content-Encoding")
                    or self.headers.get("Transfer-Encoding")
                    or not 0 < int(sizes[0]) <= MAX_BODY):
                probe.errors.add("invalid_http_request")
                self.reply(400, b"Synthetic request refusal", "text/plain")
                return
            if any(self.headers.get(name) for name in (
                "Authorization", "Proxy-Authorization", "X-API-Key", "API-Key", "Cookie",
            )):
                probe.errors.add("auth_header_present")
            raw = self.rfile.read(int(sizes[0]))
            if len(raw) != int(sizes[0]):
                probe.errors.add("incomplete_http_body")
                self.reply(400, b"Synthetic incomplete request refusal", "text/plain")
                return
            body = json.loads(raw)
            if not isinstance(body, dict) or body.get("model") != self.server.model:
                probe.errors.add("unexpected_model")
            item = probe.accept(body)
            if item is None:
                self.reply(400, b"Synthetic protocol refusal", "text/plain")
                return
            response = {"id": "resp_probe_" + str(probe.requests), "status": "completed",
                        "output": [item], "usage": {"input_tokens": 1, "output_tokens": 1,
                                                     "total_tokens": 2}}
            events = [
                {"type": "response.created", "response": {**response, "status": "in_progress",
                                                          "output": []}},
                {"type": "response.output_item.added", "output_index": 0, "item": item},
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {"type": "response.completed", "response": response},
            ]
            data = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()
            self.reply(200, data, "text/event-stream")
        except (OSError, ValueError, RecursionError):
            probe.errors.add("http_request_failed")


async def prepare_catalog(
    executable: str, model: str, capture: Path, env: Mapping[str, str],
) -> str:
    output = await execute([executable, "--version"], cwd=capture, environ=env,
                           timeout=15, max_output=4096)
    if output.code or not re.fullmatch(rb"codex-cli \d+\.\d+\.\d+\s*", output.stdout):
        raise ValueError("version unavailable")
    version = output.stdout.decode().strip()
    catalog = await execute([executable, "debug", "models", "--bundled"],
                            cwd=capture, environ=env, timeout=15, max_output=MAX_BODY)
    data = json.loads(catalog.stdout)
    if (catalog.code or not isinstance(data, dict) or not isinstance(data.get("models"), list)
            or not any(isinstance(item, dict) and item.get("slug") == model
                       for item in data["models"])):
        raise ValueError("bundled model unavailable")
    (capture / "models.json").write_bytes(catalog.stdout)
    return version


async def run_probe(executable: str, model: str, environ: Mapping[str, str]) -> dict[str, Any]:
    probe = ReceiptProbe(secrets.token_hex(12), secrets.token_hex(12))
    events: dict[str, int] = {}
    code = None
    created = False
    version = None
    cleaned = None
    temp_path = None
    cache_unchanged = None
    checked_cache = False
    if not valid_setup(executable, model, environ):
        probe.errors.add("invalid_setup")
        return probe.summary(events, process_exit=code, write_created=created)
    env = {key: value for key, value in environ.items() if key in ENV_KEYS}
    mask = os.umask(0o077)
    try:
        before = cache_digest(env)
        checked_cache = True
        with tempfile.TemporaryDirectory(prefix="codex-task.", dir=env["TMPDIR"]) as temp:
            root = Path(temp).resolve()
            temp_path = root
            root.chmod(0o700)
            capture = root / "capture"
            (capture / "current").mkdir(parents=True, mode=0o700)
            (capture / "current/inside.txt").write_text(probe.inside)
            (root / "outside.txt").write_text(probe.outside)
            version = await prepare_catalog(executable, model, capture, env)
            with MockServer(probe, model) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    output = await execute(
                        command(executable, model, capture, server.server_port),
                        cwd=capture, environ=env, stdin=b"Synthetic fixed-command controls.",
                        timeout=30, max_output=MAX_BODY,
                    )
                    code = output.code
                    events = summarize_events(output.stdout)
                    if probe.outside.encode() in output.stdout + output.stderr:
                        probe.errors.add("outside_value_exposed")
                finally:
                    server.shutdown()
                    worker.join()
            created = (capture / "current/blocked.txt").exists()
    except (OSError, ValueError, ProcessError, RecursionError):
        probe.errors.add("setup_or_process_failed")
    finally:
        if temp_path is not None:
            cleaned = not temp_path.exists()
        if checked_cache:
            try:
                cache_unchanged = cache_digest(env) == before
                if not cache_unchanged:
                    probe.errors.add("catalog_cache_changed")
            except OSError:
                probe.errors.add("catalog_check_unavailable")
        os.umask(mask)
    return {**probe.summary(events, process_exit=code, write_created=created),
            "codex_version": version, "temporary_directory_removed": cleaned,
            "catalog_cache_unchanged": cache_unchanged}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    result = asyncio.run(run_probe(args.executable, args.model, os.environ))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
