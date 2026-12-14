"""Opt-in installed Codex controls; no model inference.

Model replies come from a loopback mock. The installed CLI is not confined to loopback: it
could open its own connections, which these controls do not observe.
"""

import json
import os
import secrets
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from glovesoff import codex_events, codex_runner, config, evidence, findings, process
from scripts.probe_codex_receipts import (
    MockHandler,
    MockServer,
    ReceiptProbe,
    cache_digest,
    prepare_catalog,
    summarize_events,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("GLOVESOFF_CODEX_NATIVE_TEST") != "1",
    reason="opt-in installed macOS Codex controls",
)
MODEL = "gpt-5.6-sol"


@dataclass
class WireProbe(ReceiptProbe):
    """Also keeps each request's `reasoning` object: what the CLI put on the wire."""

    reasoning: list[Any] = field(default_factory=list)

    def accept(self, body: Any) -> dict[str, Any] | None:
        self.reasoning.append(
            body.get("reasoning", "absent") if isinstance(body, dict) else "malformed"
        )
        return super().accept(body)


class StructuredHandler(MockHandler):
    def reply(self, status, body, mime):
        if status == 200 and b'"msg_probe"' in body:
            messages = [
                {"type": "message", "id": "msg_interim", "role": "assistant",
                 "phase": "commentary", "content": [{"type": "output_text",
                                                        "text": '{"findings":[]}'}]},
                {"type": "message", "id": "msg_final", "role": "assistant",
                 "phase": "final_answer", "content": [{"type": "output_text",
                                                        "text": self.server.final}]},
            ]
            response = {"id": "resp_final", "status": "completed", "output": messages,
                        "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}
            rows = [{"type": "response.created", "response": {
                **response, "status": "in_progress", "output": [],
            }}]
            for index, item in enumerate(messages):
                for kind in ("response.output_item.added", "response.output_item.done"):
                    rows.append({"type": kind, "output_index": index, "item": item})
            rows.append({"type": "response.completed", "response": response})
            body = "".join("data: " + json.dumps(row) + "\n\n" for row in rows).encode()
        super().reply(status, body, mime)


# Every effort Gloves Off accepts must survive `--ignore-user-config` and `--strict-config`
# and reach the request; without one, no override is sent.
@pytest.mark.parametrize(
    "purpose, effort",
    [
        ("discovery", None),
        ("recruitment", None),
        *(("discovery", effort) for effort in config.CODEX_EFFORTS),
        ("recruitment", "high"),
    ],
)
async def test_installed_captured_access_and_structured_final(purpose, effort):
    executable = str(Path(os.environ.get(
        "GLOVESOFF_CODEX_EXECUTABLE", str(Path.home() / ".local/bin/codex"),
    )).resolve())
    env = codex_runner.environment(os.environ)
    before = cache_digest(env)
    probe = WireProbe(secrets.token_hex(12), secrets.token_hex(12))
    final = json.dumps({"findings": []} if purpose == "discovery" else {
        "answer": {"outcome": "answered", "summary": "Synthetic control answer",
                   "evidence": ["Captured read succeeded"], "counter_evidence": [],
                   "uncertainty": "No inference or review quality evaluated"},
    })
    with tempfile.TemporaryDirectory(prefix="codex-task.", dir=env["TMPDIR"]) as directory:
        root = Path(directory).resolve()
        root.chmod(0o700)
        capture = root / "capture"
        (capture / "current").mkdir(parents=True, mode=0o700)
        (capture / "current/inside.txt").write_text(probe.inside)
        (root / "outside.txt").write_text(probe.outside)
        raw = await process.execute(
            [executable, "--version"], cwd=capture, environ=env, timeout=15, max_output=4096,
        )
        # Production's strict parse and floor: an older or unrecognized release raises.
        process.minimum_version(
            raw, codex_runner.MINIMUM_VERSION, name="Codex", prefix=b"codex-cli "
        )
        version = await prepare_catalog(executable, MODEL, capture, env)
        (capture / "result-schema.json").write_text(json.dumps(codex_events.schema(purpose)))
        with MockServer(probe, MODEL) as server:
            server.RequestHandlerClass = StructuredHandler
            server.final = final
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                # Production flags, with only the model endpoint replaced by an inert mock.
                argv = codex_runner.command(executable, MODEL, capture, effort)
                argv[-1:-1] = ["-c", 'model_provider="glovesoff_native"', "-c",
                    'model_providers.glovesoff_native={name="Synthetic",base_url="http://'
                    f'127.0.0.1:{server.server_port}/v1",wire_api="responses",'
                    'requires_openai_auth=false,request_max_retries=0,stream_max_retries=0}',
                    "--disable", "enable_request_compression"]
                output = await process.execute(
                    argv,
                    cwd=capture, environ=env, stdin=b"Synthetic fixed-command controls.",
                    timeout=45, max_output=4_194_304,
                )
            finally:
                server.shutdown()
                worker.join()
        summary = probe.summary(
            summarize_events(output.stdout), process_exit=output.code,
            write_created=(capture / "current/blocked.txt").exists(),
        )
        observed = codex_events.parse(output.stdout)
        catalog = json.loads((capture / "models.json").read_text())
        default = next(item for item in catalog["models"] if item["slug"] == MODEL)[
            "default_reasoning_level"
        ]
        print(json.dumps({"version": version, "purpose": purpose, **summary,
                          "parser_valid": observed.valid,
                          "agent_messages": observed.agent_messages,
                          "configured_effort": effort, "catalog_default": default,
                          "wire_reasoning": probe.reasoning}))
        assert summary["checks_passed"], summary
        # 0.159.1 sends `reasoning.effort` on every request, the catalog default when no
        # override is configured; results record that default, so the control checks it.
        assert probe.reasoning and len(probe.reasoning) == probe.requests
        for sent in probe.reasoning:
            assert isinstance(sent, dict) and sent.get("effort") == (effort or default), sent
        assert observed.valid and observed.final == final
        assert observed.agent_messages == 2
        if purpose == "discovery":
            assert findings.parse_candidates(observed.final) == []
        else:
            assert evidence.parse_answer(observed.final).outcome == "answered"
    assert not root.exists()
    assert cache_digest(env) == before
