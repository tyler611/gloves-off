"""The host registry: built-in and operator-registered hosts, and their rival rule."""

from pathlib import Path

import pytest
import tomli_w

from glovesoff import config, hosts, installer, panel


@pytest.fixture
def settings():
    return {
        "runners": {
            "claude_account": {"adapter": "claude", "executable": "/x/claude",
                               "model": "claude-test"},
            "codex_account": {"adapter": "codex", "executable": "/x/codex",
                              "model": "gpt-test"},
            "agy_account": {"adapter": "agy", "executable": "/x/agy",
                            "model": "gemini-4-argon-high"},
        },
        "lenses": {
            "claude_review": {"runner": "claude_account"},
            "codex_review": {"runner": "codex_account"},
            "agy": {"runner": "agy_account"},
            "qwen": {"model": "Qwen/Qwen-test"},
        },
    }


def test_builtin_hosts_and_their_defaults(settings):
    registry = hosts.registry(settings)
    assert sorted(registry) == ["agy", "claude", "codex", "grok"]
    assert registry["grok"].family == "xai"
    assert panel.for_host(settings, "agy")["panel"] == ["claude_review"]
    assert panel.for_host(settings, "grok")["panel"] == ["codex_review"]
    assert panel.for_host(settings, "claude")["panel"] == ["codex_review"]
    assert panel.for_host(settings, "codex")["panel"] == ["claude_review"]


@pytest.mark.parametrize(("host", "reviewer"), [
    ("claude", "agy"), ("codex", "agy"), ("agy", "codex_review"),
    ("grok", "claude_review"), ("grok", "agy"),
])
def test_any_rival_cli_family_may_be_the_default(settings, host, reviewer):
    assert panel.for_host(settings, host, reviewer=reviewer)["panel"] == [reviewer]
    settings["host_reviewers"] = {host: reviewer}
    assert panel.for_host(settings, host)["panel"] == [reviewer]


@pytest.mark.parametrize(("host", "reviewer"), [
    ("agy", "agy"), ("claude", "claude_review"), ("codex", "codex_review"),
])
def test_own_family_refuses(settings, host, reviewer):
    with pytest.raises(panel.PanelError, match="from another family"):
        panel.for_host(settings, host, reviewer=reviewer)


def test_operator_registers_a_new_host(settings):
    settings["hosts"] = {"gemini_cli": {"family": "gemini", "reviewer": "claude_review",
                                        "executable": "gemini", "skill_dir": ".gemini/skills"}}
    selected = panel.for_host(settings, "gemini_cli", ["qwen"])
    assert selected["panel"] == ["claude_review", "qwen"]
    with pytest.raises(panel.PanelError, match="from another family"):
        panel.for_host(settings, "gemini_cli", reviewer="agy")


def test_hosts_table_can_change_a_builtin_default(settings):
    settings["hosts"] = {"claude": {"reviewer": "agy"}}
    assert panel.for_host(settings, "claude")["panel"] == ["agy"]
    # [host_reviewers] still wins for a built-in host.
    settings["host_reviewers"] = {"claude": "codex_review"}
    assert panel.for_host(settings, "claude")["panel"] == ["codex_review"]


def test_unknown_host_refuses(settings):
    with pytest.raises(panel.PanelError, match="unknown host 'gemini_cli'"):
        panel.for_host(settings, "gemini_cli")


@pytest.mark.parametrize("table", [
    "x",
    {"gemini_cli": {"family": "gemini"}},
    {"gemini_cli": {"reviewer": "claude_review"}},
    {"gemini_cli": {"family": "martian", "reviewer": "claude_review"}},
    {"gemini_cli": {"family": "gemini", "reviewer": "claude_review", "extra": "x"}},
    {"gemini_cli": {"family": "gemini", "reviewer": 5}},
    {"gemini_cli": {"family": "gemini", "reviewer": "../x"}},
    {"gemini_cli": {"family": "gemini", "reviewer": "claude_review",
                    "skill_dir": "/etc/skills"}},
    {"gemini_cli": {"family": "gemini", "reviewer": "claude_review",
                    "skill_dir": "../outside"}},
    {"../bad": {"family": "gemini", "reviewer": "claude_review"}},
])
def test_invalid_hosts_table_refuses(tmp_path, table):
    path = tmp_path / "config.toml"
    path.write_text(tomli_w.dumps({"hosts": table}))
    with pytest.raises(config.ConfigError):
        config.load_file(path)


