"""The structured claim a lens returns, and how it is parsed.

Parsing VALIDATES; it never coerces. A claim that arrives with no file, a reversed line
range, or an invented severity is a lens failure with a diagnostic — coercing it produces a
candidate anchored at `None:None-None` that the host cannot check and the report cannot
explain, which is strictly worse than losing the response.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

ANCHOR_KINDS = ("code", "diff", "plan", "global")
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM")
CONFIDENCES = ("high", "medium", "low")
DIFF_SIDES = ("added", "deleted")

_REQUIRED = ("claim", "failure_scenario", "severity", "confidence", "anchor")
_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


class FindingsError(Exception):
    """A lens response that cannot be read as findings."""


@dataclass(frozen=True)
class Anchor:
    kind: str
    file: str | None = None
    start: int | None = None
    end: int | None = None
    diff_side: str | None = None
    plan_section: str | None = None


@dataclass(frozen=True)
class Candidate:
    """One claim, plus the immutable provenance of whoever produced it.

    The provenance fields are stamped by the orchestrator from the resolved panel and the
    provider response — never read from model output. Identity assurance describes the
    source; it does not grade the claim or establish correctness.
    """

    claim: str
    failure_scenario: str
    severity: str
    confidence: str
    anchor: Anchor
    lens: str = ""
    stance: str = "adversarial"
    family: str = ""
    model: str = ""
    assurance: str = "asserted"
    claim_id: str = ""


def _require_text(item: dict[str, Any], key: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise FindingsError(f"{key} must be a non-empty string")
    return value


def _line(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FindingsError(f"anchor {key} must be an integer")
    if value < 1:
        raise FindingsError(f"anchor {key} must be a positive line number, got {value}")
    return value


def _as_anchor(raw: Any) -> Anchor:
    if not isinstance(raw, dict):
        raise FindingsError("anchor must be an object")
    kind = raw.get("kind")
    if kind not in ANCHOR_KINDS:
        raise FindingsError(f"anchor kind must be one of {ANCHOR_KINDS}, got {kind!r}")

    if kind == "global":
        return Anchor(kind="global")

    if kind == "plan":
        section = raw.get("plan_section")
        if not isinstance(section, str) or not section.strip():
            raise FindingsError("a plan anchor needs a non-empty plan_section")
        return Anchor(kind="plan", plan_section=section)

    file = raw.get("file")
    if not isinstance(file, str) or not file.strip():
        raise FindingsError(f"a {kind} anchor needs a file")
    start = _line(raw.get("start"), "start")
    end = _line(raw.get("end"), "end")
    if end < start:
        raise FindingsError(f"anchor range is reversed: {start}-{end}")

    side = None
    if kind == "diff":
        side = raw.get("diff_side")
        if side not in DIFF_SIDES:
            raise FindingsError(f"diff_side must be one of {DIFF_SIDES}, got {side!r}")

    return Anchor(kind=kind, file=file, start=start, end=end, diff_side=side)


def parse_candidates(payload: str, *, allow_fence: bool = True) -> list[Candidate]:
    """Read a lens's response into candidates, refusing anything malformed."""
    text = payload.strip()
    if not text:
        raise FindingsError("empty response")

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        if not allow_fence:
            raise FindingsError("submission arguments must be a JSON object") from None
        match = _FENCE.search(text)
        if not match:
            raise FindingsError(
                "response is not JSON and contains no fenced JSON object"
            ) from None
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError as exc:
            raise FindingsError(f"fenced block is not valid JSON: {exc}") from exc

    if not isinstance(data, dict) or "findings" not in data:
        raise FindingsError("response object has no 'findings' key")
    items = data["findings"]
    if not isinstance(items, list):
        raise FindingsError("'findings' must be a list")

    out: list[Candidate] = []
    for item in items:
        if not isinstance(item, dict):
            raise FindingsError("each finding must be an object")
        missing = [k for k in _REQUIRED if k not in item]
        if missing:
            raise FindingsError(f"finding is missing {', '.join(missing)}")

        severity = _require_text(item, "severity").upper()
        if severity not in SEVERITIES:
            raise FindingsError(f"severity must be one of {SEVERITIES}, got {severity!r}")
        confidence = _require_text(item, "confidence").lower()
        if confidence not in CONFIDENCES:
            raise FindingsError(
                f"confidence must be one of {CONFIDENCES}, got {confidence!r}"
            )

        out.append(
            Candidate(
                claim=_require_text(item, "claim"),
                failure_scenario=_require_text(item, "failure_scenario"),
                severity=severity,
                confidence=confidence,
                anchor=_as_anchor(item["anchor"]),
            )
        )
    return out


def claim_id_for(candidate: Candidate) -> str:
    """A stable id for one atomic claim.

    Derived from the anchor and the claim text so the same defect reported twice within a run
    can be linked during host verification. Deliberately excludes the producer: two models
    reporting one defect share an id, while their separate reports retain attribution.
    """
    anchor = candidate.anchor
    seed = "|".join(
        [
            anchor.kind,
            anchor.file or "",
            str(anchor.start or ""),
            str(anchor.end or ""),
            anchor.diff_side or "",
            anchor.plan_section or "",
            candidate.claim.strip().lower(),
        ]
    )
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
