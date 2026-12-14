"""Shared CLI final schemas and private completion persistence."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from typing import Any

from glovesoff import run, secrets


def finish(task: run.Investigation, result: run.LensResult, **changes: Any) -> run.LensResult:
    result = replace(result, **changes)
    if task.run_dir:
        encoded, _ = secrets.redact(json.dumps(asdict(result), indent=2))
        run.write_private(task.run_dir / f"{result.lens}-result.json", encoded)
    run._event(
        task.run_dir,
        result.lens,
        {
            "event": "terminal",
            "status": result.status,
            "usable": result.usable,
            "reason": result.termination,
            "usage": asdict(result.usage),
        },
    )
    return result
