"""One real call per shipped API discovery model, opt-in twice over (not CI).

This checks that the configured endpoint answers and echoes the requested model. A fake
provider cannot establish either behavior. Every default API model is covered.

    GLOVESOFF_LIVE=1 TOGETHER_API_KEY=... .venv/bin/python -m pytest tests/test_live_smoke.py

Add GLOVESOFF_RECORD=1 to save each response under tests/fixtures/live/ — one fixture per
model, named for the endpoint and the slug — reduced to the three keys that describe a SHAPE
and scrubbed of anything credential-shaped. The replay test below then parses every
recording on every run forever, so a provider's response shape is pinned by evidence rather
than by memory.

CI sets neither variable, so CI makes no calls and spends no money.
"""

import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

from glovesoff import config, independence, registry, transport
from glovesoff.http import post_json

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "live"

#: Shapes that must never reach a committed fixture. Written as patterns, never as literals,
#: for the same reason the rest of this repository's credential fixtures are built at
#: runtime: the privacy gate scans this file.
_CREDENTIAL_SHAPES = (
    r"sk-[A-Za-z0-9_\-]{16,}",
    r"tgp_[A-Za-z0-9_\-]{16,}",
    r"Bearer\s+[A-Za-z0-9._\-]{16,}",
)


#: The only keys a fixture needs in order to be evidence of a response SHAPE. Everything
#: else on a chat-completions body identifies the request, the account or the moment — `id`,
#: `created`, `system_fingerprint`, and whatever a given provider adds beside them — and a
#: fixture is not a record of an account.
_FIXTURE_KEYS = ("model", "choices", "usage")


def scrub(text: str) -> str:
    """Remove anything credential-shaped from a body about to be written to disk."""
    for shape in _CREDENTIAL_SHAPES:
        text = re.sub(shape, "[REDACTED]", text)
    return text


def keep_shape(body: dict) -> dict:
    """The response shape, with everything identifying the account or the moment dropped.

    An allowlist rather than a denylist of known-identifying keys: the next provider adds a
    field nobody here has heard of, and it should not reach a committed file by default.
    """
    return {key: body[key] for key in _FIXTURE_KEYS if key in body}


def live_settings() -> dict:
    """The configured endpoint and key reference, from the real environment.

    The switches this module reads live in that environment too; `config` skips them by name
    (`_NOT_CONFIG`), so exporting one cannot make the run it enables refuse. Hiding part of
    the environment here to make the module import would have been a test shaped around a
    defect rather than a test of the thing.
    """
    return config.resolve(start=ROOT, environ=os.environ, flags={})


def key_variable() -> str:
    """The variable this configuration names, or the shipped default.

    Called at import time by the skip marker below, so a broken user config must not take
    collection of the whole suite with it: this module is opt-in either way. That covers an
    invalid config (`ConfigError`) and an unreadable one (`OSError`, e.g. a global config
    file the contributor's account cannot read) alike — either way collection falls back to
    the shipped default rather than failing.
    """
    try:
        settings = live_settings()
    except (config.ConfigError, OSError):
        return registry.DEFAULT_KEY_REF.removeprefix("env:")
    return str(settings.get("api_key_ref", registry.DEFAULT_KEY_REF)).removeprefix("env:")


def shipped_models() -> tuple[str, ...]:
    """Every model an unconfigured run would dispatch, deduplicated, in the order it uses.

    Derived from the registry, never listed: a slug written out here is a second copy that
    drifts, and the whole point of this suite is to dial what the tool would really dial.
    `dict.fromkeys` rather than a set — the ids identify the parametrized cases, and a set
    would shuffle them between runs.
    """
    return tuple(dict.fromkeys(lens.model for lens in registry.DEFAULT_LENSES))


SHIPPED_MODELS = shipped_models()

live_only = pytest.mark.skipif(
    os.environ.get("GLOVESOFF_LIVE") != "1" or not os.environ.get(key_variable(), ""),
    reason="live suite: set GLOVESOFF_LIVE=1 and the configured API key variable",
)


def test_the_scrubber_removes_every_credential_shape():
    """Built at runtime so this file never contains a literal credential."""
    samples = [
        "sk-" + "abcdefghijklmnopqrstuvwxyz012345",
        "tgp_" + "v1abcdefghijklmnopqrstuvwxyz0123",
        "Bearer " + "abcdefghijklmnopqrstuvwxyz012345",
    ]
    for sample in samples:
        cleaned = scrub(f"provider said: {sample} is invalid")
        assert sample not in cleaned
        assert "REDACTED" in cleaned


