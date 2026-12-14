"""A recruited reviewer's evidence answer, never a host disposition or a vote."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from glovesoff.findings import FindingsError


@dataclass(frozen=True)
class EvidenceAnswer:
    outcome: str
    summary: str
    evidence: list[str]
    counter_evidence: list[str]
    uncertainty: str


def text(value: Any, label: str, *, empty: bool = False) -> str:
    if (
        not isinstance(value, str)
        or len(value.encode()) > 8192
        or (not empty and not value.strip())
    ):
        raise ValueError(
            f"{label} must be {'a' if empty else 'a non-empty'} string of at most 8192 bytes"
        )
    return value


def texts(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or len(value) > 64:
        raise ValueError(f"{label} must be a list of at most 64 strings")
    return [text(item, label) for item in value]


def fields(value: Any, keys: set[str], *, optional: set[str] | None = None) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or keys - value.keys()
        or value.keys() - keys - (optional or set())
    ):
        raise ValueError(f"expected fields: {', '.join(sorted(keys))}")
    return value


def parse_answer(payload: str) -> EvidenceAnswer:
    try:
        answer = _answer(payload)
    except (ValueError, TypeError) as exc:
        raise FindingsError(str(exc)) from exc
    return answer


def _answer(payload: str) -> EvidenceAnswer:
    data = fields(json.loads(payload), {"answer"})
    answer = fields(
        data["answer"],
        {
            "outcome",
            "summary",
            "evidence",
            "counter_evidence",
            "uncertainty",
        },
    )
    outcome = answer["outcome"]
    if outcome not in ("answered", "unresolved"):
        raise ValueError("answer outcome must be answered or unresolved")
    parsed = EvidenceAnswer(
        outcome,
        text(answer["summary"], "summary"),
        texts(answer["evidence"], "evidence"),
        texts(answer["counter_evidence"], "counter_evidence"),
        text(answer["uncertainty"], "uncertainty", empty=outcome == "answered"),
    )
    if outcome == "answered" and not parsed.evidence:
        raise ValueError("an answered question needs evidence")
    return parsed
