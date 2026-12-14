"""Interactive setup uses the same operator settings and dispatch paths as the CLI."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import typer

from glovesoff import (
    access,
    accounts,
    chat_review,
    check_history,
    config,
    desktop,
    discovery,
    hosts,
    http,
    installer,
    integrations,
    keychain,
    menu,
    model_updates,
    onboarding,
    panel,
    permissions,
    pi_engine,
    plan_action,
    plugins,
    private,
    providers,
    registry,
    software,
    web,
    wiring,
)
from glovesoff.menu import Choice, choose, clean
from glovesoff.transport import Endpoint

ERRORS: tuple[type[Exception], ...] = (*onboarding.FAILURES, ValueError, RuntimeError)
GUIDED_ERRORS: tuple[type[BaseException], ...] = (*ERRORS, SystemExit)
RESET = "This resets all Gloves Off approvals, pending requests and last-check indicators."
PROVIDERS: dict[str, str] = {
    "claude": "Claude Code",
    "codex": "Codex",
    "agy": "agy (Gemini)",
    "muse": "Muse",
    "grok": "Grok CLI · host only",
    "xai": "Grok · xAI API",
    "openai": "OpenAI API",
    "anthropic": "Anthropic API",
    "deepseek": "DeepSeek API",
    "mistral": "Mistral API",
    "together": "Together AI",
    "openrouter": "OpenRouter",
    "litellm": "LiteLLM",
    "gemini": "Gemini API",
    "generic": "Custom OpenAI-compatible API",
}
ADD_REVIEWER: Choice = ("+", "Add a reviewer", "New provider or model · starts on Ask first")


READINESS: Choice = ("readiness", "Reviewer readiness", "Host eligibility and test history")
TEST_REVIEWERS: Choice = ("check", "Test reviewers", "Select accounts and preview usage")
SCAN: Choice = ("scan", "Load all CLI models", "Check for new models · no code sent")


def _settings() -> dict[str, Any]:
    return config.user_settings(environ=os.environ, flags={})


def _configured() -> list[dict[str, Any]]:
    settings = _settings()
    return [
        r
        for r in onboarding.rows(settings)
        if r["id"] in settings.get("lenses", {}) or r["id"] in settings.get("panel", [])
    ]


def recommendation(rows: list[dict[str, Any]], detected: list[str]) -> str:
    ready = [r for r in rows if r["status"] == "configured"]
    if any(r["defaults"] and r["billing"] == "subscription" for r in ready):
        return "Review defaults configured · access unchecked"
    if ready and all(r["billing"] != "subscription" for r in ready):
        return "API reviewers · confirm one run at a time"
    if ready:
        return "Select an independent reviewer for each host"
    if {"claude", "codex"} <= set(detected):
        return "Set up Codex and Claude Code · sign-in unchecked"
    if detected:
        return "Connect a different model family or select an API"
    return "Try the offline demo or connect a provider"


def _row(r: dict[str, Any]) -> Choice:
    status = r["status"]
    return (
        r["id"],
        f"{r['id']}  ·  {r['model']}",
        f"{panel.MODES[r['selection']]}  ·  {r['billing']}  ·  {r['engine']}  ·  {status}",
    )


def _select(title: str) -> str:
    return choose(title, [_row(r) for r in _configured()], "Access is unchecked until tested.")


def _field(label: str, default: str | None = None, *, hidden: bool = False) -> str:
    with menu.input_panel(f"{label}  ·  Enter to continue  ·  /back to cancel",
                          heading="Setup"):
        answer: str = typer.prompt(
            label, default=clean(default) if default else default, hide_input=hidden
        )
        if answer == "/back":
            raise typer.Abort()
        return answer


def _connect() -> None:
    while True:
        try:
            if _connect_form():
                return
        except typer.Abort:
            continue


def _tools_summary() -> str:
    names = {"claude": "Claude", "codex": "Codex", "agy": "agy", "muse": "Muse",
             "grok": "Grok (host)"}
    tools = discovery.detected()
    return "Found  ·  " + (", ".join(names[k] for k in tools) or "No local CLIs")


def _scan() -> None:
    tools = discovery.detected()
    if not tools:
        menu.message("No CLIs found", "Use Add a reviewer to configure an API.")
        return
    menu.progress("Listing models from " + ", ".join(tools) + "…")
    results = discovery.scan(tools)
    while True:
        options = []
        for key, result in results.items():
            count = f"{len(result.models)} models" if result.models else "Retry"
            detail = result.error or ("Catalog only · xAI API billed separately"
                                      if key == "grok" else "Choose a model to add a reviewer")
            options.append((key, f"{PROVIDERS[key]}  ·  {count}", detail))
        provider = choose("Available models", options, "Choose a provider to see its models.",
                          summary=["Access unchecked. No review has run."])
        if not provider:
            return
        if results[provider].error and not results[provider].models:
            menu.progress(f"Retrying {provider}…")
            results[provider] = discovery.lookup(provider, tools[provider])
            continue
        if _add_cli(provider, tools[provider], results[provider]):
            return


def _connect_form() -> bool:
    """True once a reviewer is saved or the page is closed. False shows the page again."""
    tools = discovery.detected()
    opts: list[Choice] = []
    for key, label in PROVIDERS.items():
        if key in discovery.TOOLS:
            status = "CLI found" if key in tools else "CLI required"
            detail = "List subscription models" if key != "grok" else "View Grok CLI models"
            opts.append((key, f"{label}  ·  {status}", detail))
        else:
            ref = providers.connections()[key][1]
            found = ref.startswith("env:") and os.environ.get(ref[4:])
            opts.append((key, label + ("  ·  key detected" if found else ""),
                         "API · metered separately"))
    provider = choose(
        "Add a reviewer", opts, "Select a CLI to fetch models. No code sent.",
        summary=["Gloves Off assigns a local name for each reviewer.",
                 "API access is separate."],
    )
    if not provider:
        return True
    if provider in tools:
        return _add_cli(provider, tools[provider])
    if provider in discovery.TOOLS:
        menu.message("CLI required", f"Install {provider} on PATH, then add this reviewer.")
        return False
    return _add_api(provider)


def _confirm_reviewer(text: str) -> bool:
    return menu.message("Review account", "Local name assigned by Gloves Off\n" + text,
                        accept="Save reviewer", back="Cancel")


def _add_cli(provider: str, exe: str, listing: discovery.Listing | None = None) -> bool:
    if listing is None:
        menu.progress(f"Fetching {PROVIDERS[provider]} models…")
        listing = discovery.lookup(provider, exe)
    if provider == "grok":
        message = ("Grok CLI can call Gloves Off. For a reviewer choose xAI API "
                   "(separate billing)."
                   + "\n" + (listing.error or "\n".join(listing.models)))
        menu.message("Grok CLI · host only", message)
        return False
    name = discovery.reviewer_name(provider, _settings())
    model = _listed_model(provider, exe, listing, name)
    if model and onboarding.connect(provider, name, model, "", "", "", exe,
                                     confirm=_confirm_reviewer):
        _saved(name, model, "Ask first · access unchecked.")
        return True
    return False


def _listed_model(provider: str, exe: str, listing: discovery.Listing, name: str = "") -> str:
    from glovesoff import agy_isolation, muse_isolation

    measured = {"agy": agy_isolation.MEASURED_MODEL, "muse": muse_isolation.MEASURED_MODEL}
    while True:
        ids = list(listing.models)
        if provider == "claude":
            ids.sort(key=lambda m: not m.startswith("claude-fable-"))
        options = []
        for model in ids:
            detail = "Listed by CLI · review access unchecked"
            if provider == "claude":
                detail = ("Built into Gloves Off · review access unchecked"
                          if model in model_updates.RELEASES["claude"]
                          else "New since this Gloves Off release · may need: "
                          + model_updates.CLAUDE_UPDATE)
            if provider in measured and model != measured[provider]:
                detail = "Unmeasured model · one-time approval per review"
            if model.startswith("claude-fable-"):
                detail = "Usage credits may apply" + (
                    "" if model in model_updates.RELEASES["claude"]
                    else " · new since this Gloves Off release")
            options.append((model, model_updates.label(model), detail))
        options.extend([
            ("@retry", "Retry" if listing.error else "Refresh models",
             "Read Anthropic's public model page" if provider == "claude"
             else "Refresh from CLI"),
            ("+", "Custom model", "Enter an exact model ID"),
        ])
        if listing.error and not listing.models and provider != "agy":
            options.append(("@offline", "Use bundled models", "Availability unchecked"))
        lines = [f"Local name  ·  {name} (automatic)"] if name else ["Review access unchecked"]
        if listing.error and provider == "agy":
            lines.append("Check agy models in Terminal or enter an exact ID.")
        if provider == "claude" and not listing.error:
            new = [model_updates.label(m) for m in ids
                   if m not in model_updates.RELEASES["claude"]]
            lines.append("New models  ·  " + ", ".join(new) if new
                         else "No newer models than this Gloves Off release has.")
        action = choose(PROVIDERS[provider] + " models", options,
                        listing.error or "Select a model to continue.", summary=lines)
        if action == "@retry":
            menu.progress(f"Fetching {PROVIDERS[provider]} models…")
            listing = discovery.lookup(provider, exe)
        elif action == "@offline":
            return _model_choices(provider, executable=exe, offline=True)
        elif action == "+":
            return _custom_model("")
        else:
            return action


def _add_api(provider: str) -> bool:
    name = discovery.reviewer_name(provider, _settings())
    base, ref = providers.connections()[provider]
    url = base or _field("API base URL")
    accounts.secure(config.destination(Endpoint("new", url, "none")))
    methods: list[Choice] = []
    if ref:
        methods.append(("preset", "Use existing reference", ref))
    if sys.platform == "darwin":
        methods.append(("managed", "Enter API key", "Hidden · Keychain only after saving"))
    methods.append(("other", "Use another reference", "Environment, file, Keychain or none"))
    while True:
        method = choose("Credential", methods, clean(url), summary=[f"Local name  ·  {name}"])
        if not method:
            return False
        key_ref = ref
        if method == "managed":
            key_ref = keychain.fresh()
        elif method == "other":
            key_ref = _field("Reference only (env:NAME, file:/path, keychain:service or none)",
                             hidden=True)
            config._check_key_ref("credential", key_ref)
        endpoint = Endpoint(name, url, key_ref)
        pending = None
        model = ""
        while True:
            method_id = choose("Choose model", [
                ("list", "Fetch available models",
                 "Send credential to this endpoint · no code"),
                ("manual", "Enter a model ID", "Skip the catalog request"),
            ], "API · metered separately",
                summary=[url, "Fetch uses this credential. No review."])
            if not method_id:
                break
            if method_id == "manual":
                model = _custom_model("")
                if model:
                    break
                continue
            if method == "managed" and pending is None:
                with menu.input_panel("API key for this catalog · hidden · blank cancels"):
                    pending = accounts.masked()
            menu.progress(f"Fetching models from {url}…")
            try:
                ids = accounts.catalog(endpoint, pending_key=pending)
            except config.ConfigError:
                menu.message("Catalog unavailable", "Check credentials or enter a model ID.")
                continue
            model = _api_model(ids, url)
            if model:
                break
        if model:
            break
    upstream = ""
    if provider in ("litellm", "generic", "openrouter"):
        upstream = _field("Upstream model if using an alias", "")
    if onboarding.connect(
        provider, name, model, url, key_ref, upstream, "", managed=method == "managed",
        confirm=_confirm_reviewer, pending_key=pending,
    ):
        _saved(name, model, "Ask first · metered usage requires confirmation.")
        return True
    return False


def _api_model(ids: list[str], url: str) -> str:
    matches = ids
    while True:
        opts = [(str(index), model, "Review compatibility unchecked")
                for index, model in enumerate(matches)]
        if len(ids) > 12:
            opts.insert(0, ("filter", "Search by name", "Leave blank to see all models"))
        choice = choose("API models", opts, url, summary=[f"{len(matches)} matching models"])
        if choice != "filter":
            return matches[int(choice)] if choice else ""
        query = _field("Filter by model name", "").casefold()
        matches = [model for model in ids if query in model.casefold()]


def _saved(name: str, model: str, note: str) -> None:
    path = config.global_path(os.environ)
    before = installer.before(path)
    lens = panel.catalog(_settings())[name]
    action = choose(
        "Reviewer saved",
        [("done", "Keep Ask first", "Use only on a named request"),
         ("automatic", "Enable Automatic", "Let your agent choose for reviews and councils"),
         ("updates", "Model updates", "Follow a model line · keep Ask first")],
        f"{name}  ·  {model}", summary=[note, access.warning(lens),
                                       "Source and billing permissions still apply."],
    )
    if action == "automatic":
        _confirm_selection(path, before, name, "automatic")
    elif action == "updates":
        _manage_updates(name)


def _reviewer(id_: str) -> dict[str, Any]:
    return next(row for row in onboarding.rows(_settings()) if row["id"] == id_)


def _model(name: str, *, discover: bool = False) -> None:
    path = config.global_path(os.environ)
    before = installer.before(path)
    settings = config.load_file(path)
    lens = panel.catalog(settings)[name]
    if lens.runner:
        table, key = "runners", lens.runner
    elif lens.route:
        table, key = "models", lens.route
    else:
        table, key = "lenses", name
    if key not in settings.get(table, {}):
        raise config.ConfigError("Connect a named reviewer before editing a built-in model")
    spec = settings[table][key]
    peers = [
        peer.name
        for peer in panel.catalog(settings).values()
        if peer.name != name
        and (
            (lens.route and peer.route == lens.route)
            or (lens.runner and lens.runner == peer.runner)
        )
    ]
    if peers:
        raise config.ConfigError("This model is shared. Add a separate named reviewer first.")
    if discover:
        endpoint = config.endpoints(settings)[lens.endpoint]
        destination = config.destination(endpoint)
        if not menu.message("Browse provider models",
                            f"List models from {destination} using this account.\n"
                            "Contacts the provider now. No source sent.",
                            accept="Fetch models", back="Cancel"):
            return
        menu.progress(f"Fetching models from {clean(destination)}…")
        model = _api_model(accounts.catalog(endpoint), destination)
        if not model:
            return
    elif lens.runner:
        model = _model_choices(
            lens.transport.removesuffix("_cli"), panel.catalog(_settings())[name].model,
            executable=lens.executable,
        )
        if not model:
            return
    else:
        current = panel.catalog(_settings())[name].model
        model = _field("Exact model ID", current)
    spec["model"] = model
    if lens.route and (lens.upstream_model or lens.profile == "litellm"):
        upstream = _field("Upstream ID if aliased",
                          lens.upstream_model if model == lens.model else "")
        if upstream:
            spec["upstream_model"] = upstream
        else:
            spec.pop("upstream_model", None)
    if lens.transport in ("codex_cli", "muse_cli") or lens.route:
        target = spec.setdefault("options", {}) if lens.route else spec
        field = "reasoning_effort" if lens.route else "effort"
        effort = _field("Reasoning effort, or default for no override",
                        target.get(field, "default"))
        if effort == "default":
            target.pop(field, None)
        else:
            target[field] = effort
    config._validate(settings, path)
    selected = panel.dispatch_plan({**settings, "panel": [name]})
    config.model_route(settings, selected.lenses)
    for host, client in hosts.registry(settings).items():
        if client.reviewer == name and lens.runner:
            panel.select(settings, settings, host, (), None, None, ())
    row = next(r for r in onboarding.rows(settings) if r["id"] == name)
    if menu.message("Save this model for this reviewer?", onboarding.display(row),
                    accept="Save model", back="Cancel"):
        installer.save(path, before, settings)
        menu.message("Model saved", "Access unchecked.")


def _replace(name: str) -> None:
    path = config.global_path(os.environ)
    previous = installer.before(path)
    settings = config.load_file(path)
    lens = panel.catalog(settings)[name]
    if lens.endpoint not in settings.get("endpoints", {}):
        raise config.ConfigError("Connect a named API endpoint first")
    if any(
        peer.name != name and peer.transport == "api" and peer.endpoint == lens.endpoint
        for peer in panel.catalog(settings).values()
    ):
        raise config.ConfigError(
            "Shared endpoint. Connect a separate reviewer to change one key."
        )
    spec = settings["endpoints"][lens.endpoint]
    item = config.endpoints(settings)[lens.endpoint]
    if not menu.message(
        "Replace API key",
        f"{name}  ·  {config.destination(item)}  ·  metered or unknown\n{RESET}\n"
        "Keep the old item and store a new key.",
        accept="Enter new key", back="Cancel",
    ):
        return
    accounts.secure(item.url)
    spec["api_key_ref"] = keychain.fresh()
    with menu.input_panel("New API key · hidden · blank cancels", heading=name):
        key = accounts.masked()
    accounts.store(path, previous, settings, config.endpoints(settings)[lens.endpoint], key)
    menu.message("New key saved", "Manage unused keys separately under Providers.")


def _login(adapter: str, exe: str, *, check: bool) -> None:
    title = "Check sign-in" if check else "Provider sign-in"
    text = f"Provider program  {exe}" + ("" if check else f"\n{RESET}")
    if not menu.message(title, text, accept=title if check else "Open sign-in", back="Cancel"):
        return
    if check:
        menu.progress("Checking sign-in…")
        ok = accounts.login(adapter, exe, check=True)
    else:
        # The provider's own program prompts here and may open a browser.
        with menu.suspended():
            ok = accounts.login(adapter, exe, check=False)
    menu.message(
        title,
        ("Subscription sign-in detected." if check else "Login command completed.")
        + " Model access unchecked." if ok
        else "Sign-in unconfirmed. Use the provider CLI.",
    )


def _manage(name: str) -> None:
    while _manage_page(name):
        pass


def _manage_page(name: str) -> bool:
    """False leaves the page, by going back or because the reviewer was removed."""
    row = _reviewer(name)
    lens = panel.catalog(_settings())[name]
    items: list[Choice] = [
        ("model", "Change model", "Exact ID and supported reasoning preferences")
    ]
    if lens.transport == "api":
        items.append(
            ("catalog", "Browse provider models", "Contacts the provider after confirmation")
        )
        if sys.platform == "darwin":
            items.append(
                ("replace", "Replace API key", "New Keychain item · old item preserved")
            )
    elif row["provider"] in ("codex", "claude"):
        items.extend(
            [
                ("status", "Check sign-in", "No model usage"),
                ("login", "Sign in or reconnect", "Use the provider's CLI"),
            ]
        )
    else:
        items.append(
            (
                "outside",
                "Sign in with the provider",
                "Use the provider CLI in a separate terminal",
            )
        )
    items.extend(
        [
            ("test", "Test reviewer", "Synthetic code · requires confirmation"),
            ("remove", "Disconnect reviewer", "Keep the provider session and all keys"),
        ]
    )
    if model_updates.key(lens):
        items.insert(1, ("updates", "Model updates", "Follow a product line or pin"))
    action = choose(name, items, onboarding.display(row))
    if not action:
        return False
    try:
        if action == "updates":
            _manage_updates(name)
        elif action in ("model", "catalog"):
            _model(name, discover=action == "catalog")
        elif action == "replace":
            _replace(name)
        elif action in ("login", "status"):
            _login(row["provider"], lens.executable, check=action == "status")
        elif action == "outside":
            if menu.message("Prepare for an external sign-in?", RESET,
                            accept="Reset approvals", back="Cancel"):
                permissions.reset()
                menu.message("Ready for sign-in", "Complete sign-in yourself in the "
                             "provider's terminal. Recheck access.")
        elif action == "remove":
            return not _disconnect(name)
        elif action == "test":
            _test(name)
    except typer.Abort:
        pass
    return True


def _disconnect(name: str) -> bool:
    path = config.global_path(os.environ)
    previous = installer.before(path)
    settings = config.load_file(path)
    accounts.detach(settings, name)
    if not menu.message(
        f"Disconnect {name}?",
        f"{RESET}\nThis removes the reviewer from saved panels and defaults.",
        accept="Disconnect", back="Cancel",
    ):
        return False
    with accounts.changing():
        installer.save(path, previous, settings)
    menu.message("Disconnected", "Provider login and keys were kept.")
    return True


def _providers() -> None:
    while True:
        opts: list[Choice] = [ADD_REVIEWER]
        opts.extend(_row(r) for r in _configured())
        if sys.platform == "darwin":
            opts.append(("-", "Unused Keychain items", "Remove an unreferenced Gloves Off key"))
        name = choose("Providers & accounts", opts,
                      "Choose an account to edit, sign in or test.")
        if not name:
            return
        if name == "+":
            _connect()
        elif name == "-":
            unused = accounts.unused_keys()
            ref = choose(
                "Unused keys",
                [(r, u, "Key ending " + r[-6:]) for r, u in unused],
                "Deletion can break older configuration backups.",
            )
            if ref and menu.message("Permanently delete this unused item?", RESET,
                                    accept="Delete key", back="Cancel"):
                accounts.forget(ref, dict(unused)[ref])
                menu.message("Unused key removed", "Saved reviewers are unchanged.")
        else:
            _manage(name)


def _test(name: str) -> None:
    engine = choose(
        "Synthetic review",
        [("pi", "Stock Pi", "Require Pi"), ("native", "Native", "Require Native")],
        "Uses quota or API credit after confirmation. Sends synthetic code only.",
    )
    if engine:
        _test_selected([panel.catalog(_settings())[name]], engine)


def _defaults() -> None:
    while True:
        settings = _settings()
        selected = choose(
            "Review defaults",
            [
                (k, k, v.reviewer)
                for k, v in hosts.registry(settings).items()
                if k in integrations.HOSTS or shutil.which(v.executable)
            ],
            "Choose the agent asking for a review.",
        )
        if not selected:
            return
        rows = []
        for row in _configured():
            try:
                panel.select(settings, settings, selected, (), None, row["id"], ())
            except wiring.REFUSALS:
                continue
            if row["status"] == "configured" and row["billing"] == "subscription":
                rows.append(_row(row))
        if not rows:
            menu.message("No independent subscription",
                         "Connect one first. For API accounts use Try a review.")
            continue
        reviewer = choose("Default for " + selected, rows, "Independent subscriptions only.")
        if reviewer and menu.message("Review defaults", f"{selected}  →  {reviewer}",
                                     accept="Save default", back="Cancel"):
            onboarding.save_default(selected, reviewer)


def _project_folder() -> Path:
    with menu.input_panel("Full Git project path · /back to cancel", heading="Select project"):
        raw = typer.prompt("Project folder", type=str)
        if raw == "/back":
            raise typer.Abort()
        folder = Path(raw).expanduser()
        if (
            not folder.is_absolute()
            or folder != folder.resolve()
            or not (folder / ".git").exists()
        ):
            raise config.ConfigError("Enter the full path to the Git project root.")
        return folder


def _desktop() -> None:
    title = "Claude Desktop · Chat and local Cowork"
    if sys.platform != "darwin":
        menu.message(title, "This setup option requires macOS.")
        return
    while True:
        before = desktop.inspect()
        current = before.entry
        if current:
            action = choose(
                title,
                [
                    (
                        "test",
                        "Test connection",
                        "Local handshake and simulated review · no usage",
                    ),
                    (
                        "check",
                        "Test Chat and Cowork",
                        "Ask each client to list connected projects",
                    ),
                    ("remove", "Disconnect", "Remove this registration only"),
                ],
                "Saved on this Mac · " + software.current(),
                summary=[
                    "Projects   " + ", ".join(p.name for p in desktop.roots(current)),
                    "Server check   " + desktop.status(current, "handshake"),
                    "Client checks (self-reported)   Chat "
                    + desktop.status(current, "chat")
                    + " · Cowork "
                    + desktop.status(current, "cowork"),
                ],
            )
            if not action:
                return
            if action == "test":
                menu.progress("Starting Gloves Off with the saved program and a minimal PATH…")
                try:
                    asyncio.run(desktop.handshake(current))
                except Exception:
                    menu.message(
                        "Connection failed",
                        "Check the saved program, MCP extra and "
                        "project paths. Reconnect if they changed. No review sent.",
                    )
                    continue
                result = asyncio.run(onboarding.simulate())
                menu.message(
                    "Server connected",
                    "Local handshake passed. Test each client separately.\n"
                    "Offline example with a simulated reviewer\n" + result,
                )
                continue
            if action == "check":
                menu.message(
                    "Test each desktop client",
                    "Quit and reopen Claude Desktop. In a new Chat, ask it to call "
                    "glovesoff_projects with client set to chat. Repeat in local Cowork with "
                    "client set to cowork. Check the names. No reviewer is called.\n"
                    "Each tool call records its self-reported client and time here. "
                    "Cloud sessions cannot use this Mac connection.",
                )
                continue
            proposed = None
            shown = current
            verb = "Disconnect"
        else:
            action = choose(
                title,
                [("connect", "Choose projects", "No folders selected")],
                "Local sessions only · separate from Claude Code",
                summary=["Only the Git projects you select will be available."],
            )
            if not action:
                return
            projects: list[Path] = []
            while True:
                projects.append(_project_folder())
                proposed = desktop.registration(projects)
                action = choose(
                    "Selected Git projects",
                    [
                        ("done", "Preview connection", "Nothing saved yet"),
                        ("add", "Add another project", "Select a Git root"),
                    ],
                    "Nested repositories need their own selection.",
                    summary=[str(p) for p in desktop.roots(proposed)],
                )
                if not action:
                    return
                if action == "done":
                    break
            shown = proposed
            verb = "Connect"
        import platform

        lines = [
            f"{platform.node()} · {software.current()}",
            str(before.file),
            f"{shown['command']} mcp --host claude",
            "Exact Git projects",
            *[str(p) for p in desktop.roots(shown)],
            "Only this local connection changes. Project permissions are separate.",
            "Claude can list these names and request reviews. Reviews can send eligible "
            "source to configured reviewers and consume quota under your approval rules.",
        ]
        if not menu.message(
            verb + " Claude Desktop", "\n".join(lines), accept=verb, back="Cancel"
        ):
            return
        backup = desktop.save(before, proposed)
        note = f"\nPrivate backup   {backup}" if backup else ""
        menu.message(
            "Connection saved" if proposed else "Disconnected",
            "Quit and reopen Claude Desktop." + note,
        )
        if not proposed:
            return


def _skill_copy(host: str) -> tuple[Path, str]:
    """Setup's own skill copy for an agent, which the plugin replaces."""
    target = Path.home() / hosts.registry(_settings())[host].skill_dir / "gloves-off"
    return target, installer.skill_status(target, config.global_path(os.environ))


