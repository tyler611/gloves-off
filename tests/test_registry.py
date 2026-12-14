import re

import pytest

from glovesoff import registry


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gpt-5.6-sol", "openai"),
        ("openai/gpt-5.6-sol", "openai"),
        ("openrouter/openai/gpt-5.6-sol", "openai"),
        ("claude-sonnet-5", "anthropic"),
        ("anthropic/claude-opus-5", "anthropic"),
        ("gemini-3.1-pro", "gemini"),
        ("deepseek-v4-pro", "deepseek"),
        ("qwen38-max", "qwen"),
        ("kimi-k3", "kimi"),
        ("moonshot-v2", "kimi"),
        ("glm-5.3-flash", "glm"),
        ("mistral-large-3", "mistral"),
        ("minimax-m3", "minimax"),
        ("llama-4-405b", "meta"),
        ("meta-llama/llama-4-405b", "meta"),
        # The shipped panel's slugs and the example config's role models, spelled as the
        # default provider spells them. A slug whose family stops resolving does not fail
        # loudly — it silently removes a lens from the independence count.
        ("zai-org/GLM-5.3-Flash", "glm"),
        ("MiniMaxAI/MiniMax-M3.1-Flash", "minimax"),
        ("deepseek-ai/DeepSeek-V4.1-Flash-1017", "deepseek"),
        ("moonshotai/Kimi-K3.1-Pro", "kimi"),
        ("zai-org/GLM-5.3", "glm"),
        ("moonshotai/Kimi-K3", "kimi"),
        ("Qwen/Qwen3.8-2.4T-A95B", "qwen"),
    ],
)
def test_family_is_inferred_from_the_resolved_model(model, expected):
    assert registry.infer_family(model) == expected


def test_default_together_lenses_do_not_use_retired_serverless_ids():
    retired = {"MiniMaxAI/MiniMax-M3", "deepseek-ai/DeepSeek-V4-Flash-0731",
               "deepseek-ai/DeepSeek-V4-Pro-0813"}
    assert retired.isdisjoint(lens.model for lens in registry.DEFAULT_LENSES)


def test_case_and_surrounding_space_do_not_change_the_family():
    assert registry.infer_family("  GPT-5.6-Sol  ") == "openai"


@pytest.mark.parametrize("model", ["", "   ", "some-internal-build", "model-x/unknown-7"])
def test_an_unrecognized_model_is_unprovable(model):
    assert registry.infer_family(model) == registry.UNPROVABLE


def test_no_shipped_pattern_matches_two_families():
    """A model matching two families would make independence counting arbitrary."""
    samples = [
        "gpt-5.6-sol", "claude-sonnet-5", "gemini-3.1-pro", "deepseek-v4-pro",
        "qwen38-max", "kimi-k3", "glm-5.3-flash", "mistral-large-3",
        "minimax-m3", "llama-4-405b",
    ]
    for sample in samples:
        hits = [fam for fam, pat in registry.FAMILY_PATTERNS if re.search(pat, sample)]
        assert len(hits) == 1, f"{sample} matched {hits}"


def test_a_lens_derives_its_family_from_its_model():
    lens = registry.Lens(name="x", transport="api", model="anthropic/claude-sonnet-5",
                         sight="blind", stance="forager")
    assert lens.family == "anthropic"


def test_a_lens_with_an_unknown_model_is_unprovable():
    lens = registry.Lens(name="x", transport="api", model="mystery-9",
                         sight="blind", stance="forager")
    assert lens.family == registry.UNPROVABLE


def test_the_default_panel_spans_at_least_three_families():
    families = {lens.family for lens in registry.DEFAULT_LENSES if lens.enabled}
    assert registry.UNPROVABLE not in families
    assert len(families) >= 3


def test_the_default_panel_is_adversarial():
    assert all(lens.stance == "adversarial" for lens in registry.DEFAULT_LENSES)


def test_default_lenses_are_keyed_by_name():
    lenses = registry.default_lenses()
    assert set(lenses) == {lens.name for lens in registry.DEFAULT_LENSES}
    assert all(name == lens.name for name, lens in lenses.items())


def test_every_default_lens_has_a_valid_stance_and_sight():
    for lens in registry.DEFAULT_LENSES:
        assert lens.stance == "adversarial"
        assert lens.sight in ("blind", "sighted")


def test_the_lens_class_is_importable_on_the_supported_floor():
    lens = registry.Lens(name="x", transport="api", model="m", sight="blind",
                         stance="forager")
    assert lens.options == {}


def test_two_lenses_do_not_share_one_options_mapping():
    a = registry.Lens(name="a", transport="api", model="m", sight="blind", stance="forager")
    b = registry.Lens(name="b", transport="api", model="m", sight="blind", stance="forager")
    assert a.options is not b.options


def test_every_family_with_a_pattern_also_has_a_trailer_pattern():
    """A family whose trailer is unrecognised silently reviews its own work."""
    families = {fam for fam, _ in registry.FAMILY_PATTERNS}
    trailers = {fam for fam, _ in registry.TRAILER_FAMILIES}
    assert families == trailers


def test_the_shipped_lens_families_all_have_trailer_patterns():
    trailers = {fam for fam, _ in registry.TRAILER_FAMILIES}
    for lens in registry.DEFAULT_LENSES:
        assert lens.family in trailers
