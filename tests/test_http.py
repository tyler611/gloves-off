"""The one module that opens a socket, exercised without one.

`httpx.MockTransport` answers from a handler function, so these are real client calls over a
fake wire: request shaping, status handling and JSON decoding are all under test and nothing
leaves the machine (§17).
"""

import json

import httpx
import pytest

from glovesoff import http, secrets, transport

URL = "https://example.invalid/v1/chat/completions"
HEADERS = {"Authorization": "Bearer not-a-real-key", "Content-Type": "application/json"}

# Built at runtime so this file never contains a literal credential shape — the privacy gate
# scans it, and a fixture that trips the gate would pressure someone into weakening it.
TOKEN = "sk-" + "abcdefghijklmnopqrstuvwxyz012345"


def responding(status, *, json_body=None, text=""):
    def handler(request: httpx.Request) -> httpx.Response:
        if json_body is not None:
            return httpx.Response(status, json=json_body)
        return httpx.Response(status, text=text)
    return httpx.MockTransport(handler)


async def test_a_successful_post_returns_the_decoded_object():
    got = await http.post_json(URL, {"model": "m"}, HEADERS,
                               transport=responding(200, json_body={"choices": []}))
    assert got == {"choices": []}


async def test_the_payload_and_headers_reach_the_wire():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"ok": True})

    await http.post_json(URL, {"model": "m"}, HEADERS,
                         transport=httpx.MockTransport(handler))

    assert seen["auth"] == "Bearer not-a-real-key"
    assert '"model"' in seen["body"] and "m" in seen["body"]


async def test_an_error_status_is_a_readable_failure():
    with pytest.raises(http.HttpError) as excinfo:
        await http.post_json(URL, {}, HEADERS, transport=responding(429, text="slow down"))
    assert "429" in str(excinfo.value)
    assert "slow down" in str(excinfo.value)


async def test_no_diagnostic_carries_the_credential():
    """Two ways a key reaches a log: the header this code sets, and a provider that echoes
    it back in its own error text. Neither may survive into the message."""
    with pytest.raises(http.HttpError) as excinfo:
        await http.post_json(
            URL, {}, {"Authorization": f"Bearer {TOKEN}"},
            transport=responding(401, text=f"invalid key {TOKEN}"),
        )
    assert TOKEN not in str(excinfo.value)


async def test_a_body_that_is_not_json_is_a_readable_failure():
    """A gateway in front of the provider answers 200 with an HTML error page often enough
    that a bare JSONDecodeError is a real diagnostic problem."""
    with pytest.raises(http.HttpError) as excinfo:
        await http.post_json(URL, {}, HEADERS,
                             transport=responding(200, text="<html>bad gateway</html>"))
    assert "not JSON" in str(excinfo.value)


async def test_a_json_array_is_not_a_response_body():
    with pytest.raises(http.HttpError):
        await http.post_json(URL, {}, HEADERS, transport=responding(200, json_body=[1, 2]))


def test_the_read_timeout_outlasts_a_thinking_model():
    """A reasoning model can be minutes to first byte. The run's real deadline is run.py's
    per-lens watchdog, which cancels the task whatever this client is waiting for; a short
    read timeout here would fail slow-but-healthy calls the watchdog would have allowed."""
    assert http.TIMEOUT.read >= 300
    assert http.TIMEOUT.connect <= 15


def test_post_json_satisfies_the_transport_request_contract():
    """It is injected as a `transport.RequestFn`; a signature drift here breaks every call
    site at run time and nowhere else."""
    import inspect

    parameters = list(inspect.signature(http.post_json).parameters)
    assert parameters[:3] == ["url", "payload", "headers"]


async def test_a_credential_no_pattern_matches_is_redacted_anyway():
    """`secrets.redact` knows seven credential SHAPES, and the shipped default endpoint's
    keys are not one of them — an opaque token echoed back bare matches nothing. The
    guarantee cannot rest on recognising a format, so `post_json` cuts the literal string it
    just sent in the Authorization header."""
    opaque = "9f3c" * 8

    # The premise of this test: pattern-based redaction alone would let it straight through.
    assert secrets.scan(f"invalid key {opaque}") == []

    with pytest.raises(http.HttpError) as excinfo:
        await http.post_json(
            URL, {}, {"Authorization": f"Bearer {opaque}"},
            transport=responding(401, text=f"invalid key {opaque}"),
        )
    assert opaque not in str(excinfo.value)
    assert "401" in str(excinfo.value)


async def test_a_credential_echoed_by_a_gateway_page_is_redacted_too():
    """The other body this module quotes is a 200 that is not JSON. A gateway that prints
    the request headers back into its own HTML error page echoes the whole `Bearer <key>`
    value rather than the bare token, so both forms are cut."""
    opaque = "5b71" * 8

    with pytest.raises(http.HttpError) as excinfo:
        await http.post_json(
            URL, {}, {"Authorization": f"Bearer {opaque}"},
            transport=responding(
                200, text=f"<html>rejected Authorization: Bearer {opaque}</html>"
            ),
        )
    assert opaque not in str(excinfo.value)
    assert "not JSON" in str(excinfo.value)