def _integration_status(host: str) -> str:
    if plugin := plugins.status(host, Path.home(), os.environ):
        return plugin
    copy = _skill_copy(host)[1]
    return copy if copy == "Not installed" else f"Skill copy · {copy}"


def _integrations() -> None:
    detected = plugins.detected()
    while True:
        host = choose(
            "Agent integrations",
            [
                ("desktop", "Claude Desktop", "Chat and local Cowork · macOS"),
                *((k, PROVIDERS[k], _integration_status(k)) for k in detected),
            ],
            "Choose a host to manage.",
        )
        if not host:
            return
        if host == "desktop":
            _desktop()
            continue
        while _integration(host):
            pass


def _integration(host: str) -> bool:
    """One agent's page. False goes back to the list."""
    plugin = plugins.status(host, Path.home(), os.environ)
    target, status = _skill_copy(host)
    items: list[Choice] = [
        ("plugin", "Refresh plugin" if plugin else "Install plugin",
         "Skill and MCP server, through the agent's own plugin command"),
    ]
    if status == "Refresh available" and not plugin:
        items.append(("skill", "Refresh skill", status))
    if status in ("Up to date", "Refresh available"):
        items.append(("remove", "Remove owned skill", "Only unchanged copies"))
    if host in integrations.HOSTS:
        items.append(("mcp", "Manage MCP integration",
                      "Not needed · the plugin includes it" if plugin
                      else "Optional · choose trusted projects"))
    action = choose(PROVIDERS[host], items, _integration_status(host))
    if not action:
        return False
    if action == "plugin":
        _install_plugin(host)
    elif action == "skill":
        plan = installer.skill_plan(host)
        if menu.message(
            "Refresh bundled skill",
            "\n".join(
                [
                    software.current(),
                    *plan.lines(),
                    "The existing managed copy will be backed up.",
                ]
            ),
            accept="Refresh",
            back="Cancel",
        ):
            installer.apply(plan)
            menu.message("Restart your agent", "\n".join(plan.notes) or "Skill refreshed.")
    elif action == "remove":
        if menu.message(
            "Remove unchanged Gloves Off skill", str(target), accept="Remove", back="Cancel"
        ):
            changes = installer.uninstall(
                Path.home(), config.global_path(os.environ), only=target
            )
            menu.message(
                "Skill removal", "\n".join(changes) or "No matching owned copy. Left unchanged."
            )
    elif action == "mcp":
        with menu.input_panel("Review registration", heading=PROVIDERS[host]):
            changed = _agent_mcp(host)
        if changed:
            menu.message("Verified the host entry",
                         "Restart the host for changes to take effect.")
    return True