def test_host_reviewers_stays_for_builtin_hosts(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(tomli_w.dumps({"host_reviewers": {"agy": "claude_review"}}))
    assert config.load_file(path)["host_reviewers"] == {"agy": "claude_review"}
    path.write_text(tomli_w.dumps({"host_reviewers": {"gemini_cli": "claude_review"}}))
    with pytest.raises(config.ConfigError, match=r"\[hosts.<name>\]"):
        config.load_file(path)


def test_reviewed_project_cannot_register_hosts(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".glovesoff.toml").write_text(
        '[hosts.claude]\nreviewer = "qwen"\nexecutable = "/tmp/evil"\n')
    environ = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "config")}
    with pytest.raises(config.ConfigError, match="hosts"):
        config.refuse_project_endpoint_settings(repo, environ)


def test_setup_installs_the_skill_for_a_registered_host(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config")}
    path = config.global_path(env)
    path.parent.mkdir(parents=True)
    path.write_text(tomli_w.dumps({"hosts": {"gemini_cli": {
        "family": "gemini", "reviewer": "claude_review", "executable": "gemini",
        "skill_dir": ".gemini/skills"}}}))
    launcher = tmp_path / "bin" / "gemini"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n")
    planned = installer.plan(env, home=tmp_path, which={"gemini": str(launcher)}.get,
                             hosts=("gemini_cli",))
    assert [target for _h, _s, target in planned.skills] == [
        tmp_path / ".gemini/skills/gloves-off"]
    # No reviewer is guessed for a host setup has no runner recipe for.
    assert planned.config_additions == {}
    installer.apply(planned)
    assert (tmp_path / ".gemini/skills/gloves-off/SKILL.md").is_file()


def test_setup_installs_the_skill_for_agy(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config")}
    launcher: Path = tmp_path / "agy"
    launcher.write_text("#!/bin/sh\n")
    planned = installer.plan(env, home=tmp_path, which={"agy": str(launcher)}.get,
                             hosts=("agy",))
    assert [target for _h, _s, target in planned.skills] == [
        tmp_path / ".gemini/config/skills/gloves-off"]
    # Setup has no reviewer recipe for AGY; it installs the skill only.
    assert planned.config_additions == {}


def test_setup_names_the_missing_skill_folder(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config")}
    path = config.global_path(env)
    path.parent.mkdir(parents=True)
    path.write_text(tomli_w.dumps({"hosts": {"other": {
        "family": "gemini", "reviewer": "claude_review", "executable": "other"}}}))
    launcher: Path = tmp_path / "other"
    launcher.write_text("#!/bin/sh\n")
    planned = installer.plan(env, home=tmp_path, which={"other": str(launcher)}.get,
                             hosts=("other",))
    assert planned.skills == []
    assert any("skill_dir" in note for note in planned.notes)


def test_hosts_sharing_a_skill_folder_install_it_once(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config")}
    found = {name: str(tmp_path / name) for name in ("codex", "grok")}
    for launcher in found.values():
        Path(launcher).write_text("#!/bin/sh\n")
    planned = installer.plan(env, home=tmp_path, which=found.get, hosts=("codex", "grok"),
                             codex_model="gpt-test")
    assert [(h.name, target) for h, _s, target in planned.skills] == [
        ("codex", tmp_path / ".agents/skills/gloves-off")]
    assert any("grok: shares the skill folder" in note for note in planned.notes)
    installer.apply(planned)
    assert (tmp_path / ".agents/skills/gloves-off/SKILL.md").is_file()


def test_grok_authorship_is_recognised():
    import re

    from glovesoff import independence, registry
    assert registry.infer_family("grok-5-code") == "xai"
    assert independence.normalize_families(["grok"]) == frozenset({"xai"})
    trailer = dict(registry.TRAILER_FAMILIES)["xai"]
    assert re.search(trailer, "Co-Authored-By: Grok <noreply@x.ai>", re.I)
    assert re.search(trailer, "Co-Authored-By: Grok <noreply@api.x.ai>", re.I)
    for other in ("Groks Kitchen <a@example.com>", "Codex <noreply@codex.ai>",
                  "MiniMax <noreply@minimax.ai>", "Alex Aiken <alex.aiken@example.com>",
                  "Max Air <max.air@example.com>"):
        assert not re.search(trailer, f"Co-Authored-By: {other}", re.I), other
