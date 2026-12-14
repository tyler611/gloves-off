"""Setup from chat: what is missing, and one subscription reviewer connected on request.

The agent may look at everything here, but it changes one thing only: it adds a reviewer
whose CLI is already installed and signed in on this machine. It takes no key, URL or path,
runs no sign-in, and never edits or replaces a reviewer the operator already has. The write
is offered only where the agent's own permission prompt asks the user first; elsewhere the
answer is the terminal menu.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from typing import Any

from glovesoff import (
    access,
    accounts,
    config,
    discovery,
    gitsafe,
    hosts,
    installer,
    model_updates,
    panel,
    permissions,
    wiring,
)
from glovesoff.registry import Lens

#: Muse is addition-only, and API reviewers need a key, so both stay in `gloves-off setup`.
PROVIDERS = ("claude", "codex", "agy")
SIGN_IN = {
    "claude": "claude auth login --claudeai",
    "codex": "codex login",
    "agy": "agy",
}
#: Providers whose CLI reports sign-in without contacting a model.
CHECKED = ("claude", "codex")
FAILURES: tuple[type[Exception], ...] = (
    *wiring.REFUSALS, hosts.HostError, installer.SetupError, OSError,
)


def _spec(provider: str, executable: str, model: str) -> dict[str, Any]:
    spec: dict[str, Any] = {"adapter": provider, "executable": executable, "model": model}
    if provider == "codex":
        spec["effort"] = installer.DEFAULT_CODEX_EFFORT
    return spec


def _candidate(provider: str, executable: str, model: str) -> Lens:
    """The reviewer this would become, for its family, platform and warnings."""
    name = provider + "_review"
    config.check_runner_spec(name, _spec(provider, executable, model))
    return panel.catalog({
        "runners": {name: _spec(provider, executable, model)},
        "lenses": {name: {"runner": name}},
    })[name]


def _signed_in(provider: str, executable: str) -> tuple[bool | None, str]:
    """`(answer, why there is none)`. Unknown is never read as signed out."""
    if provider not in CHECKED:
        return None, f"{provider} does not report sign-in; the first review will show it"
    try:
        return accounts.login(provider, executable, check=True), ""
    except (config.ConfigError, OSError, subprocess.SubprocessError) as exc:
        return None, wiring.sanitize_error(f"Could not check {provider} sign-in: {exc}")


def _claude_code(executable: str) -> tuple[int, ...] | None:
    """The installed version, or None when it cannot be told. Reads no sign-in."""
    try:
        with tempfile.TemporaryDirectory(prefix="glovesoff-version-") as cwd:
            result = subprocess.run(
                [executable, "--version"], cwd=cwd, capture_output=True, text=True,
                env={"HOME": str(os.environ.get("HOME", cwd)), "PATH": os.defpath},
                stdin=subprocess.DEVNULL, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.match(r"(\d+)\.(\d+)\.(\d+) \(Claude Code\)", result.stdout)
    return tuple(map(int, found.groups())) if found and not result.returncode else None


def _provider(lens: Lens) -> str:
    return "" if lens.transport == "api" else lens.transport.removesuffix("_cli")


def _connected(settings: dict[str, Any], provider: str) -> list[Lens]:
    return [lens for lens in panel.catalog(settings).values()
            if panel.configured(settings, lens) and _provider(lens) == provider]


def _reviewer(settings: dict[str, Any], lens: Lens) -> dict[str, Any]:
    provider, warning = _provider(lens), access.warning(lens)
    problem = panel.unavailable(lens)
    signed_in, note = None, ""
    if provider and not problem:
        signed_in, note = _signed_in(provider, lens.executable)
    if signed_in is False:
        problem = f"Not signed in. The user runs: {SIGN_IN[provider]}"
    selection = panel.mode(settings, lens)
    row = {
        "id": lens.name, "provider": provider or "api", "model": lens.model,
        "selection": selection, "signed_in": signed_in, "problem": problem,
        "asks_every_review": bool(warning) or selection != "automatic" or not provider,
    }
    if warning or note:
        row["note"] = " · ".join(filter(None, (warning, note)))
    return row


def _available(settings: dict[str, Any], caller: hosts.Host) -> list[dict[str, Any]]:
    """Subscriptions from another family that are not connected yet."""
    tools = discovery.detected()
    rows = []
    for provider in PROVIDERS:
        if _connected(settings, provider):
            continue
        # The path only matters once installed; the family and platform do not depend on it.
        executable = tools.get(provider, "/" + provider)
        lenses = [_candidate(provider, executable, model)
                  for model in model_updates.RELEASES[provider]]
        if lenses[0].family == caller.family:
            continue
        row: dict[str, Any] = {"provider": provider, "installed": provider in tools}
        if provider in tools:
            if problem := panel.unavailable(lenses[0]):
                row["problem"] = problem
            else:
                row["signed_in"], note = _signed_in(provider, executable)
                if note:
                    row["note"] = note
                if row["signed_in"] is False:
                    row["sign_in"] = SIGN_IN[provider]
            # A model with a warning needs Gloves Off's own approval for every review.
            installed = _claude_code(executable) if provider == "claude" else None
            models = [{"model": lens.model, "asks_every_review": bool(access.warning(lens)),
                       "note": access.warning(lens),
                       "problem": model_updates.too_old(lens.model, installed)}
                      for lens in lenses]
            models.sort(key=lambda m: bool(m["note"]))
            if models[0]["problem"]:
                row["update"] = models[0]["problem"]
            row["models"] = [{k: v for k, v in m.items() if v != ""} for m in models]
        rows.append(row)
    return rows


def status(host: str, *, can_connect: bool, project: str | None = None,
           project_problem: str = "") -> dict[str, Any]:
    """Everything between this machine and a first review. Changes nothing, calls no model."""
    settings = config.user_settings(environ=os.environ, flags={})
    caller = hosts.get(settings, host)
    git_problem = gitsafe._version_problem(os.environ.get("PATH", os.defpath))
    # An old Git is also why no project was found, so name the cause once.
    if git_problem:
        project_problem = ""
    reviewers = ([_reviewer(settings, lens)
                  for lens in panel.choices_for(settings, settings, host, ()).primary]
                 if panel.set_up(settings) else [])
    available = _available(settings, caller)
    usable = [row for row in reviewers if not row["problem"]]

    steps = []
    if git_problem:
        steps.append(git_problem + " Then restart this coding agent.")
    if not usable:
        connectable = [r for r in available if r["installed"] and not r.get("problem")
                       and r["signed_in"] is not False]
        signed_out = [r for r in available if "sign_in" in r]
        if any("Not signed in" in r["problem"] for r in reviewers):
            steps.append("Sign in to a connected reviewer.")
        elif connectable and can_connect:
            steps.append(" ".join([
                "Ask the user which reviewer and model to connect, then call "
                "glovesoff_connect_reviewer.",
                *(f"Optional first: {r['update']}." for r in connectable if "update" in r)]))
        elif connectable:
            steps.append("The user connects a reviewer in a terminal: "
                         + permissions.command("setup"))
        elif signed_out:
            steps.append("Sign in to a reviewer: "
                         + " or ".join(r["sign_in"] for r in signed_out))
        elif reviewers:
            steps.append("Fix the problem shown for a connected reviewer.")
        else:
            steps.append("Install and sign in to a coding agent from another model family: "
                         + ", ".join(r["provider"] for r in available
                                     if not r["installed"]) + ".")
    if project_problem:
        steps.append(project_problem)
    return {
        "ready": not steps, "steps": steps, "host": host,
        "git": git_problem or "ok",
        **({"project": project} if project else {}),
        "reviewers": reviewers, "available": available,
        "can_connect_here": can_connect,
        "terminal_setup": permissions.command("setup"),
    }


def connect(host: str, provider: str, model: str) -> dict[str, Any]:
    """Save one installed, signed-in subscription as an Automatic reviewer."""
    if provider not in PROVIDERS:
        raise config.ConfigError(
            f"Choose {', '.join(PROVIDERS)}. Connect API and Muse reviewers in a terminal: "
            + permissions.command("setup"))
    if not model:
        raise config.ConfigError("Name the exact model the user chose")
    executable = discovery.detected().get(provider)
    if not executable:
        raise config.ConfigError(f"The {provider} CLI is not installed or not on PATH. "
                                 "Install it, then restart this coding agent.")
    candidate = _candidate(provider, executable, model)
    if problem := panel.unavailable(candidate):
        raise config.ConfigError(f"{provider} reviewer {problem}")
    signed_in, note = _signed_in(provider, executable)
    if signed_in is False:
        raise config.ConfigError(
            f"Not signed in to {provider}. The user runs: {SIGN_IN[provider]}")
    if provider == "claude":
        if problem := model_updates.too_old(model, _claude_code(executable)):
            raise config.ConfigError(problem)
        # The bundled models need no lookup. `gloves-off setup` can check for newer ones.
        listing = discovery.Listing(model_updates.RELEASES[provider])
    else:
        # The same listing setup shows. It sends no prompt and uses no quota.
        listing = discovery.lookup(provider, executable)
    if listing.models and model not in listing.models:
        raise config.ConfigError(f"{provider} does not offer {model} here. It lists "
                                 + ", ".join(listing.models))
    if listing.error and provider not in CHECKED:
        # The listing is the only sign-in evidence this CLI gives.
        raise config.ConfigError(f"{listing.error} The user signs in with: {SIGN_IN[provider]}")

    path = config.global_path(os.environ)
    with permissions.locked():
        previous = installer.before(path)
        settings = config.load_file(path) if previous is not None else {}
        if existing := _connected(settings, provider):
            raise config.ConfigError(
                f"{provider} is already connected as {existing[0].name} "
                f"({existing[0].model}). Change it in a terminal: "
                + permissions.command("setup"))
        name = discovery.reviewer_name(provider, settings)
        spec = _spec(provider, executable, model)
        settings.setdefault("runners", {})[name] = spec
        settings.setdefault("lenses", {})[name] = {"runner": name}
        settings.setdefault("panel", [name])
        # Keep a default the operator can use. Replace only one that names nothing.
        default = hosts.get(settings, host).reviewer
        known = panel.catalog(settings)
        if default not in known or not panel.configured(settings, known[default]):
            settings.setdefault("host_reviewers", {})[host] = name
        # Refuses a reviewer the operator's own exclusions would never let run, including
        # exclusions exported to this process. Only the file's own settings are saved.
        effective = {**settings, **config.env_overrides(os.environ)}
        panel.select(effective, effective, host, (), name, None, (), automatic=True)
        installer.save(path, previous, settings)

    notes = [note] if note else []
    if listing.error:
        notes.append(f"Model not checked, so it stays pinned. {listing.error}")
    elif provider in CHECKED and model_updates.product(model):
        # Follow newer versions of the same line.
        policy = (model_updates.RELEASE if candidate.transport in model_updates.RELEASES_ONLY
                  else model_updates.CATALOG)
        try:
            model_updates.save(name, policy, installer.before(path), expected=spec)
        except (config.ConfigError, OSError) as exc:
            notes.append(wiring.sanitize_error(f"Model updates stay off: {exc}"))
    if warning := access.warning(candidate):
        notes.append(
            f"{warning}. Gloves Off asks for approval on every review with this model.")
    return {"connected": name, "provider": provider, "model": model,
            "selection": "automatic", "saved_in": str(path), "notes": notes}