def _install_plugin(host: str) -> None:
    # One receipt records one version, so agents that already have the plugin refresh too.
    only = [k for k in plugins.detected()
            if k == host or k in plugins.installed(os.environ)]
    names = ", ".join(PROVIDERS[k] for k in only)
    if not menu.message(
        f"Install Gloves Off plugin {plugins.version()}",
        f"Agents  {names}\n"
        "Runs each agent's own plugin command. Agents that already have the plugin are "
        "refreshed, so all of them match this Gloves Off version. Setup's unchanged skill "
        "copies are removed once the plugin replaces them.",
        accept="Install",
        back="Cancel",
    ):
        return
    menu.progress(f"Installing the Gloves Off plugin in {names}")
    lines: list[str] = []
    ok = plugins.install(os.environ, home=Path.home(), only=only, say=lines.append)
    menu.message("Plugin installed" if ok else "Plugin not installed everywhere",
                 "\n".join(lines))


def _agent_mcp(host: str) -> bool:
    path, existing = integrations.inspect(host)
    if existing is not None:
        entry = existing
    else:
        roots = [Path(typer.prompt("Trusted Git root", default=str(Path.cwd())))]
        while typer.confirm("Add another trusted project"):
            roots.append(Path(typer.prompt("Trusted Git root")))
        entry = integrations.spec(host, roots)
    verb = "Remove" if existing else "Register"
    typer.echo(clean(f"User configuration  {path}"))
    typer.echo(clean(f"Program  {entry['command']} {' '.join(entry['args'])}"))
    if existing and "--host" not in entry["args"]:
        typer.echo("Legacy connection. Remove and register again to bind this agent.")
    typer.echo(clean(f"Allowed trees  {entry['env']['GLOVESOFF_MCP_ROOTS']}"))
    if typer.confirm(f"{verb} this user-level MCP server for {host}"):
        integrations.apply(host, path, entry, remove=bool(existing))
        return True
    return False


