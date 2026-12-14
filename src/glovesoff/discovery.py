"""Local provider discovery and explicit, source-free model listings for setup."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from glovesoff import config, model_updates, registry

TOOLS = (*config.ADAPTERS, "grok")


def detected() -> dict[str, str]:
    """Do not execute candidates or search '.' supplied by a checkout."""
    paths = [p for p in os.get_exec_path() if Path(p).is_absolute()
             and Path(p).resolve() != Path.cwd().resolve()]
    paths.append(str(Path.home() / ".local/bin"))
    found = {}
    for provider in TOOLS:
        search = paths
        if provider == "grok":
            search = [*paths, str(Path.home() / ".grok/bin")]
        if exe := shutil.which(provider, path=os.pathsep.join(search)):
            found[provider] = exe
    return found


def reviewer_name(provider: str, settings: Mapping[str, Any]) -> str:
    used = set(registry.default_lenses()) | {registry.DEFAULT_ENDPOINT_NAME}
    for table in ("lenses", "runners", "models", "endpoints", "reviewer_selection"):
        used.update(settings.get(table, {}))
    used.update(settings.get("disabled_lenses", ()))
    name = provider + "_review"
    if name not in used:
        return name
    return next(f"{provider}_{n}" for n in range(2, len(used) + 3)
                if f"{provider}_{n}" not in used)


@dataclass(frozen=True)
class Listing:
    """Models to offer. Both fields are set when a check failed but a built-in list exists."""

    models: tuple[str, ...] = ()
    error: str = ""


def _claude() -> Listing:
    """Look for new models without starting Claude Code. See `model_updates.RELEASES_ONLY`."""
    try:
        return Listing(tuple(model_updates.claude_models()))
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, config.ConfigError):
        return Listing(model_updates.RELEASES["claude"],
                       "Could not check for new Claude models. Showing the built-in list.")


def lookup(provider: str, exe: str) -> Listing:
    if provider == "claude":
        return _claude()
    try:
        ids = model_updates.cli_catalog(provider + "_cli", exe, os.environ)
        models = []
        for model in dict.fromkeys(ids):
            if provider != "grok":
                try:
                    config.check_runner_spec("catalog", {"adapter": provider,
                                             "model": model, "executable": exe})
                except config.ConfigError:
                    continue
            if model not in ("fable", "opus", "sonnet", "haiku"):
                models.append(model)
        if models:
            return Listing(tuple(models))
        return Listing(error=f"No compatible IDs returned by {provider}.")
    except subprocess.TimeoutExpired:
        return Listing(error=f"{provider} timed out. Check connectivity and retry.")
    except subprocess.CalledProcessError as exc:
        # Classify diagnostics without displaying account details or raw provider text.
        diagnostic = str(exc.stderr or "").lower()
        if any(msg in diagnostic for msg in ("unauthorized", "login", "sign in", "logged in")):
            return Listing(error=f"Check sign-in in {provider}, then retry.")
        if "bind: operation not permitted" in diagnostic:
            return Listing(error=f"{provider} needs a local listener. Retry in Terminal.")
        return Listing(error=f"{provider} exited with status {exc.returncode}. Check sign-in.")
    except OSError:
        return Listing(error=f"Could not launch {provider}. Check its installation.")
    except (ValueError, config.ConfigError) as exc:
        if "override" in str(exc).lower():
            return Listing(error=f"{provider} blocked by provider overrides in this shell.")
        if "TMPDIR" in str(exc):
            return Listing(error="Check TMPDIR. Use a private, writable temporary directory.")
        return Listing(error=f"Check the {provider} environment and model listing.")
    except (TypeError, KeyError, AttributeError, RecursionError):
        return Listing(error=f"Unexpected model list from {provider}. Try updating the CLI.")


def scan(tools: dict[str, str]) -> dict[str, Listing]:
    """One broken or missing login must not hide other providers."""
    with ThreadPoolExecutor(max_workers=len(TOOLS)) as pool:
        work = {key: pool.submit(lookup, key, exe) for key, exe in tools.items()}
        return {key: task.result() for key, task in work.items()}
