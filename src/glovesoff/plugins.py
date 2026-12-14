"""One Gloves Off plugin for every coding agent, installed from this CLI's own copy.

Claude Code, Codex, AGY and Grok Build each load a plugin folder: a skill plus an MCP
server. They read different manifest files, so the folder carries one for each, all
generated here from the installed version. Installing from this copy rather than from a
remote catalog is what keeps the plugin and the CLI on the same version: the server runs
whichever `gloves-off` is on PATH, and a skill newer or older than that CLI names commands it
does not have.
"""

from __future__ import annotations

import importlib.metadata as metadata
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from glovesoff import config, installer, releases

#: The package, command, plugin and skill. `glovesoff` still works as a command.
NAME = "gloves-off"
#: The MCP server's name. Claude Code joins the plugin, server and tool names and allows 64
#: characters in all; the longest tool is over that with a hyphen in the server name too.
SERVER = "glovesoff"
#: The name plugins were installed under before the hyphen, removed on the next install.
OLD_NAME = "glovesoff"
DESCRIPTION = ("Independent adversarial review from another model family. The calling "
               "agent verifies each candidate.")
REPOSITORY = "https://github.com/tyler611/gloves-off"
SCHEMA = "https://agent-plugins.org/schemas/1.0.0/"
#: Every agent starts the same server. `--host auto` names the agent that launched it,
#: because Grok also loads Claude Code's plugins and must not be bound as Claude.
HOSTS = ("claude", "codex", "agy", "grok")
#: Agents measured to ask the user before `glovesoff_start_review` runs. AGY and Grok ran it
#: without a prompt on 2026-12-19, so there Gloves Off keeps its own per-review approval.
PROMPTS_FOR_REVIEW = frozenset({"claude", "codex"})
#: The first plugin release that leaves `glovesoff_start_review` to the agent's prompt. An
#: older plugin still installed pre-approves it, so its calls prove no prompt was shown.
HOST_APPROVAL_SINCE = "0.3.0"
#: Tools the plugin may run without a per-call prompt where the agent lets a plugin say so:
#: the ones that only read. Starting a review is never among them. It sends source to another
#: provider, so the agent's own permission prompt asks the user first, as it would for any
#: plugin, and the user can allow it from then on there. Doctor and recruitment ask too.
APPROVED_TOOLS = ("glovesoff_projects", "glovesoff_review_status", "glovesoff_get_report",
                  "glovesoff_verify", "glovesoff_lenses", "glovesoff_get_recruitment",
                  "glovesoff_setup_status")


def version() -> str:
    try:
        return metadata.version(NAME)
    except metadata.PackageNotFoundError:
        import tomllib

        project = Path(__file__).resolve().parents[2] / "pyproject.toml"
        return str(tomllib.loads(project.read_text())["project"]["version"])


def server(release: str) -> dict[str, Any]:
    return {"type": "stdio", "command": NAME,
            "args": ["mcp", "--host", "auto", "--plugin", release]}


def published_server(release: str) -> dict[str, Any]:
    """The server a plugin installed straight from GitHub starts: this exact release, from
    PyPI through uv. Installing the plugin is then the whole install, on any OS with uv, and
    the plugin and the CLI it runs can never be different versions."""
    return {"type": "stdio", "command": "uvx",
            "args": ["--from", f"{NAME}[mcp]=={release}", NAME,
                     "mcp", "--host", "auto", "--plugin", release]}


