"""Explicit user operations for account setup. Never load project settings."""

from __future__ import annotations

import getpass
import json
import os
import subprocess
import sys
import tempfile
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from glovesoff import claude_runner, config, installer, keychain, permissions
from glovesoff.transport import Endpoint


def masked() -> str:
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise config.ConfigError("Enter API keys only at a local terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            value = getpass.getpass("API key (hidden, blank cancels)  ")
        except getpass.GetPassWarning:
            raise config.ConfigError("Hidden input unavailable. No key was stored.") from None
    if not value:
        raise config.ConfigError("Cancelled. No key stored.")
    if not 8 <= len(value.encode()) <= 16384 or any(
        ch.isspace() or not ch.isprintable() for ch in value
    ):
        raise config.ConfigError("Use a single token of 8 to 16384 bytes")
    return value


def secure(destination: str) -> None:
    parsed = urlsplit(destination)
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1", "localhost"}
    ):
        raise config.ConfigError("Use HTTPS or a loopback gateway for account operations")


@contextmanager
def changing() -> Iterator[None]:
    # Clear approvals before leaving for a browser, and discard any established
    # while it was open, even if the provider failed or the user cancelled.
    with permissions.locked() as root:
        permissions.rotate(root)
        try:
            yield
        finally:
            permissions.rotate(root)


def _ownership(reference: str) -> Path:
    if not keychain.managed(reference):
        raise config.ConfigError("Use the original application to manage that key")
    root = config.global_path(os.environ).parent / "managed-keys"
    if root.is_symlink():
        raise config.ConfigError("Key ownership directory cannot be a link")
    return root / reference.removeprefix(keychain.PREFIX)


def store(
    path: Path,
    previous: bytes | None,
    settings: dict[str, Any],
    endpoint: Endpoint,
    secret: str,
) -> None:
    """Stage a fresh item. The old item always survives a failed replacement."""
    reference = endpoint.api_key_ref
    marker = _ownership(reference)
    url = config.destination(endpoint)
    secure(url)
    if installer.before(path) != previous or marker.exists():
        raise installer.SetupError("Settings changed. Reopen setup.")
    with changing():
        keychain.perform("add", reference, url, secret)
        try:
            config.atomic_write(marker, url.encode())
            if keychain.perform("read", reference, url) != secret:
                raise config.ConfigError("Could not verify the new key")  # noqa: TRY301
            installer.save(path, previous, settings)
        except BaseException:
            keychain.perform("delete", reference, url)
            marker.unlink(missing_ok=True)
            raise


def unused_keys() -> list[tuple[str, str]]:
    path = config.global_path(os.environ)
    root = path.parent / "managed-keys"
    if root.is_symlink():
        raise config.ConfigError("Key ownership directory cannot be a link")
    used = {e.api_key_ref for e in config.endpoints(config.load_file(path)).values()}
    used.update(
        e.api_key_ref
        for e in config.endpoints(config.user_settings(environ=os.environ, flags={})).values()
    )
    items = []
    for p in sorted(root.glob("*")):
        ref = keychain.PREFIX + p.name
        if (
            keychain.managed(ref)
            and ref not in used
            and not p.is_symlink()
            and p.is_file()
            and p.stat().st_uid == os.getuid()
            and not p.stat().st_mode & 0o077
        ):
            endpoint = Endpoint("owned", p.read_text(), ref)
            items.append((ref, config.destination(endpoint)))
    return items


def forget(reference: str, url: str) -> None:
    if (reference, url) not in unused_keys():
        raise config.ConfigError("Key is in use or not owned by Gloves Off")
    with changing():
        keychain.perform("delete", reference, url)
        _ownership(reference).unlink()