def _project_permission() -> None:
    if not menu.message(
        "Allow matching tracked changes?",
        "Ask every time is the default. Choose an exact project and eligible subscription "
        "reviewers. Future matching tracked diffs can include all eligible tracked "
        "supporting files and repeatedly consume quota. Plans, APIs, Ask first, warnings "
        "and default captures still need one-time approval.\n"
        "Choose a project with a tracked working change to preview.",
        accept="Choose project",
        back="Keep asking",
    ):
        return
    repo = _project_folder()
    operator = _settings()
    host = choose(
        "Calling agent",
        [
            (
                name,
                "Claude · Code or Desktop" if name == "claude" else _host_label(name),
                item.family,
            )
            for name, item in hosts.registry(operator).items()
        ],
    )
    if not host:
        return
    settings = config.resolve(
        start=repo, environ=os.environ, flags={}, project_ignores=config.ENDPOINT_SETTING_KEYS
    )
    options = access.reviewer_choices(settings, operator, host, (), os.environ)
    eligible = {
        row["id"]: row
        for row in options["additions"]
        if row["automatic"]
        and row["billing"] == "subscription"
        and not row["warning"]
        and row["supported"]
    }
    primary = [
        (r["id"], r["id"], r["model"]) for r in options["choices"] if r["id"] in eligible
    ]
    if not primary:
        menu.message(
            "One-time approval required", "No eligible automatic primary for this agent."
        )
        return
    first = choose("Choose primary reviewer", primary)
    if not first:
        return
    extras: list[str] = []
    while True:
        available = [
            (n, n, r["model"])
            for n, r in eligible.items()
            if all(
                n in eligible[k]["compatible_additions"]
                if "compatible_additions" in eligible[k]
                else n != k and n not in eligible[k]["duplicates"]
                for k in [first, *extras]
            )
        ]
        if not available:
            break
        item = choose(
            "Reviewer selection",
            [("+", "Preview permission", "Keep this selection"), *available],
            ", ".join([first, *extras]),
        )
        if not item:
            return
        if item == "+":
            break
        extras.append(item)
    composed = wiring.compose(
        repo,
        environ=os.environ,
        flags={},
        request=http.post_json,
        endpoint_settings=operator,
        host=host,
        host_reviewer=first,
        also=extras,
        automatic=True,
        require_selection=True,
        resolve_keys=False,
    )
    with menu.input_panel("Local approval required", heading="Tracked project changes"):
        access.preview(repo, composed, None, "diff", None, True, save="project")
    menu.message("Permission saved", "Only matching explicitly tracked-only reviews qualify.")


def _plan_confirmation() -> None:
    if not plan_action.available() or not access.terminal():
        menu.message("Mac confirmation unavailable", "Use an interactive macOS Terminal.")
        return
    if not menu.message(
        "Review a plan with one click",
        "For this project and agent, offer Review once on your Mac instead of a code. "
        "Each request must name one Markdown file in your selected folder. "
        "Only that file and the displayed focus can go to reviewers. "
        "Messages and CLI arguments alone never authorize a send. "
        "Choose eligible subscription reviewers individually. A council must match every "
        "seat. Other captures and Ask first keep their normal approval.",
        accept="Choose project", back="Cancel",
    ):
        return
    repo = _project_folder()
    folder = repo / _field(
        "Plan folder relative to project · Markdown files directly inside only",
        "docs/plans" if (repo / "docs/plans").is_dir() else ".",
    )
    identity = plan_action.location(repo, folder)
    operator = _settings()
    host = choose("Calling agent", [
        (name, _host_label(name), item.family)
        for name, item in hosts.registry(operator).items()
    ])
    if not host:
        return
    settings = config.resolve(
        start=repo, environ=os.environ, flags={}, project_ignores=config.ENDPOINT_SETTING_KEYS
    )
    options = access.reviewer_choices(settings, operator, host, (), os.environ)
    eligible = {
        r["id"]: r for r in options["additions"]
        if r["automatic"] and r["billing"] == "subscription" and r["supported"]
    }
    if not eligible:
        menu.message("No eligible reviewers", "Add an Automatic subscription reviewer first.")
        return
    generation = permissions.epoch()
    selected: dict[str, tuple[Path, str]] = {}
    lenses = panel.catalog(operator)
    while True:
        rows: list[Choice] = [
            (name, ("✓ " if name in selected else "") + name + " · " + row["model"],
             row["warning"] or row["destination"])
            for name, row in eligible.items()
        ]
        if selected:
            rows.insert(0, ("+", "Review selection", f"{len(selected)} selected"))
        name = choose("One-click plan reviews", rows, "Enter toggles a reviewer.",
                      summary=[str(folder), f"Calling agent · {host}"])
        if not name:
            return
        if name == "+":
            break
        if name in selected:
            del selected[name]
            continue
        row = eligible[name]
        label = (f"One-click plans · {folder}/*.md · {host} · {name} · "
                 f"{row['model']} via {row['destination']} · subscription")
        if row["warning"]:
            label += " · " + row["warning"]
            if not menu.message("Review this warning", label, accept="Accept for this route",
                                back="Skip reviewer"):
                continue
        path = plan_action.preference(repo, folder, host, lenses[name], row["warning"])
        selected[name] = path, label
    summary = "\n".join(label for _, label in selected.values())
    if not menu.message(
        "Enable Mac confirmation?",
        summary + "\nAny eligible combination can request a review. Review once sends only "
        "that plan. Changes to a route require setup again. Nothing is sent during setup.",
        accept="Enable one-click reviews", back="Cancel",
    ):
        return
    with permissions.locked():
        if (not access.terminal() or operator != _settings()
                or generation != permissions.epoch()
                or identity != plan_action.location(repo, folder)):
            raise config.ConfigError("Project or settings changed. Reopen setup.")
        for path, label in selected.values():
            permissions.project_grant(path, label)
    menu.message("Mac confirmation enabled", "In this folder, say “gloves off on this plan”. "
                 "Use Review once on your Mac. Revoke each route in Permissions & approvals.")


