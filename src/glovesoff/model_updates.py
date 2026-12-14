"""Resolve exact model IDs locally. Only confirmed operations may refresh a catalog."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import httpx

from glovesoff import config, registry
from glovesoff.registry import Lens
from glovesoff.transport import Endpoint

# Only same-product IDs from the installed release are used without catalog access.
RELEASES = {
    "claude": ("claude-fable-5-2", "claude-opus-5-6", "claude-sonnet-5-6",
               "claude-haiku-5-5"),
    "codex": ("gpt-6.3-astra", "gpt-6.2-sol"),
    "agy": ("gemini-4-argon-high",),
    "muse": ("muse-wonder-1.0",),
}
#: The oldest Claude Code the server accepts for each model, from
#: code.claude.com/docs/en/model-config on 2026-12-23.
CLAUDE_CODE_FOR = {
    "claude-opus-5-6": (2, 1, 354),
    "claude-sonnet-5-6": (2, 1, 354),
    "claude-fable-5-2": (2, 1, 321),
}
CLAUDE_UPDATE = "claude update"
#: Anthropic's public model page. It needs no account, so reading it cannot disturb a sign-in.
CLAUDE_MODELS = "https://platform.claude.com/docs/en/models/overview.md"
#: Subscriptions that update from RELEASES only. Muse has no reliable listing. Claude Code is
#: never started to list models: on 2026-12-22 a Mac lost its Claude sign-in the second that
#: listing ran, probably by colliding with a token refresh.
RELEASES_ONLY = ("claude_cli", "muse_cli")
PIN = "pin"
RELEASE = "release"
CATALOG = "catalog"
LABELS = {PIN: "Pinned", RELEASE: "Automatic · Gloves Off releases",
          CATALOG: "Automatic · catalog"}
Policy = dict[str, dict[str, str]]


def product(model: str) -> tuple[str, str, tuple[int, ...]] | None:
    """Match one numeric version component. Preserve publisher, tier and modifiers."""
    if len(model) > 256 or not re.fullmatch(r"[A-Za-z0-9_./-]+", model):
        return None
    prefix, slash, leaf = model.rpartition("/")
    if registry.infer_family(model) == registry.UNPROVABLE:
        return None
    # Claude uses a dash for its minor version. A date suffix is not a minor version.
    claude = r"(claude-(?:opus|fable|haiku|sonnet)-)(\d{1,3})(?:-(\d{1,3}))?"
    if m := re.fullmatch(claude, leaf):
        return prefix + slash + m[1], "-", (int(m[2]), int(m[3] or 0))
    m = re.fullmatch(r"([a-zA-Z_-]+?)(\d{1,3}(?:\.\d{1,3}){0,2})(-[\w.-]+)?", leaf)
    if not m or leaf.lower().endswith(("-latest", "-preview", "-experimental")):
        return None
    return prefix + slash + m[1], m[3] or "", tuple(map(int, m[2].split(".")))


def label(model: str) -> str:
    """Name a Claude version without needing it in this release's table."""
    series = product(model)
    if not series or series[1] != "-" or not model.startswith("claude-"):
        return model
    line = series[0].removeprefix("claude-").rstrip("-").title()
    major, minor = series[2]
    return f"{line} {major}.{minor}" if minor else f"{line} {major}"


def latest(current: str, candidates: Iterable[str]) -> str:
    series = product(current)
    if not series:
        return current
    versions = {current: series[2]}
    for name in candidates:
        version = product(name)
        if version and version[:2] == series[:2] and version[2] > series[2]:
            versions[name] = version[2]
    high = max(versions.values())
    winners = [name for name, v in versions.items() if v == high]
    if len(winners) != 1:
        raise config.ConfigError("Ambiguous catalog versions. Pin an exact model in setup.")
    return winners[0]


def _path(env: Mapping[str, str]) -> Path:
    return config.global_path(env).with_name("model-updates.json")


def read(env: Mapping[str, str]) -> Policy:
    path = _path(env)

    def load() -> Policy:
        if path.is_symlink():
            raise ValueError
        if not path.exists():
            return {}
        if not path.is_file() or path.stat().st_size > 1048576:
            raise ValueError
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or not all(
            isinstance(v, dict) and v.get("mode") in (RELEASE, CATALOG)
            and isinstance(v.get("binding"), str) and isinstance(v.get("model"), str)
            for v in data.values()
        ):
            raise ValueError
        return data

    try:
        return load()
    except (ValueError, TypeError, OSError, RecursionError) as exc:
        raise config.ConfigError(f"Check the local model preferences at {path}") from exc


