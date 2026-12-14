"""Terminal discovery reports. This channel cannot read files or invoke a command.

Inspired by Pi Review Panel's submit_findings interface (Saeed Marzban, MIT).
The schema and validation use Gloves Off's own candidate contract.
"""

from __future__ import annotations

from typing import Any

from glovesoff import findings

NAME = "submit_findings"
MAX_BYTES = 65536

_ANCHOR = {
    "type": "object",
    "required": ["kind"],
    "properties": {
        "kind": {"type": "string", "enum": list(findings.ANCHOR_KINDS)},
        "file": {"type": "string"},
        "start": {"type": "integer", "minimum": 1},
        "end": {"type": "integer", "minimum": 1},
        "diff_side": {"type": "string", "enum": list(findings.DIFF_SIDES)},
        "plan_section": {"type": "string"},
    },
}
_ITEM = {
    "claim": {"type": "string"},
    "failure_scenario": {"type": "string"},
    "severity": {"type": "string", "enum": list(findings.SEVERITIES)},
    "confidence": {"type": "string", "enum": list(findings.CONFIDENCES)},
    "anchor": _ANCHOR,
}
DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": NAME,
        "description": "End discovery. Submit all findings, or [] if none. Call alone.",
        "parameters": {
            "type": "object",
            "properties": {
                "findings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": _ITEM,
                        "required": list(_ITEM),
                    },
                }
            },
            "required": ["findings"],
        },
    },
}
