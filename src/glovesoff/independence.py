"""Reviewer identity metadata and author exclusions, never evidence of correctness."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from pathlib import Path

from glovesoff import gitsafe
from glovesoff.registry import FAMILY_PATTERNS, TRAILER_FAMILIES, Lens


class IdentityError(Exception):
    """A different model answered than the one requested."""


class IndependenceError(Exception):
    """A panel that can no longer establish independence."""


def canonical(model: str) -> str:
    """The bare model name: lowercased, with gateway and vendor prefixes stripped.

    A legitimate upstream alias (provider/vendor/Model-Name against a configured short name)
    must never read as a substitution, or every gateway-routed lens would be discarded.
    """
    return model.strip().lower().rsplit("/", 1)[-1]


def assess_identity(
    requested: str,
    reported: str,
    *,
    trusted_echo: bool = False,
    attested: bool = False,
    upstream_model: str = "",
) -> str:
    """Classify how well a response's identity is established.

    A matching model string is only `echoed` when the endpoint is one this run trusts to
    echo faithfully. An arbitrary endpoint can simply parrot the model it was asked for, so
    treating any match as evidence would overstate how independently the reviewers ran.

    Raises IdentityError when a *different* model answered — that result is discarded with
    the evidence, never quietly refiled under the model that was asked for.
    """
    if not reported.strip():
        return "asserted"
    accepted = {canonical(requested)}
    if upstream_model:
        accepted.add(canonical(upstream_model))
    if canonical(reported) not in accepted:
        raise IdentityError(
            f"requested {requested!r} but {reported!r} answered; discarding this result"
        )
    if upstream_model:
        return "asserted"
    if attested:
        return "attested"
    return "echoed" if trusted_echo else "asserted"


def infer_authorship(repo: Path, rev_range: str) -> set[str]:
    """Utility for commit ranges; working-tree discovery uses explicit author exclusions.

    Best-effort by design: an empty result means authorship is UNKNOWN, and the caller must
    then present its independence claim as conditional rather than absolute. The trailer
    patterns live in the registry so this cannot drift from the shipped family list.
    """
    with gitsafe.sanitised_gitdir(repo) as safe:
        result = gitsafe.run(
            "log", "--format=%B", rev_range, cwd=repo, git_dir=safe, work_tree=repo,
        )
    if result.returncode != 0:
        return set()

    found: set[str] = set()
    for line in result.stdout.splitlines():
        if not re.match(r"^\s*(co-authored-by|assisted-by|generated-by)\s*:", line, re.I):
            continue
        for family, pattern in TRAILER_FAMILIES:
            if re.search(pattern, line, re.I):
                found.add(family)
    return found


def normalize_families(values: Iterable[str]) -> frozenset[str]:
    """Accept familiar host names, but never pretend an unknown family was excluded."""
    aliases = {"claude": "anthropic", "codex": "openai", "gpt": "openai", "muse": "meta",
               "agy": "gemini", "grok": "xai"}
    known = {family for family, _ in FAMILY_PATTERNS}
    normalized = set()
    for value in values:
        family = value.strip().lower()
        family = aliases.get(family, family)
        if family not in known:
            raise IndependenceError(
                f"unknown author family {value!r}; valid: {', '.join(sorted(known))}; "
                "claude, codex, agy, muse and grok are accepted aliases"
            )
        normalized.add(family)
    return frozenset(normalized)


def apply_drops(lenses: Sequence[Lens], drop: Iterable[str]) -> tuple[Lens, ...]:
    """Remove authoring families. One remaining rival is a useful reviewer."""
    dropped = normalize_families(drop)
    kept = tuple(lens for lens in lenses if lens.family not in dropped)
    if not kept:
        raise IndependenceError(
            f"dropping {sorted(dropped)} leaves no lens; there is no independent reviewer left"
        )
    return kept