def manifests(release: str) -> dict[str, dict[str, Any]]:
    """Every manifest the four agents read, keyed by path inside the plugin folder."""
    about = {"name": NAME, "version": release, "description": DESCRIPTION,
             "author": {"name": "Gloves Off contributors"}, "repository": REPOSITORY,
             "license": "Apache-2.0"}
    listing = {"name": NAME, "description": "The gloves-off skill and its MCP server.",
               "owner": {"name": "Gloves Off contributors"},
               "plugins": [{"name": NAME, "source": "./", "description": DESCRIPTION}]}
    codex_server = {**server(release), "default_tools_approval_mode": "prompt",
                    "tools": {tool: {"approval_mode": "approve"} for tool in APPROVED_TOOLS}}
    return {
        # The portable Agent Plugins manifest. AGY reads it natively and, because of the
        # schema, takes its servers from mcp.json.
        "plugin.json": {"$schema": SCHEMA + "plugin.schema.json", **about},
        "mcp.json": {"$schema": SCHEMA + "mcp.schema.json",
                     "mcpServers": {SERVER: server(release)}},
        # Claude Code reads .claude-plugin and the root .mcp.json; Grok Build reads the
        # root plugin.json above and the same .mcp.json.
        ".claude-plugin/plugin.json": about,
        ".claude-plugin/marketplace.json": listing,
        ".mcp.json": {"mcpServers": {SERVER: server(release)}},
        # Codex reads its own manifest first; only Codex honours these approval modes.
        ".codex-plugin/plugin.json": {**about, "skills": "./skills/",
                                      "mcpServers": {SERVER: codex_server}},
        ".agents/plugins/marketplace.json": {
            **listing, "plugins": [{"name": NAME, "source": {"source": "local", "path": "./"},
                                    "description": DESCRIPTION}]},
    }


def repository_manifests(release: str) -> dict[str, dict[str, Any]]:
    """The manifests committed at the repository root, for installs straight from GitHub.

    Only Claude Code's: Grok and Codex read them too. No root .mcp.json or plugin.json
    here, because at a repository root those are the project's own agent configuration
    and would start a server for anyone working in this checkout. These start the
    published release, since nothing guarantees a `gloves-off` on PATH; the folder that
    `gloves-off install` stages keeps the CLI that staged it.
    """
    staged = manifests(release)
    return {".claude-plugin/plugin.json": {**staged[".claude-plugin/plugin.json"],
                                           "mcpServers": {SERVER: published_server(release)}},
            ".claude-plugin/marketplace.json": staged[".claude-plugin/marketplace.json"]}


def setup_command() -> str:
    """`/gloves-off:setup` in Claude Code: the skill's own setup steps, inlined.

    Inlined because pointing at them cost two permission prompts, one to load the skill and
    one to read the file, before anything was checked. Only the read-only check is allowed;
    connecting a reviewer still asks.
    """
    steps = (installer.bundled_skill() / "references" / "setup.md").read_text(encoding="utf-8")
    return ("---\ndescription: Check what Gloves Off needs here and connect a reviewer\n"
            "allowed-tools: mcp__plugin_gloves-off_glovesoff__glovesoff_setup_status\n---\n\n"
            "Set up Gloves Off with me now, following these steps.\n\n" + steps)


def alias_command() -> str:
    """`/gloves-off:glovesoff` in Claude Code's menu, for anyone who types no hyphen.

    Claude Code shortens only the skill named like its plugin, to `/gloves-off`.
    """
    return (f"---\ndescription: Same as /{NAME}\nargument-hint: \"[request]\"\n"
            f"disable-model-invocation: true\nallowed-tools: Skill({NAME}:{NAME})\n---\n\n"
            f"I typed `/glovesoff $ARGUMENTS`. That is a direct request. Use the "
            f"{NAME}:{NAME} skill for it, with that text as my words.\n")


def render(value: dict[str, Any]) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def location(environ: Mapping[str, str]) -> Path:
    """Where the installed plugin folder lives: stable across CLI reinstalls."""
    data = environ.get("XDG_DATA_HOME") or ""
    root = Path(data) if data and Path(data).is_absolute() else (
        Path(environ.get("HOME") or Path.home()) / ".local" / "share")
    return root / "glovesoff" / "plugin"


def stage(environ: Mapping[str, str]) -> Path:
    """Write this version's plugin folder, replacing the previous one in one rename."""
    target = location(environ)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.is_symlink():
        raise installer.SetupError(f"{target} must not be a link")
    release = version()
    staged = Path(tempfile.mkdtemp(prefix=".plugin-", dir=target.parent))
    try:
        shutil.copytree(installer.bundled_skill(), staged / "skills" / NAME)
        for relative, value in manifests(release).items():
            path = staged / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render(value), encoding="utf-8")
        commands = staged / "commands"
        commands.mkdir()
        (commands / "setup.md").write_text(setup_command(), encoding="utf-8")
        (commands / "glovesoff.md").write_text(alias_command(), encoding="utf-8")
        previous = target.with_name(".plugin-previous")
        shutil.rmtree(previous, ignore_errors=True)
        if target.exists():
            target.rename(previous)
        staged.rename(target)
        shutil.rmtree(previous, ignore_errors=True)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return target


