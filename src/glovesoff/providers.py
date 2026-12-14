"""Small Chat Completions dialect profiles, shared by sizing and dispatch."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

PROFILES = frozenset({"generic", "litellm", "openrouter", "gemini"})
PROTOCOL = "chat-completions"
PRESETS = {
    "openrouter": ("https://openrouter.ai/api/v1", "env:OPENROUTER_API_KEY"),
    # A LiteLLM deployment's address and client credential belong to its operator.
    "litellm": ("", "env:LITELLM_KEY"),
    "generic": ("", ""),
    # Google's Gemini API, OpenAI-compatible surface, with the key read from the macOS login
    # Keychain at dispatch. The route Google recommends for third-party agents, unlike `agy`.
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai",
               "keychain:gemini-api-key"),
}

# These are connection shortcuts. The wire protocol stays generic.
API_PRESETS = {
    "xai": ("https://api.x.ai/v1", "env:XAI_API_KEY"),
    "openai": ("https://api.openai.com/v1", "env:OPENAI_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1", "env:ANTHROPIC_API_KEY"),
    "deepseek": ("https://api.deepseek.com", "env:DEEPSEEK_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1", "env:MISTRAL_API_KEY"),
}


def connections() -> dict[str, tuple[str, str]]:
    from glovesoff import registry

    return {**PRESETS, **API_PRESETS,
            "together": (registry.DEFAULT_ENDPOINT, registry.DEFAULT_KEY_REF)}


#: How each refusal names the profiles, kept beside the set it describes.
PROFILE_NAMES = "generic, litellm, openrouter or gemini"


def validate_options(options: Mapping[str, Any], profile: str | None = None) -> None:
    for key, value in options.items():
        if key == "token_parameter":
            if value not in ("max_tokens", "max_completion_tokens"):
                raise ValueError("token_parameter must be max_tokens or max_completion_tokens")
        elif key == "reasoning_effort":
            if value not in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
                raise ValueError("unsupported reasoning_effort")
        elif key == "providers":
            if (not isinstance(value, list) or not value or len(value) > 20
                    or not all(isinstance(v, str) and v.strip() == v and 0 < len(v) <= 128
                               for v in value)):
                raise ValueError("providers must be a nonempty list of provider slugs")
        elif key == "allow_provider_fallbacks":
            if not isinstance(value, bool):
                raise ValueError("allow_provider_fallbacks must be true or false")
        else:
            raise ValueError(f"unknown request option {key!r}")
        if (key in {"providers", "allow_provider_fallbacks"}
                and profile is not None and profile != "openrouter"):
            raise ValueError(f"{key} requires the openrouter profile")


def shape_request(
    payload: dict[str, Any], *, profile: str = "generic",
    options: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The exact wire body; callers size this same body before providing evidence."""
    if profile not in PROFILES:
        raise ValueError("unknown endpoint profile")
    options = options or {}
    validate_options(options, profile)
    shaped = dict(payload)
    token_parameter = options.get("token_parameter", "max_tokens")
    if token_parameter != "max_tokens" and "max_tokens" in shaped:
        shaped[token_parameter] = shaped.pop("max_tokens")
    effort = options.get("reasoning_effort")
    if effort is not None:
        if profile == "openrouter":
            shaped["reasoning"] = {"effort": effort}
        else:
            shaped["reasoning_effort"] = effort
    if profile == "openrouter":
        provider: dict[str, Any] = {
            "require_parameters": True,
            "allow_fallbacks": options.get("allow_provider_fallbacks", False),
        }
        if "providers" in options:
            provider["only"] = list(options["providers"])
        shaped["provider"] = provider
    return shaped
