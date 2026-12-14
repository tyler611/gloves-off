"""The Claude Code plugin manifest, pinned to the package and skill it ships."""

import asyncio
import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / ".claude-plugin"


def manifest(name: str) -> dict:
    return json.loads((PLUGIN / name).read_text(encoding="utf-8"))


def test_marketplace_installs_the_plugin_at_the_repository_root():
    market, plugin = manifest("marketplace.json"), manifest("plugin.json")
    (entry,) = market["plugins"]
    assert entry["name"] == plugin["name"] == "gloves-off"
    assert entry["source"] == "./"
    assert "version" not in entry, "set the version in plugin.json only"
    assert (ROOT / "skills" / "gloves-off" / "SKILL.md").is_file()


def test_plugin_version_tracks_the_package():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert manifest("plugin.json")["version"] == project["version"]


def test_plugin_serves_the_mcp_tools_the_skill_pre_approves():
    plugin = manifest("plugin.json")
    server = plugin["mcpServers"]["glovesoff"]
    # uvx runs this exact release, so a GitHub install needs no CLI on PATH and the plugin
    # and the server can never be different versions.
    # --plugin confines the server to the agent's project and names the version.
    # --host auto: Grok loads this same manifest, so the launch line cannot name Claude.
    release = plugin["version"]
    assert server == {"type": "stdio", "command": "uvx",
                      "args": ["--from", f"gloves-off[mcp]=={release}", "gloves-off",
                               "mcp", "--host", "auto", "--plugin", release]}
    skill = (ROOT / "skills" / "gloves-off" / "SKILL.md").read_text(encoding="utf-8")
    frontmatter = skill.split("---", 2)[1]
    from glovesoff import mcp_server

    tools = {tool.name for tool in asyncio.run(mcp_server.server.list_tools())}
    approved = {line.strip().removeprefix("- mcp__plugin_gloves-off_glovesoff__")
                for line in frontmatter.splitlines()
                if line.strip().startswith("- mcp__plugin_gloves-off_glovesoff__")}
    assert approved and approved <= tools
    assert not approved & {"glovesoff_doctor", "glovesoff_connect_reviewer",
                           "glovesoff_start_recruitment", "glovesoff_resolve_recruitment"}


def test_repository_manifests_are_the_generated_ones():
    from glovesoff import plugins

    version = manifest("plugin.json")["version"]
    for relative, value in plugins.repository_manifests(version).items():
        assert (ROOT / relative).read_text(encoding="utf-8") == plugins.render(value), relative
    # At a repository root these would configure agents working in this checkout.
    assert not (ROOT / ".mcp.json").exists() and not (ROOT / "plugin.json").exists()
