"""The one place this package opens a socket.

Everywhere else the request function is injected, which is what makes the whole pipeline
testable without a network (§17). This module is the concrete one, and it is deliberately
small: one POST, one status check, one decode.

Errors never carry the Authorization header, and a provider that echoes a credential back
inside its own error body is redacted before the message is built — a diagnostic that leaks
a key into a log is its own security incident. That second guarantee is exact rather than
heuristic: this module knows the literal credential it just sent, so it cuts that string
out of the excerpt itself and leaves `secrets.redact`'s shape patterns to catch anything
else. Exact means verbatim and only verbatim — a re-encoded key survives, which is a bound
worth stating rather than a hole worth pretending is closed. Pattern matching alone would
not have held either — the shipped default endpoint's keys are opaque strings that match
none of the seven known shapes.
"""

from __future__ import annotations

import math
from typing import Any

import httpx

from glovesoff import secrets

#: Connect fast, read slowly. A reasoning model can think for minutes before the first byte
#: of the response arrives, and the run's real deadline is `run.py`'s per-lens watchdog,
#: which cancels the task whatever this client is waiting for. A short read timeout here
#: would fail slow-but-healthy calls the watchdog would have allowed.
TIMEOUT = httpx.Timeout(connect=10.0, read=600.0, write=30.0, pool=10.0)

#: How much of a failing body to quote back: enough to identify the failure, bounded so a
#: provider cannot fill a terminal with its own HTML error page.
_EXCERPT_BYTES = 400


class HttpError(Exception):
    """A request that did not come back as a usable JSON object."""

    def __init__(self, message: str, *, response_cost: float | None = None,
                 status_code: int | None = None, retry_after: int | None = None):
        super().__init__(message)
        self.response_cost = response_cost
        self.status_code = status_code
        self.retry_after = retry_after


class JsonResponse(dict[str, Any]):
    """Response metadata cannot be forged by a key in the provider's JSON body."""

    def __init__(self, body: dict[str, Any], response_cost: float | None):
        super().__init__(body)
        self.response_cost = response_cost


def _response_cost(value: str | None) -> float | None:
    try:
        cost = float(value) if value is not None else None
        return cost if cost is not None and math.isfinite(cost) and cost >= 0 else None
    except ValueError:
        return None


def _sent_credentials(headers: dict[str, str]) -> list[str]:
    """Every exact string the request's credential could be echoed back as.

    The whole `Authorization` value and, when it is a `<scheme> <credential>` pair, the
    credential on its own: a provider quoting a bad key in its error body may print either.
    Longest first, so replacing the full value wins over replacing the bare token inside it.
    """
    literals: set[str] = set()
    for name, value in headers.items():
        # `call_api` puts the key in exactly one header. Anything else here is a content
        # type or a user agent, and redacting those would only garble the diagnostic.
        if name.lower() != "authorization":
            continue
        whole = value.strip()
        if not whole:
            continue
        literals.add(whole)
        _, _, credential = whole.partition(" ")
        if credential.strip():
            literals.add(credential.strip())
    return sorted(literals, key=len, reverse=True)


def strip_credentials(text: str, headers: dict[str, str]) -> str:
    """Cut the exact credential this request sent out of text of any length.

    This is the half of `sanitize` that is a guarantee rather than a heuristic: this module
    knows the literal string it put in the Authorization header, so it can promise that
    string does not come back out VERBATIM — where `secrets.redact` only knows `sk-…`,
    `AIza…`, `Bearer <long>` and four other shapes, none of which the shipped provider's
    opaque keys match.

    Verbatim is the whole of the claim. Base64, hex, reversed, case-varied, split across
    two lines or interleaved with zero-width characters, the same key passes straight
    through — string replacement cannot be anything else. That is not the hole it looks
    like: an endpoint hostile enough to re-encode the credential in its completion already
    holds that credential, having been sent it. What this defends is the accident — a
    provider echoing the header back in an error body, a gateway quoting the request it
    received — and a later endpoint that would otherwise read the first one's key from
    reviewer output.

    Unbounded, and separate from `sanitize` for that reason. The 400-byte excerpt belongs to
    a diagnostic quoting a provider's error page; a successful completion is a finding the
    review is built from, and truncating one to redact it would corrupt the review instead
    of protecting it. So the cut is applied to a completion and the bound is not.

    No minimum length: a one-character key would riddle the text with markers, which is
    unreadable but safe, and the alternative — a threshold — is a hole in the guarantee.
    """
    cleaned = text
    for credential in _sent_credentials(headers):
        cleaned = cleaned.replace(credential, "[REDACTED:authorization]")
    return cleaned


def sanitize(text: str, headers: dict[str, str]) -> str:
    """A bounded, credential-free quotation of anything a provider sent back.

    The exact credential goes first, then the shape patterns: `strip_credentials` is what
    the guarantee rests on, and `secrets.redact` is the heuristic that catches anything else
    a provider's error page happens to be carrying.

    Public because `transport.call_api` needs the same treatment for a different body: a
    provider that answers 200 with `{"error": {"message": …}}` quotes the key back just as
    readily as a 401 does, and a redaction guarantee that holds on one status and not the
    other is not a guarantee. One function, so the two cannot drift.
    """
    cleaned, _ = secrets.redact(strip_credentials(text, headers))
    return cleaned[:_EXCERPT_BYTES]


async def post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """POST `payload` as JSON and return the decoded object.

    Satisfies `transport.RequestFn`. `transport` exists for tests: an `httpx.MockTransport`
    answers without a socket, which is what "zero network in CI" means in practice.
    """
    async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport) as client:
        response = await client.post(url, json=payload, headers=headers)
    cost = _response_cost(response.headers.get("x-litellm-response-cost"))

    if not 200 <= response.status_code < 300:
        # Every non-2xx, not only the 4xx and 5xx: a 3xx is a gateway saying "ask somewhere
        # else", and its body — a sign-in interstitial, a "moved" page — is not a completion.
        # Letting it through to the decoder meant a redirect whose body happened to parse
        # became a review, and one whose body did not became a misleading "not JSON".
        #
        # The status and a bounded excerpt of the body — never the request headers, which
        # carry the key.
        delay = response.headers.get("retry-after", "").strip()
        raise HttpError(
            f"POST {url} returned HTTP {response.status_code}: "
            f"{sanitize(response.text, headers)}", response_cost=cost,
            status_code=response.status_code,
            retry_after=(int(delay) if delay.isascii() and delay.isdigit()
                         and len(delay) <= 9 else None),
        )

    try:
        body: Any = response.json()
    except ValueError:
        # A gateway in front of the provider answers 200 with an HTML error page often
        # enough that a bare JSONDecodeError is a real diagnostic problem.
        raise HttpError(
            f"POST {url} returned HTTP {response.status_code} with a body that is "
            f"not JSON: {sanitize(response.text, headers)}", response_cost=cost,
        ) from None

    if not isinstance(body, dict):
        raise HttpError(
            f"POST {url} returned JSON that is not an object but a "
            f"{type(body).__name__}; this is not a chat-completions response",
            response_cost=cost,
        )
    return JsonResponse(body, cost)
