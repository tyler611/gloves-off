import asyncio
import json

import pytest

from glovesoff import http, prompts, registry, run, transport


def lens(name, model, stance="adversarial"):
    return registry.Lens(name=name, transport="api", model=model,
                         sight="blind", stance=stance)


PANEL = (
    lens("glm", "zhipu/glm-5.3-flash"),
    lens("minimax", "minimax/minimax-m3"),
    lens("deepseek", "deepseek/deepseek-v4-pro", stance="adversarial"),
)

FINDING = {
    "claim": "off-by-one", "failure_scenario": "n=0 reads index -1",
    "severity": "HIGH", "confidence": "high",
    "anchor": {"kind": "code", "file": "app.py", "start": 1, "end": 2},
}


def responder(**by_model):
    async def call(*, model, messages, token_cap, **options):
        behaviour = by_model.get(model, "ok")
        if behaviour == "boom":
            raise transport.TransportError(f"{model}: provider error")
        if behaviour == "slow":
            await asyncio.sleep(5)
        if behaviour == "prose":
            return transport.RawResponse(text="Looks fine!", reported_model=model,
                                         usage=transport.Usage())
        return transport.RawResponse(
            text=json.dumps({"findings": [FINDING]}), reported_model=model,
            usage=transport.Usage(prompt_tokens=10, completion_tokens=5),
        )
    return call


# --- prompts --------------------------------------------------------------------------










@pytest.mark.parametrize("access", ["captured_repository_tools", "captured_repository_cli"])
def test_discovery_traces_completion_and_test_regressions_only_in_discovery(access):
    discovery = prompts.build_lens_prompt("adversarial", "diff", access=access)
    followup = prompts.build_lens_prompt(
        "adversarial", "question", access=access, purpose="recruitment",
    )
    for check in ("next caller", "When tests change"):
        assert check in discovery and check not in followup


def test_an_unknown_stance_is_rejected():
    with pytest.raises(ValueError):
        prompts.stance_prompt("wanderer")


# --- transport ------------------------------------------------------------------------


def fake(response):
    async def _request(url, payload, headers):
        return response
    return _request


OK = {
    "model": "zhipu/glm-5.3-flash",
    "choices": [{"message": {"content": '{"findings": []}'}}],
    "usage": {"prompt_tokens": 100, "completion_tokens": 20},
}


async def test_a_successful_call_returns_text_and_reported_model():
    got = await transport.call_api(
        endpoint="https://example.invalid/v1", api_key="k",
        model="zhipu/glm-5.3-flash", messages=[{"role": "user", "content": "p"}],
        token_cap=1000, request=fake(OK),
    )
    assert got.text == '{"findings": []}'
    assert got.reported_model == "zhipu/glm-5.3-flash"


async def test_absent_usage_is_none_never_zero():
    got = await transport.call_api(
        endpoint="e", api_key="k", model="m", messages=[{"role": "user", "content": "p"}],
        token_cap=10, request=fake({**OK, "usage": {}}),
    )
    assert got.usage.prompt_tokens is None
    assert got.usage.cost_usd is None


async def test_an_empty_completion_is_a_transport_error():
    response = {"model": "m", "choices": [{"message": {"content": "   "}}]}
    with pytest.raises(transport.TransportError):
        await transport.call_api(endpoint="e", api_key="k", model="m",
                                 messages=[{"role": "user", "content": "p"}],
                                 token_cap=10, request=fake(response))


@pytest.mark.parametrize("finish,shown", [
    ("stop", "stop"), (None, "missing"), ("content_filter", "content_filter"),
    ("PRIVATE_PROVIDER_LABEL", "unknown"),
])
async def test_an_empty_completion_names_only_its_fixed_finish_class(finish, shown):
    """The fixed class says why; the provider's own label could echo source or credentials."""
    response = {"model": "m", "choices": [{"finish_reason": finish, "message": {
        "content": "", "reasoning_content": "PRIVATE_REASONING"}}]}
    with pytest.raises(transport.TransportError) as excinfo:
        await transport.call_api(endpoint="e", api_key="k", model="m", messages=[],
                                 token_cap=10, request=fake(response))
    assert str(excinfo.value) == f"m: completion was empty (finish_reason={shown})"