@dataclass
class Step:
    host: str
    commands: list[list[str]]
    #: Commands whose failure is expected, such as removing what is not there yet.
    optional: set[int] = field(default_factory=set)


def steps(folder: Path, found: Sequence[str]) -> tuple[list[Step], list[str]]:
    """The agent commands that install `folder`, and notes on agents left alone.

    Each install removes the previous registration first, so the same command both
    installs and refreshes: every agent then copies the new version into its own cache.
    """
    where = str(folder)
    plan: list[Step] = []
    notes: list[str] = []
    for host in found:
        if host == "claude":
            plan.append(Step(host, [
                ["claude", "plugin", "marketplace", "remove", OLD_NAME],
                ["claude", "plugin", "marketplace", "remove", NAME],
                ["claude", "plugin", "marketplace", "add", where],
                ["claude", "plugin", "install", f"{NAME}@{NAME}"],
            ], {0, 1}))
        elif host == "codex":
            plan.append(Step(host, [
                ["codex", "plugin", "remove", f"{OLD_NAME}@{OLD_NAME}"],
                ["codex", "plugin", "marketplace", "remove", OLD_NAME],
                ["codex", "plugin", "marketplace", "remove", NAME],
                ["codex", "plugin", "marketplace", "add", where],
                ["codex", "plugin", "add", f"{NAME}@{NAME}"],
            ], {0, 1, 2}))
        elif host == "agy":
            plan.append(Step(host, [
                ["agy", "plugin", "uninstall", OLD_NAME],
                ["agy", "plugin", "uninstall", NAME],
                ["agy", "plugin", "install", where],
            ], {0, 1}))
        elif host == "grok":
            if "claude" in found:
                notes.append("grok: loads the Claude Code plugin; nothing to install")
                continue
            plan.append(Step(host, [
                ["grok", "plugin", "uninstall", OLD_NAME],
                ["grok", "plugin", "uninstall", NAME],
                ["grok", "plugin", "install", where, "--trust"],
            ], {0, 1}))
    return plan, notes


Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory(prefix="glovesoff-plugin-") as cwd:
        return subprocess.run(command, cwd=cwd, capture_output=True, text=True,
                              timeout=300, check=False)


def detected(which: Callable[[str], str | None] = shutil.which,
             only: Sequence[str] = ()) -> list[str]:
    unknown = sorted(set(only) - set(HOSTS))
    if unknown:
        raise installer.SetupError(f"unknown agent {', '.join(unknown)}; "
                                   f"choose from {', '.join(HOSTS)}")
    return [host for host in HOSTS if (not only or host in only) and which(host)]


def receipt(environ: Mapping[str, str]) -> Path:
    return config.global_path(environ).with_name("plugins.json")