def login(adapter: str, executable: str, *, check: bool) -> bool:
    if adapter not in {"codex", "claude"}:
        raise config.ConfigError("Sign in directly using the provider's own app")
    path = Path(executable)
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise config.ConfigError("Install the provider CLI before signing in")
    # Match the subscription adapters. Never pass a key or run from the project.
    from glovesoff import codex_runner

    try:
        env = (claude_runner if adapter == "claude" else codex_runner).environment(os.environ)
    except ValueError as exc:
        raise config.ConfigError(
            "Remove credential overrides before using a subscription"
        ) from exc
    env["PATH"] = os.defpath
    with tempfile.TemporaryDirectory(prefix="glovesoff-login-") as cwd:
        if check:
            args = ["auth", "status"] if adapter == "claude" else ["login", "status"]
            proc = subprocess.run(
                [str(path), *args],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=20,
                check=False,
            )
            if proc.returncode:
                return False
            if adapter == "codex":
                return b"Logged in using ChatGPT" in proc.stdout + proc.stderr
            try:
                status = json.loads(proc.stdout)
                return bool(status.get("loggedIn") and status.get("authMethod") == "claude.ai")
            except (AttributeError, ValueError):
                return False
        args = ["auth", "login", "--claudeai"] if adapter == "claude" else ["login"]
        with changing():
            return (
                subprocess.run([str(path), *args], cwd=cwd, env=env, check=False).returncode
                == 0
            )


def catalog(endpoint: Endpoint, *, pending_key: str | None = None) -> list[str]:
    """Fetch bounded, untrusted model IDs only after user confirmation."""
    url = config.destination(endpoint)
    secure(url)
    token = pending_key if pending_key is not None else config.api_keys(
        {endpoint.name: endpoint}, {(endpoint.name, "catalog"): endpoint.name}, os.environ
    )[endpoint.name]
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if url.rstrip("/") == "https://api.anthropic.com/v1":
        headers["anthropic-version"] = "2023-06-01"
    try:
        with httpx.stream(
            "GET",
            url.rstrip("/") + "/models",
            headers=headers,
            timeout=10,
            follow_redirects=False,
            trust_env=False,
        ) as r:
            r.raise_for_status()
            data = bytearray()
            for chunk in r.iter_bytes(chunk_size=65536):
                data.extend(chunk)
                if len(data) > 4_194_304:
                    break
            if len(data) <= 4_194_304:
                body = json.loads(data)
                payload = body if isinstance(body, list) else body["data"]
                ids = {
                    item["id"]
                    for item in payload
                    if isinstance(item, dict)
                    and isinstance(item.get("id"), str)
                    and 0 < len(item["id"]) <= 256
                    and item["id"].isascii()
                    and (not token or token not in item["id"])
                    and all(32 < ord(ch) < 127 for ch in item["id"])
                }
                if ids:
                    return sorted(ids)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, UnicodeError):
        pass
    raise config.ConfigError(
        "No usable catalog. Check the endpoint or enter an exact model ID."
    )


def detach(settings: dict[str, Any], name: str) -> None:
    """Disconnect a reviewer without deleting shared accounts or signing out."""
    if name not in settings.get("lenses", {}):
        raise config.ConfigError("Only an operator-defined reviewer can be removed")
    lenses = settings["lenses"]
    old = lenses.pop(name)
    settings.get("reviewer_selection", {}).pop(name, None)
    for host, default in list(settings.get("host_reviewers", {}).items()):
        if default == name:
            del settings["host_reviewers"][host]
    if any(h.get("reviewer") == name for h in settings.get("hosts", {}).values()):
        raise config.ConfigError("Change the custom host default first")
    for key in ("panel", "disabled_lenses"):
        if name in settings.get(key, []):
            settings[key] = [entry for entry in settings[key] if entry != name]
    # Only prune entries created under the same name by setup.
    if old.get("runner") == name and not any(v.get("runner") == name for v in lenses.values()):
        settings.get("runners", {}).pop(name, None)
    if old.get("route") == name and not any(v.get("route") == name for v in lenses.values()):
        settings["models"].pop(name, None)
        if not any(
            v.get("endpoint") == name
            for table in ("lenses", "models")
            for v in settings.get(table, {}).values()
        ):
            settings.get("endpoints", {}).pop(name, None)