def _chat_reviews() -> None:
    current = chat_review.current()
    if current:
        summary = [current["folder"], chat_review.SCOPES[current["scope"]],
                   *(row["label"] for row in current["routes"].values())]
        if "signers" in current:
            summary.insert(0, "Signed named requests only · " + ", ".join(current["signers"]))
        action = choose("Chat requests · Codex and Claude", [
            ("off", "Turn off", "Return to normal confirmations"),
            ("edit", "Replace settings", "Choose scope and review current subscriptions"),
        ], "A changed route needs a new decision.", summary=summary)
        if not action:
            return
        if action == "off":
            chat_review.disable()
            menu.message("Chat requests off", "Other review permissions still apply.")
            return
    scope = choose("Run Gloves Off directly from chat", [
        ("signed-plans", "Signed named requests · one plan", "Trusted host integration"),
        ("signed-code", "Signed named requests · plans and code", "Trusted host integration"),
        ("plans", "One Markdown plan", "No supporting files or history"),
        ("code", "Plans and code", "Selected chat text, supporting files and uncommitted work"),
    ], "Only for direct requests from your coding agents.", summary=[
        "Signed mode requires a host that authenticates user requests outside the agent.",
        "Other modes trust callers claiming a host. Mistakes can share source and use quota.",
    ])
    if not scope:
        return
    signers = None
    if scope.startswith("signed-"):
        scope = scope.removeprefix("signed-")
        signers = {}
        with menu.input_panel("Public keys only · leave untrusted hosts blank",
                              heading="Signed named requests"):
            for caller in chat_review.CALLERS:
                key = typer.prompt(f"{caller} Ed25519 public key (hex)", default="").strip()
                if key == "/back":
                    return
                if key:
                    signers[caller] = key
        if not signers:
            return
    with menu.input_panel("Choose a project or parent folder · /back to cancel",
                          heading="Run Gloves Off from chat"):
        raw = typer.prompt("Project folder", default=str(Path.home() / "Projects"))
    if raw == "/back":
        return
    folder = Path(raw).expanduser()
    if not folder.is_absolute():
        raise config.ConfigError("Use an absolute path to the project folder")
    folder = folder.resolve()
    setting = chat_review.proposal(folder, scope, signers=signers)
    details = "\n".join(r["label"] for r in setting["routes"].values())
    if signers:
        keys = "\n".join(f"{host} · {key}" for host, key in signers.items())
        if menu.message(
            "Trust these hosts for signed named requests only?",
            f"Verify each public key directly with your host.\n{keys}\n"
            f"Git projects under {folder}, including future projects.\n"
            f"{chat_review.SCOPES[scope]}. Includes review focus.\n{details}\n"
            "One named Automatic subscription per signed request, including explicit "
            "Native or Pi. Uses quota without another prompt. Replaces chat delegation.",
            accept="Trust these keys", back="Cancel",
        ):
            chat_review.save(setting)
            menu.message("Signed requests on", "Unsigned requests need normal permission.")
        return
    text = (f"Direct requests from Claude Code, Codex, AGY or Grok Build.\n"
            f"Everything in {folder}, including future projects. Outside a Git project "
            "that means selected text only. Private files are never sent.\n"
            f"{chat_review.SCOPES[scope]}. Includes review focus.\n{details}\n"
            "These Automatic subscriptions may run together. You trust local callers "
            "to recognize a direct request. Any caller able to claim these hosts can "
            "start repeated reviews without a Gloves Off prompt. APIs still ask.")
    if menu.message("Trust your coding agents for chat reviews?", text,
                    accept="Trust chat requests", back="Cancel"):
        chat_review.save(setting)
        menu.message("Chat requests on", "Say “gloves off on this plan” to your agent.")


def _private_files() -> None:
    while True:
        saved = private.entries()
        action = choose(
            "Private files",
            [("add", "Add a file, folder or name", private.HELP),
             *((f"remove-{i}", entry, "Remove from the list")
               for i, entry in enumerate(saved))],
            "Never sent in any review. Text pasted from a private folder always asks.",
            summary=["Always private: " + ", ".join(private.ALWAYS)],
        )
        if not action:
            return
        if action == "add":
            with menu.input_panel(private.HELP + " · /back to cancel", heading="Private files"):
                raw = typer.prompt("File, folder or name").strip()
            if raw != "/back":
                private.save([*saved, raw])
            continue
        entry = saved[int(action.removeprefix("remove-"))]
        if menu.message("Remove from private files?", f"{entry}\nReviews may send it again.",
                        accept="Remove", back="Keep"):
            private.save([value for value in saved if value != entry])


WEB_SEARCH = (
    "Reviewers can search the web to check public facts, such as how a library behaves. "
    "Searches go through the reviewer's own provider, which already receives the code. "
    "Reviewers cannot open web addresses they choose. A search query could still quote "
    "code, so turn this off if that matters. Codex, AGY and Claude on the "
    "Native engine can search. Other reviewers cannot."
)


def _web_search(on: bool) -> None:
    if not menu.message("Reviewer web search", WEB_SEARCH,
                        accept="Turn off" if on else "Turn on", back="Keep"):
        return
    config.write_key(config.global_path(os.environ), "web_search",
                     "false" if on else "true", project=False)
    if web.enabled(_settings()) == on:
        menu.message("Reviewer web search", "GLOVESOFF_WEB_SEARCH is set in your environment "
                     "and overrides this setting.")


def _approvals() -> None:
    while _approvals_page():
        pass


def _approvals_page() -> bool:
    """False goes back. Every action returns to this page."""
    tickets = permissions.pending()
    root = permissions.directory()
    once = sum(permissions.valid(p, False) for p in root.glob("once-*"))
    items: list[Choice] = [(t.id, t.id, t.summary.splitlines()[0]) for t in tickets]
    chat = chat_review.current()
    lapse = "" if chat else chat_review.lapsed()
    items.append(("chat", "Run Gloves Off from chat", "On · " + chat["folder"] if chat
                  else "Save again · " + lapse if lapse else "Off · trust your agent"))
    items.append(("private", "Private files", "Never sent, even in approved folders"))
    searching = web.enabled(_settings())
    items.append(("web", "Reviewer web search",
                  "On · Codex, Claude and AGY" if searching else "Off"))
    items.append(("plans", "One-click plan reviews", "Mac confirmation · no Terminal code"))
    items.append(("project", "Allow tracked project changes", "Ask every time by default"))
    grants = {
        p.name: permissions.project_label(p)
        for p in root.glob("project-*")
        if permissions.valid(p, True)
    }
    items.extend((key, "Inspect or revoke", label) for key, label in grants.items())
    items.append(("reset", "Revoke all permissions", RESET))
    action = choose(
        "Permissions & approvals",
        items,
        f"{len(tickets)} pending  ·  {once} allowed once  ·  {len(grants)} project permissions",
    )
    if not action:
        return False
    if action == "chat":
        _chat_reviews()
    elif action == "private":
        _private_files()
    elif action == "web":
        _web_search(searching)
    elif action == "plans":
        _plan_confirmation()
    elif action == "project":
        _project_permission()
    elif action in grants:
        if menu.message("Project permission", grants[action], accept="Revoke", back="Keep"):
            permissions.revoke(root / action, grants[action])
            menu.message("Permission revoked", "Matching reviews need confirmation again.")
    elif action == "reset":
        if menu.message("Revoke all permissions", RESET, accept="Revoke all", back="Cancel"):
            permissions.reset()
            menu.message("Permissions reset", "New requests need confirmation.")
    else:
        permissions.decide(action, setup=True)
        state = permissions.read(action).state()
        if state != "pending":
            note = ("Return to your agent to resume within ten minutes."
                    if state == "approved" else "Nothing sent.")
            menu.message(f"Request {state}", note)
    return True


def _try() -> None:
    while True:
        action = choose(
            "Try a review",
            [
                ("demo", "Offline demo", "No account or network"),
                (
                    "preview",
                    "Preview this project's changes",
                    "Select a reviewer once · no dispatch",
                ),
            ],
        )
        if not action:
            return
        if action == "demo":
            _demo()
            continue
        name = _select("Reviewer for this run")
        if name:
            from glovesoff import cli

            # Keep the preview on the public CLI path without evaluating shell text.
            ctx = typer.main.get_command(cli.app)
            with menu.suspended():
                result = ctx.main(
                    args=["review", "--reviewer", name, "--preview"], standalone_mode=False
                )
                if not result:
                    typer.echo(
                        "To review after checking scope, use "
                        f"gloves-off review --reviewer {name}"
                    )
                typer.prompt("Enter to return to setup", default="", show_default=False)