def _write(env: Mapping[str, str], data: Policy) -> None:
    payload = json.dumps(data, sort_keys=True, indent=2) + "\n"
    config.atomic_write(_path(env), payload.encode())


def key(lens: Lens) -> str:
    if lens.runner:
        return "runners." + lens.runner
    if lens.route:
        return "models." + lens.route
    return ""


def _binding(raw: dict[str, Any], name: str) -> str:
    table, entry = name.split(".", 1)
    spec = raw.get(table, {}).get(entry)
    if not spec:
        return ""
    data = [spec]
    if table == "models":
        data.append(raw.get("endpoints", {}).get(spec.get("endpoint", "default")))
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def active(raw: dict[str, Any], env: Mapping[str, str]) -> Policy:
    bound = {k: v for k, v in read(env).items()
             if k.startswith(("runners.", "models.")) and v["binding"]
             and v["binding"] == _binding(raw, k)}
    for k, pref in bound.items():
        table, entry = k.split(".", 1)
        # Earlier versions saved a catalog policy for Claude subscriptions.
        if table == "runners" and raw[table][entry].get("adapter") == "claude":
            pref["mode"] = RELEASE
    return bound


def choices(pref: Mapping[str, str], releases: Iterable[str]) -> list[str]:
    """Versions a policy may select. A catalog policy never outruns the provider's own list:
    a release can name a model that the installed CLI does not offer yet."""
    return [pref["model"], *(releases if pref["mode"] == RELEASE else ())]


def effective(raw: dict[str, Any], env: Mapping[str, str]) -> dict[str, Any]:
    """Apply only bound preferences from the operator file, before project layers."""
    if not raw:
        return raw
    for k, pref in active(raw, env).items():
        table, entry = k.split(".", 1)
        spec = raw[table][entry]
        if table == "models" and spec.get("upstream_model"):
            raise config.ConfigError("Pin routes with an upstream alias")
        releases = RELEASES[spec["adapter"]] if table == "runners" else ()
        spec["model"] = latest(spec["model"], choices(pref, releases))
    return raw


def save(name: str, mode: str, previous: bytes | None, *,
         expected: dict[str, Any] | None = None) -> None:
    from glovesoff import installer, panel, permissions

    env = os.environ
    path = config.global_path(env)
    with permissions.locked():
        if installer.before(path) != previous:
            raise config.ConfigError("Configuration changed. Reopen setup.")
        raw = config.load_file(path)
        lens = panel.catalog(raw)[name]
        if expected is not None and raw.get("runners", {}).get(lens.runner) != expected:
            raise config.ConfigError("The reviewer changed. Reopen setup.")
        k = key(lens)
        if not k or mode not in LABELS:
            raise config.ConfigError("Choose a named model route or subscription.")
        data = active(raw, env)
        if mode == PIN:
            data.pop(k, None)
        else:
            if lens.upstream_model or not product(lens.model):
                raise config.ConfigError("Use a versioned model without an upstream alias.")
            if mode == RELEASE and not lens.runner:
                raise config.ConfigError("Use the provider catalog for API models.")
            if mode == CATALOG and lens.transport in RELEASES_ONLY:
                raise config.ConfigError("Claude and Muse subscriptions update with "
                                         "Gloves Off releases.")
            data[k] = {"binding": _binding(raw, k), "mode": mode, "model": lens.model}
        _write(env, data)


def too_old(model: str, installed: tuple[int, ...] | None) -> str:
    """Why this Claude Code cannot run the model, or "" when it can or nobody knows."""
    needed = CLAUDE_CODE_FOR.get(model)
    if not needed or not installed or installed >= needed:
        return ""
    return (f"{model} needs Claude Code {'.'.join(map(str, needed))} or newer; "
            f"{'.'.join(map(str, installed))} is installed. Update it with: {CLAUDE_UPDATE}")


