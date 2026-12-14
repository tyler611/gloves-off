"""Owned, opt-in Claude Desktop registration. Keep Claude Code settings separate."""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from glovesoff import config, installer, integrations, legacy, releases

ROOTS = "GLOVESOFF_MCP_ROOTS"


def path() -> Path:
    return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"


def receipt() -> Path:
    return config.global_path(os.environ).with_name("mcp-desktop.json")


@dataclass(frozen=True)
class Registration:
    file: Path
    original: bytes | None
    ownership: bytes | None
    entry: dict[str, Any] | None


def _object(raw: bytes | None) -> dict[str, Any]:
    if raw is None:
        return {}
    try:
        data = releases.load(raw)
        if isinstance(data, dict) and isinstance(data.get("mcpServers", {}), dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise config.ConfigError("Invalid desktop settings. Inspect the JSON before connecting.")


def inspect() -> Registration:
    file = path()
    if file.parent.resolve() != file.parent:
        raise config.ConfigError("Claude Desktop settings directory is a link")
    original = installer.before(file)
    servers = _object(original).get("mcpServers", {})
    raw = installer.before(receipt())
    entry = servers.get("glovesoff")
    if legacy.registered(servers) or (
        "glovesoff" in servers
        and (not isinstance(entry, dict) or _object(raw) != {"path": str(file), "entry": entry})
    ):
        raise config.ConfigError("An existing or edited desktop entry was left untouched.")
    return Registration(file, original, raw, entry)


def roots(entry: dict[str, Any]) -> list[Path]:
    return [Path(item) for item in entry["env"][ROOTS].split(os.pathsep)]


def registration(projects: list[Path]) -> dict[str, Any]:
    entry = integrations.spec("claude", projects)
    from glovesoff.mcp_server import _authorized_repo

    entry.pop("type", None)
    names = set()
    for root in roots(entry):
        if root.name.casefold() in names:
            raise config.ConfigError("Choose projects with distinct folder names.")
        names.add(root.name.casefold())
        error, top = _authorized_repo(root, environ={ROOTS: str(root)}, desktop_check=False)
        if error or top != root:
            raise config.ConfigError(error or "Choose the root of this Git project")
    entry["args"].extend(["--desktop-id", uuid.uuid4().hex])
    # A Finder launch need not inherit the operator's XDG settings.
    for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        if value := os.getenv(name):
            if not Path(value).is_absolute():
                raise config.ConfigError(f"Set an absolute {name} before connecting")
            entry["env"][name] = value
    return entry


def save(previous: Registration, entry: dict[str, Any] | None) -> Path | None:
    """Only edit the exact document shown in setup. Fail closed on ownership loss."""
    file = previous.file
    data = _object(previous.original)
    servers = data.setdefault("mcpServers", {})
    if entry is None:
        if not previous.entry:
            raise config.ConfigError("No owned registration")
        del servers["glovesoff"]
    else:
        if previous.entry:
            raise config.ConfigError("Disconnect the current registration first")
        checked = registration(roots(entry))
        if (
            entry["args"][:-1] != checked["args"][:-1]
            or not re.fullmatch("[0-9a-f]{32}", entry["args"][-1])
            or dict(entry, args=checked["args"]) != checked
        ):
            raise config.ConfigError("Desktop setup changed. Preview again.")
        servers["glovesoff"] = entry
    payload = (json.dumps(data, indent=2, allow_nan=False) + "\n").encode()
    if inspect() != previous:
        raise config.ConfigError("Desktop settings changed. Reopen integrations.")
    backup = None
    if previous.original is not None:
        backup = receipt().parent / "backups" / f"desktop-{uuid.uuid4().hex}.json"
        if backup.parent.is_symlink():
            raise config.ConfigError("Backup folder must not be a link")
        config.atomic_write(backup, previous.original)
    if inspect() != previous:
        raise config.ConfigError("Settings changed before save. Preview again.")
    if entry:
        config.atomic_write(receipt(), json.dumps({"path": str(file), "entry": entry}).encode())

    def promote() -> None:
        if installer.before(file) != previous.original:
            raise config.ConfigError("Desktop settings changed during save.")
        config.atomic_write(file, payload)

    try:
        promote()
    except (OSError, config.ConfigError, installer.SetupError):
        if entry:
            if previous.ownership is None:
                receipt().unlink(missing_ok=True)
            else:
                config.atomic_write(receipt(), previous.ownership)
        raise
    if entry is None:
        receipt().unlink(missing_ok=True)
    if inspect().entry != entry:
        raise config.ConfigError("Recheck the Claude Desktop connection.")
    return backup


def active(identifier: str, environ: Mapping[str, str]) -> list[Path]:
    entry = inspect().entry
    if (
        not entry
        or not re.fullmatch("[0-9a-f]{32}", identifier)
        or entry.get("args") != ["mcp", "--host", "claude", "--desktop-id", identifier]
        or not environ.get(ROOTS)
        or environ[ROOTS] != entry["env"][ROOTS]
    ):
        raise config.ConfigError(
            "Desktop connection changed. Reconnect through gloves-off setup.")
    paths = roots(entry)
    if any(not p.is_absolute() or p.resolve() != p for p in paths):
        raise config.ConfigError("Project location changed. Reconnect through setup.")
    return paths


def probe_file(entry: dict[str, Any], client: str) -> Path:
    if client not in {"chat", "cowork", "handshake"}:
        raise config.ConfigError("Choose chat or cowork")
    identifier: str = entry["args"][-1]
    if not re.fullmatch("[a-f0-9]{32}", identifier):
        raise config.ConfigError("Invalid desktop registration")
    return receipt().parent / "desktop-checks" / identifier / client


def report_probe(identifier: str, client: str) -> None:
    entry = inspect().entry
    if not entry or entry["args"][-1] != identifier or client not in {"chat", "cowork"}:
        raise config.ConfigError("Choose chat or cowork on a connected desktop")
    config.atomic_write(probe_file(entry, client), b"ok")


def status(entry: dict[str, Any], client: str) -> str:
    probe = probe_file(entry, client)
    if not probe.is_file() or probe.is_symlink():
        return "untested"
    when = datetime.fromtimestamp(probe.stat().st_mtime)
    return f"{when:%Y-%m-%d %H:%M}"


async def handshake(entry: dict[str, Any]) -> None:
    """Exercise the actual saved stdio program, without calling any reviewer."""
    from mcp.client import Client
    from mcp.client.stdio import StdioServerParameters

    expected = integrations.spec("claude", roots(entry))
    if (
        inspect().entry != entry
        or entry["command"] != expected["command"]
        or entry["args"][:4] != ["mcp", "--host", "claude", "--desktop-id"]
    ):
        raise config.ConfigError("Recheck the saved Gloves Off program.")
    params = StdioServerParameters(
        command=expected["command"],
        args=entry["args"],
        env={**entry["env"], "PATH": "/usr/bin:/bin", "HOME": str(Path.home())},
        cwd=Path.home(),
    )
    async with asyncio.timeout(45), Client(params) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        if not {"glovesoff_projects", "glovesoff_start_review",
                "glovesoff_review_status"} <= names:
            raise ValueError("Missing review tools")
        result = (await client.call_tool("glovesoff_projects", {})).structured_content
        if not result or result.get("projects") != [p.name for p in roots(entry)]:
            raise ValueError("Project list changed")
    config.atomic_write(probe_file(entry, "handshake"), b"ok")