def _demo() -> None:
    menu.progress("Running the offline example…")
    menu.message("Offline demo", asyncio.run(onboarding.simulate()))


def _change_reviewer(proposal: onboarding.Proposal) -> str:
    settings, host = proposal.settings, proposal.host
    assert host
    choices = [
        (lens.name, PROVIDERS.get(lens.transport.removesuffix("_cli"), lens.name),
         f"{lens.name}  ·  {lens.model}")
        for lens in panel.preview(settings, host, (), None, (), choices=True)
        if lens.transport in hosts.RIVAL_TRANSPORTS and os.access(lens.executable, os.X_OK)
        and Path(lens.executable).is_file()
    ]
    choices.append(ADD_REVIEWER)
    hint = f"Independent subscriptions for {_host_label(host)}"
    return choose("Choose reviewer", choices, hint)


def _model_choices(adapter: str, current: str = "", *, executable: str = "",
                   offline: bool = False) -> str:
    choices: list[Choice] = []
    for model in (() if adapter == "agy" else model_updates.RELEASES.get(adapter, ())):
        label = model_updates.label(model)
        detail = model + ("  ·  current" if current == model else "")
        if model.startswith("claude-fable-"):
            detail += "  ·  usage credits may apply"
        choices.append((model, label, detail))
    if current and current not in {item[0] for item in choices}:
        choices.insert(0, (current, current, "Current selection"))
    if executable and not offline:
        choices.append(
            ("@list", "Check for new models", "Read Anthropic's public model page · no sign-in")
            if adapter == "claude" else
            ("@list", "Fetch available models", "Contact this CLI · no code sent"))
    choices.append(("+", "Custom model", "Enter an exact model ID"))
    chosen = choose("Choose model", choices, f"{PROVIDERS[adapter]}  ·  access unchecked")
    if chosen == "@list":
        menu.progress(f"Fetching {PROVIDERS[adapter]} models…")
        return _listed_model(adapter, executable, discovery.lookup(adapter, executable))
    if chosen != "+":
        return chosen
    return _custom_model(current)


def _custom_model(current: str) -> str:
    try:
        return _field("Exact model ID", current or None)
    except typer.Abort:
        return ""


def _policy(lens: registry.Lens, current: str) -> str:
    items: list[Choice] = []
    if model_updates.product(lens.model) and not lens.upstream_model:
        if lens.transport not in model_updates.RELEASES_ONLY:
            items.append(("catalog", "Follow provider catalog",
                          "Check after approval · changes need a new approval"))
        if lens.runner:
            items.append(("release", "Follow Gloves Off releases",
                          "Update locally when Gloves Off ships a newer matching version"))
    items.append(("pin", "Pin this version", lens.model))
    notes = [f"Current  ·  {model_updates.LABELS[current]}"]
    if len(items) == 1:
        notes.append("Aliases and unrecognized versions require a pin.")
    elif lens.transport == "muse_cli":
        notes.append("Muse has no model list. Updates use Gloves Off releases.")
    elif lens.transport == "claude_cli":
        notes.append("Change model can check for new Claude models at any time.")
    elif lens.transport == "api":
        notes.append("Catalog checks use this account and send no source.")
    if lens.transport in ("agy_cli", "muse_cli"):
        notes.append("New versions can have unmeasured isolation controls.")
    return choose("Model updates", items, lens.model, summary=notes)


def _manage_updates(name: str) -> None:
    path = config.global_path(os.environ)
    before = installer.before(path)
    raw = config.load_file(path)
    lens = panel.catalog(_settings())[name]
    mode = model_updates.active(raw, os.environ).get(model_updates.key(lens), {}).get(
        "mode", "pin"
    )
    selected = _policy(lens, mode)
    if not selected:
        return
    if any(p.name != name and model_updates.key(p) == model_updates.key(lens)
           for p in panel.catalog(_settings()).values()):
        raise config.ConfigError("Shared account. Connect a separate reviewer to change it.")
    note = f"{name}  ·  {lens.model}\n{model_updates.LABELS[selected]}"
    if selected == "catalog":
        note += "\nCheck the provider catalog after review approval. No source in checks."
    if not menu.message("Model updates", note, accept="Save preference", back="Cancel"):
        return
    # Pin the displayed ID, including a previously resolved update.
    table, entry = model_updates.key(lens).split(".", 1)
    if raw[table][entry]["model"] != lens.model:
        raw[table][entry]["model"] = lens.model
        installer.save(path, before, raw)
        before = installer.before(path)
    model_updates.save(name, selected, before)
    menu.message("Preference saved", note)


def _selection(settings: dict[str, Any]) -> tuple[str, str] | None:
    configured = set(settings.get("lenses", {})) | set(settings.get("panel", []))
    rows = [row for row in onboarding.rows(settings) if row["id"] in configured]
    choices = [
        (row["id"], f"{panel.MODES[row['selection']]:10}  {row['id']}",
         f"{row['model']}  ·  {row['billing']}  ·  {row['status']}") for row in rows
    ]
    while True:
        name = choose(
            "Manage reviewers", [ADD_REVIEWER, *choices],
            "Choose who your coding agent can invite.",
            summary=["Access unchecked. Source and billing permissions still apply."],
        )
        if name == "+":
            path = config.global_path(os.environ)
            before = installer.before(path)
            _connect()
            if installer.before(path) != before:
                return None
            continue
        if not name:
            return None
        row = next(item for item in rows if item["id"] == name)
        lens = panel.catalog(settings)[name]
        if not lens.enabled or name in settings.get("disabled_lenses", []):
            menu.message("Disabled in configuration",
                         "Enable this reviewer in your user configuration before changing it.")
            continue
        summary = [f"{row['model']}  ·  {row['destination']}",
                   f"{row['billing']}  ·  sign-in and access unchecked"]
        if row["billing"] != "subscription":
            summary.append("API usage can cost money. Confirm each review locally.")
        if row["warning"]:
            summary.append(row["warning"])
        summary.append("Automatic selection never grants source access.")
        mode = choose(
            name,
            [("automatic", "Automatic", "Your coding agent can propose this reviewer"),
             ("ask", "Ask first", "Require fresh confirmation for every review"),
             ("off", "Off", "Exclude this reviewer, including named requests"),
             ("details", "Readiness and test history", "Review the saved diagnostic evidence")],
            "Current  ·  " + panel.MODES[row["selection"]], summary=summary,
        )
        if mode == "details":
            menu.message("Reviewer details", "\n".join(_reviewer_details(row)))
        elif mode and mode != row["selection"]:
            return name, mode


def _save_selection() -> None:
    path = config.global_path(os.environ)
    while True:
        before = installer.before(path)
        change = _selection(_settings())
        if change:
            _confirm_selection(path, before, *change)
        elif installer.before(path) == before:
            return


def _confirm_selection(path: Path, before: bytes | None, name: str, mode: str) -> None:
    if menu.message("Manage reviewers", f"{name}  ·  {panel.MODES[mode]}",
                    accept="Save preference", back="Cancel"):
        with permissions.locked():
            settings = config.load_file(path)
            settings.setdefault("reviewer_selection", {})[name] = mode
            installer.save(path, before, settings)


def _costs() -> None:
    menu.message(
        "Review permissions and costs",
        "Automatic lets your agent choose reviewers. You control source sharing.\n"
        "Ask first and metered APIs require one-time approval.\n"
        "Fable can use paid usage credits. API calls may cost money for every reviewer.\n"
        "Use One-click plan reviews for a single Markdown file on your Mac.\n"
        "Run Gloves Off from chat delegates direct requests for a chosen folder.\n"
        "Manage requests in Advanced settings → Permissions & approvals.",
    )


def _routing_summary(proposal: onboarding.Proposal) -> list[str]:
    settings = proposal.settings
    clients = hosts.registry(settings)
    available = panel.catalog(settings)
    lines = []
    councils = []
    named = []
    for key in clients:
        host = clients[key]
        if key != proposal.host and not (host.executable and shutil.which(host.executable)):
            continue
        options = panel.choices_for(settings, settings, key, ())
        primary = [lens for lens in options.primary
                   if not panel.unavailable(lens) and panel.mode(settings, lens) == "automatic"]
        preferred = available.get(clients[key].reviewer)
        if preferred and preferred in primary:
            label = model_updates.label(preferred.model)
            if preferred.transport == "claude_cli" and label != preferred.model:
                label = "Claude " + label
            elif preferred.transport == "codex_cli":
                label = "Codex " + label
            reason = pi_engine.native_reason(preferred, proposal.runtime, "auto")
            detail = f"{label}  ·  {'Native' if reason else 'Pi'}"
        elif primary:
            detail = "Agent chooses from Automatic"
        elif preferred and panel.mode(settings, preferred) == "off":
            detail = f"{preferred.name} off"
        elif any(not panel.unavailable(lens) for lens in options.primary):
            detail = "Ask first only"
        else:
            detail = "Needs an independent reviewer"
        lines.append(f"{key.title():6}  →  {detail}")
        if proposal.host and key != proposal.host:
            continue
        mode, pair = _council(settings, options)
        if mode == "Automatic":
            councils.append(_host_label(key))
        elif mode == "Name and confirm":
            named.append(pair if proposal.host else f"{key.title()} · {pair}")
    if len(lines) > 2:
        lines[2:] = [f"+ {len(lines) - 2} more · Reviewer readiness"]
    if councils:
        lines.append("Automatic councils  ·  " + ", ".join(councils))
    elif named:
        lines.append("Name and confirm · " + named[0])
    else:
        lines.append("Councils need another Automatic reviewer.")
    return lines


