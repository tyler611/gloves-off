"""Local evidence for setup. Reading it never runs a provider or probes an account."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from glovesoff import muse_isolation, pi_runtime, run
from glovesoff.registry import Lens

SCOPES = {
    "read": "Native fixture read and continuation",
    "diff": "Diff completion · read unverified",
    "final": "Structured final · read unverified",
}
STATES = {"pending", "running", "passed", "failed", "limited", "skipped", "interrupted"}


def software(lens: Lens, engine: str, runtime: pi_runtime.Runtime | None) -> str:
    """Identify the installed software without running --version or hashing credentials."""
    try:
        parts: list[Any] = [version("gloves-off"), engine, "fixture-v1"]
        files = []
        if lens.executable:
            binary = Path(lens.executable)
            if lens.transport == "muse_cli":
                binary = muse_isolation.resolve(lens.executable).binary
            files.append(binary)
        if engine == "pi":
            if not isinstance(runtime, pi_runtime.Runtime):
                return ""
            parts.extend([pi_runtime.VERSION, pi_runtime.BRIDGE, pi_runtime.LOCK_HASH])
            files.extend([runtime.node, runtime.root / "runtime.json"])
        for file in files:
            info = file.stat()
            parts.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
                          info.st_ctime_ns))
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()
    except (PackageNotFoundError, OSError, ValueError, RuntimeError):
        return ""


@dataclass
class History:
    latest: dict[str, dict[str, str]] = field(default_factory=dict)
    completed: dict[tuple[str, str, str], dict[str, str]] = field(default_factory=dict)
    unreadable: bool = False

    def for_route(
        self, lens: Lens, identity: str, runtime: pi_runtime.Runtime | None,
    ) -> dict[str, Any]:
        """A later failure cannot be hidden by an older matching success."""
        latest = self.latest.get(lens.name)
        current = []
        stamps: dict[str, str] = {}

        def matches(row: dict[str, str]) -> bool:
            engine = row["engine"]
            if engine not in stamps:
                stamps[engine] = software(lens, engine, runtime)
            return bool(
                row["identity"] == identity and row["test"] in SCOPES
                and stamps[engine] and row["software"] == stamps[engine]
            )

        for (name, _, _), row in self.completed.items():
            if name == lens.name and matches(row):
                current.append(row)
        valid = latest and matches(latest)
        return {
            "last_check": latest if valid and not self.unreadable else None,
            "last_attempt": dict(latest, historical=not valid) if latest else None,
            "completed_checks": current,
            "history_warning": self.unreadable,
        }

    def _read(self, path: Path) -> None:
        if (path.parent.is_symlink() or path.is_symlink() or not path.is_file()
                or path.stat().st_size > 1_048_576):
            raise ValueError("unsafe check record")
        data = json.loads(path.read_bytes())
        identities = data["identities"]
        rows = {entry["lens"]: entry for entry in data.get("reviewers", [])}
        if (not isinstance(identities, dict) or not identities
                or rows.keys() - identities.keys()):
            raise ValueError("unidentified check")
        for name, identity in identities.items():
            if not isinstance(identity, str):
                raise TypeError("bad identity")
            entry = rows.get(name, {})
            stamp = entry.get("checked_at", data["checked_at"])
            datetime.fromisoformat(stamp)
            state = entry.get("status", data["status"])
            if state == "incomplete":
                state = "interrupted"
            if state not in STATES or (not entry and state in ("passed", "limited")):
                raise ValueError("bad check status")
            engine = entry.get("metadata", {}).get("engine", entry.get("engine", "unknown"))
            test = entry.get("test", "unknown")
            software_id = entry.get("software", "")
            if (engine not in ("pi", "native", "unknown")
                    or test not in (*SCOPES, "unknown") or not isinstance(software_id, str)):
                raise ValueError("bad test details")
            summary = {"checked_at": stamp, "status": state, "engine": engine,
                       "identity": identity, "software": software_id, "test": test,
                       "scope": SCOPES.get(test, "Scope unknown")}
            self.latest.setdefault(name, summary)
            if state in ("passed", "limited") or entry.get("discovery_status") == "completed":
                self.completed.setdefault((name, engine, test), summary)


def load() -> History:
    history = History()
    for path in sorted((run._state_root() / "checks").glob("*/capability.json"), reverse=True):
        try:
            history._read(path)
        except (OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError):
            history.unreadable = True
    return history


def lines(row: Mapping[str, Any]) -> list[str]:
    """Keep current availability and diagnostic evidence on separate lines."""
    lines = []
    if row.get("history_warning"):
        lines.append("Some check records are unreadable. History may be incomplete.")
    latest = row.get("last_attempt")
    if not latest:
        return [*lines, "No recorded test"]
    for i, check in enumerate([latest, *row["completed_checks"]]):
        if i and all(check[key] == latest[key] for key in check):
            continue
        label = "Previous" if i else "Last attempt"
        if check.get("historical"):
            label += " (historical only)"
        lines.append(f"{label} · {check['checked_at'][:10]} · {check['status']} · "
                     f"{check['engine']} · {check['scope']}")
    return lines
