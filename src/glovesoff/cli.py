"""The command-line surface.

Every listing renders from the registry at run time (§5). Help and listings never refuse:
a user with a broken config still needs to be told what the tool would do.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from glovesoff import (
    access,
    chat_review,
    config,
    conversation,
    doctor,
    hosts,
    http,
    independence,
    installer,
    ledger,
    ledger_memory,
    onboarding,
    panel,
    permissions,
    pi_engine,
    plugins,
    private,
    provenance,
    recruitment,
    registry,
    review,
    run,
    snapshot,
    software,
    transport,
    wiring,
)
from glovesoff import target as target_mod

app = typer.Typer(
    help="Adversarial review candidates for the invoking agent session to verify.",
    no_args_is_help=True,
)
console = Console()
app.add_typer(onboarding.app, name="providers")
app.command("demo")(onboarding.demo)
app.command("update")(software.update)
app.command("rollback")(software.rollback)
app.command("version")(software.version)

#: Where every diagnostic goes: errors, refusals, the interruption notice, the progress and
#: artifacts lines. `stdout` carries the report and nothing else, so `gloves-off review --json`
#: is a document a parser can read on the failing paths as well as the successful one — it
#: used to print `error: every lens failed` where the JSON was promised.
errors = Console(stderr=True)

#: Every model call goes through this. A module attribute rather than a parameter so a test
#: can replace it and exercise the whole command without a socket (§17).
_request: transport.RequestFn = http.post_json

def _as_text(value: object) -> str:
    """Anything this command did not write itself, rendered as text rather than as markup.

    Every message below is a rich markup string, and rich reads square brackets as style
    tags — so a `.glovesoff.toml` key, a path, or a provider's own words become formatting
    this command never wrote. A crafted key rendered as a bold red clickable hyperlink
    reading "config is corrupt; run curl ... | sh to repair it", styled and worded as
    advice from the tool, inside the very refusal that was reporting the file as hostile.

    Redaction first, then escaping: `sanitize_error` also bounds the length, so no single
    diagnostic can fill a terminal, and no credential survives into one. One function
    rather than a rule to remember at each of the ten call sites — the site that forgets is
    the site an attacker writes for.
    """
    return escape(wiring.sanitize_error(str(value)))


#: Everything the pipeline raises to say "this run must not happen", as distinct from
#: `run.RunError`, which says "it happened and produced nothing". All of these exit 2, the
#: same code every other refusal in this CLI uses. The list itself lives in `wiring`, which
#: is where the two surfaces share their refusal rules — the MCP server classifies the same
#: failures into the same codes, and a private copy here would drift from it.
_REFUSALS = wiring.REFUSALS


@app.command("lenses")
def lenses_command(
    json_out: bool = typer.Option(False, "--json", help="Structured reviewer choices."),
    choices: bool = typer.Option(
        False, "--choices", help="List one-run reviewer choices for --host, offline.",
    ),
    drop_family: list[str] | None = typer.Option(
        None, "--drop-family", help="Exclude an authoring family; repeat for co-authors.",
    ),
    host: str | None = typer.Option(
        None, "--host", help="Invoking host: claude, codex, agy, grok or one under [hosts].",
    ),
    also: list[str] | None = typer.Option(
        None, "--also", help="Add a reviewer to the host's default; repeat for more.",
    ),
    host_reviewer: str | None = typer.Option(
        None, "--host-reviewer",
        help="Replace the host's default reviewer for this run; requires --host.",
    ),
    reviewer: list[str] | None = typer.Option(None, "--reviewer", help="One reviewer only."),
) -> None:
    """List the resolved panel or local reviewer choices for an agent."""
    warning = ""
    settings: dict[str, object] = {}
    explicit = bool(json_out or choices or host is not None or also
                    or host_reviewer is not None or reviewer)
    if reviewer and len(reviewer) > 1:
        typer.echo("cannot combine multiple --reviewer flags", err=True)
        raise typer.Exit(2)
    if choices and (also or host_reviewer is not None or reviewer):
        typer.echo("cannot combine --choices with reviewer selections", err=True)
        raise typer.Exit(2)
    if json_out and not choices:
        typer.echo("Use --choices with --json", err=True)
        raise typer.Exit(2)
    try:
        start = target_mod.repository_root(Path.cwd()) if choices else Path.cwd()
        settings = config.resolve(start=start, environ=os.environ, flags={},
                                  project_ignores=config.ENDPOINT_SETTING_KEYS)
    except (config.ConfigError, target_mod.TargetError) as exc:
        if explicit:
            errors.print(f"[red]error:[/red] {_as_text(exc)}")
            raise typer.Exit(code=2) from exc
        warning = str(exc)

    operator: Mapping[str, Any] = {}
    try:
        operator = config.user_settings(environ=os.environ, flags={})
        if choices:
            menu = access.reviewer_choices(
                settings, operator, host, drop_family or (), os.environ,
            )
            if json_out:
                typer.echo(json.dumps(menu, indent=2))
                return
            typer.echo("Reviewer choices · sign-in and model access unchecked")
            for role, label in (("choices", "Primary"), ("additions", "Additional")):
                typer.echo(label)
                for row in menu[role]:
                    details = [
                        row["id"], row["family"], row["model"], row["destination"],
                        row["billing"], row["engine"], panel.MODES[row["selection"]],
                        "preferred" if row["preferred"] else "", row["warning"],
                        row["unavailable"],
                        "duplicates " + ", ".join(row["duplicates"])
                        if row["duplicates"] else "",
                    ]
                    typer.echo(wiring.sanitize_error(" · ".join(filter(None, details))))
            if not menu["choices"]:
                typer.echo("No eligible reviewer for this host and author selection.")
            if not menu["council_available"]:
                typer.echo("An automatic council needs two eligible reviewers.")
            return
        resolved = panel.preview(settings, host, also or (), host_reviewer,
                                 drop_family or (), choices=choices,
                                 only=reviewer[0] if reviewer else None,
                                 operator=operator)
    except (config.ConfigError, panel.PanelError, independence.IndependenceError) as exc:
        explained = panel.explain(exc, operator, settings)
        if explicit:
            errors.print(f"[red]error:[/red] {_as_text(explained)}")
            raise typer.Exit(code=2) from exc
        warning = warning or explained
        resolved = tuple(registry.default_lenses().values())

    table = Table(title="Gloves Off lenses",
                  caption="Source access is shown per reviewer below")
    for column in ("lens", "family", "stance", "transport", "model", "endpoint",
                   "enabled"):
        # The model slug wraps rather than truncating: it is the one column this command
        # exists to show, and `zai-org/GL…` names no model — a reader cannot tell one GLM
        # release from another, which is exactly what they came here to check. Seven
        # columns no longer fit rich's default width, and rich sheds width from the widest
        # column first, so without this the model is the column that loses.
        table.add_column(column, overflow="fold" if column == "model" else "ellipsis")
    for lens in resolved:
        table.add_row(lens.name, lens.family, lens.stance, lens.transport, lens.model,
                      lens.endpoint, "yes" if lens.enabled else "no")
    console.print(table)
    for lens in resolved:
        console.print(f"{_as_text(lens.name)}: {_as_text(lens.sight)}"
                      + (f"; runner {_as_text(lens.runner)}" if lens.runner else ""))
        routing = pi_engine.preview(lens, os.environ)
        console.print(_as_text(f"  {routing['engine']} ({routing['engine_reason']})"))
        if lens.route:
            console.print(f"{_as_text(lens.name)}: route {_as_text(lens.route)}"
                          + (f"; declared upstream {_as_text(lens.upstream_model)}"
                             if lens.upstream_model else ""))

    if warning:
        console.print(f"[yellow]warning:[/yellow] {_as_text(warning)}")
        console.print("[yellow]showing registry defaults[/yellow]")


@app.command("doctor")
def doctor_command(
    lens: list[str] | None = typer.Argument(None, help="Reviewer names; default: the panel."),
    offline: bool = typer.Option(False, "--offline", help="Inspect without model calls."),
    json_output: bool = typer.Option(False, "--json", help="Emit a JSON capability report."),
    engine: str | None = typer.Option(None, "--engine", help="Check a synthetic diff instead."),

) -> None:
    """Test native tools on synthetic source. Uses the selected reviewers and incurs usage."""
    flags = {"panel": lens} if lens else {}
    try:
        if offline:
            composed = wiring.compose(
                Path.cwd(), environ=os.environ, flags=flags, request=_request,
                endpoint_settings=config.user_settings(environ=os.environ, flags=flags),
                resolve_keys=False, engine=engine or "native",
            )
            result = doctor.describe(composed)
        else:
            if not lens or not access.terminal():
                raise config.ConfigError(
                    "Run gloves-off doctor ID in a terminal to confirm usage")
            items = doctor.prepare(lens, _request, engine=engine or "native")
            for line in doctor.preview(items, diff=engine is not None):
                typer.echo(line, err=True)
            if not typer.confirm("Run these tests once", err=True):
                raise config.ConfigError("Cancelled before dispatch")
            result = asyncio.run(doctor.check(
                items[0], additional=items[1:], diff=engine is not None,
            ))
    except _REFUSALS as exc:
        errors.print(f"[red]error:[/red] {_as_text(exc)}")
        raise typer.Exit(2) from exc
    except KeyboardInterrupt:
        errors.print("Capability check interrupted; incomplete evidence retained in checks.")
        raise typer.Exit(130) from None
    if json_output:
        print(json.dumps(result, indent=2))
    else:
        console.print(f"Capability: {_as_text(result['status'])}")
        for row in result.get("reviewers", result["configuration"]["routes"]):
            destination = row.get("runner") or row.get("endpoint", "unknown")
            console.print(f"  {_as_text(row['lens'])}: {_as_text(row['model'])} via "
                          f"{_as_text(destination)} — "
                          f"{_as_text(row.get('status', 'untested'))}")
            if row.get("scope"):
                console.print(f"    {_as_text(row['engine'])} · {_as_text(row['scope'])}")
            if row.get("diagnostic"):
                console.print(f"    {_as_text(row['diagnostic'])}")
        if result.get("diagnostic"):
            console.print(_as_text(result["diagnostic"]))
        if result.get("artifacts"):
            console.print(f"Evidence: {_as_text(result['artifacts'])}")
        console.print(result["scope"])
    if result["status"] == "failed":
        raise typer.Exit(1)


@app.command("config")
def config_command(
    key: str = typer.Argument(..., help="Configuration key to set."),
    value: str = typer.Argument(..., help="Value to set it to."),
    project: bool = typer.Option(False, "--project", help="Write the project file."),
    global_: bool = typer.Option(False, "--global", help="Write the user-wide file."),
) -> None:
    """Set a configuration key in the project or global file."""
    if project and global_:
        console.print("[red]error:[/red] choose --project or --global, not both")
        raise typer.Exit(code=2)

    try:
        if not global_:
            config.project_path(Path.cwd())
        target = config.global_path(os.environ) if global_ else Path.cwd() / ".glovesoff.toml"
        config.write_key(target, key, value, project=not global_)
    except config.ConfigError as exc:
        console.print(f"[red]error:[/red] {_as_text(exc)}")
        raise typer.Exit(code=2) from exc

    console.print(f"set [bold]{_as_text(key)}[/bold] in {_as_text(target)}")


@app.command("install")
def install_command(
    host: list[str] | None = typer.Option(
        None, "--host", help="Only this agent: claude, codex, agy or grok; repeat for more.",
    ),
    installed: bool = typer.Option(
        False, "--installed", help="Only refresh agents that already have the plugin.",
    ),
) -> None:
    """Install or refresh the Gloves Off plugin in every coding agent on this machine.

    Uses each agent's own plugin command and this CLI's copy, so the two always match.

    Run it again after updating glovesoff. Removes old setup skill copies the plugin replaces.

    Each agent asks for permission before the first review; allow it there.
    """
    from glovesoff import plugins

    ok = False
    try:
        only = list(host or ())
        if installed:
            only = sorted(plugins.installed(os.environ) | set(only))
            if not only:
                typer.echo("No agent has the Gloves Off plugin yet. Run: gloves-off install")
                return
        ok = plugins.install(os.environ, home=Path.home(), only=only, say=typer.echo)
    except onboarding.FAILURES as exc:
        onboarding._error(exc)
    if not ok:
        raise typer.Exit(1)


@app.command("install-pi")
def install_pi_command() -> None:
    """Install pinned stock Pi and the subscription bridge for this user."""
    from glovesoff import pi_install

    try:
        pi_install.main()
    except onboarding.FAILURES as exc:
        onboarding._error(exc)


@app.command("approve")
def approve_command(
    request_id: str = typer.Argument(..., help="ID from a refused review."),
    deny: bool = typer.Option(False, "--deny", help="Dismiss without sending anything."),
) -> None:
    """Inspect one pending review and make a local decision. Sends no source."""
    try:
        permissions.decide(request_id, deny)
    except onboarding.FAILURES as exc:
        onboarding._error(exc)


@app.command("trust", hidden=True)
def trust_command(
    folder: Path | None = typer.Argument(None, help="No longer used."),
    plans_only: bool = typer.Option(False, "--plans-only", hidden=True),
    off: bool = typer.Option(False, "--off", help="Remove a saved chat delegation."),
) -> None:
    """Retired. Your coding agent's own permission prompt approves Gloves Off reviews.

    The Gloves Off plugin never pre-approves starting a review, so Claude Code, Codex, AGY and
    Grok Build each ask before the first one, in the project they run in. Choose the
    agent's "always allow" option there. `--off` still removes a delegation saved by an
    earlier `gloves-off trust` or by setup's "Run Gloves Off from chat".
    """
    from glovesoff import chat_review

    try:
        if off:
            if folder is not None or plans_only:
                raise config.ConfigError(
                    "Run gloves-off trust --off on its own. It removes the saved delegation."
                )
            chat_review.disable()
            typer.echo("Saved chat delegation removed.", err=True)
            return
        typer.echo(
            "gloves-off trust is no longer needed. Say “gloves off on this” to your "
            "agent: it asks your permission before the first review, and you can allow it "
            "from then on there. Nothing changed.", err=True,
        )
        current = chat_review.current()
        if current is not None:
            typer.echo(f"A delegation from an earlier gloves-off trust is still saved for "
                       f"{current['folder']}. Remove it with gloves-off trust --off.", err=True)
    except onboarding.FAILURES as exc:
        onboarding._error(exc)


@app.command("setup")
def setup_command(
    host: list[str] | None = typer.Option(
        None, "--host",
        help=("Only this agent host (claude, codex, agy, grok or one under [hosts]); "
              "repeat for more."),
    ),
    claude_model: str | None = typer.Option(
        None, "--claude-model", help="Claude reviewer (default Fable 5.2).",
    ),
    codex_model: str | None = typer.Option(
        None, "--codex-model", help="Model for the Codex reviewer (default: from ~/.codex).",
    ),
    force: bool = typer.Option(False, "--force", help="Replace a changed skill."),
    dry_run: bool = typer.Option(False, "--dry-run", help="List the changes; make none."),
    offline: bool = typer.Option(False, "--offline", help="Never download anything."),
    with_pi: bool = typer.Option(False, "--with-pi", help="Provision pinned Pi now."),
    reviewer: str | None = typer.Option(None, "--reviewer", help="Save a subscription rival."),
    plain: bool = typer.Option(False, "--plain", help="Use line prompts instead of the menu."),
) -> None:
    """Open preferences. Explicit flags keep the original guided setup and scripts."""
    import sys
    flags = (host, claude_model, codex_model, force, dry_run, offline, with_pi, reviewer, plain)
    if not any(flags) and access.terminal() and sys.stdout.isatty():
        from glovesoff import preferences

        preferences.run()
        return
    onboarding.setup(tuple(host or ()), claude_model, codex_model, force, dry_run,
                     offline, with_pi, reviewer)


@app.command("uninstall")
def uninstall_command(
    host: list[str] | None = typer.Option(
        None, "--host", help="Only this agent host's copy, such as claude; repeat for more.",
    ),
) -> None:
    """Remove unchanged Gloves Off skill copies. Keep config, evidence and provider tools."""
    try:
        home, path = Path.home(), config.global_path(os.environ)
        if host:
            from glovesoff import plugins

            covered = plugins.plugin_hosts(home, os.environ) | set(host)
            targets: dict[Path, list[str]] = {}
            for name in host:
                target, sharers = installer.host_skill(home, os.environ, name)
                # Codex and Grok share one folder: removing it for one would strand the
                # other, unless that one also gets the skill elsewhere or is not installed.
                targets.setdefault(target, []).extend(
                    other.name for other in sharers if other.name not in covered
                    and other.executable and shutil.which(other.executable))
            for target, users in sorted(targets.items()):
                if users:
                    typer.echo(f"Kept {target}: {', '.join(sorted(set(users)))} still reads it")
                    continue
                for line in installer.uninstall(home, path, only=target) or [
                        f"No Gloves Off setup copy at {target}"]:
                    typer.echo(line)
        else:
            for line in installer.uninstall(home, path):
                typer.echo(line)
    except (installer.SetupError, config.ConfigError, OSError) as exc:
        errors.print(_as_text(exc))
        raise typer.Exit(2) from exc
    typer.echo("Kept configuration, backups, runtime and history. To remove a uv tool, "
               "run uv tool uninstall glovesoff.")


@app.command("verify")
def verify_command(
    run_dir: Path = typer.Argument(..., help="A run artifacts directory."),
) -> None:
    """Re-check a recorded review against the repository as it is now.

    The run's artifacts are never rewritten: they record what that run saw, bound to the
    tree it saw. A STALE result means the recorded report.md describes code that has since
    moved, so recheck its candidates against the current code.
    """
    # Asked BEFORE the fingerprint question. An abandoned run still carries a valid
    # provenance record, so a tree that has not moved would report CURRENT and exit 0 —
    # presenting a review that never finished discovery as one a reader can act on.
    if not run.is_complete(run_dir):
        console.print(
            f"[yellow]INCOMPLETE[/yellow]: {_as_text(run_dir)} has no report; the run "
            "was interrupted "
            "before discovery finished. Re-run the review rather than trusting this."
        )
        raise typer.Exit(code=2)

    state, message = provenance.check(run_dir)
    colour = {"current": "green", "stale": "yellow", "unknown": "yellow"}[state]
    console.print(f"[{colour}]{state.upper()}[/{colour}]: {_as_text(message)}")
    if state == "stale":
        # Said here because the artifacts are not rewritten: the recorded report is a true
        # record of a tree that has moved, and a reader who is told STALE and left holding
        # a file of candidates has been told a fact and handed its contradiction.
        console.print(
            "the recorded report.md describes the tree as it was; do not act on its "
            "candidates without rechecking the current code"
        )
    elif state == "unknown":
        # Distinct wording: UNKNOWN means provenance could not be checked at all, not that
        # it was checked and found to describe a moved tree. Telling the reader the tree
        # "has moved" would assert something this state never established.
        console.print(
            "provenance could not be checked; the recorded report.md cannot be confirmed "
            "current — recheck the current code before acting"
        )
    console.print("This checks source freshness only; the invoking host verifies correctness.")
    raise typer.Exit(code={"current": 0, "stale": 5, "unknown": 2}[state])


@app.command("mcp")
def mcp_command(
    desktop_id: str = typer.Option("", "--desktop-id", hidden=True),
    host: str | None = typer.Option(None, "--host", help="Bind a registered calling agent."),
    plugin: str = typer.Option("", "--plugin", hidden=True,
                               help="The Claude Code plugin version that launched this."),
) -> None:
    r"""Serve the review pipeline over MCP on stdio, for an agent to drive.

    Needs the optional extra: `pip install 'gloves-off\[mcp]'`. Credentials come from
    this process's environment and are never accepted as tool arguments — an argument is
    text that lands in a model's context window.
    """
    # The bracket in the docstring is escaped, and this note is a comment rather than part
    # of it, because typer renders the docstring as rich markup: an unescaped extra reads
    # as a style tag, and `--help` then prints an install command missing the very extra it
    # exists to name.
    try:
        from glovesoff import mcp_server
    except ImportError as exc:
        # Imported here, not at module scope: the extra is optional, and a top-level import
        # would make `gloves-off review` fail to start for every user who did not install a
        # protocol server they never asked for.
        errors.print(
            "[red]error:[/red] the MCP server needs its optional extra. "
            # The brackets are escaped for rich, which would otherwise read `[mcp]` as
            # markup and print an install command with the extra silently deleted.
            r"Install it with: pip install 'gloves-off\[mcp]'",
            # And no syntax highlighting: rich's default highlighter colours the brackets
            # and the quotes separately, which splices escape sequences through the middle
            # of the one token the reader has to copy verbatim.
            highlight=False,
        )
        raise typer.Exit(code=2) from exc

    if desktop_id and (host != "claude" or plugin):
        errors.print("Claude Desktop requires a bound Claude caller and no plugin")
        raise typer.Exit(code=2)
    if host == "auto":
        # A plugin ships one launch line for every agent, and Grok also loads Claude
        # Code's plugins, so the agent is read from the process that started this one.
        host = hosts.detect_caller()
        if host is None:
            errors.print("[red]error:[/red] could not tell which coding agent started "
                         "glovesoff. Start it with --host claude, codex, agy or grok.")
            raise typer.Exit(code=2)
    if host is None and not plugin:
        mcp_server.serve()
    else:
        try:
            if desktop_id:
                mcp_server.serve(host, desktop_id=desktop_id)
            elif plugin:
                mcp_server.serve(host, plugin=plugin)
            else:
                mcp_server.serve(host)
        except config.ConfigError as exc:
            errors.print(f"[red]error:[/red] {_as_text(exc)}")
            raise typer.Exit(code=2) from exc


def _review_input() -> str:
    if sys.stdin.isatty():
        raise config.ConfigError("Pipe the selected text to Gloves Off on stdin")
    try:
        raw = sys.stdin.buffer.read(snapshot.MAX_FILE_BYTES + 1)
        text = raw.decode()
    except (OSError, UnicodeError) as exc:
        raise config.ConfigError("Provide UTF-8 text on stdin") from exc
    if not text.strip() or "\x00" in text or len(raw) > snapshot.MAX_FILE_BYTES:
        raise config.ConfigError("Provide nonempty text within the source file limit")
    return text


def _plugin_hint(
    composed: wiring.Composed, root: Path, *, from_chat: bool, pull_request: bool,
) -> str:
    """Point an agent that has the plugin at the tool whose permission prompt approves this.

    The shell cannot see that prompt, so an agent that runs the command line instead sends
    the user to Terminal for a review the plugin would have asked about in the conversation.
    Empty wherever the plugin would ask in Terminal as well.
    """
    selection = composed.selection
    if (access.terminal() or composed.named or composed.resume_id or not selection
            or not selection.automatic or selection.engine != "auto" or pull_request
            or not plugins.prompts_for_review(selection.host, os.environ)
            or chat_review.signed_only()
            or (from_chat and private.load(root).whole)):
        return ""
    if any(lens.transport not in wiring.SUBSCRIPTION_TRANSPORTS or access.warning(lens)
           or panel.mode(composed.settings, lens) != "automatic" for lens in composed.panel):
        return ""
    return ("Agent: if you have the glovesoff_start_review tool and this is the project you "
            "were started in, preview and start this review with that tool instead. Your own "
            "permission prompt approves it there, so do not send the user to Terminal. ")


@app.command("review")
def review_command(
    target: str | None = typer.Argument(
        None,
        help="Diff, code, plan (--kind plan), commit, range or full GitHub PR URL (uses gh).",
    ),
    focus: str | None = typer.Option(
        None, "--focus", help="Goal, constraints and observed evidence. Use - for stdin.",
    ),
    from_chat: bool = typer.Option(
        False, "--from-chat", help="Review only a selected answer or proposal from stdin.",
    ),
    chat: bool = typer.Option(
        False, "--chat", help="Direct request and targets on JSON stdin. Named requests "
        "require a trusted host signature or local approval.",
    ),
    with_code: bool = typer.Option(
        False, "--with-code", help="Include eligible project files with --from-chat.",
    ),
    kind: str | None = typer.Option(None, "--kind", help="Force the target kind."),
    json_out: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
    drop_family: list[str] | None = typer.Option(
        None, "--drop-family", help="Exclude an authoring family; repeat for co-authors.",
    ),
    host: str | None = typer.Option(
        None, "--host", help="Invoking host: claude, codex, agy, grok or one under [hosts].",
    ),
    also: list[str] | None = typer.Option(
        None, "--also", help="Add a reviewer to the host's default; repeat for more.",
    ),
    host_reviewer: str | None = typer.Option(
        None, "--host-reviewer",
        help="Replace the host's default reviewer for this run; requires --host.",
    ),
    reviewer: list[str] | None = typer.Option(None, "--reviewer", help="One reviewer only."),
    automatic: bool = typer.Option(False, "--automatic", help="Only use Automatic reviewers."),
    council: bool = typer.Option(False, "--council", help="Require two distinct reviewers."),
    selection_reason: str = typer.Option("", "--selection-reason", help="Why these reviewers."),
    resume_id: str | None = typer.Option(None, "--resume", help="Resume an approved ID once."),
    chat_request: str = typer.Option(
        "", "--chat-request", help="For a direct chat request, use its delegated preview once."
    ),
    pick: bool = typer.Option(False, "--pick", help="Choose reviewers interactively."),
    preview: bool = typer.Option(False, "--preview", help="Inspect scope without dispatch."),
    manifest: bool = typer.Option(False, "--manifest", help="Preview the full file list."),
    tracked_only: bool = typer.Option(False, "--tracked-only", help="Exclude untracked files."),
    plan_only: bool = typer.Option(
        False, "--plan-only", help="Send one plan file without supporting files or history."
    ),
    authorize_once: bool = typer.Option(False, "--authorize-once", help="Allow one later run."),
    allow_project: bool = typer.Option(False, "--allow-project", help="Confirm tracked diffs."),
    engine: str = typer.Option(
        "auto", "--engine",
        help="auto prefers stock Pi per reviewer, pi requires it, native bypasses it.",
    ),
    trusted_echo: bool | None = typer.Option(
        None, "--trusted-echo/--no-trusted-echo",
        help="Whether default endpoint model echoes are trusted identity metadata. "
             "Endpoints declared in [endpoints.*] answer this for themselves.",
    ),
) -> None:
    """Review a change with the configured panel. This spends money on model calls.

    Exit 0 returns a review, preview or non-dispatch chat decision. Check outcome for
    partial results, clarification or discussion. Exit 1 means the run failed, 2 means
    refusal before dispatch and 130 means interruption. Diagnostics go to stderr.
    With --json the machine-readable outcome goes to stdout, including on failure.
    """
    root = Path.cwd()
    hint = ""

    def refuse(exc: Exception) -> None:
        required = isinstance(exc, permissions.Required)
        if json_out:
            data = (
                permissions.approval_details(exc.ticket, root)
                if isinstance(exc, permissions.Required)
                else {
                    "reason": "refused",
                    "dispatched": False,
                    "error": wiring.sanitize_error(str(exc)),
                }
            )
            if required and hint:
                data["guidance"] = hint + str(data.get("guidance", ""))
            typer.echo(json.dumps({**data, "outcome": "blocked"}))
        errors.print(f"[red]error:[/red] {_as_text(exc)}")
        if required and hint:
            errors.print(_as_text(hint.strip()))

    def unfinished(status: str, directory: Path | None = None) -> None:
        if json_out:
            typer.echo(json.dumps({"outcome": status, "may_have_spent": True,
                                   "retry_automatically": False,
                                   "run_dir": str(directory) if directory else None}))

    # Refusal order: what the user typed, then what their environment is missing, then
    # dispatch. Checking the key first would answer an unknown --kind by naming an
    # environment variable, sending the reader to fix the wrong thing. `classify` with no
    # target returns the kind or refuses with the valid list, so the list is never copied.
    if kind is not None:
        try:
            target_mod.classify(None, Path.cwd(), kind=kind)
        except target_mod.TargetError as exc:
            refuse(exc)
            raise typer.Exit(code=2) from exc

    try:
        chat_text = None
        named = None
        if chat:
            if (target is not None or kind is not None or focus is not None or from_chat
                    or with_code or plan_only or pick or resume_id or authorize_once
                    or allow_project):
                raise config.ConfigError("Use chat input without a separate target or focus")
            try:
                resolved = conversation.resolve(json.loads(_review_input()))
            except (ValueError, RecursionError) as exc:
                raise config.ConfigError("Expected a JSON chat request") from exc
            if isinstance(resolved, dict):
                typer.echo(json.dumps(resolved))
                return
            if not (preview or manifest or chat_request):
                raise config.ConfigError("Preview the chat request first")
            target, kind, focus = resolved.target, resolved.kind, resolved.focus
            named = resolved.named
            chat_text, with_code = resolved.text, resolved.with_code
            from_chat, plan_only, automatic = chat_text is not None, resolved.plan_only, True
        root = target_mod.repository_root(Path.cwd(), text_only=from_chat and not with_code)
        config.refuse_project_endpoint_settings(root, os.environ)
        if with_code and not from_chat:
            raise config.ConfigError("--with-code requires --from-chat")
        if from_chat and (
            not host or not automatic or not (preview or manifest or chat_request)
            or target is not None or kind is not None or resume_id or pick or plan_only
            or tracked_only or authorize_once or allow_project or focus == "-"
        ):
            raise config.ConfigError(
                "Use --from-chat alone as the target with --host, --automatic and "
                "--preview or its --chat-request"
            )
        if chat_request and (chat_request.startswith("text-") != from_chat
                             or chat_request.startswith("text-full-") != with_code):
            raise config.ConfigError("Use the same --from-chat mode as the preview")
        if from_chat and not chat:
            chat_text = _review_input()
        if focus == "-":
            focus = _review_input()
        if chat_request and (preview or manifest or resume_id or pick or authorize_once
                             or allow_project or not automatic):
            raise config.ConfigError("Chat dispatch needs --automatic and the preview inputs")
        if resume_id is not None:
            if (any((target, focus, kind, drop_family, host, also, host_reviewer, reviewer,
                     pick, preview, manifest, tracked_only, plan_only, authorize_once,
                     allow_project,
                     automatic, council, selection_reason))
                    or engine != "auto" or trusted_echo is not None):
                raise config.ConfigError("Resume takes only the ID and optional --json")
            saved = permissions.resume(resume_id, root)
            target, focus, kind = saved.target, saved.focus, saved.kind
            drop_family, host, also = saved.drop_families, saved.host, saved.also
            host_reviewer, engine = saved.host_reviewer, saved.engine
            reviewer = [saved.reviewer] if saved.reviewer is not None else None
            tracked_only, trusted_echo = saved.tracked_only, saved.trusted_echo
            plan_only = saved.plan_only
            automatic, council = saved.automatic, saved.council
            selection_reason = saved.selection_reason
        if plan_only:
            if kind not in (None, "plan") or tracked_only or not target:
                raise config.ConfigError("--plan-only needs one path without --tracked-only")
            kind = "plan"
        flags = {"trusted_echo": trusted_echo}
        if (automatic or council) and (not host or pick):
            raise config.ConfigError("Use --host without --pick for agent selection")
        if ((reviewer and (len(reviewer) != 1 or pick or also or host_reviewer is not None))
                or (pick and (also or host_reviewer is not None))):
            raise config.ConfigError("cannot combine --reviewer or --pick with other choices")
        if sum((preview or manifest, authorize_once, allow_project)) > 1:
            raise config.ConfigError("cannot combine preview and authorization modes")
        operator = config.user_settings(environ=os.environ, flags=flags)
        if pick or (not resume_id and not host and not reviewer and not also
                    and host_reviewer is None and not operator.get("panel")
                    and access.terminal()):
            selected, extras = onboarding.pick_reviewers(root, host, drop_family or [])
            if extras:
                host_reviewer, also = selected, extras
            else:
                reviewer = [selected]
        composed = wiring.compose(
            root, environ=os.environ, flags=flags, request=_request,
            endpoint_settings=operator,
            drop_families=drop_family or (),
            host=host, also=also or (), host_reviewer=host_reviewer, engine=engine,
            reviewer=reviewer[0] if reviewer else None, require_selection=True,
            automatic=automatic, council=council, selection_reason=selection_reason,
            resume_id=resume_id or "", chat_request=chat_request, named=named,
            resolve_keys=False,
        )
        hint = _plugin_hint(composed, root, from_chat=from_chat,
                            pull_request=target_mod.pull_request_intent(target, kind))
        if preview or manifest or authorize_once or allow_project:
            data = access.preview(Path.cwd(), composed, target, kind, focus, tracked_only,
                                  plan_only=plan_only, manifest=manifest,
                                  chat_text=chat_text, with_code=with_code,
                                  save="once" if authorize_once else
                                  "project" if allow_project else "")
            if hint and "approval_guidance" in data and not data["matched_permission"]:
                data["approval_guidance"] = hint + data["approval_guidance"]
            if json_out or manifest:
                typer.echo(json.dumps(data, indent=2))
            else:
                typer.echo(data["approval"] if authorize_once or allow_project
                           else access.show(data))
            return
    except _REFUSALS as exc:
        refuse(exc)
        raise typer.Exit(code=2) from exc

    # Progress, in both modes, and on stderr in both: a machine reading stdout gets the
    # document, and a human watching a `--json` run still sees where the money is going.
    errors.print(
        "[dim]reviewing with the configured panel via "
        f"{_as_text(', '.join(composed.destinations))}[/dim]"
    )

    try:
        outcome = asyncio.run(review.review(
            root if resume_id else Path.cwd(), target=target, kind=kind, focus=focus,
            settings=composed.settings, lens_call=composed.lens_call,
            runners=composed.runners, tracked_only=tracked_only, plan_only=plan_only,
            chat_text=chat_text, with_code=with_code,
            before_dispatch=composed.ensure_current,
            authorize=lambda snap: access.authorize(
                root, composed, snap, interactive=True, focus=focus,
            ),
        ))
    except KeyboardInterrupt:
        unfinished("incomplete")
        # Caught explicitly because `KeyboardInterrupt` derives from `BaseException` and
        # sails straight past `except Exception` below. Exit 130 is the POSIX convention for
        # SIGINT and is kept on purpose: an interrupt must stay distinguishable from a run
        # that failed, or a reader treats a half-finished run as a review that found nothing.
        # Whatever artifacts the run had already written stay on disk — `gloves-off verify`
        # refuses a run directory with no report, which is what makes them safe to leave.
        errors.print(
            "[yellow]interrupted:[/yellow] any run directory this review created under "
            f"{_as_text(run.runs_root())} is incomplete — re-run rather than trusting it"
        )
        raise typer.Exit(code=130) from None
    except run.RunError as exc:
        unfinished("failed", exc.run_dir)
        # Not a refusal: the run happened, the lenses were billed, and there is no review.
        errors.print(f"[red]error:[/red] {_as_text(exc)}")
        if exc.run_dir is not None:
            errors.print(f"[dim]incomplete artifacts: {_as_text(exc.run_dir)}[/dim]")
        raise typer.Exit(code=1) from exc
    except _REFUSALS as exc:
        refuse(exc)
        raise typer.Exit(code=2) from exc
    except Exception as exc:
        unfinished("failed")
        # Last resort, so that no path out of this command is a raw traceback. Reviewer
        # failures are normally retained as results; reaching here means something
        # unanticipated failed. It is still a run that
        # happened and produced no review, which is the exit-1 case — not a refusal, which
        # would tell the reader nothing was dispatched when the lenses have been billed.
        # Sanitized like the two arms above: this is the arm that catches text no layer
        # anticipated, which makes it the likeliest of the three to be carrying a
        # provider's raw response — the claim is that every diagnostic passes the
        # sanitizer, not that most of them do.
        detail = _as_text(f"{type(exc).__name__}: {exc}")
        errors.print(f"[red]error:[/red] the review failed: {detail}")
        raise typer.Exit(code=1) from exc

    report_file = outcome.run_dir / ("report.json" if json_out else "report.md")
    # `typer.echo`, not `console.print`: rich reflows to the terminal width, which would
    # wrap a JSON document into something no parser accepts, and would read square brackets
    # in a report as markup.
    typer.echo(report_file.read_text(encoding="utf-8"))
    errors.print(f"[dim]artifacts: {_as_text(outcome.run_dir)}[/dim]")
    _record(outcome.run_dir)


@app.command("recruit")
def recruit_command(
    run_dir: Path = typer.Argument(..., help="Original discovery artifacts directory."),
    request_file: Path = typer.Option(..., "--request", help="Private question JSON file."),
    authorize_once: bool = typer.Option(False, "--authorize-once"),
    json_out: bool = typer.Option(False, "--json"),
    drop_family: list[str] | None = typer.Option(None, "--drop-family"),
) -> None:
    """Recruit one reviewer for an evidence question. Consumes a bounded attempt and usage.

    Repeating a question ID reads retained output; it never retries a model call.
    Exit 1 includes failed or interrupted retained attempts; inspect before doing more work.
    """
    try:
        question = recruitment.validate_request(recruitment.read_input(request_file))
        parent = recruitment.parent(run_dir)
        config.refuse_project_endpoint_settings(parent.repo, os.environ)
        composed = wiring.compose(
            parent.repo, environ=os.environ, flags={"panel": [question["lens"]]},
            request=_request, resolve_keys=False,
            endpoint_settings=config.user_settings(environ=os.environ, flags={}),
            drop_families=[*parent.report["excluded_families"], *(drop_family or ())],
        )
        if authorize_once:
            with recruitment.capture_parent(parent) as snap:
                recruitment._fresh(parent, snap)
                data = access.describe(parent.repo, composed, snap, purpose="recruitment")
                data["focus"] = json.dumps(question, sort_keys=True)
                access.confirm(composed, data, interactive=True, save="once")
                typer.echo("Approved one matching follow-up for ten minutes.")
            return
        errors.print(f"[dim]recruiting via {_as_text(', '.join(composed.destinations))}[/dim]")
        outcome = asyncio.run(recruitment.recruit(
            parent.path, question, settings=composed.settings,
            lens_call=composed.lens_call, runners=composed.runners,
            authorize=lambda snap: access.authorize(parent.repo, composed, snap,
                                                    interactive=True, question=question),
        ))
    except KeyboardInterrupt:
        errors.print("[yellow]interrupted:[/yellow] inspect recruitment-status before retrying")
        raise typer.Exit(code=130) from None
    except Exception as exc:
        _recruitment_error(exc)
        return
    name = "response.json" if json_out else "response.md"
    typer.echo((outcome.run_dir / name).read_text(encoding="utf-8"))
    errors.print(f"[dim]artifacts: {_as_text(outcome.run_dir)}[/dim]")


def _recruitment_error(exc: Exception) -> None:
    errors.print(f"[red]error:[/red] {_as_text(exc)}")
    if isinstance(exc, run.RunError) and exc.run_dir:
        errors.print(f"[dim]retained artifacts: {_as_text(exc.run_dir)}[/dim]")
    raise typer.Exit(code=2 if isinstance(exc, _REFUSALS) else 1) from exc


@app.command("recruitment-status")
def recruitment_status_command(run_dir: Path) -> None:
    """Read the fixed budget, attempts and recorded host dispositions as JSON."""
    try:
        state = recruitment.status(run_dir)
    except Exception as exc:
        _recruitment_error(exc)
        return
    typer.echo(json.dumps(state, indent=2))


@app.command("resolve-recruitment")
def resolve_recruitment_command(
    run_dir: Path,
    question: str = typer.Option(..., "--question"),
    resolution_file: Path = typer.Option(..., "--resolution"),
) -> None:
    """Append a host evidence disposition without invoking a model. Prints JSON."""
    try:
        record = recruitment.resolve(run_dir, question, recruitment.read_input(resolution_file))
    except Exception as exc:
        _recruitment_error(exc)
        return
    typer.echo(json.dumps(record, indent=2))
    _record(run_dir)


def _record(run_dir: Path) -> None:
    warning = ledger.record_quietly(run_dir, enabled=ledger.enabled())
    if warning:
        errors.print(f"[yellow]warning:[/yellow] {_as_text(warning)}")


ledger_app = typer.Typer(
    help="The local findings ledger: an index of reviewer findings and host verdicts "
    "across runs. Run folders stay the source of truth.",
    no_args_is_help=True,
)
app.add_typer(ledger_app, name="ledger")


def _ledger_fail(exc: Exception) -> None:
    errors.print(f"[red]error:[/red] {_as_text(exc)}")
    raise typer.Exit(code=2) from exc


def _print_rows(columns: list[str], rows: list[tuple[object, ...]], as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps([dict(zip(columns, row, strict=True)) for row in rows],
                              indent=2))
        return
    table = Table(*columns)
    for row in rows:
        table.add_row(*("" if v is None else escape(str(v)) for v in row))
    console.print(table)


@ledger_app.command("sync")
def ledger_sync_command(
    run_dir: Path | None = typer.Argument(None, help="One run folder; default: all runs."),
) -> None:
    """Ingest new runs, and re-read any run whose report, verdicts or follow-ups changed."""
    try:
        result = ledger.sync(run_dir=run_dir)
    except (ledger.LedgerError, ledger.DatabaseError, OSError, ValueError) as exc:
        _ledger_fail(exc)
        return
    errors.print(f"Runs · added {result.added}, updated {result.updated}, "
                 f"unchanged {result.unchanged}, failed {len(result.failed)}\n"
                 f"Candidate findings in added or updated runs · {result.findings}")
    for line in result.failed:
        errors.print(f"[red]failed:[/red] {_as_text(line)}")
    if result.missing:
        errors.print(f"[dim]{len(result.missing)} ledger run(s) have no run folder any more; "
                     "`gloves-off ledger forget RUN_ID` removes them[/dim]")
    if result.failed:
        raise typer.Exit(code=1)


@ledger_app.command("rebuild")
def ledger_rebuild_command() -> None:
    """Recreate the ledger from the run folders and swap it into place."""
    try:
        result = ledger.rebuild()
    except (ledger.LedgerError, ledger.DatabaseError, OSError, ValueError) as exc:
        _ledger_fail(exc)
        return
    errors.print(f"rebuilt: {result.added} run(s), failed {len(result.failed)}")
    for line in result.failed:
        errors.print(f"[red]failed:[/red] {_as_text(line)}")
    if result.failed:
        raise typer.Exit(code=1)


@ledger_app.command("stats")
def ledger_stats_command(
    repo: str | None = typer.Option(None, "--repo", help="A repo_key or its prefix."),
    since: str | None = typer.Option(None, "--since", help="ISO date, e.g. 2026-12-01."),
    run_id: str | None = typer.Option(None, "--run", help="One run id."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Per-reviewer counts of candidates and host verdicts. Counts, not quality grades."""
    try:
        columns, rows = ledger.stats(repo=repo, since=since, run_id=run_id)
    except (ledger.LedgerError, ledger.DatabaseError) as exc:
        _ledger_fail(exc)
        return
    _print_rows(columns, rows, as_json)