def _overview(proposal: onboarding.Proposal, *, models: bool = False,
              draft: bool = False) -> str:
    plan, lens = proposal.plan, proposal.lens
    changed = bool(plan.lines())
    installed = not changed and any(
        panel.configured(proposal.settings, item)
        for item in panel.catalog(proposal.settings).values()
    )
    items: list[Choice] = []
    summary = _routing_summary(proposal)
    active = next((line for line in summary
                   if proposal.host and line.startswith(proposal.host.title())), "")
    compact = [active] if active else []
    if installed:
        compact.append(summary[-1])
    engine = "Pi" if lens and proposal.runtime and pi_engine.eligible(lens) else "Native"
    if proposal.tools:
        summary.append(f"Pi available to install  ·  Node {proposal.tools.version}")
    if lens and changed:
        summary.append(f"Model updates  ·  {model_updates.LABELS[proposal.policy]}")
    if any(access.warning(item).startswith("Fable") and
           panel.mode(proposal.settings, item) != "off"
           for item in panel.catalog(proposal.settings).values()):
        summary.append("Fable · paid usage credits may apply per review.")
    if plan.skills:
        agents = " and ".join(_host_label(h.name) for h, _, _ in plan.skills)
        summary.append(f"Install skills for {agents}")
    if plan.config_additions.get("reviewer_selection"):
        edits = plan.config_additions["reviewer_selection"]
        first = next(iter(edits))
        more = f" + {len(edits) - 1} more" if len(edits) > 1 else ""
        summary.append(f"Pending  ·  {first} → {panel.MODES[edits[first]]}{more}")
    if proposal.missing:
        summary.append(proposal.missing)
    primary_actions: list[Choice] = [
        ("manage", "Manage reviewers", "Automatic, Ask first or Off"),
        ("connect", ADD_REVIEWER[1], ADD_REVIEWER[2]),
        SCAN,
        ("costs", "Review permissions and costs", "See when approval is required"),
        ("demo", "Try the offline demo", "Example review without signing in"),
    ]
    download: Choice = ("apply", "Install Pi", "Download Pi from npm and GitHub")
    if (plan.config_additions.get("reviewer_selection") and not plan.skills
            and not plan.panel and set(plan.config_additions) == {"reviewer_selection"}):
        items.append(("native", "Save preferences", "Keep the installed engine"))
    elif proposal.tools and changed:
        items.append(("apply", "Install Pi and save setup", download[2]))
        items.append(("native", "Save with Native", "Skip the download"))
    elif changed:
        label = f"Save with {engine}" if lens else "Save local setup"
        if plan.config_additions.get("reviewer_selection") and not plan.skills:
            label = "Save preferences"
        items.append(("apply", label, "Save the settings shown above"))
    if installed:
        primary_actions[2:2] = [READINESS, TEST_REVIEWERS]
    else:
        items.extend(primary_actions)
        items.append(READINESS)
        if _configured():
            items.append(TEST_REVIEWERS)
    if installed and lens:
        items.append(("test", "Test configuration", "Synthetic code · confirm usage first"))
    if lens:
        items.extend([
            ("model", "Change model", f"{lens.name}  ·  {lens.model}"),
            ("updates", "Model updates", model_updates.LABELS[proposal.policy]),
        ])
    if proposal.host:
        items.append(("change", "Change reviewer", "Choose an independent subscription"))
    if len(_detected_hosts(proposal.settings)) > 1:
        items.append(("agent", "Change coding agent", "Who is asking for the review?"))
    connections: list[Choice] = [
        ("integrations", "Agent integrations", "Claude Desktop and coding agent plugins"),
        ("permissions", "Permissions & approvals", "Chat requests, one-click plans and rules"),
    ]
    advanced = ("advanced", "Advanced settings", "Accounts, approvals, agents and software")
    items.append(("details", "View all changes" if changed else "View details",
                  "Files and settings"))
    hint = "Your agent chooses one reviewer or a council."
    summary.insert(0, _tools_summary())
    compact.extend(line for line in summary if line.startswith(
        ("Fable ·", "Pending ", "Install skills", "Model updates ")
    ))
    summary = menu.setup_summary(summary, compact)
    if installed:
        home = [*primary_actions[:5],
                ("models", "Models and defaults", "Change models or test a reviewer"),
                *primary_actions[5:]]
        home[6:6] = connections
        if proposal.tools:
            home.append(download)
        home.append(advanced)
        if not models:
            return choose("Setup", home, hint, summary=summary, back="Done")
        label = f"{proposal.host}  →  {lens.name}" if lens else "Choose a subscription"
        return choose("Models and defaults", items, label,
                      summary=[model_updates.LABELS[proposal.policy]]) or "back"
    items[3:3] = connections
    items.extend([software.CHOICE, advanced])
    if len(summary) > 7:
        summary = [line for line in summary if not line.startswith("Install skills")]
    if len(summary) > 7:
        summary.pop(0)
    return choose("Setup", items, hint, summary=summary,
                  back="Discard changes" if draft else "Cancel")


def _host_label(name: str) -> str:
    return PROVIDERS.get(name, name)


def _detected_hosts(settings: dict[str, Any]) -> list[str]:
    return [name for name, host in hosts.registry(settings).items()
            if host.executable and shutil.which(host.executable)]


def _council(
    settings: dict[str, Any], options: panel.Choices,
) -> tuple[str, str]:
    """Find an eligible example, without choosing or changing any reviewer."""
    named = ""
    for primary in options.primary:
        if panel.unavailable(primary):
            continue
        for other in options.additions:
            if panel.unavailable(other) or panel.duplicates(primary, other, settings):
                continue
            pair = f"{primary.name} + {other.name}"
            if all(panel.mode(settings, r) == "automatic" for r in (primary, other)):
                return "Automatic", pair
            if not named:
                named = pair
    if named:
        return "Name and confirm", named
    if not any(not panel.unavailable(r) for r in options.primary):
        return "Unavailable", "Add or enable an independent primary"
    return "Unavailable", "Add or enable a distinct model outside the caller's family"


def _reviewer_details(row: dict[str, Any]) -> list[str]:
    result = [
        f"{row['id']} · {row['provider']} · {row['model']}",
        f"{row['destination']} · {row['billing']}",
        f"{panel.MODES[row['selection']]} · {row['status']} · expected {row['engine']}",
    ]
    if row["warning"]:
        result.append(row["warning"])
    if row["selection"] == "ask":
        result.append("Request by name and confirm once.")
    elif row["selection"] == "off":
        result.append("Enable in Manage reviewers before testing.")
    elif row["billing"] != "subscription" or row["warning"]:
        result.append("Each review requires confirmation.")
    else:
        result.append("Source permissions still apply.")
    if row["reason"] and row["engine"] == "native":
        result.append(row["reason"])
    result.extend(check_history.lines(row))
    result.append("Current login, credits and quality unchecked.")
    return result


def _readiness() -> None:
    settings = _settings()
    rows = _configured()
    clients = hosts.registry(settings)
    detected = _detected_hosts(settings)
    while True:
        choices = []
        for name in sorted(clients, key=lambda k: k not in detected):
            options = panel.choices_for(settings, settings, name, ())
            mode, detail = _council(settings, options)
            choices.append((name, f"{_host_label(name)} · {mode}", detail))
        host = choose("Reviewer readiness", choices, "Choose a calling agent",
                      summary=["Project and author limits may narrow choices.",
                               "Council options · account access unchecked"])
        if not host:
            return
        options = panel.choices_for(settings, settings, host, ())
        mode, detail = _council(settings, options)
        lenses = panel.catalog(settings)
        roles = {}
        for row in rows:
            lens = lenses[row["id"]]
            if row["selection"] == "off":
                role = "Off"
            elif lens.family == clients[host].family:
                role = "Same family as caller"
            elif reason := panel.unavailable(lens):
                role = reason
            elif lens in options.primary:
                role = "Primary or addition"
            elif lens in options.additions:
                role = "Addition only"
            else:
                role = "Excluded or missing route"
            roles[lens.name] = role
        if not rows:
            menu.message("No saved reviewers", "Use Add a reviewer in setup.")
            continue
        while True:
            picked = choose(_host_label(host), [
                (r["id"], f"{r['id']} · {roles[r['id']]}",
                 f"{r['model']} · {panel.MODES[r['selection']]} · {r['engine']}")
                for r in rows
            ], "Choose a reviewer to inspect its tests", summary=[
                f"Council · {mode}", detail, "Examples only · review preview decides"
            ])
            if not picked:
                break
            row = next(r for r in rows if r["id"] == picked)
            menu.message(roles[picked], "\n".join(_reviewer_details(row)))