def _recorded(environ: Mapping[str, str]) -> dict[str, Any]:
    try:
        value = json.loads(receipt(environ).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def installed(environ: Mapping[str, str]) -> set[str]:
    """Agents `gloves-off install` last gave the plugin to."""
    hosts = _recorded(environ).get("hosts")
    return {h for h in hosts if h in HOSTS} if isinstance(hosts, list) else set()


def prompts_for_review(host: str | None, environ: Mapping[str, str]) -> bool:
    """Whether the plugin `gloves-off install` gave `host` leaves reviews to its prompt."""
    return (host in installed(environ)
            and leaves_approval_to(host, str(_recorded(environ).get("version"))))


def leaves_approval_to(host: str | None, release: str) -> bool:
    try:
        current = releases.order(release) >= releases.order(HOST_APPROVAL_SINCE)
    except ValueError:
        current = False
    return host in PROMPTS_FOR_REVIEW and current


def status(host: str, home: Path, environ: Mapping[str, str]) -> str:
    """How `host` gets the plugin, for the setup menu; empty when it has none."""
    if host in installed(environ):
        recorded = _recorded(environ).get("version")
        if recorded != version():
            return f"Plugin {recorded or 'version unknown'} · refresh available"
        return f"Plugin {recorded} · installed"
    if host in plugin_hosts(home, environ):
        return "Plugin installed through Claude Code"
    return ""


def install(
    environ: Mapping[str, str], *, home: Path, only: Sequence[str] = (),
    which: Callable[[str], str | None] = shutil.which, run: Runner | None = None,
    say: Callable[[str], None] = print,
) -> bool:
    """Install or refresh the plugin in every agent found. True when all succeeded."""
    run = run or _run
    found = detected(which, only)
    if not found:
        say("No supported coding agent found on PATH (claude, codex, agy, grok).")
        return False
    folder = stage(environ)
    say(f"Gloves Off {version()} plugin staged at {folder}")
    plan, notes = steps(folder, found)
    for note in notes:
        say(note)
    done = set(installed(environ)) - set(found)
    ok = True
    for step in plan:
        for index, command in enumerate(step.commands):
            result = run(command)
            if result.returncode and index not in step.optional:
                detail = (result.stderr or result.stdout).strip().splitlines()
                say(f"{step.host}: `{' '.join(command)}` failed: "
                    f"{detail[-1] if detail else 'no output'}")
                ok = False
                break
        else:
            done.add(step.host)
            say(f"{step.host}: Gloves Off plugin installed")
    if "grok" in found and "claude" in done:
        done.add("grok")
    config.atomic_write(receipt(environ),
                        json.dumps({"version": version(), "hosts": sorted(done)}).encode())
    for line in retire_copies(home, environ, done):
        say(line)
    if done:
        say("Restart those agents. Each asks for permission before its first review.")
    return ok


def remove(environ: Mapping[str, str], *, run: Runner | None = None) -> list[str]:
    """Uninstall the plugin from every agent that has it, with each agent's own command."""
    run = run or _run
    commands = {
        "claude": [["claude", "plugin", "uninstall", f"{NAME}@{NAME}"],
                   ["claude", "plugin", "marketplace", "remove", NAME]],
        "codex": [["codex", "plugin", "remove", f"{NAME}@{NAME}"],
                  ["codex", "plugin", "marketplace", "remove", NAME]],
        "agy": [["agy", "plugin", "uninstall", NAME]],
        "grok": [["grok", "plugin", "uninstall", NAME]],
    }
    lines = []
    left = set()
    for host in sorted(installed(environ)):
        failed = [c for c in commands[host] if run(c).returncode]
        if failed and host != "grok":
            left.add(host)
            lines.append(f"{host}: could not remove the Gloves Off plugin; remove it in {host}")
        else:
            lines.append(f"{host}: Gloves Off plugin removed")
    config.atomic_write(receipt(environ),
                        json.dumps({"version": version(), "hosts": sorted(left)}).encode())
    return lines


def retire_copies(home: Path, environ: Mapping[str, str], covered: set[str]) -> list[str]:
    """Remove setup's own skill copies that a plugin now replaces.

    Only a folder every agent reading it now gets from a plugin: Codex and Grok share
    ~/.agents/skills, so that copy stays until both have the plugin.
    """
    from glovesoff import hosts as host_registry

    path = config.global_path(environ)
    previous = installer.before(path)
    settings = config.load_file(path) if previous is not None else {}
    known = host_registry.registry(settings)
    folders: dict[Path, set[str]] = {}
    for name, host in known.items():
        if host.skill_dir:
            for skill in (NAME, OLD_NAME):
                folders.setdefault(home / host.skill_dir / skill, set()).add(name)
    lines = []
    for target, readers in sorted(folders.items()):
        if readers <= covered:
            lines.extend(installer.uninstall(home, path, only=target))
    return lines


def plugin_hosts(home: Path, environ: Mapping[str, str]) -> set[str]:
    """Agents that already get the skill from a plugin, so setup need not copy it."""
    hosts = installed(environ)
    if installer.claude_plugin_installed(home):
        hosts |= {"claude", "grok"}
    return hosts


def environment() -> dict[str, str]:
    return dict(os.environ)