async def test_an_empty_truncated_completion_is_returned_as_truncation():
    """Reasoning can spend the whole cap. The run loop classifies truncation by turn."""
    response = {"model": "m", "choices": [{"finish_reason": "length", "message": {
        "content": None, "reasoning_content": "PRIVATE_REASONING"}}]}
    got = await transport.call_api(endpoint="e", api_key="k", model="m", messages=[],
                                   token_cap=10, request=fake(response))
    assert (got.text, got.finish_reason, got.tool_calls) == ("", "length", ())
    assert got.diagnostics == {
        "finish_reason": "length", "content_chars": None, "reasoning_present": True,
    }


async def test_a_malformed_finish_reason_is_refused_before_the_empty_check():
    response = {"model": "m", "choices": [{"finish_reason": ["length"],
                                           "message": {"content": ""}}]}
    with pytest.raises(transport.TransportError, match="invalid finish reason"):
        await transport.call_api(endpoint="e", api_key="k", model="m", messages=[],
                                 token_cap=10, request=fake(response))


async def test_a_provider_error_body_is_a_transport_error_naming_it():
    response = {"error": {"message": "rate limited", "code": 429}}
    with pytest.raises(transport.TransportError) as excinfo:
        await transport.call_api(endpoint="e", api_key="k", model="m",
                                 messages=[{"role": "user", "content": "p"}],
                                 token_cap=10, request=fake(response))
    assert "rate limited" in str(excinfo.value)


async def test_the_api_key_never_appears_in_an_error_message():
    async def boom(url, payload, headers):
        raise RuntimeError("connection reset")

    with pytest.raises(transport.TransportError) as excinfo:
        await transport.call_api(endpoint="e", api_key="sk-secret-value", model="m",
                                 messages=[{"role": "user", "content": "p"}],
                                 token_cap=10, request=boom)
    assert "sk-secret-value" not in str(excinfo.value)


async def test_an_http_diagnostic_reaches_the_user_intact():
    """`http.post_json` builds the only message that separates a wrong key from a rate limit
    from an HTML gateway page, and it arrives already redacted and bounded. Reporting the
    type name alone made all three read `request to m failed: HttpError`, and since the
    engine turns a failed lens into `every lens failed`, the user was left with nothing to
    act on."""
    async def refuse(url, payload, headers):
        raise http.HttpError("POST https://example.invalid/v1/chat/completions returned "
                             "HTTP 429: slow down")

    with pytest.raises(transport.TransportError) as excinfo:
        await transport.call_api(endpoint="e", api_key="k", model="m",
                                 messages=[{"role": "user", "content": "p"}],
                                 token_cap=10, request=refuse)
    assert "429" in str(excinfo.value)
    assert "slow down" in str(excinfo.value)


async def test_a_failure_of_any_other_kind_is_named_by_type_alone():
    """The quoting is narrow on purpose. An arbitrary library's exception text can carry the
    request it was handed, headers and key included, so anything but this package's own
    `HttpError` is reported by type."""
    async def boom(url, payload, headers):
        raise RuntimeError("while sending Authorization: <the key>")

    with pytest.raises(transport.TransportError) as excinfo:
        await transport.call_api(endpoint="e", api_key="k", model="m",
                                 messages=[{"role": "user", "content": "p"}],
                                 token_cap=10, request=boom)
    assert "RuntimeError" in str(excinfo.value)
    assert "Authorization" not in str(excinfo.value)


async def test_the_whole_message_list_reaches_the_provider():
    """The proctor and challenger loops are multi-turn. A transport that flattened them to
    one prompt would throw away the tool results the verdict rests on."""
    sent = {}

    async def capture(url, payload, headers):
        sent.update(payload)
        return OK

    turns = [
        {"role": "user", "content": "verify this"},
        {"role": "assistant", "content": "calling read_file"},
        {"role": "user", "content": "app.py lines 1-2: ..."},
    ]
    await transport.call_api(endpoint="e", api_key="k", model="m", messages=turns,
                             token_cap=10, request=capture)

    assert sent["messages"] == turns