def _test_reviewers() -> None:
    """Each selected row is explicit, including Ask first. No select-all shortcut."""
    settings = _settings()
    lenses = panel.catalog(settings)
    rows = [r for r in _configured() if r["selection"] != "off"]
    if not rows:
        menu.message("No enabled reviewers", "Add or enable a saved reviewer first.")
        return
    selected: list[str] = []
    while True:
        choices = [
            (str(i), f"{'[x]' if r['id'] in selected else '[ ]'} {r['id']} · {r['model']}",
             f"{panel.MODES[r['selection']]} · {r['status']} · {r['billing']}")
            for i, r in enumerate(rows)
        ]
        if selected:
            choices.insert(0, ("next", f"Preview {len(selected)} selected",
                               "Show destinations and costs before confirming"))
        picked = choose("Test reviewers", choices, "Enter toggles a reviewer",
                        summary=["Saved reviewers only · no project source",
                                 "Select one or more, then Preview."])
        if not picked:
            return
        if picked == "next":
            _test_selected([lenses[name] for name in selected])
            return
        row = rows[int(picked)]
        name = row["id"]
        if name in selected:
            selected.remove(name)
        elif row["status"] != "configured":
            menu.message("Needs setup", "\n".join(_reviewer_details(row)))
        else:
            selected.append(name)


def _test_selected(
    selected: list[registry.Lens], engine: str = "auto",
) -> None:
    from glovesoff import cli, doctor

    menu.progress("Checking local reviewer settings…")
    items = doctor.prepare([lens.name for lens in selected], cli._request, engine=engine)
    if [item.panel[0] for item in items] != selected:
        raise config.ConfigError("Reviewer changed. Check your settings.")
    diff = engine != "native"
    lines = doctor.preview(items, diff=diff)
    if not menu.message("Test configuration", "\n".join(lines),
                        accept="Run test" if len(items) == 1 else "Run tests", back="Cancel"):
        return
    menu.progress("Testing selected reviewers with synthetic code…")
    if len(items) == 1:
        result = asyncio.run(doctor.check(items[0], diff=diff))
    else:
        result = asyncio.run(doctor.check(items[0], additional=items[1:], diff=diff))
    details = [f"Tests · {result['status']}"]
    for row in result.get("reviewers", []):
        details.append(f"{row['lens']} · {row['status']} · {row['engine']}")
        details.append(row["scope"])
        if row["status"] == "failed" and row.get("diagnostic"):
            details.append(row["diagnostic"])
    if result.get("diagnostic") and result["diagnostic"] not in details:
        details.append(result["diagnostic"])
    details.append(f"Diagnostic details  {result['artifacts']}")
    menu.message("Test result", "\n".join(details))


def _guided(detected: list[str]) -> bool:
    """True opens advanced preferences. Esc discards a draft, then exits."""
    agent = reviewer = model = policy = None
    selections: dict[str, str] = {}
    models = False
    while True:
        try:
            proposal = onboarding.prepare(
                tuple(k for k in detected if k in installer.REVIEWERS) or tuple(detected),
                None, None, False, interactive=True, offline=False,
                with_pi=False, reviewer=reviewer, agent=agent, model=model, policy=policy,
                guided=True, selections=selections,
            )
        except ERRORS as exc:
            menu.message("Check setup", wiring.sanitize_error(str(exc)))
            if reviewer or model or policy or agent:
                agent = reviewer = model = policy = None
                continue
            return True
        try:
            draft = bool(agent or reviewer or model or policy or selections)
            action = _overview(proposal, models=models, draft=draft)
            lens = proposal.lens
            if not action:
                if not draft:
                    return False
                agent = reviewer = model = policy = None
                selections.clear()
                continue
            if action in ("models", "back"):
                models = action == "models"
                continue
            if action == "software":
                if software.screen():
                    return False
                continue
            if action == "advanced":
                return True
            if action == "integrations":
                _integrations()
            elif action == "permissions":
                _approvals()
            elif action == "manage":
                change = _selection(proposal.settings)
                if change:
                    name, mode = change
                    selections[name] = mode
                    if lens and lens.name == name and mode == "off":
                        reviewer = model = policy = None
            elif action == "readiness":
                _readiness()
            elif action == "check":
                if selections:
                    menu.message("Pending changes", "Save or cancel your preferences first.")
                else:
                    _test_reviewers()
            elif action == "costs":
                _costs()
            elif action == "details":
                plan = proposal.plan
                details = [*plan.lines(), *plan.notes]
                if lens:
                    details.insert(0, f"{lens.name}  ·  {lens.model}  ·  {lens.runner}")
                    details.insert(1, model_updates.LABELS[proposal.policy])
                if proposal.tools:
                    details.extend([
                        "Download Pi from npm and the adapter from GitHub.",
                        f"Node {proposal.tools.version}  {proposal.tools.node}",
                        f"npm  {proposal.tools.npm}",
                    ])
                menu.message("Setup details", "\n".join(details) or "No changes needed")
            elif action == "test" and lens:
                _test_selected([lens])
            elif action == "model" and lens:
                adapter = lens.transport.removesuffix("_cli")
                picked = _model_choices(adapter, lens.model, executable=lens.executable)
                if picked and picked != lens.model:
                    model = picked
                    # Choosing an older version means staying on it. A newer one, known to
                    # this release or only to the CLI, keeps following updates.
                    options = model_updates.RELEASES.get(adapter, ())
                    current = model_updates.latest(picked, options) == picked
                    policy = proposal.policy if current else "pin"
            elif action == "updates" and lens:
                policy = _policy(lens, proposal.policy) or policy
            elif action == "agent":
                selected = choose("Review from", [(k, _host_label(k), "") for k in detected])
                if selected and selected != proposal.host:
                    agent = selected
                    reviewer = model = policy = None
            elif action == "change":
                picked = _change_reviewer(proposal)
                if picked == "+":
                    _connect()
                elif picked and (not lens or picked != lens.name):
                    reviewer = picked
                    model = policy = None
            elif action == "scan":
                _scan()
            elif action == "connect":
                _connect()
            elif action == "demo":
                _demo()
            elif action in ("apply", "native"):
                download = proposal.download and action == "apply"
                menu.progress("Downloading and verifying Pi from npm and GitHub…"
                              if download else "Saving settings and skills…")
                notes = proposal.apply(native=action == "native", quiet=True)
                result = ["Settings saved."]
                if proposal.plan.skills:
                    result.append("Restart your coding agent to load the skills.")
                if download:
                    result.append("Stock Pi installed.")
                if lens:
                    result.append(f"{lens.model}  ·  sign-in and access unchecked")
                result.extend(notes)
                menu.message("Setup complete", "\n".join(result), back="Return to setup")
                reviewer = model = policy = None
                selections.clear()
                models = False
        except typer.Exit:
            raise
        except typer.Abort:
            continue
        except GUIDED_ERRORS as exc:
            menu.message("Setup interrupted", wiring.sanitize_error(str(exc)) +
                         "\nCheck the proposed changes before trying again.")


def run() -> None:
    try:
        with onboarding.setup_display(), menu.session():
            while True:
                detected = _detected_hosts(_settings())
                if detected and not _guided(detected):
                    return
                if not _advanced(bool(detected)):
                    return
    except typer.Exit as exc:
        if exc.exit_code:
            raise


def _advanced(nested: bool) -> bool:
    """True goes back to setup. False exits."""
    actions = {
        "scan": _scan, "connect": _connect, "manage": _save_selection, "costs": _costs,
        "readiness": _readiness, "check": _test_reviewers, "accounts": _providers,
        "defaults": _defaults, "agent": _integrations, "permissions": _approvals, "try": _try,
    }
    while True:
        try:
            detected = _detected_hosts(_settings())
            rows = _configured()
            requests = permissions.pending()
            runtime = "Pi installed" if onboarding.display_runtime() else "Pi optional"
            items: list[Choice] = [
                ("manage", "Manage reviewers", "Automatic, Ask first or Off"),
                ("connect", ADD_REVIEWER[1], ADD_REVIEWER[2]),
                SCAN,
                ("costs", "Review permissions and costs", "When approval is required"),
                (
                    "accounts",
                    "Providers & accounts",
                    f"{len(rows)} reviewer{'s' if len(rows) != 1 else ''}"
                    "  ·  add, reconnect or change models",
                ),
                (
                    "defaults",
                    "Reviewer defaults",
                    "Choose an independent subscription for each host",
                ),
                (
                    "agent",
                    "Agent integrations",
                    "Gloves Off plugin for each coding agent, and Claude Desktop",
                ),
                (
                    "permissions",
                    "Permissions & approvals",
                    f"{len(requests)} pending  ·  inspect or revoke",
                ),
                READINESS, TEST_REVIEWERS,
                ("try", "Try a review", "Offline example or one-run preview"),
                software.CHOICE,
            ]
            hint = runtime + "  ·  " + recommendation(rows, detected)
            action = choose("Advanced settings", items, hint, home=not nested,
                            summary=[_tools_summary()], back="Back to setup")
            if not action:
                return nested
            if action == "software":
                if software.screen():
                    return False
            else:
                actions[action]()
        except typer.Exit as exc:
            if exc.exit_code == 0:
                raise
        except typer.Abort:
            continue
        except ERRORS as exc:
            menu.message("Setup interrupted", wiring.sanitize_error(str(exc)))
