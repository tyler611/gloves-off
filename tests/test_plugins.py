"""`gloves-off install`: one plugin folder for every coding agent. No agent CLI is run."""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from glovesoff import config, hosts, installer, mcp_server, plugins


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def env(home):
    return {"HOME": str(home)}


def test_every_agent_finds_a_manifest_and_the_same_server(home):
    folder = plugins.stage(env(home))
    assert folder == home / ".local/share/glovesoff/plugin"
    assert (folder / "skills/gloves-off/SKILL.md").is_file()
    root = Path(__file__).resolve().parents[1]  # a GitHub install reads the committed copy
    assert ((folder / "commands/setup.md").read_text()
            == (root / "commands/setup.md").read_text() == plugins.setup_command())
    release = plugins.version()
    launch = ["mcp", "--host", "auto", "--plugin", release]
    portable = json.loads((folder / "plugin.json").read_text())
    assert portable["$schema"].startswith("https://agent-plugins.org/schemas/1.0.0/")
    assert portable["version"] == release and "mcpServers" not in portable
    for name in ("mcp.json", ".mcp.json"):
        servers = json.loads((folder / name).read_text())["mcpServers"]
        assert servers["glovesoff"]["args"] == launch
    claude = json.loads((folder / ".claude-plugin/plugin.json").read_text())
    assert "mcpServers" not in claude  # Claude takes the root .mcp.json; no duplicate
    codex = json.loads((folder / ".codex-plugin/plugin.json").read_text())["mcpServers"]
    assert codex["glovesoff"]["args"] == launch
    assert codex["glovesoff"]["default_tools_approval_mode"] == "prompt"
    approved = {name for name, rule in codex["glovesoff"]["tools"].items()
                if rule == {"approval_mode": "approve"}}
    assert "glovesoff_get_report" in approved
    assert not approved & {"glovesoff_start_review", "glovesoff_doctor",
                           "glovesoff_connect_reviewer"}
    assert not approved & {"glovesoff_start_recruitment", "glovesoff_resolve_recruitment"}
    for name in (".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json"):
        assert json.loads((folder / name).read_text())["plugins"][0]["name"] == "gloves-off"
    # A second stage replaces the folder whole, leaving nothing behind.
    (folder / "stale").write_text("old")
    assert plugins.stage(env(home)) == folder and not (folder / "stale").exists()
    assert sorted(p.name for p in folder.parent.iterdir()) == ["plugin"]


def test_the_setup_command_allows_the_check_but_never_the_connection(home):
    _, frontmatter, body = plugins.setup_command().split("---\n", 2)
    assert "glovesoff_setup_status" in frontmatter
    assert "glovesoff_connect_reviewer" not in frontmatter
    assert "glovesoff_connect_reviewer" in body, "the steps are inlined"


def test_the_name_without_its_hyphen_still_works(home):
    folder = plugins.stage(env(home))
    alias = (folder / "commands" / "glovesoff.md").read_text(encoding="utf-8")
    assert "disable-model-invocation: true" in alias and "gloves-off:gloves-off" in alias


def test_claude_code_accepts_every_tool_name():
    """Claude Code sends plugin, server and tool as one name of at most 64 characters."""
    names = [tool.name for tool in asyncio.run(mcp_server.server.list_tools())]
    for name in names:
        full = f"mcp__plugin_{plugins.NAME}_{plugins.SERVER}__{name}"
        assert len(full) <= 64, full


def ok(command):
    return subprocess.CompletedProcess(command, 0, "", "")


def test_install_uses_each_agents_own_commands(home):
    ran = []

    def run(command):
        ran.append(command)
        return ok(command)

    lines = []
    assert plugins.install(env(home), home=home, which=lambda name: "/bin/" + name,
                           run=run, say=lines.append)
    folder = str(plugins.location(env(home)))
    assert ran == [
        ["claude", "plugin", "marketplace", "remove", "glovesoff"],
        ["claude", "plugin", "marketplace", "remove", "gloves-off"],
        ["claude", "plugin", "marketplace", "add", folder],
        ["claude", "plugin", "install", "gloves-off@gloves-off"],
        ["codex", "plugin", "remove", "glovesoff@glovesoff"],
        ["codex", "plugin", "marketplace", "remove", "glovesoff"],
        ["codex", "plugin", "marketplace", "remove", "gloves-off"],
        ["codex", "plugin", "marketplace", "add", folder],
        ["codex", "plugin", "add", "gloves-off@gloves-off"],
        ["agy", "plugin", "uninstall", "glovesoff"],
        ["agy", "plugin", "uninstall", "gloves-off"],
        ["agy", "plugin", "install", folder],
    ]
    assert "grok: loads the Claude Code plugin; nothing to install" in lines
    assert plugins.installed(env(home)) == {"claude", "codex", "agy", "grok"}


def test_grok_alone_installs_its_own_and_failures_are_reported(home):
    def run(command):
        if command[:3] == ["grok", "plugin", "install"]:
            return subprocess.CompletedProcess(command, 1, "", "boom\nno such plugin")
        return subprocess.CompletedProcess(command, 1, "", "absent")  # removal: optional

    lines = []
    assert not plugins.install(env(home), home=home, only=["grok"],
                               which=lambda name: "/bin/" + name, run=run, say=lines.append)
    assert any("grok plugin install" in line and "no such plugin" in line for line in lines)
    assert plugins.installed(env(home)) == set()
    with pytest.raises(installer.SetupError, match="unknown agent"):
        plugins.detected(lambda _: "/bin/x", ["cursor"])


