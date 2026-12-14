"""One atomic selection of immutable software. Never restore user data from a backup."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.metadata as metadata
import json
import os
import secrets
import stat
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx

from glovesoff import config, installer, model_updates, pi_runtime, releases
from glovesoff.releases import MIGRATE, Release, order, sha

TOOL = Path(sys.prefix)
SITE = Path(sysconfig.get_path("purelib"))
ROOT = TOOL / ".glovesoff-updates"
STATE = ROOT / "selection.json"
MARKER = TOOL / ".glovesoff-wheel"
#: The command and its alias. Both start the same program.
COMMANDS = ("gloves-off", "glovesoff")
LEASE: int | None = None
ERRORS = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    RuntimeError,
    RecursionError,
    config.ConfigError,
    installer.SetupError,
    httpx.HTTPError,
    zipfile.BadZipFile,
    subprocess.SubprocessError,
)
BUSY = "Gloves Off is busy. Finish reviews and close other Gloves Off and MCP sessions first."
UNMANAGED = "This command needs the macOS installer-managed uv tool. " + MIGRATE


def owned(path: Path, *, directory: bool = False) -> None:
    st = path.lstat()
    if (
        st.st_uid != os.getuid()
        or st.st_mode & 0o022
        or not (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode))
        or (not directory and st.st_nlink != 1)
    ):
        raise ValueError("Unsafe update path or ownership. " + MIGRATE)


def anchor() -> str:
    if not MARKER.is_file() or TOOL.name != "gloves-off" or os.name != "posix":
        raise ValueError(UNMANAGED)
    owned(TOOL, directory=True)
    owned(MARKER)
    receipt = TOOL / "uv-receipt.toml"
    owned(receipt)
    spec = tomllib.loads(receipt.read_text())["tool"]
    entries = {entry["name"]: entry for entry in spec["entrypoints"]}
    (req,) = spec["requirements"]
    digest = MARKER.read_text().strip()
    if (
        not releases.HASH.fullmatch(digest)
        or len(entries) != len(spec["entrypoints"])
        or set(entries) != set(COMMANDS)
        or any(
            entry["from"] != "gloves-off"
            or not Path(entry["install-path"]).is_absolute()
            or not Path(entry["install-path"]).samefile(TOOL / "bin" / name)
            for name, entry in entries.items()
        )
        or req.get("name") != "gloves-off"
        or req.get("extras") != ["mcp"]
        or not Path(req["path"]).is_absolute()
        or not Path(req["path"]).name.startswith("gloves_off-")
        or not Path(req["path"]).name.endswith("-py3-none-any.whl")
        or not SITE.is_relative_to(TOOL)
        or TOOL.resolve() != TOOL
    ):
        raise ValueError(UNMANAGED)
    if ROOT.exists() or ROOT.is_symlink():
        owned(ROOT, directory=True)
        if ROOT.stat().st_mode & 0o077:
            raise ValueError("Update directory must be private")
    return digest


def baseline(digest: str, original: Release | None = None) -> Release:
    version = original.version if original else metadata.version("gloves-off")
    files = {
        str(p.relative_to(SITE)): p.read_bytes()
        for p in (SITE / "glovesoff").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }
    meta = f"gloves_off-{version}.dist-info/METADATA"
    files[meta] = (SITE / meta).read_bytes()
    return releases.describe(
        version, digest, files, original.models if original else model_updates.RELEASES
    )


def dependencies() -> str:
    pins = sorted(
        (dist.name, dist.version) for dist in metadata.distributions(path=[str(SITE)])
    )
    return sha(json.dumps([sys.version, pins]).encode())


@dataclass(frozen=True)
class Pair:
    app: Release
    pi: Release
    runtime: str
    installed: bool

    @property
    def location(self) -> Path | None:
        return None if self.runtime == "legacy" else ROOT / ("pi-" + self.runtime)

    def mapping(self) -> dict[str, Any]:
        return {
            "app": self.app.mapping(),
            "pi": self.pi.mapping(),
            "runtime": self.runtime,
            "installed": self.installed,
        }

    @classmethod
    def parse(cls, row: dict[str, Any]) -> Pair:
        obj = cls(
            Release.parse(row["app"]),
            Release.parse(row["pi"]),
            row["runtime"],
            row["installed"],
        )
        if (
            (obj.runtime != "legacy" and not releases.HASH.fullmatch(obj.runtime))
            or type(obj.installed) is not bool
            or obj.mapping() != row
            or obj.app.adapter != obj.pi.adapter
            or obj.app.bridge != obj.pi.bridge
        ):
            raise ValueError("Invalid software selection")
        return obj


def read() -> tuple[Pair, Pair | None, str]:
    digest = anchor()
    if not STATE.exists() and not STATE.is_symlink():
        base = baseline(digest)
        return Pair(base, base, "legacy", False), None, digest
    owned(STATE)
    if STATE.stat().st_size > 512 << 10:
        raise ValueError("Unexpected selection size")
    raw = STATE.read_bytes()
    value = releases.load(raw)
    if (
        value["schema"] != 1
        or value["base"] != digest
        or value["dependencies"] != dependencies()
    ):
        raise ValueError("Bootstrap or dependencies changed. " + MIGRATE)
    return Pair.parse(value["current"]), Pair.parse(value["previous"]), sha(raw)


def validate_files(raw: bytes, info: Release) -> dict[str, bytes]:
    if sha(raw) != info.sha:
        raise ValueError("Stored wheel checksum mismatch")
    files = releases.unpack(raw, info.version)
    if releases.describe(info.version, info.sha, files, info.models) != info:
        raise ValueError("Package contents disagree with the release descriptor")
    return files


def site(info: Release) -> Path:
    if info.sha == anchor():
        if baseline(info.sha, info) != info:
            raise ValueError("Original package changed. " + MIGRATE)
        return SITE
    folder = ROOT / info.sha
    owned(folder, directory=True)
    archive = folder / "wheel"
    owned(archive)
    if archive.stat().st_size > releases.MAX_WHEEL:
        raise ValueError("Stored wheel is too large")
    files = validate_files(archive.read_bytes(), info)
    target = folder / "site"
    owned(target, directory=True)
    for path in target.rglob("*"):
        if path.is_dir():
            owned(path, directory=True)
        else:
            owned(path)
            data = files.pop(str(path.relative_to(target)), None)
            if data is None or path.stat().st_size != len(data) or data != path.read_bytes():
                raise ValueError("Selected software changed on disk")
    if files:
        raise ValueError("Selected software is incomplete")
    return target


def stage(info: Release) -> None:
    folder = ROOT / info.sha
    if info.sha != anchor() and not folder.exists() and not folder.is_symlink():
        raw = releases.wheel(info)
        files = validate_files(raw, info)
        with tempfile.TemporaryDirectory(dir=ROOT) as work:
            pending = Path(work) / "release"
            pending.mkdir(mode=0o700)
            (pending / "wheel").write_bytes(raw)
            for name, data in files.items():
                dest = pending / "site" / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            if folder.exists() or folder.is_symlink():
                raise ValueError("Unexpected update destination")
            pending.rename(folder)
    site(info)


def choose(active: Pair, info: Release, kind: str) -> tuple[Release, Release]:
    if order(info.version) < order(active.app.version):
        raise ValueError(
            "The published release is older than this install. No update verified."
        )
    if order(info.version) < order(active.pi.version):
        raise ValueError("The release predates the selected Pi lock. No update verified.")
    if info.version == active.pi.version and info != active.pi:
        raise ValueError("The same Gloves Off version has different Pi contents")
    if info.version == active.app.version and info != active.app:
        raise ValueError("The same Gloves Off version has different contents")
    if info.requires != active.app.requires or (
        kind == "pi" and info.skills != active.app.skills
    ):
        raise ValueError("Dependencies or bundled skill changed. " + MIGRATE)
    if order(info.pi) < order(active.pi.pi):
        raise ValueError("Refusing a Pi downgrade. Check the matching Gloves Off release.")
    if kind == "pi" and (
        active.app.adapter != info.adapter or active.app.bridge != info.bridge
    ):
        raise ValueError("This Pi version needs a matching Gloves Off update first.")
    app = active.app if kind == "pi" else info
    same = (active.pi.pi, active.pi.lock, active.pi.adapter, active.pi.bridge) == (
        info.pi,
        info.lock,
        info.adapter,
        info.bridge,
    )
    return app, active.pi if same else info


def preferences_digest() -> str:
    path = config.global_path(os.environ)
    return sha(
        json.dumps(
            [
                sha(f.read_bytes()) if f.exists() else None
                for f in (
                    path,
                    path.with_name("installed-skills.json"),
                    path.with_name("model-updates.json"),
                )
            ]
        ).encode()
    )


def settings(info: Release) -> dict[str, str]:
    env = os.environ
    path = config.global_path(env)
    raw = config.load_file(path)
    installer._owned(path.with_name("installed-skills.json"))
    result = {}
    for key, pref in model_updates.active(raw, env).items():
        table, name = key.split(".", 1)
        if table == "runners":
            spec = raw[table][name]
            result[name] = model_updates.latest(
                spec["model"], model_updates.choices(pref, info.models[spec["adapter"]])
            )
    return result


@dataclass(frozen=True)
class Plan:
    kind: str
    snapshot: str
    current: Pair | None
    target: Pair | None
    lines: list[str]
    change: bool


def label(pair: Pair) -> str:
    engine = f"Pi {pair.pi.pi}" if pair.installed else "Native (Pi absent)"
    return f"Gloves Off {pair.app.version}  ·  {engine}"


def preview(kind: str) -> Plan:
    if kind not in ("app", "pi", "rollback"):
        raise ValueError(
            "Choose gloves-off update, gloves-off update pi or gloves-off rollback")
    active, previous, snapshot = read()
    if kind != "rollback" and any(
        os.path.lexists(Path(folder) / name)
        and not (Path(folder) / name).samefile(TOOL / "bin" / name)
        for folder in os.environ.get("PATH", "").split(os.pathsep)
        for name in COMMANDS
    ):
        raise ValueError(
            "Another gloves-off command is on PATH. Check which install to update.")
    rollback = kind == "rollback"
    if rollback:
        if previous is None:
            raise ValueError("No previous version. Rollback becomes available after a switch.")
        target = previous
    else:
        installed = pi_runtime.installed(os.environ) is not None
        root = pi_runtime.location(os.environ)
        if root and (root.exists() or root.is_symlink()) and not installed:
            raise ValueError("Current Pi failed verification. Repair it before updating.")
        active = replace(active, installed=installed)
        info = releases.latest(active.app.version)
        app, pi = choose(active, info, kind)
        target = Pair(app, pi, active.runtime, installed or kind == "pi")
    lines = ["Current    " + label(active), "Proposed   " + label(target)]
    change = active != target
    if not change:
        lines.append("Already current on the published channel.")
    else:
        if rollback:
            lines.append("Offline rollback using retained software.")
            if target.installed:
                lines.append(
                    f"Pi lock    {target.pi.lock[:12]}  ·  bridge {target.pi.bridge[:12]}"
                )
        else:
            if target.app != active.app or target.pi != active.pi:
                lines.append("Download the verified Gloves Off wheel from GitHub.")
            if target.installed and (target.pi != active.pi or not active.installed):
                lines.append("Install locked Pi dependencies from npm and the GitHub adapter.")
                lines.append(
                    f"Pi lock    {target.pi.lock[:12]}  ·  bridge {target.pi.bridge[:12]}"
                )
            lines.append("Rollback   " + label(active))
        before, after = settings(active.app), settings(target.app)
        for name, model in before.items():
            if model != after[name]:
                lines.append(f"{name}   {model} → {after[name]} (follows releases)")
        lines.append("Settings and history stay in place. Changed routes need approval.")
        if target.app.skills != active.app.skills:
            lines.append("Bundled skills changed. Refresh managed copies in "
                         "setup → Agent integrations after switching.")
        lines.append("Close other Gloves Off and MCP sessions before applying.")
    return Plan(kind, snapshot + preferences_digest(), active, target, lines, change)


# Only absolute, verified installation paths cross this boundary. No checkout imports.
_BOOT = """
import sys
from pathlib import Path
site, manifest, root, mode, arg = sys.argv[1:6]
sys.path.insert(0,site)
sys.argv = ["gloves-off", *sys.argv[6:]]
from glovesoff import pi_runtime
pi_runtime.select(Path(manifest), Path(root) if root else None)
from glovesoff import updates
updates.enter(mode,arg)
"""


def command(pair: Pair, mode: str, arg: str) -> list[str]:
    app = site(pair.app)
    pi = app if pair.app == pair.pi else site(pair.pi)
    if pair.location and (pair.location.exists() or pair.location.is_symlink()):
        owned(pair.location, directory=True)
    return [
        sys.executable,
        "-IB",
        "-c",
        _BOOT,
        str(app),
        str(pi / "glovesoff/pi_data"),
        str(pair.location or ""),
        mode,
        arg,
    ]


def enter(mode: str, arg: str) -> None:
    global LEASE
    from glovesoff import cli

    if mode == "run":
        LEASE = int(arg)
        os.set_inheritable(LEASE, False)
        cli.app(prog_name="gloves-off")
        return
    pair = Pair.parse(releases.load(Path(arg).read_bytes()))
    if (
        metadata.version("gloves-off") != pair.app.version
        or pair.pi.pi != pi_runtime.VERSION
        or pair.pi.lock != pi_runtime.LOCK_HASH
        or pair.pi.bridge != pi_runtime.BRIDGE
        or {k: list(v) for k, v in model_updates.RELEASES.items()} != pair.app.models
    ):
        raise ValueError("Incompatible software")
    if mode == "provision":
        from glovesoff import pi_install

        pi_install.main(quiet=True)
        return
    if mode == "settings":
        path = config.global_path(os.environ)
        model_updates.effective(config.load_file(path), os.environ)
        settings(pair.app)
        return
    import importlib

    from glovesoff import onboarding

    importlib.import_module("glovesoff.mcp_server")
    asyncio.run(onboarding.simulate())
    if pair.installed:
        runtime = pi_runtime.installed(os.environ)
        if runtime is None:
            raise ValueError("Pi failed validation")
        subprocess.run(
            [runtime.node, str(runtime.dist / "cli/main.js"), "--help"],
            timeout=15,
            check=True,
            stdout=subprocess.DEVNULL,
        )


def probe(pair: Pair, *, install: bool = False) -> None:
    """First check the live state read-only. Isolate all other runs from user settings."""
    with tempfile.TemporaryDirectory(prefix="glovesoff-health-") as work:
        path = Path(work).resolve()
        record = path / "selection"
        record.write_text(json.dumps(pair.mapping()))
        clean = {
            name: os.environ[name]
            for name in ("PATH", "TMPDIR", "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME")
            if name in os.environ
        }
        clean["PATH"] = os.pathsep.join(
            p for p in clean.get("PATH", os.defpath).split(os.pathsep) if os.path.isabs(p)
        )
        if install:
            from glovesoff import pi_install

            tools = pi_install.discover()
            clean["PATH"] = os.pathsep.join(
                [str(tools.node.parent), str(tools.npm.parent), clean["PATH"]]
            )
        root = pi_runtime.location(os.environ)
        args = command(pair, "settings", str(record))
        modes = ["settings", *(["provision"] if install else []), "health"]
        for mode in modes:
            env = dict(clean)
            if mode != "settings":
                env.pop("XDG_CONFIG_HOME", None)
                env["HOME"] = str(path)
                if root and not pair.location:
                    env["XDG_DATA_HOME"] = str(root.parent.parent)
            invocation = [*args[:-2], mode, str(record)]
            result = subprocess.run(
                invocation,
                cwd=path,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=240 if mode == "provision" else 60,
            )
            if result.returncode:
                raise ValueError(f"Staged {mode} check failed. Active software unchanged.")


@contextlib.contextmanager
def exclusive() -> Iterator[None]:
    import fcntl

    if LEASE is None or not os.path.samestat(os.fstat(LEASE), MARKER.lstat()):
        raise ValueError(UNMANAGED)
    try:
        try:
            fcntl.flock(LEASE, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(BUSY) from exc
        yield
    finally:
        fcntl.flock(LEASE, fcntl.LOCK_SH | fcntl.LOCK_NB)


def apply(plan: Plan) -> None:
    if not plan.change or not plan.current or not plan.target:
        raise ValueError("No software change selected.")
    with exclusive():
        if preview(plan.kind) != plan:
            raise ValueError("Update preview changed. Check again before applying.")
        current, target = plan.current, plan.target
        ROOT.mkdir(mode=0o700, exist_ok=True)
        base = anchor()
        pins = dependencies()
        saved = preferences_digest()
        rollback = plan.kind == "rollback"
        provision = False
        if not rollback:
            if target.app != current.app:
                stage(target.app)
            if target.pi not in (current.pi, target.app):
                stage(target.pi)
            if target.pi != current.pi or (target.installed and not current.installed):
                target = replace(target, runtime=secrets.token_hex(32))
                if target.location and (
                    target.location.exists() or target.location.is_symlink()
                ):
                    raise ValueError("Pi destination collision")
                provision = target.installed
        probe(target, install=provision)
        command(target, "run", "0")  # Verify the staged tree again after the health check.
        if (
            read()[2] + saved != plan.snapshot
            or anchor() != base
            or dependencies() != pins
            or saved != preferences_digest()
        ):
            raise ValueError("Installation changed during update")
        data = {
            "schema": 1,
            "base": base,
            "dependencies": pins,
            "current": target.mapping(),
            "previous": current.mapping(),
            "generation": secrets.token_hex(16),
        }
        config.atomic_write(STATE, json.dumps(data).encode())


def launch() -> None:
    """The original uv console script owns recovery and holds the lease across exec."""
    global LEASE
    if sys.argv[1:] == ["--version"]:
        sys.argv[1] = "version"
    if not MARKER.exists() and not MARKER.is_symlink() and not STATE.exists():
        return
    import fcntl

    try:
        owned(MARKER)
        LEASE = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(LEASE, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit(BUSY) from exc
        if STATE.exists() or STATE.is_symlink():
            active, _, _ = read()
            if sys.argv[1:2] == ["rollback"]:
                return
            args = command(active, "run", str(LEASE))
            os.set_inheritable(LEASE, True)
            os.execv(sys.executable, [*args, *sys.argv[1:]])
    except ERRORS as exc:
        raise SystemExit(
            "Gloves Off could not verify the active software. "
            "Try gloves-off rollback or the installer replacement guide."
        ) from exc
