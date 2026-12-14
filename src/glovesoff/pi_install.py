"""Run explicitly with python -m glovesoff.pi_install. Never installs during review."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Any

from glovesoff import gitsafe
from glovesoff.pi_runtime import BRIDGE, LOCK_HASH, VERSION, Runtime, installed, location
from glovesoff.pi_runtime import LOCK_DATA as DATA

ORIGIN = "https://github.com/earendil-works/pi-claude-code.git"


def _patch(path: Path, edits: dict[str, str]) -> None:
    text = path.read_text()
    for old, new in edits.items():
        if old not in text:
            raise ValueError(f"unexpected adapter contents in {path.name}")
        text = text.replace(old, new)
    path.write_text(text)


def bridge(source: Path, target: Path) -> None:
    """Adapt the separately licensed MIT Claude provider. Never patch Pi itself."""
    target.mkdir(mode=0o700)
    for file in ("LICENSE", "package.json"):
        shutil.copyfile(source / file, target / file)
    src = target / "src"
    shutil.copytree(source / "src", src)
    model = """modelFromDiscovery({
        value:process.env.GLOVESOFF_MODEL!, resolvedModel:process.env.GLOVESOFF_MODEL!,
        displayName:process.env.GLOVESOFF_MODEL!, description:"Operator selected model",
        supportsAdaptiveThinking:true, supportsEffort:true,
        supportedEffortLevels:["low","medium","high","xhigh","max"]})"""
    discover = "(await discoverClaudeModels(claudeCodeEnv(), signal)).map(modelFromDiscovery)"
    _patch(
        src / "provider.ts",
        {
            "models: CLAUDE_CODE_MODELS,": f"models: [{model}],",
            discover: f"[{model}]",
        },
    )
    cli = src / "claude-cli.ts"
    _patch(
        cli,
        {
            'detached: process.platform !== "win32",': "detached: false,",
            "      const frames = continuation ? input.frames.slice(-1) : input.frames;": """
      const receipt = process.env.GLOVESOFF_RECEIPT!;
      const previous = existsSync(receipt) ? readFileSync(receipt,"utf8") : "";
      const calls = previous.split("\\n").filter(line => line === "start").length;
      if (calls >= Number(process.env.GLOVESOFF_MAX_TURNS)) throw Error("Review turn limit");
      appendFileSync(receipt,"start\\n",{mode:0o600});
      const frames = continuation ? input.frames.slice(-1) : input.frames;""",
            "          result = event;": """
          appendFileSync(receipt, JSON.stringify({
            models:Object.keys(event.modelUsage || {}),
            observed:assistants.map(m=>m.model).filter(Boolean),
            usage:event.usage && {
              input:event.usage.input_tokens, output:event.usage.output_tokens,
              cacheRead:event.usage.cache_read_input_tokens,
              cacheWrite:event.usage.cache_creation_input_tokens
            }
          })+"\\n");
          result = event;""",
        },
    )
    cli.write_text('import {appendFileSync,readFileSync} from "node:fs";\n' + cli.read_text())


def validate_lock(lock: dict[str, Any]) -> None:
    packages = lock["packages"]
    if packages["node_modules/pi-review-panel"]["version"] != VERSION or packages[""][
        "dependencies"
    ] != {"pi-review-panel": VERSION}:
        raise ValueError("unexpected Pi version")
    for name, meta in packages.items():
        if name and (
            not meta["resolved"].startswith("https://registry.npmjs.org/")
            or not meta["integrity"].startswith("sha512-")
        ):
            raise ValueError("unexpected dependency source or integrity algorithm")


@dataclass(frozen=True)
class Toolchain:
    node: Path
    npm: Path
    version: str


def _extra_bins() -> Iterator[Path]:
    """Fixed installation locations only. Never run a version manager or a shell."""
    home = Path.home()
    for prefix in (Path("/opt/homebrew"), Path("/usr/local")):
        yield prefix / "bin"
        yield prefix / "opt/node/bin"
        yield from sorted(prefix.glob("opt/node@[0-9]*/bin"), reverse=True)
    yield Path("/usr/bin")
    for pattern in (
        ".local/share/fnm/node-versions/v*/installation/bin",
        "Library/Application Support/fnm/node-versions/v*/installation/bin",
        ".nvm/versions/node/v*/bin",
        ".local/share/mise/installs/node/*/bin",
        ".asdf/installs/nodejs/*/bin",
    ):
        yield from sorted(home.glob(pattern), reverse=True)


def _search_path() -> str:
    return os.pathsep.join(
        p for p in os.get_exec_path()
        if Path(p).is_absolute() and "node_modules" not in Path(p).parts
    )


def _version(node: Path, timeout: float) -> str:
    try:
        output = subprocess.check_output(
            [str(node), "--version"], cwd="/", text=True, timeout=timeout,
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"PATH": str(node.parent) + os.pathsep + os.defpath},
        ).strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""
    match = re.fullmatch(r"v?([0-9]{1,3})[.][0-9]+[.][0-9]+", output)
    return output.removeprefix("v") if match and int(match[1]) >= 26 else ""


def discover() -> Toolchain:
    """Prefer PATH order, skipping older Nodes and duplicate binaries."""
    path = _search_path()
    if not shutil.which("git", path=path):
        raise ValueError("Install Git to enable Pi")
    bins = [Path(p) for p in path.split(os.pathsep) if p]
    seen: set[Path] = set()
    deadline = time.monotonic() + 5
    for directory in chain(bins, _extra_bins()):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            node = (directory / "node").resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if node in seen or not node.is_file() or not os.access(node, os.X_OK):
            continue
        npm_path = os.pathsep.join((str(directory), str(node.parent), path))
        npm = shutil.which("npm", path=npm_path)
        if not npm:
            continue
        seen.add(node)
        version = _version(node, min(remaining, 1.5))
        if version:
            return Toolchain(node, Path(npm), version)
    raise ValueError("Install Node 26+ with npm to enable Pi")


def available_tools() -> tuple[Toolchain | None, str]:
    root = location(os.environ)
    if not root or root.exists() or root.is_symlink():
        return None, "Inspect the existing Pi location before installing"
    try:
        return discover(), ""
    except ValueError as exc:
        return None, str(exc)


def prerequisites() -> str:
    return "" if installed(os.environ) else available_tools()[1]


def main(*, tools: Toolchain | None = None, quiet: bool = False) -> None:
    destination = location(os.environ)
    if destination is None or os.name != "posix":
        raise SystemExit("Pi requires POSIX and an absolute user data directory")
    if installed(os.environ):
        if not quiet:
            print(f"Stock Pi is ready at {destination}")
        return
    if destination.exists() or destination.is_symlink():
        raise SystemExit(f"Refusing to replace {destination}")
    raw = (DATA / "package-lock.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != LOCK_HASH:
        raise SystemExit("Pi lockfile changed. Reinstall Gloves Off")
    validate_lock(json.loads(raw))
    if json.loads((DATA / "package.json").read_bytes())["dependencies"] != {
        "pi-review-panel": VERSION
    }:
        raise SystemExit("Pi manifest changed. Reinstall Gloves Off")
    try:
        tools = tools or discover()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    node = tools.node
    if _version(node, 5) != tools.version:
        raise SystemExit("Node changed during setup. Check the installation and try again.")
    # npm uses /usr/bin/env node. Keep its interpreter and the saved runtime identical.
    env = dict(os.environ, PATH=str(node.parent) + os.pathsep + _search_path())
    git_env = gitsafe.remote_environment()
    git_env["PATH"] = _search_path()
    output = subprocess.DEVNULL if quiet else None
    with tempfile.TemporaryDirectory(prefix="glovesoff-pi-") as work:
        root = Path(work).resolve()
        runtime = Runtime(root / "runtime", node)
        runtime.root.mkdir(mode=0o700)
        for file in ("package.json", "package-lock.json"):
            shutil.copyfile(DATA / file, runtime.root / file)
        subprocess.run(
            [
                tools.npm,
                "ci",
                "--ignore-scripts",
                "--registry=https://registry.npmjs.org/",
                "--replace-registry-host=never",
                "--no-fund",
                "--no-audit",
                "--cache",
                str(root / "cache"),
            ],
            cwd=runtime.root,
            env=env, stdout=output, stderr=output,
            check=True,
        )
        source = root / "provider"
        subprocess.run(
            gitsafe.command("clone", "-q", "--no-checkout", ORIGIN, str(source)),
            env=git_env, stdout=output, stderr=output,
            cwd=root,
            check=True,
        )
        subprocess.run(
            gitsafe.command("checkout", "-q", "--detach", BRIDGE),
            env=git_env, stdout=output, stderr=output,
            cwd=source,
            check=True,
        )
        commit = subprocess.check_output(
            gitsafe.command("rev-parse", "HEAD"),
            cwd=source,
            env=git_env, stderr=output,
            text=True,
        ).strip()
        if commit != BRIDGE:
            raise SystemExit("Pi adapter checkout changed")
        bridge(source, runtime.root / "claude-ext")
        subprocess.run(
            [node, str(runtime.dist / "cli/main.js"), "--help"],
            cwd=root,
            env=env, stdout=subprocess.DEVNULL, stderr=output,
            check=True,
        )
        (runtime.root / "runtime.json").write_text(
            json.dumps(
                {
                    "node": str(runtime.node),
                    "bridge": BRIDGE,
                    "lock": LOCK_HASH,
                    "digest": runtime.digest(),
                    "dependencies": runtime.dependency_digest(),
                }
            )
        )
        destination.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".pi-") as stage:
            pending = Path(stage) / "runtime"
            shutil.copytree(runtime.root, pending, symlinks=True)
            sealed = json.loads((pending / "runtime.json").read_bytes())
            check = Runtime(pending, runtime.node)
            if (
                check.digest() != sealed["digest"]
                or check.dependency_digest() != sealed["dependencies"]
            ):
                raise SystemExit("Staged Pi failed integrity validation")
            if destination.exists() or destination.is_symlink():
                raise SystemExit("Pi destination changed while installing")
            pending.rename(destination)
        if not quiet:
            print(f"Installed stock Pi at {destination}")


if __name__ == "__main__":
    main()
