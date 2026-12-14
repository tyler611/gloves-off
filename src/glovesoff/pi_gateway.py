"""Single-seat loopback adapter from stock Pi streaming to our metered transport.

Pi gets a random local capability. Only the existing transport knows the real
endpoint, credentials, options and trusted identity policy. Never proxy arbitrary URLs.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from http import HTTPStatus
from typing import Any

from glovesoff import independence, providers, run, transport
from glovesoff.registry import Lens


def _stream(raw: transport.RawResponse, model: str) -> bytes:
    delta = dict(raw.assistant_message or {"role": "assistant", "content": raw.text})
    if delta.get("tool_calls"):
        delta["tool_calls"] = [
            dict(call, index=i) for i, call in enumerate(delta["tool_calls"])
        ]
    finish = "tool_calls" if raw.tool_calls else "stop"
    chunk = {
        "id": "glovesoff",
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return b"data: " + json.dumps(chunk).encode() + b"\n\ndata: [DONE]\n\n"


@dataclass(frozen=True)
class PiLimits:
    """Only settings the operator supplied. Native defaults belong to Native."""

    watchdog_seconds: int | None = None
    requests: int | None = None
    tools: int | None = None
    tool_bytes: int | None = None
    context_bytes: int | None = None
    completion_tokens: int | None = None
    max_output_tokens: int | None = None

    @classmethod
    def resolve(cls, settings: Mapping[str, Any], lens: Lens) -> PiLimits:
        common = cls(
            watchdog_seconds=settings.get("watchdog_seconds"),
            context_bytes=settings.get("max_context_bytes"),
        )
        if lens.transport != "api":
            return common
        route = (settings.get("models") or {}).get(lens.route, {})
        return cls(
            watchdog_seconds=common.watchdog_seconds,
            context_bytes=common.context_bytes,
            requests=settings.get("max_requests"),
            tools=settings.get("max_tool_calls"),
            tool_bytes=settings.get("max_tool_bytes"),
            completion_tokens=settings.get("lens_token_cap"),
            max_output_tokens=route.get("max_output_tokens"),
        )

    def explicit(self) -> dict[str, int]:
        return {key: value for key, value in asdict(self).items() if value is not None}


# A bounded local HTTP frame protects the listener even without a model context limit.
MAX_FRAME_BYTES = 16 * 1024 * 1024


def _retryable(exc: transport.TransportError) -> bool:
    # Only a real HTTP status can enable a retry. An error body can veto one
    # when a provider uses a throttling status for an exhausted account.
    if exc.status_code not in (408, 429, 500, 502, 503, 504, 520, 524):
        return False
    detail = str(exc).lower()
    return not any(marker in detail for marker in (
        "insufficient_quota", "quota exceeded", "exceeded your current quota",
        "credit limit", "insufficient credit", "available balance", "out of budget",
        "billing", "usage limit reached", "invalid_api_key", "authentication_error",
    ))


def _temporary_failure(code: int, delay: int | None) -> tuple[bytes, bytes]:
    # Pi owns backoff and retries. Never relay the body or raw provider headers.
    reason = "Server Error" if code in (520, 524) else HTTPStatus(code).phrase
    status = f"{code} {reason}".encode()
    if type(delay) is int and delay >= 0:
        status += f"\r\nRetry-After: {delay}".encode()
    body = json.dumps({"error": {"message": f"HTTP {code} {reason}"}}).encode()
    return status, body


class Gateway:
    def __init__(self, task: run.Investigation, call: run.CallFn, policy: PiLimits):
        self.task, self.call, self.policy = task, call, policy
        self.remaining = policy.completion_tokens
        self.usage: list[transport.Usage] = []
        self.assurance = "asserted"
        self.observed: str | None = None
        self._stopped = ""
        self._pending = ""
        self.tools = 0
        self.key = secrets.token_hex(32)
        self.lock = asyncio.Lock()
        self.clients: set[asyncio.Task[None]] = set()

    @property
    def error(self) -> str:
        """An exhausted Pi retry must still surface the last provider failure."""
        return self._stopped or self._pending

    async def respond(self, query: dict[str, Any]) -> bytes:
        task = self.task
        lens, limits = task.lens, self.policy
        if self._stopped or query["model"] != lens.model:
            raise ValueError("wrong route or failed seat")
        requested = query.get("max_tokens", query.get("max_completion_tokens"))
        if requested is not None and (type(requested) is not int or requested < 1):
            raise ValueError("Invalid Pi completion request")
        caps = (requested, limits.max_output_tokens, self.remaining)
        cap = min((v for v in caps if v is not None), default=None)
        if (cap is not None and cap < 1) or (
            limits.requests is not None and len(self.usage) >= limits.requests
        ):
            raise ValueError("Pi request or completion limit reached")
        payload: dict[str, Any] = {
            k: query[k] for k in ("model", "messages", "tools", "tool_choice") if k in query
        }
        if cap is not None:
            payload["max_tokens"] = cap
        shaped = providers.shape_request(payload, profile=lens.profile, options=lens.options)
        if (
            limits.context_bytes is not None
            and run.request_bytes(shaped) > limits.context_bytes
        ):
            raise ValueError("Pi context limit reached")
        if limits.tool_bytes is not None:
            size = sum(
                len(json.dumps(m).encode()) for m in payload["messages"] if m["role"] == "tool"
            )
            if size > limits.tool_bytes:
                raise ValueError("Pi tool byte limit reached")
        number = len(self.usage) + 1
        run._event(
            task.run_dir,
            lens.name,
            {
                "event": "request_start",
                "request": number,
                "cap": cap,
                "context_bytes": run.request_bytes(shaped),
            },
        )
        self.usage.append(transport.Usage())
        response: dict[str, Any] = {"event": "response", "request": number}
        try:
            raw = await self.call(
                model=lens.model,
                messages=payload["messages"],
                token_cap=cap,
                tools=payload.get("tools"),
                tool_choice=payload.get("tool_choice"),
                endpoint=lens.endpoint,
                request_options=lens.options,
            )
        except transport.TransportError as exc:
            self.usage[-1] = exc.usage
            if exc.status_code is not None:
                response["http_status"] = exc.status_code
            if _retryable(exc):
                self._pending = str(exc)
            else:
                self._stopped = str(exc) or "Pi transport failed"
            raise
        else:
            self.usage[-1] = raw.usage
        finally:
            usage = self.usage[-1]
            if self.remaining is not None:
                # A failed request can still be billed. Reserve the requested
                # allowance when the provider omitted its actual token count.
                assert cap is not None
                used = usage.completion_tokens
                self.remaining -= cap if used is None else used
            response["usage"] = asdict(usage)
            run._event(task.run_dir, lens.name, response)
        self.assurance = independence.assess_identity(
            lens.model,
            raw.reported_model,
            trusted_echo=bool(raw.trusted_echo),
            upstream_model=lens.upstream_model,
        )
        if self.observed is not None and self.observed != raw.reported_model:
            raise ValueError("reported identity changed")
        self.observed = raw.reported_model
        self.tools += len(raw.tool_calls)
        if (limits.tools is not None and self.tools > limits.tools) or (
            self.remaining is not None and self.remaining < 0
        ):
            raise ValueError("Pi tool or token limit reached")
        if raw.finish_reason not in (None, "eos", "stop", "tool_calls") or (
            raw.finish_reason == "tool_calls" and not raw.tool_calls
        ):
            raise ValueError("incomplete provider response")
        body = _stream(raw, lens.model)
        self._pending = ""
        return body

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(5):
                header = await reader.readuntil(b"\r\n\r\n")
                lines = header.split(b"\r\n")
                fields = {
                    k.lower(): v.strip()
                    for line in lines[1:]
                    if line
                    for k, v in [line.split(b":", 1)]
                }
                if lines[0] != b"POST /v1/chat/completions HTTP/1.1":
                    return
                if not secrets.compare_digest(
                    fields.get(b"authorization", b""), b"Bearer " + self.key.encode()
                ):
                    return
                length = int(fields[b"content-length"])
                if (
                    not 0
                    < length
                    <= min(MAX_FRAME_BYTES, self.policy.context_bytes or MAX_FRAME_BYTES)
                ):
                    self._stopped = "Pi context limit reached"
                    return
                query = json.loads(await reader.readexactly(length))
            async with self.lock:
                try:
                    body = await self.respond(query)
                    status = b"200 OK\r\nContent-Type: text/event-stream"
                except Exception as exc:
                    if isinstance(exc, transport.TransportError) and not self._stopped:
                        assert exc.status_code is not None
                        status, body = _temporary_failure(exc.status_code, exc.retry_after)
                    else:
                        self._stopped = self._stopped or (
                            str(exc) if type(exc) is ValueError else type(exc).__name__
                        )
                        body = b'{"error":{"message":"Gloves Off stopped this seat"}}'
                        status = b"400 Bad Request"
                    status += b"\r\nContent-Type: application/json"
            writer.write(
                b"HTTP/1.1 "
                + status
                + b"\r\nConnection: close\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\n\r\n"
                + body
            )
            await writer.drain()
        except (
            ValueError,
            KeyError,
            TimeoutError,
            OSError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            return
        finally:
            writer.close()

    def _start(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        client = asyncio.create_task(self._client(reader, writer))
        self.clients.add(client)
        client.add_done_callback(self.clients.discard)

    @asynccontextmanager
    async def serve(self) -> AsyncIterator[dict[str, Any]]:
        server = await asyncio.start_server(self._start, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        lens = self.task.lens
        try:
            yield {
                "baseUrl": f"http://127.0.0.1:{port}/v1",
                "api": "openai-completions",
                "apiKey": "$GLOVESOFF_LOCAL_KEY",
                "models": [
                    {
                        "id": lens.model,
                        "name": lens.model,
                        "reasoning": False,
                        **(
                            {"contextWindow": lens.context_window_tokens}
                            if lens.context_window_tokens is not None
                            else {}
                        ),
                        **(
                            {"maxTokens": self.policy.max_output_tokens}
                            if self.policy.max_output_tokens is not None
                            else {}
                        ),
                        "compat": {
                            "supportsDeveloperRole": False,
                            "supportsStore": False,
                            "supportsReasoningEffort": False,
                            "maxTokensField": "max_tokens",
                        },
                    }
                ],
            }
        finally:
            server.close()
            for client in tuple(self.clients):
                client.cancel()
            await asyncio.gather(*self.clients, return_exceptions=True)
            await server.wait_closed()