async def test_reasoning_tokens_are_read_from_the_nested_details():
    """OpenAI-compatible providers nest it under completion_tokens_details. Reading only the
    top level reported None for every one of them."""
    body = {**OK, "usage": {"prompt_tokens": 1, "completion_tokens": 2,
                            "completion_tokens_details": {"reasoning_tokens": 7}}}
    got = await transport.call_api(endpoint="e", api_key="k", model="m", messages=[],
                                   token_cap=10, request=fake(body))
    assert got.usage.reasoning_tokens == 7


async def test_a_top_level_reasoning_count_wins_over_the_nested_one():
    """A provider that reports it at the top level means it there."""
    body = {**OK, "usage": {"reasoning_tokens": 3,
                            "completion_tokens_details": {"reasoning_tokens": 7}}}
    got = await transport.call_api(endpoint="e", api_key="k", model="m", messages=[],
                                   token_cap=10, request=fake(body))
    assert got.usage.reasoning_tokens == 3


async def test_reasoning_tokens_nobody_reported_are_unknown_not_zero():
    body = {**OK, "usage": {"prompt_tokens": 1, "completion_tokens": 2}}
    got = await transport.call_api(endpoint="e", api_key="k", model="m", messages=[],
                                   token_cap=10, request=fake(body))
    assert got.usage.reasoning_tokens is None


async def test_a_cost_the_provider_did_not_report_stays_unknown():
    """Most providers report no cost at all. A zero here would be the fabricated zero §14
    forbids, and `Ledger.has_unknown` would never learn the total is a lower bound."""
    got = await transport.call_api(endpoint="e", api_key="k", model="m", messages=[],
                                   token_cap=10, request=fake(OK))
    assert got.usage.cost_usd is None


DEFAULT_ENDPOINT = transport.Endpoint(
    name="default", url="https://example.invalid/v1", api_key_ref="env:A",
    trusted_echo=True,
)
GATEWAY_ENDPOINT = transport.Endpoint(
    name="gateway", url="https://gateway.example.com/v1", api_key_ref="env:B",
    trusted_echo=False,
)
ENDPOINTS = {"default": DEFAULT_ENDPOINT, "gateway": GATEWAY_ENDPOINT}
ROUTE = {"zhipu/glm-5.3-flash": "default", "minimax/minimax-m3": "gateway"}
API_KEYS = {"default": "key-default", "gateway": "key-gateway"}


def recording():
    """A request function that records where each call went and with which credential."""
    seen = []

    async def _request(url, payload, headers):
        seen.append((url, headers["Authorization"], payload["model"]))
        return {**OK, "model": payload["model"]}
    return seen, _request


async def test_the_lens_factory_produces_a_run_callable():
    call = transport.lens_call(endpoints=ENDPOINTS, route=ROUTE, api_keys=API_KEYS,
                               request=fake(OK))
    got = await call(model="zhipu/glm-5.3-flash",
                     messages=[{"role": "user", "content": "p"}], token_cap=10)
    assert got.text == '{"findings": []}'
    assert got.reported_model == "zhipu/glm-5.3-flash"


async def test_each_lens_model_reaches_its_own_endpoint_with_its_own_key():
    """The whole point of the endpoints table: a panel may span providers, and a key from
    one of them must never be sent to another."""
    seen, request = recording()
    call = transport.lens_call(endpoints=ENDPOINTS, route=ROUTE, api_keys=API_KEYS,
                               request=request)

    await call(model="zhipu/glm-5.3-flash", messages=[], token_cap=10)
    await call(model="minimax/minimax-m3", messages=[], token_cap=10)

    assert seen[0][0].startswith("https://example.invalid/v1")
    assert seen[0][1] == "Bearer key-default"
    assert seen[1][0].startswith("https://gateway.example.com/v1")
    assert seen[1][1] == "Bearer key-gateway"


async def test_a_lens_response_carries_the_trust_of_the_endpoint_that_served_it():
    """§9 rides on the response because only the response knows who answered."""
    call = transport.lens_call(endpoints=ENDPOINTS, route=ROUTE, api_keys=API_KEYS,
                               request=fake(OK))

    trusted = await call(model="zhipu/glm-5.3-flash", messages=[], token_cap=10)
    untrusted = await call(model="minimax/minimax-m3", messages=[], token_cap=10)

    assert trusted.trusted_echo is True
    assert untrusted.trusted_echo is False








