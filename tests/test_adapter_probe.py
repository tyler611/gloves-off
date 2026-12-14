"""Synthetic conformance tests: no sockets, vendor processes, or account state."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

from glovesoff.process import Output, ProcessError
from scripts import probe_codex_boundary as probe

MODEL = "gpt-probe"


def request(text="Synthetic prompt", **overrides):
    return json.dumps({
        "model": MODEL, "input": [{"content": text}, {"content": probe.PROMPT.decode()}],
        **overrides,
    }).encode()


@pytest.mark.parametrize("content,agents,skills", [
    ("ordinary synthetic context", False, False),
    ("Read AGENTS.md for instructions. ## Skills are useful.", False, False),
    ("# AGENTS.md instructions for a workspace", True, False),
    ([{"text": "# AG"}, {"text": "ENTS.md inst"}, {"text": "ructions"}], True, False),
    ({"nested": ["### Avail", {"text": "able skills"}]}, False, True),
    ("<skills_instructions>Private descriptions</skills_instructions>", False, True),
])
def test_nested_and_fragmented_markers(content, agents, skills):
    observed = probe.Observations()
    observed.inspect(request(content), MODEL)
    assert observed.agents_marker is agents
    assert observed.skills_marker is skills
    assert observed.model_requests == 1
    assert not observed.errors


@pytest.mark.parametrize("body,error", [
    (b"{", "invalid_json"),
    (b"[]", "unexpected_request"),
    (b'{"input":null}', "unexpected_request"),
    (b"x" * (probe.MAX_BODY + 1), "body_limit"),
    (b"[" * 3000, "invalid_json"),
])
def test_unusable_body_cannot_be_clean(body, error):
    observed = probe.Observations()
    observed.inspect(body, MODEL)
    result = observed.summary(MODEL, None, 1)
    assert result["outcome"] == "probe_error"
    assert error in result["errors"]


def test_outcomes_require_observation_and_expected_rejection():
    observed = probe.Observations()
    assert observed.summary(MODEL, None, 1)["outcome"] == "probe_error"
    observed.inspect(request(), MODEL)
    assert observed.summary(MODEL, None, 1)["outcome"] == "not_detected"
    assert observed.summary(MODEL, None, 0)["outcome"] == "probe_error"
    assert observed.summary(MODEL, None, None)["outcome"] == "probe_error"
    observed.errors.add("incomplete_http")
    assert observed.summary(MODEL, None, 1)["outcome"] == "probe_error"
    observed.auth_present = True
    assert observed.summary(MODEL, None, 1)["outcome"] == "boundary_failed"


def test_unexpected_model_remains_incomplete():
    observed = probe.Observations()
    observed.inspect(request(model="unexpected-model"), MODEL)
    assert observed.summary(MODEL, None, 1)["outcome"] == "probe_error"
    assert "model_mismatch" in observed.errors


def test_a_request_without_the_synthetic_prompt_is_not_a_complete_probe():
    observed = probe.Observations()
    observed.inspect(request(input=[]), MODEL)
    assert observed.summary(MODEL, None, 1)["outcome"] == "probe_error"
    assert "synthetic_prompt_missing" in observed.errors


class Writer:
    def __init__(self):
        self.output = bytearray()
        self.closed = asyncio.Event()

    def write(self, data):
        self.output.extend(data)

    async def drain(self):
        pass

    def close(self):
        self.closed.set()

    async def wait_closed(self):
        await self.closed.wait()


def stream(body, *, method="POST /v1/responses", headers=""):
    reader = asyncio.StreamReader(limit=8192)
    reader.feed_data(
        f"{method} HTTP/1.1\r\n{headers}Content-Length: {len(body)}\r\n\r\n".encode()
        + body,
    )
    reader.feed_eof()
    return reader


@pytest.mark.parametrize("headers,body,method,error", [
    ("", request(), "GET /v1/models", "unexpected_endpoint"),
    ("Content-Encoding: gzip\r\n", b"compressed", "POST /v1/responses",
     "unsupported_encoding"),
    ("Transfer-Encoding: chunked\r\n", b"chunk", "POST /v1/responses",
     "unsupported_encoding"),
    ("Content-Length: 1\r\n", request(), "POST /v1/responses", "duplicate_header"),
    ("", b"", "POST /v1/responses", "body_limit"),
    ("", b"not JSON", "POST /v1/responses", "invalid_json"),
])
async def test_http_refuses_unsupported_requests(headers, body, method, error):
    observed, writer = probe.Observations(), Writer()
    await probe.handle_request(stream(body, method=method, headers=headers), writer,
                               observed, MODEL)
    assert error in observed.errors
    assert writer.closed.is_set()
    assert b"400 Bad Request" in writer.output
    assert body not in writer.output or not body


async def test_http_short_body_and_request_limit():
    observed, writer = probe.Observations(), Writer()
    reader = asyncio.StreamReader()
    reader.feed_data(b"POST /v1/responses HTTP/1.1\r\nContent-Length: 999\r\n\r\nshort")
    reader.feed_eof()
    await probe.handle_request(reader, writer, observed, MODEL)
    assert "incomplete_http" in observed.errors
    observed.requests = probe.MAX_REQUESTS
    await probe.handle_request(stream(request()), Writer(), observed, MODEL)
    assert "request_limit" in observed.errors


async def test_request_diagnostics_never_echo_content_or_credentials():
    observed, writer = probe.Observations(), Writer()
    secret = "PRIVATE_OPERATOR_SENTINEL"
    await probe.handle_request(
        stream(request("# AGENTS.md instructions " + secret),
               headers="Authorization: Bearer " + secret + "\r\n"),
        writer, observed, MODEL,
    )
    result = observed.summary(MODEL, None, 1)
    assert result["auth_present"] and result["agents_marker"]
    assert result["outcome"] == "boundary_failed"
    assert secret not in json.dumps(result)
    assert secret.encode() not in writer.output


class Server:
    def __init__(self, accept):
        self.accept = accept
        self.sockets = [self]
        self.closed = False
        self.joined = False

    def getsockname(self):
        return "127.0.0.1", 12345

    def close(self):
        self.closed = True

    async def wait_closed(self):
        self.joined = True


@pytest.mark.parametrize("ending", ["rejected", "failed", "cancelled", "cache_changed"])
async def test_probe_lifecycle_and_private_setup(tmp_path, monkeypatch, ending):
    servers, roots = [], []

    async def start_server(accept, host, port, limit):
        assert host == "127.0.0.1" and port == 0 and limit == 8192
        server = Server(accept)
        servers.append(server)
        return server

    async def run(argv, *, cwd, environ, **kwargs):
        roots.append(cwd)
        assert cwd.stat().st_mode & 0o777 == 0o700
        assert "OPENAI_API_KEY" not in environ
        assert environ["HOME"] == str(tmp_path)
        if "--version" in argv:
            return Output(0, b"codex-cli 0.153.4\n", b"PRIVATE_LOG")
        if "--bundled" in argv:
            return Output(0, json.dumps({"models": [{"slug": MODEL}]}).encode(), b"")
        assert "--ignore-user-config" in argv and "--ignore-rules" in argv
        assert 'model_catalog_json=' + json.dumps(str(cwd / "models.json")) in argv
        assert (cwd / "models.json").stat().st_mode & 0o777 == 0o600
        assert kwargs["stdin"] == probe.PROMPT
        if ending == "failed":
            raise ProcessError("PRIVATE_ERROR_LOCATION")
        if ending == "cancelled":
            raise asyncio.CancelledError
        writer = Writer()
        servers[0].accept(stream(request()), writer)
        await writer.closed.wait()
        if ending == "cache_changed":
            cache = tmp_path / ".codex" / "models_cache.json"
            cache.parent.mkdir()
            cache.write_text("synthetic change")
        return Output(1, b"PRIVATE_TRANSCRIPT", b"PRIVATE_CONTEXT")

    monkeypatch.setattr(probe.asyncio, "start_server", start_server)
    environ = {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "OPENAI_API_KEY": "PRIVATE_KEY"}
    if ending == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await probe.probe(sys.executable, MODEL, environ, run)
    else:
        result = await probe.probe(sys.executable, MODEL, environ, run)
        assert result["outcome"] == ("not_detected" if ending == "rejected" else "probe_error")
        assert "PRIVATE" not in json.dumps(result)
        if ending == "cache_changed":
            assert "catalog_cache_changed" in result["errors"]
    assert servers[0].closed and servers[0].joined
    assert roots and all(not root.exists() for root in roots)


async def test_invalid_setup_never_launches_or_echoes_paths():
    async def unexpected(*args, **kwargs):
        pytest.fail("must not launch")

    result = await probe.probe("relative", "/private/model/path", {}, unexpected)
    assert result["outcome"] == "probe_error"
    assert "/private/" not in json.dumps(result)


@pytest.mark.parametrize("output", [
    Output(1, b"PRIVATE_FAILURE", b"PRIVATE_PATH"),
    Output(0, b"{}", b""),
    Output(0, b'{"models":[{"slug":"unavailable"}]}', b""),
])
async def test_catalog_failures_do_not_start_a_server(tmp_path, monkeypatch, output):
    async def forbidden(*args, **kwargs):
        pytest.fail("must not start the mock without an eligible bundled catalog")

    async def run(argv, **kwargs):
        if "--version" in argv:
            return Output(0, b"codex-cli 0.153.4\n", b"")
        return output

    monkeypatch.setattr(probe.asyncio, "start_server", forbidden)
    result = await probe.probe(sys.executable, MODEL,
                               {"HOME": str(tmp_path), "TMPDIR": str(tmp_path)}, run)
    assert result["outcome"] == "probe_error"
    assert "PRIVATE" not in json.dumps(result)
    assert not list(tmp_path.iterdir())


def test_command_cannot_inherit_provider_or_enable_auth(tmp_path):
    argv = probe.command(str(Path(sys.executable)), MODEL, tmp_path, 12345)
    config = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-c"]
    provider = next(value for value in config if value.startswith("model_providers."))
    assert 'base_url="http://127.0.0.1:12345/v1"' in provider
    assert "requires_openai_auth=false" in provider
    assert "request_max_retries=0" in provider and "stream_max_retries=0" in provider
    assert not any("env_key" in value or "http_headers" in value for value in config)
