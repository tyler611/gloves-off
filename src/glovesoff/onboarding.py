"""Local-only account discovery, deliberate configuration and a simulated first run."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

import typer

from glovesoff import (
    access,
    accounts,
    check_history,
    config,
    discovery,
    doctor,
    hosts,
    installer,
    menu,
    model_updates,
    panel,
    pi_engine,
    pi_install,
    pi_runtime,
    providers,
    registry,
    review,
    run,
    transport,
    wiring,
)

FAILURES: tuple[type[Exception], ...] = (
    *wiring.REFUSALS,
    installer.SetupError,
    run.RunError,
    OSError,
    subprocess.SubprocessError,
)

app = typer.Typer(help="List, connect or choose reviewers. No login or model calls.")


class _SetupDisplay:
    """One menu session. Never use this snapshot to run or install software."""

    @cached_property
    def runtime(self) -> pi_runtime.Runtime | None:
        menu.progress("Checking the local Pi installation…")
        return pi_runtime.installed(os.environ)


_display: ContextVar[_SetupDisplay | None] = ContextVar("setup_display", default=None)


@contextmanager
def setup_display() -> Iterator[None]:
    token = _display.set(_SetupDisplay())
    try:
        yield
    finally:
        _display.reset(token)


def display_runtime() -> pi_runtime.Runtime | None:
    display = _display.get()
    return display.runtime if display else pi_runtime.installed(os.environ)


def _error(exc: Exception) -> None:
    typer.echo(wiring.sanitize_error(str(exc)), err=True)
    raise typer.Exit(2) from exc


def rows(settings: Mapping[str, Any]) -> list[dict[str, Any]]:
    endpoints = config.endpoints(settings)
    runtime = display_runtime()
    result = []
    checks = check_history.load()
    for lens in panel.catalog(settings).values():
        reason = pi_engine.native_reason(lens, runtime, "auto")
        row = access.route(lens, endpoints, reason)
        status = "configured"
        if not row["supported"] or lens.family == registry.UNPROVABLE:
            status = "unsupported"
        elif not lens.enabled or lens.name in settings.get("disabled_lenses", []):
            status = "disabled"
        elif lens.transport == "api":
            if lens.endpoint not in endpoints or (
                lens.name not in settings.get("lenses", {})
                and lens.name not in settings.get("panel", [])
            ):
                status = "needs setup"
        elif not os.access(lens.executable, os.X_OK) or not Path(lens.executable).is_file():
            status = "needs setup"
        row["selection"] = panel.mode(settings, lens)
        row["status"] = "disabled" if row["selection"] == "off" else status
        row["access"] = "unchecked"
        identity = doctor.route_digest(lens, endpoints.get(lens.endpoint))
        row.update(checks.for_route(lens, identity, runtime))
        row["defaults"] = [
            name for name, h in hosts.registry(settings).items() if h.reviewer == lens.name
        ]
        result.append(row)
    return sorted(result, key=lambda r: r["status"] != "configured")


def display(row: Mapping[str, Any]) -> str:
    defaults = ", ".join(row["defaults"])
    text = (
        f"{row['id']} · {row['model']} · {row['provider']} via {row['destination']} · "
        f"{row['billing']} · {row['engine']} · {row['status']} · {row['platform']} · "
        f"upstream {row['upstream']}" + (f" · default for {defaults}" if defaults else "")
    )
    if row.get("selection"):
        text += " · " + panel.MODES[row["selection"]]
    if row.get("warning"):
        text += f" · {row['warning']}"
    if row.get("last_attempt") or row.get("history_warning"):
        text += " · " + " · ".join(check_history.lines(row))
    return "".join(c if c.isprintable() else ascii(c) for c in text)


@app.callback(invoke_without_command=True)
def listing(ctx: typer.Context, json_output: bool = typer.Option(False, "--json")) -> None:
    if ctx.invoked_subcommand:
        return
    try:
        choices = rows(config.user_settings(environ=os.environ, flags={}))
    except FAILURES as exc:
        _error(exc)
        return
    if json_output:
        typer.echo(json.dumps(choices, indent=2))
        return
    for row in choices:
        typer.echo(display(row))
    typer.echo("Sign-in and access unchecked. Use gloves-off providers add or gloves-off demo.")


def pick_reviewers(
    root: Path, host: str | None, exclusions: list[str]
) -> tuple[str, list[str]]:
    if not access.terminal():
        raise config.ConfigError("Use --reviewer ID outside an interactive terminal")
    settings = config.resolve(
        start=root, environ=os.environ, flags={}, project_ignores=config.ENDPOINT_SETTING_KEYS
    )
    choices = []
    operator = config.user_settings(environ=os.environ, flags={})
    for row in rows(settings):
        try:
            panel.select(settings, operator, host, (), None, row["id"], exclusions)
        except wiring.REFUSALS:
            continue
        choices.append(row["id"])
        typer.echo(f"{len(choices)}. {display(row)}", err=True)
    if not choices:
        raise config.ConfigError("No eligible reviewers. Run gloves-off providers add")
    answer = typer.prompt("Reviewer number or ID", err=True, type=str)
    if answer.isdigit() and 1 <= int(answer) <= len(choices):
        answer = choices[int(answer) - 1]
    if answer not in choices:
        raise config.ConfigError("Choose one of the listed reviewers")
    extras: list[str] = []
    if host:
        more = typer.prompt("Additional IDs separated by commas", default="", err=True)
        extras = [v.strip() for v in more.split(",") if v.strip()]
    return answer, extras


@app.command("add")
def add(
    provider: str = typer.Option("", "--provider"),
    name: str = typer.Option("", "--name", help="Optional local name. Generated if omitted."),
    model: str = typer.Option("", "--model"),
    url: str = typer.Option("", "--url"),
    key_ref: str = typer.Option("", "--key-ref", help="Existing credential reference only."),
    upstream: str = typer.Option("", "--upstream"),
    executable: str = typer.Option("", "--executable"),
) -> None:
    """Connect a subscription CLI or compatible API. Use setup for masked key entry."""
    try:
        connect(provider, name, model, url, key_ref, upstream, executable)
    except FAILURES as exc:
        _error(exc)


def connect(
    provider: str,
    name: str,
    model: str,
    url: str,
    key_ref: str,
    upstream: str,
    executable: str,
    *,
    managed: bool = False,
    confirm: Callable[[str], bool] | None = None,
    pending_key: str | None = None,
) -> bool:
    presets = providers.connections()
    options = [*config.ADAPTERS, *presets]
    provider = provider or typer.prompt("Provider (" + ", ".join(options) + ")")
    if provider not in options:
        raise config.ConfigError("Choose " + ", ".join(options))
    path = config.global_path(os.environ)
    previous = installer.before(path)
    settings = config.load_file(path)
    name = name or discovery.reviewer_name(provider, settings)
    config.check_name(name)
    if (
        name in registry.default_lenses()
        or name == registry.DEFAULT_ENDPOINT_NAME
        or any(
            name in settings.get(k, {}) for k in ("runners", "lenses", "models", "endpoints")
        )
    ):
        raise config.ConfigError("That ID is in use. Pick a different reviewer ID")
    model = model or typer.prompt(
        "Exact model ID",
        default=(installer.DEFAULT_CLAUDE_MODEL if provider == "claude" else None),
    )
    if provider in config.ADAPTERS:
        if url or key_ref or upstream:
            raise config.ConfigError("Subscription accounts use the CLI sign-in only")
        exe = executable or discovery.detected().get(provider, "")
        if not exe or not Path(exe).is_absolute() or not os.access(exe, os.X_OK):
            raise config.ConfigError("Install the CLI first or use --executable /absolute/path")
        settings.setdefault("runners", {})[name] = {
            "adapter": provider,
            "executable": exe,
            "model": model,
        }
        spec = {"runner": name}
    else:
        if executable:
            raise config.ConfigError("API accounts use --url")
        base, ref = presets[provider]
        if base and url and url != base:
            raise config.ConfigError("For your own URL choose generic or litellm")
        base = base or url or typer.prompt("Base URL")
        reference = key_ref or ref or typer.prompt("Reference only, e.g. env:MODEL_KEY")
        config._check_key_ref("credential", reference)
        settings.setdefault("endpoints", {})[name] = {
            "profile": provider if provider in providers.PROFILES else "generic",
            "url": base,
            "api_key_ref": reference,
        }
        settings.setdefault("models", {})[name] = {
            "model": model,
            "endpoint": name,
            **({"upstream_model": upstream} if upstream else {}),
        }
        spec = {"route": name}
    settings.setdefault("lenses", {})[name] = spec
    settings.setdefault("reviewer_selection", {})[name] = "ask"
    selected = panel.dispatch_plan({**settings, "panel": [name]})
    config.model_route(settings, selected.lenses)
    row = next(r for r in rows(settings) if r["id"] == name)
    summary = display(row)
    if managed:
        summary += "\nAdd a Keychain item and reset all permissions and access indicators."
    if confirm is not None:
        if not confirm(summary):
            return False
    else:
        typer.echo(summary)
        if access.terminal() and not typer.confirm("Save this reviewer"):
            return False
    if managed:
        endpoint = config.endpoints(settings)[name]
        accounts.secure(config.destination(endpoint))
        if pending_key is None:
            with menu.input_panel("Enter API key  ·  hidden input  ·  leave blank to cancel"):
                pending_key = accounts.masked()
        accounts.store(path, previous, settings, endpoint, pending_key)
    else:
        installer.save(path, previous, settings)
    if confirm is None:
        typer.echo(f"Access unchecked. Try gloves-off review --reviewer {name} --preview")
    return True


@app.command("default")
def default(
    host: str = typer.Option(..., "--host", prompt="Host"), reviewer: str = typer.Argument("")
) -> None:
    """Save an independent subscription default for this host."""
    try:
        reviewer = reviewer or typer.prompt("Subscription reviewer ID")
        save_default(host, reviewer)
        typer.echo(f"{host} now uses {reviewer}. Access unchecked.")
    except FAILURES as exc:
        _error(exc)


def save_default(host: str, reviewer: str) -> None:
    path = config.global_path(os.environ)
    previous = installer.before(path)
    settings = config.load_file(path)
    settings.setdefault("host_reviewers", {})[host] = reviewer
    selected = panel.select(settings, settings, host, (), None, None, ())
    (lens,) = panel.dispatch_plan(selected).lenses
    if lens.transport not in hosts.RIVAL_TRANSPORTS:
        raise config.ConfigError("Host defaults require an independent subscription")
    installer.save(path, previous, settings)


async def simulate() -> str:
    """Use the real capture, parser and report writer with no external provider."""

    async def fake(**kwargs: Any) -> transport.RawResponse:
        finding = {
            "claim": "add subtracts its second argument",
            "severity": "HIGH",
            "confidence": "high",
            "failure_scenario": "add(4, 2) returns 2 instead of 6",
            "anchor": {"kind": "code", "file": "app.py", "start": 2, "end": 2},
        }
        return transport.RawResponse(
            json.dumps({"findings": [finding]}), kwargs["model"], transport.Usage()
        )

    with tempfile.TemporaryDirectory(prefix="glovesoff-demo-") as raw:
        repo = Path(raw) / "example"
        repo.mkdir()
        doctor._fixture(repo)
        (repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
        outcome = await review.review(
            repo,
            kind="diff",
            lens_call=fake,
            settings={"panel": [registry.DEFAULT_LENSES[0].name]},
            run_root=Path(raw) / "evidence",
        )
        data = json.loads((outcome.run_dir / "report.json").read_bytes())
        claim = data["findings"][0]["claim"]
        line = (repo / "app.py").read_text().splitlines()[1].strip()
        return (
            f"Simulated review · app.py:2 · {claim}\n"
            f"Evidence   {line}\nHost check   add(4, 2) gives {4 - 2}, expected {4 + 2}.\n"
            "Confirmed. Restore addition and add a test with two positive numbers."
        )


def demo() -> None:
    """Try a simulated review using a temporary example. No login, network or usage."""
    try:
        typer.echo(asyncio.run(simulate()))
    except FAILURES as exc:
        _error(exc)
    typer.echo("Next   gloves-off setup")


@dataclass
class Proposal:
    plan: installer.Plan
    settings: dict[str, Any]
    host: str | None
    lens: registry.Lens | None
    runtime: pi_runtime.Runtime | None
    tools: pi_install.Toolchain | None
    missing: str
    download: bool
    policy: str = "pin"
    save_policy: bool = False

    def apply(self, *, native: bool = False, quiet: bool = False) -> list[str]:
        if self.download and not native:
            assert self.tools is not None
            try:
                pi_install.main(tools=self.tools, quiet=quiet)
            except subprocess.CalledProcessError as exc:
                if not quiet:
                    raise
                raise installer.SetupError(
                    f"Pi installation failed. {Path(exc.cmd[0]).name} exited with "
                    f"status {exc.returncode}.\nRetry or choose Save with Native."
                ) from exc
            finally:
                # Even a failed install can have changed the files on disk.
                if _display.get() is not None:
                    _display.set(_SetupDisplay())
        count = len(self.plan.notes)
        if self.plan.lines():
            installer.apply(self.plan)
        if self.save_policy and self.lens and self.plan.config_path:
            path = self.plan.config_path
            model_updates.save(self.lens.name, self.policy, installer.before(path),
                               expected=self.settings["runners"][self.lens.runner])
        return self.plan.notes[count:]


def prepare(
    selected: tuple[str, ...],
    claude_model: str | None,
    codex_model: str | None,
    force: bool,
    interactive: bool,
    offline: bool,
    with_pi: bool,
    reviewer: str | None,
    *,
    agent: str | None = None,
    model: str | None = None,
    policy: str | None = None,
    guided: bool = False,
    selections: Mapping[str, str] | None = None,
) -> Proposal:
    """Build the same review and installation proposal for both setup interfaces."""
    plan = installer.plan(
        os.environ,
        home=Path.home(),
        hosts=selected,
        claude_model=claude_model,
        codex_model=codex_model,
        force=force,
    )
    assert plan.config_path
    settings = config.load_file(plan.config_path)
    active_updates = model_updates.active(settings, os.environ)
    settings = model_updates.effective(settings, os.environ)
    for key, values in plan.config_additions.items():
        settings.setdefault(key, {}).update(values)
    if selections:
        plan.config_additions["reviewer_selection"] = dict(selections)
        settings.setdefault("reviewer_selection", {}).update(selections)
    clients = hosts.registry(settings)
    active = list(selected) or [
        name for name, h in clients.items() if h.executable and shutil.which(h.executable)
    ]
    host = agent or (active[0] if len(active) == 1 else "codex" if "codex" in active else None)
    if reviewer and not host:
        raise config.ConfigError("Select a host with --host")
    chosen = reviewer or (clients[host].reviewer if host else "")
    if reviewer and host:
        settings.setdefault("host_reviewers", {})[host] = reviewer
    lens = None
    save_policy = False
    mode = "pin"
    candidates = panel.catalog(settings)
    if (guided and not reviewer and chosen in candidates
            and (panel.mode(settings, candidates[chosen]) == "off"
                 or panel.unavailable(candidates[chosen])
                 or candidates[chosen].family in
                 panel.with_exclusions(settings)["drop_families"])):
        chosen = ""
    if host and chosen in candidates:
        base = candidates[chosen]
        fresh = base.runner in plan.config_additions.get("runners", {})
        # New accounts follow the CLI's own list where Gloves Off can read one.
        follow = "release" if base.transport in model_updates.RELEASES_ONLY else "catalog"
        default = follow if guided and fresh and model_updates.product(base.model) else "pin"
        mode = policy or active_updates.get(model_updates.key(base), {}).get("mode", default)
        if model or policy:
            if not base.runner or any(
                peer.name != chosen and peer.runner == base.runner
                for peer in panel.catalog(settings).values()
            ):
                raise config.ConfigError("Shared runner. Connect a separate reviewer.")
            spec = dict(settings["runners"][base.runner], model=model or base.model)
            config.check_runner_spec(base.runner, spec)
            if mode != "pin" and not model_updates.product(spec["model"]):
                mode = "pin"
            if mode == "release":
                spec["model"] = model_updates.latest(
                    spec["model"], model_updates.RELEASES[spec["adapter"]]
                )
            settings["runners"][base.runner] = spec
            plan.config_additions.setdefault("runners", {})[base.runner] = spec
        save_policy = bool(model or policy or (fresh and mode != "pin"))
        selection = panel.select(settings, settings, host, (), None, None, ())
        (lens,) = panel.dispatch_plan(selection).lenses
        if lens.transport not in hosts.RIVAL_TRANSPORTS:
            raise config.ConfigError("Select a subscription rival")
        if not Path(lens.executable).is_file() or not os.access(
            lens.executable, os.X_OK
        ):
            raise config.ConfigError(
                f"Needs setup · restore the CLI for {lens.name} or choose another"
            )
        if "panel" not in settings:
            plan.panel = [lens.name]
        if reviewer:
            plan.config_additions["host_reviewers"] = {host: reviewer}
    elif reviewer:
        raise config.ConfigError("Unknown reviewer. Run gloves-off providers add")
    runtime = display_runtime()
    can_use_pi = bool(lens and pi_engine.eligible(lens))
    tools, missing = None, ""
    if not offline and not runtime and (with_pi or can_use_pi):
        tools, missing = pi_install.available_tools()
    if with_pi and missing:
        raise config.ConfigError(missing)
    download = bool(tools and (with_pi or (interactive and can_use_pi)))
    return Proposal(plan, settings, host, lens, runtime, tools, missing, download,
                    mode, save_policy)


def setup(
    selected: tuple[str, ...],
    claude_model: str | None,
    codex_model: str | None,
    force: bool,
    dry_run: bool,
    offline: bool,
    with_pi: bool,
    reviewer: str | None,
) -> None:
    try:
        if offline and with_pi:
            raise config.ConfigError("Cannot combine --offline with --with-pi")
        interactive = access.terminal() and not dry_run
        native = False
        while True:
            proposal = prepare(
                selected, claude_model, codex_model, force, interactive, offline,
                with_pi, reviewer,
            )
            plan, settings, host = proposal.plan, proposal.settings, proposal.host
            lens, runtime = proposal.lens, proposal.runtime
            missing, download = proposal.missing, proposal.download
            can_use_pi = bool(lens and pi_engine.eligible(lens))
            for note in plan.notes:
                typer.echo(note)
            if lens:
                typer.echo(
                    f"Review from {host} · independent {lens.name} · {lens.model} · "
                    f"subscription via {lens.runner}"
                )
                if lens.transport == "claude_cli" and not can_use_pi:
                    typer.echo(
                        "Keep this alias or add an exact model with gloves-off providers add "
                        "--provider claude --name claude_exact"
                    )
            else:
                typer.echo(
                    "No independent default available. Connect a provider or try the demo."
                )
            for line in plan.lines():
                typer.echo(("Would " if dry_run else "") + line)
            if download:
                typer.echo("Download stock Pi and its adapter from npm and GitHub.")
            elif runtime and can_use_pi:
                typer.echo("Reuse installed stock Pi.")
            elif lens:
                typer.echo(
                    "Native on the same account. "
                    + (missing or pi_engine.native_reason(lens, runtime, "auto"))
                )
            typer.echo("No review or sign-in check during setup.")
            if not interactive:
                break
            action = typer.prompt(
                "Use setup / change / connect / demo / cancel"
                + (" / native" if download else ""),
                default="use",
            ).lower()
            if action == "demo":
                demo()
                return
            if action == "connect":
                add("", "", "", "", "", "", "")
                return
            if action == "change" and host:
                for row in rows(settings):
                    if (
                        row["billing"] == "subscription"
                        and row["family"] != hosts.get(settings, host).family
                    ):
                        typer.echo(display(row))
                reviewer = typer.prompt("Subscription reviewer ID")
                continue
            if action == "native" and download and not with_pi:
                native = True
            elif action != "use":
                typer.echo("Cancelled. No setup changes.")
                return
            break
        if dry_run:
            return
        for message in proposal.apply(native=native):
            typer.echo(message)
        if not plan.lines() and not (download and not native):
            typer.echo("Nothing to change.")
        if lens:
            typer.echo(
                f"Configured · sign-in and model access unchecked. Restart {host} and "
                f"try gloves-off review --host {host} --preview"
            )
        else:
            typer.echo("Needs setup · run gloves-off providers add or gloves-off demo")
    except FAILURES as exc:
        _error(exc)
