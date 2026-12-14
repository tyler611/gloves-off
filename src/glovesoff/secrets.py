"""Refusing to ship credentials to a model provider.

The context file leaves the machine, so this runs between the snapshot and everything else.
A secret on a DELETED diff line counts: removing a credential from the code does not stop
this tool from transmitting it (§7, reviewed and kept deliberately).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Values that look like a reference to a secret rather than a secret.
_PLACEHOLDER = re.compile(r"env:|<[^>]*>|\bxxx+\b|\byour[-_]", re.IGNORECASE)

SECRET_PATTERNS: tuple[tuple[str, str], ...] = (
    ("private-key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("api-token", r"\bsk-[A-Za-z0-9_\-]{20,}"),
    ("google-key", r"\bAIza[A-Za-z0-9_\-]{30,}"),
    ("aws-key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("github-token", r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    ("slack-token", r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    ("bearer", r"\bBearer\s+[A-Za-z0-9._\-]{24,}"),
)


@dataclass(frozen=True)
class Finding:
    label: str
    line_number: int
    excerpt: str


def _is_placeholder(value: str) -> bool:
    """Whether this exact matched span is a reference to a secret rather than one."""
    return bool(_PLACEHOLDER.search(value))


def scan(text: str) -> list[Finding]:
    """Every credential-shaped match, with the line it appeared on.

    Placeholders are exempted per MATCH, never per line. Skipping a whole line because it
    mentions `env:` somewhere would let `fallback="env:SAFE" token="sk-real..."` through —
    the exemption must never be wider than the thing it excuses.
    """
    out: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for label, pattern in SECRET_PATTERNS:
            for match in re.finditer(pattern, line):
                if _is_placeholder(match.group(0)):
                    continue
                out.append(
                    Finding(label=label, line_number=number, excerpt=match.group(0)[:12])
                )
    return out


def redact(text: str) -> tuple[str, list[Finding]]:
    """Replace every match with a labeled marker, returning what was removed."""
    found = scan(text)
    cleaned = text
    for label, pattern in SECRET_PATTERNS:
        cleaned = re.sub(pattern, f"[REDACTED:{label}]", cleaned)
    return cleaned, found
