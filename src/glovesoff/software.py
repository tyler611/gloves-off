"""The software commands and setup page share one preview and one confirmation."""

from __future__ import annotations

from importlib.metadata import version as installed_version

import httpx
import typer

from glovesoff import config, menu, onboarding, pi_runtime, updates, wiring

CHOICE = ("software", "Software updates", "Update Gloves Off or Pi · roll back offline")
DONE = "Software switched. Reopen setup or restart any coding hosts."
MENU = [
    ("app", "Check Gloves Off updates", "Includes a compatible Pi update if installed"),
    ("pi", "Check Pi updates", "Keep this Gloves Off version · install Pi if absent"),
    ("rollback", "Roll back", "Restore the previous software pair offline"),
]


def current() -> str:
    engine = onboarding.display_runtime()
    return f"Gloves Off {installed_version('gloves-off')}  ·  " + (
        f"Pi {pi_runtime.VERSION}" if engine else "Native (Pi unavailable)"
    )


def version() -> None:
    """Show the running software without accessing GitHub."""
    typer.echo(current())


def problem(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPError):
        return "Unable to reach GitHub. No update verified. Try again later."
    if isinstance(exc, (ValueError, config.ConfigError)):
        return wiring.sanitize_error(str(exc))
    return "Software verification failed. Check the install and saved settings."


def execute(kind: str, check: bool) -> None:
    try:
        plan = updates.preview(kind)
        typer.echo("\n".join(map(menu.clean, plan.lines)))
        if check or not plan.change:
            return
        if typer.confirm(
            "Roll back now?" if kind == "rollback" else "Apply this update?", default=False
        ):
            updates.apply(plan)
            typer.echo(DONE)
            refresh_plugins()
    except updates.ERRORS as exc:
        typer.echo(problem(exc), err=True)
        raise typer.Exit(1) from exc


def refresh_plugins() -> None:
    """Give every agent that has the Gloves Off plugin the version just installed.

    Run with the new `gloves-off` on PATH, not this process, which is still the old version.
    """
    import os
    import shutil
    import subprocess

    from glovesoff import plugins

    if not plugins.installed(os.environ):
        return
    executable = shutil.which("gloves-off")
    if executable is None:
        typer.echo("Run gloves-off install to refresh your agents' Gloves Off plugin.",
                   err=True)
        return
    result = subprocess.run([executable, "install", "--installed"], check=False)
    if result.returncode == 0:
        return
    # An older version restored by a rollback predates `gloves-off install` and cannot run
    # this plugin's server, so leaving the plugin would break every agent. Remove it with
    # this process instead; the older version's own setup restores its skill copies.
    for line in plugins.remove(os.environ):
        typer.echo(line, err=True)
    typer.echo("Run gloves-off setup to restore that version's skill copies.", err=True)


def update(
    component: str = typer.Argument("gloves-off", help="gloves-off or pi"),
    check: bool = typer.Option(False, "--check", help="Read release metadata only."),
) -> None:
    """Preview an official release. Confirm before downloading software."""
    if component not in ("gloves-off", "glovesoff", "pi"):
        raise typer.BadParameter("Choose gloves-off or pi")
    execute("pi" if component == "pi" else "app", check)


def rollback(
    check: bool = typer.Option(False, "--check", help="Preview without switching."),
) -> None:
    """Restore retained software offline. Keep your current settings and history."""
    execute("rollback", check)


def screen() -> bool:
    """Return True to exit the old setup process after a successful switch."""
    while True:
        kind = menu.choose(
            "Software updates",
            MENU,
            current(),
            summary=["Checks run only when selected. Confirm before installing."],
        )
        if not kind:
            return False
        back = kind == "rollback"
        try:
            menu.progress("Checking local rollback…" if back else "Checking GitHub releases…")
            plan = updates.preview(kind)
            action = "Roll back" if back else "Apply update"
            confirmed = menu.message(
                "Previous software" if back else "Update preview",
                "\n".join(plan.lines),
                accept=action if plan.change else "",
                back="Cancel" if plan.change else "Back",
            )
            if confirmed and plan.change:
                menu.progress(
                    "Checking retained software…" if back else "Staging and testing software…"
                )
                updates.apply(plan)
                with menu.suspended():
                    refresh_plugins()
                menu.message("Software changed", DONE, back="Exit setup")
                return True
        except updates.ERRORS as exc:
            menu.message("Software updates", problem(exc))
