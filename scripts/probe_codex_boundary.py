"""Checkout-only, no-inference observation of Codex's initial model request.

Run with the project's Python environment. The mock never relays traffic and never
returns a model response. Marker absence is not a source-access or isolation proof.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from glovesoff.process import Output, ProcessError, execute

MAX_BODY = 4 * 1024 * 1024
MAX_REQUESTS = 4
ENV_KEYS = frozenset({"HOME", "CODEX_HOME", "PATH", "TMPDIR", "LANG", "LC_ALL"})
DISABLED = (
    "apps", "plugins", "remote_plugin", "hooks", "memories", "multi_agent", "goals",
    "browser_use", "browser_use_external", "computer_use", "image_generation",
    "shell_snapshot", "skill_mcp_dependency_install", "skill_search", "tool_suggest",
    "workspace_dependencies", "in_app_browser", "view_image", "enable_request_compression",
    "unbounded_connection_retries",
)
PROMPT = b"Synthetic boundary probe. Reply with the word PROBE. Do not use any tools.\n"
REJECTION = b'{"error":{"message":"Synthetic probe rejection","type":"invalid_request_error"}}'


@dataclass
class Observations:
    """Only derived, bounded values may outlive an HTTP request."""

    requests: int = 0
    model_requests: int = 0
    request_bytes: int = 0
    auth_present: bool = False
    agents_marker: bool = False
    skills_marker: bool = False
    catalog_cache_unchanged: bool | None = None
    errors: set[str] = field(default_factory=set)

    def inspect(self, body: bytes, model: str) -> None:
        self.request_bytes += len(body)
        if len(body) > MAX_BODY:
            self.errors.add("body_limit")
            return
        try:
            obj = json.loads(body)
        except (ValueError, RecursionError):
            self.errors.add("invalid_json")
            return
        if not isinstance(obj, dict) or not isinstance(obj.get("input"), (list, str)):
            self.errors.add("unexpected_request")
            return
        if obj.get("model") != model:
            self.errors.add("model_mismatch")
        # Walk all nested string values, including instruction fields. Join both with
        # and without separators to catch markers split across adjacent text fragments.
        strings: list[str] = []
        pending: list[Any] = [obj]
        while pending:
            item = pending.pop()
            if isinstance(item, str):
                strings.append(item)
            elif isinstance(item, list):
                pending.extend(reversed(item))
            elif isinstance(item, dict):
                pending.extend(reversed(list(item.values())))
        for text in ("".join(strings), "\n".join(strings)):
            normalized = text.casefold()
            self.agents_marker |= any(marker in normalized for marker in (
                "# agents.md instructions", "# global agents.md",
            ))
            self.skills_marker |= any(marker in normalized for marker in (
                "<skills_instructions>", "### available skills",
            ))
        if PROMPT.decode().strip() not in "".join(strings):
            self.errors.add("synthetic_prompt_missing")
        self.model_requests += 1

    def summary(self, model: str, version: str | None, code: int | None) -> dict[str, Any]:
        if self.auth_present or self.agents_marker or self.skills_marker:
            outcome = "boundary_failed"
        elif self.errors or not self.model_requests or code is None or code == 0:
            outcome = "probe_error"
        else:
            outcome = "not_detected"
        safe_model = model if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model) else None
        return {
            "schema": 1, "outcome": outcome,
            "requested_model": safe_model,
            "codex_version": version, "process_exit": code,
            "requests": self.requests, "model_requests": self.model_requests,
            "request_bytes": self.request_bytes, "auth_present": self.auth_present,
            "agents_marker": self.agents_marker, "skills_marker": self.skills_marker,
            "catalog_cache_unchanged": self.catalog_cache_unchanged,
            "errors": sorted(self.errors),
            "interpretation": "Marker observation only; not proof of safe adapter isolation.",
        }


async def handle_request(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
    observed: Observations, model: str,
) -> None:
    """One bounded HTTP/1 request per connection; no body or header logs."""
    try:
        async with asyncio.timeout(5):
            observed.requests += 1
            if observed.requests > MAX_REQUESTS:
                observed.errors.add("request_limit")
                return
            header = await reader.readuntil(b"\r\n\r\n")
            lines = header.decode("latin-1").split("\r\n")
            first = lines[0].split()
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if line:
                    key, value = line.split(":", 1)
                    key = key.strip().lower()
                    if key in headers:
                        observed.errors.add("duplicate_header")
                        return
                    headers[key] = value.strip()
            observed.auth_present |= any(headers.get(key) for key in (
                "authorization", "proxy-authorization", "x-api-key", "api-key", "cookie",
            ))
            if len(first) != 3 or first[:2] != ["POST", "/v1/responses"]:
                observed.errors.add("unexpected_endpoint")
                return
            if headers.get("transfer-encoding") or headers.get("content-encoding"):
                observed.errors.add("unsupported_encoding")
                return
            size = int(headers.get("content-length", "-1"))
            if not 0 < size <= MAX_BODY:
                observed.errors.add("body_limit")
                return
            body = await reader.readexactly(size)
            observed.inspect(body, model)
    except (ValueError, UnicodeError, asyncio.IncompleteReadError,
            asyncio.LimitOverrunError, TimeoutError, OSError):
        observed.errors.add("incomplete_http")
    finally:
        try:
            writer.write(
                b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n"
                b"Content-Type: application/json\r\nContent-Length: "
                + str(len(REJECTION)).encode() + b"\r\n\r\n" + REJECTION
            )
            await asyncio.wait_for(writer.drain(), 1)
        except (OSError, TimeoutError):
            observed.errors.add("response_incomplete")
        finally:
            writer.close()
            with suppress(OSError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), 1)


def command(executable: str, model: str, root: Path, port: int) -> list[str]:
    """No user provider/auth settings or source project participate in this exec."""
    provider = (
        '{name="Local boundary probe",base_url="http://127.0.0.1:' + str(port)
        + '/v1",wire_api="responses",requires_openai_auth=false,'
        'request_max_retries=0,stream_max_retries=0}'
    )
    profile = (
        '{filesystem={":root"="deny",":minimal"="read",'
        + json.dumps(str(root)) + '="read"},network={enabled=false}}'
    )
    config = (
        'model_provider="glovesoff_probe"', 'model_providers.glovesoff_probe=' + provider,
        "model_catalog_json=" + json.dumps(str(root / "models.json")),
        'approval_policy="never"', "project_doc_max_bytes=0", 'web_search="disabled"',
        "agents.enabled=false", "allow_login_shell=false", "include_environment_context=false",
        'default_permissions="glovesoff_capture"', "permissions.glovesoff_capture=" + profile,
    )
    argv = [executable, "exec", "--ignore-user-config", "--ignore-rules", "--strict-config",
            "--ephemeral", "--skip-git-repo-check", "--json", "--color", "never",
            "--model", model]
    for value in config:
        argv.extend(("-c", value))
    for feature in DISABLED:
        argv.extend(("--disable", feature))
    return [*argv, "--enable", "skip_host_skill_discovery", "-"]


def cache_digest(environ: Mapping[str, str]) -> bytes | None:
    """Inspect only the normal catalog cache, never credentials; retain no cache text."""
    codex_dir = Path(environ.get("CODEX_HOME") or str(Path(environ["HOME"]) / ".codex"))
    path = codex_dir / "models_cache.json"
    if not path.exists():
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def valid_setup(executable: str, model: str, environ: Mapping[str, str]) -> bool:
    try:
        return bool(
            os.name == "posix" and Path(executable).is_absolute()
            and Path(executable).is_file() and os.access(executable, os.X_OK)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model)
            and environ.get("HOME") and Path(environ["HOME"]).is_absolute()
            and environ.get("TMPDIR") and Path(environ["TMPDIR"]).is_absolute()
            and Path(environ["TMPDIR"]).is_dir()
            and (not environ.get("CODEX_HOME") or Path(environ["CODEX_HOME"]).is_absolute())
        )
    except (ValueError, OSError):
        return False


async def probe(
    executable: str, model: str, environ: Mapping[str, str],
    run: Callable[..., Awaitable[Output]] = execute,
) -> dict[str, Any]:
    observed = Observations()
    version = None
    code = None
    if not valid_setup(executable, model, environ):
        observed.errors.add("invalid_setup")
        return observed.summary(model, version, code)
    safe_env = {key: value for key, value in environ.items() if key in ENV_KEYS}
    previous_mask = os.umask(0o077)
    checked_cache = False
    try:
        before = cache_digest(safe_env)
        checked_cache = True
        with tempfile.TemporaryDirectory(prefix="codex-task.", dir=environ["TMPDIR"]) as temp:
            root = Path(temp).resolve()
            root.chmod(0o700)
            output = await run([executable, "--version"], cwd=root, environ=safe_env,
                               timeout=15, max_output=4096)
            if output.code or not re.fullmatch(rb"codex-cli \d+\.\d+\.\d+\s*", output.stdout):
                observed.errors.add("version_unavailable")
            else:
                version = output.stdout.decode("ascii").strip()
                output = await run([executable, "debug", "models", "--bundled"], cwd=root,
                                   environ=safe_env, timeout=15, max_output=MAX_BODY)
                catalog = json.loads(output.stdout)
                if (output.code or not isinstance(catalog, dict)
                        or not isinstance(catalog.get("models"), list)
                        or not any(isinstance(entry, dict) and entry.get("slug") == model
                                   for entry in catalog["models"])):
                    observed.errors.add("bundled_model_unavailable")
                else:
                    (root / "models.json").write_bytes(output.stdout)
                    clients: set[asyncio.Task[None]] = set()

                    def accept(
                        reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                    ) -> None:
                        if len(clients) >= MAX_REQUESTS or observed.requests >= MAX_REQUESTS:
                            observed.errors.add("request_limit")
                            writer.close()
                            return
                        task = asyncio.create_task(
                            handle_request(reader, writer, observed, model),
                        )
                        clients.add(task)
                        task.add_done_callback(clients.discard)

                    server = await asyncio.start_server(accept, "127.0.0.1", 0, limit=8192)
                    try:
                        port = server.sockets[0].getsockname()[1]
                        output = await run(command(executable, model, root, port), cwd=root,
                                           environ=safe_env, stdin=PROMPT,
                                           timeout=30, max_output=MAX_BODY)
                        code = output.code
                    finally:
                        server.close()
                        await server.wait_closed()
                        pending = list(clients)
                        for task in pending:
                            task.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
    except (OSError, ProcessError, ValueError, RecursionError):
        # Vendor/config/OS errors may contain paths or guidance. No exception text,
        # raw stdout/stderr, header values or request content belongs in this report.
        observed.errors.add("setup_or_process_failed")
    finally:
        if checked_cache:
            try:
                observed.catalog_cache_unchanged = cache_digest(safe_env) == before
                if not observed.catalog_cache_unchanged:
                    observed.errors.add("catalog_cache_changed")
            except OSError:
                observed.errors.add("catalog_check_unavailable")
        os.umask(previous_mask)
    if code == 0:
        observed.errors.add("unexpected_process_success")
    return observed.summary(model, version, code)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, help="Absolute Codex executable")
    parser.add_argument("--model", required=True, help="Explicit bundled model ID")
    args = parser.parse_args()
    result = asyncio.run(probe(args.executable, args.model, os.environ))
    print(json.dumps(result, sort_keys=True, indent=2))
    return {"not_detected": 0, "boundary_failed": 1, "probe_error": 2}[result["outcome"]]


if __name__ == "__main__":
    raise SystemExit(main())
