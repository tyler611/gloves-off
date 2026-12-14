"""Talking to an OpenAI-compatible provider.

The request function is injected so every test runs without a socket. Errors never carry the
API key: a diagnostic that leaks a credential into a log is its own security incident. The
one exception is `http.HttpError`, whose message is built by this package and is already
redacted and bounded — that text is quoted verbatim, because a status code and a body
excerpt are the difference between a usable refusal and "the request failed".
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from glovesoff import http, providers, submission

RequestFn = Callable[[str, dict[str, Any], dict[str, str]], Awaitable[dict[str, Any]]]


class TransportError(Exception):
    """A provider call that produced nothing usable, retaining any reported usage."""

    def __init__(self, message: str, *, usage: Usage | None = None,
                 diagnostics: Mapping[str, Any] | None = None,
                 status_code: int | None = None, retry_after: int | None = None):
        super().__init__(message)
        self.usage = usage if usage is not None else Usage()
        self.diagnostics = dict(diagnostics or {})
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(frozen=True)
class Endpoint:
    """One place requests go, and what its answers are allowed to claim.

    Carries the key *reference*, never the key. This object is logged, printed by
    `gloves-off lenses`, and embedded in diagnostics, and a credential inside it would leak
    every time any of those happened; the resolved keys travel separately, in a mapping
    that reaches the factories and nothing else.

    `trusted_echo` lives here rather than on the run because §9 is a claim about an
    endpoint: a first-party provider's echo of the model id is worth something and an
    arbitrary gateway's is not, and a run that dials both must not average them.
    """

    name: str
    url: str
    api_key_ref: str
    trusted_echo: bool = False
    profile: str = "generic"
    protocol: str = providers.PROTOCOL


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_tokens: int | None = None
    cost_usd: float | None = None


def add_usage(a: Usage, b: Usage) -> Usage:
    """Sum two usage records, where unknown plus known is UNKNOWN.

    A multi-step role call spends on every step. Folding a step that reported no cost into
    a step that did would produce a total claiming a precision it does not have, and
    `Ledger.has_unknown` would never learn the figure is only a lower bound — the
    fabricated zero of §14 wearing a different hat.

    This is only correct when the accumulator STARTS from a real response rather than from
    an empty `Usage()`: an empty record means "nothing measured yet", not "a call that
    reported nothing", and seeding with one would make every total unknown.
    """

    def plus(x: int | None, y: int | None) -> int | None:
        return None if x is None or y is None else x + y

    def plus_f(x: float | None, y: float | None) -> float | None:
        return None if x is None or y is None else x + y

    return Usage(
        prompt_tokens=plus(a.prompt_tokens, b.prompt_tokens),
        completion_tokens=plus(a.completion_tokens, b.completion_tokens),
        reasoning_tokens=plus(a.reasoning_tokens, b.reasoning_tokens),
        cost_usd=plus_f(a.cost_usd, b.cost_usd),
    )


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class RawResponse:
    text: str
    reported_model: str
    usage: Usage
    #: Whether the endpoint that served this response is one this run trusts to echo the
    #: model id faithfully (§9). `None` is a TEST-ONLY value: it means the response names
    #: no endpoint, which can only happen when a hand-built response or an injected fake
    #: produced it. Every response the factories below produce carries a concrete bool, and
    #: a shipped test drives both factories through the real HTTP client to prove it — so
    #: in production the endpoint that answered always decides, and the caller's run-level
    #: default is reached by test fakes alone. Unknown is never silently read as trusted,
    #: and never as disproved either.
    trusted_echo: bool | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str | None = None
    assistant_message: dict[str, Any] | None = None
    #: Fixed finish/shape classifications only, as a failed reply retains them.
    diagnostics: Mapping[str, Any] = field(default_factory=dict)


def _opt_int(value: Any) -> int | None:
    return (
        value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
    )


def _opt_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _reasoning_tokens(raw_usage: dict[str, Any]) -> int | None:
    """Reasoning tokens from wherever this provider puts them.

    Top level first, because a provider that reports it there means it. OpenAI-compatible
    providers nest it under `completion_tokens_details`, which is where the field is
    actually found — reading only the top level reported None for every one of them and
    made every reasoning model look like it did no thinking. Neither present means unknown,
    and unknown stays None: never zero (§14).
    """
    direct = _opt_int(raw_usage.get("reasoning_tokens"))
    if direct is not None:
        return direct
    details = raw_usage.get("completion_tokens_details")
    return _opt_int(details.get("reasoning_tokens")) if isinstance(details, dict) else None


async def call_api(
    *,
    endpoint: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    token_cap: int | None,
    request: RequestFn,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | None = None,
    profile: str = "generic",
    request_options: Mapping[str, Any] | None = None,
) -> RawResponse:
    """One chat-completions call, returning the completion and what the provider reported.

    Takes the provider's message-list shape and preserves usage and identity metadata.
    """
    payload: dict[str, Any] = {
        "model": model,
        "messages": list(messages),
    }
    if token_cap is not None:
        payload["max_tokens"] = token_cap
    if tools is not None:
        payload["tools"] = tools
    if tool_choice is not None:
        payload["tool_choice"] = tool_choice
    payload = providers.shape_request(payload, profile=profile, options=request_options)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        body = await request(f"{endpoint.rstrip('/')}/chat/completions", payload, headers)
    except http.HttpError as exc:
        # The one exception type whose text this module trusts. `http.post_json` builds the
        # only diagnostic that can tell a wrong key (401) from a rate limit (429) from an
        # HTML gateway page, and it has already redacted the credential and bounded the
        # length. Collapsing it to `HttpError` would leave a user staring at "every lens
        # failed" with nothing to act on, and `from None` means it is not in the traceback
        # either — so the text is carried, not just chained.
        hint = ("Gemini API quota: enable billing on the key's project. "
                if profile == "gemini" and "HTTP 429" in str(exc) and "quota" in str(exc)
                else "")
        raise TransportError(
            f"{hint}request to {model} failed: {exc}",
            usage=Usage(cost_usd=exc.response_cost if profile == "litellm" else None),
            status_code=exc.status_code, retry_after=exc.retry_after,
        ) from None
    except Exception as exc:
        # Any other request function is one this module knows nothing about, and an
        # arbitrary library's exception text can quote the request it was sent, headers and
        # key included. Only the type name is safe to repeat.
        raise TransportError(f"request to {model} failed: {type(exc).__name__}") from None

    reported_usage = body.get("usage")
    raw_usage: dict[str, Any] = reported_usage if isinstance(reported_usage, dict) else {}
    usage = Usage(
        prompt_tokens=_opt_int(raw_usage.get("prompt_tokens")),
        completion_tokens=_opt_int(raw_usage.get("completion_tokens")),
        reasoning_tokens=_reasoning_tokens(raw_usage),
        # Only some providers report cost at all. Absent means unknown, and unknown stays
        # None so `Ledger.has_unknown` can tell a reader the total is a lower bound (§14).
        cost_usd=(body.response_cost
                  if profile == "litellm" and isinstance(body, http.JsonResponse)
                  and body.response_cost is not None else _opt_float(raw_usage.get("cost"))),
    )

    diagnostics: dict[str, Any] = {}

    def invalid(message: str) -> TransportError:
        return TransportError(f"{model}: {message}", usage=usage, diagnostics=diagnostics)

    if isinstance(body.get("error"), dict):
        # Sanitized and bounded exactly as a non-2xx body is. This message is provider-
        # controlled text that reaches the CLI, `run.json` and the report, and a provider
        # that answers 200 with `{"error": {"message": "invalid key <the key>"}}` echoes the
        # credential back as readily as a 401 does — a redaction guarantee that held on one
        # status and not the other was not a guarantee. The bound is the same one: an error
        # body must not be able to fill a terminal.
        message = body["error"].get("message", "provider returned an error")
        raise invalid(http.sanitize(str(message), headers))

    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise invalid("response contained no choices")

    message_obj = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message_obj, dict):
        raise invalid("completion message is malformed")

    # Keep only fixed classifications and lengths, never provider reasoning or
    # arbitrary finish labels (which could echo source or credentials).
    finish = choices[0].get("finish_reason")
    known_finishes = {"stop", "eos", "tool_calls", "length", "content_filter", "error",
                      "model_length"}
    diagnostics.update(
        finish_reason=finish if isinstance(finish, str) and finish in known_finishes
            else "missing" if finish is None else "unknown",
        content_chars=len(message_obj["content"]) if
            isinstance(message_obj.get("content"), str) else None,
        reasoning_present=any(bool(message_obj.get(key)) for key in
                              ("reasoning_content", "reasoning")),
    )

    def strip(value: Any) -> Any:
        if isinstance(value, str):
            return http.strip_credentials(value, headers)
        if isinstance(value, dict):
            return {http.strip_credentials(str(k), headers): strip(v) for k, v in value.items()}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value

    safe_message = strip(message_obj)
    safe_message["role"] = "assistant"
    content = safe_message.get("content")
    if content is not None and not isinstance(content, str):
        raise invalid("completion content is malformed")
    calls: list[ToolCall] = []
    raw_calls = safe_message.get("tool_calls", [])
    if raw_calls is None:
        raw_calls = []
    if not isinstance(raw_calls, list) or len(raw_calls) > 16:
        raise invalid("invalid or oversized tool-call batch")
    seen: set[str] = set()
    for raw in raw_calls:
        if not isinstance(raw, dict):
            raise invalid("malformed tool call")
        ident, fn = raw.get("id"), raw.get("function")
        if (
            not isinstance(ident, str)
            or not ident
            or ident in seen
            or len(ident) > 256
            or raw.get("type") != "function"
            or not isinstance(fn, dict)
        ):
            raise invalid("invalid, missing or duplicate tool call ID/type")
        name, arguments = fn.get("name"), fn.get("arguments")
        if (
            not isinstance(name, str)
            or not name
            or len(name) > 128
            or not isinstance(arguments, str)
            or len(arguments.encode()) > (
                submission.MAX_BYTES if name == submission.NAME else 8192
            )
        ):
            raise invalid("invalid tool name or argument envelope")
        seen.add(ident)
        calls.append(ToolCall(ident, name, arguments))
    if finish is not None and not isinstance(finish, str):
        raise invalid("invalid finish reason")
    empty = not calls and (not isinstance(content, str) or not content.strip())
    # Reasoning can spend a whole cap before any content. The run loop classifies that
    # truncation by turn; every other empty reply names only its fixed finish class.
    if empty and finish != "length":
        raise invalid(f"completion was empty (finish_reason={diagnostics['finish_reason']})")

    # The 200 that is not an error. An endpoint answering with a completion that quotes the
    # Authorization value it received puts that value into a candidate finding, a later
    # recruited prompt, report artifacts and MCP tool results. A later request can use a
    # different endpoint. The exact cut only, not
    # `http.sanitize`: the bound would truncate a finding, and the shape patterns would edit
    # the reviewer's own words about the code it was reading.
    return RawResponse(
        text=content or "",
        reported_model=http.strip_credentials(str(body.get("model", "")), headers),
        usage=usage,
        tool_calls=tuple(calls),
        finish_reason=finish,
        assistant_message=safe_message,
        diagnostics=diagnostics,
    )


def _endpoint_for(
    model: str, endpoints: Mapping[str, Endpoint], route: Mapping[Any, str],
    endpoint_name: str | None = None,
) -> Endpoint:
    """The endpoint that serves `model`, or a refusal.

    Never a fallback to `default`. An unrouted model is one nobody enumerated, and sending
    its request to whichever endpoint happens to be configured first would dial — and bill
    — a provider the user never pointed it at, then record the answer under the model they
    asked for. `config.model_route` covers every model the pipeline can dispatch, so
    reaching this refusal is a defect in the composition rather than in the configuration,
    and it says so by naming what it did route.
    """
    if endpoint_name is not None:
        name = route.get((endpoint_name, model))
        # Compatibility for library callers supplying the original route-map shape.
        if name is None and route.get(model) == endpoint_name:
            name = endpoint_name
    else:
        matches = {value for key, value in route.items()
                   if key == model or (isinstance(key, tuple) and key[1] == model)}
        if len(matches) > 1:
            raise TransportError(f"model {model!r} needs an explicit endpoint")
        name = next(iter(matches), None)
    if name is None:
        raise TransportError(
            f"no endpoint is routed for model {model!r}; "
            f"routed models: {', '.join(sorted(map(str, route))) or 'none'}"
        )
    endpoint = endpoints.get(name)
    if endpoint is None:
        raise TransportError(
            f"model {model!r} is routed to endpoint {name!r}, which is not configured; "
            f"configured: {', '.join(sorted(endpoints)) or 'none'}"
        )
    return endpoint


def _api_key(endpoint: Endpoint, api_keys: Mapping[str, str]) -> str:
    """This endpoint's credential, or a refusal that names the endpoint and nothing else.

    Not the reference either, which this used to quote. An `api_key_ref` that is a pasted
    credential is identifier-shaped, so it satisfies the `env:` rule and arrives here
    intact — and a `TransportError` goes to a terminal and to a model's context window.
    The endpoint name is what a reader acts on; the reference is in their own config file.
    """
    if endpoint.api_key_ref == "none" and endpoint.name in api_keys:
        return ""
    key = api_keys.get(endpoint.name, "")
    if not key:
        raise TransportError(
            f"no API key was resolved for endpoint {endpoint.name!r}; "
            "check that endpoint's api_key_ref and the variable it names"
        )
    return key


def lens_call(
    *,
    endpoints: Mapping[str, Endpoint],
    route: Mapping[Any, str],
    api_keys: Mapping[str, str],
    request: RequestFn,
) -> Callable[..., Awaitable[RawResponse]]:
    """A `run.CallFn` that resolves its endpoint per call, from the model it is given.

    The return type is spelled structurally rather than as `run.CallFn` because `run`
    imports this module. The token cap arrives per call: it is the lens budget, which the
    run engine owns.

    The endpoint is resolved per call rather than bound once, because a panel may span
    providers — and the trust that endpoint carries rides back on the response, so the
    identity assessment several stages later is made against the endpoint that actually
    answered rather than against a run-wide average of them.
    """

    async def call(
        *,
        model: str,
        messages: list[dict[str, Any]],
        token_cap: int | None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        endpoint: str | None = None,
        request_options: Mapping[str, Any] | None = None,
    ) -> RawResponse:
        resolved = _endpoint_for(model, endpoints, route, endpoint)
        if resolved.protocol != providers.PROTOCOL:
            raise TransportError("unsupported endpoint protocol")
        raw = await call_api(
            endpoint=resolved.url,
            api_key=_api_key(resolved, api_keys),
            model=model,
            messages=messages,
            token_cap=token_cap,
            request=request,
            tools=tools,
            tool_choice=tool_choice,
            profile=resolved.profile,
            request_options=request_options,
        )
        return replace(raw, trusted_echo=resolved.trusted_echo)

    return call