def test_the_live_switches_are_not_read_as_configuration(tmp_path, monkeypatch):
    """Exporting a switch must not make every command refuse.

    Every other GLOVESOFF_* variable is either a known setting or a refusal, by design (§6).
    These two are neither: they are skipped by name, and they must not surface in the
    resolved settings either — an unread key in there is just a quieter surprise. The rest
    of the environment keeps working around them, which is what the third variable checks.

    HOME is isolated to an empty `tmp_path`, same as every other test that calls
    `config.resolve` (see `tests/test_config.py`, `tests/test_cli_review.py`): the synthetic
    `environ` above already isolates the environment layer, and leaving the file layer
    pointed at the contributor's real `~/.config/glovesoff/config.toml` would fail this test
    for a reason that has nothing to do with the switches it exists to prove.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    settings = config.resolve(
        start=ROOT,
        environ={"GLOVESOFF_LIVE": "1", "GLOVESOFF_RECORD": "1",
                 "GLOVESOFF_LENS_TOKEN_CAP": "1"},
        flags={},
    )

    assert settings["lens_token_cap"] == 1
    assert "live" not in settings
    assert "record" not in settings
    assert "live" not in config.KNOWN_KEYS and "record" not in config.KNOWN_KEYS


def test_the_live_suite_covers_every_shipped_model():
    """Keep the opt-in live cases aligned with the default API discovery models."""
    marks = [
        mark
        for mark in getattr(test_a_live_call_is_answered_by_the_model_it_asked_for,
                            "pytestmark", [])
        if mark.name == "parametrize"
    ]
    assert marks, "the live call is not parametrized, so it exercises one model"
    assert set(marks[0].args[1]) == set(SHIPPED_MODELS)

    expected = {lens.model for lens in registry.DEFAULT_LENSES}
    assert set(SHIPPED_MODELS) == expected


def test_a_recording_keeps_the_shape_and_drops_the_account():
    """A fixture is evidence of what a response looks like, not of who asked for it."""
    kept = keep_shape({
        "id": "chatcmpl-0", "created": 0, "system_fingerprint": "fp_0",
        "model": "m", "choices": [], "usage": {}, "x_provider_account": "acct",
    })

    assert set(kept) == {"model", "choices", "usage"}


@live_only
@pytest.mark.parametrize("model", SHIPPED_MODELS)
async def test_a_live_call_is_answered_by_the_model_it_asked_for(model):
    """Check endpoint response and echoed model identity for every default API reviewer."""
    settings = live_settings()
    endpoint = str(settings.get("endpoint", registry.DEFAULT_ENDPOINT))
    api_key = os.environ[key_variable()]

    recorded: dict = {}

    async def record(url, payload, headers):
        body = await post_json(url, payload, headers)
        recorded.update(body)
        return body

    got = await transport.call_api(
        endpoint=endpoint, api_key=api_key, model=model,
        messages=[{"role": "user", "content": "Reply with the single word: ready."}],
        token_cap=64, request=record,
    )

    assert got.text.strip(), "the provider returned an empty completion"
    assert independence.canonical(got.reported_model) == independence.canonical(model), (
        f"asked {model!r}, {got.reported_model!r} answered"
    )

    if os.environ.get("GLOVESOFF_RECORD") == "1":
        host = urlparse(endpoint).hostname or "endpoint"
        slug = model.replace("/", "_")
        FIXTURES.mkdir(parents=True, exist_ok=True)
        destination = FIXTURES / f"{host}__{slug}.json"
        destination.write_text(
            scrub(json.dumps(keep_shape(recorded), indent=2, sort_keys=True)),
            encoding="utf-8",
        )


def recordings() -> list[Path]:
    return sorted(FIXTURES.glob("*.json"))


@pytest.mark.parametrize("path", recordings(), ids=lambda p: p.name)
async def test_a_recorded_body_still_parses(path):
    """Replay, always on. A recording is the only evidence in this repository of what a real
    provider actually sends; a parser change that would have broken it fails here instead of
    on someone's next paid run.

    With no recordings this reports as skipped rather than passed — pytest's empty-parameter
    behaviour, and the honest result: nothing was replayed.
    """
    body = json.loads(path.read_text(encoding="utf-8"))

    async def replay(url, payload, headers):
        return body

    # A whole placeholder key rather than the single character this used to pass.
    # `call_api` cuts the exact credential it sent out of the completion it got back, with
    # no minimum length — deliberately, because a length threshold is a hole in that
    # guarantee. So a one-character stand-in is not a stand-in for a credential: it matches
    # ordinary letters in the recorded model id and the recorded prose, and this test would
    # be asserting against text that redaction had riddled with markers.
    got = await transport.call_api(endpoint="e", api_key="not-a-real-key",
                                   model=body.get("model", "m"),
                                   messages=[], token_cap=10, request=replay)

    assert got.text.strip()
    assert got.reported_model == body.get("model", "")