async def test_an_unrouted_model_refuses_rather_than_dialling_a_default():
    """Sending an unenumerated model to whichever endpoint is first would bill a provider
    the user never pointed it at."""
    call = transport.lens_call(endpoints=ENDPOINTS, route=ROUTE, api_keys=API_KEYS,
                               request=fake(OK))
    with pytest.raises(transport.TransportError) as excinfo:
        await call(model="vendor/unrouted", messages=[], token_cap=10)
    assert "vendor/unrouted" in str(excinfo.value)


async def test_a_routed_endpoint_with_no_resolved_key_refuses_before_the_request():
    dispatched = []

    async def never(url, payload, headers):
        dispatched.append(url)
        raise AssertionError("a refusal must happen before any request")

    call = transport.lens_call(endpoints=ENDPOINTS, route=ROUTE,
                               api_keys={"default": "key-default"}, request=never)
    with pytest.raises(transport.TransportError) as excinfo:
        await call(model="minimax/minimax-m3", messages=[], token_cap=10)
    assert "gateway" in str(excinfo.value)
    assert dispatched == []


async def test_the_unresolved_key_refusal_does_not_echo_the_reference():
    """The same rule `config.api_keys` obeys, at the other place a reference is printed.

    An `api_key_ref` that is a pasted credential is identifier-shaped, so it passes the
    `env:` check; this message quoted it verbatim, and a `TransportError` reaches a
    terminal and an agent's context window alike.
    """
    opaque = "a9f3" * 8
    endpoints = {
        "gateway": transport.Endpoint(name="gateway", url="https://g.invalid/v1",
                                      api_key_ref=f"env:{opaque}", trusted_echo=False),
    }

    async def never(url, payload, headers):
        raise AssertionError("a refusal must happen before any request")

    call = transport.lens_call(endpoints=endpoints, route={"vendor/m": "gateway"},
                               api_keys={}, request=never)
    with pytest.raises(transport.TransportError) as excinfo:
        await call(model="vendor/m", messages=[], token_cap=10)

    message = str(excinfo.value)
    assert opaque not in message, "the refusal echoed the api_key_ref"
    assert "gateway" in message


# --- roles ----------------------------------------------------------------------------
















# --- run engine -----------------------------------------------------------------------


async def test_every_lens_produces_a_result():
    results = await run.dispatch(PANEL, context_text="ctx", call=responder(),
                                 token_cap=100, watchdog_seconds=5)
    assert {r.lens for r in results} == {"glm", "minimax", "deepseek"}
    assert all(r.status == "completed" for r in results)


async def test_candidates_carry_their_lens_stance_and_family():
    results = await run.dispatch(PANEL, context_text="ctx", call=responder(),
                                 token_cap=100, watchdog_seconds=5)
    scout = next(r for r in results if r.lens == "deepseek")
    assert scout.candidates[0].stance == "adversarial"
    assert scout.candidates[0].family == "deepseek"
    assert scout.candidates[0].claim_id


async def test_candidates_carry_the_assurance_of_the_response():
    """§9: assurance must reach the corroboration count, which happens stages later."""
    results = await run.dispatch(PANEL, context_text="ctx", call=responder(),
                                 token_cap=100, watchdog_seconds=5, trusted_echo=True)
    candidate = results[0].candidates[0]
    assert candidate.assurance == "echoed"
    assert candidate.model == results[0].model
    assert candidate.assurance == "echoed"


async def test_an_untrusted_endpoint_yields_candidates_that_cannot_corroborate():
    results = await run.dispatch(PANEL, context_text="ctx", call=responder(),
                                 token_cap=100, watchdog_seconds=5, trusted_echo=False)
    assert results[0].candidates[0].assurance == "asserted"


def endpoint_responder(trusted_by_model):
    """Lens responses that name their own endpoint's trust, as the factories produce."""
    async def call(*, model, messages, token_cap, **options):
        return transport.RawResponse(
            text=json.dumps({"findings": [FINDING]}), reported_model=model,
            usage=transport.Usage(), trusted_echo=trusted_by_model[model],
        )
    return call


