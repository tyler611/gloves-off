"""An explicitly installed, per-user stock Pi runtime. No checkout resolution."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DATA = Path(__file__).with_name("pi_data")
ROOT: Path | None = None
LOCK_DATA: Path
VERSION: str
BRIDGE: str
LOCK_HASH: str


def select(data: Path, root: Path | None) -> None:
    """Called once by the verified launcher before the installer or engine loads."""
    global VERSION, BRIDGE, LOCK_DATA, ROOT, LOCK_HASH
    pin = json.loads((data / "runtime.json").read_bytes())
    VERSION, BRIDGE, LOCK_HASH = pin["version"], pin["bridge"], pin["lock"]
    LOCK_DATA, ROOT = data, root


select(DATA, None)


def location(env: Mapping[str, str]) -> Path | None:
    if ROOT is not None:
        return ROOT
    data = env.get("XDG_DATA_HOME") or ""
    home = env.get("HOME") or ""
    root = Path(data) if data else Path(home) / ".local/share"
    return root / "glovesoff" / f"pi-{VERSION}" if root.is_absolute() else None


@dataclass(frozen=True)
class Runtime:
    root: Path
    node: Path

    @property
    def dist(self) -> Path:
        return self.root / "node_modules/pi-review-panel/dist/src"

    @property
    def extension(self) -> Path:
        return self.root / "claude-ext/src/index.ts"

    def dependency_digest(self) -> str:
        """Verify the complete dependency tree on provisioned beta runtimes."""
        digest = hashlib.sha256()
        modules = self.root / "node_modules"
        if modules.is_symlink():
            raise ValueError("unexpected runtime link")
        for path in sorted(modules.rglob("*")):
            digest.update(str(path.relative_to(self.root)).encode() + b"\0")
            if path.is_symlink():
                link = os.readlink(path)
                if Path(link).is_absolute() or not path.resolve().is_relative_to(
                    modules.resolve()
                ):
                    raise ValueError("external npm executable link")
                digest.update(b"link:" + link.encode())
            elif path.is_file():
                digest.update(hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()

    def digest(self) -> str:
        digest = hashlib.sha256((LOCK_DATA / "package-lock.json").read_bytes())
        for tree in (self.dist.parent.parent, self.extension.parent.parent):
            for path in sorted(tree.rglob("*")):
                if path.is_symlink():
                    raise ValueError("unexpected runtime symlink")
                if path.is_file():
                    digest.update(str(path.relative_to(self.root)).encode() + b"\0")
                    digest.update(hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()


def _current_node(recorded: Path) -> Path:
    """Follow Homebrew's link for the same formula once an update removes the recorded Node.

    Homebrew deletes the old versioned folder, so the path saved at install time goes away.
    Any other missing Node stays missing.
    """
    parts = recorded.parts
    if recorded.exists() or len(parts) < 6 or parts[-5] != "Cellar" or parts[-2:] != (
        "bin", "node"
    ):
        return recorded
    prefix, formula = Path(*parts[:-5]), parts[-4]
    if formula != "node" and not formula.startswith("node@"):
        return recorded
    try:
        node = (prefix / "opt" / formula / "bin/node").resolve(strict=True)
        cellar = (prefix / "Cellar" / formula).resolve(strict=True)
        release = node.relative_to(cellar).parts
        if release[1:] == ("bin", "node") and int(release[0].split(".")[0]) >= 26:
            return node
    except (OSError, RuntimeError, ValueError):
        pass
    return recorded


def installed(env: Mapping[str, str]) -> Runtime | None:
    root = location(env)
    if root is None or os.name != "posix":
        return None
    try:
        if (
            root.is_symlink()
            or root.stat().st_uid != os.getuid()
            or root.stat().st_mode & 0o022
        ):
            return None
        marker = json.loads((root / "runtime.json").read_bytes())
        runtime = Runtime(root, _current_node(Path(marker["node"])))
        package = json.loads((runtime.dist.parent.parent / "package.json").read_bytes())
        if (
            package["name"] == "pi-review-panel"
            and package["version"] == VERSION
            and marker["bridge"] == BRIDGE
            and marker.get("lock", LOCK_HASH) == LOCK_HASH
            and (ROOT is None or ("lock" in marker and "dependencies" in marker))
            and runtime.node.is_absolute()
            and runtime.node.is_file()
            and os.access(runtime.node, os.X_OK)
            and marker["digest"] == runtime.digest()
            and (
                "dependencies" not in marker
                or marker["dependencies"] == runtime.dependency_digest()
            )
        ):
            return runtime
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        pass
    return None