def claude_models() -> list[str]:
    """The bundled Claude models, plus newer versions named on Anthropic's public page.

    Sends no credential and starts no CLI. The page is untrusted text: it can only add a
    higher version of a line this release already knows.
    """
    url = httpx.URL(CLAUDE_MODELS)
    body = bytearray()
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
        for _ in range(4):
            if url.scheme != "https" or url.host not in (
                "platform.claude.com", "docs.claude.com"
            ):
                raise ValueError("Unexpected redirect")
            with client.stream("GET", url) as response:
                if response.is_redirect:
                    url = url.join(response.headers["location"])
                    continue
                response.raise_for_status()
                for chunk in response.iter_bytes(chunk_size=65536):
                    body.extend(chunk)
                    if len(body) > 4194304:
                        raise ValueError("Model page too large")
                break
        else:
            raise ValueError("Too many redirects")
    names = set(re.findall(r"(?<![\w./-])claude-[a-z]+-\d{1,3}(?:-\d{1,3})?(?![\w-]|\.\d)",
                           body.decode("utf-8", "replace")))
    bundled = RELEASES["claude"]
    lines = {product(known)[:2] for known in bundled}  # type: ignore[index]
    # Without a single known line this is not the page we expect: "nothing new" is unproven.
    if not any(line[:2] in lines for line in map(product, names) if line):
        raise ValueError("No known model on the page")
    newer = {name for name in names for known in bundled
             if name != known and latest(known, [name]) == name}
    return [*bundled, *sorted(newer)]


def cli_catalog(transport: str, executable: str, env: Mapping[str, str]) -> list[str]:
    """List IDs without a review prompt, including before a reviewer has been saved."""
    from glovesoff import agy_isolation, codex_runner, muse_isolation

    if not Path(executable).is_absolute():
        raise config.ConfigError("Model listing requires an absolute CLI path")
    command = [executable]
    if transport == "codex_cli":
        safe = codex_runner.environment(env)
        # The bundled list only changes with the CLI, so it misses newly released models.
        command += codex_runner.REFRESH
    elif transport == "agy_cli":
        safe = agy_isolation.environment(env)
        command += ["models"]
    elif transport == "muse_cli":
        safe = muse_isolation.environment(env)
        command += ["exec", "--provider", "meta", "--list-models"]
    elif transport == "grok_cli":
        safe = {k: env[k] for k in ("HOME", "TMPDIR", "USER", "LANG") if k in env}
        command += ["models"]
    else:
        raise config.ConfigError("This CLI has no supported model listing.")
    # Keep tool output outside the empty workspace. Muse explicitly requires this.
    with tempfile.TemporaryDirectory(prefix="glovesoff-models-") as folder:
        cwd, temp = Path(folder) / "empty", Path(folder) / "temp"
        cwd.mkdir(mode=0o700)
        temp.mkdir(mode=0o700)
        safe = {**safe, "TMPDIR": str(temp)}
        result = subprocess.run(command, input="", cwd=str(cwd), capture_output=True,
                                env=safe, text=True, errors="replace", check=True, timeout=35)
    if len(result.stdout) > 4194304:
        raise ValueError
    if transport == "codex_cli":
        return [m["slug"] for m in json.loads(result.stdout)["models"]
                if m.get("visibility") == "list" and isinstance(m.get("slug"), str)]
    prefix = {"agy_cli": "gemini", "muse_cli": "muse", "grok_cli": "grok"}[transport]
    # Some CLI versions decorate rows or write the table to stderr.
    ids = []
    for stream in (result.stdout, getattr(result, "stderr", "")):
        if len(stream) > 4194304:
            continue
        plain = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", stream)
        ids = re.findall(rf"(?m)^[ \t│|]*(?:[-*•][ \t]+)?({prefix}-[a-zA-Z0-9_.-]+)"
                         r"(?=[ \t\r│|]|$)", plain)
        if ids:
            break
    return list(dict.fromkeys(ids))


def refresh(env: Mapping[str, str], lenses: tuple[Lens, ...], endpoints: Mapping[str, Endpoint],
            expected: Policy) -> None:
    """After local approval only. Never change the identity of the current request."""
    from glovesoff import accounts, permissions

    changed = {}
    for lens in lenses:
        k = key(lens)
        if expected.get(k, {}).get("mode") != CATALOG or k in changed:
            continue
        try:
            ids = (accounts.catalog(endpoints[lens.endpoint]) if lens.route
                   else cli_catalog(lens.transport, lens.executable, env))
            chosen = latest(lens.model, ids)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError,
                AttributeError, RecursionError) as exc:
            raise config.ConfigError("Catalog unavailable. Retry or pin in setup.") from exc
        if chosen not in ids:
            raise config.ConfigError(
                f"{lens.name} unavailable in catalog. Choose a version in gloves-off setup."
            )
        if chosen != lens.model:
            changed[k] = chosen
    if changed:
        with permissions.locked():
            current = active(config.load_file(config.global_path(env)), env)
            if expected != current:
                raise config.ConfigError("Model preferences changed. Retry.")
            for k, value in changed.items():
                current[k]["model"] = value
            _write(env, current)
        raise config.ConfigError(
            "Model updated to " + ", ".join(changed.values())
            + ". No review sent. Preview and approve the new version."
        )
