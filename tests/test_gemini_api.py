"""gemini_api reaches the Gemini API with a Keychain key; agy is selectable beside it."""

import asyncio
import subprocess

import pytest

from glovesoff import config, http, panel, providers, transport

KEY = "AIzaFAKE-gemini-test-key-0123456789"


@pytest.fixture
def settings():
    return {
        "panel": ["glm"],
        "runners": {
            "claude_account": {"adapter": "claude", "executable": "/unused/claude",
                               "model": "claude-test"},
            "codex_account": {"adapter": "codex", "executable": "/unused/codex",
                              "model": "gpt-test"},
            "agy_account": {"adapter": "agy", "executable": "/unused/agy",
                            "model": "gemini-4-argon-high"},
        },
        "endpoints": {"gemini": {"profile": "gemini"}},
        "models": {"gemini_argon": {"endpoint": "gemini", "model": "gemini-4-argon",
                                    "context_window_tokens": 1048576,
                                    "max_output_tokens": 32768}},
        "lenses": {
            "claude_review": {"runner": "claude_account"},
            "codex_review": {"runner": "codex_account"},
            "agy": {"runner": "agy_account"},
            "gemini_api": {"route": "gemini_argon"},
        },
    }


def test_agy_and_gemini_api_are_both_selectable(settings):
    """agy is allowed again (Antigravity terms, clause 6); gemini_api stays as a paid route."""
    selected = panel.for_host(settings, "claude", ["agy", "gemini_api"])
    plan = panel.dispatch_plan(panel.with_exclusions(selected, ["claude"]))
    lenses = {lens.name: lens for lens in plan.lenses}
    assert lenses["agy"].transport == "agy_cli" and lenses["agy"].family == "gemini"
    assert lenses["gemini_api"].transport == "api"


def test_gemini_api_lens_resolves_to_the_gemini_endpoint(settings):
    selected = panel.for_host(settings, "claude", ["gemini_api"])
    plan = panel.dispatch_plan(panel.with_exclusions(selected, ["claude"]))
    lens = {lens.name: lens for lens in plan.lenses}["gemini_api"]
    assert lens.transport == "api" and lens.model == "gemini-4-argon"
    assert lens.family == "gemini"
    endpoint = config.endpoints(settings)["gemini"]
    assert endpoint.url == providers.PRESETS["gemini"][0]
    assert endpoint.api_key_ref == "keychain:gemini-api-key"
    assert endpoint.profile == "gemini"


def _security(stdout, returncode=0):
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr="")
    return run, seen


def test_keychain_key_is_read_without_argv_exposure(settings, monkeypatch):
    run, seen = _security(KEY + "\n")
    monkeypatch.setattr(subprocess, "run", run)
    endpoints = config.endpoints(settings)
    keys = config.api_keys(endpoints, {("gemini", "gemini-4-argon"): "gemini"}, {})
    assert keys == {"gemini": KEY}
    assert seen == [["/usr/bin/security", "find-generic-password", "-s", "gemini-api-key",
                     "-w"]]
    assert all(KEY not in part for part in seen[0])
    assert KEY not in repr(endpoints)


@pytest.mark.parametrize("stdout,code", [("", 44), ("short", 0), ("has space in it", 0)])
def test_keychain_failure_names_endpoint_not_value(settings, monkeypatch, stdout, code):
    monkeypatch.setattr(subprocess, "run", _security(stdout, code)[0])
    with pytest.raises(config.ConfigError) as caught:
        config.api_keys(config.endpoints(settings),
                        {("gemini", "gemini-4-argon"): "gemini"}, {})
    assert "'gemini'" in str(caught.value) and "Keychain" in str(caught.value)
    assert stdout.strip() == "" or stdout.strip() not in str(caught.value)


@pytest.mark.parametrize("ref", ["keychain:", "keychain:bad name", "keychain:" + "x" * 65,
                                 "keychain:../x"])
def test_bad_keychain_refs_are_refused(ref):
    with pytest.raises(config.ConfigError):
        config._check_key_ref("api_key_ref", ref)


def test_request_carries_key_only_in_auth_header():
    sent = {}

    async def request(url, payload, headers):
        sent.update(url=url, payload=payload, headers=headers)
        return {"model": "gemini-4-argon", "choices": [{"message": {"content": "ok"},
                                                         "finish_reason": "stop"}]}

    raw = asyncio.run(transport.call_api(
        endpoint=providers.PRESETS["gemini"][0], api_key=KEY, model="gemini-4-argon",
        messages=[{"role": "user", "content": "captured source"}], token_cap=100,
        request=request, profile="gemini"))
    assert raw.text == "ok"
    assert sent["url"] == ("https://generativelanguage.googleapis.com/v1beta/openai/"
                           "chat/completions")
    assert sent["headers"]["Authorization"] == f"Bearer {KEY}"
    assert KEY not in sent["url"] and KEY not in repr(sent["payload"])
    assert sent["payload"]["messages"][0]["content"] == "captured source"


def test_free_tier_429_names_billing_and_hides_key():
    async def request(url, payload, headers):
        raise http.HttpError(
            f"POST {url} returned HTTP 429: You exceeded your current quota ... "
            "generate_content_free_tier_requests, limit: 0")

    with pytest.raises(transport.TransportError) as caught:
        asyncio.run(transport.call_api(
            endpoint=providers.PRESETS["gemini"][0], api_key=KEY, model="gemini-4-argon",
            messages=[{"role": "user", "content": "x"}], token_cap=10, request=request,
            profile="gemini"))
    assert str(caught.value).startswith(
        "Gemini API quota: enable billing on the key's project.")
    assert KEY not in str(caught.value)