async def test_the_endpoint_that_answered_decides_the_lens_assurance():
    """Two lenses, two endpoints, one run: the trusted one may corroborate and the
    untrusted one may not, and the run-level default does not overrule either."""
    trust = {lens.model: lens.model.startswith("zhipu/") for lens in PANEL}
    results = await run.dispatch(PANEL, context_text="ctx",
                                 call=endpoint_responder(trust), token_cap=100,
                                 watchdog_seconds=5, trusted_echo=False)

    by_lens = {r.lens: r for r in results}
    assert by_lens["glm"].candidates[0].assurance == "echoed"
    assert by_lens["minimax"].candidates[0].assurance == "asserted"


async def test_a_run_level_default_never_overrules_an_endpoint_that_said_no():
    """The direction that matters. A user who trusts their own provider must not thereby
    grant that credibility to a gateway they do not control — the borrowed corroboration
    §9 exists to prevent. (The other direction, an unset response honouring the run-level
    default, is already pinned by `test_candidates_carry_the_assurance_of_the_response`.)"""
    trust = {lens.model: False for lens in PANEL}
    results = await run.dispatch(PANEL, context_text="ctx",
                                 call=endpoint_responder(trust), token_cap=100,
                                 watchdog_seconds=5, trusted_echo=True)

    assert all(r.candidates[0].assurance == "asserted" for r in results)


async def test_one_failing_lens_does_not_fail_the_run():
    call = responder(**{"zhipu/glm-5.3-flash": "boom"})
    results = await run.dispatch(PANEL, context_text="ctx", call=call,
                                 token_cap=100, watchdog_seconds=5)
    failed = next(r for r in results if r.lens == "glm")
    assert failed.status == "failed"
    assert "provider error" in failed.diagnostic
    assert sum(r.status == "completed" for r in results) == 2


async def test_unparseable_prose_is_a_lens_failure_not_an_empty_review():
    call = responder(**{"zhipu/glm-5.3-flash": "prose"})
    results = await run.dispatch(PANEL, context_text="ctx", call=call,
                                 token_cap=100, watchdog_seconds=5)
    failed = next(r for r in results if r.lens == "glm")
    assert failed.status == "failed"
    assert failed.candidates == ()


async def test_a_hanging_lens_is_killed_by_its_watchdog():
    call = responder(**{"zhipu/glm-5.3-flash": "slow"})
    results = await run.dispatch(PANEL, context_text="ctx", call=call,
                                 token_cap=100, watchdog_seconds=0.1)
    failed = next(r for r in results if r.lens == "glm")
    assert failed.status == "failed"
    assert "watchdog" in failed.diagnostic.lower()


async def test_dispatch_returns_failures_for_persistence():
    call = responder(**{
        "zhipu/glm-5.3-flash": "boom",
        "minimax/minimax-m3": "boom",
        "deepseek/deepseek-v4-pro": "boom",
    })
    results = await run.dispatch(PANEL, context_text="ctx", call=call,
                                 token_cap=100, watchdog_seconds=5)
    assert all(r.status == "failed" and not r.usable for r in results)


async def test_lenses_run_concurrently_not_serially():
    async def slow_ok(*, model, messages, token_cap, **options):
        await asyncio.sleep(0.2)
        return transport.RawResponse(text=json.dumps({"findings": []}),
                                     reported_model=model, usage=transport.Usage())

    loop = asyncio.get_running_loop()
    start = loop.time()
    await run.dispatch(PANEL, context_text="ctx", call=slow_ok,
                       token_cap=100, watchdog_seconds=5)
    assert loop.time() - start < 0.5, "three 0.2s lenses should overlap, not queue"


def test_artifacts_are_written_owner_only(tmp_path):
    results = (
        run.LensResult(lens="glm", family="glm", stance="adversarial", model="m",
                       assurance="echoed", candidates=(), usage=transport.Usage(),
                       status="completed"),
    )
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    run.write_artifacts(run_dir, results, "the context")

    assert (run_dir / "context.md").read_text() == "the context"
    assert json.loads((run_dir / "run.json").read_text())["lenses"][0]["lens"] == "glm"
    assert (run_dir / "context.md").stat().st_mode & 0o777 == 0o600


def test_a_new_run_directory_is_private(tmp_path):
    assert run.new_run_dir(tmp_path).stat().st_mode & 0o777 == 0o700
