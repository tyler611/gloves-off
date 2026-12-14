"""Recognize settings under this product's earlier names only to refuse an unsafe upgrade."""

from collections.abc import Collection, Mapping
from pathlib import Path

#: Names this product had before release, newest first.
NAMES = ("xspar", "parallax")
PREFIXES = tuple(name.upper() + "_" for name in NAMES)
PROJECTS = tuple(f".{name}.toml" for name in NAMES)


def environment_error(env: Mapping[str, str]) -> str:
    for prefix in PREFIXES:
        roots = prefix + "MCP_ROOTS"
        if roots in env:
            return (f"Preserve the allowed directories and replace {roots} with "
                    "GLOVESOFF_MCP_ROOTS.")
        if any(key.startswith(prefix) for key in env):
            return f"Migrate {prefix} settings to GLOVESOFF_ before using Gloves Off."
    return ""


def settings_error(root: Path) -> str:
    for name in NAMES:
        old = root / name
        if old.is_symlink() or any(
            (old / item).exists() or (old / item).is_symlink()
            for item in ("config.toml", "installed-skills.json", "approvals", "managed-keys")
        ):
            return (f"Settings from the earlier name detected at {old}. Follow the migration "
                    "guide before using Gloves Off.")
    return ""


def registered(servers: Collection[str]) -> bool:
    """Whether a host's MCP servers still include one under an earlier name."""
    return any(name in servers for name in NAMES)
