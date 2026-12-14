"""The registry: canonical family and lens data.

Everything the tool displays about lenses renders from here at run time. No other module,
document, or test may hold its own copy of a lens or family list — a second list is a list
that will drift.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

#: A model whose family cannot be established. Never a family in its own right: callers
#: refuse rather than counting an UNPROVABLE lens toward independence (§9).
UNPROVABLE = "UNPROVABLE"

#: (family, regex) applied to the final path segment of a lowercased model id. Order is
#: significant only as a tiebreak; a test asserts the shipped patterns are mutually exclusive.
FAMILY_PATTERNS: tuple[tuple[str, str], ...] = (
    ("openai", r"^(gpt|o[1-9]|chatgpt)"),
    ("anthropic", r"^claude"),
    ("gemini", r"^gemini"),
    ("deepseek", r"^deepseek"),
    ("qwen", r"^qwen"),
    ("kimi", r"^(kimi|moonshot)"),
    ("glm", r"^glm"),
    ("mistral", r"^(mistral|mixtral|magistral|codestral)"),
    ("minimax", r"^minimax"),
    ("meta", r"^(llama|meta-llama|muse-)"),
    ("xai", r"^grok"),
)


#: Patterns matching an agent trailer in a commit message, per family. Lives here rather
#: than in the independence engine so it cannot drift from FAMILY_PATTERNS — a family whose
#: trailer is unrecognised silently reviews its own work.
TRAILER_FAMILIES: tuple[tuple[str, str], ...] = (
    ("openai", r"\bgpt\b|openai|codex|chatgpt"),
    ("anthropic", r"claude|anthropic"),
    ("gemini", r"gemini|google|antigravity"),
    ("deepseek", r"deepseek"),
    ("qwen", r"qwen|alibaba|tongyi"),
    ("kimi", r"kimi|moonshot"),
    ("glm", r"\bglm\b|zhipu|chatglm"),
    ("mistral", r"mistral|codestral"),
    ("minimax", r"minimax"),
    ("meta", r"\bllama\b|meta-llama|\bmuse\b"),
    ("xai", r"\bgrok\b|\bxai\b|\bx\.ai\b"),
)


def _leaf(model: str) -> str:
    """The bare model name, with any provider or gateway prefixes stripped."""
    return model.strip().lower().rsplit("/", 1)[-1]


def infer_family(model: str) -> str:
    """Derive a model's family from its resolved id, or UNPROVABLE.

    Derived rather than declared: a per-lens model override must not be able to assert a
    family it does not belong to, because family is what independence is counted in.
    """
    leaf = _leaf(model)
    if not leaf:
        return UNPROVABLE
    for family, pattern in FAMILY_PATTERNS:
        if re.search(pattern, leaf):
            return family
    return UNPROVABLE


#: The name the top-level `endpoint`, `api_key_ref` and `trusted_echo` settings configure.
#: Naming it rather than spelling the literal in ten places is what keeps "the old scalar
#: settings are the endpoint called `default`" one decision instead of ten. It lives here
#: rather than in `config` because `Lens` defaults to it and `config` imports this module,
#: so the other direction would be a cycle.
DEFAULT_ENDPOINT_NAME = "default"


@dataclass(frozen=True)
class Lens:
    """One configured reviewer: a transport, a model, and its options."""

    name: str
    transport: str
    model: str
    sight: str
    stance: str
    enabled: bool = True
    #: The name of the endpoint this lens is dialled through, resolved against the
    #: `[endpoints.*]` table. `default` is the endpoint the top-level `endpoint`,
    #: `api_key_ref` and `trusted_echo` settings configure, so a single-endpoint
    #: configuration never mentions this field.
    endpoint: str = DEFAULT_ENDPOINT_NAME
    # Options are validated operator settings, forwarded only to this reviewer's route.
    options: Mapping[str, Any] = field(default_factory=dict)
    route: str = ""
    upstream_model: str = ""
    profile: str = "generic"
    max_output_tokens: int | None = None
    context_window_tokens: int | None = None
    runner: str = ""
    executable: str = ""
    max_turns: int | None = None
    #: Codex or Muse reasoning effort from the runner table; None sends no override.
    effort: str | None = None

    @property
    def family(self) -> str:
        """Infer from the operator's upstream mapping, or the wire ID when unmapped."""
        if self.transport == "claude_cli":
            return "anthropic"
        return infer_family(self.upstream_model or self.model)


#: The shipped provider. Together.ai serves the open-weight families the default panel is
#: built from under a single key, and its default is zero data retention — the endpoint that
#: sees every reviewed diff is chosen for what it does with them (§22c). Any other
#: OpenAI-compatible endpoint is first class: these two settings are all that change, and no
#: provider is auto-detected.
#:
#: They live beside the panel rather than in the configuration module because they are one
#: decision: a model slug is only meaningful against the endpoint that resolves it, and the
#: two drifting apart produces a panel that 404s one lens at a time.
DEFAULT_ENDPOINT = "https://api.together.xyz/v1"
DEFAULT_KEY_REF = "env:TOGETHER_API_KEY"


#: Three rival families through one Together.ai key.
#: Users select and override these reviewers through configuration.
DEFAULT_LENSES: tuple[Lens, ...] = (
    Lens(name="glm", transport="api", model="zai-org/GLM-5.3-Flash",
         sight="sighted", stance="adversarial"),
    Lens(name="minimax", transport="api", model="MiniMaxAI/MiniMax-M3.1-Flash",
         sight="sighted", stance="adversarial"),
    Lens(name="deepseek", transport="api", model="deepseek-ai/DeepSeek-V4.1-Flash-1017",
         sight="sighted", stance="adversarial"),
)


def default_lenses() -> dict[str, Lens]:
    """The shipped lenses, keyed by name."""
    return {lens.name: lens for lens in DEFAULT_LENSES}
