"""Opt-in desktop registration through each host's own CLI."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from glovesoff import config, installer, legacy

HOSTS = ("codex", "claude")


def _paths(host: str) -> tuple[Path, Path]:
    if host not in HOSTS:
        raise config.ConfigError("Choose Codex or Claude Code")
    home = Path.home()
    if host == "codex":
        path = Path(os.getenv("CODEX_HOME") or home / ".codex") / "config.toml"
    elif os.getenv("CLAUDE_CONFIG_DIR"):
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json"
    elif (home / ".claude/.claude.json").is_file():
        path = home / ".claude/.claude.json"
    else:
        path = home / ".claude.json"
    if not path.is_absolute() or path.parent.is_symlink():
        raise config.ConfigError("Inspect the host configuration location first")
    return path, config.global_path(os.environ).with_name(f"mcp-{host}.json")


def _entry(host: str, path: Path) -> dict[str, Any] | None:
    raw = installer.before(path)
    if raw is None:
        return None
    try:
        if host == "codex":
            table = tomllib.loads(raw.decode()).get("mcp_servers", {})
        else:
            table = json.loads(raw).get("mcpServers", {})
        if isinstance(table, dict):
            if legacy.registered(table):
                raise config.ConfigError("Migrate the previous integration first.")
            if "glovesoff" in table:
                item = table["glovesoff"]
                if isinstance(item, dict):
                    return item
            else:
                return None
    except (ValueError, AttributeError):
        pass
    raise config.ConfigError("Could not verify existing host entries. No changes made.")


def inspect(host: str) -> tuple[Path, dict[str, Any] | None]:
    path, receipt = _paths(host)
    item = _entry(host, path)
    if item is None:
        return path, None
    owned = installer.before(receipt)
    if owned and json.loads(owned) == {"path": str(path), "entry": item}:
        return path, item
    raise config.ConfigError("Kept an existing or edited MCP server. Inspect it in the host.")


def spec(host: str, roots: list[Path]) -> dict[str, Any]:
    if host not in HOSTS:
        raise config.ConfigError("Choose Codex or Claude Code")
    if importlib.util.find_spec("mcp") is None:
        raise config.ConfigError("Install Gloves Off with its MCP extra first")
    exe = Path(sys.executable).parent / "gloves-off"
    if not exe.is_absolute() or not exe.is_file() or not os.access(exe, os.X_OK):
        raise config.ConfigError("Use the installed gloves-off command to connect this host")
    allowed = []
    for path in roots:
        root = path.expanduser().resolve()
        if (
            not root.is_dir()
            or root == Path.home().resolve()
            or root == root.parent
            or os.pathsep in str(root)
            or not str(root).isprintable()
            or str(root) != str(root).strip()
            or not (root / ".git").exists()
        ):
            raise config.ConfigError("Select an existing Git project root")
        if str(root) not in allowed:
            allowed.append(str(root))
    if not allowed:
        raise config.ConfigError("Choose at least one trusted Git root")
    return {
        "command": str(exe),
        "args": ["mcp", "--host", host],
        "env": {"GLOVESOFF_MCP_ROOTS": os.pathsep.join(allowed)},
        **({"type": "stdio"} if host == "claude" else {}),
    }


def apply(host: str, path: Path, entry: dict[str, Any], *, remove: bool) -> None:
    expected = entry if remove else None
    if inspect(host) != (path, expected):
        raise config.ConfigError("Host configuration changed. Reopen integrations.")
    _, receipt = _paths(host)
    tool = shutil.which(host)
    if not tool or not Path(tool).is_absolute():
        raise config.ConfigError("Install the host CLI first")
    if host == "claude":
        args = ["--setting-sources", "", "mcp"]
        args += (
            ["remove", "-s", "user", "glovesoff"]
            if remove
            else ["add-json", "-s", "user", "glovesoff", json.dumps(entry)]
        )
    else:
        args = (
            ["mcp", "remove", "glovesoff"]
            if remove
            else [
                "mcp",
                "add",
                "glovesoff",
                "--env",
                "GLOVESOFF_MCP_ROOTS=" + entry["env"]["GLOVESOFF_MCP_ROOTS"],
                "--",
                entry["command"],
                *entry["args"],
            ]
        )
    safe = {
        k: os.environ[k]
        for k in ("HOME", "USER", "LOGNAME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "TMPDIR")
        if k in os.environ
    }
    safe.update(PATH=os.defpath, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    with tempfile.TemporaryDirectory(prefix="glovesoff-host-") as cwd:
        result = subprocess.run(
            [tool, *args],
            cwd=cwd,
            env=safe,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=25,
            check=False,
        )
    if result.returncode or _entry(host, path) != (None if remove else entry):
        raise config.ConfigError(
            "Registration could not be verified. Inspect the host's MCP settings."
        )
    if remove:
        receipt.unlink()
    else:
        config.atomic_write(receipt, json.dumps({"path": str(path), "entry": entry}).encode())