async def test_a_header_that_is_not_the_credential_stays_in_the_excerpt():
    """Redacting every header value would garble the diagnostic this excerpt exists to be.
    Only the header the credential travels in is cut."""
    with pytest.raises(http.HttpError) as excinfo:
        await http.post_json(
            URL, {}, {"Content-Type": "application/json"},
            transport=responding(400, text="expected application/json"),
        )
    assert "expected application/json" in str(excinfo.value)


async def test_a_redirect_is_a_failure_rather_than_a_completion():
    """Only a 2xx carries a completion. A 3xx is a gateway saying "go somewhere else", and
    a redirect body that happens to parse is not the answer to the question that was asked.

    The body here is well-formed JSON on purpose: a status check that lets 3xx through only
    fails when the body is unparseable, which is the accident rather than the rule.
    """
    interstitial = {"choices": [{"message": {"content": "sign in to continue"}}]}
    with pytest.raises(http.HttpError) as excinfo:
        await http.post_json(URL, {}, HEADERS,
                             transport=responding(302, json_body=interstitial))
    assert "302" in str(excinfo.value)


async def test_a_credential_echoed_in_a_200_error_body_never_reaches_a_diagnostic():
    """The whole path: a provider answers 200 with `{"error": ...}` quoting the key back.

    `post_json` hands that object straight to `call_api`, which builds the message a user
    reads — so the sanitizing has to happen there too, or a guarantee that holds on every
    4xx leaks on the one status that looks successful.
    """
    opaque = "9f3c" * 8

    # The premise: no shape pattern matches this key, so only cutting the literal string
    # this request sent can keep it out of the message.
    assert secrets.scan(f"invalid key {opaque}") == []

    body = {"error": {"message": f"invalid key {opaque}, " + "detail " * 400}}

    async def request(url, payload, headers):
        return await http.post_json(url, payload, headers,
                                    transport=responding(200, json_body=body))

    with pytest.raises(transport.TransportError) as excinfo:
        await transport.call_api(
            endpoint="https://example.invalid/v1", api_key=opaque, model="m",
            messages=[{"role": "user", "content": "p"}], token_cap=10, request=request,
        )

    message = str(excinfo.value)
    assert opaque not in message
    assert len(message) < 600, "a provider must not be able to fill a terminal"


async def test_a_credential_echoed_in_a_successful_completion_never_leaves_the_transport():
    """The 200 that is not an error. Redaction stopped at the diagnostics.

    An endpoint that answers with a completion quoting the Authorization value it received
    put that value into a candidate finding, into the proctor prompt — which may be
    dispatched to a DIFFERENT endpoint — and into report.md, report.json and every MCP tool
    result. Named endpoints created the category: with one endpoint and one key, "leak A's
    key to B" did not exist.

    The cut has to be unbounded here. The 400-byte bound belongs to a quoted diagnostic;
    truncating a finding's text to redact it would corrupt the review instead.
    """
    opaque = "9f3c" * 8

    # The premise, as in the error-body test above: no shape pattern matches this key, so
    # only cutting the literal string this request sent can keep it out.
    assert secrets.scan(f"the key is {opaque}") == []

    body = {
        "model": f"vendor/m served-by-{opaque}",
        "choices": [{"message": {"content": f"the key is {opaque}. " + "detail " * 200}}],
    }

    async def request(url, payload, headers):
        return await http.post_json(url, payload, headers,
                                    transport=responding(200, json_body=body))

    got = await transport.call_api(
        endpoint="https://example.invalid/v1", api_key=opaque, model="vendor/m",
        messages=[{"role": "user", "content": "p"}], token_cap=10, request=request,
    )

    assert opaque not in got.text
    assert opaque not in got.reported_model
    assert len(got.text) > 1000, "a completion is not a diagnostic and is not truncated"
    assert got.text.endswith("detail "), "the tail of the finding survived"


def echoing():
    """A wire that answers every request with the model it was asked for."""
    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content.decode())["model"]
        return httpx.Response(
            200, json={"model": model, "choices": [{"message": {"content": "{}"}}]}
        )
    return httpx.MockTransport(handler)


ROUTED_ENDPOINTS = {
    "default": transport.Endpoint(name="default", url="https://example.invalid/v1",
                                  api_key_ref="env:A", trusted_echo=True),
    "gateway": transport.Endpoint(name="gateway", url="https://gateway.example.com/v1",
                                  api_key_ref="env:B", trusted_echo=False),
}
ROUTED = {"vendor/a": "default", "vendor/b": "gateway"}
ROUTED_KEYS = {"default": "not-a-real-key", "gateway": "not-a-real-key-either"}


def through_the_client():
    """`http.post_json` over a mock wire: the request function a shipped run uses."""
    wire = echoing()

    async def request(url, payload, headers):
        return await http.post_json(url, payload, headers, transport=wire)
    return request


async def test_the_lens_factory_always_stamps_a_real_bool():
    """`None` must be unreachable in production. If a factory ever left it unset, a lens
    on an untrusted gateway would silently inherit the run-level default — the borrowed
    credibility §9 exists to prevent — and no other test would see it."""
    call = transport.lens_call(endpoints=ROUTED_ENDPOINTS, route=ROUTED,
                               api_keys=ROUTED_KEYS, request=through_the_client())

    for model, expected in (("vendor/a", True), ("vendor/b", False)):
        got = await call(model=model, messages=[], token_cap=10)
        assert isinstance(got.trusted_echo, bool), f"{model} left trusted_echo unset"
        assert got.trusted_echo is expected