def setup_copies(home):
    installer.apply(installer.plan(env(home), home=home, hosts=("claude", "codex", "agy"),
                                   which=lambda _: "/bin/sh"))
    return {name: home / folder / "gloves-off" for name, folder in (
        ("claude", ".claude/skills"), ("codex", ".agents/skills"),
        ("agy", ".gemini/config/skills"))}


def test_plugins_retire_only_copies_no_agent_still_reads(home):
    copies = setup_copies(home)
    assert all(path.is_dir() for path in copies.values())
    plugins.retire_copies(home, env(home), {"claude", "codex"})
    # ~/.agents/skills is Grok's too, so it stays until Grok is covered as well.
    assert not copies["claude"].exists() and copies["codex"].is_dir()
    assert copies["agy"].is_dir()
    plugins.retire_copies(home, env(home), {"codex", "grok", "agy"})
    assert not copies["codex"].exists() and not copies["agy"].exists()


def test_plugins_retire_copies_made_under_the_old_name(home):
    current = setup_copies(home)["claude"]
    old = current.with_name(plugins.OLD_NAME)
    current.rename(old)
    receipt = config.global_path(env(home)).with_name("installed-skills.json")
    receipt.write_text(receipt.read_text().replace(str(current), str(old)))
    plugins.retire_copies(home, env(home), {"claude"})
    assert not old.exists()


def test_setup_stops_copying_for_agents_with_the_plugin(home):
    config.atomic_write(plugins.receipt(env(home)),
                        json.dumps({"hosts": ["codex", "grok"]}).encode())
    plan = installer.plan(env(home), home=home, hosts=("claude", "codex"),
                          which=lambda _: "/bin/sh")
    assert [target for _h, _s, target in plan.skills] == [home / ".claude/skills/gloves-off"]
    assert "codex: the Gloves Off plugin provides the skill; skipped" in plan.notes


@pytest.mark.parametrize(("scope", "replaces"), [("user", True), ("project", False)])
def test_only_a_user_wide_claude_plugin_replaces_the_user_copy(home, scope, replaces):
    record = home / ".claude/plugins/installed_plugins.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"version": 2, "plugins": {
        "gloves-off@gloves-off": [{"scope": scope, "projectPath": str(home / "one")}]}}))
    assert installer.claude_plugin_installed(home) is replaces


def ancestry(chain):
    """A fake `ps`: pid 100+N's parent is 101+N, and its command is chain[N]."""
    def process(pid):
        if not 0 <= pid - 100 < len(chain):
            return None
        return pid + 1, chain[pid - 100]
    return process


@pytest.mark.parametrize(("chain", "agent"), [
    (["glovesoff", "/opt/agents/claude/versions/2.1.4"], "claude"),
    (["glovesoff", "/bin/sh", "/opt/homebrew/bin/codex"], "codex"),
    (["glovesoff", "node", "/usr/local/bin/grok"], "grok"),
    (["glovesoff", "/Applications/Antigravity.app/Contents/MacOS/agy"], "agy"),
    (["glovesoff", "/usr/bin/python3.12", "/usr/local/bin/grok"], "grok"),
    # The nearest agent wins: Grok started from a Claude Code terminal is Grok.
    (["glovesoff", "/usr/local/bin/grok", "/opt/agents/bin/claude"], "grok"),
    # Anything unrecognised stops the walk rather than guessing past it.
    (["glovesoff", "/usr/bin/tmux", "/opt/agents/bin/claude"], None),
    (["glovesoff"], None),
])
def test_the_server_names_the_agent_that_started_it(monkeypatch, chain, agent):
    monkeypatch.setattr(hosts, "_process", ancestry([*chain, "/sbin/launchd"]))
    assert hosts.detect_caller(100) == agent


def test_uninstall_keeps_a_folder_another_installed_agent_reads(home, monkeypatch):
    from typer.testing import CliRunner

    from glovesoff import cli

    copies = setup_copies(home)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/bin/" + name)
    result = CliRunner().invoke(cli.app, ["uninstall", "--host", "grok"])
    assert result.exit_code == 0, result.output
    assert "codex still reads it" in result.output and copies["codex"].is_dir()
    both = CliRunner().invoke(cli.app, ["uninstall", "--host", "grok", "--host", "codex"])
    assert both.exit_code == 0 and not copies["codex"].exists()


def test_a_rollback_without_the_plugin_removes_it_from_every_agent(home):
    config.atomic_write(plugins.receipt(env(home)),
                        json.dumps({"hosts": ["agy", "claude", "codex", "grok"]}).encode())
    ran = []

    def run(command):
        ran.append(command)
        # Grok had it through Claude Code, so its own uninstall finds nothing.
        return subprocess.CompletedProcess(command, int(command[0] == "grok"), "", "")

    lines = plugins.remove(env(home), run=run)
    assert ["claude", "plugin", "uninstall", "gloves-off@gloves-off"] in ran
    assert ["codex", "plugin", "remove", "gloves-off@gloves-off"] in ran
    assert ["agy", "plugin", "uninstall", "gloves-off"] in ran
    assert all(line.endswith("Gloves Off plugin removed") for line in lines)
    assert plugins.installed(env(home)) == set()