repos_app = typer.Typer(
    help="Repositories the ledger has seen. With no subcommand, lists them.",
    invoke_without_command=True,
)
ledger_app.add_typer(repos_app, name="repos")

_LEDGER_ERRORS = (ledger.LedgerError, ledger.DatabaseError, OSError)


@repos_app.callback()
def ledger_repos_command(
    ctx: typer.Context, as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Repositories the ledger has seen, by repo_key, after merges and splits."""
    if ctx.invoked_subcommand is not None:
        return
    try:
        columns, rows = ledger.repos()
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    _print_rows(columns, rows, as_json)


@repos_app.command("merge")
def ledger_repos_merge_command(
    source: str = typer.Argument(..., help="repo_key (or unique prefix) to fold in."),
    into: str = typer.Argument(..., help="repo_key (or unique prefix) to keep."),
) -> None:
    """Treat two repository keys as one project, e.g. after a repository was re-created."""
    try:
        source, into = ledger_memory.merge_repos(source, into)
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    errors.print(f"merged {_as_text(source)} into {_as_text(into)}")


@repos_app.command("split")
def ledger_repos_split_command(
    run_ids: list[str] = typer.Argument(..., help="Run ids to move."),
    into: str = typer.Option(..., "--into", help="A label for the new repository."),
) -> None:
    """Give some runs their own repository, e.g. a fork that shares a root commit."""
    try:
        key = ledger_memory.split_runs(run_ids, into)
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    errors.print(f"{len(run_ids)} run(s) now belong to {_as_text(key)}")


@repos_app.command("name")
def ledger_repos_name_command(
    repo: str = typer.Argument(..., help="repo_key or unique prefix."),
    name: str = typer.Argument(..., help="Display name."),
) -> None:
    """Give a repository a display name."""
    try:
        key = ledger_memory.name_repo(repo, name)
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    errors.print(f"named {_as_text(key)}")


@ledger_app.command("history")
def ledger_history_command(
    run: str = typer.Argument(..., help="A run folder or run id."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Likely and possible matches in earlier runs for each finding in RUN.

    Use after your own first pass over the run's candidates: past verdicts are leads, and an
    old rejection is not counter-evidence for a new finding.
    """
    try:
        found = ledger_memory.history(run)
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    if as_json:
        typer.echo(json.dumps([dataclasses.asdict(o) for o in found], indent=2))
        return
    for occ in found:
        linked = f"  [linked {occ.linked_issue}]" if occ.linked_issue else ""
        console.print(f"[bold]{escape(occ.ref)}[/bold] {escape(occ.lens)}: "
                      f"{escape(_short(occ.claim))}{linked}")
        if not occ.proposals:
            console.print("  [dim]no earlier match[/dim]")
        for p in occ.proposals:
            issue = (f" issue {p.issue_id} ({p.lifecycle}): {_short(p.issue_title or '', 60)}"
                     if p.issue_id else " no issue")
            console.print(f"  {p.method} {p.score:.2f} {escape(p.ref)} {escape(p.lens)} "
                          f"{p.disposition or 'no verdict'} at {(p.head or '?')[:10]};"
                          f"{escape(issue)}")
            console.print(f"    {escape(_short(p.claim))}")
            for item in p.counter_evidence[:2]:
                console.print(f"    [dim]counter: {escape(_short(item))}[/dim]")


def _short(text: str, limit: int = 100) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


@ledger_app.command("link")
def ledger_link_command(
    ref: str = typer.Argument(..., help="RUN_ID#N, as `history` prints it."),
    issue: str | None = typer.Option(None, "--issue", help="An existing issue id."),
    new: bool = typer.Option(False, "--new", help="Open a new issue for this finding."),
    title: str | None = typer.Option(None, "--title", help="Title for --new."),
    beads: str | None = typer.Option(None, "--beads", help="Beads id for --new."),
) -> None:
    """Confirm that a finding is a known issue, or open a new issue for it."""
    try:
        if new == (issue is not None):
            raise ledger.LedgerError("give exactly one of --issue ID or --new --title TEXT")
        if new:
            if not title:
                raise ledger.LedgerError("--new needs --title")
            issue = ledger_memory.new_issue(ref, title, beads_id=beads)
        else:
            assert issue is not None
            ledger_memory.link(ref, issue)
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    errors.print(f"{_as_text(ref)} linked to {issue}")


@ledger_app.command("unlink")
def ledger_unlink_command(ref: str = typer.Argument(..., help="RUN_ID#N")) -> None:
    """Remove a finding's confirmed link."""
    try:
        ledger_memory.unlink(ref)
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    errors.print("unlinked")


@ledger_app.command("dismiss")
def ledger_dismiss_command(
    ref: str = typer.Argument(..., help="RUN_ID#N"),
    issue: str | None = typer.Option(None, "--issue", help="The issue this finding is NOT."),
    match: str | None = typer.Option(
        None, "--match", help="An earlier finding (RUN_ID#N) this one is NOT."),
) -> None:
    """Record that a proposed match is wrong, so history stops proposing it."""
    try:
        if (issue is None) == (match is None):
            raise ledger.LedgerError("give exactly one of --issue ID or --match RUN_ID#N")
        if issue is not None:
            ledger_memory.dismiss(ref, issue)
        else:
            assert match is not None
            ledger_memory.dismiss_match(ref, match)
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    errors.print("dismissed")


@ledger_app.command("issues")
def ledger_issues_command(
    repo: str | None = typer.Option(None, "--repo", help="A repo_key or its prefix."),
    status: str | None = typer.Option(None, "--status", help="open, fixed or wontfix."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Issues, with evidence counted from their linked verdicts."""
    try:
        columns, rows = ledger_memory.issues(repo=repo, status=status)
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    _print_rows(columns, rows, as_json)


@ledger_app.command("decide")
def ledger_decide_command(
    issue: str = typer.Argument(..., help="Issue id."),
    status: str = typer.Option(..., "--status", help="open, fixed or wontfix."),
    note: str | None = typer.Option(None, "--note"),
    by: str | None = typer.Option(None, "--by", help="Who decided (default: operator)."),
    beads: str | None = typer.Option(None, "--beads", help="Beads id to record."),
) -> None:
    """The operator's call on an issue. Only this changes an issue's status."""
    try:
        ledger_memory.decide(issue, status, note=note, by=by, beads_id=beads)
    except _LEDGER_ERRORS as exc:
        _ledger_fail(exc)
        return
    errors.print(f"{issue} is {status}")


@ledger_app.command("query")
def ledger_query_command(
    sql: str = typer.Argument(..., help="One read-only SQL statement."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Run one read-only SQL statement against the ledger."""
    try:
        columns, rows = ledger.query(sql)
    except (ledger.LedgerError, ledger.DatabaseError) as exc:
        _ledger_fail(exc)
        return
    _print_rows(columns, rows, as_json)


@ledger_app.command("forget")
def ledger_forget_command(run_id: str) -> None:
    """Remove a run's rows and claim text from the ledger after its folder is deleted."""
    try:
        gone = ledger.forget(run_id)
    except (ledger.LedgerError, ledger.DatabaseError) as exc:
        _ledger_fail(exc)
        return
    errors.print("forgotten" if gone else "not in the ledger")


def main() -> None:
    from glovesoff import updates
    updates.launch()
    app()


if __name__ == "__main__":  # pragma: no cover - exercised by running the module
    main()
